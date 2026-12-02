import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient

from qa import Settings, __version__
from qa.router.web import create_app
from qa.router.web_sessions import ConversationStore


class WebApiTests(unittest.TestCase):
    def setUp(self):
        empty_directory = self.enterContext(TemporaryDirectory())
        app = create_app(Settings(backend="demo"), Path(empty_directory))
        self.client = self.enterContext(TestClient(app))

    def create_conversation(self):
        response = self.client.post("/api/conversations")
        self.assertEqual(response.status_code, 201)
        return response.json()["conversation_id"]

    def ask(self, conversation_id, question, request_id=None):
        return self.client.post("/api/ask", json={
            "conversation_id": conversation_id, "question": question, "request_id": request_id or str(uuid4()),
        })

    def test_health_and_ask_use_the_service_contract(self):
        self.assertEqual(self.client.get("/api/health").json(),
                         {"status": "ok", "backend": "demo", "version": __version__})
        result = self.ask(self.create_conversation(), "P001 多少钱？")
        self.assertEqual(result.status_code, 200)
        answer = result.json()["answer"]
        product, = answer["products"]
        self.assertEqual(product["product_id"], "P001")
        self.assertEqual(product["display_price"], {"amount": 298, "origin": "generated"})
        self.assertNotIn("raw_record", product)
        self.assertNotIn("null_fill", product)
        self.assertNotIn("product_page", answer)
        self.assertIsNone(answer["detail"])
        self.assertIsNone(answer["product_flavors"])
        self.assertTrue(answer["sources"])
        self.assertFalse(result.json()["has_more"])

    def test_flavor_and_citations_are_available_through_ask_api(self):
        conversation_id = self.create_conversation()
        for question in ("P046 的香气是什么？", "这款有什么香气？"):
            response = self.ask(conversation_id, question)
            self.assertEqual(response.status_code, 200)
            answer = response.json()["answer"]
            self.assertEqual((answer["intent"], answer["detail"]), ("product", "flavor"))
            self.assertEqual(answer["products"][0]["product_id"], "P046")
            self.assertEqual({row["label"] for row in answer["product_flavors"]}, {"深色莓果", "质地柔顺"})
            self.assertIn("S029", {source["source_id"] for source in answer["sources"]})
        answer = self.ask(conversation_id, "P001 的口感怎么样？").json()["answer"]
        self.assertEqual(answer["status"], "ok")
        self.assertEqual(answer["product_flavors"], [])
        self.assertIn("当前资料未收录该酒款的风味", answer["text"])

    def test_sessions_are_isolated_and_retries_do_not_advance_pagination(self):
        first_id = self.create_conversation()
        second_id = self.create_conversation()
        first = self.ask(first_id, "列出五款干红").json()
        self.assertTrue(first["has_more"])
        self.assertEqual(len(first["answer"]["products"]), 5)
        isolated = self.ask(second_id, "再列出十条").json()
        self.assertEqual(isolated["answer"]["status"], "clarification")

        request_id = str(uuid4())
        page = self.ask(first_id, "再列出十条", request_id).json()
        self.assertEqual(self.ask(first_id, "再列出十条", request_id).json(), page)
        conflict = self.ask(first_id, "再列出五条", request_id)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["detail"]["code"], "request_id_conflict")

        rest = self.ask(first_id, "把剩下的全部列出").json()
        self.assertFalse(rest["has_more"])
        self.assertEqual(len(rest["answer"]["products"]), 7)
        picked = self.ask(first_id, "第一款多少钱？").json()
        self.assertEqual(picked["answer"]["products"][0]["product_id"], rest["answer"]["products"][0]["product_id"])

    def test_winery_pagination_exposes_has_more_and_is_idempotent(self):
        conversation_id = self.create_conversation()
        first = self.ask(conversation_id, "有哪些酒庄").json()
        request_id = str(uuid4())
        second = self.ask(conversation_id, "再列出十家酒庄", request_id).json()
        self.assertEqual(self.ask(conversation_id, "再列出十家酒庄", request_id).json(), second)
        third = self.ask(conversation_id, "下一页").json()

        all_winery_ids = []
        for page, size, more in ((first, 10, True), (second, 10, True), (third, 2, False)):
            self.assertEqual(page["has_more"], more)
            self.assertEqual(page["answer"]["intent"], "winery_list")
            self.assertEqual(len(page["answer"]["wineries"]), size)
            self.assertNotIn("list_page", page["answer"])
            all_winery_ids.extend(row["winery_id"] for row in page["answer"]["wineries"])
        self.assertEqual(all_winery_ids, sorted(set(all_winery_ids)))

    def test_invalid_session_and_input_have_transport_errors(self):
        missing = self.ask(str(uuid4()), "介绍一下西鸽酒庄")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["detail"]["code"], "conversation_expired")
        conversation_id = self.create_conversation()
        self.assertEqual(self.ask(conversation_id, "酒" * 2001).status_code, 422)
        clarification = self.ask(conversation_id, "  ")
        self.assertEqual(clarification.status_code, 200)
        self.assertEqual(clarification.json()["answer"]["status"], "clarification")
        knowledge = self.ask(conversation_id, "葡萄酒怎么保存？")
        self.assertEqual(knowledge.json()["answer"]["status"], "not_ready")


class ConversationStoreTests(unittest.TestCase):
    def test_active_session_rejects_parallel_requests_and_is_not_evicted(self):
        sessions = ConversationStore(max_sessions=1)
        first_id = sessions.create()
        with sessions.use(first_id):
            with self.assertRaises(HTTPException) as busy:
                with sessions.use(first_id):
                    self.fail("同一会话不应同时被两个请求修改")
            self.assertEqual(busy.exception.status_code, 409)
            with self.assertRaises(HTTPException) as capacity:
                sessions.create()
            self.assertEqual(capacity.exception.status_code, 503)

        next_id = sessions.create()
        with self.assertRaises(HTTPException) as expired:
            with sessions.use(first_id):
                self.fail("最早的闲置会话应该被回收")
        self.assertEqual(expired.exception.status_code, 404)
        with sessions.use(next_id) as session:
            self.assertIsNone(session.state.current_topic)


if __name__ == "__main__":
    unittest.main()
