"""Private task storage is distinct from short-lived public round tokens."""

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID

from django.core.cache import cache
from django.test import TestCase
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from . import task_snapshot, workflow
from .discovery.types import Finding
from .models import Entry, ResearchTask
from .samples import populate
from .test_workflow import account, post, source


def authenticated(user):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=user).key}")
    return client


class ResearchTaskTests(TestCase):
    endpoint = "/api/v1/research-tasks"
    auto = "/api/v1/auto-research"
    bundled = "无需另装备份插件"
    scope = {"candidate": "joplin", "target_version": "2.14"}

    @classmethod
    def setUpTestData(cls):
        cls.reviewer = account("reviewer", "review_source")
        cls.editor = account("editor", "edit_analysis")
        populate(cls.editor, cls.reviewer)

    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            self.settings(
                LOCAL=root,
                CACHES={
                    "default": {
                        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                        "LOCATION": str(root),
                    }
                },
            )
        )
        self.addCleanup(cache.clear)
        self.user = account("owner")
        self.owner = authenticated(self.user)
        self.other = authenticated(self.editor)

    def query(self, **options):
        response = self.client.post(self.auto, options, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content[:250])
        data = response.json()
        self.assertTrue(data["round"]["token"])
        return data

    def save(self, result, title="个人备份调研", **options):
        response = self.owner.post(
            self.endpoint,
            {"previous": result["round"]["token"], "title": title, **options},
            format="json",
        )
        self.assertIn(response.status_code, (200, 201), response.content[:250])
        task = response.json()["task"]
        self.assertEqual(set(task), {"id", "title", "version", "updated_at"})
        self.assertEqual(str(UUID(task["id"])), task["id"])
        self.assertEqual(task["title"], title)
        self.assertIs(type(task["version"]), int)
        self.assertIsNotNone(datetime.fromisoformat(task["updated_at"]).tzinfo)
        return task

    def url(self, task, action):
        return f"{self.endpoint}/{task['id']}/{action}"

    def resume(self, task):
        response = self.owner.post(self.url(task, "resume"), {}, format="json")
        self.assertEqual(response.status_code, 200, response.content[:250])
        result = response.json()
        self.assertEqual(result["mode"], "auto")
        self.assertTrue(result["round"]["token"])
        return result

    def test_clear_cache_resume_reuse_and_continue_without_implicit_save(self):
        initial = self.query(text=self.bundled, **self.scope)
        task = self.save(initial)
        snapshot = str(ResearchTask.objects.get().snapshot)
        self.assertNotIn(initial["round"]["token"], snapshot)
        self.assertNotIn("https://", snapshot)
        cache.clear()
        expired = self.client.post(
            self.auto,
            {"previous": initial["round"]["token"], "text": "按月保留"},
            content_type="application/json",
        )
        self.assertEqual(expired.status_code, 400)
        restored = self.resume(task)
        self.assertEqual(
            restored["changes"],
            dict(
                version=1,
                comparable=True,
                evidence=[],
                missing=0,
                decisions=[],
                reconsider=[],
                incomplete=False,
            ),
        )
        state = restored["round"]
        self.assertNotEqual(state["token"], initial["round"]["token"])
        self.assertEqual((state["reused"], state["evaluated"]), (1, 0))
        self.assertEqual(state["target_version"], "2.14")
        self.assertEqual(state["candidate"], "joplin")
        self.assertTrue(any(row["state"] == "unchanged" for row in restored["report"]["evidence"]))
        branch = self.query(previous=state["token"], text="最好长期恢复附件")
        self.assertEqual((branch["round"]["reused"], branch["round"]["evaluated"]), (1, 1))
        self.assertEqual(self.owner.get(self.endpoint).json(), {"tasks": [task]})
        self.assertEqual(self.resume(task)["analysis"]["items"], initial["analysis"]["items"])

    def test_restore_rechecks_new_feedback_and_withdrawn_original(self):
        initial = self.query(text=f"{self.bundled}，最好长期恢复附件", **self.scope)
        task = self.save(initial)
        original = initial["report"]["results"][0]["follow_up"][0]["evidence"][0]
        proposal = post(
            self.editor,
            source(
                software="joplin",
                source_type="feedback",
                version="2.14",
                tags=["遇到问题"],
                text="随附备份插件无法启动",
            ),
        )
        workflow.review(self.reviewer, proposal["revision_id"], "accept")
        cache.clear()
        changed = self.resume(task)
        delta = changed["changes"]
        self.assertEqual(len(delta["evidence"]), 1)
        self.assertEqual(delta["evidence"][0]["previous"], 0)
        (decision,) = delta["decisions"]
        self.assertEqual(decision["key"], "bundled")
        self.assertEqual(decision["before"]["action"], "stop")
        self.assertEqual(decision["after"]["action"], "review")
        self.assertEqual(self.resume(task)["changes"], delta)
        self.assertEqual(changed["round"]["reused"], 1)
        self.assertEqual(changed["report"]["results"][0]["follow_up"][0]["action"], "review")
        self.assertTrue(any(r["state"] == "new" for r in changed["report"]["evidence"]))
        entry = Entry.objects.get(pk=original)
        original_url = entry.current.url
        self.assertTrue(original_url)
        workflow.review(self.reviewer, entry.current_id, "withdraw", reason="撤回")
        current = self.resume(task)
        self.assertGreater(current["changes"]["missing"], 0)
        self.assertNotIn(original, str(current))
        self.assertNotIn(original_url, str(current))
        self.assertNotEqual(current["report"]["results"][0]["follow_up"][0]["action"], "stop")

    def test_saved_baseline_advances_only_on_explicit_update(self):
        task = self.save(self.query(text=self.bundled, **self.scope))
        data = source(
            software="joplin",
            source_type="feedback",
            version="2.14",
            tags=["遇到问题"],
            text="随附备份插件无法启动",
        )
        proposal = post(self.editor, data)
        workflow.review(self.reviewer, proposal["revision_id"], "accept")
        changed = self.resume(task)
        saved = self.save(changed, id=task["id"], version=1)
        self.assertEqual(self.resume(saved)["changes"]["evidence"], [])
        journal = ResearchTask.objects.get().snapshot["journal"]
        self.assertEqual(journal[0]["decisions"], changed["changes"]["decisions"])
        ref = changed["changes"]["evidence"][0]
        update = post(
            self.editor,
            dict(data, object_id=ref["entry_id"], base=1, text="随附备份插件无法启动，已回访"),
        )
        workflow.review(self.reviewer, update["revision_id"], "accept")
        self.assertEqual(
            self.resume(saved)["changes"]["evidence"],
            [dict(entry_id=ref["entry_id"], previous=1, number=2)],
        )

    def test_legacy_task_never_fabricates_new_evidence(self):
        task = self.save(self.query(text=self.bundled, **self.scope))
        row = ResearchTask.objects.get()
        for key in ("baseline", "excluded_versions", "journal"):
            row.snapshot.pop(key)
        row.save()
        result = self.resume(task)
        self.assertFalse(result["changes"]["comparable"])
        self.assertEqual(result["changes"]["evidence"], [])
        saved = self.save(result, id=task["id"], version=1)
        self.assertTrue(self.resume(saved)["changes"]["comparable"])

    def test_watch_excluded_project_in_original_scope_without_restoring(self):
        first = self.query(text=self.bundled, **self.scope)
        excluded = self.query(previous=first["round"]["token"], exclude=["joplin"])
        task = self.save(excluded)
        for version in ("3.0", "2.14"):
            item = post(
                self.editor,
                source(
                    software="joplin",
                    source_type="feedback",
                    version=version,
                    url="https://example.org/" + version,
                    text="随附备份插件已可用",
                    tags=["持续使用"],
                ),
            )
            workflow.review(self.reviewer, item["revision_id"], "accept")
            result = self.resume(task)
            hints = result["changes"]["reconsider"]
            self.assertEqual(len(hints), int(version == "2.14"))
            self.assertEqual(result["round"]["excluded"], ["joplin"])
        self.assertEqual(hints[0]["key"], "bundled")
        self.assertEqual(hints[0]["reason"], "feedback")

    def test_other_candidate_version_does_not_filter_excluded_claims(self):
        first = self.query(text=self.bundled, **self.scope)
        excluded = self.query(previous=first["round"]["token"], exclude=["joplin"])
        scoped = self.query(
            previous=excluded["round"]["token"], candidate="joplin-backup", target_version="3.0"
        )
        saved = self.save(scoped)
        watch = ResearchTask.objects.get().snapshot["baseline"]["watch"]["products"]["joplin"]
        self.assertEqual(watch["target"], "2.14")
        self.assertTrue(any(r[0] == "bundled" and r[3] == "yes" for r in watch["rows"]))
        self.assertFalse(self.resume(saved)["changes"]["reconsider"])

    def test_empty_candidate_set_survives_and_can_be_restored(self):
        first = self.query(text=self.bundled)
        slugs = ["joplin", "joplin-backup"]
        excluded = self.query(previous=first["round"]["token"], exclude=slugs)
        task = self.save(excluded)
        cache.clear()
        resumed = self.resume(task)
        self.assertEqual(sorted(resumed["round"]["excluded"]), slugs)
        self.assertIsNone(resumed["report"])
        result = self.query(previous=resumed["round"]["token"], restore=["joplin"])
        self.assertEqual([r["slug"] for r in result["report"]["results"]], ["joplin"])

    def test_private_metadata_and_all_write_paths(self):
        initial = self.query(text=self.bundled, **self.scope)
        task = self.save(initial)
        version = {"version": task["version"]}
        update = {
            **version,
            "id": task["id"],
            "title": "别人的任务",
            "previous": initial["round"]["token"],
        }
        guest = APIClient()
        self.assertEqual(guest.get(self.endpoint).status_code, 401)
        self.assertEqual(self.other.get(self.endpoint).json(), {"tasks": []})
        self.assertEqual(
            guest.post(
                self.endpoint,
                {"previous": initial["round"]["token"], "title": "新建"},
                format="json",
            ).status_code,
            401,
        )
        for client, status in ((guest, 401), (self.other, 404)):
            for url, data in (
                (self.endpoint, update),
                (self.url(task, "resume"), {}),
                (self.url(task, "delete"), version),
            ):
                with self.subTest(url=url, status=status):
                    response = client.post(url, data, format="json")
                    self.assertEqual(response.status_code, status)
                    self.assertNotIn(task["title"], response.content.decode())
        self.assertEqual(self.owner.get(self.endpoint).json(), {"tasks": [task]})

    def test_stale_update_and_delete_cannot_overwrite_saved_branch(self):
        first = self.query(text=self.bundled, **self.scope)
        task = self.save(first)
        old = {"id": task["id"], "version": task["version"]}
        branch = self.query(previous=first["round"]["token"], text="最好长期恢复附件")
        newest = self.save(branch, title="扩展后", **old)
        self.assertEqual(newest["id"], task["id"])
        self.assertEqual(newest["version"], task["version"] + 1)
        stale = {**old, "title": "过期", "previous": first["round"]["token"]}
        self.assertEqual(self.owner.post(self.endpoint, stale, format="json").status_code, 409)
        delete = self.url(task, "delete")
        self.assertEqual(
            self.owner.post(delete, {"version": task["version"]}, format="json").status_code, 409
        )
        self.assertEqual(self.resume(newest)["analysis"]["items"], branch["analysis"]["items"])
        self.assertEqual(
            self.owner.post(delete, {"version": newest["version"]}, format="json").json(),
            {"deleted": True},
        )
        self.assertEqual(self.owner.get(self.endpoint).json(), {"tasks": []})
        self.assertEqual(
            self.owner.post(self.url(task, "resume"), {}, format="json").status_code, 404
        )

    def test_web_resume_continue_and_update(self):
        root = "/research/tasks/"
        self.assertEqual(self.client.get(root).status_code, 302)
        self.client.force_login(self.user)
        page = self.client.post("/research/auto/", {"text": self.bundled, **self.scope})
        self.assertContains(page, "保存任务")
        save = {"title": "我的备份", "previous": page.context["auto"]["round"]["token"]}
        self.assertRedirects(self.client.post(root + "save/", save), root)
        cache.clear()
        task = self.client.get(root).context["tasks"][0]
        base = root + task["id"] + "/"
        with patch("wiki.research_rounds.save", return_value=""):
            failed = self.client.post(base + "resume/")
            self.assertContains(failed, "开始调研")
            self.assertNotContains(failed, 'name="edit_id"')
        reopened = self.client.post(base + "resume/")
        self.assertContains(reopened, "更新「我的备份」第 1 版")
        branch = self.client.post(
            "/research/auto/",
            dict(
                previous=reopened.context["auto"]["round"]["token"],
                text="最好长期恢复附件",
                edit_id=task["id"],
                edit_version=1,
            ),
        )
        self.assertEqual(branch.context["editing"], task)
        update = dict(
            save, id=task["id"], version=1, previous=branch.context["auto"]["round"]["token"]
        )
        self.assertRedirects(self.client.post(root + "save/", update), root)
        self.assertEqual(self.client.post(root + "save/", update).status_code, 409)
        self.assertRedirects(self.client.post(base + "delete/", {"version": 2}), root)
        self.assertFalse(ResearchTask.objects.exists())

    def test_unknown_claim_prose_is_not_saved(self):
        cell = Finding("test", "unknown", "不应保存的正文", ("claim-id",))
        data = task_snapshot.freeze(
            {
                "cells": {
                    ("finding", "test"): (
                        "digest",
                        cell,
                        ("wiki.discovery.decisions", "decide", "1"),
                    )
                }
            }
        )
        self.assertEqual(data["cells"], [])

    def test_build_change_discards_evaluations_but_keeps_scope(self):
        task = self.save(self.query(text=self.bundled, **self.scope))
        with self.settings(PROJECTWIKI_VERSION="next"):
            result = self.resume(task)
        self.assertEqual(result["round"]["candidate"], "joplin")
        self.assertEqual(result["round"]["evaluated"], 1)
        self.assertTrue(any("站点版本" in w for w in result["warnings"]))

    def test_reject_forged_state_and_invalid_round(self):
        first = self.query(text=self.bundled, **self.scope)
        data = {"title": "调研", "previous": first["round"]["token"]}
        for extra in (
            {"previous": "x" * 43},
            {"title": "  "},
            {"cells": {}},
            {"report": {}},
            {"owner": self.editor.pk},
        ):
            with self.subTest(extra=extra):
                self.assertEqual(
                    self.owner.post(self.endpoint, data | extra, format="json").status_code, 400
                )
        cache.clear()
        self.assertEqual(self.owner.post(self.endpoint, data, format="json").status_code, 400)
        self.assertEqual(self.owner.get(self.endpoint).json(), {"tasks": []})
