# ModelScope 模型下载配置

> 🔴 **2026-11-18 复核：本文只对 `RERANK_PROVIDER=local` 成立。**
> 项目从 2026-11-05 起**默认走 API 重排**（`RERANK_PROVIDER=api`，`Qwen/Qwen3-Reranker-8B`
> @ 硅基流动 `/v1/rerank`），此时**不下载、不加载**本文这个本地模型。
> 先看 `.env` 的 `RERANK_PROVIDER` 再照本文操作；`api` 模式下做这里的任何一步都是白费。
>
> ⚠️ 另外两处已过期：① 不要执行下面原来的 `uv add sentence-transformers torch` ——
> 依赖版本已锁在 `pyproject.toml`（`sentence-transformers==5.3.0`、`torch==2.11.0`），
> 该命令会把版本改掉；应执行 `uv sync`（或 `pip install -r requirements.txt`）。
> ② 文中「Python 3.8+ / PyTorch 2.0+ / sentence_transformers 2.2.0+」是旧下限，实际锁定值见上。

## 模型介绍

BAAI/bge-reranker-v2-m3 是北京智源研究院（BAAI）推出的多语言重排序模型，基于 XLMRobertaForSequenceClassification 架构：

- **原生 CrossEncoder 兼容**：BERT 式 Encoder-only 架构，sentence-transformers 原生支持
- **多语言**：支持 100+ 语言，中文和英文表现优秀
- **长上下文**：最大 8192 tokens
- **轻量级**：仅 568M 参数，适合本地笔记本部署

## 安装步骤

### 1. 安装依赖包

```bash
# 进入后端目录
cd backend

# 按锁定版本安装（不要用 uv add，那会改版本）
uv sync
```

### 2. 模型获取方式

#### 方法一：自动下载（仅 `local` 模式）

系统会在 `local` 模式下自动检测和下载模型。当 FastAPI 服务器启动时：
1. 自动检查配置的模型路径是否存在
2. 如果不存在，自动从 ModelScope 下载模型到指定路径
3. 下载完成后在第一次使用时自动加载

**无需手动下载**，但**仅当 `RERANK_PROVIDER=local`**；`api` 模式启动时直接跳过（`background_init.py:127-131`）。

#### 方法二：手动从 ModelScope 下载

如果需要手动下载：
1. 访问模型页面：[BAAI/bge-reranker-v2-m3 · 模型库](https://www.modelscope.cn/models/BAAI/bge-reranker-v2-m3)
2. 下载完整模型文件到本地目录，推荐路径：
   ```
   D:\Hugging_Face\models\bge-reranker-v2-m3
   ```

## 环境变量配置

在 `.env` 文件中配置模型路径：

```env
# 重排序模型配置（可选）
RERANKER_MODEL_PATH=D:\Hugging_Face\models\bge-reranker-v2-m3
```

### 硬件要求
- **CPU 模式**：任意现代 CPU（推荐 8GB+ 内存）
- **GPU 模式**：支持 CUDA 的 NVIDIA GPU（推荐，大幅提升性能）

### 软件要求
- Python 3.11+
- `torch==2.11.0`、`sentence-transformers==5.3.0`（`pyproject.toml` 锁定，勿自升）

## 性能优化建议

1. **GPU 加速**：确保安装了 CUDA 版本的 PyTorch 以获得最佳性能
2. **批量处理**：`batch_size=1` 只存在于 **API 适配器**（`rerank_api.py:148`）；local 的 CrossEncoder 不走这个参数
3. **模型缓存**：模型会在服务启动时加载一次，后续请求无需重新加载

## 版本信息

- 模型版本：BAAI/bge-reranker-v2-m3（XLMRobertaForSequenceClassification）
- sentence-transformers：5.3.0（锁定）
- PyTorch：2.11.0（锁定）

---

[← 返回首页](../../README.md)
