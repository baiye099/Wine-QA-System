"""一次问答的编排入口；页面只需 ask(question, state)。"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from time import monotonic

from pydantic import ValidationError

from ..clients.contracts import EmbeddingModel
from ..core.config import Settings
from ..core.deadline import QuestionTimeout, question_deadline, remaining
from ..core.errors import BackendUnavailable, DataVersionError, KnowledgeNotReady, ModelError, WebLookupError
from ..models.conversation import ConversationState
from ..models.product_rules import matches_filters
from ..repository.contracts import FactRepository, KnowledgeRepository
from ..schemas.query import LIST_INTENTS, EntityRef, ListIntent, ParsedQuery, ProductFilters
from ..schemas.response import KnowledgeChunk, ListPage, QAResponse, Source
from .answer import AnswerBuilder
from .fallback import CATALOG, OPERATIONS, has_requested_evidence, plan_query, question_scope
from .understand import UNRECOGNIZED, QueryUnderstander, mentions
from .web_evidence import WebEvidenceLookup


logger = logging.getLogger(__name__)


@dataclass
class TurnUsage:
    model_calls: int = 0
    embedding_calls: int = 0
    searches: int = 0
    pages: int = 0


class QAService:
    def __init__(self, facts: FactRepository, knowledge: KnowledgeRepository, settings: Settings,
                 understander: QueryUnderstander | None = None, answer: AnswerBuilder | None = None,
                 embedding: EmbeddingModel | None = None, *, web_lookup: WebEvidenceLookup | None = None):
        self.facts, self.knowledge, self.settings = facts, knowledge, settings
        self.understander = understander or QueryUnderstander()
        self.answer, self.embedding = answer or AnswerBuilder(), embedding
        self.web_lookup = web_lookup

    def ask(self, question: str, state: ConversationState) -> QAResponse:
        question = question.strip()
        if not question or len(question) > 2000:
            return QAResponse(status="clarification", text="请输入 1–2000 字的问题。")
        fallback = self.settings.enable_db_fallback or self.settings.enable_web_fallback
        with question_deadline(self.settings.fallback_timeout_seconds if fallback else None):
            response, parsed = self._answer_question(question, state, fallback)
        previous = state.lists.get(parsed.intent) if parsed.next_page else None
        inherited_preferences = previous.preferences if previous else state.preferences if parsed.inherit_filters else []
        preferences = list(dict.fromkeys(inherited_preferences + parsed.preferences))
        state.record(question, response, preferences)
        return response

    def _answer_question(self, question: str, state: ConversationState, fallback: bool) -> tuple[QAResponse, ParsedQuery]:
        started = monotonic()
        refs = []
        parsed = ParsedQuery(intent="clarify")
        scope = question_scope(question, refs)
        facts_ready = False
        reason = "sufficient"
        usage = TurnUsage()
        try:
            self.facts.ensure_ready()
            aliases = self.facts.aliases()
            facts_ready = True
            if fallback:
                refs = mentions(question, aliases)
                scope = question_scope(question, refs)
                parsed = self.understander.rules.analyze(question, state, aliases, refs=refs)
                if ((not self.settings.enable_db_fallback or self.settings.backend != "database")
                        and parsed.clarification == UNRECOGNIZED and self.understander.model is not None):
                    usage.model_calls += 1
                    parsed = self.understander.analyze(question, state, aliases)
            else:
                parsed = self.understander.analyze(question, state, aliases)
            expected = OPERATIONS[scope.operation][0] if scope.operation is not None else None
            if fallback and not parsed.next_page and expected and parsed.intent not in {expected, "clarify"}:
                reason = "result_mismatch"
                response = QAResponse(status="clarification", text="现有查询未能匹配问题中的对象或操作。")
            else:
                response = self._local_answer(question, parsed, state, usage)
        except ValidationError:
            response = QAResponse(status="clarification", text="条件格式、单位或范围未通过校验，请明确产品参数或简化问题。")
        except (KnowledgeNotReady, ModelError) as exc:
            reason = "backend_unavailable"
            response = QAResponse(status="not_ready", intent="knowledge", text=str(exc))
        except DataVersionError as exc:
            reason = "data_version_error"
            response = QAResponse(status="error", text=str(exc))
        except BackendUnavailable as exc:
            reason = "deadline" if isinstance(exc, QuestionTimeout) else "backend_unavailable"
            response = QAResponse(status="error", text=str(exc))

        if not fallback or parsed.next_page:
            return self._finish(question, response), parsed
        if reason == "sufficient":
            if response.status == "ok":
                if not has_requested_evidence(scope, response):
                    reason = "insufficient_evidence" if response.intent == parsed.intent else "result_mismatch"
                    if response.intent == "knowledge":
                        response = QAResponse(status="empty", intent="knowledge", text="当前可检索资料中未找到适用的知识证据。")
            elif response.status == "clarification":
                reason = "unrecognized" if parsed.clarification == UNRECOGNIZED else "needs_clarification"
            elif response.status == "empty":
                reason = "insufficient_evidence" if response.intent == "knowledge" or scope.web_query else "confirmed_empty"
            else:
                reason = "backend_unavailable"

        blocked_backend = "neo4j" if facts_ready and parsed.intent == "knowledge" and reason == "backend_unavailable" else None
        list_followup = state.last_list_intent is not None and re.search(r"列表|刚才|余下|未显示|往下|后续|另一批", question)
        can_plan = (self.settings.enable_db_fallback and self.settings.backend == "database" and facts_ready
                    and self.understander.model is not None and (refs or scope.operation or list_followup or re.search(r"酒|oenolog|wine", question, re.I))
                    and (not scope.operation or CATALOG[scope.operation][0] != blocked_backend))
        if can_plan and (reason in {"unrecognized", "result_mismatch", "insufficient_evidence"} or blocked_backend):
            try:
                remaining()
                usage.model_calls += 1
                plan = plan_query(self.understander.model, question, scope, parsed, refs, state, self.settings.max_results, blocked_backend)
                same_query = all(getattr(parsed, field) == getattr(plan, field) for field in (
                    "intent", "detail", "entity_ids", "category", "filters", "next_page", "result_count",
                ))
                if not same_query:
                    candidate = self._local_answer(question, plan, state, usage)
                    if candidate.status == "ok" and has_requested_evidence(scope, candidate):
                        candidate.origin = "database_fallback"
                        response, parsed = candidate, plan
                    elif candidate.status == "empty" and not scope.web_query and candidate.intent in {"filter", "winery_list", "product_types"}:
                        candidate.origin = "database_fallback"
                        response, parsed = candidate, plan
            except (ValidationError, ModelError) as exc:
                logger.info("database fallback failed reason=%s", type(exc).__name__)
            except (BackendUnavailable, DataVersionError, KnowledgeNotReady) as exc:
                logger.info("database fallback failed reason=%s", type(exc).__name__)
                if response.status in {"clarification", "empty"}:
                    if isinstance(exc, KnowledgeNotReady):
                        reason = "backend_unavailable"
                        response = QAResponse(status="not_ready", intent="knowledge", text=str(exc))
                    else:
                        reason = "deadline" if isinstance(exc, QuestionTimeout) else "backend_unavailable"
                        if isinstance(exc, DataVersionError):
                            reason = "data_version_error"
                        response = QAResponse(status="error", text=str(exc))

        if (response.origin == "local" and reason in {"unrecognized", "result_mismatch", "insufficient_evidence", "backend_unavailable", "data_version_error"}
                and scope.web_query and self.settings.enable_web_fallback and self.web_lookup is not None):
            try:
                remaining()
                usage.searches += 1
                evidence, sources, usage.pages = self.web_lookup.collect(scope)
                if evidence:
                    response = self._web_answer(response, evidence, sources, scope.catalogue, reason)
            except (WebLookupError, QuestionTimeout) as exc:
                logger.info("web fallback failed reason=%s", type(exc).__name__)

        rendered = self._finish(question, response)
        usage.model_calls += int(response.status == "ok" and response.intent == "knowledge" and self.answer.model is not None)
        logger.info("qa stage=%s reason=%s latency_ms=%d results=%d model_calls=%d embedding_calls=%d searches=%d pages=%d",
                    rendered.origin, reason, (monotonic() - started) * 1000,
                    len(rendered.products) + len(rendered.wineries) + len(rendered.evidence),
                    usage.model_calls, usage.embedding_calls, usage.searches, usage.pages)
        return rendered, parsed

    def _local_answer(self, question: str, parsed: ParsedQuery, state: ConversationState, usage: TurnUsage) -> QAResponse:
        response = self._run(question, parsed, state, usage)
        response.notices = list(dict.fromkeys(parsed.notices + response.notices))
        if response.status == "ok":
            self._attach_sources(response)
            if response.intent not in {"knowledge", "product_types"}:
                response.text = self.answer.facts(response)
        return response

    def _web_answer(self, local: QAResponse, evidence: list[KnowledgeChunk], sources: list[Source],
                    catalogue: bool, reason: str) -> QAResponse:
        prefix = "以下为公开网页资料。"
        if reason in {"backend_unavailable", "data_version_error"}:
            prefix = "当前本地资料暂无法核对。以下为公开网页资料。"
        if catalogue:
            prefix += "以下内容为公开资料中的举例。"
        if local.status == "ok" and local.text:
            prefix = local.text + "\n\n" + prefix
            sources = local.sources + sources
        return QAResponse(status="ok", intent="knowledge", origin="web_fallback", text=prefix, evidence=evidence, sources=sources)

    def _finish(self, question: str, response: QAResponse) -> QAResponse:
        if response.status != "ok" or response.intent != "knowledge":
            return response
        text, evidence, notices = self.answer.knowledge(question, response.evidence)
        source_ids = {source_id for chunk in evidence for source_id in chunk.source_ids}
        if response.origin == "web_fallback":
            response.text += "\n\n" + text
            response.sources = [source for source in response.sources if source.evidence_form != "public_web" or source.source_id in source_ids]
        else:
            response.text = text
            response.sources = [source for source in response.sources if source.source_id in source_ids]
        response.evidence = evidence
        response.notices = list(dict.fromkeys(response.notices + notices))
        return response

    def _resolve(self, parsed: ParsedQuery, state: ConversationState) -> tuple[list[EntityRef], str | None]:
        ids = list(dict.fromkeys(parsed.entity_ids))
        if parsed.result_position is not None:
            if parsed.result_position > len(state.last_results):
                return [], "上轮展示结果中没有这一序号，请按实际展示顺序选择。"
            ids = [state.last_results[parsed.result_position - 1]]
        elif parsed.references_current and not ids:
            ids = list(state.active_entity_ids)
            refs = self.facts.entities(ids)
            products = [e for e in refs if e.entity_type == "Product"]
            if products:
                ids = [e.entity_id for e in products]
            if not ids or len(ids) != 1:
                if parsed.detail == "flavor":
                    return [], "当前指代不明确，请提供酒名、年份或产品 ID，也可以指定“第几款”。"
                return [], "当前指代不明确，请指定产品、酒庄名称或“第几款”。"
        refs = self.facts.entities(ids)
        if len(refs) != len(ids):
            return [], "部分对象未在当前 MySQL 实体目录中找到，请提供已收录的名称或 ID。"
        return refs, None

    def _filters(self, parsed: ParsedQuery, state: ConversationState, base: ProductFilters | None = None) -> ProductFilters:
        if base is None and parsed.inherit_filters:
            base = state.filters
        values = base.active() if base is not None else {}
        for field in parsed.remove_filters:
            values.pop(field, None)
        values.update(parsed.filters.active())
        filters = ProductFilters(**values)
        for field, kind in (("winery_id", "Winery"), ("region_id", "Region"), ("grape_id", "GrapeVariety")):
            entity_id = getattr(filters, field)
            if entity_id and not any(r.entity_type == kind for r in self.facts.entities([entity_id])):
                raise ValueError(f"未知的{field}")
        return filters

    def _related(self, entity_ids: list[str], response: QAResponse) -> None:
        try:
            response.evidence = self.knowledge.related(entity_ids)
        except (BackendUnavailable, DataVersionError) as exc:
            response.notices.append("基础事实已返回，图谱补充资料暂不可用：" + str(exc))

    def _list_results(self, parsed: ParsedQuery, state: ConversationState) -> QAResponse:
        intent: ListIntent = "winery_list" if parsed.intent == "winery_list" else "filter"
        is_winery = intent == "winery_list"
        label = "酒庄" if is_winery else "产品"
        previous = state.lists.get(intent) if parsed.next_page else None
        if parsed.next_page and previous is None:
            return QAResponse(status="clarification", text=f"当前会话还没有可继续的{label}列表，请先查询{label}。")
        try:
            filters = self._filters(parsed, state, previous.filters if previous else None)
        except ValueError:
            return QAResponse(status="clarification", text="筛选条件中的实体类型或数值范围不正确，请明确品种、酒庄或区域。")
        if is_winery and (set(filters.active()) - {"region_id"} or parsed.scope == "last_results"):
            return QAResponse(status="clarification", intent=intent, text="酒庄目录支持按产区筛选，请调整查询条件。")
        if ((filters.price_min is not None or filters.price_max is not None)
                and not self.settings.price_enabled and not self.settings.display_price_enabled):
            return QAResponse(status="not_ready", intent=intent, effective_filters=filters,
                              text="价格筛选尚未启用。已保留预算条件，请启用已核验报价或系统展示价格后再查询。")

        scope_ids = previous.scope_ids if previous else None
        if parsed.scope == "last_results":
            scope_ids = state.last_results
            if not scope_ids:
                return QAResponse(status="clarification", text="当前没有可限定的上轮产品结果，请先查询产品。")
        continuing = previous is not None and filters == previous.filters and scope_ids == previous.scope_ids
        after_id = previous.result_ids[-1] if continuing and previous.result_ids else None
        default_size = (previous.page_size if previous else None) or self.settings.max_results
        limit = None if parsed.result_count == "all" else parsed.result_count or default_size
        query_limit = None if limit is None else limit + 1
        if continuing and not previous.has_more:
            rows = []
        elif is_winery:
            rows = self.facts.list_wineries(query_limit, filters.region_id, after_winery_id=after_id)
        else:
            rows = self.facts.filter_products(filters, scope_ids, query_limit, after_product_id=after_id)
            rows = [row for row in rows if matches_filters(row, filters)]

        page = ListPage(scope_ids=scope_ids, after_id=after_id, page_size=limit,
                        has_more=limit is not None and len(rows) > limit)
        if not rows:
            if after_id is not None:
                text = f"符合当前条件的{label}已全部列出。"
            elif is_winery:
                text = "当前系统未找到符合范围的正式记录。"
            else:
                text = "当前正式数据没有满足全部条件的记录，未自动放宽条件。"
            return QAResponse(status="empty", intent=intent, effective_filters=filters, text=text, list_page=page)

        displayed = rows[:limit]
        id_field = "winery_id" if is_winery else "product_id"
        return QAResponse(status="ok", intent=intent, effective_filters=filters, text="", list_page=page,
                          active_entity_ids=[row[id_field] for row in displayed],
                          wineries=displayed if is_winery else [], products=[] if is_winery else displayed)

    def _run(self, question: str, parsed: ParsedQuery, state: ConversationState, usage: TurnUsage) -> QAResponse:
        if parsed.intent == "clarify" or parsed.clarification:
            return QAResponse(status="clarification", intent="clarify", text=parsed.clarification or "请明确查询对象和条件。")
        refs, error = self._resolve(parsed, state)
        if error:
            return QAResponse(status="clarification", text=error)
        if parsed.intent in LIST_INTENTS:
            return self._list_results(parsed, state)
        product_ids = [r.entity_id for r in refs if r.entity_type == "Product"]
        winery_ids = [r.entity_id for r in refs if r.entity_type == "Winery"]
        if parsed.intent == "product_types":
            try:
                filters = self._filters(parsed, state)
                rows = self.facts.summarize_product_types(filters)
                if rows:
                    return QAResponse(status="ok", intent="product_types", text=self.answer.product_types(rows), effective_filters=filters)
            except ValueError:
                return QAResponse(status="clarification", intent=parsed.intent, text="当前汇总不支持该筛选条件，请调整提问。")
            return QAResponse(status="empty", intent=parsed.intent, text="当前系统未找到符合范围的正式记录。", effective_filters=filters)
        if parsed.intent in {"product", "winery"}:
            if (parsed.intent == "product" and len(product_ids) != 1) or (parsed.intent == "winery" and len(product_ids) + len(winery_ids) != 1):
                return QAResponse(status="clarification", text="请指定唯一的产品或酒庄名称；重名时补充年份、容量或 ID。")
            response = QAResponse(status="ok", text="", intent=parsed.intent, detail=parsed.detail)
            if product_ids:
                response.products = self.facts.products(product_ids)
                if parsed.intent == "winery":
                    winery_ids = [p["winery_id"] for p in response.products]
            if parsed.intent == "winery":
                response.wineries = self.facts.wineries(winery_ids)
            response.active_entity_ids = product_ids + winery_ids
            if not response.products and not response.wineries:
                response.status, response.text = "empty", "当前数据未收录该对象的详细资料。"
                return response
            if response.detail == "flavor":
                try:
                    response.product_flavors = self.knowledge.product_flavors(response.product_ids)
                except (BackendUnavailable, DataVersionError) as exc:
                    response.notices.append(f"酒款基础资料已返回，风味查询暂不可用。{exc}")
            self._related(response.active_entity_ids, response)
            return response
        self.knowledge.ensure_vector_ready()
        if self.embedding is None:
            raise KnowledgeNotReady("Embedding 模型未配置，知识语义问答尚未就绪。")
        usage.embedding_calls += 1
        vector = self.embedding.embed([question])[0]
        evidence = self.knowledge.search(vector, [r.entity_id for r in refs], parsed.category, min(self.settings.max_results, 5))
        if not evidence:
            return QAResponse(status="empty", intent="knowledge", text="当前可检索资料中未找到适用的知识证据。")
        # Chunk 中若提到产品，必须在事实库存在，不能以图中镜像替代 MySQL 产品。
        graph_entity_ids = {e for k in evidence for e in k.entity_ids}
        mysql_ids = {e.entity_id for e in self.facts.entities(list(graph_entity_ids))}
        evidence = [k for k in evidence if not any(e in graph_entity_ids - mysql_ids for e in k.entity_ids)]
        if not evidence:
            raise DataVersionError("图谱知识涉及当前 MySQL 中不存在的产品，已阻止展示。")
        return QAResponse(status="ok", intent="knowledge", text="", evidence=evidence,
                          active_entity_ids=[r.entity_id for r in refs])

    def _attach_sources(self, response: QAResponse) -> None:
        ids = [s for flavor in response.product_flavors or [] for s in flavor.source_ids]
        ids += [s for p in response.products + response.wineries for s in p.get("source_ids", [])]
        ids += [s for k in response.evidence for s in k.source_ids]
        ids += [g for p in response.products for grape in p.get("grape_varieties", []) for g in grape.get("source_ids", [])]
        ids += [p["eligible_price"]["source_id"] for p in response.products if p.get("eligible_price")]
        ids = list(dict.fromkeys(ids))
        response.sources = self.facts.sources(ids)
        if {s.source_id for s in response.sources} != set(ids):
            raise DataVersionError("回答存在缺失的来源登记，已阻止展示。")

    def close(self) -> None:
        self.facts.close()
        if self.knowledge is not self.facts:
            self.knowledge.close()
