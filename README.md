# ProjectWiki

做新工具前，先查已有软件、插件和组合用法能解决多少问题。ProjectWiki 共享可追溯的词条。默认插件把这些词条组织成软件目录，按条件比较，帮助下一位使用者只补查会改变选择的证据。

**v0.18 本地演示** · [全文与本地向量索引](50-全文与本地向量索引.md) · [相似需求检索与复用](49-相似需求检索与复用.md) · [Agent 优先复用共享分析](48-Agent优先复用共享分析.md) · [共享分析与算法对照](47-共享分析与算法对照.md) · [可替换的 AI 分析插件](46-可替换的AI分析插件.md) · [按证据缺口补查](45-按证据缺口补查.md) · [按需求自动发现讨论](44-按需求自动发现讨论.md) · [社区讨论与使用线索](43-社区讨论与使用线索.md) · [数据源管理与增量采集](42-数据源管理与增量采集.md) · [父子插件与数据导入](41-父子插件与数据导入.md) · [外部来源与按方向复查](40-外部来源与按方向复查.md) · [需求调研与证据复用](39-需求调研与证据复用.md) · [插件预设](38-插件组合与预设管理.md) · [实际操作录屏](docs/demo/handoff.webm) · [插件设计](34-无插件基线与默认插件边界.md) · [手机页面](docs/demo/mobile.png) · [独立 Skill](skills/projectwiki/SKILL.md) · [接口与扩展](docs/development.md)

![探索软件，可按硬条件和偏好比较六款示例软件](docs/demo/explore.png)

[查看逐项调研计划](docs/demo/follow-up.png)。清单截图来自 v0.12，讨论截图来自 v0.11，导入和差异截图来自 v0.10，子插件截图来自 v0.9。旧版探索截图及录屏用于演示原有流程。

## 在本机启动

