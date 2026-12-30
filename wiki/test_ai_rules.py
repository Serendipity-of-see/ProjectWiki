"""Offline suggestions and contract tests are usable without a database or credentials."""

from unittest import TestCase

from .ai_rules import analyze, validate

TERMS = [
    {"key": "monthly", "label": "每月留一份", "aliases": ["按月保留"]},
    {"key": "offline", "label": "错时同步", "aliases": ["设备不同步在线"]},
    {"key": "bundled", "label": "无需另装备份插件", "aliases": []},
]


class AnalysisRulesTests(TestCase):
    def test_original_constraints_and_limits(self):
        text = "需要错时同步，最好按月保留。Must support v2.14 and preferably export HTML."
        items = analyze("decompose", {"text": text})["items"]
        self.assertEqual([x["required"] for x in items], [True, False, True, False])
        self.assertTrue(all(x["phrase"] in text for x in items))
        self.assertEqual(items[2]["phrase"], "Must support v2.14")
        text = "、".join(map(str, range(10)))
        items = analyze("decompose", {"text": text})["items"]
        self.assertEqual(len(items), 8)
        self.assertEqual(items[-1]["phrase"], "7、8、9")

    def test_alignment_is_conservative(self):
        for phrase, key in [
            ("必须按月保留", "monthly"),
            ("OFFLINE", "offline"),
            ("必须无需另装备份插件", "bundled"),
            ("不需要错时同步", ""),
            ("设备不同步在线", "offline"),
            ("no offline", ""),
            ("按月保留或错时同步", ""),
            ("unknown", ""),
            ("offlineMode", ""),
        ]:
            with self.subTest(phrase=phrase):
                self.assertEqual(analyze("align", {"phrase": phrase, "terms": TERMS}), {"key": key})
        terms = [*TERMS, {"key": "other", "label": "按月保留"}]
        self.assertEqual(analyze("align", {"phrase": "按月保留", "terms": terms}), {"key": ""})

    def test_shared_modifiers(self):
        items = [{"phrase": phrase, "required": True} for phrase in ("不需要离线", "离线")]
        with self.assertRaises(ValueError):
            validate("decompose", {"text": "不需要离线"}, {"items": items})
        self.assertEqual(
            validate("decompose", {"text": "不需要离线，离线"}, {"items": items})["items"], items
        )
        for text in ("不需要错时同步、按月保留", "最好错时同步以及按月保留"):
            pieces = analyze("decompose", {"text": text})["items"]
            self.assertEqual([i["phrase"] for i in pieces], [text])
            self.assertEqual(analyze("align", {"phrase": text, "terms": TERMS})["key"], "")

    def test_negated_issues(self):
        for text in (
            "我用了半年，从不崩溃。",
            "我用了一年这个软件，从未崩溃。",
            "I use this with zero crashes.",
        ):
            self.assertNotIn("遇到问题", analyze("classify", {"text": text})["labels"])

    def test_first_hand_quotes_and_unknowns(self):
        for text, expected in [
            ("详情如下。\n我使用这个软件两年了，最近突然无法同步。", ["持续使用", "遇到问题"]),
            ("I stopped using this because it crashes.", ["放弃使用", "遇到问题"]),
            ("我用它同步，没有遇到问题。", []),
            ("I use this for work.", ["实际使用"]),
            ("我同步时闪退。", ["遇到问题"]),
            ("我没遇到问题。", []),
            ("> I stopped using the app.", []),
            ("不好用", []),
        ]:
            with self.subTest(text=text):
                result = analyze("classify", {"text": text})
                self.assertEqual(result["labels"], expected)
                self.assertEqual(bool(result["quote"]), bool(expected))
                self.assertIn(result["quote"], text)

    def test_untrusted_outputs_rejected(self):
        payload = {"text": "按月保留", "terms": TERMS}
        item = {"phrase": "按月保留", "required": True}
        for task, value in [
            ("decompose", {"items": [dict(item, required=1)]}),
            ("decompose", {"items": [dict(item, phrase="合成文本")]}),
            ("decompose", {"items": [dict(item, url="https://example.org")]}),
            ("decompose", {"items": [item, item]}),
            ("align", {"key": "forged"}),
            ("align", {"key": "offline", "action": "stop"}),
            ("classify", {"labels": ["实际使用"], "quote": "编造引文"}),
            ("classify", {"labels": ["实际使用", "实际使用"], "quote": "按月保留"}),
            ("classify", {"labels": [{}], "quote": "按月保留"}),
            ("classify", {"labels": ["实际使用"], "quote": ""}),
            ("classify", {"labels": ["approved"], "quote": "按月保留"}),
            ("classify", {"labels": [], "quote": "", "publish": True}),
            ("classify", {"labels": [], "quote": "按月保留"}),
            ("unknown", {}),
        ]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate(task, payload, value)

    def test_valid_provider_results_are_copied(self):
        response = {"labels": ["持续使用"], "quote": "用了三年"}
        result = validate("classify", {"text": "我都用了三年了。"}, response)
        response["labels"].clear()
        self.assertEqual(result["labels"], ["持续使用"])
        with self.assertRaises(ValueError):
            validate("classify", {"text": "a" * 241}, {"labels": ["实际使用"], "quote": "a" * 241})
