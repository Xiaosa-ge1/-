from fastapi import HTTPException

from app.rag.rag_service import RagService
from app.services import session_manager as sm


class ChatService:
    """路由服务层，处理业务逻辑"""

    async def handle_rag_query(self, query: str, user_id: str) -> str:
        """处理 RAG 查询逻辑"""
        rag_service = RagService(user_id)
        response = await rag_service.rag_summary(query)
        return response

    async def handle_get_session(self, session_id: str, user_id: str) -> dict:
        """处理获取会话逻辑（含助手回复引用的来源）"""
        return await sm.session_manager.get_session(session_id, user_id)

    async def handle_delete_session(self, session_id: str, user_id: str) -> None:
        """处理删除会话逻辑"""
        await sm.session_manager.clear_session(session_id, user_id)

    async def handle_get_user_sessions(self, user_id: str, current_user_id: str) -> list[dict]:
        """处理获取用户会话逻辑"""
        if user_id != current_user_id:
            raise HTTPException(status_code=403, detail="Forbidden")

        sessions = await sm.session_manager.get_user_sessions(user_id)
        return sessions


def get_router_service() -> ChatService:
    """获取路由服务实例（用于依赖注入）"""
    return ChatService()
