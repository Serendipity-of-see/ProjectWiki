"""Generic publication and corrections must work with every optional workspace plugin off."""

from uuid import uuid4

from django.contrib.auth.models import Permission, User
from django.test import Client, TestCase, override_settings

from .entry_types import Attribute, EntryType
from .models import Entity, Entry, Review, Revision, Submission

# 'items' is also a dict method in Django templates. The review must still show both fields.
ENTRY_TYPES = (
    EntryType("archive.card", 1, "书目卡", (Attribute("shelf", "书架"),)),
    EntryType(
        "archive.note",
        1,
        "馆藏摘要",
        (Attribute("items", "条目", required=True), Attribute("shelf", "书架")),
    ),
)


@override_settings(PROJECTWIKI_PLUGINS={}, PROJECTWIKI_ENTRY_TYPES=())
class CoreWebTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.writer = User.objects.create_user("writer")
        cls.reviewer = User.objects.create_user("reviewer")
        cls.reviewer.user_permissions.add(
            Permission.objects.get(content_type__app_label="wiki", codename="review_source")
        )

    def setUp(self):
        self.client.force_login(self.writer)
        self.mod = Client()
        self.mod.force_login(self.reviewer)

    @staticmethod
    def data(**changes):
        return {
            "request_id": str(uuid4()),
            "type_key": "core.source",
            "type_version": 1,
            "title": "馆藏更新公告",
            "text": "周六开放",
            "confirmed": "yes",
            **changes,
        }

    def create(self, *, query="", **changes):
        payload = self.data(url="https://example.org/archive/1", **changes)
        self.assertRedirects(self.client.post("/entries/new/" + query, payload), "/me/")
        return Revision.objects.get(status="pending")

    def decide(self, row, action="accept", **changes):
        result = self.mod.post(f"/review/{row.pk}/", {"action": action, **changes})
        self.assertRedirects(result, "/review/")
        row.refresh_from_db()

    def test_standalone_publication_correction_and_withdrawal(self):
        self.assertContains(self.client.get("/"), 'href="/entries/new/"')
        create = self.client.get("/entries/new/")
        self.assertContains(create, 'name="type_key" value="core.source"')
        self.assertNotContains(create, 'name="software"')
        first = self.create()
        url = f"/entries/{first.entry_id}/"
        self.assertIsNone(first.entry.entity_id)
        self.assertContains(self.client.get("/me/"), first.title)
        self.assertNotContains(self.mod.get("/me/"), first.title)
        self.assertContains(self.mod.get("/review/"), "独立词条")
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(url + "edit/").status_code, 404)
        self.decide(first)
        self.assertContains(self.client.get(url), f'href="{url}edit/"')
        self.assertContains(self.mod.get(url), "复核或撤回原始资料")
        for key in ("url", "entity"):
            forged = self.data(base=1, text="周日开放", **{key: "https://example.org/other"})
            self.assertContains(self.client.post(url + "edit/", forged), "不可编辑")
        correction = self.data(base=1, text="周日开放")
        self.assertRedirects(self.client.post(url + "edit/", correction), "/me/")
        self.assertContains(self.client.get(url), first.text)
        queue = self.mod.get("/review/")
        self.assertContains(queue, "本次变更")
        self.assertContains(queue, first.text)
        self.assertContains(queue, correction["text"])
        second = Revision.objects.get(status="pending")
        self.decide(second, keep_old="yes")
        self.assertContains(self.client.get(url), correction["text"])
        history = self.client.get(url + "?revision=1")
        self.assertContains(history, first.text)
        self.assertNotContains(history, f'href="{url}edit/"')
        self.decide(second, "withdraw", reason="原帖撤回")
        self.assertEqual(second.status, "published")
        self.decide(second, "withdraw", reason="原帖撤回", withdraw_confirm="yes")
        self.assertEqual(second.status, "withdrawn")
        self.assertEqual(self.client.get(url + "?revision=1").status_code, 404)
        self.assertNotContains(self.client.get("/me/"), first.title)

    def test_confirmation_permission_and_csrf(self):
        url = "/entries/new/"
        self.assertRedirects(Client().get(url), "/login/?next=" + url)
        self.assertEqual(self.client.get("/review/").status_code, 403)
        self.assertEqual(self.client.post("/review/1/", {"action": "accept"}).status_code, 403)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.writer)
        post = self.data(url="https://example.org/archive/1")
        self.assertEqual(csrf.post(url, post).status_code, 403)
        self.assertContains(self.client.post(url, post | {"confirmed": "no"}), "请核对并确认")
        for changes in ({"type_key": "archive.note"}, {"type_version": 2}, {"attr_x": "1"}):
            with self.subTest(changes=changes):
                self.assertTrue(self.client.post(url, post | changes).context["form"].errors)
        self.assertFalse(Submission.objects.exists())
        self.assertFalse(Entry.objects.exists())

    def test_entity_link_and_duplicate_pending_review(self):
        entity = Entity.objects.create(slug="archive", name="城市档案馆")
        page = self.client.get("/entries/new/?entity=archive")
        self.assertContains(page, 'value="archive" selected')
        first = self.create(entity=entity.pk)
        self.assertEqual(first.entry.entity, entity)
        self.client.force_login(User.objects.create_user("other"))
        self.assertEqual(self.create(entity=entity.pk), first)
        self.assertEqual(Submission.objects.count(), 2)
        self.assertContains(self.client.get("/me/"), "沿用已有记录")
        self.assertNotContains(self.client.get("/me/"), first.title)
        self.assertContains(self.mod.get("/review/"), entity.name)
        self.decide(first, "reject", reason="来源失效")
        self.assertEqual(first.status, "rejected")
        self.assertNotContains(self.client.get("/entries/"), first.title)

    @override_settings(PROJECTWIKI_ENTRY_TYPES=(__name__,))
    def test_extension_validation_and_escaped_review_after_provider_removal(self):
        query = "?type=archive.note"
        page = self.client.get("/entries/new/" + query)
        self.assertContains(page, "馆藏摘要")
        self.assertContains(page, 'name="attr_items"')
        first = self.create(
            query=query, type_key="archive.note", attr_items="<b>旧条目</b>", attr_shelf="A-2"
        )
        with self.settings(PROJECTWIKI_ENTRY_TYPES=()):
            self.assertEqual(self.client.get("/entries/new/" + query).status_code, 404)
            queue = self.mod.get("/review/")
            self.assertContains(queue, "当前无法通过校验")
            self.assertContains(queue, "disabled>核对无误，接受")
            self.decide(first)
            self.assertEqual(first.status, "pending")
            self.assertFalse(Review.objects.exists())
        self.decide(first)
        edit = f"/entries/{first.entry_id}/edit/"
        data = self.data(
            type_key="archive.note", base=1, attr_items="<i>新条目</i>", attr_shelf="B-1"
        )
        self.assertRedirects(self.client.post(edit, data), "/me/")
        queue = self.mod.get("/review/")
        self.assertContains(queue, "专属字段")
        self.assertContains(queue, "&lt;b&gt;旧条目&lt;/b&gt;")
        self.assertContains(queue, "&lt;i&gt;新条目&lt;/i&gt;")
        self.assertNotContains(queue, "<i>新条目</i>")
        for text in ("A-2", "B-1"):
            self.assertContains(queue, text)
        second = Revision.objects.get(status="pending")
        self.decide(second, keep_old="yes")
        with self.settings(PROJECTWIKI_ENTRY_TYPES=()):
            self.assertNotContains(self.client.get(edit), 'name="attr_items"')
            invalid = self.data(type_key="archive.note", base=2, attr_shelf="A-3")
            self.assertContains(self.client.post(edit, invalid), "不可编辑")
            correction = self.data(type_key="archive.note", base=2, text="周日开放")
            self.assertRedirects(self.client.post(edit, correction), "/me/")
            third = Revision.objects.get(status="pending")
            self.assertEqual(third.attributes, second.attributes)
            self.decide(third)
            self.assertEqual(third.status, "published")

    @override_settings(PROJECTWIKI_ENTRY_TYPES=(__name__,))
    def test_schema_restored_between_get_and_post_does_not_clear_optional_field(self):
        first = self.create(query="?type=archive.card", type_key="archive.card", attr_shelf="B17")
        self.decide(first)
        url = f"/entries/{first.entry_id}/edit/"
        with self.settings(PROJECTWIKI_ENTRY_TYPES=()):
            self.assertNotContains(self.client.get(url), 'name="attr_shelf"')
        update = self.data(type_key="archive.card", base=1, text="更正正文")
        self.assertContains(self.client.post(url, update), "专属字段已变化")
        self.assertFalse(Revision.objects.filter(status="pending").exists())
        self.assertRedirects(self.client.post(url, update | {"attr_shelf": ""}), "/me/")
        self.assertEqual(Revision.objects.get(status="pending").attributes, {})
