from unittest import TestCase

from .opinion_rules import MAX_OPINIONS, extract


def matches(text):
    return [
        (o["polarity"], o["feature"], o["reason"], o["quote"]) for o in extract(text)["opinions"]
    ]


class OpinionRulesTests(TestCase):
    def test_one_review_can_yield_several_aspects_and_repeated_wording_counts_once(self):
        text = "同步很慢，附件导出不便。但同步效果良好。"
        self.assertEqual(
            matches(text),
            [
                ("negative", "同步", "同步缓慢", "同步很慢，附件导出不便。"),
                ("negative", "数据导出", "导出不便", "同步很慢，附件导出不便。"),
                ("positive", "同步", "同步可靠", "但同步效果良好。"),
            ],
        )
        self.assertEqual(matches(text), matches(text))
        repeated = extract("同步很慢。同步很慢。")["opinions"]
        self.assertEqual(len(repeated), 1)
        for result in extract(text)["opinions"]:
            self.assertIn(result["quote"], text)

    def test_same_feature_can_hold_distinct_reasons_within_one_sentence(self):
        self.assertEqual(
            [(p, f, r) for p, f, r, _ in matches("同步很慢，而且无法同步。")],
            [("negative", "同步", "同步缓慢"), ("negative", "同步", "同步失败")],
        )

    def test_negated_evaluation_is_not_counted_but_explicit_dissatisfaction_is(self):
        for text in (
            "没有遇到同步冲突。",
            "未出现同步冲突。",
            "从未遇到闪退。",
            "这里不会崩溃。",
            "没有丢失数据。",
            "I did not experience a crash.",
        ):
            with self.subTest(text=text):
                self.assertEqual(matches(text), [])
        self.assertEqual(
            [(p, f, r) for p, f, r, _ in matches("用户不满意内存占用。")],
            [("negative", "资源占用", "内存开销大")],
        )

    def test_questions_conditions_and_third_party_quotes_are_left_alone(self):
        for text in (
            "如果同步很慢怎么办？",
            "可能同步失败，是否会发生冲突？",
            "据说运行不稳定。",
            "用户说“同步很慢”，但这只是别人的转述。",
            "> 引用：同步很慢。",
            "```\n同步很慢\n```",
            "“很好用”只是标题。",
            "长" * 241 + "同步很慢。",
        ):
            with self.subTest(text=text[:20]):
                self.assertEqual(matches(text), [])

    def test_english_and_mixed_case_phrases(self):
        text = "Sync is very slow. Fast sync made it usable, but it uses too much memory."
        self.assertEqual(
            [(p, f, r) for p, f, r, _ in matches(text)],
            [
                ("negative", "同步", "同步缓慢"),
                ("positive", "同步", "同步较快"),
                ("negative", "资源占用", "内存开销大"),
            ],
        )

    def test_crash_import_and_recovery_examples_use_explicit_evidence_only(self):
        cases = {
            "电脑移动大量笔记并完成同步后，手机多次退出。": ("negative", "稳定性", "运行不稳定"),
            "用户报告从 Joplin 导入部分笔记，部分图片未显示。": (
                "negative",
                "导入迁移",
                "导入后图片缺失",
            ),
            "用户反馈这次恢复能看到图片。": ("positive", "快照恢复", "恢复后可见图片"),
            "只记得从快照恢复过一次数据，回退操作没有那么方便。": (
                "negative",
                "快照恢复",
                "恢复不便",
            ),
            "附件目录的内容全部丢失。": ("negative", "数据安全", "数据丢失"),
            "更新后运行顺利。": ("positive", "稳定性", "运行可靠"),
            "原有的导入入口可用，但没有提到恢复效果。": None,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                found = [(p, f, r) for p, f, r, _ in matches(text)]
                self.assertEqual(found, [expected] if expected else [])

    def test_link_query_string_does_not_hide_a_statement(self):
        text = "同步很慢，转载自 https://example.org/post?utm_source=x。"
        self.assertEqual(
            [(p, f, r) for p, f, r, _ in matches(text)], [("negative", "同步", "同步缓慢")]
        )

    def test_output_is_capped_and_quotes_stay_in_text(self):
        text = "。".join(
            [
                "同步很慢",
                "同步失败",
                "同步冲突",
                "内存占用高",
                "运行不稳定",
                "配置困难",
                "缺少高级功能",
                "难以使用",
                "体验很差",
                "导入的图片未显示",
                "回退不便",
                "导出不便",
                "很省电",
                "速度很快",
            ]
        )
        result = extract(text)["opinions"]
        self.assertEqual(len(result), MAX_OPINIONS)
        for item in result:
            self.assertIn(item["quote"], text)
            self.assertTrue(item["quote"])
