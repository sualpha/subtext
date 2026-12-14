import json
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import corpus
from backend.tests import BACKEND_ROOT


def engine_command(engine, database, *, cli=None):
    return (sys.executable, "-I", "-X", "utf8", str(cli or BACKEND_ROOT / "cli.py"), engine, str(database))


def engine_input(request):
    return json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n"


class DesktopEngineIpcTests(unittest.TestCase):
    def test_offline_entrypoints_in_isolated_python(self):
        with TemporaryDirectory() as folder:
            database = Path(folder) / "书库.sqlite3"
            book = Path(folder) / "雪夜.txt"
            book.write_text("第一回 初雪\n一夜雪满城。", encoding="utf-8")
            with closing(corpus.open_library(database)) as db:
                doc_id = corpus.import_document(db, book)["document"]["document_id"]

            def call(name, command, **args):
                result = subprocess.run(
                    engine_command(name, database),
                    input=engine_input({"command": command, **args}),
                    capture_output=True, check=True, timeout=10,
                )
                reply = json.loads(result.stdout)
                self.assertEqual(reply["status"], "success", (name, reply))
                return reply["data"]

            covers = call("book_covers", "ensure_covers", document_ids=[doc_id])
            self.assertIn("covers", covers)
            media = call("epub_media", "list_epub_media", document_id=doc_id)
            self.assertEqual(media["document_id"], doc_id)
            self.assertEqual(media["page_media"], [])
            self.assertEqual(call("book_sources", "list_subscriptions"), [])
            self.assertEqual(call("global_research", "list_reports"), [])
            self.assertIn("backend", call("semantic", "read_config"))
            self.assertTrue(call("backup", "status")["db_exists"])
