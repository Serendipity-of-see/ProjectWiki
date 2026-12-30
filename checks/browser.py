"""Optional real-browser acceptance test. Always uses Django's temporary test database."""

import io
import json
import os
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.test import Client
from playwright.sync_api import expect, sync_playwright

from wiki.models import Entry
from wiki.samples import populate
from wiki.test_thread_import import discussion
from wiki.test_workflow import account


class HandoffBrowserTest(StaticLiveServerTestCase):
    def setUp(self):
        self.users = {
            "writer": account("writer"),
            "editor": account("editor", "edit_analysis"),
            "reviewer": account("reviewer", "review_source"),
        }
        populate(self.users["editor"], self.users["reviewer"])
        self.mock_id = Entry.objects.get(simulated=True).pk
        self.sessions = {}
        self.login_password = secrets.token_urlsafe()
        for name, user in self.users.items():
            user.set_password(self.login_password)
            user.save()
            client = Client()
            client.force_login(user)
            self.sessions[name] = client.cookies[settings.SESSION_COOKIE_NAME].value
        self.capture = os.getenv("RECORD_PROJECTWIKI") == "1"
        self.output = settings.LOCAL / "capture"
        self.output.mkdir(exist_ok=True, parents=True)

    def role(self, name):
        self.context.clear_cookies()
        if name:
            self.context.add_cookies(
                [
                    {
                        "url": self.live_server_url,
                        "name": settings.SESSION_COOKIE_NAME,
                        "value": self.sessions[name],
                    }
                ]
            )

    def go(self, path):
        response = self.page.goto(self.live_server_url + path)
        self.assertTrue(response.ok, f"{path} returned {response.status}")

    def pause(self, milliseconds=1050):
        if self.capture:
            self.page.wait_for_timeout(milliseconds)

    def click(self, label):
        self.page.get_by_text(label, exact=True).first.click()

    def save(self, name):
        if self.capture:
            self.page.screenshot(path=self.output / f"{name}.png", full_page=True)

    def post_source(self, key):
        self.role("writer")
        self.go("/software/joplin-backup/")
        self.click("演示 " + key)
        expect(self.page.locator("#id_title")).to_have_value(
            "Backup 1.6.0 发行说明（S31）" if key == "S31" else "Backup 保留策略提案（S30）"
        )
        self.pause()
        self.click("预览将要公开的内容")
        preview = self.page.locator("#preview")
        preview.scroll_into_view_if_needed()
        expect(preview).to_contain_text(key)
        self.page.locator('[name="confirmed"]').check()
        self.pause()
        self.click("提交 1 条资料核验")
        expect(self.page.locator("h1")).to_have_text("我的贡献")
        expect(self.page.locator(".chip").first).to_have_text("待核验")
        self.pause(600)
        self.role("reviewer")
        self.go("/review/")
        self.pause()
        self.click("核对无误，接受")
        expect(self.page.locator("main")).to_contain_text("暂无待核验")
        self.pause(500)

    def analyze(self, monthly):
        self.role("editor")
        self.go("/software/joplin-backup/new/claim/")
        self.page.locator("#id_condition").select_option("monthly" if monthly else "retention")
        self.page.locator("#id_verdict").select_option("yes")
        self.page.locator("#id_title").fill("按月保留已有备份" if monthly else "已发布保留策略")
        self.page.locator("#id_text").fill(
            "每个有备份的月份可各留一份，不能补出缺失月份。"
            if monthly
            else "1.6.0 已发布保留策略设置。"
        )
        self.page.locator("#id_version").fill("1.6.0")
        for key in ["S31", "S30"] if monthly else ["S31"]:
            self.page.get_by_label(key).check()
        self.page.locator('[name="confirmed"]').check()
        self.pause()
        self.click("发布 1 条分析")
        expect(self.page.locator("h1")).to_have_text("我的贡献")
        self.pause(500)

    def walkthrough(self):
        self.go("/")
        page = self.page
        expect(page.locator(".tile")).to_have_count(6)
        self.save("explore")
        self.pause()
        page.get_by_role("searchbox").fill("Joplin Backup")
        self.click("搜索")
        page.locator('[data-slug="joplin-backup"] .identity').click()
        self.pause()
        self.post_source("S31")
        self.analyze(False)
        self.role(None)
        self.go("/?q=Backup&must=monthly")
        expect(page.locator(".tile .why.unknown").first).to_be_visible()
        self.pause()
        self.post_source("S30")
        self.analyze(True)
        self.role(None)
        self.go("/?q=Backup&must=monthly&must=attachments")
        card = page.locator('[data-slug="joplin-backup"]')
        expect(card.locator(".why.unknown")).to_be_visible()
        card.locator("summary").click()
        expect(card).to_contain_text("缺失月份")
        self.save("conditions")
        self.pause(2000)
        page.locator('[name="must"][value="attachments"]').uncheck()
        self.click("应用条件")
        expect(card.locator(".why.match")).to_be_visible()
        self.pause(1500)
        self.click("撤销上一步")
        expect(card.locator(".why.unknown")).to_be_visible()
        page.locator('[value="developer"]').check()
        card.locator(".identity").click()
        expect(page.locator("main")).to_contain_text("QOwnNotes")
        self.save("developer")
        self.pause(1800)
        self.role("editor")
        self.go(f"/entries/{self.mock_id}/")
        self.pause()
        self.click("修订分析")
        page.locator("#id_title").fill("已更正 · 单个 JEX 不含每次编辑")
        page.locator("#id_text").fill("按月保留多份备份，单个 JEX 仍不含应用内编辑历史。")
        page.locator("#id_verdict").select_option("no")
        page.locator('[name="confirmed"]').check()
        self.click("发布 1 条分析")
        self.click("已更正 · 单个 JEX 不含每次编辑")
        expect(page.locator("main")).to_contain_text("修订 2")
        self.pause(1500)
        self.role(None)
        self.go("/")
        for slug in ("joplin-backup", "joplin"):
            page.locator(f'[name="compare"][value="{slug}"]').check()
        page.locator('[data-slug="joplin-backup"] .identity').click()
        self.click("← 返回探索")
        expect(page.locator(".compare th a")).to_have_count(2)
        self.pause()

    def plugin_profiles(self):
        page = self.page
        self.go("/plugins/")
        developer = page.locator('[data-profile="developer"]')
        developer.get_by_role("button", name="使用此预设").click()
        expect(developer).to_have_attribute("aria-current", "true")
        self.click("返回首页")
        expect(page.locator(".cards .tile")).to_have_count(6)
        expect(page.locator("[name=preset][value=developer]")).to_be_checked()
        self.pause()
        page.get_by_role("searchbox").fill("pbek/QOwnNotes/issues/2189")
        self.click("搜索")
        expect(page.locator('.tile[data-slug="qownnotes"]')).to_have_count(1)
        self.save("references")
        self.pause(1500)
        self.go("/plugins/")
        self.click("发现算法")
        page.locator("[name=statistics]").select_option("off")
        self.click("应用算法")
        expect(developer).to_contain_text("已调整")
        page.locator("#profile-name").fill("只查开发依据")
        self.click("保存组合")
        personal = page.locator(".profile.personal")
        expect(personal).to_have_attribute("aria-current", "true")
        self.save("profiles")
        self.pause(1500)
        page.locator('[data-profile="user"] button').click()
        self.click("全部停用")
        expect(page.locator("h1")).to_have_text("基础词条")
        self.click("插件管理")
        personal.get_by_role("button", name="使用此预设").click()
        self.click("返回首页")
        expect(page.locator(".cards")).to_contain_text("反馈未统计")
        self.go("/plugins/")
        personal.locator("summary").click()
        self.click("确认删除")
        expect(personal).to_have_count(0)
        expect(page.locator(".profiles")).to_contain_text("自定义")
        self.click("恢复默认插件")
        expect(page.locator("[name=preset][value=user]")).to_be_checked()

    def plugins_and_layout(self):
        page = self.page
        self.go("/")
        page.locator("nav").get_by_text("插件管理").click()
        expect(page.locator("h1")).to_have_text("插件管理")
        self.save("plugins")
        self.pause(1000)
        self.click("发现算法")
        panel = page.locator(".method-settings")
        panel.locator("[name=classification]").select_option("usage")
        panel.locator("[name=judgment]").select_option("corroborated")
        panel.scroll_into_view_if_needed()
        self.save("methods")
        self.pause(1500)
        self.click("应用算法")
        self.click("返回首页")
        expect(page.locator('[name=category][value="多种用法"]')).to_have_count(1)
        page.locator(".fold").click()
        page.locator('[name=must][value="bundled"]').check()
        self.click("应用条件")
        expect(page.locator("main")).to_contain_text("肯定结论需两条资料")
        self.pause(1100)
        page.locator("nav").get_by_text("插件管理").click()
        self.click("全部停用")
        expect(page.locator("h1")).to_have_text("基础词条")
        expect(page.locator(".tile, [name=category], [name=must], .rail, #theme")).to_have_count(0)
        page.get_by_role("searchbox").fill("Joplin")
        self.click("搜索")
        expect(page.locator("main")).to_contain_text("Joplin Backup")
        self.save("basic")
        self.pause(1500)
        with page.expect_download() as pending:
            page.get_by_text("导出搜索结果", exact=False).click()
        exported = json.loads(pending.value.path().read_text(encoding="utf-8"))
        self.assertEqual(exported["mode"], "basic")
        self.assertTrue(exported["results"])
        for entry in exported["results"]:
            self.assertNotIn("category", entry)
            self.assertNotIn("counts", entry)
        self.click("插件管理")
        self.click("恢复默认插件")
        expect(page.locator(".tile")).to_have_count(6)
        self.click("界面外观")
        expect(page.locator("#appearance")).to_be_visible()
        page.locator("[name=theme][value=night]").check()
        page.locator("[name=layout][value=grid]").check()
        self.pause(1300)
        self.click("应用外观")
        expect(page.locator(".cards .tile")).to_have_count(6)
        expect(page.locator("html")).to_have_attribute("data-theme", "night")
        self.save("night")
        self.pause(1300)
        page.locator("[data-layout=list]").click()
        expect(page.locator(".listing .tile")).to_have_count(6)
        page.locator('[name=category][value="同步"]').check()
        expect(page.locator(".listing .tile")).to_have_count(2)
        self.go("/software/joplin-backup/")
        self.click("切换分组方式")
        page.locator("[name=grouping][value=feature]").check()
        self.click("保存分组方式")
        expect(
            page.locator("#feedback").get_by_role("heading", name="恢复", exact=True)
        ).to_be_visible()
        self.pause(900)

    def shared_results(self):
        self.role("editor")
        page = self.page
        self.go("/software/joplin-backup/?preset=developer")
        page.get_by_role("link", name="关系版本 1").first.click()
        expect(page.locator("h1")).to_have_text("关系历史")
        self.save("relation")
        self.pause()
        self.go("/software/joplin-backup/#feedback")
        self.click("共享加工结果")
        self.click("保存按功能分组")
        self.click("版本来源与依赖")
        expect(page.locator(".provenance")).to_contain_text("wiki.group_counts")
        expect(page.locator("article.artifact")).to_contain_text("去重合计 2 条反馈")
        self.save("results")
        self.pause(1400)
        self.click("保存按来源分组")
        original = page.locator("article.artifact").filter(
            has=page.get_by_role("heading", name="按来源分组 · 第 1 版")
        )
        original.get_by_text("重命名并另存人工分组").click()
        original.locator("textarea").fill("社区回访")
        original.get_by_role("button", name="另存人工分组").click()
        expect(page.locator("article.artifact")).to_have_count(3)
        original.get_by_text("撤销这套分组", exact=True).click()
        original.get_by_role("button", name="确认撤销").click()
        expect(original.locator(".withdrawn")).to_have_text("已撤销")
        self.role(None)
        self.go("/software/joplin-backup/results/")
        expect(page.locator(".artifact .active")).to_have_count(2)
        expect(page.locator(".artifact .withdrawn")).to_have_count(1)
        expect(page.locator("main")).to_contain_text("社区回访")
        self.save("withdrawal")
        self.pause(1400)

    def core_publication(self):
        """A contributor and reviewer can finish a correction with no catalog installed."""
        with self.settings(PROJECTWIKI_PLUGINS={}, PROJECTWIKI_ENTRY_TYPES=()):
            self.role("writer")
            self.go("/entries/")
            self.click("提交原始资料")
            page = self.page
            expect(page.locator("#id_entity")).to_have_value("")
            page.locator("#id_title").fill("开放馆藏记录")
            page.locator("#id_text").fill("每周三开放")
            page.locator("#id_url").fill("https://example.org/archive/45")
            page.locator("#id_confirmed").check()
            self.save("core-compose")
            self.pause(1450)
            self.click("提交核验")
            expect(page.locator("main")).to_contain_text("待核验")
            self.role("reviewer")
            self.go("/review/")
            self.click("核对无误，接受")
            expect(page.locator("main")).to_contain_text("暂无待核验")
            self.role("writer")
            self.go("/me/")
            self.click("开放馆藏记录")
            self.click("提交更正")
            page.locator("#id_text").fill("每周三、周五开放")
            page.locator("#id_confirmed").check()
            self.click("提交核验")
            expect(page.locator("main")).to_contain_text("待核验")
            self.role("reviewer")
            self.go("/review/")
            expect(page.locator("main")).to_contain_text("本次变更")
            self.save("core-review")
            self.pause(1750)
            self.click("核对无误，接受")
            expect(page.locator("main")).to_contain_text("暂无待核验")
            self.role(None)
            self.go("/entries/?q=开放馆藏")
            self.click("开放馆藏记录")
            expect(page.locator("main")).to_contain_text("每周三、周五开放")
            expect(page.locator("main")).to_contain_text("修订 2")
            self.pause(1200)

    def test_imports(self):
        # Ignore any operator-provided snapshots, including when capturing screenshots.
        title = "Obsidian Sync 的同步历史与版本历史"
        with (
            TemporaryDirectory() as root,
            self.settings(LOCAL=Path(root)),
            sync_playwright() as driver,
        ):
            browser = driver.chromium.launch(channel="chrome", headless=True)
            self.context = browser.new_context(viewport={"width": 1360, "height": 940})
            self.page = page = self.context.new_page()
            page.set_default_timeout(4000)
            self.role("writer")
            self.go("/plugins/")
            group = page.locator('[data-children="external"]')
            github = group.locator('input[value="github"]')
            github.uncheck()
            group.get_by_text("应用子插件").click()
            expect(github).not_to_be_checked()
            self.go("/imports/")
            expect(page.locator("main")).not_to_contain_text("GitHub 公开仓库与问题")
            expect(page.locator("main")).to_contain_text(title)
            self.go("/plugins/")
            group.get_by_text("恢复该组").click()
            expect(github).to_be_checked()
            if self.capture:
                group.screenshot(path=self.output / "children.png")
            page.locator("nav").get_by_text("数据导入", exact=True).click()
            self.click("本地项目目录")
            page.get_by_role("checkbox", name=title).check()
            self.save("imports")
            page.set_viewport_size({"width": 390, "height": 844})
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 390)
            self.click("提交所选资料审核")
            expect(page.locator("main")).to_contain_text("待核验")
            self.role(None)
            self.go("/entries/?q=版本历史")
            expect(page.locator("main")).not_to_contain_text(title)
            self.role("reviewer")
            self.go("/review/")
            expect(page.locator("main")).to_contain_text(title)
            self.click("核对无误，接受")
            expect(page.locator("main")).to_contain_text("暂无待核验")
            self.role("writer")
            self.go("/imports/?source=catalog")
            expect(page.locator("article").filter(has_text=title).locator("input")).to_have_count(0)
            sample = settings.BASE_DIR / "wiki" / "external_catalog.json"
            rows = json.loads(sample.read_text(encoding="utf8"))
            rows[0]["records"][0]["text"] += "（演示用快照差异）"
            (Path(root) / "external-catalog.json").write_text(json.dumps(rows), encoding="utf8")
            self.go("/imports/?source=catalog&filter=changed")
            expect(page.locator("main")).to_contain_text("提议更正")
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 390)
            page.set_viewport_size({"width": 1360, "height": 940})
            self.save("changes")
            self.role("editor")
            self.go("/imports/sources/")
            page.locator("textarea").fill(
                "remotely-save/remotely-save#967@0.5.25:feedback:comments"
            )
            self.click("保存清单")
            expect(page.locator("main")).to_contain_text("1 个采集目标")
            page.locator('input[name="project"]').fill("remotely-save/remotely-save")
            page.locator('input[name="query"]').fill("WebDAV")
            self.click("保存发现条件")
            expect(page.locator("main")).to_contain_text("discover_external github")
            self.save("sources")
            page.set_viewport_size({"width": 390, "height": 844})
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 390)
            page.set_viewport_size({"width": 1360, "height": 940})
            self.role("writer")
            (Path(root) / "external-github.json").write_text(
                json.dumps(discussion()), encoding="utf8"
            )
            self.go("/imports/?source=github&filter=signals")
            expect(page.locator("main")).to_contain_text("分类建议 · 持续使用")
            expect(page.locator("main")).to_contain_text("放弃使用线索")
            self.save("threads")
            page.set_viewport_size({"width": 390, "height": 844})
            page.get_by_text("查看同一讨论", exact=True).first.click()
            expect(page.locator("article")).to_have_count(2)
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 390)
            self.go("/plugins/")
            self.click("全部停用")
            self.go("/entries/?q=版本历史")
            self.click(title)
            expect(page.locator("main")).to_contain_text("已删除的项目需到版本历史中核对")
            browser.close()

    def test_shared_analysis(self):
        with sync_playwright() as driver:
            browser = driver.chromium.launch(channel="chrome", headless=True)
            self.context = browser.new_context(viewport={"width": 1360, "height": 940})
            self.page = self.context.new_page()
            self.page.set_default_timeout(4000)
            self.role("editor")
            self.go("/software/joplin-backup/results/")
            choice = self.page.locator("select[name=revision]")
            choice.select_option(index=1)
            self.click("按站内规则归类并共享")
            expect(self.page.locator(".comparisons section")).to_have_count(1)
            with patch("wiki.ai_rules.ALGORITHM_VERSION", "2", create=True):
                choice.select_option(index=1)
                self.click("按站内规则归类并共享")
                expect(self.page.get_by_text("算法结果一致")).to_be_visible()
            self.page.locator(".comparisons summary").first.click()
            self.save("shared-analysis")
            self.page.set_viewport_size({"width": 390, "height": 844})
            self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), 390)
            self.role(None)
            self.go("/software/joplin-backup/")
            self.page.get_by_text("共享分类建议", exact=False).first.click()
            self.page.locator('a[href*="#result-"]').first.click()
            expect(self.page.locator("section:target")).to_be_visible()
            browser.close()

    def test_similar_alignment(self):
        from wiki import ai_rules, workflow
        from wiki.analysis_artifacts import share
        from wiki.test_workflow import post, source

        phrase = "必须按月保留"
        proposal = post(
            self.users["writer"],
            source(
                software="joplin-backup",
                source_type="feedback",
                text=phrase,
                url="https://example.org/backup/monthly",
            ),
        )
        revision = workflow.review(self.users["reviewer"], proposal["revision_id"], "accept")
        item = share(self.users["editor"], revision, "align", rules=ai_rules, phrase=phrase)
        with sync_playwright() as driver:
            browser = driver.chromium.launch(channel="chrome", headless=True)
            self.page = browser.new_page(viewport={"width": 390, "height": 844})
            self.go("/research/analyze/")
            for question, status in (
                ("需要每月留一份", "已复用相似表达的对齐结果"),
                ("最好每月留一份", "相似表达仅供参考，未复用"),
            ):
                self.page.locator("#need").fill(question)
                self.click("分析需求")
                row = self.page.locator(".follow-up")
                expect(row).to_contain_text(status)
                expect(row.locator("a")).to_have_attribute("href", f"/api/v1/analysis/{item.pk}")
                expect(row.locator("a")).to_contain_text(phrase)
                expect(row.locator('input[value="monthly"]')).to_be_visible()
                expect(row.locator("input:checked")).to_have_count(0)
                if question == "需要每月留一份":
                    self.save("semantic-reuse")
                self.assertLessEqual(
                    self.page.evaluate("document.documentElement.scrollWidth"), 390
                )
            self.page.locator(".follow-up a").click()
            expect(self.page.locator("body")).to_contain_text(str(item.pk))
            browser.close()

    def test_research(self):
        with patch("wiki.management.commands.load_research._require_demo"):
            call_command("load_research", apply=True, community=True, stdout=io.StringIO())
        with sync_playwright() as driver:
            browser = driver.chromium.launch(channel="chrome", headless=True)
            self.page = browser.new_page(viewport={"width": 1360, "height": 940})
            self.page.set_default_timeout(4000)
            self.research()
            self.page.set_viewport_size({"width": 390, "height": 844})
            self.page.reload()
            self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), 390)
            self.click("清除对照")
            expect(self.page.get_by_text("记住本页修订", exact=True)).to_be_visible()
            self.click("跨社区反馈")
            expect(self.page.get_by_text("其他版本", exact=True).first).to_be_visible()
            self.click("可暂缓的方向")
            expect(self.page.get_by_text("· 暂缓重复查证", exact=False).first).to_be_visible()
            self.page.locator('.report input[name="target_version"]').fill("3")
            self.click("只核对 Joplin")
            expect(self.page.locator(".report .status")).to_have_text("待验证")
            self.go(
                "/research/?candidates=joplin&must=bundled&must=attachments&target_version=2.14"
            )
            plan = self.page.locator(".follow-up")
            expect(plan).to_contain_text("暂缓重复查证")
            expect(plan).to_contain_text("restore attachments")
            self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), 390)
            if self.capture:
                self.page.set_viewport_size({"width": 1024, "height": 850})
                plan.screenshot(path=self.output / "follow-up.png")
            self.click("拆解需求")
            self.page.locator("#need").fill(
                "必须按月保留，最好长期恢复附件，还要能在手表上离线编辑"
            )
            self.click("分析需求")
            expect(self.page.locator("main")).to_contain_text("未匹配到唯一条件")
            self.page.locator('input[value="monthly"]').check()
            self.page.locator('input[value="attachments"]').check()
            self.save("analyze")
            self.click("用所选条件调研")
            expect(self.page.locator('input[name="must"][value="monthly"]').first).to_be_checked()
            browser.close()

    def research(self):
        self.go("/")
        page = self.page
        page.locator("nav").get_by_text("需求调研").click()
        page.get_by_role("searchbox", name="描述需求").fill("安卓手机和电脑不同时在线怎么同步笔记")
        self.click("查找候选")
        for slug in ("foldersync", "remotely-save", "syncthing"):
            expect(page.locator("#candidate-" + slug)).to_be_visible()
        page.locator(".report .field-source summary").first.click()
        page.locator(".report-tools").evaluate("el => el.scrollIntoView({block: 'start'})")
        page.evaluate("window.scrollBy(0, -90)")
        self.pause()
        if self.capture:
            page.screenshot(path=self.output / "research.png")
        self.click("记住本页修订")
        expect(page.get_by_text("没有新增或更正", exact=False)).to_be_visible()
        self.pause()

    def test_two_sessions(self):
        errors = []
        with sync_playwright() as browser_driver:
            browser = browser_driver.chromium.launch(channel="chrome", headless=True)
            size = {"width": 1360, "height": 940}
            self.context = browser.new_context(
                viewport=size,
                **(
                    {"record_video_dir": self.output, "record_video_size": size}
                    if self.capture
                    else {}
                ),
            )
            self.page = self.context.new_page()
            self.page.set_default_timeout(4000)
            self.page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                self.walkthrough()
                self.plugin_profiles()
                self.plugins_and_layout()
                self.shared_results()
                self.core_publication()
            finally:
                self.context.close()
                if self.capture:
                    self.page.video.save_as(self.output / "handoff.webm")
                    self.page.video.delete()
            phone = browser.new_page(viewport={"width": 390, "height": 844})
            self.page = phone
            self.go("/")
            expect(phone.locator(".fold")).to_be_visible()
            self.save("mobile")
            phone.locator(".fold").click()
            expect(phone.locator(".filter").first).to_be_visible()
            for url in [
                "/",
                "/plugins/",
                "/entries/",
                "/software/joplin-backup/?preset=developer",
                "/software/joplin-backup/results/",
                "/login/",
            ]:
                self.go(url)
                if url == "/plugins/":
                    phone.locator('[data-profile="developer"] button').click()
                    expect(phone.locator('[data-profile="developer"]')).to_have_attribute(
                        "aria-current", "true"
                    )
                    self.save("profiles-mobile")
                    phone.locator('[data-profile="site"] button').click()
                    self.click("发现算法")
                    expect(phone.locator(".method-settings select")).to_have_count(5)
                if url.endswith("/results/"):
                    phone.locator(".artifact summary").first.click()
                self.assertLessEqual(phone.evaluate("document.documentElement.scrollWidth"), 390)
            phone.locator("#id_username").fill("writer")
            phone.locator("#id_password").fill(self.login_password)
            phone.locator(".login button").click()
            expect(phone.locator("nav")).to_contain_text("我的贡献")
            browser.close()
        self.assertFalse(errors, errors)
