"""Conservative, deterministic aspect cues for public feedback. No network or model calls."""

import re

ALGORITHM_VERSION = "1"
MAX_OPINIONS = 12

# Each match must carry an evaluation, not merely mention an aspect or a duration.
_RULES = (
    (
        "同步",
        "同步缓慢",
        "negative",
        r"同步(?:很|太|特别|速度)?慢|slow sync\b|sync(?:ing)? is (?:very )?slow\b",
    ),
    (
        "同步",
        "同步失败",
        "negative",
        r"无法同步|同步(?:失败|不了)|不能同步|sync(?:ing)? (?:failed|fails|doesn't work)|can't sync",
    ),
    (
        "同步",
        "同步冲突",
        "negative",
        r"同步冲突|(?:偶有|少量|发生|出现|遇到)[^，。；]{0,6}冲突|报告(?:了)?[^，。；]{0,4}冲突|冲突文件|sync conflicts?\b",
    ),
    (
        "同步",
        "同步可靠",
        "positive",
        r"同步(?:效果良好|稳定|可靠|顺畅)|sync(?:ing)? (?:is reliable|works well)",
    ),
    (
        "同步",
        "同步较快",
        "positive",
        r"同步(?:速度)?(?:很快|快)|fast sync\b|sync(?:ing)? is fast\b",
    ),
    (
        "数据安全",
        "数据丢失",
        "negative",
        r"(?:笔记|数据|文件|附件|内容)(?:目录)?(?:的内容)?(?:全部)?丢失|丢失(?:该段文字|数据|笔记|文件|内容|附件)|lost my (?:notes|data|files)\b",
    ),
    (
        "导入迁移",
        "导入后图片缺失",
        "negative",
        r"(?:图片|附件)[^，。；]{0,4}(?:未显示|缺失|丢失|没有显示)",
    ),
    ("数据导出", "导出不便", "negative", r"导出(?:不便|困难|麻烦)|hard to export\b"),
    (
        "快照恢复",
        "恢复不便",
        "negative",
        r"(?:恢复|回退)(?:操作)?(?:没有那么方便|不便|困难)|hard to restore\b",
    ),
    (
        "快照恢复",
        "恢复后可见图片",
        "positive",
        r"恢复(?:后|时)?(?:能)?看到(?:全部)?(?:图片|附件)|(?:图片|附件)(?:可见|显示正常)",
    ),
    ("编辑", "撤销困难", "negative", r"难以撤销|无法撤销|can't undo\b"),
    ("编辑", "编辑方式不适用", "negative", r"不喜欢.{0,5}编辑器|dislike the editor\b"),
    ("笔记组织", "管理困难", "negative", r"(?:标签|收件箱).{0,6}难以管理"),
    ("网页剪藏", "剪藏失效", "negative", r"(?:网页剪藏|剪藏功能)(?:亦|已)?(?:停止工作|失效)"),
    (
        "性能",
        "响应缓慢",
        "negative",
        r"速度不快|(?:响应|反应|运行|加载|启动|速度)(?:太|很|特别|比较)?慢|太卡了|\b(?:slow response|runs slowly|is slow)\b",
    ),
    (
        "性能",
        "响应较快",
        "positive",
        r"满意速度|(?:响应|反应|运行|加载|启动|速度)(?:很快|快|流畅)|\b(?:very fast|is fast|runs fast)\b",
    ),
    (
        "资源占用",
        "内存开销大",
        "negative",
        r"不满意内存占用|内存(?:占用|消耗)(?:很|太|过)?(?:高|大)|uses too much memory\b",
    ),
    ("功耗", "功耗满意", "positive", r"满意[^，。,;]{0,15}功耗|很省电"),
    (
        "稳定性",
        "运行可靠",
        "positive",
        r"运行(?:稳定|可靠|顺利|顺畅)|很稳定|满意[^，。,;]{0,12}稳定性|\b(?:very|is) (?:stable|reliable)\b",
    ),
    (
        "稳定性",
        "运行不稳定",
        "negative",
        r"不稳定|闪退|崩溃|(?:应用|客户端)(?:反复|多次|频繁)?退出|(?:反复|多次)退出|\b(?:crash(?:es|ed|ing)?|unstable)\b",
    ),
    (
        "安装配置",
        "配置方便",
        "positive",
        r"(?:安装|配置|设置)(?:很|非常)?(?:简单|方便|容易)|easy to (?:install|configure|set up)\b",
    ),
    (
        "安装配置",
        "配置困难",
        "negative",
        r"(?:安装|配置|设置)(?:很|太)?(?:复杂|麻烦|困难|不便)|hard to (?:install|configure|set up)\b",
    ),
    ("兼容性", "兼容性差", "negative", r"不兼容|兼容性(?:很|太)?(?:差|不好)|\bincompatible\b"),
    ("功能覆盖", "功能缺失", "negative", r"缺少[^，。]{0,12}(?:功能|能力)|missing features?\b"),
    ("易用性", "操作方便", "positive", r"操作(?:方便|简单)|易于使用|easy to use\b"),
    ("易用性", "操作困难", "negative", r"难以使用|操作(?:复杂|困难)|hard to use\b"),
    (
        "整体体验",
        "未说明具体原因",
        "negative",
        r"不好用|很难用|体验(?:不好|很差)|\b(?:terrible|awful|bad experience)\b",
    ),
    (
        "整体体验",
        "未说明具体原因",
        "positive",
        r"好用|体验良好|(?:整体|仍|非常)满意|\b(?:great experience|works great)\b",
    ),
    ("整体体验", "评价一般", "neutral", r"体验一般|(?:感觉|评价)一般|中规中矩|just okay\b"),
)
_PATTERNS = [(f, r, p, re.compile(expr, re.I)) for f, r, p, expr in _RULES]
_NEGATED = re.compile(
    r"(?:未|没|没有|不|无|不会|从未|避免|并非|不再|不算|不是)(?:再|出现|遇到|发生|那么|很|太|经常|频繁|过|非常|觉得|容易|任何)*$"
    r"|\b(?:not|no|never|without|isn't|doesn't|didn't|no longer)(?:\s+(?:any|really|very|a|have|had|experience|it|ever))*\s*$",
    re.I,
)
_UNCERTAIN = re.compile(
    r"如果|假如|是否|可能|据说|听说|[?？]|\b(?:if|might|would|maybe|reportedly)\b", re.I
)


