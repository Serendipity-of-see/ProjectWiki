"""Small, offline seed drawn from research notes 21, 25 and 30.

The acceptance events represent the local demo. S31 and S30 are deliberately
absent: the walkthrough adds them in separate sessions.
"""

from django.db import transaction
from django.utils import timezone

from .inputs import source_identity
from .models import Condition, Entry, Relation, Review, Revision, Software

CONDITIONS = [
    ("monthly", "每个有备份的月份保留一份", ["按月保留", "每月留一份", "每月保留一份"]),
    ("attachments", "有长期恢复全部附件的使用反馈", ["长期恢复附件", "长期恢复全部附件"]),
    ("history", "从单个 JEX 找回每次编辑", ["单包编辑历史", "单个 JEX 包含编辑历史"]),
    ("retention", "可设置保留策略", ["保留策略", "备份保留规则"]),
    ("bundled", "无需另装备份插件", ["无需额外装插件", "随附备份插件"]),
    ("markdown", "笔记原稿为本地 Markdown 文件", ["本地 Markdown", "本地纯文本"]),
    ("offline", "两端错时上线也能同步", ["错时同步", "设备不同步在线"]),
    ("direct", "无需第三台设备保存文件", ["只存两份", "不经第三台设备存储"]),
    ("per_folder", "可按目录设置同步网络", ["按目录分流", "按文件夹限制网络"]),
]

JOPLIN_FORUM = (
    "https://discourse.joplinapp.org/t/"
    "simple-solution-to-backup-joplin-offline-for-future-restore-without-internet/35455/"
)
QOWNNOTES = "https://github.com/pbek/QOwnNotes/issues/2189#issuecomment-"
SYNC_FORUM = (
    "https://forum.syncthing.net/t/is-it-possible-to-sync-files-between-devices-"
    "which-are-rarely-if-ever-turned-on-at-the-same-time/12920/"
)


def _software(slug, name, category, homepage, summary, aliases, path, **paths):
    return Software.objects.create(
        slug=slug,
        name=name,
        category=category,
        homepage=homepage,
        summary=summary,
        aliases=aliases,
        paths={"default": path, **paths},
    )


