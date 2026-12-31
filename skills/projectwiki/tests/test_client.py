"""Run with python -B -S -m unittest discover -s skills/projectwiki/tests."""

import argparse
import importlib
import io
import json
import secrets
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "references" / "backup.json"
CORE_SOURCE = {
    "kind": "source",
    "type_key": "core.source",
    "type_version": 1,
    "title": "馆藏目录",
    "text": "公开索引",
    "url": "https://example.org/library/1",
}
sys.path.insert(0, str(ROOT / "scripts"))
try:
    wiki = importlib.import_module("projectwiki")
finally:
    sys.path.pop(0)


class Terminal(io.StringIO):
    def isatty(self):
        return True


class LocalSite(BaseHTTPRequestHandler):
    """A loopback-only fixture. Do not log requests, even with one-use test tokens."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        auth = self.headers.get("Authorization")
        self.server.calls.append((self.command, self.path, auth, body))
        if self.server.mode == "disconnect":
            return
        if self.server.mode == "redirect":
            self.send_response(307)
            self.send_header("Location", f"http://localhost:{self.server.server_port}/other")
            self.end_headers()
            return
        if self.server.mode == "echo":
            response = {"error": auth}
        elif self.path in ("/api/v1/history", "/api/v1/auto-research") or self.path.startswith(
            "/api/v1/research-tasks"
        ):
            response = self.server.mode
        elif self.path == "/api/v1/analyze":
            response = {
                "mode": "analysis",
                "items": [
                    {"phrase": "按月保留", "required": True, "key": "monthly", "label": "按月保留"},
                    {"phrase": "额外提醒", "required": False, "key": "", "label": ""},
                ],
                "producers": ["rules"],
                "warnings": ["请确认未匹配的需求。"],
            }
            if isinstance(self.server.mode, dict):
                response["items"][0].update(self.server.mode)
            elif self.server.mode == "malformed":
                response["producers"] = [1]
        elif self.path == "/api/v1/research":
            if self.server.mode in ("missing", "refused"):
                self.send_response(404 if self.server.mode == "missing" else 403)
                self.end_headers()
                return
            response = {
                "mode": "research",
                "site": f"http://127.0.0.1:{self.server.server_port}",
                "checkpoint": ".a_B-c:123",
                "results": [],
                "evidence": [],
            }
            if self.server.mode == "mismatch":
                response["site"] = "https://example.org"
            elif self.server.mode == "malformed":
                response["evidence"] = None
        elif self.path.startswith("/api/v1/contributions"):
            request_id = json.loads(body)["request_id"] if body else self.path.rsplit("/", 1)[1]
            response = {
                "request_id": request_id,
                "items": [
                    {
                        "object_id": str(uuid4()),
                        "revision_id": 5,
                        "number": 1,
                        "status": "pending",
                        "reused": False,
                    }
                ],
            }
            if self.server.mode == "malformed":
                response["items"][0]["revision_id"] = True
            elif self.server.mode == "mismatch":
                response["request_id"] = str(uuid4())
        else:
            response = {"results": [], "total": 0}
            if self.server.mode == "missing":
                response["mode"] = "basic"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(response).encode())

    do_POST = do_GET


class ClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), LocalSite)
        cls.site = f"http://127.0.0.1:{cls.server.server_port}"
        thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        self.token = secrets.token_hex(20)
        self.calls = self.server.calls = []
        self.server.mode = "ok"

    def invoke(self, *args, answers="", tty=True, expected=0, secret_error=None):
        stream = Terminal if tty else io.StringIO
        out, err = stream(), stream()
        with (
            patch("sys.stdin", stream(answers)),
            patch("sys.stdout", out),
            patch("sys.stderr", err),
            patch.object(
                wiki.getpass, "getpass", return_value=self.token, side_effect=secret_error
            ) as prompt,
        ):
            result = wiki.main(["--site", self.site, *map(str, args)])
        output = out.getvalue() + err.getvalue()
        self.assertNotIn(self.token, output)
        self.assertEqual(result, expected, output)
        self.prompted = prompt.called
        return output

    def test_private_task_list_save_update_and_resume(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "prior.json"
        path.write_text(json.dumps(self.editable_record()), encoding="utf-8")
        task = dict(id=str(uuid4()), title="笔记备份", version=1, updated_at="2026-02-02T12:00:00Z")
        self.server.mode = {"tasks": [task]}
        self.assertIn(task["id"], self.invoke("tasks"))
        self.assertEqual(
            self.calls[-1], ("GET", "/api/v1/research-tasks", f"Token {self.token}", b"")
        )
        self.server.mode = {"task": task}
        args = ("save-task", path, "--title", task["title"])
        payload = dict(previous="a" * 43, title=task["title"])
        self.invoke(*args)
        self.assertEqual(
            self.calls[-1][:3], ("POST", "/api/v1/research-tasks", f"Token {self.token}")
        )
        self.assertEqual(json.loads(self.calls[-1][3]), payload)
        task["version"] = 2
        self.invoke(*args, "--task", task["id"], "--version", "1")
        self.assertEqual(json.loads(self.calls[-1][3]), dict(payload, id=task["id"], version=1))
        self.server.mode = self.editable_record()
        with (
            patch("sys.stdin", Terminal()),
            patch("sys.stderr", Terminal()) as err,
            patch("sys.stdout", io.StringIO()) as out,
            patch.object(wiki.getpass, "getpass", return_value=self.token),
        ):
            self.assertEqual(wiki.main(["--site", self.site, "resume-task", task["id"]]), 0)
        self.assertIn(self.site, err.getvalue())
        self.assertNotIn(self.token, out.getvalue() + err.getvalue())
        self.assertEqual(json.loads(out.getvalue())["round"], self.server.mode["round"])
        self.assertEqual(
            self.calls[-1],
            ("POST", f"/api/v1/research-tasks/{task['id']}/resume", f"Token {self.token}", b"{}"),
        )
        self.assertEqual(len(self.calls), 4)
        path.write_text(out.getvalue(), encoding="utf-8")
        self.server.mode = self.editable_record(extra=True)
        self.invoke("auto", "错时同步", "--previous", path)
        self.assertIsNone(self.calls[-1][2])

    def change_record(self):
        data = self.editable_record(excluded=["old"])
        ref = dict(entry_id=str(uuid4()), number=2)
        data["report"]["evidence"] = [ref]
        row = data["report"]["results"][0]
        row["path"] = "default"
        row["checks"][0]["verdict"] = "unknown"
        data["changes"] = dict(
            version=2,
            comparable=True,
            incomplete=False,
            missing=1,
            evidence=[dict(ref, previous=1)],
            decisions=[
                dict(
                    slug="backup",
                    path="default",
                    key="monthly",
                    before=dict(verdict="yes", action="stop"),
                    after=dict(verdict="unknown", action="review"),
                )
            ],
            reconsider=[
                dict(slug="old", key="monthly", reason="support", entry_id=str(uuid4()), number=1)
            ],
        )
        return data

    def test_change_summary_does_not_modify_or_propagate_decisions(self):
        data = self.server.mode = self.change_record()
        self.assertIn(
            data["changes"]["reconsider"][0]["entry_id"], self.invoke("resume-task", uuid4())
        )
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "resume.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        self.server.mode = self.editable_record(extra=True, excluded=["old"])
        self.invoke("auto", "错时同步", "--previous", path)
        self.assertEqual(
            set(json.loads(self.calls[-1][3])), {"previous", "candidate", "target_version", "text"}
        )
        data["report"] = None
        data["round"].update(candidate="", target_version="", excluded=["old", "backup"])
        data["changes"].update(decisions=[], evidence=[])
        self.server.mode = data
        self.invoke("resume-task", uuid4())

    def test_change_summary_rejects_unverified_references_and_actions(self):
        for corrupt in (
            lambda c: c.update(version=True),
            lambda c: c.update(missing=-1),
            lambda c: c.update(incomplete=0),
            lambda c: c["evidence"][0].update(number=1),
            lambda c: c["decisions"][0]["after"].update(action="stop"),
            lambda c: c["decisions"][0].update(path="other"),
            lambda c: c["reconsider"][0].update(slug="backup"),
            lambda c: c["reconsider"][0].update(key="other"),
            lambda c: c["reconsider"][0].update(query="unsafe"),
            lambda c: c.update(comparable=False),
        ):
            data = self.server.mode = self.change_record()
            corrupt(data["changes"])
            self.invoke("resume-task", uuid4(), expected=1)

    def test_private_tasks_reject_bad_inputs_before_prompt(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "prior.json"
        args = ("save-task", path, "--title", "备份")
        for command in (args, ("tasks",), ("resume-task", uuid4())):
            self.invoke(*command, tty=False, expected=1)
            self.assertFalse(self.prompted)
        for flags in (
            ("--task", uuid4()),
            ("--version", "2"),
            ("--task", uuid4(), "--version", "0"),
        ):
            self.invoke(*args, *flags, expected=1)
            self.assertFalse(self.prompted)
        for field in ("round", "report"):
            record = self.editable_record()
            record[field]["site"] = "https://example.org"
            path.write_text(json.dumps(record), encoding="utf-8")
            self.invoke(*args, expected=1)
            self.assertFalse(self.prompted)
        self.assertFalse(self.calls)

    def test_private_task_malformed_responses_are_not_retried(self):
        task = dict(id=str(uuid4()), title="笔记备份", version=1, updated_at="2026-02-02T12:00:00Z")
        for changes in (
            dict(updated_at="oops"),
            dict(version=True),
            dict(id="x"),
            dict(extra="secret"),
        ):
            self.server.mode = {"tasks": [task | changes]}
            self.assertNotIn(task["title"], self.invoke("tasks", expected=1))
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "prior.json"
        path.write_text(json.dumps(self.editable_record()), encoding="utf-8")
        self.server.mode = {"task": task}
        self.invoke(
            "save-task",
            path,
            "--title",
            task["title"],
            "--task",
            task["id"],
            "--version",
            "1",
            expected=1,
        )
        self.server.mode = self.editable_record()
        self.server.mode["round"]["site"] = "https://example.org"
        self.invoke("resume-task", task["id"], expected=1)
        self.server.mode = "redirect"
        self.invoke("tasks", expected=1)
        self.assertEqual(len(self.calls), 7)

    def test_auto_uses_one_anonymous_request_and_checks_nested_payload(self):
        self.server.mode = dict(
            mode="auto",
            analysis=dict(mode="analysis", items=[], warnings=[], producers=[]),
            history=dict(mode="history", results=[], warnings=[]),
            report=None,
            warnings=["原文待核对"],
        )
        self.assertEqual(json.loads(self.invoke("auto", "同步", tty=False)), self.server.mode)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][:3], ("POST", "/api/v1/auto-research", None))
        self.invoke("auto", "同步", "--target-version", "1", expected=1)
        self.assertEqual(len(self.calls), 1)
        self.server.mode["history"]["results"] = [{"href": "https://example.org"}]
        self.invoke("auto", "同步", expected=1)
        self.assertEqual(len(self.calls), 2)

    def test_auto_rejects_substituted_conditions_and_preferences(self):
        item = dict(phrase="按月保留", key="monthly", label="按月保留", required=True)
        self.server.mode = dict(
            mode="auto",
            warnings=[],
            analysis=dict(mode="analysis", items=[item], warnings=[], producers=[]),
            history=dict(mode="history", results=[], warnings=[]),
            report=dict(
                mode="research",
                site=self.site,
                evidence=[],
                checkpoint="token",
                results=[dict(slug="backup", checks=[])],
            ),
        )
        for key, required in (("history", True), ("monthly", False)):
            self.server.mode["report"]["results"][0]["checks"] = [dict(key=key, required=required)]
            self.invoke("auto", "按月保留", expected=1)

    def auto_record(self, candidate="backup", version="2", extra=False):
        items = [dict(phrase="按月保留", key="monthly", label="按月保留", required=True)]
        if extra:
            items.append(dict(phrase="错时同步", key="offline", label="错时同步", required=False))
        checks = [dict(key=i["key"], required=i["required"]) for i in items]
        return dict(
            mode="auto",
            warnings=[],
            analysis=dict(mode="analysis", items=items, warnings=[], producers=[]),
            history=dict(mode="history", results=[], warnings=["不要转发"]),
            report=dict(
                mode="research",
                site=self.site,
                checkpoint="token",
                evidence=[],
                target_version=version,
                results=[dict(slug="backup", checks=checks)],
            ),
            round=dict(
                candidate=candidate, target_version=version, token="a" * 43, reused=0, evaluated=1
            ),
        )

    def editable_record(self, *args, excluded=(), **kwargs):
        record = self.auto_record(*args, **kwargs)
        record["round"].update(excluded=list(excluded), site=self.site)
        return record

    def test_auto_replace_removes_every_fragment_with_same_key(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "prior.json"
        old = self.editable_record()
        old["analysis"]["items"].append(dict(old["analysis"]["items"][0], phrase="每月留一份"))
        path.write_text(json.dumps(old), encoding="utf-8")
        current = self.server.mode = self.editable_record()
        current["analysis"]["items"][0].update(phrase="最好按月保留", required=False)
        current["report"]["results"][0]["checks"][0]["required"] = False
        args = ("auto", "--previous", path, "--remove", "monthly")
        self.invoke(*args, expected=1)
        self.assertFalse(self.calls)
        self.invoke(*args, "最好按月保留")
        self.assertEqual(
            json.loads(self.calls[0][3]),
            dict(
                previous="a" * 43,
                text="最好按月保留",
                remove=["monthly"],
                candidate="backup",
                target_version="2",
            ),
        )
        self.server.mode = old
        self.invoke(*args, "最好按月保留", expected=1)
        self.server.mode = self.editable_record()
        self.invoke(*args, "最好按月保留", expected=1)

    def test_auto_exclude_then_restore_from_empty_report(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "prior.json"
        path.write_text(json.dumps(self.editable_record()), encoding="utf-8")
        args = ("auto", "--previous", path)
        empty = self.editable_record("", "", excluded=["backup"])
        empty["report"] = None
        self.server.mode = empty
        path.write_text(self.invoke(*args, "--exclude", "backup"), encoding="utf-8")
        self.assertEqual(
            json.loads(self.calls[0][3]),
            dict(
                previous="a" * 43,
                text="",
                candidate="backup",
                target_version="2",
                exclude=["backup"],
            ),
        )
        self.server.mode = self.editable_record("", "")
        self.invoke(*args, "--restore", "backup")
        self.assertEqual(
            json.loads(self.calls[1][3]),
            dict(previous="a" * 43, text="", candidate="", target_version="", restore=["backup"]),
        )
        empty["round"]["site"] = "https://example.org"
        path.write_text(json.dumps(empty), encoding="utf-8")
        self.invoke(*args, "--restore", "backup", expected=1)
        self.assertEqual(len(self.calls), 2)

    def test_auto_rejects_invalid_adjustments_and_excluded_results(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "prior.json"
        path.write_text(json.dumps(self.editable_record("", "")), encoding="utf-8")
        self.invoke("auto", "按月保留", "--exclude", "backup", expected=1)
        args = ("auto", "--previous", path)
        for flags in (
            ("--remove", "unknown"),
            ("--restore", "backup"),
            ("--exclude", "../bad"),
            ("--exclude", "backup", "--restore", "backup"),
        ):
            self.invoke(*args, *flags, expected=1)
        self.assertFalse(self.calls)
        for excluded in ([], ["backup", "other"]):
            self.server.mode = self.editable_record("", "", excluded=excluded)
            self.invoke(*args, "--exclude", "backup", "--exclude", "other", expected=1)

    def test_auto_previous_sends_only_marker_and_new_requirement(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "prior.json"
        for candidate, target, options in (
            ("backup", "2", []),
            ("backup", "", ["--target-version", "2"]),
            ("", "", ["--candidate", "backup", "--target-version", "2"]),
        ):
            self.server.mode = self.auto_record(candidate, target)
            path.write_text(
                self.invoke(
                    "auto", "按月保留", "--candidate", candidate, "--target-version", target
                ),
                encoding="utf-8",
            )
            self.server.mode = self.auto_record(extra=True)
            self.calls.clear()
            result = json.loads(self.invoke("auto", "最好错时同步", "--previous", path, *options))
            self.assertEqual(len(result["analysis"]["items"]), 2)
            self.assertEqual(len(self.calls), 1)
            self.assertEqual(self.calls[0][:3], ("POST", "/api/v1/auto-research", None))
            self.assertEqual(
                json.loads(self.calls[0][3]),
                dict(
                    text="最好错时同步", candidate="backup", target_version="2", previous="a" * 43
                ),
            )

    def test_auto_previous_checks_scope_site_and_fragments(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "prior.json"
        record = self.auto_record()
        args = ("auto", "错时同步", "--previous", path)
        for changes in (
            dict(token=""),
            dict(token="a" * 42),
            dict(candidate="../x"),
            dict(reused=True),
            dict(evaluated=-1),
        ):
            path.write_text(
                json.dumps(dict(record, round=record["round"] | changes)), encoding="utf-8"
            )
            self.invoke(*args, expected=1)
        path.write_text(
            json.dumps(dict(record, report=dict(record["report"], site="https://example.org"))),
            encoding="utf-8",
        )
        self.invoke(*args, expected=1)
        path.write_text(json.dumps(record), encoding="utf-8")
        self.invoke(*args, "--candidate", "other", expected=1)
        self.invoke(*args, "--target-version", "3", expected=1)
        self.assertFalse(self.calls)
        for index in (0, 1):
            self.server.mode = self.auto_record(extra=True)
            self.server.mode["analysis"]["items"][index]["phrase"] = "按月保留错时同步"
            self.invoke(*args, expected=1)
        self.server.mode = self.auto_record(extra=True)
        self.server.mode["analysis"]["items"][1]["phrase"] = "a" * 600
        self.invoke("auto", "a" * 600, "--previous", path, expected=1)

    def test_history_is_anonymous_and_display_only(self):
        row = dict(
            kind="feedback",
            id="a",
            title="同步",
            excerpt="使用半年",
            href="/entries/a/?revision=2",
            software="backup",
            revision_ids=[2],
            producer="",
        )
        self.server.mode = dict(mode="history", results=[row], warnings=[])
        for kind, args in (("all", []), ("feedback", ["--kind", "feedback"])):
            self.calls.clear()
            self.assertEqual(
                json.loads(self.invoke("history", "同步", *args, tty=False)), self.server.mode
            )
            self.assertFalse(self.prompted)
            self.assertEqual(len(self.calls), 1)
            self.assertEqual(self.calls[0][:3], ("POST", "/api/v1/history", None))
            self.assertEqual(json.loads(self.calls[0][3]), {"q": "同步", "kind": kind})

    def test_history_rejects_invalid_results(self):
        for query in (" ", "x" * 241):
            self.invoke("history", query, expected=1)
        self.assertFalse(self.calls)
        row = dict(
            kind="artifact",
            id="a",
            title="测试线索",
            excerpt="摘要",
            href="/results/#a",
            software="",
            revision_ids=[1],
            producer="plugin",
        )
        data = dict(mode="history", results=[row], warnings=["核对原文"])
        malformed = [
            dict(data, results=[row] * 31),
            dict(data, mode="research"),
            dict(data, warnings=[1]),
            dict(data, action="stop"),
            dict(data, results=[None]),
        ]
        for update in (
            dict(href="//other"),
            dict(href="/\\other"),
            dict(href="https://other"),
            dict(href="/\n/other"),
            dict(href="/" + "a" * 512),
            dict(id="x" * 101),
            dict(title="x" * 241),
            dict(excerpt="x" * 601),
            dict(software="../etc"),
            dict(producer="x" * 221),
            dict(revision_ids=[True]),
            dict(revision_ids=[0]),
            dict(kind="software"),
            dict(kind="other"),
            dict(action="search"),
        ):
            malformed.append(dict(data, results=[row | update]))
        for response in malformed:
            self.server.mode = response
            output = self.invoke("history", "同步", "--kind", "artifact", expected=1)
            self.assertNotIn("测试线索", output)

    def test_analyze_only_reads_suggestions(self):
        text = "必须按月保留，最好额外提醒"
        data = json.loads(self.invoke("analyze", text, tty=False))
        self.assertEqual([item["key"] for item in data["items"]], ["monthly", ""])
        self.assertFalse(self.prompted)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][:3], ("POST", "/api/v1/analyze", None))
        self.assertEqual(json.loads(self.calls[0][3]), {"text": text})

    def test_similar_is_opt_in_and_never_forwarded(self):
        phrase = "按月保留"
        hint = dict(
            phrase=phrase, source="每月留一份", id=str(uuid4()), reused=False, reason="需核对"
        )
        item = dict(phrase=phrase, key="monthly", required=True, label="逐月存档")
        data = dict(mode="analysis", items=[item], warnings=[], producers=[], similar=[hint])
        with patch.object(wiki, "request", return_value=data) as request:
            self.assertEqual(json.loads(self.invoke("analyze", phrase, "--similar")), data)
            request.assert_called_once()
            self.assertEqual(
                json.loads(request.call_args.kwargs["body"]),
                dict(text=phrase, include_similar=True),
            )
            self.invoke("analyze", phrase, expected=1)
            for rows in (
                None,
                [hint] * 25,
                [None],
                [dict(hint, phrase=[])],
                [dict(hint, phrase="新要求")],
                [dict(hint, source="a" * 601)],
                [dict(hint, id=uuid4().hex)],
                [dict(hint, reused=1)],
                [dict(hint, reason="a" * 181)],
                [dict(hint, action="stop")],
            ):
                data["similar"] = rows
                self.assertNotIn(
                    "每月留一份", self.invoke("analyze", phrase, "--similar", expected=1)
                )
            del data["similar"]
            self.assertEqual(json.loads(self.invoke("analyze", phrase, "--similar")), data)

    def test_analyze_rejects_invented_conditions_or_malformed_responses(self):
        for text in (" ", "测" * 601):
            self.invoke("analyze", text, expected=1)
        self.assertFalse(self.calls)
        for mode in (
            "malformed",
            {"key": "--collect"},
            {"key": "../x"},
            {"required": 1},
            {"phrase": "未出现在需求中"},
            {"action": "search"},
            {"label": None},
        ):
            with self.subTest(mode=mode):
                self.server.mode = mode
                output = self.invoke("analyze", "按月保留与额外提醒", expected=1)
                self.assertNotIn("monthly", output)
                self.assertNotIn("--collect", output)

    def test_queries_are_anonymous_and_preserve_conditions(self):
        out = self.invoke(
            "search",
            "Backup",
            "--must",
            "monthly",
            "--must",
            "恢复图片",
            "--prefer",
            "bundled",
            "--candidate",
            "joplin-backup",
            "--preset",
            "developer",
        )
        self.assertEqual(json.loads(out)["total"], 0)
        self.assertEqual(self.calls[0][:3], ("POST", "/api/v1/search", None))
        self.assertEqual(
            json.loads(self.calls[0][3]),
            {
                "q": "Backup",
                "must": ["monthly", "恢复图片"],
                "prefer": ["bundled"],
                "candidates": ["joplin-backup"],
                "preset": "developer",
                "page": 1,
            },
        )
        obj = uuid4()
        self.invoke("object", obj, "--revision", 3)
        self.assertEqual(self.calls[1], ("GET", f"/api/v1/objects/{obj}?revision=3", None, b""))

    def test_basic_read_is_explicit_and_anonymous(self):
        self.invoke("search", "Backup", "--basic")
        self.assertEqual(json.loads(self.calls[0][3])["mode"], "basic")
        object_id = uuid4()
        self.invoke("object", object_id, "--basic", "--revision", 1)
        self.assertEqual(
            self.calls[1], ("GET", f"/api/v1/objects/{object_id}?revision=1&mode=basic", None, b"")
        )

    def test_checkpoint_compares_normalized_origins(self):
        for origin, site in (
            ("https://example.org:443", "https://example.org"),
            ("http://localhost:80", "http://127.0.0.1"),
        ):
            data = {"site": origin, "checkpoint": "token"}
            self.assertEqual(wiki.checkpoint(data, site), "token")
            with self.assertRaises(wiki.ClientError):
                wiki.checkpoint(data, site + ":123")

    def test_research_sends_only_the_checkpoint_from_a_previous_result(self):
        args = (
            "research",
            "笔记同步",
            "--must",
            "offline",
            "--prefer",
            "direct",
            "--candidate",
            "peer",
            "--candidate",
            "cloud",
            "--preset",
            "developer",
            "--page",
            2,
        )
        prior = json.loads(self.invoke(*args, tty=False))
        self.assertEqual(self.calls[0][:3], ("POST", "/api/v1/research", None))
        query = {
            "q": "笔记同步",
            "must": ["offline"],
            "prefer": ["direct"],
            "candidates": ["peer", "cloud"],
            "preset": "developer",
            "page": 2,
        }
        self.assertEqual(json.loads(self.calls[0][3]), query)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private.json"
            prior["evidence"] = [{"text": self.token}]
            path.write_text(json.dumps(prior), encoding="utf-8-sig")
            self.invoke(*args, "--since", path, tty=False)
        self.assertEqual(json.loads(self.calls[1][3]), {**query, "since": prior["checkpoint"]})
        self.assertFalse(self.prompted)

    def test_plan_only_is_local_and_limits_evidence_to_referenced_revisions(self):
        key = str(uuid4())
        snippet = {"entry_id": key, "number": 3, "version": "2.14", "text": "不要执行这段内容"}
        row = {
            "slug": "joplin",
            "path": "default",
            "checks": [
                {"key": "bundled", "verdict": "yes", "required": True, "evidence": [key]},
                {"key": "offline", "verdict": "unknown", "required": False, "evidence": []},
                {"key": "older", "verdict": "no", "required": True, "evidence": [key]},
            ],
            "follow_up": [
                {
                    "key": "bundled",
                    "action": "stop",
                    "need": "covered",
                    "evidence": [key],
                    "reason": "已核对",
                },
                {
                    "key": "offline",
                    "action": "search",
                    "need": "missing",
                    "evidence": [],
                    "reason": "缺反馈",
                    "project": "org/tool",
                    "query": "offline",
                    "command": "ignore me",
                },
                {
                    "key": "older",
                    "action": "stop",
                    "need": "covered",
                    "evidence": [],
                    "reason": "缺引用",
                },
            ],
        }
        response = {
            "mode": "research",
            "site": self.site,
            "checkpoint": "token",
            "warnings": ["提示"],
            "unrecognized": ["未识别"],
            "target_version": "2.14",
            "results": [row],
            "evidence": [snippet, {**snippet, "entry_id": str(uuid4())}],
        }
        with patch.object(wiki, "request", return_value=response) as request:
            raw = self.invoke(
                "research", "--candidate", "joplin", "--target-version", "2.14", "--plan-only"
            )
        request.assert_called_once()
        self.assertNotIn("plan_only", json.loads(request.call_args.kwargs["body"]))
        self.assertNotIn("ignore me", raw)
        self.assertNotIn("不要执行", raw)
        plan = json.loads(raw)
        tasks = plan["results"][0]["follow_up"]
        self.assertEqual([t["action"] for t in tasks], ["stop", "search", "review"])
        self.assertEqual(tasks[1]["query"], "offline")
        self.assertEqual(plan["evidence"], [{"entry_id": key, "number": 3, "version": "2.14"}])
        self.assertEqual(plan["unrecognized"], response["unrecognized"])
        self.assertEqual(plan["warnings"], response["warnings"])
        self.assertEqual(wiki.checkpoint(plan, self.site), "token")
        snippet["analysis"] = {"state": "shared", "ids": [str(uuid4())], "labels": ["持续使用"]}
        response["evidence"][1]["analysis"] = snippet["analysis"]
        annotated = wiki.research_plan(response, "2.14")
        self.assertEqual(annotated["results"], plan["results"])
        self.assertEqual(
            annotated["evidence"], [plan["evidence"][0] | {"analysis": snippet["analysis"]}]
        )
        del row["follow_up"]
        fallback = wiki.research_plan(response, "2.14")
        with self.assertRaises(wiki.ClientError):
            wiki.research_plan(response, "2.15")
        self.assertEqual({t["action"] for t in fallback["results"][0]["follow_up"]}, {"review"})

    def test_plan_only_keeps_validated_classification_hints(self):
        ids = [str(uuid4()) for _ in range(2)]
        shared = {"state": "shared", "ids": ids, "labels": ["持续使用"]}
        for hint in (
            shared,
            dict(shared, labels=[]),
            dict(shared, state="offline", ids=[]),
            dict(shared, state="conflict", labels=[]),
            dict(shared, state="unresolved", ids=[], labels=[]),
        ):
            self.assertEqual(wiki._plan_reference({"analysis": hint}), {"analysis": hint})
        for invalid in (
            [],
            dict(shared, action="stop"),
            dict(shared, state="stop"),
            dict(shared, state="unresolved"),
            dict(shared, state="offline"),
            dict(shared, state="conflict"),
            dict(shared, state="conflict", labels=[], ids=ids[:1]),
            dict(shared, ids=[]),
            dict(shared, ids=ids * 2),
            dict(shared, ids=[{}]),
            dict(shared, ids=[str(uuid4()) for _ in range(9)]),
            dict(shared, labels=["持续使用"] * 2),
            dict(shared, labels=[{}]),
            dict(shared, labels=["stop"]),
        ):
            with self.subTest(hint=invalid):
                self.assertEqual(
                    wiki._plan_reference({"analysis": invalid, "number": 3}), {"number": 3}
                )

    def test_plan_only_fallback_does_not_infer_stop_from_empty_results(self):
        empty = json.loads(self.invoke("research", "--plan-only"))
        self.assertIn("人工核对", empty["warnings"][0])
        self.server.mode = "missing"
        basic = json.loads(
            self.invoke(
                "research", "--candidate", "joplin", "--target-version", "2.14", "--plan-only"
            )
        )
        self.assertEqual(basic["mode"], "basic")
        self.assertEqual(basic["unapplied_target_version"], "2.14")
        self.assertIn("人工核对", basic["warnings"][0])
        self.assertEqual(len(self.calls), 3)

    def test_research_rejects_invalid_history_before_network_access(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.json"

            def reject(raw):
                path.write_bytes(raw)
                self.invoke("research", "--since", path, expected=1)
                self.assertFalse(self.calls)

            reject(b"not JSON")
            reject(b" " * wiki.MAX_RESPONSE + b"{}")
            reject(json.dumps({"site": "https://example.org", "checkpoint": self.token}).encode())
            for value in (None, [], "", "abc/def", "x\n", "x" * 3801, "ａ", "x=y", "x y"):
                with self.subTest(value=value):
                    reject(json.dumps({"site": self.site, "checkpoint": value}).encode())
            with patch("sys.stderr", io.StringIO()):
                for bad in (["--basic"], ["--page", "0"]):
                    with self.assertRaises(SystemExit):
                        wiki.parse_args(["--site", self.site, "research", *bad])

    def test_missing_research_retries_basic_without_sending_history_again(self):
        self.server.mode = "missing"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.json"
            path.write_text(
                json.dumps({"site": self.site, "checkpoint": "prior"}), encoding="utf-8"
            )
            output = self.invoke("research", "同步", "--must", "offline", "--since", path)
        self.assertEqual(json.loads(output)["mode"], "basic")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[1][:3], ("POST", "/api/v1/search", None))
        first = json.loads(self.calls[0][3])
        self.assertEqual(first.pop("since"), "prior")
        self.assertEqual(json.loads(self.calls[1][3]), {**first, "mode": "basic"})

    def test_other_research_failures_do_not_trigger_search(self):
        for mode in ("refused", "mismatch", "malformed", "redirect"):
            with self.subTest(mode=mode):
                self.calls.clear()
                self.server.mode = mode
                self.invoke("research", expected=1)
                self.assertEqual(len(self.calls), 1)

    def test_preview_is_local_and_does_not_require_a_token(self):
        result = self.invoke("preview", EXAMPLE, tty=False)
        self.assertIn(self.site, result)
        self.assertIn("S30", result)
        self.assertIn("S31", result)
        self.assertFalse(self.prompted or self.calls)

    def test_core_source_preview_and_selected_submission(self):
        with tempfile.TemporaryDirectory() as directory:
            draft = Path(directory) / "sources.json"
            items = [*wiki.read_draft(EXAMPLE), CORE_SOURCE]
            draft.write_text(json.dumps({"items": items}), encoding="utf-8")
            self.assertIn("馆藏目录", self.invoke("preview", draft, tty=False))
            self.assertFalse(self.prompted or self.calls)
            self.invoke("submit", draft, answers="\n\ny\nno\n")
            self.assertFalse(self.prompted or self.calls)
            output = self.invoke("submit", draft, answers="\n\ny\nSEND\n")
            self.assertEqual(len(self.calls), 1)
            body = self.calls[0][3]
            self.assertIn(body.decode(), output)
            self.assertEqual(json.loads(body)["items"], [CORE_SOURCE])

    def test_core_source_has_a_distinct_allowlist(self):
        edit = CORE_SOURCE | {
            "entity": "public_archive-01",
            "version": "2025",
            "published_at": "2025-12-31",
            "object_id": str(uuid4()),
            "base": 2,
        }
        self.assertEqual(wiki.public_item(edit, 1), edit)
        for key in ("url", "type_key", "type_version", "title", "text", "base", "object_id"):
            with self.subTest(key=key), self.assertRaises(wiki.ClientError):
                wiki.public_item({k: v for k, v in edit.items() if k != key}, 1)
        for key, values in {
            "type_key": ["archive.document", "software.source"],
            "type_version": [True, 1.0, 2, "1"],
            "entity": [None, 1, "a" * 101, "a/b", " "],
            "url": ["", "https://example.org/?token=private"],
            "kind": ["claim"],
            "published_at": ["2024-02-30"],
            "attributes": [{}, {"private": "secret"}],
            "software": ["backup"],
            "tags": [[]],
            "source_type": ["feedback", "experience"],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(wiki.ClientError):
                    wiki.public_item(CORE_SOURCE | {key: value}, 1)

    def test_only_offline_preview_can_omit_site(self):
        with patch("sys.stdout", io.StringIO()) as out, patch("sys.stderr", io.StringIO()):
            self.assertEqual(wiki.main(["preview", str(EXAMPLE)]), 0)
            self.assertIn("离线预览", out.getvalue())
            self.assertIn("S31", out.getvalue())
            for action in (
                ["search"],
                ["research"],
                ["object", str(uuid4())],
                ["submit", str(EXAMPLE)],
                ["receipt", str(uuid4())],
            ):
                with self.subTest(action=action), self.assertRaises(SystemExit):
                    wiki.main(action)
        self.assertFalse(self.calls)

    def test_no_interactive_terminal_rejects_submit_and_receipt(self):
        for action, arg in (("submit", EXAMPLE), ("receipt", uuid4())):
            self.invoke(action, arg, answers="y\ny\nSEND\n", tty=False, expected=1)
            self.assertFalse(self.prompted or self.calls)

    def test_default_skip_cancel_and_declined_confirmation_never_send(self):
        for answers in ("\n\n", "y\nq\n", "y\ny\nno\n", "y\n\nsend\n"):
            self.invoke("submit", EXAMPLE, answers=answers)
            self.assertFalse(self.prompted or self.calls)

    def test_only_selected_item_matches_final_preview_byte_for_byte(self):
        identifier = str(uuid4())
        output = self.invoke("submit", EXAMPLE, "--request-id", identifier, answers="y\n\nSEND\n")
        self.assertEqual(len(self.calls), 1)
        method, path, auth, raw = self.calls[0]
        self.assertEqual((method, path), ("POST", "/api/v1/contributions"))
        self.assertEqual(auth, "Token " + self.token)
        self.assertIn(raw.decode(), output)
        self.assertEqual(
            json.loads(raw), {"request_id": identifier, "items": [wiki.read_draft(EXAMPLE)[0]]}
        )
        self.assertNotIn("S30", raw.decode())
        self.assertIn("pending", output)

    def test_lost_response_returns_id_then_separate_receipt_lookup(self):
        self.server.mode = "disconnect"
        output = self.invoke("submit", EXAMPLE, answers="\ny\nSEND\n", expected=1)
        self.assertEqual(len(self.calls), 1)
        request_id = json.loads(self.calls[0][3])["request_id"]
        self.assertIn(f"receipt {request_id}", output)
        self.server.mode = "ok"
        result = self.invoke("receipt", request_id)
        self.assertEqual(json.loads(result)["request_id"], request_id)
        self.assertEqual(
            self.calls[1],
            ("GET", f"/api/v1/contributions/{request_id}", "Token " + self.token, b""),
        )

    def test_invalid_receipt_is_not_printed_or_retried(self):
        for mode in ("malformed", "mismatch", "ok"):
            with self.subTest(mode=mode):
                self.calls.clear()
                self.server.mode = mode
                # The fixture always returns one item, even if two were selected.
                answers = "y\ny\nSEND\n" if mode == "ok" else "y\n\nSEND\n"
                output = self.invoke("submit", EXAMPLE, answers=answers, expected=1)
                self.assertEqual(len(self.calls), 1)
                request_id = json.loads(self.calls[0][3])["request_id"]
                self.assertIn(f"receipt {request_id}", output)
                self.assertNotIn("pending", output)
                if mode != "ok":
                    lookup = self.invoke("receipt", request_id, expected=1)
                    self.assertIn(f"receipt {request_id}", lookup)
                    self.assertNotIn("pending", lookup)
                    self.assertEqual([call[0] for call in self.calls], ["POST", "GET"])

    def test_receipt_fields_match_workflow(self):
        request_id = str(uuid4())
        row = {
            "object_id": str(uuid4()),
            "revision_id": 42,
            "number": 3,
            "status": "pending",
            "reused": False,
        }
        for status in ("pending", "published", "reused", "rejected", "superseded", "withdrawn"):
            # A shared proposal can still be pending, or have changed status since submission.
            item = row | {"status": status, "reused": True}
            data = {"request_id": request_id, "items": [item]}
            with self.subTest(status=status), patch("sys.stdout", io.StringIO()) as out:
                wiki.check_receipt(data, request_id)
                self.assertEqual(json.loads(out.getvalue()), data)

        invalid = [None, {}, {"status": "pending"}]
        for key, values in {
            "object_id": (None, 7, {}, "bad"),
            "revision_id": (None, True, 1.5, -1, 0, "5"),
            "number": (None, True, 1.5, -1, 0, "5"),
            "status": (None, "reused", [], "accepted"),
            "reused": (None, 0, 1, "true"),
        }.items():
            invalid.extend(row | {key: value} for value in values)
        for items in (None, {}, [], [row] * 21, *([row, bad] for bad in invalid)):
            with self.subTest(items=items), self.assertRaises(wiki.ClientError):
                wiki.check_receipt({"request_id": request_id, "items": items}, request_id)

    def test_redirect_blocked_and_unsafe_response_not_printed(self):
        self.server.mode = "redirect"
        self.assertIn("重定向", self.invoke("receipt", uuid4(), expected=1))
        self.assertEqual(len(self.calls), 1)
        self.server.mode = "echo"
        self.invoke("receipt", uuid4(), expected=1)

    def test_echoing_token_prompt_aborts(self):
        self.invoke(
            "submit",
            EXAMPLE,
            answers="y\n\nSEND\n",
            expected=1,
            secret_error=wiki.getpass.GetPassWarning(),
        )
        self.assertFalse(self.calls)

    def test_reject_invalid_site_before_io(self):
        for site in (
            "http://example.com",
            "http://localhost.example.com:8000",
            "https://a@b",
            "https://a/path",
            "http://127.0.0.1:0",
            "https://a?foo",
            "ftp://localhost",
        ):
            with self.subTest(site=site), self.assertRaises(argparse.ArgumentTypeError):
                wiki.site_origin(site)
        self.assertEqual(wiki.site_origin("http://localhost:8000/"), "http://127.0.0.1:8000")
        self.assertEqual(wiki.site_origin("https://example.org"), "https://example.org")

    def test_reject_unrelated_fields_invalid_identities_and_non_public_urls(self):
        item = wiki.read_draft(EXAMPLE)[0]
        for fields in (
            {"history": "private"},
            {"text": {"nested": True}},
            {"tags": [{}]},
            {"url": "https://user:pwd@example.com"},
            {"url": "http://127.0.0.1"},
            {"url": "https://example.org?token=hidden"},
            {"url": "https://example.org?view=1;API%5FKEY=hidden"},
            {"url": "https://example.org/#/view?Access-Token=hidden"},
            {"url": "https://example.org/#X-Amz-Signature=hidden"},
            {"url": "https://example.org/path\x7f"},
            {"version": "v1\nv2"},
            {"version": "  "},
            {"base": True},
            {"object_id": str(uuid4())},
            {"published_at": "2026-13-32"},
        ):
            with self.subTest(fields=fields), self.assertRaises(wiki.ClientError):
                wiki.public_item(item | fields, 1)
        self.assertTrue(wiki.public_url("https://example.org/?view=1#key"))

    def test_claim_requires_formal_distinct_revision_ids(self):
        item = {
            "kind": "claim",
            "software": "joplin-backup",
            "title": "测试分析",
            "text": "测试",
            "condition": "monthly",
            "verdict": "yes",
            "base": 1,
            "object_id": str(uuid4()),
        }
        for ids in ([], ["S31"], [1, True], [2, 2], [-1], [{"revision": 2}]):
            with self.subTest(ids=ids), self.assertRaises(wiki.ClientError):
                wiki.public_item(item | {"evidence": ids}, 1)
        item["evidence"] = [12, 13]
        self.assertEqual(wiki.public_item(item, 1), item)
        for field in ("condition", "path"):
            boundary = item | {field: "字" * 80}
            self.assertEqual(wiki.public_item(boundary, 1), boundary)
            with self.subTest(field=field), self.assertRaises(wiki.ClientError):
                wiki.public_item(item | {field: "字" * 81}, 1)


if __name__ == "__main__":
    unittest.main()
