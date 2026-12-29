"""One-shot snapshot collection. Does not submit or publish records."""

from django.core.management import BaseCommand, CommandError

from wiki.children import active
from wiki.collection import refresh


class Command(BaseCommand):
    help = (
        "无输入时增量执行已保存的清单。直接提供输入时沿用完整替换，追加请用 --incremental。"
        "github 接收 owner/repo、owner/repo#编号[@版本][:feedback][:comments] 或 owner/repo!讨论编号。"
    )

    def add_arguments(self, parser):
        parser.add_argument("source")
        parser.add_argument("inputs", nargs="*")
        parser.add_argument(
            "--incremental", action="store_true", help="仅合并本轮采集内容，保留其他项目和记录"
        )
        parser.add_argument("--dry-run", action="store_true", help="读取并比较，不保存结果")

    def handle(self, *args, **options):
        key = options["source"]
        try:
            adapter = active("external").get(key)
            if not callable(getattr(adapter, "refresh", None)):
                raise ValueError("来源未启用或不支持刷新。")
            result = refresh(
                key,
                adapter,
                options["inputs"],
                incremental=options["incremental"],
                dry_run=options["dry_run"],
            )
        except Exception as exc:
            raise CommandError(f"无法刷新候选快照，原快照保留。{exc}") from exc
        label = "预览" if options["dry_run"] else "完成"
        return (
            f"{key} {result['mode']}{label}。新增 {result['added']}，变化 {result['changed']}，"
            f"未变 {result['unchanged']}，移出快照 {result['removed']}，条件请求复用 {result['reused']}。未写入词条库。"
        )