@transaction.atomic
def populate(author, reviewer):
    """Populate an empty demo database. Never update or delete existing records."""
    Condition.objects.bulk_create(
        Condition(key=key, label=label, aliases=aliases) for key, label, aliases in CONDITIONS
    )

    def link(**fields):
        relation = Relation.objects.create(**fields)
        relation.versions.create(
            number=1,
            kind=relation.kind,
            title=relation.title,
            evidence=relation.evidence,
            author=author,
        )

    def publish(software, kind, *, simulated=False, identity=None, **fields):
        entry = Entry.objects.create(
            kind=kind,
            owner=author,
            entity=software,
            type_key=f"software.{kind}",
            simulated=simulated,
            identity=identity,
        )
        row = Revision.objects.create(
            entry=entry,
            number=1,
            status="published",
            author=author,
            **fields,
        )
        entry.current = row
        entry.save(update_fields=["current"])
        return row

    def source(software, title, text, url, *, kind="docs", date=None, version="", tags=()):
        row = publish(
            software,
            "source",
            identity=source_identity(url),
            title=title,
            text=text,
            url=url,
            attributes={"source_type": kind, "tags": sorted(set(tags))},
            published_at=date,
            version=version,
            checked_at=timezone.now(),
        )
        Review.objects.create(
            revision=row,
            user=reviewer,
            action="accept",
            reason="演示库预载，出处见原文链接。",
        )
        return row

    def claim(key, verdict, title, text, *refs, version="", path="default", simulated=False):
        row = publish(
            refs[0].entry.entity,
            "claim",
            title=title,
            text=text,
            trusted=True,
            attributes={"path": path, "condition": key, "verdict": verdict},
            version=version,
            simulated=simulated,
        )
        row.evidence.set(refs)

    joplin = _software(
        "joplin",
        "Joplin",
        "笔记",
        "https://joplinapp.org/",
        "记录和整理笔记。选型时可分别核对桌面端的备份方式、插件配置和版本要求。",
        ["Joplin 笔记", "Joplin Desktop"],
        "使用桌面版随附的插件",
    )
    backup = _software(
        "joplin-backup",
        "Joplin Backup",
        "笔记",
        "https://joplinapp.org/plugins/plugin/io.github.jackgruber.backup/",
        "为 Joplin 制作备份。可分别查阅 JEX 导出、保留策略、附件恢复和编辑历史的依据。",
        [
            "Backup",
            "Simple Backup",
            "Joplin 备份",
            "笔记备份",
            "按月保留",
            "每月留一份",
            "每月保留一份",
            "每月自动备份",
            "恢复附件",
            "编辑历史",
            "JEX",
        ],
        "在 Joplin 桌面版用 Backup 管理 JEX 备份",
    )
    qown = _software(
        "qownnotes",
        "QOwnNotes",
        "笔记",
        "https://www.qownnotes.org/",
        "桌面端 Markdown 笔记工具。这里收录从 Joplin 迁移笔记及处理图片引用的资料。",
        ["附件迁移", "笔记迁移", "缺图"],
        "从 Joplin 导入 QOwnNotes",
    )
    obsidian = _software(
        "obsidian",
        "Obsidian",
        "笔记",
        "https://obsidian.md/",
        "围绕本地笔记库整理和关联知识。这里关注文件格式与其他编辑器的使用方式。",
        ["黑曜石", "本地笔记"],
        "直接管理本地笔记库",
    )
    sync = _software(
        "syncthing",
        "Syncthing",
        "同步",
        "https://syncthing.net/",
        "在设备间同步文件夹。可比较两台设备直接同步与借助常开 NAS 中转两种用法。",
        ["文件同步", "错时同步", "多端同步"],
        "两台设备同时在线",
        nas="通过常开的 NAS 中转",
    )
    fork = _software(
        "syncthing-fork",
        "Syncthing-Fork",
        "同步",
        "https://github.com/researchxxl/syncthing-android",
        "Android 上的 Syncthing 客户端。这里关注手机端的网络条件和按目录设置同步规则。",
        ["安卓同步", "手机同步", "按目录分流"],
        "先允许应用使用目标网络，再按目录设置",
    )

    announcement = source(
        joplin,
        "Joplin 2.14 发布公告",
        "公告介绍了随产品提供的 JackGruber Backup 插件。",
        "https://joplinapp.org/news/20240301-release-2-14/",
        kind="release",
        version="2.14",
        date="2024-03-01",
    )
    claim(
        "bundled",
        "yes",
        "桌面版随附 Backup",
        "随附并不证明某台设备已启用插件。",
        announcement,
        version="2.14",
    )
    link(
        source=joplin,
        target=backup,
        kind="bundles",
        title="Joplin 2.14 随附 Backup 插件",
        evidence=announcement,
    )
    manual = source(
        backup,
        "Backup 安装说明与 JEX 常见问题",
        "从 Joplin 2.14.6 起内置插件。JEX 包含备份时的笔记本、笔记和附件，不含历史修订。",
        backup.homepage,
        tags=["备份", "编辑历史"],
    )
    claim(
        "bundled",
        "yes",
        "无需额外安装",
        "Joplin 2.14.6 起内置 Backup，仍需按配置文件分别设置。",
        manual,
        version="Joplin 2.14.6 起",
    )
    claim(
        "history",
        "no",
        "单包不含应用内历史修订",
        "单个 JEX 只保存备份时的内容，无法从该包找回每一次编辑。",
        manual,
    )
    claim(
        "history",
        "yes",
        "模拟误读，供修订演示",
        "按月保留备份等于单个 JEX 带有每次编辑的历史。",
        manual,
        simulated=True,
    )
    repeated = source(
        backup,
        "定期备份与多次恢复 · 第 3 楼",
        "发帖人自述每 24 小时备份，保留数月，曾反复恢复。未说明逐次核对全部附件。",
        JOPLIN_FORUM + "3",
        kind="feedback",
        date="2024-01-24",
        tags=["备份", "恢复"],
    )
    images = source(
        backup,
        "导入后图片可见 · 第 14 楼",
        "另一位用户找到主程序的导入入口后，反馈这次恢复能看到图片。",
        JOPLIN_FORUM + "14",
        kind="feedback",
        date="2024-02-23",
        tags=["恢复", "附件"],
    )
    claim(
        "attachments",
        "unknown",
        "长期恢复全部附件仍缺同条件回访",
        "一人多次恢复，另一人看到图片。两条经历无法证明同一人长期恢复了全部附件。",
        repeated,
        images,
    )
    missing = source(
        qown,
        "迁入后部分图片缺失",
        "用户报告从 Joplin 导入约 1,400 条笔记，部分图片未显示。",
        QOWNNOTES + "882139676",
        kind="feedback",
        date="2021-07-19",
        tags=["迁移", "附件"],
    )
    followup = source(
        qown,
        "原报告人的后续回访",
        "同一用户反馈当时的新版在其样本上表现正常，未写确切版本。",
        QOWNNOTES + "886041011",
        kind="feedback",
        tags=["迁移", "附件"],
    )
    claim(
        "attachments",
        "unknown",
        "迁入回访只覆盖该用户的样本",
        "这是从 Joplin 迁至 QOwnNotes 的经历，缺少长期回写 Joplin 并恢复全部附件的记录。",
        missing,
        followup,
    )
    link(
        source=backup,
        target=qown,
        kind="reference",
        title="开发参考 · 从 Joplin 迁往 QOwnNotes 的图片问题",
        evidence=missing,
    )
    vault = source(
        obsidian,
        "Obsidian 数据存储说明",
        "笔记库是本地文件夹，笔记原稿采用 Markdown 纯文本。",
        "https://obsidian.md/help/data-storage",
    )
    claim(
        "markdown",
        "yes",
        "可直接管理 Markdown 原稿",
        "笔记原稿为本地 Markdown 文件，可以用其他编辑器修改。",
        vault,
    )
    relay = source(
        sync,
        "Syncthing 中继说明",
        "中继在无法直连时转发两端的流量。",
        "https://docs.syncthing.net/users/relaying.html",
    )
    concurrent = source(
        sync,
        "两端需同时在线 · 第 2 楼",
        "回帖解释了普通中继不代存文件的限制。",
        SYNC_FORUM + "2",
        kind="feedback",
        date="2019-02-24",
        tags=["在线条件", "中继"],
    )
    nas = source(
        sync,
        "通过 NAS 错时同步 · 第 3 楼",
        "用户报告两台设备分别与一台全天在线的 NAS 同步文件。",
        SYNC_FORUM + "3",
        kind="feedback",
        date="2019-02-24",
        tags=["在线条件", "NAS"],
    )
    claim(
        "offline", "no", "两端须同时在线", "普通中继只转发流量，不代存离线文件。", relay, concurrent
    )
    claim(
        "direct", "yes", "中继不留存副本", "两端在线时不需要额外的文件存储设备。", relay, concurrent
    )
    claim(
        "offline", "yes", "借助 NAS 错时同步", "有人让两端先后与常开的 NAS 同步。", nas, path="nas"
    )
    claim("direct", "no", "NAS 保留副本", "这套用法需要 NAS 作为第三台存储设备。", nas, path="nas")
    networks = source(
        fork,
        "按目录设置网络条件",
        "只可选择全局运行条件中已启用的网络类型。",
        fork.homepage + "/blob/v2.2.0.2/wiki/tips-and-tricks/"
        "Use-per-folder-device-custom-sync-conditions.md",
        version="2.2.0.2",
    )
    claim(
        "per_folder",
        "yes",
        "分目录设置同步网络",
        "先允许应用使用目标网络，再为各目录单独设定条件。",
        networks,
        version="2.2.0.2",
    )
