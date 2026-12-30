"""Management commands share only eligible analysis results under an editor identity."""

import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import TestCase

from .feedback_artifacts import current_feedback, publish_groups
from .models import Artifact, Software
from .samples import populate
from .test_workflow import account


def command(*args, editor="editor"):
    output = StringIO()
    call_command("share_analysis", *args, "--editor", editor, stdout=output)
    return json.loads(output.getvalue())


class ShareAnalysisTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.editor = account("editor", "edit_analysis")
        populate(cls.editor, account("reviewer", "review_source"))
        cls.software = Software.objects.get(pk="joplin-backup")
        cls.row = current_feedback(cls.software).first()
        cls.args = ("classify", str(cls.row.pk))

    def test_publish_reuse_and_withdraw_without_plugin(self):
        result = command(*self.args)
        self.assertFalse(result["withdrawn"])
        self.assertEqual(result["kind"], "analysis.classify")
        self.assertEqual(command(*self.args), result)
        item = Artifact.objects.get()
        self.assertEqual(item.inputs.get(), self.row)
        self.assertEqual(item.author, self.editor)
        with self.settings(PROJECTWIKI_PLUGINS={}):
            with self.assertRaises(CommandError):
                command(*self.args)
            self.assertTrue(command("--withdraw", result["id"])["withdrawn"])
        item.refresh_from_db()
        self.assertEqual(item.withdrawn_by, self.editor)

    def test_explicit_alignment_and_no_network_on_cache_miss(self):
        with (
            TemporaryDirectory() as folder,
            self.settings(
                LOCAL=Path(folder), PROJECTWIKI_AI_TASKS={"classify": ("ollama", "missing", "1")}
            ),
            patch("wiki.ai_providers.ollama") as model,
        ):
            with self.assertRaises(CommandError):
                command(*self.args, "--cached-model")
            model.assert_not_called()
        self.assertFalse(Artifact.objects.exists())
        result = command("align", str(self.row.pk), "--phrase", self.row.text[:8])
        self.assertEqual(result["kind"], "analysis.align")

    def test_reject_mixed_inputs_and_unauthorized_writes(self):
        inactive = account("inactive", "edit_analysis")
        inactive.is_active = False
        inactive.save()
        for actor in ("reviewer", "unknown", "inactive"):
            with self.subTest(actor=actor), self.assertRaises(CommandError):
                command(*self.args, editor=actor)
        for args in (
            ("align", str(self.row.pk)),
            (*self.args, "--phrase", "x"),
            ("classify", "0"),
            ("classify", str(2**64)),
        ):
            with self.subTest(args=args), self.assertRaises(CommandError):
                command(*args)
        self.assertFalse(Artifact.objects.exists())
        group, _ = publish_groups(self.editor, self.software, "feature", base=None)
        for args in (("--withdraw", str(group.pk)), (*self.args, "--withdraw", str(group.pk))):
            with self.assertRaises(CommandError):
                command(*args)
        group.refresh_from_db()
        self.assertIsNone(group.withdrawn_at)
