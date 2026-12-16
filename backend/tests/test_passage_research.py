import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import time
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import corpus
import engine_settings
import passage_research as research
from test_engine_ipc import engine_command, engine_input


class CorpusFixture:
    def __init__(self, directory):
        self.root = Path(directory)
        self.db = self.root / "library.sqlite3"
        self.book = self.root / "合成样本.txt"
        self.text = "𠮷" + "序" * 500 + "\n他把信折了又展，迟迟没有落笔。月色照在窗上。月色照在窗上。\n" + "尾" * 600
        self.book.write_text(self.text, encoding="utf-8")
        with closing(corpus.open_library(self.db)) as db:
            self.document_id = corpus.import_document(db, self.book)["document"]["document_id"]
            engine_settings.save_preferences(db, "codex", "demo", "medium")
            self.start = self.text.index("迟迟")
            self.preview = research.make_preview(db, self.document_id, self.start, self.start + 2)

    def request(self, **changes):
        return {
            "command": "run", "document_id": self.document_id,
            "start_offset": self.start, "end_offset": self.start + 2,
            "preview_id": self.preview["preview_id"], "authorized": True,
            "question": "哪处描写体现犹豫？", **changes,
        }


class PassageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.fixture = CorpusFixture(directory.name)

    async def test_exact_anchors_and_separate_support_review(self):
        calls = []

        class Model:
            async def request(self, instructions, data, _schema):
                calls.append((instructions, data))
                if len(calls) == 1:
                    return {"points": [
                        {"interpretation": "折了又展表现出犹豫。", "quote": "他把信折了又展，迟迟没有落笔。"},
                        {"interpretation": "观点二", "quote": "月色照在窗上。"},
                        {"interpretation": "虚构的第三条", "quote": "晨光落在窗上。"},
                    ]}
                return {"supported": [0]}

        fixture = self.fixture
        result = await research.interpret(fixture.preview, "哪处描写体现犹豫？", Model())
        self.assertEqual((result["attempts"], result["omitted"]), (2, 2))
        self.assertEqual(result["document_id"], fixture.document_id)
        point = result["points"][0]
        self.assertEqual(fixture.text[point["start_offset"]:point["end_offset"]], point["quote"])
        self.assertEqual(point["quote_hash"], research.digest(point["quote"]))
        self.assertEqual(set(calls[0][1]), {"question", "source"})
        self.assertEqual(len(calls[0][1]["source"]), research.MAX_CONTEXT)
        self.assertEqual(len(calls[1][1]["candidates"]), 1)
        self.assertNotEqual(calls[0][0], calls[1][0])

    async def test_reviewer_can_withhold_entire_model_answer(self):
        class Model:
            async def request(self, instructions, _data, _schema):
                if instructions == research.PROPOSE:
                    return {"points": [{"interpretation": "这表明他一定欠债。", "quote": "他把信折了又展"}]}
                return {"supported": []}

        result = await research.interpret(self.fixture.preview, "他为何犹豫？", Model())
        self.assertEqual(result["points"], [])
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(result["omitted"], 1)
        with self.assertRaises(engine_settings.EngineError):
            research.review_points({"supported": [0, 99]}, [{}])

    def test_approval_rejects_profile_changes_and_missing_permission(self):
        fixture = self.fixture
        with self.assertRaises(engine_settings.EngineError):
            research.validate_approval(fixture.preview, fixture.request(authorized=False))
        with closing(corpus.open_library(fixture.db)) as db:
            engine_settings.save_preferences(db, "codex", "new-model", "medium")
            current = research.make_preview(db, fixture.document_id, fixture.start, fixture.start + 2)
        self.assertNotEqual(current["preview_id"], fixture.preview["preview_id"])
        with self.assertRaises(engine_settings.EngineError):
            research.validate_approval(current, fixture.request())

    def test_direct_selection_uses_exact_code_points_and_binds_approval_to_scope(self):
        fixture = self.fixture
        with closing(corpus.open_library(fixture.db)) as db:
            direct = research.make_preview(db, fixture.document_id, 0, research.MAX_CONTEXT, selection_only=True)
            self.assertEqual(direct["text"], fixture.text[:research.MAX_CONTEXT])
            self.assertEqual((direct["start_offset"], direct["end_offset"]), (0, research.MAX_CONTEXT))
            self.assertTrue(direct["selection_only"])
            with self.assertRaisesRegex(engine_settings.EngineError, "700"):
                research.make_preview(db, fixture.document_id, 0, research.MAX_CONTEXT + 1, selection_only=True)
            with self.assertRaisesRegex(engine_settings.EngineError, "找不到原文"):
                research.make_preview(db, fixture.document_id, len(fixture.text) - 1,
                                      len(fixture.text) + 1, selection_only=True)
            exact = research.make_preview(db, fixture.document_id, fixture.start, fixture.start + 2, selection_only=True)
        self.assertEqual(exact["text"], "迟迟")
        with self.assertRaisesRegex(engine_settings.EngineError, "重新预览"):
            research.validate_approval(exact, fixture.request())
        self.assertEqual(research.validate_approval(exact, fixture.request(preview_id=exact["preview_id"])),
                         fixture.request()["question"])

    async def test_workbuddy_uses_saved_model_and_disables_cli_tools(self):
        script = """
import json, sys
args = sys.argv[1:]
assert args[:4] == ['-p', '--output-format', 'stream-json', '--verbose']
assert args[args.index('--tools') + 1] == ''
assert args[args.index('--model') + 1] == 'workbuddy-demo'
assert args[args.index('--effort') + 1] == 'low'
payload = json.load(sys.stdin)
reply = {'supported': []} if 'candidates' in payload else {'points': [{
    'interpretation': '他没有落笔可能表现出犹豫。', 'quote': '迟迟没有落笔。'
}]}
print(json.dumps({'type':'assistant', 'message': {'id':'response-1', 'usage': {
    'input_tokens': 18, 'output_tokens': 7, 'cache_read_input_tokens': 12,
    'cache_creation_input_tokens': 3, 'completion_thinking_tokens': 2,
}}}))
print(json.dumps({'type':'result', 'subtype':'success', 'result':json.dumps(reply)}))
"""
        cli = engine_settings.LocalCli((sys.executable, "-I", "-c", script), os.environ.copy())
        preview = {**self.fixture.preview, "provider": "workbuddy", "model": "workbuddy-demo", "effort": "low"}
        with patch.object(engine_settings, "find_workbuddy", return_value=cli):
            model = research.PassageModel(preview)
            result = await research.interpret(preview, "怎样表现犹豫？", model)
        self.assertEqual((result["provider"], result["attempts"], result["points"]), ("workbuddy", 2, []))
        self.assertEqual(model.last_usage, {"prompt_tokens": 33, "completion_tokens": 9})


