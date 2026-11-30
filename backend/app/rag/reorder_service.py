import os

from dotenv import load_dotenv

from app.core.logger_handler import logger

# 加载环境变量
load_dotenv()


#: 重排模型路径的环境变量名。
#: 🔴 **不再有默认值**：此前 `os.getenv` 曾带一个机器特定的 Windows 绝对路径作为
#: fallback，在 Linux/Docker 上该路径不存在，而 POSIX 下反斜杠是合法文件名字符
#: ⇒ `os.makedirs` 会建出一个畸形单层目录且**不报错**。现在缺失即抛可操作的报错。
RERANKER_MODEL_PATH_ENV = "RERANKER_MODEL_PATH"


def resolve_model_path() -> str:
    """
    读取重排模型路径

    :return: 模型目录路径
    :raises RuntimeError: 未配置 `RERANKER_MODEL_PATH` 时抛出，报错信息指明要配哪个变量
    """
    path = os.getenv(RERANKER_MODEL_PATH_ENV, "").strip()
    if not path:
        raise RuntimeError(
            f"未配置 {RERANKER_MODEL_PATH_ENV}：请在 .env 中设置为重排模型目录"
            f"（模型可由check_and_download_reranker_model 自动下载到该目录）"
        )
    return path


def find_model_path(base_path: str) -> str:
    """
    在 base_path 下定位真正含 `config.json` 的模型目录

    模型可能是 `<base>/…/BAAI/bge-reranker-v2-m3/config.json` 这种嵌套结构，
    所以要递归找一层。

    🔴 **曾有未绑定变量 bug**：找不到 config.json 时会走到函数底部的日志分支，
    而那里打印 `root` —— `root` 是 `os.walk` 的循环变量，**路径不存在时
    `os.walk` 迭代 0 次**，`root` 根本没绑定 ⇒ `NameError`。
    而「路径不存在」正是「模型缺失、准备下载」的前置步骤，
    等于**下载永远走不到**。现已改为不引用循环变量。

    :param base_path: 配置的模型根目录
    :return: 定位到的模型目录；找不到时原样返回 base_path（由调用方决定如何处理）
    """
    if os.path.exists(os.path.join(base_path, "config.json")):
        return base_path

    for root, _dirs, files in os.walk(base_path):
        if "config.json" in files:
            return root

    logger.info(f"ℹ️ 在 {base_path} 下未找到 config.json，将按原路径处理")
    return base_path


def check_and_download_reranker_model() -> None:
    """检查并重排序模型，在FastAPI启动时执行"""
    from modelscope import snapshot_download
    from tqdm import tqdm

    LOCAL_MODEL_PATH = resolve_model_path()
    MODELSCOPE_MODEL_NAME = "BAAI/bge-reranker-v2-m3"

    try:
        if os.path.exists(LOCAL_MODEL_PATH) and os.path.isdir(LOCAL_MODEL_PATH):
            logger.info(f"✅ 检测到本地重排序模型：{LOCAL_MODEL_PATH}")
        else:
            logger.warning(f"⚠️  本地模型未找到：{LOCAL_MODEL_PATH}")
            logger.info(f"🔄 开始从魔搭社区下载模型：{MODELSCOPE_MODEL_NAME}")

            os.makedirs(LOCAL_MODEL_PATH, exist_ok=True)

            with tqdm(total=100, desc='下载模型', leave=True, bar_format='{l_bar}{bar}| {n_fmt}%') as pbar:
                pbar.update(10)
                snapshot_download(
                    model_id=MODELSCOPE_MODEL_NAME,
                    cache_dir=LOCAL_MODEL_PATH,
                    revision='master'
                )
                pbar.update(90)

            logger.info(f"✅ 模型下载完成，保存路径：{LOCAL_MODEL_PATH}")

    except Exception as e:
        logger.error(f"❌ 模型检查失败: {str(e)}")
        raise RuntimeError(f"重排序模型检查失败: {str(e)}")


class ReorderService:
    """文档重排序服务，支持三种后端（`RERANK_PROVIDER`）：

    | 值 | 行为 | 常驻内存 |
    |---|---|---|
    | `local`（默认） | 本地 CrossEncoder 加载 `bge-reranker-v2-m3` | 约 2.6G |
    | `api` | 硅基流动 `/v1/rerank`，**同一个模型** | 约 0 |
    | `off` | 不重排，检索直接返回向量顺序 | 0 |

    🔴 **`local` 之外一律不 import torch**。这是换后端能省内存的关键：
    只把调用切到 API、却仍在模块里 import torch，等于省不掉那 500MB。

    🔴 **换后端不需要重标拒答阈值**：重排分数在
    `knowledge_search._rerank_items` 里只用于排序，不做绝对过滤；
    拒答用的是向量距离 `RELEVANCE_DISTANCE_CEILING`。
    """

    def __init__(self):
        provider = self.provider_from_env()
        self._provider = provider
        self._model = None
        self.MODELSCOPE_MODEL_NAME = "BAAI/bge-reranker-v2-m3"
        self.LOCAL_MODEL_PATH = None
        self.device = "cpu"

        if provider == "local":
            import torch

            self.LOCAL_MODEL_PATH = resolve_model_path()
            self.device = "cuda" if torch.cuda.is_available() else "cpu"
            logger.info(f"【重排】后端=local，设备={self.device}，模型将在首次检索时加载")
        else:
            logger.info(
                f"【重排】后端={provider}，不加载本地模型（省约 2.6G 内存）"
            )

    @staticmethod
    def provider_from_env() -> str:
        """读取 `RERANK_PROVIDER`，非法值退回 `local`（保持旧行为，不让配置错误静默关掉重排）。"""
        value = os.getenv("RERANK_PROVIDER", "local").strip().lower()
        return value if value in ("local", "api", "off") else "local"

    @property
    def enabled(self) -> bool:
        return self._provider != "off"

    async def _get_model(self):
        """获取打分器实例（懒加载）。

        - `api`：返回 `HostedReranker`（有 `predict`，无 torch）
        - `local`：返回 `CrossEncoder`
        - `off`：抛异常，由调用方降级（正常路径会先看 `enabled`，不会走到这）
        """
        if self._provider == "api":
            if self._model is None:
                from app.rag.rerank_api import HostedReranker

                self._model = HostedReranker()
                logger.info(
                    f"✅ 重排走 API：{self._model.protocol} / {self._model.model}"
                )
            return self._model

        if self._provider == "off":
            raise RuntimeError("RERANK_PROVIDER=off，重排已禁用")

        from sentence_transformers import CrossEncoder

        if self._model is None:
            actual_model_path = find_model_path(self.LOCAL_MODEL_PATH)
            logger.info(f"✅ 加载重排序模型：{actual_model_path}")
            self._model = CrossEncoder(
                actual_model_path,
                max_length=512,
                device=self.device,
                local_files_only=True
            )
            self._model.eval()
            logger.info(f"✅ 模型加载成功，使用设备：{self.device}")
        return self._model

    @property
    async def model(self):
        """获取模型实例（懒加载）"""
        return await self._get_model()


# 全局重排序服务实例
reorder_service = ReorderService()
