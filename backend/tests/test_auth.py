import unittest
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app.services.session_archive import SessionArchive

from fastapi.testclient import TestClient

from app.main import app
from app.security import AuthService


class AuthServiceTest(unittest.TestCase):
    def test_conversation_list_is_scoped_and_returns_summaries(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "archive.db"
            archive = SessionArchive(path)
            archive.save_turn("a", "demo_admin:old", "旧问题", {}, {}, "demo_admin")
            archive.save_turn("b", "demo_admin:new", "新问题", {}, {}, "demo_admin")
            archive.save_turn("c", "demo_current_sales:sales", "销售问题", {}, {}, "demo_current_sales")
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE session_metadata SET updated_at = '2024-01-01 00:00:00' WHERE session_id = ?", ("demo_admin:old",))
                db.execute("UPDATE session_metadata SET updated_at = '2024-02-01 00:00:00' WHERE session_id = ?", ("demo_admin:new",))
            archive = SessionArchive(path)
            with patch("app.api.routes.service.context.archive", archive), TestClient(app) as client:
                self.assertEqual(client.get("/api/conversations").status_code, 401)
                admin = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()["access_token"]
                sales = client.post("/api/auth/login", json={"username": "sales", "password": "sales123"}).json()["access_token"]
                response = client.get("/api/conversations", headers={"Authorization": f"Bearer {admin}"})
                self.assertEqual(response.status_code, 200)
                items = response.json()
                self.assertEqual([item["id"] for item in items], ["new", "old"])
                self.assertEqual(set(items[0]), {"id", "title", "updatedAt"})
                self.assertEqual([item["id"] for item in client.get("/api/conversations", headers={"Authorization": f"Bearer {sales}"}).json()], ["sales"])
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("DELETE FROM session_metadata WHERE user_id = ?", ("demo_current_sales",))
                self.assertEqual(client.get("/api/conversations", headers={"Authorization": f"Bearer {sales}"}).json(), [])

    def test_conversation_detail_restores_metadata_and_is_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "archive.db"
            archive = SessionArchive(path)
            archive.save_turn("a", "demo_admin:private", "问题一", {"fields": [1]}, {"task_id": "a"}, "demo_admin")
            archive.save_turn("b", "demo_admin:private", "问题二", {"fields": [2]}, {"task_id": "b"}, "demo_admin")
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE session_metadata SET title = ?, workspace_json = ? WHERE session_id = ?", ("更新标题", '{"fields": [3]}', "demo_admin:private"))
            archive = SessionArchive(path)
            with patch("app.api.routes.service.context.archive", archive), TestClient(app) as client:
                self.assertEqual(client.get("/api/conversations/private").status_code, 401)
                admin = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()["access_token"]
                sales = client.post("/api/auth/login", json={"username": "sales", "password": "sales123"}).json()["access_token"]
                headers = {"Authorization": f"Bearer {admin}"}
                response = client.get("/api/conversations/private", headers=headers)
                self.assertEqual(response.status_code, 200)
                detail = response.json()
                self.assertEqual(detail["title"], "更新标题")
                self.assertEqual(detail["workspace"], {"fields": [3]})
                self.assertEqual([turn["query"] for turn in detail["turns"]], ["问题一", "问题二"])
                self.assertEqual([turn["result"]["task_id"] for turn in detail["turns"]], ["a", "b"])
                self.assertEqual(client.get("/api/conversations/private", headers={"Authorization": f"Bearer {sales}"}).status_code, 404)
                self.assertEqual(client.get("/api/conversations/missing", headers=headers).status_code, 404)

    def test_workspace_update_is_validated_scoped_and_persistent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "archive.db"
            archive = SessionArchive(path)
            archive.save_turn("a", "demo_admin:chat", "问题", {"fields": []}, {"task_id": "a"}, "demo_admin")
            payload = {"schema_fields": [{"name": "region", "aggregation": "group"}], "analysis_table_ids": ["a"]}
            with patch("app.api.routes.service.context.archive", archive), TestClient(app) as client:
                self.assertEqual(client.put("/api/conversations/chat/workspace", json=payload).status_code, 401)
                admin = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()["access_token"]
                sales = client.post("/api/auth/login", json={"username": "sales", "password": "sales123"}).json()["access_token"]
                admin_headers = {"Authorization": f"Bearer {admin}"}
                sales_headers = {"Authorization": f"Bearer {sales}"}
                self.assertEqual(client.put("/api/conversations/chat/workspace", json=payload, headers=sales_headers).status_code, 404)
                self.assertEqual(client.put("/api/conversations/missing/workspace", json=payload, headers=admin_headers).status_code, 404)
                self.assertEqual(client.put("/api/conversations/chat/workspace", json={"schema_fields": [{"name": "x", "aggregation": "invalid"}]}, headers=admin_headers).status_code, 422)
                self.assertEqual(client.put("/api/conversations/chat/workspace", json=payload, headers=admin_headers).status_code, 200)
            restored = SessionArchive(path)
            detail = restored.conversation_detail("demo_admin", "chat")
            self.assertEqual(detail["workspace"]["schema_fields"][0]["name"], "region")
            self.assertEqual(detail["workspace"]["analysis_table_ids"], ["a"])
            self.assertEqual(restored.load_turns()[0]["workspace"], {"fields": []})
            self.assertEqual(detail["turns"], [{"query": "问题", "result": {"task_id": "a"}}])

    def test_delete_conversation_requires_owner_and_deletes_archive(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "archive.db"
            archive = SessionArchive(path)
            archive.save_turn("delete-test", "demo_admin:delete-test", "q", {}, {}, "demo_admin")
            archive.save_message("demo_admin:delete-test", "user", "q")
            archive.save_summary("demo_admin:delete-test", "summary", {"delete-test"})
            with patch("app.api.routes.service.context.archive", archive), TestClient(app) as client:
                self.assertEqual(client.delete("/api/conversations/delete-test").status_code, 401)
                admin = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()["access_token"]
                sales = client.post("/api/auth/login", json={"username": "sales", "password": "sales123"}).json()["access_token"]
                self.assertEqual(client.delete("/api/conversations/delete-test", headers={"Authorization": f"Bearer {sales}"}).status_code, 404)
                response = client.delete("/api/conversations/delete-test", headers={"Authorization": f"Bearer {admin}"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"deleted": True})
                self.assertEqual(client.delete("/api/conversations/delete-test", headers={"Authorization": f"Bearer {admin}"}).status_code, 404)
            restored = SessionArchive(path)
            self.assertEqual(restored.load_turns(), [])
            self.assertEqual(restored.load_messages("demo_admin:delete-test"), [])
            self.assertEqual(restored.load_summaries(), [])
            self.assertIsNone(restored.conversation_detail("demo_admin", "delete-test"))

    def test_expired_clarification_is_visible_and_cannot_resume(self) -> None:
        from app.config import Settings
        from app.models import QueryResult, Clarification, ClarificationOption
        from app.services.session_context import SessionContext
        with tempfile.TemporaryDirectory() as directory:
            config = Settings(session_archive_enabled=True, session_archive_path=str(Path(directory) / "sessions.db"), short_term_summary_enabled=False)
            first = SessionContext(None, config)
            result = QueryResult(task_id="pending", status="waiting_clarification", route="database_query", message="需要澄清", clarification=Clarification(question="请选择", reason="不明确", options=[ClarificationOption(id="one", label="一个", description="选项")]))
            first.remember("demo_admin:chat", result, "原问题", {}, "demo_admin")
            restored = SessionContext(None, config)
            with patch("app.api.routes.service.context", restored), patch("app.api.routes.service.tasks", restored.tasks), TestClient(app) as client:
                token = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()["access_token"]
                headers = {"Authorization": f"Bearer {token}"}
                detail = client.get("/api/conversations/chat", headers=headers).json()
                self.assertFalse(detail["turns"][0]["clarification_resumable"])
                response = client.post("/api/tasks/pending/clarify", json={"option_id": "one"}, headers=headers)
                self.assertEqual(response.status_code, 409)
                self.assertIn("重新提交", response.json()["detail"])

    def test_mock_accounts_issue_isolated_users(self) -> None:
        auth = AuthService()
        admin = auth.login("admin", "admin123")
        sales = auth.login("sales", "sales123")

        self.assertEqual(admin[1].user_id, "demo_admin")
        self.assertEqual(sales[1].user_id, "demo_current_sales")
        self.assertNotEqual(admin[0], sales[0])
        self.assertIsNone(auth.login("admin", "wrong"))

    def test_api_requires_login_and_filters_schema(self) -> None:
        with TestClient(app) as client:
            self.assertEqual(client.get("/api/schema").status_code, 401)
            admin_token = client.post(
                "/api/auth/login",
                json={"username": "admin", "password": "admin123"},
            ).json()["access_token"]
            sales_token = client.post(
                "/api/auth/login",
                json={"username": "sales", "password": "sales123"},
            ).json()["access_token"]
            admin_schema = client.get(
                "/api/schema",
                headers={"Authorization": f"Bearer {admin_token}"},
            ).json()
            sales_schema = client.get(
                "/api/schema",
                headers={"Authorization": f"Bearer {sales_token}"},
            ).json()

            self.assertGreater(len(admin_schema), len(sales_schema))
            self.assertNotIn("orders_history", {item["id"] for item in sales_schema})


if __name__ == "__main__":
    unittest.main()
