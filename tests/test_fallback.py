import json
import unittest
from unittest.mock import Mock, patch

import httpx

from qa.bootstrap import build_service
from qa.clients.contracts import SearchHit, WebPage
from qa.clients.web import DeepSeekWebSearch, PageText, public_address
from qa.core.config import Settings
from qa.core.deadline import QuestionTimeout
from qa.core.errors import BackendUnavailable
from qa.models.conversation import ConversationState
from qa.repository.mysql import MySQLRepository
from qa.router.web import web_answer
from qa.schemas.query import ParsedQuery, ProductFilters
from qa.schemas.response import KnowledgeChunk
from qa.service.answer import AnswerBuilder
from qa.service.chat import QAService
from qa.service.understand import QueryUnderstander
from qa.service.web_evidence import WebEvidenceLookup


def winery_plan(**updates):
    plan = {"backend": "mysql", "operation": "list_wineries", "fields": ["name", "region_name"], "limit": 3}
    return json.dumps({**plan, **updates})


class FallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo = build_service(Settings()).facts

    def setUp(self):
        self.model, self.search, self.reader = Mock(), Mock(), Mock()
        self.embedding = Mock()
        self.embedding.embed.return_value = [[0.1]]
        self.state = ConversationState()
        self.settings = Settings(backend="database", max_results=3, enable_db_fallback=True, enable_web_fallback=True)
        self.service = QAService(self.repo, self.repo, self.settings, QueryUnderstander(self.model),
                                 AnswerBuilder(self.model), self.embedding,
                                 web_lookup=WebEvidenceLookup(self.search, self.reader))

    def public_page(self, title="葡萄酒分类", text="葡萄酒按颜色可以分成红葡萄酒、白葡萄酒与桃红葡萄酒。"):
        hit = SearchHit("https://www.example.org/wine", title)
        self.search.search.return_value = [hit]
        self.reader.read.return_value = WebPage(hit.url, title, (text,), "示例机构", "2026-01-01")

    def test_clear_catalogues_use_rules_and_keep_product_pagination(self):
        wine = self.service.ask("有什么葡萄酒？", self.state)
        self.assertEqual((wine.status, wine.intent, len(wine.products)), ("ok", "filter", 3))
        page = self.service.ask("下一页", self.state)
        self.assertFalse(set(wine.product_ids) & set(page.product_ids))
        wineries = self.service.ask("有哪些酒庄？", self.state)
        self.assertEqual((wineries.status, wineries.intent, len(wineries.wineries)), ("ok", "winery_list", 3))
        self.assertTrue(wineries.sources)
        products = self.service.ask("西鸽酒庄有哪些酒？", self.state)
        self.assertEqual(products.intent, "filter")
        self.assertTrue(products.products)
        self.assertTrue(all(row["winery_id"] == "W001" for row in products.products))
        detail = self.service.ask("介绍一下西鸽酒庄", self.state)
        self.assertEqual((detail.intent, detail.wineries[0]["winery_id"]), ("winery", "W001"))
        summary = self.service.ask("你们收录了哪些类型的葡萄酒？", self.state)
        self.assertEqual((summary.status, summary.intent), ("ok", "product_types"))
        self.assertTrue(all(label in summary.text for label in ("颜色", "甜度", "是否起泡")))
        self.model.complete_json.assert_not_called()
        self.search.search.assert_not_called()

    def test_model_repairs_object_mismatch_without_executing_wrong_query(self):
        self.model.complete_json.return_value = winery_plan()
        with patch.object(self.service.understander.rules, "analyze", return_value=ParsedQuery(intent="filter")), \
                patch.object(self.repo, "filter_products", side_effect=AssertionError("wrong object")):
            answer = self.service.ask("有哪些酒庄？", self.state)
        self.assertEqual((answer.status, answer.origin, answer.intent), ("ok", "database_fallback", "winery_list"))
        self.assertEqual(len(answer.wineries), 3)
        self.model.complete_json.assert_called_once()
        self.search.search.assert_not_called()

    def test_unrecognized_directory_is_planned_from_schema(self):
        self.model.complete_json.return_value = winery_plan()
        answer = self.service.ask("能看看本系统收录的酒庄名录吗？", self.state)
        self.assertEqual((answer.status, answer.origin), ("ok", "database_fallback"))
        prompt = json.loads(self.model.complete_json.call_args.args[0][1]["content"])
        self.assertIn("list_wineries", prompt["operations"])
        self.assertEqual(prompt["candidates"], [])

    def test_model_can_resume_a_list_for_an_unclear_follow_up(self):
        first = self.service.ask("列出两家酒庄", self.state)
        self.model.complete_json.return_value = winery_plan(next_page=True, limit=None)
        second = self.service.ask("刚才列表尚未呈现的部分呢", self.state)
        expected = self.repo.list_wineries(None)
        self.assertEqual((second.status, second.origin), ("ok", "database_fallback"))
        self.assertEqual(first.wineries + second.wineries, expected[:4])
        self.model.complete_json.assert_called_once()
        self.search.search.assert_not_called()

    def test_reject_invalid_fields_limits_and_condition_loss_before_query(self):
        for plan, filters in ((winery_plan(fields=["raw_record"]), ProductFilters()),
                              (winery_plan(limit=4), ProductFilters()),
                              (winery_plan(), ProductFilters(volume_ml=750))):
            with self.subTest(plan=plan), patch.object(self.service.understander.rules, "analyze",
                    return_value=ParsedQuery(intent="filter", filters=filters)), patch.object(self.repo, "list_wineries") as read:
                self.model.complete_json.return_value = plan
                answer = self.service.ask("有哪些酒庄？", self.state)
                self.assertEqual(answer.status, "clarification")
                read.assert_not_called()
        self.search.search.assert_not_called()

    def test_successful_empty_and_ambiguous_queries_do_not_trigger_web(self):
        empty = self.service.ask("找几款7500毫升的干红", self.state)
        self.assertEqual((empty.status, empty.effective_filters.volume_ml), ("empty", 7500))
        ambiguous = self.service.ask("这款有什么香气？", ConversationState())
        self.assertEqual(ambiguous.status, "clarification")
        self.search.search.assert_not_called()
        self.model.complete_json.assert_not_called()

    def test_database_execution_timeout_is_reported_without_searching_for_local_records(self):
        self.model.complete_json.return_value = winery_plan()
        with patch.object(self.repo, "list_wineries", side_effect=QuestionTimeout()):
            answer = self.service.ask("能看看本系统收录的酒庄名录吗？", self.state)
        self.assertEqual(answer.status, "error")
        self.assertIn("已超时", answer.text)
        self.search.search.assert_not_called()

    def test_unrelated_local_knowledge_is_not_used_as_an_answer(self):
        unrelated = KnowledgeChunk(knowledge_id="Kx", title="酒杯", text="按杯型选择酒杯。", fact_scope="通用知识",
                                   category="wine_basics", entity_ids=[], source_ids=[])
        self.model.complete_json.return_value = json.dumps({"backend": "neo4j", "operation": "search_wine_knowledge",
                                                              "fields": ["text"], "limit": 3, "category": "wine_basics"})
        self.search.search.return_value = []
        with patch.object(self.repo, "ensure_vector_ready"), patch.object(self.repo, "search", return_value=[unrelated]):
            answer = self.service.ask("有哪些种类的葡萄酒？", self.state)
        self.assertEqual((answer.status, answer.evidence), ("empty", []))
        self.model.complete_json.assert_called_once()
        self.search.search.assert_called_once()

    def test_web_after_local_attempts_preserves_sources_and_conversation(self):
        original = self.service.ask("有什么葡萄酒？", self.state)
        self.public_page()

        def model_result(messages):
            payload = json.loads(messages[1]["content"])
            if "operations" in payload:
                return json.dumps({"backend": "neo4j", "operation": "search_wine_knowledge", "fields": ["knowledge_id", "text"],
                                   "limit": 3, "category": "wine_basics"})
            source_id = payload["evidence"][0]["knowledge_id"]
            return json.dumps({"claims": [{"text": "按颜色区分时有红、白和桃红葡萄酒。", "knowledge_ids": [source_id]}]})

        self.model.complete_json.side_effect = model_result
        with patch.object(self.repo, "ensure_vector_ready"), patch.object(self.repo, "search", return_value=[]) as local_search:
            answer = self.service.ask("有哪些种类的葡萄酒？", self.state)
        self.assertEqual((answer.status, answer.origin), ("ok", "web_fallback"))
        self.assertIn("公开网页资料", answer.text)
        self.assertEqual(self.model.complete_json.call_count, 2)
        local_search.assert_called_once()
        self.search.search.assert_called_once()
        self.reader.read.assert_called_once()
        self.assertEqual(answer.evidence[0].source_ids, [answer.sources[0].source_id])
        source = web_answer(answer).model_dump()["answer"]["sources"][0]
        self.assertEqual(source["evidence_form"], "public_web")
        self.assertIsNotNone(source["retrieved_at"])
        follow_up = self.service.ask("第二款有什么香气？", self.state)
        self.assertEqual(follow_up.product_ids, original.product_ids[1:2])

    def test_outage_uses_public_evidence_only_for_public_questions(self):
        self.public_page(title="西鸽酒庄介绍", text="西鸽酒庄位于宁夏贺兰山东麓的青铜峡鸽子山产区。")
        self.model.complete_json.return_value = '{"claims":[{"text":"不可信的地址","knowledge_ids":["outside"]}]}'
        with patch.object(self.repo, "ensure_ready", side_effect=BackendUnavailable("连接失败")):
            directory = self.service.ask("有哪些酒庄？", self.state)
            address = self.service.ask("西鸽酒庄在哪里？", self.state)
        self.assertEqual(directory.status, "error")
        self.assertEqual((address.status, address.origin), ("ok", "web_fallback"))
        self.assertIn("本地资料暂无法核对", address.text)
        self.assertIn("青铜峡", address.text)
        self.assertNotIn("不可信的地址", address.text)
        self.search.search.assert_called_once()

    def test_irrelevant_web_pages_are_bounded_and_never_answer(self):
        self.search.search.return_value = [SearchHit(f"https://example.org/{i}", "不相关网页") for i in range(5)]
        self.reader.read.side_effect = lambda hit: WebPage(hit.url, hit.title, ("这个酒庄位于其他地区，与本问题没有关系。",))
        with patch.object(self.repo, "ensure_ready", side_effect=BackendUnavailable("连接失败")):
            answer = self.service.ask("西鸽酒庄在哪里？", self.state)
        self.assertEqual(answer.status, "error")
        self.assertEqual(self.reader.read.call_count, 3)
        self.model.complete_json.assert_not_called()

    def test_mysql_queries_use_bound_values_and_include_type_eligibility(self):
        mysql = MySQLRepository(self.settings, self.repo.dataset)
        with patch.object(mysql, "_read", return_value=[]) as read:
            mysql.list_wineries(3, "REG_TEST")
            sql, params = read.call_args.args
            self.assertIn("WHERE w.region_id = %s", sql)
            self.assertEqual(params, ("REG_TEST", 3))
            mysql.summarize_product_types(ProductFilters(color="red"))
            sql, params = read.call_args.args
            self.assertIn("GROUP BY value", sql)
            self.assertIn("field_filter_eligibility", sql)
            self.assertEqual(params, ["red"])


