"""围绕筛选合规、指代、会话隔离和证据边界的回归用例。"""

import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from pydantic import ValidationError

from qa import ConversationState, Settings, build_service
from qa.core.errors import BackendUnavailable, DataVersionError, ModelError
from qa.db.snapshot import runtime_dataset
from qa.models.product_rules import eligible_price, matches_filters
from qa.models.vector import validate_vector
from qa.repository.demo import DemoRepository
from qa.repository.mysql import compile_product_query
from qa.repository.neo4j import Neo4jRepository
from qa.schemas import KnowledgeChunk, ProductFilters
from qa.service.answer import AnswerBuilder
from qa.service.chat import QAService
from qa.service.understand import QueryUnderstander


class BackendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.settings = Settings()
        cls.dataset = runtime_dataset(cls.settings)

    def setUp(self):
        self.repo = DemoRepository(self.dataset, self.settings)
        self.service = QAService(self.repo, self.repo, self.settings)
        self.state = ConversationState()

    def test_filter_inheritance_and_ordinal_use_actual_display_order(self):
        first = self.service.ask("找几款750毫升的干红", self.state)
        self.assertEqual(first.status, "ok")
        self.assertEqual(len(first.products), 9)
        second = self.service.ask("要含赤霞珠的", self.state)
        self.assertEqual(second.status, "ok")
        self.assertEqual(second.effective_filters.volume_ml, 750)
        self.assertEqual(second.effective_filters.color, "red")
        target = second.products[1]
        third = self.service.ask("第二款是哪家酒庄的？", self.state)
        self.assertEqual(third.status, "ok")
        self.assertEqual(third.products[0]["product_id"], target["product_id"])
        self.assertEqual(third.wineries[0]["winery_id"], target["winery_id"])

    def test_product_list_uses_default_explicit_count_or_all(self):
        expected = [row["product_id"] for row in self.repo.filter_products(ProductFilters(), None, None)]
        self.assertGreater(len(expected), 20)
        for question, count in (("列出葡萄酒", 10), ("列出五条", 5), ("找20款葡萄酒", 20),
                                ("列出全部葡萄酒", len(expected))):
            with self.subTest(question=question):
                response = self.service.ask(question, ConversationState())
                self.assertEqual(response.product_ids, expected[:count])

    def test_next_page_preserves_filters_and_display_order_until_exhausted(self):
        expected = [row["product_id"] for row in self.repo.filter_products(
            ProductFilters(color="red", sweetness="dry"), None, None)]
        self.assertGreater(len(expected), 15)
        first = self.service.ask("列出五款干红", self.state)
        second = self.service.ask("再列出十条", self.state)
        rest = self.service.ask("把剩下的全部列出", self.state)
        self.assertEqual(first.product_ids, expected[:5])
        self.assertEqual(second.product_ids, expected[5:15])
        self.assertEqual(rest.product_ids, expected[15:])
        self.assertEqual(rest.effective_filters, first.effective_filters)
        end = self.service.ask("下一页", self.state)
        self.assertEqual(end.status, "empty")
        self.assertIn("已全部列出", end.text)
        self.assertEqual(self.state.last_results, rest.product_ids)
        detail = self.service.ask("第一款是哪家酒庄的？", self.state)
        self.assertEqual(detail.product_ids, rest.product_ids[:1])

    def test_next_page_stays_within_original_result_subset(self):
        first = self.service.ask("列出五款葡萄酒", self.state)
        narrowed = self.service.ask("在这几款中列出2条", self.state)
        second = self.service.ask("再列2条", self.state)
        rest = self.service.ask("列出剩下的全部", self.state)
        self.assertEqual(narrowed.product_ids, first.product_ids[:2])
        self.assertEqual(second.product_ids, first.product_ids[2:4])
        self.assertEqual(rest.product_ids, first.product_ids[4:])
        self.assertEqual(self.service.ask("再列五条", ConversationState()).status, "clarification")

    def test_winery_pages_use_context_and_do_not_call_the_model(self):
        model = Mock()
        service = QAService(self.repo, self.repo, self.settings, understander=QueryUnderstander(model))
        expected = [row["winery_id"] for row in self.repo.list_wineries(None)]
        first = service.ask("有哪些酒庄", self.state)
        second = service.ask("再列出十家酒庄", self.state)
        third = service.ask("下一页", self.state)
        for response, ids, more in ((first, expected[:10], True), (second, expected[10:20], True), (third, expected[20:], False)):
            self.assertEqual((response.status, response.intent), ("ok", "winery_list"))
            self.assertEqual([row["winery_id"] for row in response.wineries], ids)
            self.assertEqual(response.list_page.has_more, more)
        end = service.ask("继续", self.state)
        self.assertEqual(end.status, "empty")
        self.assertIn("酒庄已全部列出", end.text)
        self.assertEqual(self.state.lists["winery_list"].result_ids, expected[20:])
        model.complete_json.assert_not_called()

    def test_pages_resume_by_type_and_survive_detail_questions(self):
        expected_products = [row["product_id"] for row in self.repo.filter_products(
            ProductFilters(color="red", sweetness="dry"), None, None)]
        expected_wineries = [row["winery_id"] for row in self.repo.list_wineries(None)]
        self.service.ask("列出四款干红", self.state)
        self.service.ask("列出两家酒庄", self.state)
        self.service.ask("西鸽酒庄在哪里？", self.state)
        wineries = self.service.ask("下一页", self.state)
        self.assertEqual([row["winery_id"] for row in wineries.wineries], expected_wineries[2:4])
        products = self.service.ask("再给我五款", self.state)
        self.assertEqual(products.product_ids, expected_products[4:9])
        products = self.service.ask("继续", self.state)
        self.assertEqual(products.product_ids, expected_products[9:14])
        wineries = self.service.ask("下一页酒庄列表", self.state)
        self.assertEqual([row["winery_id"] for row in wineries.wineries], expected_wineries[4:6])

    def test_winery_pages_keep_region_and_can_list_all_remaining(self):
        region_id = next(row["region_id"] for row in self.repo.list_wineries(None)
                         if row["region_id"] and len(self.repo.list_wineries(None, row["region_id"])) > 1)
        expected = self.repo.list_wineries(None, region_id)
        name = expected[0]["region_name"]
        first = self.service.ask(f"列出{name}的一家酒庄", self.state)
        self.assertEqual([row["winery_id"] for row in first.wineries], [expected[0]["winery_id"]])
        rest = self.service.ask("把剩下的全部列出", self.state)
        self.assertEqual(rest.wineries, expected[1:])
        self.assertFalse(rest.list_page.has_more)
        self.assertEqual(rest.effective_filters.region_id, region_id)
        self.state.reset()
        self.assertEqual(self.service.ask("下一页", self.state).status, "clarification")

    def test_new_filters_restart_the_list_and_model_cannot_discard_explicit_paging(self):
        class IgnoresPaging:
            def complete_json(self, messages):
                return '{"intent":"filter"}'

        service = QAService(self.repo, self.repo, self.settings, understander=QueryUnderstander(IgnoresPaging()))
        first = service.ask("列出5条", self.state)
        second = service.ask("再列出10条", self.state)
        self.assertEqual(len(first.products), 5)
        self.assertEqual(len(second.products), 10)
        self.assertTrue(set(first.product_ids).isdisjoint(second.product_ids))
        changed = service.ask("再列出5款干白", self.state)
        expected = service.ask("列出5款干白", ConversationState())
        self.assertEqual(changed.product_ids, expected.product_ids)
        self.assertEqual(changed.effective_filters.color, "white")

    def test_remove_volume_and_reset_do_not_affect_other_sessions(self):
        other = ConversationState()
        self.service.ask("找几款750毫升的干红", self.state)
        response = self.service.ask("容量不限", self.state)
        self.assertIsNone(response.effective_filters.volume_ml)
        self.assertEqual(response.effective_filters.color, "red")
        self.assertEqual(other.last_results, [])
        self.assertEqual(other.messages, [])
        self.state.reset()
        self.assertEqual(self.state.context()["filters"], {})
        self.assertEqual(self.state.last_results, [])

    def test_budget_is_not_silently_removed_on_next_turn(self):
        response = self.service.ask("找几款不超过100元的干红", self.state)
        self.assertEqual(response.status, "empty")
        self.assertEqual(response.products, [])
        following = self.service.ask("要含赤霞珠的", self.state)
        self.assertEqual(following.status, "empty")
        self.assertEqual(following.effective_filters.price_max, 100)

    def test_unknown_field_is_not_treated_as_match(self):
        product = deepcopy(self.dataset.tables["products"][0])
        product["field_filter_eligibility"]["volume_ml"] = False
        self.assertFalse(matches_filters(product, ProductFilters(volume_ml=750)))
        product["volume_ml"] = None
        self.assertFalse(matches_filters(product, ProductFilters(volume_ml=750)))

    def test_contains_grape_does_not_prove_one_hundred_percent(self):
        product = deepcopy(self.dataset.tables["products"][0])
        grape = product["grape_varieties"][0]["entity_id"]
        product["grapes_complete"] = False
        product["grape_varieties"][0]["proportion_pct"] = None
        self.assertTrue(matches_filters(product, ProductFilters(grape_id=grape)))
        self.assertFalse(matches_filters(product, ProductFilters(grape_id=grape, grape_only=True)))

    def test_unconfigured_knowledge_clears_unrelated_filter_context(self):
        self.service.ask("找750毫升干红", self.state)
        response = self.service.ask("什么是单宁？", self.state)
        self.assertEqual(response.status, "not_ready")
        self.assertEqual(response.evidence, [])
        self.assertEqual(self.state.current_topic, "knowledge")
        self.assertEqual(self.state.filters.active(), {})

    def test_ambiguous_alias_and_ambiguous_pronoun_require_clarification(self):
        ambiguous = self.service.ask("介绍一下摩塞尔", self.state)
        self.assertEqual(ambiguous.status, "clarification")
        self.service.ask("找750毫升干红", self.state)
        response = self.service.ask("这款是哪家酒庄的？", self.state)
        self.assertEqual(response.status, "clarification")

    def test_explicit_flavor_questions_use_product_route_without_model(self):
        model = Mock()
        service = QAService(self.repo, self.repo, self.settings, understander=QueryUnderstander(model))
        for question in ("P046 有什么香气？", "P046 的香气是什么？", "Jiajuan Marselan 闻起来怎样？"):
            with self.subTest(question=question):
                result = service.ask(question, ConversationState())
                self.assertEqual((result.status, result.intent, result.detail), ("ok", "product", "flavor"))
                self.assertEqual(result.product_ids, ["P046"])
                self.assertEqual(result.product_flavors, self.repo.product_flavors(["P046", "P001"]))
                self.assertEqual({(row.label, tuple(row.source_ids)) for row in result.product_flavors},
                                 {("深色莓果", ("S029",)), ("质地柔顺", ("S029",))})
                self.assertIn("S029", {source.source_id for source in result.sources})
                self.assertIn("深色莓果 [S029]", result.text.split("\n\n", 1)[0])
        model.complete_json.assert_not_called()

    def test_flavor_relation_citation_is_collected_without_other_evidence(self):
        product, = self.repo.products(["P046"])
        product.update(source_ids=[], grape_varieties=[])
        with (
            patch.object(self.repo, "products", return_value=[product]),
            patch.object(self.repo, "related", return_value=[]),
        ):
            result = self.service.ask("P046 有什么香气？", self.state)
        self.assertEqual([source.source_id for source in result.sources], ["S029"])

    def test_flavor_followups_resolve_single_reference_and_ordinal(self):
        response = self.service.ask("这款有什么香气？", self.state)
        self.assertEqual(response.status, "clarification")
        self.assertIn("酒名", response.text)
        self.service.ask("P046", self.state)
        response = self.service.ask("这款酒有什么香气？", self.state)
        self.assertEqual((response.detail, response.product_ids), ("flavor", ["P046"]))
        product_list = self.service.ask("列出两款干红", self.state)
        self.assertEqual(self.service.ask("这款有什么香气？", self.state).status, "clarification")
        response = self.service.ask("第二款口感怎么样？", self.state)
        self.assertEqual((response.detail, response.product_ids), ("flavor", product_list.product_ids[1:2]))

    def test_flavor_distinguishes_missing_records_from_graph_failure(self):
        empty = self.service.ask("P001 的口感怎么样？", self.state)
        self.assertEqual((empty.status, empty.intent, empty.detail), ("ok", "product", "flavor"))
        self.assertEqual(empty.product_ids, ["P001"])
        self.assertEqual(empty.product_flavors, [])
        self.assertIn("当前资料未收录该酒款的风味", empty.text)
        for exception in (BackendUnavailable("图谱连接失败。"), DataVersionError("图谱快照不一致。")):
            with self.subTest(exception=exception):
                with patch.object(self.repo, "product_flavors", side_effect=exception) as graph_query:
                    result = self.service.ask("P046 有什么香气？", self.state)
                graph_query.assert_called_once_with(["P046"])
                self.assertEqual((result.status, result.detail, result.product_ids), ("ok", "flavor", ["P046"]))
                self.assertIsNone(result.product_flavors)
                self.assertIn("Jiajuan Marselan", result.text)
                self.assertTrue(any("风味查询暂不可用" in notice for notice in result.notices))
                self.assertNotIn("当前资料未收录", result.text)

    def test_flavor_does_not_capture_knowledge_filter_or_recommendation(self):
        for question, status, intent in (("单宁是什么？", "not_ready", "knowledge"),
                                         ("列出 5 款干红", "ok", "filter"),
                                         ("推荐几款有果香的干红", "ok", "filter")):
            with self.subTest(question=question):
                result = self.service.ask(question, ConversationState())
                self.assertEqual((result.status, result.intent), (status, intent))
                self.assertIsNone(result.detail)
                self.assertIsNone(result.product_flavors)

    def test_neo4j_flavor_batch_distinguishes_missing_product_and_missing_flavor(self):
        repo = Neo4jRepository(self.settings, self.dataset)
        empty_row = {"product_id": "P001", "flavor_id": None, "label": None, "source_ids": None}
        expected = self.repo.product_flavors(["P046", "P001"])
        with patch.object(repo, "_read", return_value=[empty_row, *(row.model_dump() for row in expected)]) as read:
            self.assertEqual(repo.product_flavors([]), [])
            read.assert_not_called()
            self.assertEqual(repo.product_flavors(["P046", "P001"]), expected)
            self.assertEqual(read.call_args.kwargs, {"product_ids": ["P046", "P001"]})
        self.assertEqual(self.repo.product_flavors([]), [])
        with patch.object(repo, "_read", return_value=[]):
            with self.assertRaises(DataVersionError):
                repo.product_flavors(["P001"])
        with patch.object(repo, "_read", return_value=[{**expected[0].model_dump(), "source_ids": []}]):
            with self.assertRaises(DataVersionError):
                repo.product_flavors(["P046"])

    def test_empty_last_results_never_mean_search_everything(self):
        response = self.service.ask("在这几款中选干红", self.state)
        self.assertEqual(response.status, "clarification")
        self.assertEqual(response.products, [])

    def test_contract_rejects_query_fields_and_invalid_numbers(self):
        for values in ({"order_by": "DROP TABLE product"}, {"volume_ml": -750}, {"price_min": 200, "price_max": 100}, {"alcohol_max": float("nan")}):
            with self.assertRaises(ValidationError):
                ProductFilters(**values)
        query, params = compile_product_query(ProductFilters(winery_id="W001"), ["P001' OR 1=1 --"], 10)
        self.assertNotIn("OR 1=1", query)
        self.assertIn("P001' OR 1=1 --", params)

    def test_old_or_mismatched_price_is_not_eligible(self):
        settings = self.settings.model_copy(update={"price_enabled": True})
        now = datetime.now(timezone.utc)
        product = {"record_scope": "specific_variant", "vintage_status": "specified", "volume_ml": 750,
                   "field_filter_eligibility": {"volume_ml": True}}
        quote = {"current_retail_eligible": True, "strict_price_filter_eligible": True, "conflict": False,
                 "currency": "CNY", "unit": "bottle", "pack_quantity": 1, "amount_min": 100, "amount_max": 100,
                 "verified_at": now.isoformat()}
        self.assertTrue(eligible_price(quote, product, settings, now))
        for changes in ({"verified_at": (now - timedelta(days=31)).isoformat()}, {"unit": "box"}, {"currency": "USD"}, {"conflict": True}):
            self.assertFalse(eligible_price({**quote, **changes}, product, settings, now))

    def test_vector_dimensions_and_values_are_validated(self):
        for vector in ([0, 0], [float("nan"), 1], [1], [True, 1]):
            with self.assertRaises(ModelError):
                validate_vector(vector, 2)

    def test_foreign_or_fabricated_citations_fall_back_to_evidence(self):
        class WrongModel:
            def complete_json(self, messages):
                return '{"claims":[{"text":"这是虚构内容","knowledge_ids":["FOREIGN"]}]}'

        evidence = KnowledgeChunk(knowledge_id="K1", title="储存", text="资料说明应避光储存。", fact_scope="一般储存建议",
                                  category="storage", entity_ids=[], source_ids=["S1"])
        text, used, notices = AnswerBuilder(WrongModel()).knowledge("如何储存？", [evidence])
        self.assertIn(evidence.text, text)
        self.assertNotIn("虚构内容", text)
        self.assertEqual(used, [evidence])
        self.assertTrue(notices)

    def test_snapshot_mismatch_blocks_service_construction(self):
        with self.assertRaises(DataVersionError):
            build_service(self.settings.model_copy(update={"snapshot": "0" * 64}))


if __name__ == "__main__":
    unittest.main()

