"""Vue 传输层的 JSON 契约。"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import StringConstraints

from .base import Contract
from .response import QAResponse


class HealthResponse(Contract):
    status: Literal["ok"] = "ok"
    backend: Literal["demo", "database"]
    version: str


class ConversationCreated(Contract):
    conversation_id: UUID


class AskRequest(Contract):
    conversation_id: UUID
    request_id: UUID
    question: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]


class AskResponse(Contract):
    answer: QAResponse
    has_more: bool
