from __future__ import annotations

import json
import sqlite3
from contextlib import closing
import tempfile
import unittest
import threading
from pathlib import Path
from unittest.mock import patch

from app.config import Settings
from app.models import QueryResult
from app.services.session_archive import SessionArchive
from app.services.session_context import SessionContext


class NoopModel:
    def chat(self, system: str, user: str) -> str:
        return "摘要"


class SessionArchiveTest(unittest.TestCase):
    def test_metadata_migration_and_repeat_startup(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "sessions.db"
            archive = SessionArchive(path)
            archive.save_turn("one", "demo_admin:chat", "第一个问题", {"fields": [1]}, {})
            archive.save_turn("two", "demo_admin:chat", "第二个问题", {"fields": [2]}, {})
            archive.save_turn("unknown", "unknown:chat", "不确定归属", {}, {})
            archive.save_turn("legacy", "unscoped", "旧会话", {}, {})
            with closing(sqlite3.connect(path)) as db, db:
                self.assertEqual(db.execute("SELECT count(*) FROM session_metadata").fetchone()[0], 0)
            SessionArchive(path)
            with closing(sqlite3.connect(path)) as db, db:
                rows = db.execute("SELECT session_id, user_id, title, workspace_json FROM session_metadata").fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0][:3], ("demo_admin:chat", "demo_admin", "第一个问题"))
                self.assertEqual(json.loads(rows[0][3]), {"fields": [2]})
                db.execute("UPDATE session_metadata SET title = ?, workspace_json = ?", ("新标题", '{"new": true}'))
            SessionArchive(path)
            with closing(sqlite3.connect(path)) as db, db:
                self.assertEqual(db.execute("SELECT title, workspace_json FROM session_metadata").fetchone(), ("新标题", '{"new": true}'))
                self.assertEqual(db.execute("SELECT count(*) FROM session_turns").fetchone()[0], 4)

    def test_turn_metadata_and_restart_context(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "sessions.db"
            config = Settings(session_archive_enabled=True, session_archive_path=str(path), short_term_summary_enabled=False)
            context = SessionContext(NoopModel(), config)  # type: ignore[arg-type]
            for index in range(2):
                result = QueryResult(task_id=f"t{index}", status="completed", route="data_qa", message=f"回答{index}")
                context.remember("demo_admin:chat", result, f"问题{index}", {"fields": [index]}, "demo_admin")
            with closing(sqlite3.connect(path)) as db:
                row = db.execute("SELECT user_id, title, workspace_json FROM session_metadata").fetchone()
                self.assertEqual(row[:2], ("demo_admin", "问题0"))
                self.assertEqual(json.loads(row[2]), {"fields": [1]})
            restored = SessionContext(NoopModel(), config)  # type: ignore[arg-type]
            self.assertEqual(restored.tasks["t0"]["user_id"], "demo_admin")
            self.assertEqual(len(json.loads(restored.route_context("demo_admin:chat"))["recent_turns"]), 2)

    def test_failed_archive_write_does_not_publish_memory_or_partial_turn(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "sessions.db"
            config = Settings(session_archive_enabled=True, session_archive_path=str(path), short_term_summary_enabled=False)
            context = SessionContext(NoopModel(), config)  # type: ignore[arg-type]
            result = QueryResult(task_id="t1", status="completed", route="data_qa", message="完成")
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TRIGGER fail_metadata BEFORE INSERT ON session_metadata BEGIN SELECT RAISE(ABORT, 'fail'); END")
            with self.assertRaises(Exception):
                context.remember("demo_admin:chat", result, "问题", {}, "demo_admin")
            self.assertNotIn("t1", context.tasks)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM session_turns").fetchone()[0], 0)

    def test_delete_rolls_back_when_database_delete_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "archive.db"
            context = SessionContext(NoopModel(), Settings(session_archive_enabled=True, session_archive_path=str(path), short_term_summary_enabled=False))
            result = QueryResult(task_id="t", status="completed", route="data_qa", message="ok")
            context.remember("demo_admin:chat", result, "question", {}, "demo_admin")
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TRIGGER fail_delete BEFORE DELETE ON session_metadata BEGIN SELECT RAISE(ABORT, 'fail'); END")
            with self.assertRaises(sqlite3.Error):
                context.delete_conversation("demo_admin", "chat")
            self.assertIn("t", context.tasks)
            self.assertIsNotNone(context.archive.conversation_detail("demo_admin", "chat"))

    def test_delete_cancels_running_summary_and_prevents_reappearance(self) -> None:
        started, release = threading.Event(), threading.Event()
        class BlockingModel:
            def chat(self, system: str, user: str) -> str:
                started.set()
                release.wait(5)
                return "summary"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "archive.db"
            config = Settings(session_archive_enabled=True, session_archive_path=str(path), short_term_summary_enabled=True, short_term_summary_trigger_tokens=1, short_term_summary_batch_tokens=1, short_term_min_recent_turns=1)
            context = SessionContext(BlockingModel(), config)
            for i in range(2):
                result = QueryResult(task_id=f"t{i}", status="completed", route="data_qa", message="ok")
                context.remember("demo_admin:chat", result, "question", {}, "demo_admin")
            self.assertTrue(started.wait(2))
            self.assertTrue(context.delete_conversation("demo_admin", "chat"))
            release.set()
            context.short_term_memory._executor.shutdown(wait=True)
            restored = SessionContext(NoopModel(), config)
            self.assertEqual(restored.archive.load_summaries(), [])
            self.assertIsNone(restored.archive.conversation_detail("demo_admin", "chat"))
            self.assertNotIn("t0", context.tasks)

    def test_complete_turn_and_summary_survive_reload(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "sessions.db"
            archive = SessionArchive(path)
            result = {
                "task_id": "task-1",
                "status": "completed",
                "route": "database_query",
                "message": "查询完成",
                "sql": "SELECT 1",
                "columns": ["value"],
                "rows": [{"value": 1}],
                "analysis": "结果为1",
            }

            archive.save_turn("task-1", "s1", "查询数据", {"schema_fields": []}, result)
            archive.save_message("s1", "user", "查询数据", task_id="task-1")
            archive.save_message(
                "s1",
                "assistant",
                "结果为1",
                task_id="task-1",
                metadata={"status": "completed"},
            )
            archive.save_summary("s1", "历史摘要", {"task-1"})

            restored = SessionArchive(path)
            turn = restored.load_turns()[0]
            summary = restored.load_summaries()[0]
            messages = restored.load_messages("s1")

            self.assertEqual(turn["result"]["rows"], [{"value": 1}])
            self.assertEqual(turn["result"]["sql"], "SELECT 1")
            self.assertEqual(summary["summary"], "历史摘要")
            self.assertEqual(summary["summarized_ids"], {"task-1"})
            self.assertEqual([item["role"] for item in messages], ["user", "assistant"])
            self.assertEqual(messages[1]["metadata"]["status"], "completed")

    def test_session_context_restores_complete_turns(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "sessions.db"
            config = Settings(
                api_key="",
                session_archive_enabled=True,
                session_archive_path=str(path),
            )
            result = QueryResult(
                task_id="task-1",
                status="completed",
                route="data_qa",
                message="回答完成",
                analysis="这是完整回答",
            )

            first = SessionContext(NoopModel(), config)  # type: ignore[arg-type]
            first.remember("s1", result, "你好", {})
            restored = SessionContext(NoopModel(), config)  # type: ignore[arg-type]

            self.assertEqual(restored.tasks["task-1"]["query"], "你好")
            self.assertEqual(
                restored.tasks["task-1"]["result"].analysis,
                "这是完整回答",
            )
            self.assertEqual(restored.session_tasks["s1"], ["task-1"])

    def test_route_context_uses_only_six_recent_turns_without_summary(self) -> None:
        config = Settings(
            api_key="",
            session_archive_enabled=False,
            route_context_turns=6,
            short_term_summary_enabled=False,
        )
        context = SessionContext(NoopModel(), config)  # type: ignore[arg-type]
        for index in range(8):
            result = QueryResult(
                task_id=f"task-{index}",
                status="completed",
                route="data_qa",
                message="回答完成",
                analysis=f"回答-{index}",
            )
            context.remember("s1", result, f"问题-{index}", {})
        context.short_term_memory.restore("s1", "更早的历史摘要", {"task-0"})

        route_context = json.loads(context.route_context("s1"))
        memory_context = json.loads(context.short_term_context("s1"))

        self.assertEqual(len(route_context["recent_turns"]), 6)
        self.assertEqual(route_context["recent_turns"][0]["turn_id"], "task-2")
        self.assertNotIn("history_summary", route_context)
        self.assertEqual(memory_context["history_summary"], "更早的历史摘要")


if __name__ == "__main__":
    unittest.main()