项目使用 Python 3.12、Django 5.2、Django REST framework、SQLite 和服务端模板。安装 [uv](https://docs.astral.sh/uv/getting-started/installation/) 后，在含有 `manage.py` 的目录运行以下命令。首次安装依赖需要网络。锁文件沿用开发环境的清华 PyPI 镜像。

```powershell
uv sync --locked
uv run python manage.py migrate
uv run python manage.py sync_indexes
uv run python manage.py seed_demo
# 下行可选，追加笔记同步案例
uv run python manage.py load_research --community --apply
uv run python manage.py runserver 127.0.0.1:8001
```

从 v0.5 至 v0.8 升级无需数据库迁移，重启服务即可。想补充新案例时单独执行上面的 `load_research` 命令。从 v0.3 或 v0.4 升级时先停止写入并备份数据库，再执行上面的迁移命令。无需重建示例。从 v0.2 升级时先停止写入并备份数据库。迁移会保留原有资料和账号。录入独立资料后旧结构无法表达新数据，回退前请读[升级说明](35-通用词条与独立审核.md)。

打开 [探索软件](http://127.0.0.1:8001/)。演示数据保存在本机 `demo.sqlite3`，无需模型、API 密钥或前端构建。再次运行 `seed_demo` 会保留已有数据。**不要把演示服务器暴露到公网。**

登录所需的随机密码和专用客户端令牌只保存在本机 `.local/demo-accounts.txt`。普通用户用 `writer`，核对原始资料用 `reviewer`，整理站点分析用 `editor`。不同浏览器配置文件可以同时扮演这些角色，也可退出后切换。网页上切换找软件和看开发参考不会改变权限。

## 从网站适配到审核公开

用 `editor` 登录[数据源管理](http://127.0.0.1:8001/imports/sources/)可保存 GitHub 采集目标。只知道仓库名和调研关键词时，保存「自动发现讨论」，运行 `uv run python manage.py discover_external github` 搜索并优先采集使用反馈。由站点维护者执行 `uv run python manage.py refresh_external github` 增量刷新。[查看清单](docs/demo/sources.png) · [使用线索示例](docs/demo/threads.png) · [查看差异](docs/demo/changes.png)

打开[插件管理](http://127.0.0.1:8001/plugins/)，在「数据导入 · 子插件」分别开关 GitHub 和本地项目目录。[查看子插件开关](docs/demo/children.png)

用 `writer` 登录[数据导入](http://127.0.0.1:8001/imports/?source=catalog)，可以只选一条资料送审，再切换到 `reviewer` 核对并决定是否公开。同一出处内容一致或已送审时跳过。选择「有差异」可逐字段核对更正。停用数据导入后，仍能在基础词条查阅已公开的修订。[适配器开发与刷新说明](41-父子插件与数据导入.md)

![逐条核对出处并选择送审](docs/demo/imports.png)

## 从外部线索查到具体版本

[第 40 篇](40-外部来源与按方向复查.md)说明如何接入 GitHub 公开仓库和同类软件目录。网站只读快照。试着[按版本看跨社区问题](http://127.0.0.1:8001/research/?candidates=remotely-save&target_version=0.5.25)，或[核对 Joplin 随附功能](http://127.0.0.1:8001/research/?candidates=joplin&must=bundled&target_version=2.14)，再把版本改成 3.0。每次只暂缓证据充分的具体方向。

## 从真实反馈开始选型

在[共享加工结果页](http://127.0.0.1:8001/software/joplin-backup/results/)选择已核验反馈，维护者可以保存离线分类。访客可从软件详情回查[同一条反馈的多种算法结果](docs/demo/shared-analysis.png)。

先用[拆解需求](http://127.0.0.1:8001/research/analyze/)试试「必须按月保留，最好长期恢复附件」，核对[条件建议](docs/demo/analyze.png)后勾选需要调研的部分。网页先查精确结果，再用可替换的相似需求插件查找等价表达。未复用的部分由站内规则独立匹配。模型由维护者按任务启用。

打开[需求调研](http://127.0.0.1:8001/research/?q=安卓手机和电脑不同时在线怎么同步笔记)，看哪些人用过几个月、遇到什么问题、最终保留或放弃了哪部分用法。再勾选必须条件，看错时同步是否依赖第三台设备。点击「记住本页修订」后，换条件重查能看到哪些材料已经读过。独立 Skill 支持用 `research --since` 复用同站报告。

可选案例增加 2 款软件、14 条用户自述和 3 份项目资料。全部附出处，演示库模拟审核。帖子来自 Obsidian 论坛和 GitHub Issues，缺少精确版本，不能据此估算活跃用户或断言当前版本仍有同样问题。[资料、限制与复用示例](39-需求调研与证据复用.md)

![需求调研中的同帖反馈、持续使用线索与待补依据](docs/demo/research.png)

## 在同一批原文上切换插件组合

打开[插件管理](http://127.0.0.1:8001/plugins/)，可以对照分类、检索、反馈分组和布局，再选「使用此预设」。[查看桌面预设](docs/demo/profiles.png) · [查看手机预设](docs/demo/profiles-mobile.png)

- **普通用户**用列表比较候选，按功能阅读反馈。
- **开发者**按用法数量分类，按来源查看讨论。试着搜索 `pbek/QOwnNotes/issues/2189`，从[原始资料的链接找到候选](docs/demo/references.png)。检索只查本地已收录的资料。
- **跟随站点**恢复站点插件与默认算法。配色独立保留。

单独调整后，先应用更改，再「另存当前组合」。每个浏览器最多保存五个个人组合。首页的「找软件 / 开发参考」只临时切换视角。详见[第 38 篇](38-插件组合与预设管理.md)。

## 不装插件时剩下什么

1. 打开[插件管理](http://127.0.0.1:8001/plugins/)，点「全部停用」。当前浏览器回到[基础模式](docs/demo/basic.png)。初始库按标题逐条显示 6 个实体和 11 条已核验资料，支持文字搜索、修订回查和 JSON 导出。登录后可以[提交普通原始资料](http://127.0.0.1:8001/entries/new/)，无须选择软件。审核人可以在[资料审核](http://127.0.0.1:8001/review/)处理投稿和更正。[查看修订对照](docs/demo/core-review.png)
2. 回到「插件管理」，可以只启用软件发现，也可以只启用工作区外观。反馈分组依赖软件发现。[查看插件管理页](docs/demo/plugins.png)
3. 点「恢复默认插件」。在「界面外观」选纸白、雾蓝或石墨夜，以及列表或卡片布局。[查看深色卡片布局](docs/demo/night.png)
4. 仅想查原文时，直接打开[基础词条](http://127.0.0.1:8001/entries/)，不需要修改偏好。独立客户端同样可以用 `search Joplin --basic`。

普通资料也可以关联软件。核验后开启软件发现，整理判断时即可引用这条修订，不会自动增加用户反馈数。提交和复用的范围见[第 35 篇](35-通用词条与独立审核.md)。

浏览器个人开关不会卸载程序或删除资料。站点级禁用和开发者替换方式见[开发说明](docs/development.md)。下方案例使用全部默认插件。

## 换一项算法，复用原始词条

1. 先看 [Joplin Backup 是否随附](http://127.0.0.1:8001/software/joplin-backup/?must=bundled)。演示库中现有一条依据，默认判断为满足。
2. 在[插件管理](http://127.0.0.1:8001/plugins/)展开「发现算法」，把条件判断改成「肯定结论需两条资料」，点「应用算法」。[查看五项设置](docs/demo/methods.png)
3. 再打开同一页。结果变为待验证，仍能回查同一份证据，反馈数没有增加。这里的两条资料可能来自同一个人。
4. 也可以只改分类、检索、统计或身份对齐。点「恢复站点算法」即可清除个人算法设置。站点维护者可按[第 36 篇](36-发现算法拆分与复用.md)添加自己的实现。

## 保存分组，追溯依据

登录演示账号 `editor`，打开 [Joplin Backup 的共享加工结果](http://127.0.0.1:8001/software/joplin-backup/results/)。分别保存按功能和按来源的分组，展开「版本来源与依赖」，可查到每条依据的具体修订、生成算法、保存人及下游统计。[查看页面](docs/demo/results.png)

在来源分组上「重命名并另存人工分组」，再单独撤销来源分组。另一套算法与人工分组仍可用。两条原文出现在多个分组也只计两条。更正原文后，只有受影响的分组和下游会进入待复查。[查看撤销结果](docs/demo/withdrawal.png) · [第 37 篇](37-加工结果与修订依赖.md)

## 走一遍跨用户调研

以「我需要每月留一份 Joplin 备份，值得自己开发吗」为例。下列步骤使用真实公开出处。账号、审核事件和标明模拟的误读用于演示。录屏在临时数据库中完成，启动后的初始库仍等你提交两项材料。

1. **先查已有判断。** 打开 [Backup 的两个硬条件](http://127.0.0.1:8001/?q=Backup&must=monthly&must=attachments)。已有两条使用反馈，仍缺按月保留的规则和同条件下长期恢复全部附件的证据。可以勾选两款软件对比，或点开判断查看原文。
2. **甲仅分享 S31。** 用 `writer` 打开 [Joplin Backup](http://127.0.0.1:8001/software/joplin-backup/)，点「演示 S31」，预览后确认提交。再次提交相同内容会沿用已有记录。切换到 `reviewer`，在「资料审核」核对[发行说明](https://github.com/JackGruber/joplin-plugin-backup/releases/tag/v1.6.0)并接受。
3. **把已知能力和证据缺口分开。** `editor` 进入软件页「整理为判断」，选「可设置保留策略」和「有依据」，填标题、内容及版本 `1.6.0`，勾选 S31 后发布。换个会话查询，按月规则仍待验证。
4. **乙只补 S30。** 用贡献账号点「演示 S30」，按相同流程提交并核对[规则说明](https://github.com/JackGruber/joplin-plugin-backup/pull/110)。`editor` 新建「每个有备份的月份保留一份」的判断，选「有依据」，同时勾选 S31 和 S30。说明在配置的保留范围内，每个有备份的月份可选留一份，无法补出缺失月份。
5. **换条件，复用原资料。** 重新打开第 1 步的链接，展开两项判断。保留按月要求、取消长期回访要求后点「应用条件」，结果变为完全符合。点「撤销上一步」恢复待验证。用户反馈仍为两条。[查看这一步的页面](docs/demo/conditions.png)
6. **纠正误读。** `editor` 打开标有「模拟资料」的分析，点「修订分析」，将「从单个 JEX 找回每次编辑」改为「有冲突」，说明单个备份与应用内编辑历史的区别。保存后可以查阅修订历史。该模拟分析全程排除在推荐之外。更正原始资料则走核验流程，获准后才会影响依赖它的判断。
7. **查看开发参考。** 打开[开发者视角](http://127.0.0.1:8001/software/joplin-backup/?preset=developer)，区分 Joplin 随附的 Backup 和可参考的 QOwnNotes 迁移经验。再试 [Syncthing 的两项冲突要求](http://127.0.0.1:8001/?q=Syncthing&must=offline&must=direct)。错时同步与无需第三台存储设备分别对应不同用法，不能拼成一项成功案例。[查看开发者页面](docs/demo/developer.png)

```mermaid
flowchart LR
    S31["甲提供 S31<br/>发行说明"] --> R1["核对后的 S31 修订 1"]
    R1 --> A["判断 A<br/>已有保留设置"]
    R1 --> B["判断 B<br/>按月保留已有备份"]
    S30["乙补充 S30<br/>规则说明"] --> R2["核对后的 S30 修订 1"] --> B
    B --> Q["只要求按月保留<br/>完全符合"]
    B --> T["再要求长期恢复附件<br/>待验证"]
    F["两条不同用户反馈<br/>缺少同条件回访"] --> T
    R2 -. "若更新为修订 2" .-> Recheck["仅 B 需复查<br/>A 保持可用"]
```

如需从头重演，可在一份新解压的目录中初始化。维护命令 `uv run python manage.py seed_demo --reset-demo` **会清空整个演示库并更换所有演示凭据**，包括你后续录入的内容。正常启动无需重置。

## 单独使用 Skill 或连接网站

将 [skills/projectwiki](skills/projectwiki) 整个目录放到支持 Skill 的宿主可读取的位置。也可以直接把 [SKILL.md](skills/projectwiki/SKILL.md) 交给 Agent，要求按该流程调研。示例提问为「我想给 Joplin 写一个按月保留备份的插件。先查现成方案和使用者遇到的困难，只补会影响选择的缺口。」

独立调研依赖宿主自己的搜索能力。连接站点后，客户端仅用 Python 标准库，先查已有判断，再按需取回注明修订的原文。以下两条命令分别进行离线预览和只读查询。

```powershell
$client = "skills/projectwiki/scripts/projectwiki.py"
uv run python -X utf8 $client preview skills/projectwiki/references/backup.json
uv run python -X utf8 $client --site http://127.0.0.1:8001 search Backup --candidate joplin-backup --must monthly --preset developer
```

[客户端说明](skills/projectwiki/references/client.md)包含逐项选择、提交和查询回执的步骤。联网查询也会把所填检索词传给站点。仅分享允许公开的内容，令牌由本人在交互终端输入，勿贴到模型对话或命令行参数中。站点不可达时，仍可用已有资料做独立调研。

## 首版边界

- 站内搜索覆盖初始六款软件、可选案例和后续录入的资料。规则按关键词、别名、条件和用法判定，未知条件会显示缺口。站点不会自动抓取全网、下载软件或替用户实测。
- 站点分析由维护者整理，个人分析可署名发布。审核仅核对原始资料。资料条数不代表用户规模，能力文档也不能证明长期可靠性。
- 网站单次提交一条，客户端支持多条逐项确认。普通对象、软件和条件由后台维护。已支持按类型及版本登记原始资料的扩展字段。自定义类型用网页或 API 投稿，独立 Skill 支持普通资料和原有软件格式。开放注册、分级担保、跨站同步、模型聚类和插件市场留待后续。
- [开发说明](docs/development.md)列出了验证方式、代码边界和继续扩展时的约束。首次公网部署前需要单独完成配置、授权和运维审查。 发布前也请核对[产品图标来源与授权](docs/identities.md)。
