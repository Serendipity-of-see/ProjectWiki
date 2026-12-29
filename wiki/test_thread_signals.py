from unittest import TestCase

from .thread_signals import summarize


def record(number, text, *, day="2025-01-01", role="participant", author="a" * 64):
    url = "https://github.com/org/tool/issues/1"
    return {
        "text": text,
        "url": f"{url}#issuecomment-{number}",
        "published_at": day,
        "thread": {"kind": "comment", "url": url, "author": author, "role": role},
    }


class ThreadSignalTests(TestCase):
    def test_explicit_duration_and_abandonment(self):
        for text, expected in [
            ("I've been using this for 6 months.", "持续使用"),
            ("I have been using the app since 2020.", "持续使用"),
            ("我已经用了这个插件半年。", "持续使用"),
            ("我使用这个软件两年了，最近突然无法同步。", "持续使用"),
            ("I stopped using this due to crashes.", "放弃使用"),
            ("我已经放弃使用了。", "放弃使用"),
            ("我用了三个月，因为经常出现错误，不再使用。", "放弃使用"),
            (
                'I stopped using the app because of crashes. <!-- generated -->\nLog: "error"',
                "放弃使用",
            ),
            ("I used it for a year. I no longer use it.", "放弃使用"),
        ]:
            with self.subTest(text=text):
                row = record(1, text, day=None)
                hint = summarize([row])[row["url"]]
                self.assertEqual(hint["label"], expected)
                self.assertEqual(hint["related"], [])
                self.assertNotIn(row["thread"]["author"], str(hint))

    def test_quotes_bugs_and_hypotheticals_are_not_duration(self):
        for text in [
            "The issue is still here after two years.",
            "I use it, but the bug has been here for months.",
            "我用这个插件遇到的问题已经持续三个月了。",
            "我使用的是2025年发布的版本。",
            "我使用的是3月更新的版本。",
            "我使用一月份发布的版本。",
            "I have not been using this for months.",
            "I used it for 2 days.",
            "I stopped using it?",
            "> I use this for years.\nI used this for months.",
            "```text\nI used it for months.\n```",
            "原帖写道：“我用这个软件三个月了。”",
            "<blockquote>\nI used it for months.\n</blockquote>",
        ]:
            with self.subTest(text=text):
                self.assertFalse(summarize([record(1, text)]))

    def test_only_known_participants(self):
        rows = [
            record(i, "I used this for months.", role=role)
            for i, role in enumerate(["maintainer", "unknown", "bot"])
        ]
        rows.extend([record(4, "I used this for months.", author=""), {}])
        self.assertFalse(summarize(rows))

    def test_different_days_and_distinct_statements_required(self):
        first = record(1, "I use this on Android.")
        later = record(2, "I still use it at work.", day="2025-05-21")
        rows = [first, later]
        result = summarize(rows)
        self.assertEqual(result, summarize(reversed(rows)))
        self.assertEqual(list(result), [later["url"]])
        self.assertEqual(result[later["url"]]["label"], "后续回访")
        self.assertEqual(result[later["url"]]["related"], [first["url"]])
        for other in [
            record(3, "I still use it on PC."),
            record(4, "I use this on Android!", day="2025-02-01"),
            record(5, "I use this on Mac.", day=None),
            record(6, "I use this on Mac.", day="2025-02-01", author="b" * 64),
            record(7, "Still broken", day="2025-02-01"),
        ]:
            self.assertFalse(summarize([first, other]))
