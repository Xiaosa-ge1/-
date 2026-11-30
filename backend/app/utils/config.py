"""
YAML 配置加载（遗留层）

⚠️ **新配置一律写 `.env`**，不要再往这里加文件。
本模块只剩两个仍被引用的 YAML：
  - `chroma.yaml`  → `chroma_config`（被 5 处引用）
  - `prompt.yaml`  → `prompt_config`（被 prompt_loader 引用）

已删除（2026-10-15，均为无引用项）：
  - `agent.yaml` —— **0 字节空文件**，`agent_config` 除本文件的 debug 打印外零业务引用
  - `rag.yaml`   —— 文件首行自述「此文件已不再使用，模型配置已迁移到 .env」
"""

from app.core.logger_handler import logger
from app.utils.config_handler import load_config
from app.utils.path_tool import get_abstract_path

chroma_config = load_config(config_path=get_abstract_path("app/config/chroma.yaml"))
prompt_config = load_config(config_path=get_abstract_path("app/config/prompt.yaml"))

if __name__ == "__main__":
    logger.debug(chroma_config)
    logger.debug(prompt_config)