CLI = r"""
import json, os, sys, time
from pathlib import Path
assert sys.argv[1] == "exec"
assert "--ignore-user-config" in sys.argv
assert "--ephemeral" in sys.argv
assert sys.argv[sys.argv.index("--model") + 1] == "demo"
assert "shell_tool" in sys.argv and "web_search=\"disabled\"" in sys.argv
text = sys.stdin.read().split("\n\n输入 JSON\n", 1)[1]
request = json.loads(text)
expected_source = os.environ.get("SUBTEXT_TEST_EXACT_SOURCE")
if expected_source is None:
    assert len(request["source"]) == 700
else:
    assert request["source"] == expected_source
if "SUBTEXT_TEST_MARKER" in os.environ:
    Path(os.environ["SUBTEXT_TEST_MARKER"]).touch()
    time.sleep(30)
payload = {"supported": [0]} if "candidates" in request else {
    "points": [{"interpretation": "折了又展表现出犹豫。", "quote": "他把信折了又展，迟迟没有落笔。"}],
}
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(payload)}}))
print(json.dumps({"type": "turn.completed", "usage": {
    "input_tokens": 120, "cached_input_tokens": 70, "output_tokens": 40,
}}))
"""


@unittest.skipIf(os.name == "nt", "使用 POSIX 脚本模拟 CLI 可执行文件")
class PassageIpcTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.fixture = CorpusFixture(directory.name)
        cli = self.fixture.root / "fixture-codex"
        cli.write_text(f"#!{sys.executable}\n" + CLI, encoding="utf-8")
        cli.chmod(0o700)
        self.env = {**os.environ, "SUBTEXT_CODEX_BIN": str(cli)}

        self.command = engine_command("passage", self.fixture.db)

    def begin(self, request):
        child = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, env=self.env)
        child.stdin.write(engine_input(request))
        child.stdin.flush()
        return child

    def response(self, child):
        try:
            child.wait(timeout=8)
            self.assertEqual(child.returncode, 0, child.stderr.read().decode())
            return json.loads(child.stdout.read())
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            child.stdin.close()
            child.stdout.close()
            child.stderr.close()

    def test_real_jsonl_adapter_reuses_profile_and_returns_grounded_result(self):
        result = self.response(self.begin(self.fixture.request()))
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["data"]["model"], "demo")
        self.assertEqual(len(result["data"]["points"]), 1)
        self.assertEqual(result["data"]["attempts"], 2)
        with closing(sqlite3.connect(self.fixture.db)) as db:
            usage = engine_settings.document_usage_summary(db, self.fixture.document_id)
        self.assertEqual((usage["calls"], usage["prompt_tokens"], usage["completion_tokens"], usage["unknown_calls"]),
                         (2, 240, 80, 0))

    def test_direct_selection_sends_only_the_confirmed_text_to_both_calls(self):
        fixture = self.fixture
        start, end = fixture.start - 140, fixture.start + 18
        self.env["SUBTEXT_TEST_EXACT_SOURCE"] = fixture.text[start:end]
        target = {"document_id": fixture.document_id, "start_offset": start,
                  "end_offset": end, "selection_only": True}
        response = self.response(self.begin({"command": "preview", **target}))
        self.assertEqual(response["status"], "success")
        preview = response["data"]
        self.assertEqual(preview["text"], fixture.text[start:end])
        request = {**fixture.request(preview_id=preview["preview_id"]), **target}
        denied = self.response(self.begin({**request, "authorized": False}))
        self.assertEqual(denied["status"], "failure")
        result = self.response(self.begin(request))
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["data"]["attempts"], 2)
        point, = result["data"]["points"]
        self.assertEqual(point["quote"], fixture.text[point["start_offset"]:point["end_offset"]])
        self.assertTrue(start <= point["start_offset"] < point["end_offset"] <= end)

    def test_closing_request_pipe_cancels_in_flight_call(self):
        marker = self.fixture.root / "model-started"
        self.env["SUBTEXT_TEST_MARKER"] = str(marker)
        child = self.begin(self.fixture.request())
        deadline = time.monotonic() + 5
        while not marker.exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(.02)
        child.stdin.close()
        result = self.response(child)
        self.assertTrue(marker.is_file())
        self.assertEqual(result["status"], "failure")
        self.assertIn("取消", result["error"])
        with closing(sqlite3.connect(self.fixture.db)) as db:
            usage = engine_settings.document_usage_summary(db, self.fixture.document_id)
        self.assertEqual((usage["calls"], usage["prompt_tokens"], usage["unknown_calls"]), (1, None, 1))