class DeepSeekSearchTests(unittest.TestCase):
    def test_search_uses_official_endpoint_and_existing_bearer_auth(self):
        def send(request):
            self.assertEqual(str(request.url), "https://api.deepseek.com/v1/tools/search")
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.headers["Authorization"], "Bearer test-key")
            self.assertEqual(json.loads(request.content), {"query": "葡萄酒 分类", "count": 5, "need_content": False})
            return httpx.Response(200, json={"results": [{"title": "葡萄酒分类", "url": "https://example.org/wine"}]})

        mock_client = httpx.Client(transport=httpx.MockTransport(send))
        with patch("httpx.Client", return_value=mock_client):
            hits = DeepSeekWebSearch("test-key").search("葡萄酒 分类", 5)
        self.assertEqual(hits, [SearchHit("https://example.org/wine", "葡萄酒分类")])

    def test_bootstrap_reuses_official_key_and_does_not_forward_proxy_keys(self):
        settings = Settings(enable_web_fallback=True, llm_base_url="https://api.deepseek.com/v1",
                            llm_model="deepseek-flash", llm_api_key="test-key")
        with patch.object(DeepSeekWebSearch, "__init__", return_value=None) as search_client:
            self.assertIsNotNone(build_service(settings).web_lookup)
            search_client.assert_called_once_with("test-key")
        with self.assertLogs("qa.bootstrap", level="WARNING"):
            service = build_service(settings.model_copy(update={"llm_base_url": "https://gateway.example.org"}))
        self.assertIsNone(service.web_lookup)


class PublicPageTests(unittest.TestCase):
    @patch("qa.clients.web.socket.getaddrinfo")
    def test_page_reader_requires_public_dns_results_and_default_ports(self, resolve):
        def address(ip):
            return (None, None, None, None, (ip, 443))

        resolve.return_value = [address("1.1.1.1")]
        self.assertEqual(public_address("https://example.org/test"), ("example.org", 443, "1.1.1.1"))
        resolve.return_value.append(address("127.0.0.1"))
        with self.assertRaises(ValueError):
            public_address("https://example.org/test")
        for url in ("file:///term", "https://user@example.org/", "https://example.org:8080/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                public_address(url)

    def test_html_keeps_evidence_text_and_metadata(self):
        parser = PageText()
        parser.feed('<head><title>西鸽酒庄</title><meta property="og:site_name" content="来源">'
                    '<meta property="article:published_time" content="2026-01-01T00:00:00Z"></head>'
                    '<nav>导航</nav><script>alert(1)</script><article><p>西鸽酒庄位于青铜峡。</p></article>')
        self.assertEqual(parser.blocks, ["西鸽酒庄位于青铜峡。"])
        self.assertEqual((parser.title, parser.publisher, parser.published_at), ("西鸽酒庄", "来源", "2026-01-01"))
