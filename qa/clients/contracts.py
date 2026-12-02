"""业务层使用的模型接口。"""

from dataclasses import dataclass
from typing import Protocol


class ChatModel(Protocol):
    def complete_json(self, messages: list[dict[str, str]]) -> str: ...


class EmbeddingModel(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


@dataclass(frozen=True)
class SearchHit:
    url: str
    title: str


@dataclass(frozen=True)
class WebPage:
    url: str
    title: str
    blocks: tuple[str, ...]
    publisher: str | None = None
    published_at: str | None = None


class WebSearch(Protocol):
    def search(self, query: str, limit: int) -> list[SearchHit]: ...


class PageReader(Protocol):
    def read(self, hit: SearchHit) -> WebPage: ...
