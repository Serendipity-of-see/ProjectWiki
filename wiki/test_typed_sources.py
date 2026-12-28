"""Cross-mode reuse, strict versioned validation and the JSON contribution interface."""

from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.test import APIClient

from . import basic, catalog, workflow
from .entry_types import Attribute, EntryType
from .forms import ContributionForm
from .models import Condition, Entity, Review, Revision, Software, Submission
from .test_workflow import account, batch, claim, post, source

EXAMPLE = ("wiki.example_types",)
ENTRY_TYPES = (
    EntryType("archive.document", 1, "缩减的同版定义", (Attribute("collection", "机构"),)),
    EntryType("archive.document", 2, "第二版", (Attribute("name", "名称"),)),
)


def original(**changes):
    return {
        "kind": "source",
        "type_key": "core.source",
        "type_version": 1,
        "title": "独立资料",
        "text": "原文摘要",
        "url": "https://example.org/archive",
        **changes,
    }


@override_settings(PROJECTWIKI_ENTRY_TYPES=())
class TypedSourcesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.writer = account("writer")
        cls.reviewer = account("reviewer", "review_source")
        cls.editor = account("editor", "edit_analysis")
        cls.product = Software.objects.create(slug="backup", name="Backup")
        Condition.objects.create(key="retention", label="保留设置")

    def approve(self, item):
        result = post(self.writer, item)
        return workflow.review(self.reviewer, result["revision_id"], "accept")

    @override_settings(PROJECTWIKI_PLUGINS={})
    def test_plain_source_api_needs_no_software_or_provider(self):
        api = APIClient()
        api.force_authenticate(self.writer)
        payload = batch(original())
        endpoint = "/api/v1/contributions"
        with patch("wiki.inputs.legacy_adapter", side_effect=AssertionError):
            result = api.post(endpoint, payload, format="json")
            self.assertEqual(result.status_code, 200)
            pending = result.json()["items"][0]
            self.assertTrue(
                api.post(endpoint, batch(original()), format="json").json()["items"][0]["reused"]
            )
        url = "/api/v1/objects/" + pending["object_id"]
        self.assertEqual(api.get(url).status_code, 404)
        workflow.review(self.reviewer, pending["revision_id"], "accept")
        row = api.get(url).json()
        self.assertIsNone(row["entity"])
        self.assertNotIn("software", row)
        self.assertEqual(row["type_key"], "core.source")
        self.assertEqual(
            api.get(f"{endpoint}/{payload['request_id']}").json()["items"][0]["status"], "published"
        )
        self.assertEqual(api.post(endpoint, batch(source()), format="json").status_code, 400)
        api.force_authenticate(self.reviewer)
        self.assertEqual(api.post(endpoint, payload, format="json").status_code, 403)

    def test_type_entity_and_extension_injection_are_atomic(self):
        for bad in (
            {"attributes": {"trusted": True}},
            {"attributes": []},
            {"attributes": None},
            {"type_version": True},
            {"type_version": 99},
            {"type_key": "uninstalled.data"},
            {"type_key": "software.source", "entity": "backup"},
            {"entity": "missing"},
            {"_legacy": True},
            {"kind": "claim"},
            {"url": ""},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                workflow.submit(
                    self.writer, batch(original(), original(url="https://example.org/2") | bad)
                )
        self.assertFalse(Revision.objects.exists())
        self.assertFalse(Submission.objects.exists())

    def test_common_identity_cannot_be_changed_on_correction(self):
        row = self.approve(original())
        edit = original(object_id=str(row.entry_id), base=1, text="修订")
        for bad in (
            {"entity": "backup"},
            {"type_key": "other.source"},
            {"type_version": 2},
            {"url": "https://example.org/other"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                post(self.writer, edit | bad)
        self.assertEqual(Revision.objects.count(), 1)

    def test_linked_core_evidence_remains_usable_after_enabling_discovery(self):
        with self.settings(PROJECTWIKI_PLUGINS={}):
            row = self.approve(original(entity=self.product.pk))
            unrelated = self.approve(original(url="https://example.org/other"))
        detail = self.client.get("/software/backup/")
        self.assertContains(detail, row.title)
        self.assertContains(self.client.get(f"/entries/{row.entry_id}/"), "基础词条")
        self.assertIn(
            row.pk, dict(ContributionForm(self.product, "claim").fields["evidence"].choices)
        )
        with self.assertRaises(ValidationError):
            post(self.editor, claim(unrelated.pk))
        post(self.editor, claim(row.pk))
        result = catalog.search(must=["retention"])["results"][0]
        self.assertEqual(result["status"], "match")
        self.assertEqual(result["counts"], {"sources": 1, "feedback": 0})
        with self.settings(PROJECTWIKI_PLUGINS={}):
            self.approve(
                original(entity="backup", object_id=str(row.entry_id), base=1, text="原文更新")
            )
        self.assertEqual(catalog.search(must=["retention"])["results"][0]["status"], "unknown")

    def test_existing_software_record_can_be_corrected_without_discovery(self):
        row = self.approve(source())
        edit = original(
            entity="backup",
            type_key="software.source",
            object_id=str(row.entry_id),
            url=row.url,
            base=1,
            text="更正",
            title=row.title,
            version=row.version,
            published_at=row.published_at.isoformat(),
        )
        with self.settings(PROJECTWIKI_PLUGINS={}):
            with self.assertRaises(ValidationError):
                post(self.writer, edit | {"attributes": {}})
            proposal = post(self.writer, edit)
        # The equivalent plugin edit must reuse the same pending revision.
        second = post(self.writer, source(object_id=edit["object_id"], base=1, text="更正"))
        self.assertTrue(second["reused"])
        self.assertEqual(proposal["revision_id"], second["revision_id"])
        with self.settings(PROJECTWIKI_PLUGINS={}):
            accepted = workflow.review(self.reviewer, proposal["revision_id"], "accept")
        self.assertEqual(accepted.attributes, row.attributes)

    def test_original_experience_ownership_and_pending_domain_fields(self):
        pending = post(self.writer, source(source_type="experience", url=""))
        with self.settings(PROJECTWIKI_PLUGINS={}), self.assertRaises(ValidationError):
            workflow.review(self.reviewer, pending["revision_id"], "accept")
        row = workflow.review(self.reviewer, pending["revision_id"], "accept")
        edit = original(
            entity="backup", type_key="software.source", object_id=str(row.entry_id), url="", base=1
        )
        with self.settings(PROJECTWIKI_PLUGINS={}):
            with self.assertRaises(PermissionDenied):
                post(self.editor, edit)
            self.assertEqual(self.approve(edit).attributes, row.attributes)

    @override_settings(PROJECTWIKI_ENTRY_TYPES=EXAMPLE)
    def test_removed_or_drifted_provider_never_loses_opaque_attributes(self):
        attrs = {"collection": "档案馆", "reference": "A-231"}
        draft = original(type_key="archive.document", attributes=attrs)
        row = self.approve(draft)
        path = f"/api/v1/objects/{row.entry_id}"
        self.assertEqual(self.client.get(path).json()["attributes"], attrs)
        self.assertNotIn("attributes", self.client.get(path + "?mode=basic").json())
        edit = draft | {"object_id": str(row.entry_id), "base": 1, "text": "更新"}
        change = post(self.writer, edit | {"attributes": {"collection": "新馆"}})
        self.assertEqual(
            Revision.objects.get(pk=change["revision_id"]).attributes["reference"], "A-231"
        )
        self.client.force_login(self.writer)
        with self.settings(PROJECTWIKI_ENTRY_TYPES=(__name__,)):
            self.assertNotContains(
                self.client.get(f"/entries/{row.entry_id}/edit/"), 'name="attr_collection"'
            )
            self.assertEqual(self.client.get(path).json()["attributes"], {"collection": "档案馆"})
            with self.assertRaises(ValidationError):
                workflow.review(self.reviewer, change["revision_id"], "accept")
            with self.assertRaises(ValidationError):
                post(self.writer, edit | {"attributes": {"collection": "新馆"}})
            with self.assertRaises(ValidationError):
                post(self.writer, edit | {"type_version": 2, "attributes": {"name": "新馆"}})
        with self.settings(PROJECTWIKI_ENTRY_TYPES=()):
            self.assertNotIn("attributes", self.client.get(path).json())
            self.assertEqual(basic.object_data(row.entry_id)["url"], row.url)
            del edit["attributes"]
            common = post(self.writer, edit)
            accepted = workflow.review(
                self.reviewer, common["revision_id"], "accept", keep_old=False
            )
            self.assertEqual(accepted.attributes, attrs)
            row.refresh_from_db()
            self.assertEqual(row.attributes, {})
        self.assertEqual(self.client.get(path).json()["attributes"], attrs)
        workflow.review(self.reviewer, accepted.pk, "withdraw", reason="不再公开")
        self.assertTrue(Review.objects.exists())
        self.assertFalse(Revision.objects.exclude(attributes={}).exists())
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_generic_admin_cannot_edit_software_or_create_an_existing_slug(self):
        self.client.force_login(User.objects.create_superuser(username="admin"))
        url = "/admin/wiki/entity/"
        self.assertNotContains(self.client.get(url), "backup/change/")
        self.assertEqual(
            self.client.post(url + "add/", {"slug": "backup", "name": "占用"}).status_code, 200
        )
        self.assertEqual(Software.objects.get().name, "Backup")
        self.assertEqual(
            self.client.post(
                url + "add/", {"slug": "library", "name": "图书馆", "type_key": "software"}
            ).status_code,
            302,
        )
        entity = Entity.objects.get(pk="library")
        self.assertEqual(entity.type_key, "core.entity")
        self.assertEqual(Software.objects.count(), 1)
