"""每个调用方会话持有独立的问答状态。"""

from dataclasses import dataclass, field

from ..schemas.query import LIST_INTENTS, ListIntent, ProductFilters
from ..schemas.response import QAResponse


@dataclass
class ListState:
    filters: ProductFilters
    scope_ids: list[str] | None
    result_ids: list[str]
    page_size: int | None
    has_more: bool
    preferences: list[str]


@dataclass
class ConversationState:
    messages: list[dict[str, str]] = field(default_factory=list)
    current_topic: str | None = None
    active_entity_ids: list[str] = field(default_factory=list)
    filters: ProductFilters = field(default_factory=ProductFilters)
    preferences: list[str] = field(default_factory=list)
    last_results: list[str] = field(default_factory=list)
    lists: dict[ListIntent, ListState] = field(default_factory=dict)
    last_list_intent: ListIntent | None = None

    def reset(self) -> None:
        self.messages.clear()
        self.current_topic = None
        self.active_entity_ids.clear()
        self.filters = ProductFilters()
        self.preferences.clear()
        self.last_results.clear()
        self.lists.clear()
        self.last_list_intent = None

    def record(self, question: str, response: QAResponse, preferences: list[str]) -> None:
        self.messages.extend([{"role": "user", "content": question}, {"role": "assistant", "content": response.text}])
        if response.origin == "web_fallback":
            return
        if response.status not in {"ok", "empty"} and not (response.status == "not_ready" and response.intent in {"filter", "knowledge"}):
            return
        page = response.list_page
        if page is not None and response.intent in LIST_INTENTS:
            list_intent = response.intent
            if response.status == "empty" and page.after_id is not None and list_intent in self.lists:
                self.lists[list_intent].has_more = False
                return  # 翻到末尾后，序号和游标保留在上一页实际展示的结果。
            result_ids = (response.product_ids if list_intent == "filter"
                          else [row["winery_id"] for row in response.wineries])
            self.lists[list_intent] = ListState(response.effective_filters.model_copy(deep=True), page.scope_ids,
                                                 result_ids, page.page_size, page.has_more, list(preferences))
            if result_ids:
                self.last_list_intent = list_intent
        self.current_topic = response.intent
        self.active_entity_ids = list(response.active_entity_ids)
        self.filters = response.effective_filters.model_copy(deep=True)
        self.preferences = list(preferences) if response.intent == "filter" else []
        self.last_results = list(response.product_ids)

    def context(self) -> dict:
        return {"current_topic": self.current_topic, "active_entity_ids": self.active_entity_ids,
                "filters": self.filters.active(), "preferences": self.preferences, "last_results": self.last_results,
                "last_list_intent": self.last_list_intent, "available_lists": list(self.lists)}