def _sentences(text):
    fenced = False
    for line in text.splitlines():
        if line.strip().startswith(("\x60\x60\x60", "~~~")):
            fenced = not fenced
            continue
        if fenced or line.lstrip().startswith((">", "＞")):
            continue
        for sentence in re.split(r"(?<=[。！？!?；;])|(?<=\.)\s+", line):
            quote = sentence.strip()
            # Query strings in links are not questions about the product.
            plain = re.sub(r"https?://[^\s，。；）)】>]+", "", quote)
            if not 0 < len(quote) <= 240 or _UNCERTAIN.search(plain):
                continue
            if not any(mark in quote for mark in ('"', "“", "”", "「", "」", "<", ">", "\x60")):
                yield quote


def extract(text):
    opinions = []
    seen = set()
    for quote in _sentences(text):
        for feature, reason, polarity, pattern in _PATTERNS:
            key = (feature, reason, polarity)
            if key in seen:
                continue
            for match in pattern.finditer(quote):
                if _NEGATED.search(quote[max(0, match.start() - 45) : match.start()]):
                    continue
                seen.add(key)
                opinions.append(
                    dict(feature=feature, reason=reason, polarity=polarity, quote=quote)
                )
                if len(opinions) == MAX_OPINIONS:
                    return {"opinions": opinions}
                break
    return {"opinions": opinions}
