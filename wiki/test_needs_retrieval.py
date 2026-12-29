from unittest import TestCase

from .discovery.retrieval import matches, needs, references, retrieve
from .discovery.types import Claim, Dataset, Product, Source, Term


class NeedsRetrievalTests(TestCase):
    offline = Term("offline", "两端错时上线也能同步", ("错时同步",))
    keep = Term("monthly", "每个有备份的月份留一份", ("每月留一份",))
    data = Dataset(
        (
            Product(
                "peer",
                name="Peer",
                category="同步",
                claims=(Claim("negative", condition="offline", verdict="no"),),
                sources=(Source("a", tags=("Android", "笔记同步", "冲突")),),
            ),
            Product("mobile", sources=(Source("b", tags=("安卓", "笔记同步")),)),
            Product("archive", aliases=("笔记备份",), claims=(Claim("c", condition="monthly"),)),
            Product("editor", category="笔记", summary="整理笔记"),
        ),
        (offline, keep),
    )

    def test_no_space_question_recalls_across_aliases_and_keeps_negative_leads(self):
        query = "安卓手机和电脑不同时在线怎么同步笔记"
        self.assertFalse(retrieve(self.data, query))
        scores = needs(self.data, query)
        self.assertEqual(set(scores), {"peer", "mobile"})
        hints = matches(self.data.products[0], query, self.data.conditions)
        self.assertEqual(set(hints), {"安卓", "不同时在线", "同步笔记"})
        self.assertNotIn("不同时在线", matches(self.data.products[1], query, self.data.conditions))
        self.assertEqual(self.data.products[0].claims[0].verdict, "no")
        self.assertEqual(set(needs(self.data, "想把本地笔记同步到安卓手机")), {"peer", "mobile"})

    def test_uses_only_the_candidates_conditions_and_does_not_double_count(self):
        query = "我要每月留一份笔记备份"
        scores = needs(self.data, query)
        self.assertEqual(set(scores), {"archive"})
        hints = matches(self.data.products[2], query, self.data.conditions)
        self.assertEqual(set(hints), {"每月留一份", "笔记备份"})
        self.assertEqual(needs(self.data, query * 30), scores)

    def test_english_topics_do_not_match_substrings(self):
        self.assertFalse(matches(Product("digital", summary="training"), "git ai", ()))

    def test_unseen_domain_tags_and_duplicate_records(self):
        row = Source("a", tags=("搬运", "字幕校对", "字幕校对"))
        data = Dataset((Product("first", sources=(row,)), Product("second", sources=(row, row))))
        hints = matches(data.products[0], "如何做字幕校对", ())
        self.assertEqual(hints, ("字幕校对",))
        scores = needs(data, "如何做字幕校对")
        self.assertEqual(scores["first"], scores["second"])

    def test_multiple_topics_outweigh_a_broad_alias_but_not_an_exact_name(self):
        data = Dataset((*self.data.products, Product("notes", aliases=("本地笔记",))))
        scores = needs(data, "想把本地笔记同步到安卓手机")
        self.assertGreater(scores["mobile"], scores["notes"])
        self.assertEqual(needs(data, "本地笔记")["notes"], 100)

    def test_single_char_noise_is_ignored_but_exact_names_are_kept(self):
        data = Dataset((Product("x", name="云端", summary="的", aliases=("云",)), Product("y")))
        self.assertFalse(needs(data, "想要白云飘过"))
        self.assertFalse(needs(data, "的"))
        self.assertEqual(needs(data, "云"), {"x": 100})
        self.assertFalse(needs(data, "？"))
        self.assertEqual(needs(data, " 　"), {"x": 1, "y": 1})

    def test_ordinary_text_and_links_keep_their_existing_semantics(self):
        self.assertEqual(needs.api_version, 1)
        data = Dataset(
            (
                Product("peer", homepage="https://example.org/p/peer", summary="恢复失败"),
                Product("other", aliases=("安卓",), summary="peer"),
            )
        )
        self.assertEqual(set(needs(data, "恢复失败")), {"peer"})
        self.assertEqual(needs(data, "Ｐｅｅｒ")["peer"], 100)
        for query in ("https://example.org/p/peer?platform=安卓", "p/peer"):
            self.assertEqual(needs(data, query), references(data, query))
            self.assertFalse(matches(data.products[1], query, ()))
