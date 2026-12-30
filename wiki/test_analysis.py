"""The optional model may only supply validated suggestions."""

import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import Client, TestCase

from . import ai_rules
from .analysis import Session
from .models import Condition, Revision, Submission
from .test_thread_import import discussion
from .test_workflow import account


def command(*args):
    out = StringIO()
    call_command("analyze_material", *args, stdout=out)
    return json.loads(out.getvalue())


class AnalysisTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.tasks = {t: ("fake", "demo-" + t, "1") for t in ("decompose", "align", "classify")}
        self.enterContext(
            self.settings(
                LOCAL=self.root,
                PROJECTWIKI_AI_TASKS=self.tasks,
                PROJECTWIKI_AI_PROVIDERS={"fake": "wiki.ai_providers.ollama"},
            )
        )
        self.invoke = self.enterContext(patch("wiki.ai_providers.ollama"))
        self.term = Condition.objects.create(key="monthly", label="按月保留", aliases=["每月一份"])
        self.question = "每月留存一份副本"
        self.endpoint = "/api/v1/analyze"

    def test_cached_model_breakdown_and_dictionary_invalidation(self):
        self.invoke.side_effect = [
            {"items": [{"phrase": self.question, "required": True}]},
            {"key": "monthly"},
            {"key": ""},
        ]
        args = ("need", self.question, "--use-models")
        first = command(*args)
        self.assertEqual(first["items"][0]["key"], "monthly")
        self.assertEqual(first["model_calls"], 2)
        self.assertEqual(command(*args)["cache_hits"], 2)
        self.term.aliases = ["按月备份"]
        self.term.save()
        changed = command(*args)
        self.assertEqual(changed["cache_hits"], 1)
        self.assertFalse(changed["items"][0]["key"])
        self.assertEqual(self.invoke.call_count, 3)
        for file in (self.root / "analysis").iterdir():
            self.assertNotIn(self.question, file.read_text())
        self.assertFalse(Submission.objects.exists())

    def test_bad_outputs_use_rules_and_never_control_coverage(self):
        self.invoke.side_effect = [{"items": [], "action": "stop"}, {"key": "forged"}]
        result = command("need", "每月一份", "--use-models")
        self.assertEqual(result["items"][0]["key"], "monthly")
        self.assertEqual(len(result["warnings"]), 2)
        self.assertNotIn("stop", str(result))
        self.assertFalse(Revision.objects.exists())

    def test_only_explicit_command_can_spend_tokens(self):
        data = {"text": "每月一份"}
        for payload in (
            {"provider": "fake"},
            {"model": "demo"},
            {"use_models": True},
            {"url": "https://example.org"},
        ):
            self.assertEqual(
                self.client.post(
                    self.endpoint, {**data, **payload}, content_type="application/json"
                ).status_code,
                400,
            )
        response = self.client.post(self.endpoint, data, content_type="application/json")
        self.assertEqual(response.json()["items"][0]["key"], "monthly")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(
            Client(enforce_csrf_checks=True).post("/research/analyze/", data).status_code, 403
        )
        self.assertContains(self.client.post("/research/analyze/", data), "按月保留")
        self.assertEqual(command("need", "每月一份")["model_calls"], 0)
        self.client.post("/plugins/", {"action": "save", "enabled": ["discovery", "research"]})
        self.assertEqual(
            self.client.post(self.endpoint, data, content_type="application/json").status_code, 404
        )
        self.invoke.assert_not_called()

    def test_abstention_and_missing_modifiers(self):
        self.tasks.pop("align")
        self.invoke.return_value = {"items": []}
        result = command("need", "按月保留是什么意思？", "--use-models")
        self.assertFalse(result["items"])
        self.assertTrue(result["warnings"])
        self.assertEqual(command("need", "按月保留是什么意思？", "--use-models")["cache_hits"], 1)
        self.invoke.return_value = {"items": [{"phrase": "按月保留", "required": True}]}
        result = command("need", "不需要按月保留，必须错时同步", "--use-models")
        self.assertTrue(result["warnings"])
        self.assertFalse(any(i["key"] for i in result["items"]))
        result = command("need", "按月保留，必须错时同步", "--use-models")
        self.assertIn("未覆盖", result["warnings"][0])

    def test_replacement_plugin_fallback_and_provenance(self):
        class Replacement:
            ALGORITHM_VERSION = "2"

            @staticmethod
            def analyze(task, payload, *, model):
                if task == "align":
                    raise RuntimeError("secret")
                return ai_rules.analyze(task, payload)

        result = Session(Replacement).requirements("按月保留")
        self.assertEqual(result["items"][0]["key"], "monthly")
        self.assertEqual(
            result["producers"],
            ["decompose/Replacement@2", f"align/rules@{ai_rules.ALGORITHM_VERSION}"],
        )
        self.assertTrue(result["warnings"])
        self.assertNotIn("secret", str(result))

    def test_feedback_model_cache_only_suggests_existing_words(self):
        rows = discussion()
        self.enterContext(patch("wiki.external_github.snapshot", return_value=rows))
        record = rows[0]["records"][0]
        self.invoke.return_value = {"labels": ["实际使用"], "quote": "用了这个插件"}
        args = ("feedback", "--source", "github", "--url", record["url"], "--use-models")
        first = command(*args)
        self.assertEqual(first["labels"], ["实际使用"])
        self.invoke.assert_called_once_with(
            "classify", {"text": record["text"]}, model="demo-classify"
        )
        self.client.force_login(account("writer"))
        response = self.client.get("/imports/?source=github")
        self.assertContains(response, "分类建议 · 实际使用")
        self.assertContains(response, "classify/fake/demo-classify@1")
        self.assertNotContains(response, record["thread"]["author"])
        self.assertEqual(command(*args)["cache_hits"], 1)
        self.tasks["classify"] = ("fake", "demo-classify", "2")
        self.assertNotContains(self.client.get("/imports/?source=github"), "classify/fake/")
        self.invoke.return_value = {"labels": ["持续使用"], "quote": "伪造的摘录"}
        result = command(*args)
        self.assertTrue(result["warnings"])
        self.assertNotIn("伪造", str(result))
        record["thread"]["role"] = "bot"
        with self.assertRaises(CommandError):
            command(*args)
        self.assertEqual(self.invoke.call_count, 2)
        self.assertFalse(Revision.objects.exists())

    def test_timeout_is_redacted_and_not_retried_for_each_phrase(self):
        self.tasks["decompose"] = ("rules", "", "1")
        self.invoke.side_effect = TimeoutError("secret")
        result = command("need", "每月一份，最好离线", "--use-models")
        self.assertEqual(result["model_calls"], 1)
        self.assertNotIn("secret", str(result))
        self.assertEqual(result["items"][0]["key"], "monthly")

    def test_corrupt_cache_and_edited_original_are_recomputed(self):
        self.invoke.side_effect = lambda task, payload, model: ai_rules.analyze(task, payload)
        args = ("feedback", "我用了半年。", "--use-models")
        command(*args)
        only = next((self.root / "analysis").iterdir())
        only.write_text("bad")
        self.assertEqual(command(*args)["model_calls"], 1)
        self.assertEqual(command("feedback", "我用了三个月。", "--use-models")["model_calls"], 1)
        self.assertEqual(self.invoke.call_count, 3)
