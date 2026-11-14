import asyncio
import os

from app.core.logger_handler import logger
from app.db.db_config import AsyncSessionLocal
from app.models.chat_history import ChatMessage, ChatSession


class DatabaseSessionManager:
    """基于数据库的会话管理器"""

    def __init__(self):
        """初始化会话管理器"""
        self._lock = asyncio.Lock()

    @classmethod
    async def create(cls) -> "DatabaseSessionManager":
        """
        异步创建并初始化 DatabaseSessionManager
        :return: 初始化完成的 DatabaseSessionManager 实例
        """
        instance = cls()
        logger.info("【数据库会话管理】初始化完成")
        return instance

    async def get_session(self, session_id: str, user_id: str) -> dict:
        """获取会话"""
        async with AsyncSessionLocal() as db:
            # 尝试查找会话，验证属于该用户
            result = await db.run_sync(
                lambda session: session.query(ChatSession).filter(ChatSession.id == session_id, ChatSession.user_id == user_id).first()
            )

            if result:
                # 获取会话历史
                messages = await db.run_sync(
                    lambda session: session.query(ChatMessage).filter(ChatMessage.session_id == result.id).order_by(ChatMessage.created_at).all()
                )
                # 转换为 (user_message, assistant_message) 格式，并带上助手回复引用的来源与工具轨迹
                history = []
                assistant_sources = []
                # 与 history 一一对应：该轮 Agent 调了哪些工具。
                # 此前只存不读 —— 刷新页面后「它自己查了什么」整段消失，
                # 用户只能看到一个光秃秃的答案。
                assistant_tool_calls = []
                i = 0
                while i < len(messages):
                    if messages[i].role == "user" and i + 1 < len(messages) and messages[i+1].role == "assistant":
                        history.append((messages[i].content, messages[i+1].content))
                        metadata = messages[i+1].metadata_ or {}
                        assistant_sources.append(metadata.get("sources"))
                        assistant_tool_calls.append(metadata.get("tool_calls"))
                        i += 2
                    else:
                        i += 1
                return {
                    "history": history,
                    "assistant_sources": assistant_sources,
                    "assistant_tool_calls": assistant_tool_calls,
                }
            else:
                # 检查会话id是否存在
                existing_session = await db.run_sync(
                    lambda session: session.query(ChatSession).filter(ChatSession.id == session_id).first()
                )

                if existing_session:
                    # 会话存在但不属于当前用户
                    logger.warning(f"【数据库会话管理】会话 {session_id} 不属于用户 {user_id}")
                    from fastapi import HTTPException, status
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="当前会话不属于你"
                    )
                else:
                    # 会话不存在，创建一个新的
                    new_session = ChatSession(
                        id=session_id,
                        user_id=user_id,
                        title="新的对话"
                    )
                    db.add(new_session)
                    await db.commit()
                    await db.refresh(new_session)
                    logger.info(f"【数据库会话管理】创建新会话: {session_id} 属于用户: {user_id}")
                    return {"history": [], "assistant_sources": [], "assistant_tool_calls": []}

    async def add_message(
        self,
        session_id: str,
        user_id: str,
        user_message: str,
        assistant_message: str,
        sources: list | None = None,
        tool_calls: list[dict] | None = None,
    ):
        """
        添加消息并保存到数据库

        :param sources: 本次回答参考到的结构化来源，写入助手消息的 metadata，
                        供刷新页面后仍能展示来源卡片
        :param tool_calls: 本轮调用了哪些工具、传了什么、返回了什么（已截断）。
                           🔴 2026-11-12 新增：没有它，事后无法回答「这个结论当初是怎么得来的」——
                           会话里只有最终回答，工具轨迹只存在于日志文件里，翻起来靠时间戳猜。
                           写入 metadata 而非新表：查询路径不变，历史接口按需裁剪字段即可。
        """
        async with AsyncSessionLocal() as db:
            # 检查会话id是否存在
            existing_session = await db.run_sync(
                lambda session: session.query(ChatSession).filter(ChatSession.id == session_id).first()
            )

            if existing_session:
                # 检查会话是否属于当前用户
                if existing_session.user_id != user_id:
                    # 会话存在但不属于当前用户，不添加消息
                    logger.warning(f"【数据库会话管理】会话 {session_id} 不属于用户 {user_id}，无法添加消息")
                    from fastapi import HTTPException, status
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="当前会话不属于你，无法添加消息"
                    )
                session = existing_session
            else:
                # 会话不存在，创建一个新的
                session = ChatSession(
                    id=session_id,
                    user_id=user_id,
                    title="新的对话"
                )
                db.add(session)
                await db.commit()
                await db.refresh(session)

            # 检查是否是新会话且标题为默认值，如果是则更新为用户的第一个问题
            if session.title == "新的对话":
                # 生成用户问题的摘要作为标题（截取前30个字符）
                title_summary = user_message[:30].strip()
                if len(user_message) > 30:
                    title_summary += "..."
                session.title = title_summary

            # 添加用户消息
            user_msg = ChatMessage(
                session_id=session.id,
                role="user",
                content=user_message
            )
            db.add(user_msg)

            # 来源与工具轨迹都存 metadata_，复用已有 JSON 字段，无需改表
            meta: dict = {}
            if sources:
                meta["sources"] = sources
            if tool_calls:
                meta["tool_calls"] = tool_calls

            assistant_msg = ChatMessage(
                session_id=session.id,
                role="assistant",
                content=assistant_message,
                metadata_=meta or None,
            )
            db.add(assistant_msg)

            await db.commit()
            logger.info(f"【数据库会话管理】添加消息到会话: {session_id} 属于用户: {user_id}")

    async def get_history(
        self, session_id: str, user_id: str, max_turns: int | None = None
    ) -> list[tuple[str, str]]:
        """获取会话历史。

        🔴 默认**只带最近若干轮**（`CHAT_HISTORY_TURNS`，默认 8）：
        此前是把整个会话全量重放进 prompt，会话越长 prefill 越慢，
        第 50 轮时每问一句都要把前面几千字重新算一遍。
        更早的内容不是丢了 —— 需要时让模型用 `recall_tool` / `find_notes_tool` 去查。

        :param max_turns: 覆盖默认值；传 0 表示不限（评测/调试用）
        """
        session_data = await self.get_session(session_id, user_id)
        history = session_data.get("history", [])

        if max_turns is None:
            try:
                max_turns = int(os.getenv("CHAT_HISTORY_TURNS", "8"))
            except ValueError:
                max_turns = 8

        if max_turns and len(history) > max_turns:
            return history[-max_turns:]
        return history

    async def clear_session(self, session_id: str, user_id: str):
        """清除会话"""
        async with AsyncSessionLocal() as db:
            # 查找会话，验证属于该用户
            session = await db.run_sync(
                lambda session: session.query(ChatSession).filter(ChatSession.id == session_id, ChatSession.user_id == user_id).first()
            )

            if session:
                # 删除会话（级联删除消息）
                await db.delete(session)
                await db.commit()
                logger.info(f"【数据库会话管理】会话 {session_id} 已清除，属于用户: {user_id}")

    async def get_all_session_ids(self, user_id: str | None = None) -> list[str]:
        """获取所有会话 ID，如果提供了 user_id，则只返回该用户的会话"""
        async with AsyncSessionLocal() as db:
            if user_id:
                sessions = await db.run_sync(
                    lambda session: session.query(ChatSession).filter(ChatSession.user_id == user_id).all()
                )
            else:
                sessions = await db.run_sync(
                    lambda session: session.query(ChatSession).all()
                )
            return [session.id for session in sessions]

    async def get_user_sessions(self, user_id: str) -> list[dict]:
        """获取用户所有会话详细信息，按更新时间降序排列"""
        async with AsyncSessionLocal() as db:
            sessions = await db.run_sync(
                lambda session: session.query(ChatSession)
                .filter(ChatSession.user_id == user_id)
                .order_by(ChatSession.updated_at.desc())
                .all()
            )
            return [
                {
                    "id": session.id,
                    "title": session.title,
                    "created_at": session.created_at.isoformat() if session.created_at else None,
                    "updated_at": session.updated_at.isoformat() if session.updated_at else None
                }
                for session in sessions
            ]


# 全局数据库会话管理器实例
database_session_manager = None

# 初始化数据库会话管理器
async def init_database_session_manager():
    """
    初始化数据库会话管理器
    :return: 初始化完成的 DatabaseSessionManager 实例
    """
    global database_session_manager
    database_session_manager = await DatabaseSessionManager.create()
    return database_session_manager
