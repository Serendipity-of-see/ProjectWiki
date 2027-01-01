# 58 · 多社区反馈与 Agent 导入

## 体验已整理的反馈

使用专用演示库执行 `uv run python manage.py import_projects --demo`，再执行 `uv run python manage.py sync_indexes`。命令追加[第一人称样本](data/experience.md)，仍保留第 57 篇的项目与议题。重复执行不增加已有反馈权重。演示预载有专门标记，未经过站点人工审核。

30 条中文转述附原帖链接、日期及标签。比如有人明确因工作政策变化而放弃 Joplin，另有人仅考虑停用。不要将政策限制计作软件故障，也不要把可能放弃算作已经弃用。持续使用与后续弃用可以同时成立，不能用这些记录计算留存率。

## 维护者采集

在项目根目录运行，首个参数为来源，随后是本站已登记的软件标识、可公开的检索词和保留数量。以下两行会向对应社区发送检索词，不发送站内账号、历史报告或令牌。

~~~powershell
uv run python manage.py refresh_external hn joplin "Joplin using" 8 --incremental
uv run python manage.py refresh_external forum joplin "joplin:sync problem" 8 --incremental
~~~

- hn 使用 [Hacker News 搜索](https://hn.algolia.com/api)查评论。forum 支持 joplin、syncthing、obsidian 三个固定的 Discourse 站点，冒号前选择社区。站内标识和社区可以不同，请核对帖子实际描述的是哪款软件。
- 只取第一页，最多请求 50 条，每轮保留 1 至 20 条。默认排序优先看明示原因的弃用、长期使用、具体故障和其他使用自述。排序依据可能误判。片段可能省略语境、转述他人或带有个人信息。先读原帖再决定是否允许公开。版本未说明时留空。
- 建议保留 `--incremental`，按链接合并，省略时使用原有替换模式。加 `--dry-run` 只预览变动，仍会请求外部站点。快照统计包含项目容器，网页只列材料。无匹配或请求失败时保留已有快照。支持沿用 source_plan 保存采集参数。
- 登入[数据导入](http://127.0.0.1:8001/imports/)，切换来源，按「使用线索」筛选。确认一手经历后再选择反馈标签并勾选送审，每次最多 10 条。自动采集默认为普通资料，发布后不支持直接修改资料类型。需要摘要、多标签或脱敏时先整理为 Agent 草稿。不要直接转载无授权全文。

## 任何 Agent 都可以准备草稿

使用 [Skill 草稿示例](skills/projectwiki/references/feedback.json)。选择具体原帖链接，在 text 中区分本人明说的原因与未知部分。只从允许分享的公开内容中摘取必要信息。严禁放入私信、日志、密钥、身份信息或私人任务。**导入快照后本站能访问导入页的登录用户可阅读材料**，只在可信环境操作。

~~~powershell
uv run python -B -S skills/projectwiki/scripts/projectwiki.py preview skills/projectwiki/references/feedback.json
uv run python manage.py refresh_external agent skills/projectwiki/references/feedback.json --incremental
~~~

第一行离线检查，第二行由站点维护者执行，仅读取本地文件。无需维护权限时可走 Skill 原有交互投稿。示例与演示库包含同一条反馈，可核对重复导入行为。

草稿顶层仅含 items。Skill 每批最多 20 条，站点文件导入支持 1 至 200 条、最多 1 MiB。每项仅支持 kind 为 source、software 为站内标识、source_type 为 feedback、docs 或 release，必须有 title、text、公开 HTTPS url，可附 version、published_at、tags。不接受判断、更新指令或审核字段。不跟随文件内链接。站点再次校验项目归属和已提交来源，冲突时请人工核对。

## 扩展

三款适配器沿用 external 子插件协议。RECORDS_ONLY 表示只展示附带记录，快照 name 固定为站内标识，url 为登记主页。新社区可复用 feedback_import.collect，并实现 search_feedback(query, limit) 返回含标题、正文、链接和日期的列表。PROJECTWIKI_FEEDBACK_RANKING 接受记录副本，返回全部下标的排列，不能借排序增加材料。使用提示与审核分开，人工确认才改变投稿分类。
