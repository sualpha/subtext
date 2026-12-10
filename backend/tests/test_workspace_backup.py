import hashlib
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

import corpus
import engine_settings
import reading_state
import research_sessions
import workspace_backup as backup


class WorkspaceBackupTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db_path = self.root / "library.sqlite3"
        self.book = self.root / "红楼测试.txt"
        self.text = "第一回 甄士隐梦幻识通灵\n𠮷白雪映红梅，石兄记下前缘。"
        self.book.write_text(self.text, encoding="utf-8")
        quote = "𠮷白雪映红梅，"
        start = self.text.index(quote)
        with closing(corpus.open_library(self.db_path)) as db:
            self.doc_id = corpus.import_document(db, self.book)["document"]["document_id"]
            engine_settings.save_preferences(db, "codex", "demo", "high")
            db.execute("CREATE TABLE ai_policy_settings (daily_call_limit INTEGER)")
            db.execute("INSERT INTO ai_policy_settings VALUES (25)")
            engine_settings.record_usage(db, "codex", "demo", "research_turn",
                                         1, "completed", 120, 35, document_id=self.doc_id)
            reading_state.prepare_tables(db)
            reading_state.dispatch(db, {
                "command": "add_bookmark", "document_id": self.doc_id, "offset": start,
            })
            reading_state.dispatch(db, {
                "command": "save_annotation", "document_id": self.doc_id,
                "start_offset": start, "end_offset": start + len(quote), "quote": quote, "body": "开篇意象",
            })
            research_sessions.create_session(db, self.doc_id, title="意象研究")

    def test_backup_inspect_and_restore_preserves_assets_and_ignores_legacy_policy(self):
        archive = self.root / "Subtext-备份.zip"
        created = backup.create_backup(self.db_path, archive)
        self.assertEqual(created["manifest"]["counts"]["documents"], 1)
        self.assertEqual(created["manifest"]["counts"]["annotations"], 1)
        self.assertEqual(created["manifest"]["counts"]["bookmarks"], 1)
        self.assertEqual(created["manifest"]["counts"]["sessions"], 1)
        self.assertTrue(created["manifest"]["credentials_excluded"])
        self.assertNotIn("authorization_reconfirm_required", created["manifest"])
        with closing(sqlite3.connect(self.db_path)) as db:
            self.assertEqual(db.execute("SELECT daily_call_limit FROM ai_policy_settings").fetchone()[0], 25)

        target_db = self.root / "restored" / "library.sqlite3"
        inspected = backup.inspect_backup(target_db, archive)
        self.assertEqual(inspected["comparison"]["only_in_backup"], 1)
        self.assertEqual(inspected["comparison"]["only_in_current"], 0)
        self.assertEqual(inspected["comparison"]["hash_conflicts"], 0)

        restored = backup.restore_backup(target_db, archive, inspected["archive_sha256"])
        self.assertTrue(restored["restored"])

        with closing(sqlite3.connect(target_db)) as db:
            db.row_factory = sqlite3.Row
            docs = corpus.list_documents(db)
            self.assertEqual(len(docs), 1)
            self.assertEqual(docs[0]["document_id"], self.doc_id)
            notes = reading_state.list_annotations(db, self.doc_id)
            self.assertEqual(notes[0]["quote"], "𠮷白雪映红梅，")
            self.assertEqual(notes[0]["body"], "开篇意象")
            sessions = research_sessions.list_sessions(db, self.doc_id)
            self.assertEqual(sessions[0]["title"], "意象研究")
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name = 'ai_policy_settings'").fetchone())
            self.assertEqual(engine_settings.document_usage_summary(db, self.doc_id)["prompt_tokens"], 120)

    def test_restore_legacy_archive_discards_policy_but_keeps_configuration_and_usage(self):
        database = self.db_path.read_bytes()
        archive = self.root / "legacy.zip"
        with ZipFile(archive, "w") as legacy:
            legacy.writestr("library.sqlite3", database)
            legacy.writestr("manifest.json", json.dumps({
                "format_version": backup.BACKUP_FORMAT_VERSION,
                "library_sha256": hashlib.sha256(database).hexdigest(),
                "authorization_reconfirm_required": True,
            }))
        target_db = self.root / "legacy-restored.sqlite3"
        preview = backup.inspect_backup(target_db, archive)
        backup.restore_backup(target_db, archive, preview["archive_sha256"])
        with closing(sqlite3.connect(target_db)) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name = 'ai_policy_settings'").fetchone())
            self.assertEqual(engine_settings.read_preferences(db)["active"], "codex")
            self.assertEqual(engine_settings.document_usage_summary(db, self.doc_id)["completion_tokens"], 35)

    def test_oversized_export_leaves_previous_archive(self):
        archive = self.root / "backup.zip"
        backup.create_backup(self.db_path, archive)
        old_content = archive.read_bytes()
        for limit in ("MAX_MEMBER_BYTES", "MAX_ARCHIVE_BYTES"):
            with self.subTest(limit=limit), patch.object(backup, limit, 1024):
                with self.assertRaises(backup.BackupError):
                    backup.create_backup(self.db_path, archive)
                self.assertEqual(archive.read_bytes(), old_content)

    def test_restore_sqlite_full_keeps_existing_wal_records(self):
        archive = self.root / "backup.zip"
        backup.create_backup(self.db_path, archive)
        target = self.root / "current.sqlite3"
        connect = sqlite3.connect
        with closing(connect(target)) as current:
            current.execute("PRAGMA journal_mode=WAL")
            current.execute("PRAGMA wal_autocheckpoint=0")
            with current:
                current.execute("CREATE TABLE original_notes (body TEXT)")
                current.execute("INSERT INTO original_notes VALUES ('本机笔记')")

            def limit_restore_destination(path, *args, **kwargs):
                db = connect(path, *args, **kwargs)
                if path == target:
                    db.execute("PRAGMA max_page_count=2")
                return db

            draft = backup.inspect_backup(target, archive)
            with patch.object(backup.sqlite3, "connect", side_effect=limit_restore_destination):
                with self.assertRaisesRegex(backup.BackupError, "保留原有数据"):
                    backup.restore_backup(target, archive, draft["archive_sha256"])
            self.assertEqual(current.execute("SELECT body FROM original_notes").fetchone()[0], "本机笔记")
            self.assertEqual(current.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_corrupted_or_tampered_backup_preserves_existing_workspace(self):
        archive = self.root / "tampered.zip"
        backup.create_backup(self.db_path, archive)
        tampered = self.root / "bad.zip"
        with ZipFile(archive, "r") as src, ZipFile(tampered, "w") as dst:
            dst.writestr("manifest.json", src.read("manifest.json"))
            dst.writestr("library.sqlite3", src.read("library.sqlite3") + b"corrupt")

        with self.assertRaisesRegex(backup.BackupError, "SHA-256 不匹配"):
            backup.inspect_backup(self.db_path, tampered)

        # 原书库完好无损。
        with closing(corpus.open_library(self.db_path)) as db:
            self.assertEqual(len(corpus.list_documents(db)), 1)


if __name__ == "__main__":
    unittest.main()
