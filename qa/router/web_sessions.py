"""保管 HTTP 会话，并在同一会话内拒绝并发修改。"""

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic
from uuid import UUID, uuid4

from fastapi import HTTPException

from ..models.conversation import ConversationState
from ..schemas.web import AskRequest, AskResponse


def api_error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


@dataclass
class BrowserSession:
    expires_at: float
    state: ConversationState = field(default_factory=ConversationState)
    active: bool = False
    last_request: AskRequest | None = None
    last_response: AskResponse | None = None


class ConversationStore:
    def __init__(self, max_sessions: int = 256, ttl_seconds: float = 3600):
        self.max_sessions = max_sessions
        self.ttl_seconds = ttl_seconds
        self._sessions: OrderedDict[UUID, BrowserSession] = OrderedDict()
        self._lock = Lock()

    def create(self) -> UUID:
        with self._lock:
            now = monotonic()
            expired = [key for key, session in self._sessions.items()
                       if session.expires_at <= now and not session.active]
            for key in expired:
                del self._sessions[key]
            if len(self._sessions) >= self.max_sessions:
                oldest = next((key for key, session in self._sessions.items() if not session.active), None)
                if oldest is None:
                    raise api_error(503, "sessions_busy", "服务正在处理其他会话，请稍后再试。")
                del self._sessions[oldest]
            conversation_id = uuid4()
            self._sessions[conversation_id] = BrowserSession(now + self.ttl_seconds)
            return conversation_id

    @contextmanager
    def use(self, conversation_id: UUID):
        with self._lock:
            session = self._sessions.get(conversation_id)
            if session is not None and session.active:
                raise api_error(409, "conversation_busy", "本会话仍在处理上一条问题，请稍后重试。")
            if session is None or session.expires_at <= monotonic():
                self._sessions.pop(conversation_id, None)
                raise api_error(404, "conversation_expired", "会话已结束，请新建对话后重新提问。")
            session.active = True
        try:
            yield session
        finally:
            with self._lock:
                session.active = False
                session.expires_at = monotonic() + self.ttl_seconds
                self._sessions.move_to_end(conversation_id)
