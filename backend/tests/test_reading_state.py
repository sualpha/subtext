import json
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import corpus
from test_engine_ipc import engine_command, engine_input


class ReadingStateTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / "雪夜.txt"
        self.library = self.root / "含空格 的书库.sqlite3"
        self.text = "𠮷😀\n雪落了，雪夜很静。"
        self.document_id = self.import_text(self.text)


    def import_text(self, text):
        self.source.write_text(text, encoding="utf-8")
        with closing(corpus.open_library(self.library)) as db:
            return corpus.import_document(db, self.source)["document"]["document_id"]

    def call(self, command, document_id=None, **arguments):
        request = {"command": command, "document_id": document_id or self.document_id, **arguments}
        if command in ("load_preferences", "save_preferences"):
            request.pop("document_id")
        completed = subprocess.run(
            engine_command("reading", self.library), input=engine_input(request),
            capture_output=True, check=True, timeout=10,
        )
        return json.loads(completed.stdout)

    def data(self, command, **arguments):
        reply = self.call(command, **arguments)
        self.assertEqual(reply["status"], "success", reply)
        return reply["data"]

    def test_progress_survives_process_restart_and_accepts_reading_backward(self):
        self.assertIsNone(self.data("load_position"))
        self.data("save_position", page_start=3, offset=8)
        self.assertEqual(self.data("load_position"), {"page_start": 3, "offset": 8})
        self.data("save_position", page_start=0, offset=1)
        self.assertEqual(self.data("load_position"), {"page_start": 0, "offset": 1})

    def test_reading_preferences_persist_and_leave_snapshot_progress_separate(self):
        default = {
            "font_size": "standard",
            "line_spacing": "standard",
            "theme": "paper",
            "font_family": "songti",
            "custom_font_name": "",
            "page_width": "standard",
            "reading_mode": "scroll",
            "font_size_px": 18.0,
            "line_height": 1.9,
            "paragraph_spacing": 0.4,
            "letter_spacing": 0.015,
        }
        custom = {
            "font_size": "extra-large",
            "line_spacing": "relaxed",
            "theme": "celadon",
            "font_family": "lxgw-wenkai",
            "custom_font_name": "",
            "page_width": "wide",
            "reading_mode": "paged-double",
            "font_size_px": 22.0,
            "line_height": 2.05,
            "paragraph_spacing": 0.8,
            "letter_spacing": 0.04,
        }
        self.assertEqual(self.data("load_preferences"), default)
        self.data("save_position", page_start=0, offset=4)
        self.assertEqual(self.data("save_preferences", preferences=custom), custom)
        self.assertEqual(self.data("load_preferences"), custom)

        # 新护眼色卡与本机自定义字体保存与 CSS 注入字符拦截
        custom_sys = {**custom, "theme": "slate", "font_family": "system_custom", "custom_font_name": "FZShuSong-Z01S"}
        self.assertEqual(self.data("save_preferences", preferences=custom_sys), custom_sys)
        self.assertEqual(self.data("load_preferences"), custom_sys)

        # 仅含旧字段的保存请求应自动补齐合理的连续数值字段
        legacy_saved = self.data("save_preferences", preferences={
            "font_size": "small",
            "line_spacing": "compact",
            "theme": "parchment",
        })
        self.assertEqual(legacy_saved["font_size_px"], 15.5)
        self.assertEqual(legacy_saved["line_height"], 1.65)
        self.assertEqual(legacy_saved["paragraph_spacing"], 0.4)
        self.assertEqual(legacy_saved["letter_spacing"], 0.015)
        self.assertEqual(legacy_saved["reading_mode"], "scroll")

        self.assertEqual(self.data("save_preferences", preferences=custom_sys), custom_sys)

        # 无效输入不得部分覆盖已保存的偏好。
        for invalid in (
            {**custom, "theme": "unknown"},
            {**custom, "font_size": []},
            {"font_size": "small"},
            {**custom, "font_family": "unknown-font"},
            {**custom, "font_family": "system_custom", "custom_font_name": ""},
            {**custom, "font_family": "system_custom", "custom_font_name": "Bad; color: red"},
            {**custom, "page_width": "ultra-wide"},
            {**custom, "reading_mode": "flip-3d"},
            {**custom, "font_size_px": 99},
            {**custom, "font_size_px": True},
            {**custom, "line_height": 0.5},
            {**custom, "paragraph_spacing": -0.2},
            {**custom, "letter_spacing": 0.5},
        ):
            self.assertEqual(self.call("save_preferences", preferences=invalid)["status"], "failure")
            self.assertEqual(self.data("load_preferences"), custom_sys)

        self.data("save_preferences", preferences=default)
        self.assertEqual(self.data("load_preferences"), default)
        self.assertEqual(self.data("load_position"), {"page_start": 0, "offset": 4})

    def test_legacy_tables_migrate_non_destructively_and_semantic_colors_work(self):
        # 模拟旧版仅有 3 列的 reading_preferences 与无 color 列的 reading_annotations
        with closing(corpus.open_library(self.library)) as db, db:
            db.executescript("""
                DROP TABLE IF EXISTS reading_preferences;
                DROP TABLE IF EXISTS reading_annotations;
                CREATE TABLE reading_preferences (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    font_size TEXT NOT NULL,
                    line_spacing TEXT NOT NULL,
                    theme TEXT NOT NULL
                );
                INSERT INTO reading_preferences VALUES (1, 'large', 'compact', 'light');
                CREATE TABLE reading_annotations (
                    document_id TEXT NOT NULL REFERENCES source_documents(document_id),
                    snapshot_hash TEXT NOT NULL,
                    start_offset INTEGER NOT NULL CHECK (start_offset >= 0),
                    end_offset INTEGER NOT NULL CHECK (end_offset > start_offset),
                    quote_hash TEXT NOT NULL,
                    body TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (document_id, start_offset, end_offset)
                );
            """)
        migrated_prefs = self.data("load_preferences")
        self.assertEqual(migrated_prefs["font_size"], "large")
        self.assertEqual(migrated_prefs["font_family"], "songti")
        self.assertEqual(migrated_prefs["page_width"], "standard")
        self.assertEqual(migrated_prefs["reading_mode"], "scroll")
        self.assertEqual(migrated_prefs["font_size_px"], 20.5)
        self.assertEqual(migrated_prefs["line_height"], 1.65)
        self.assertEqual(migrated_prefs["paragraph_spacing"], 0.4)
        self.assertEqual(migrated_prefs["letter_spacing"], 0.015)

        # 保存 5 色与 3 种样式（默认高亮 / 直线 / 波浪线）并原地切换
        saved, = self.data("save_annotation", start_offset=1, end_offset=4, quote="😀\n雪", body="批注一", color="amber")
        self.assertEqual(saved["color"], "amber")
        self.assertEqual(saved["style"], "highlight")
        recolored, = self.data("save_annotation", start_offset=1, end_offset=4, quote="😀\n雪", body="批注一", color="violet", style="wave")
        self.assertEqual(recolored["color"], "violet")
        self.assertEqual(recolored["style"], "wave")
        underlined, = self.data("save_annotation", start_offset=1, end_offset=4, quote="😀\n雪", body="批注一", color="rose", style="underline")
        self.assertEqual(underlined["color"], "rose")
        self.assertEqual(underlined["style"], "underline")
        back_to_hl, = self.data("save_annotation", start_offset=1, end_offset=4, quote="😀\n雪", body="批注一", color="jade", style="highlight")
        self.assertEqual(back_to_hl["style"], "highlight")
        self.assertEqual(self.call("save_annotation", start_offset=1, end_offset=4, quote="😀\n雪", body="批注一", color="neon")["status"], "failure")
        self.assertEqual(self.call("save_annotation", start_offset=1, end_offset=4, quote="😀\n雪", body="批注一", color="rose", style="zigzag")["status"], "failure")

    def test_bookmarks_use_exact_code_points_and_are_idempotent(self):
        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(lambda _: self.data("add_bookmark", offset=1), range(4)))
        bookmark, = self.data("list_bookmarks")
        self.assertEqual(bookmark["start_offset"], 1)
        self.assertEqual(bookmark["end_offset"], len(self.text))
        self.assertEqual(bookmark["quote"], self.text[1:])

        self.data("save_position", page_start=0, offset=7)
        new_version = self.import_text("其他版本也有雪。")
        self.assertEqual(self.data("list_bookmarks", document_id=new_version), [])
        self.assertIsNone(self.data("load_position", document_id=new_version))
        self.data("save_position", document_id=new_version, page_start=0, offset=1)
        self.assertEqual(self.data("load_position"), {"page_start": 0, "offset": 7})
        self.data("remove_bookmark", document_id=new_version, offset=1)
        self.assertEqual(self.data("list_bookmarks"), [bookmark])
        self.data("remove_bookmark", offset=1)
        self.data("remove_bookmark", offset=1)
        self.assertEqual(self.data("list_bookmarks"), [])

    def test_invalid_coordinates_and_snapshot_hash_mismatch(self):
        for offset in (-1, len(self.text), True):
            self.assertEqual(self.call("add_bookmark", offset=offset)["status"], "failure")
        self.assertEqual(self.call("save_position", page_start=4, offset=3)["status"], "failure")
        self.assertEqual(self.call("load_position", document_id="missing")["status"], "failure")
        self.data("save_position", page_start=0, offset=3)
        self.data("add_bookmark", offset=3)
        with closing(corpus.open_library(self.library)) as db, db:
            db.execute("UPDATE source_documents SET text_hash = 'mismatch' WHERE document_id = ?", (self.document_id,))
        self.assertIsNone(self.data("load_position"))
        self.assertEqual(self.data("list_bookmarks"), [])

    def test_personal_annotations_edit_reopen_and_remove_on_the_same_snapshot(self):
        selection = {"start_offset": 1, "end_offset": 4, "quote": "😀\n雪"}
        arguments = {**selection, "body": "这里从静景转入叙述。"}
        saved, = self.data("save_annotation", **arguments)
        self.assertEqual({key: saved[key] for key in arguments}, arguments)
        self.assertEqual(self.data("save_annotation", **arguments), [saved])
        self.assertEqual(self.data("list_annotations"), [saved])

        revised, = self.data("save_annotation", **selection, body="")
        self.assertEqual(revised["body"], "")
        self.assertEqual(revised["quote"], selection["quote"])
        revised_version = self.import_text("新版。😀\n雨。")
        self.assertEqual(self.data("list_annotations", document_id=revised_version), [])
        coords = {key: selection[key] for key in ("start_offset", "end_offset")}
        self.data("remove_annotation", document_id=revised_version, **coords)
        self.assertEqual(self.data("list_annotations"), [revised])
        self.assertEqual(self.data("remove_annotation", **coords), [])
        self.assertEqual(self.data("remove_annotation", **coords), [])
        with closing(corpus.open_library(self.library)) as db:
            self.assertEqual(corpus.read_page(db, self.document_id, 0)["text"], self.text)

    def test_annotation_needs_exact_original_and_keeps_body_if_anchor_breaks(self):
        coords = {"start_offset": 0, "end_offset": 2}
        self.assertEqual(self.call("save_annotation", **coords, quote="𠮷雪", body="示例")["status"], "failure")
        self.assertEqual(self.call("save_annotation", start_offset=1, end_offset=1, quote="", body="示例")["status"], "failure")
        self.assertEqual(self.call("save_annotation", **coords, quote="𠮷😀", body="字" * 4001)["status"], "failure")
        self.assertEqual(self.data("list_annotations"), [])
        note, = self.data("save_annotation", **coords, quote="𠮷😀", body="保留我的批注")
        with closing(corpus.open_library(self.library)) as db, db:
            db.execute("UPDATE reading_annotations SET quote_hash = 'broken' WHERE document_id = ?", (self.document_id,))
        self.assertEqual(self.data("list_annotations"), [{**note, "quote": None}])
        self.assertEqual(self.call("save_annotation", **coords, quote="𠮷😀", body="另一条")["status"], "failure")
        self.assertEqual(self.data("remove_annotation", **coords), [])
