from types import SimpleNamespace
from unittest.mock import patch

from django.db import OperationalError
from django.test import SimpleTestCase, override_settings
from rest_framework.exceptions import ValidationError

from .entry_types import CORE, Attribute, EntryType, latest, registry


class EntryTypeTests(SimpleTestCase):
    def test_keys_versions_and_fields_are_bounded(self):
        for key in ("a", ".article", "abc.Document", "abc..def", "a." + "b" * 79, None):
            with self.subTest(key=key), self.assertRaises(ValueError):
                EntryType(key, 1, "测试")
        for version in (True, "1", 1.0, 0, -1, 32768):
            with self.subTest(version=version), self.assertRaises(ValueError):
                EntryType("archive.note", version, "测试")
        for args in (
            ("title.", "标题"),
            ("_id", "编号"),
            ("a" * 41, "测试"),
            ("title", " "),
            ("title", "标题", True),
            ("title", "标题", 2001),
            ("title", "标题", 20, 0),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                Attribute(*args)
        field = Attribute("id", "索书号")
        for fields in (
            [field],
            (field, field),
            (None,),
            tuple(Attribute(f"k{i}", "字段") for i in range(21)),
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                EntryType("archive.note", 1, "测试", fields)

    @override_settings(PROJECTWIKI_ENTRY_TYPES=())
    def test_core_cannot_store_unvalidated_metadata(self):
        self.assertEqual(latest(), {"core.source": CORE})
        self.assertEqual(CORE.clean({}), {})
        for data in (None, [], "", False, 0, {"trusted": True}, {"title": "资料"}):
            with self.subTest(data=data), self.assertRaises(ValidationError):
                CORE.clean(data)

    @override_settings(PROJECTWIKI_ENTRY_TYPES=("wiki.example_types",))
    def test_opt_in_example_validates_and_normalizes_fields(self):
        schema = latest()["archive.document"]
        attributes = {"collection": " 馆藏甲 ", "reference": "  "}
        self.assertEqual(schema.clean(attributes), {"collection": "馆藏甲"})
        self.assertEqual(attributes["collection"], " 馆藏甲 ")
        valid = {"collection": "甲", "reference": "甲" * 80}
        self.assertEqual(schema.clean(valid), valid)
        for data in ({}, {"collection": "  "}, valid | {"key": "未知"}):
            with self.subTest(data=data), self.assertRaises(ValidationError):
                schema.clean(data)
        for value in (True, 1, 1.0, None, [], {}, "x" * 81, "x\x00", "x\n", "\ud800"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                schema.clean(valid | {"reference": value})
        with self.settings(PROJECTWIKI_ENTRY_TYPES=()):
            self.assertNotIn((schema.key, schema.version), registry())

    @override_settings(PROJECTWIKI_ENTRY_TYPES=("test.provider",))
    def test_version_lookup_is_exact_and_latest_ignores_load_order(self):
        first = EntryType("archive.note", 1, "首版")
        second = EntryType("archive.note", 2, "第二版")
        provider = SimpleNamespace(ENTRY_TYPES=(second, first))
        with patch("wiki.entry_types.import_module", return_value=provider):
            self.assertEqual(latest()[first.key], second)
            self.assertEqual(registry()[(first.key, 1)], first)
            self.assertNotIn((first.key, 3), registry())

    @override_settings(PROJECTWIKI_ENTRY_TYPES=("first", "second", "third"))
    def test_duplicate_type_disables_only_the_ambiguous_version(self):
        one = EntryType("archive.note", 1, "首版")
        two = EntryType("archive.note", 2, "新版")
        providers = [SimpleNamespace(ENTRY_TYPES=items) for items in ((one,), (one, two), (one,))]
        with (
            patch("wiki.entry_types.import_module", side_effect=providers),
            self.assertLogs("wiki.entry_types", "WARNING"),
        ):
            self.assertEqual(registry(), {("core.source", 1): CORE, (two.key, 2): two})

    @override_settings(PROJECTWIKI_ENTRY_TYPES=("test.provider",))
    def test_malformed_modules_and_reserved_names_leave_core_usable(self):
        for definitions in (
            (EntryType("core.other", 1, "其他"),),
            (EntryType("software.source", 1, "软件"),),
            (CORE,),
            ["x"],
            (None,),
        ):
            module = SimpleNamespace(ENTRY_TYPES=definitions)
            with (
                self.subTest(definitions=definitions),
                patch("wiki.entry_types.import_module", return_value=module),
                self.assertLogs("wiki.entry_types", "WARNING"),
            ):
                self.assertEqual(latest(), {"core.source": CORE})

    @override_settings(PROJECTWIKI_ENTRY_TYPES=("wiki.missing_types", "wiki.example_types"))
    def test_missing_provider_does_not_hide_survivors_or_database_errors(self):
        with self.assertLogs("wiki.entry_types", "WARNING"):
            self.assertEqual(set(latest()), {"core.source", "archive.document"})
        with (
            patch("wiki.entry_types.import_module", side_effect=OperationalError),
            self.assertRaises(OperationalError),
        ):
            registry()
