import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import TestCase

from . import external_agent, feedback_import, workflow
from .models import Revision, Software
from .test_workflow import account


class FeedbackImportTests(TestCase):
    def setUp(self):
        self.enterContext(self.settings(LOCAL=Path(self.enterContext(TemporaryDirectory()))))
        self.client.force_login(account("writer"))
        Software.objects.create(slug="joplin", name="Joplin", homepage="https://joplinapp.org/")
        self.record = dict(
            kind="source",
            software="joplin",
            title="备份",
            text="I have been using Joplin for two years.",
            url="https://discourse.joplinapp.org/t/use/100/2",
            source_type="feedback",
            tags=["持续使用"],
        )

    def load(self, *items):
        file = settings.LOCAL / "draft.json"
        file.write_text(json.dumps(dict(items=items)), encoding="utf8")
        call_command("refresh_external", "agent", str(file), "--incremental", stdout=StringIO())

    def test_agent_to_review_reuse_and_no_overview(self):
        self.load(self.record, dict(self.record, url="https://discourse.joplinapp.org/t/-/100/2"))
        self.assertFalse(Revision.objects.exists())
        url = "/imports/"
        data = self.client.get(url, dict(source="agent", filter="signals"))
        self.assertContains(data, "持续使用线索")
        (item,) = data.context["page"].object_list
        self.assertEqual(item["software"], "joplin")
        response = self.client.post(url, dict(source="agent", selected=[item["key"]]))
        self.assertEqual(response.status_code, 302)
        row = Revision.objects.get()
        self.assertEqual(row.status, "pending")
        self.assertEqual(row.attributes["tags"], ["持续使用"])
        workflow.review(account("reviewer", "review_source"), row.pk, "accept")
        self.assertEqual(self.client.get(url, dict(source="agent")).context["available"], 0)
        self.assertEqual(Revision.objects.count(), 1)

    def test_invalid_input_does_not_replace_snapshot(self):
        self.load(self.record)
        original = external_agent.snapshot()
        for fields in [
            dict(kind="claim"),
            dict(software="absent"),
            dict(url="https://localhost/"),
            dict(status="published"),
            dict(source_type="experience"),
            dict(thread={}),
            dict(author="x"),
        ]:
            with self.subTest(fields=fields), self.assertRaises(CommandError):
                self.load(dict(self.record, **fields))
            self.assertEqual(external_agent.snapshot(), original)

    def test_leads_ranked_not_automatically_labeled(self):
        texts = [
            "I might stop using this.",
            "I experienced a crash.",
            "I stopped using it because sync failed.",
            "I have been using it for years.",
        ]
        rows = [
            dict(
                text=t,
                title="test",
                url=f"https://news.ycombinator.com/item?id={n + 1}",
                published_at="2024-05-06",
            )
            for n, t in enumerate(texts)
        ]
        with patch("wiki.feedback_hn.search_feedback", return_value=rows):
            call_command("refresh_external", "hn", "joplin", "Joplin", "3", stdout=StringIO())
        page = self.client.get("/imports/", dict(source="hn"))
        self.assertContains(page, "放弃使用及原因线索")
        first = page.context["page"].object_list[0]
        self.assertEqual(first["source_type"], "docs")
        self.assertEqual(first["text"], texts[2])
        key = first["key"]
        self.client.post(
            "/imports/", {"source": "hn", "selected": [key], "label_" + key: "放弃使用"}
        )
        self.assertEqual(
            Revision.objects.get().attributes, dict(source_type="feedback", tags=["放弃使用"])
        )
        self.assertEqual(
            feedback_import.cue("I stopped using it. Because something else."), "放弃使用"
        )
        self.assertFalse(feedback_import.cue("I might stop using this."))
        self.assertEqual(feedback_import.cue(texts[1]), "遇到问题")

    def test_empty_and_changed_identity(self):
        self.assertFalse(feedback_import.cue("I experienced great performance."))
        Software.objects.create(slug="other", name="Other", homepage="https://other.example.org/")
        with self.assertRaises(CommandError):
            self.load(dict(self.record, url="https://other.example.org/"))
        self.assertEqual(self.client.get("/imports/?source=agent").status_code, 200)
        self.load(self.record)
        Software.objects.all().update(homepage="https://example.org/")
        with self.assertLogs("wiki", level="WARNING"):
            self.assertEqual(self.client.get("/imports/?source=agent").status_code, 503)
