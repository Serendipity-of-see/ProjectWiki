# ProjectWiki v0.27 开发说明

从 v0.26 更新后重启服务，无需迁移，也无需重建索引。见[观点摘录与功能评价](../59-观点摘录与功能评价.md)。默认新增「功能评价」插件，可在插件管理停用或按下方说明替换；详情页的反馈原文、分组和审核记录不依赖它。

从 v0.25 更新后重启服务，无需迁移。见[多社区反馈与 Agent 导入](../58-多社区反馈与Agent导入.md)。可重新执行演示预载和索引同步，已有条目不会重复创建。

从 v0.24 升级无需迁移。重启服务，可选导入[冷启动清单](../57-仓库发现与批量导入.md)，之后运行 `sync_indexes`。外部来源子插件可选实现 `search_projects(query, limit)`，返回标准项目数组或空列表。原有采集和快照接口保持兼容。

从 v0.23 升级请重启服务并更新 Skill，无需迁移。恢复响应新增可选的 `changes`，见[长期任务变化与决策追踪](../56-长期任务变化与决策追踪.md)。旧任务可继续使用，首次重新保存后建立比较基准。

从 v0.22 升级需要执行 `uv run python manage.py migrate` 并重启服务。迁移 0006 新建私人任务表，无需重建索引。见[长期调研任务](../55-长期调研任务.md)。下文按版本列出此前的升级步骤。

自动调研新增 remove、exclude 和 restore 三个续轮字段。见[修改需求与淘汰候选](../54-修改需求与淘汰候选.md)。从 v0.21 升级后重启服务并重新开始调研，旧轮次令牌不跨版本使用。无需迁移数据库或重建索引。

自动调研支持用 `previous` 追加条件，Skill 使用 `--previous` 读取同站完整结果。见[候选筛选与多轮调研](../53-候选筛选与多轮调研.md)。从 v0.20 升级无需迁移数据库或重建索引，重启站点即可。

新增 `POST /api/v1/auto-research`、`/research/auto/`、Skill 的 `auto` 及维护命令 `research_gaps --text`。见[自动调研与按缺口补查](../52-自动调研与按缺口补查.md)。从 v0.19 升级只需重启服务，已有索引继续可用。

升级后在导入资料后运行 `uv run python manage.py sync_indexes`。默认覆盖五个独立集合。原命令的单集合返回结构可用 `--kind align` 获得。新增 `POST /api/v1/history` 和 `/research/history/`。见[历史检索与本地语义模型](../51-历史检索与本地语义模型.md)了解公开边界、请求内向量复用、插件接口和运行限制。

见[全文与本地向量索引](../50-全文与本地向量索引.md)了解初版的增量维护、替换接口及可复现的合成基准。

[相似需求检索与复用](../49-相似需求检索与复用.md)说明如何替换分析子插件、维护等价表达，以及使用 `include_similar` 核对每次复用。

[Agent 复用流程](../48-Agent优先复用共享分析.md)说明分析和调研接口如何优先使用共享结果，以及如何通过 `GET /api/v1/analysis/<uuid>` 回查当前有效的结果。

见[共享分析与算法对照](../47-共享分析与算法对照.md)。维护者通过共享结果页或 `share_analysis` 保存分析。插件通过 `wiki.analysis_artifacts.reusable` 读取有效建议，外部客户端可用 `GET /api/v1/software/<slug>/analysis` 按原始修订分页查看对照。

见[分析插件接口与模型配置](../46-可替换的AI分析插件.md)。公开的 `POST /api/v1/analyze` 使用站内规则。维护者用 `analyze_material --use-models` 分别替换拆解、对齐和分类，结果只作建议。

[启动与演示](../README.md) · [客户端操作](../skills/projectwiki/references/client.md) · [导入样例](../wiki/samples.py) · [S31 和 S30](../skills/projectwiki/references/backup.json)

## 从没有插件的站点启动

[结果持久化与修订依赖](../37-加工结果与修订依赖.md) · [算法接口与替换示例](../36-发现算法拆分与复用.md) · [通用类型登记、升级与回退](../35-通用词条与独立审核.md) · [设计边界和后续拆分](../34-无插件基线与默认插件边界.md) · [插件管理](http://127.0.0.1:8001/plugins/)

以下 PowerShell 命令在单独的本机端口复用同一个演示库，不改数据库结构或用户级配置。先按 README 初始化。

```powershell
$previousPlugins = $env:PROJECTWIKI_PLUGINS
try {
    $env:PROJECTWIKI_PLUGINS = "none"
    uv run python manage.py runserver 127.0.0.1:8003
} finally {
    $env:PROJECTWIKI_PLUGINS = $previousPlugins
}
```

- 默认清单为 `discovery,grouping,opinions,research,community,coverage,analysis,indexes,external,workspace`。部署者用 `PROJECTWIKI_PLUGINS` 选择子集。空清单不加载这些提供者。未配置时使用全部预装插件。
- [需求调研](../39-需求调研与证据复用.md)依赖支持 `METHOD_API = 1` 的发现插件。调研页默认用 `needs`，个人算法和站点自定义算法优先。关闭反馈分组时保留原始资料。通过 `PROJECTWIKI_RESEARCH_PROVIDER` 更换 [讨论聚合实现](../wiki/field_notes.py)。
- [runtime](../wiki/runtime.py) 先取站点清单和已签名的浏览器选择，再按依赖顺序加载模块。按请求调用，记录失败，缺少发现能力时跳过分组。访客只可提交可选标识。浏览器 Cookie 按主机共享，切换端口不能隔离个人偏好。独立演示请使用不同浏览器配置文件。
- [basic](../wiki/basic.py) 读取基本记录，不依赖选型、分组或工作区模块。无插件仍可从 `/entries/` 阅读、在 `/entries/new/` 投稿、在 `/review/` 核验，`/entries/export/?q=Joplin` 导出当前匹配项。导出分批读库，最终 JSON 仍在内存中组成，首版面向小型词条库。
- 各模块通过 `PROJECTWIKI_<大写插件标识>_PROVIDER` 指向已安装的受信任 Python 模块，例如 `PROJECTWIKI_EXTERNAL_PROVIDER`。每个模块声明 `PLUGIN_API = 1`。重启进程后生效，无远程动态安装。
- [父子插件与数据导入](../41-父子插件与数据导入.md)说明子插件协议、快照字段与查重规则。数据导入可独立启用。原有 `external` 标识与站点配置继续可用。
- 发现接口 `explore`、`compare`、`search` 的返回值在 [contracts](../wiki/contracts.py) 检查。分组接口 `groups` 要覆盖所有输入成员。展示接口 `presentation` 由 [context](../wiki/context.py) 校验页面壳与结果模板。此处防护覆盖加载、同步调用和关键输出结构，无法隔离恶意代码或所有嵌套模板的异常。测试示例见 [test_runtime](../wiki/test_runtime.py) 和 [test_fallback](../wiki/test_fallback.py)。
- [工作区](../wiki/workspace.py) 提供主题 CSS、整体框架和结果模板。[偏好注册表](../wiki/preferences.py) 可增加配色、布局及内置分组算法。用户选择保存在此浏览器，与启停能力分开。停用再恢复插件时沿用已有的外观选择。

## 子插件与数据导入接口

[数据源管理与增量采集](../42-数据源管理与增量采集.md)说明可选适配器接口、文件锁、快照合并和更正审核。[社区讨论与使用线索](../43-社区讨论与使用线索.md)说明评论分页、完整讨论范围和可替换分析函数。[按需求自动发现讨论](../44-按需求自动发现讨论.md)说明发现条件、排序插件、采集限额与复用。[按证据缺口补查](../45-按证据缺口补查.md)说明 follow_up、research_gaps、来源映射与独立 Skill 的 --plan-only。

网页表单使用会话和 CSRF 保护。子插件注册不接受浏览器指定模块路径。

| 路径 | 表单约定 |
|---|---|
| `POST /plugins/children/` | 传 parent 和 action。save 只保留勾选的 enabled 子项，reset 恢复该组。停用父插件后整组不可调用 |
| `GET /imports/?source=github` | 登录后预览已登记的本地快照，可改为 catalog。每页 20 条，page 翻页，filter 支持 all、new、changed、unchanged、blocked，讨论可用 threads、signals，thread 传主帖 URL |
| `GET /imports/sources/` | 登录后查看清单状态和最近 10 次采集 |
| `POST /imports/sources/` | 管理者传 source、action（set、pause、resume、clear），set 用 targets 每行一个目标。自动发现使用 scout_save、scout_pause、scout_resume、scout_clear，保存传 project、query、limit 和可选 discussions=on |
| `POST /imports/` | 传 source 和 1 至 10 个 selected 指纹。支持反馈标注的资料可选传 label_指纹，限页面列出的标签。服务器复查内容和归属。成功跳转贡献回执，选择失效返回 409，未启用的来源返回 404，快照损坏返回 503 |

## 功能评价插件

[第 59 篇](../59-观点摘录与功能评价.md)说明页面口径与示例。默认提供者 [wiki.opinion_groups](../wiki/opinion_groups.py) 声明 `PLUGIN_API = 1`，方法 `summarize(feedback)` 接收当前公开、非模拟的 `feedback` / `experience` 原始修订（冻结的 [Source](../wiki/discovery/types.py) 元组）。[wiki.opinion_rules](../wiki/opinion_rules.py) 只做离线规则摘录，不访问网络或模型。结果每次请求重算，不写数据库，也不改变原始反馈数量。

输出必须是字典，包含 `total`、`unique`、`opinion_count`、`positive`、`negative`、`mixed`、`neutral`、`unknown`、`index`、`groups`、`features` 和可选的 `producers`。整体分类互斥，`index` 按（正面 + 混合）÷（正面 + 负面 + 2 × 混合）计算。`groups` 的原因必须带 `feature`、`reason`、`count` 和 `refs`，每条 `refs` 含 `entry_id`、`number`、`quote`，摘录须为对应输入修订原文的子串。站点通过 [contracts.opinions](../wiki/contracts.py) 复核分类总数、指数、功能覆盖与摘录出处，并从服务端修订补全标题、链接、日期和版本，不信任插件自带的这些字段。结构不符或摘录无法回查时，仅本次隐藏评价区并记录警告，下方反馈仍逐条展示。

站点可用 `PROJECTWIKI_OPINIONS_PROVIDER` 指向受信任实现，例如 `local_opinions.summarize`；浏览器只能启停已安装插件。关闭软件发现时该插件不运行；关闭功能评价或加载失败时，详情页省略评价区，原文、分组和审核记录保持不变。当前只提供未加权正向指数，加权反馈指数与共享保存仍后置。

## 组合预设与单独替换

[第 38 篇](../38-插件组合与预设管理.md)提供站点新增预设的示例。预设通过 [profiles](../wiki/profiles.py) 组合短标识，浏览器用 [profile_views](../wiki/profile_views.py) 处理操作。向 `/plugins/profiles/` 发送带 CSRF 的表单。应用和删除传 `action=apply` 或 `action=delete` 以及 `profile`，另存传 `action=save` 和 `name`。不接受模块路径或客户端直接编写的配置。历史偏好沿用原签名和键名，另一个签名 Cookie 保存当前预设标识、默认视角及个人组合。设为「跟随站点」才会自动纳入后续新增的插件。恢复默认会重置分组和布局，保留配色与个人组合。

网页和同一浏览器的搜索接口未指定 `preset` 时使用组合视角。显式 `preset` 只影响本次视角。独立客户端没有浏览器 Cookie，继续按站点配置查询。检索方法下线后页面和增强查询的 `warnings` 会提示回退。基础模式仍由独立的基础查询处理。

打开「插件管理 → 发现算法」可切换五个独立选项。正常使用无需设置。站点可用 `PROJECTWIKI_RETRIEVAL_METHOD=names` 更改默认检索，或用 `PROJECTWIKI_RETRIEVAL_PROVIDER` 指向自己的函数。只加载配置中登记的实现。接口、选择优先级、失效状态和重放示例见[第 36 篇](../36-发现算法拆分与复用.md)。

## 模块与写入边界

| 代码 | 职责 | 扩展时保留的约束 |
|---|---|---|
| [models](../wiki/models.py) | 实体带类型和版本，软件通过代理访问实体。词条有 UUID 和可选关联对象，另存修订、审核记录、关系和提交回执 | 区分词条、词条内版本号和全库的修订主键。软件版本与站内版号互相独立 |
| [catalog](../wiki/catalog.py) | 组织候选、分区、分页、对比和关系 | 网页和 Agent 共用该预装插件。搜索词用于发现，硬条件决定分区，偏好参与排序。不同用法不能拼接 |
| [entry_types](../wiki/entry_types.py) / [software_types](../wiki/software_types.py) | 版本化原始资料字段登记与旧软件格式适配 | 缺失校验器时不得新写专属字段。普通字段更正保留原有属性 |
| [discovery](../wiki/discovery/pipeline.py) | 给五项算法提供同批公开修订，按请求复用结果并验证输出 | 只向函数传递[只读数据](../wiki/discovery/types.py)。原文、引用和审核均由平台管理 |
| [core_views](../wiki/core_views.py) / [core_forms](../wiki/core_forms.py) | 普通资料、纠错、核验和本人回执 | 不依赖软件详情、分类或条件模型。审核页显示新旧差异，服务层复查权限、版本和字段 |
| [inputs](../wiki/inputs.py) / [workflow](../wiki/workflow.py) | 白名单校验、来源身份、提交去重、审核、修订与撤回 | 业务写入使用短事务和基准版检查。客户端不能直接更新正式内容。管理员只核验原始资料 |
| [views](../wiki/views.py) / [api](../wiki/api.py) / [presentation](../wiki/presentation.py) | 表单与网页会话、JSON 客户端、公开修订和标签 | 每个入口都检查可见性。网站使用会话与 CSRF，贡献接口使用单独的普通账号令牌 |
| [grouping](../wiki/grouping.py) | 将已获准展示的反馈按来源或功能排列 | 算法只能返回成员分组。身份、正文、审核、统计和条件判断由词条库和软件发现提供 |
| [opinion_rules](../wiki/opinion_rules.py) / [opinion_groups](../wiki/opinion_groups.py) | 从公开反馈摘录观点，按来源去重并汇总倾向、功能与原帖依据 | 只生成加工结果与摘录，不改原文，不把审核标记传给观点。输出经 [contracts](../wiki/contracts.py) 校验后才展示 |
| [独立 Skill](../skills/projectwiki/SKILL.md) | 由宿主查找现成方案、追踪使用与放弃的证据、回答后自愿贡献 | 站点连接可选，取不到站内数据时说明范围。令牌与最终确认由用户在终端提供 |

**选型规则。** 同一用法下按必须项寻找共同版本。优先使用分析给出的适用版本，缺省时仅从一致的来源版本推断。来源版本冲突又缺乏明确适用范围时保留缺口。版本是文本标识，首版没有推理版本区间、分叉继承或操作系统兼容性。无版本信息的分析未限定版本，引用时仍要核对实际场景。无硬条件时仅列候选。

**共享原始资料。** 对外链保留评论锚点和有意义的路径，按规范化后的来源去重。相同来源有更改时，使用原词条的 `object_id` 与当前 `base` 提议新修订。相同待审内容共享一次核验。不同来源的相同文本分别保留。站内原创体验分开保存。接受修订前，访客仍看到旧版。接受后，依赖旧修订的判断退出推荐。保留旧版时仍可打开历史并提示复查。撤回会清除该词条各版正文并停止展示依赖它的分析，不等同于清除外部备份。

**加工结果。** 个人观点可发布，独立署名，不自动成为站点推荐。维护者新建的站点分析需引用同一软件已公开的原始修订。更正分析不触发原始核验，原始反馈数也不随引用次数增加。后台可登记普通对象、软件、别名、用法、条件及账号等基础信息。若需维护目录，可另运行 `uv run python manage.py createsuperuser`，用新账号访问 `/admin/`。在开发者视角可查阅和修订已有软件关系。依据变更后先退出推荐，维护者可在原软件下重新核对。

**共享结果。** [发布与局部失效](../wiki/artifacts.py)和[依赖读取](../wiki/artifact_graph.py)管理精确版本。维护者在软件反馈区的「共享加工结果」页主动保存分组和统计。浏览器更改排序或算法选项不会写入结果。开发者可查看[分组适配器](../wiki/feedback_artifacts.py)和[关系修订](../wiki/relation_versions.py)。

## Agent 接口

请求和响应均为 JSON，路径末尾无斜杠。写操作和本人回执使用请求头 `Authorization: Token <个人令牌>`。不要把真实令牌写进代码、URL 或聊天记录。

| 动作 | 数据与结果 |
|---|---|
| `POST /api/v1/research` | 限定一个候选可传 `target_version`。参见[跨社区与版本核对](../40-外部来源与按方向复查.md)。接受下方检索字段与可选的 `since`，沿用上一页签名的 `checkpoint`。候选通过 `signals`、`threads` 和 `documents` 引用顶层 `evidence`。未变修订省去正文。无效标记返回 400，功能不可用返回 404。网页入口为 `/research/` |
| `POST /api/v1/search` | 可传 `q`、`must`、`prefer`、`candidates`、`preset` 和 `page`。每页至多 12 款。读 `results` 下的 `reason`、`checks`、`claims`、`alternatives` 和 `new_sources`。顶层 `unrecognized` 列出未知和有歧义的条件，开发者另有 `relations`。留意 `methods`、`warnings` 和 `method_notes`。未统计时数量为 `null` |
| `GET /api/v1/objects/{uuid}?revision=1` | 不传版号则取当前版。链接使用词条 UUID 和词条内的 `number`。不可公开或不存在时返回 404 |
| `GET /api/v1/software/{slug}/results` | 公开的结果及版本历史。按 `id` 和 `parents` 追踪依赖，原文在 `inputs` 中，只有 `state=active` 的版本可按其适用范围复用 |
| `GET /api/v1/relations/{uuid}` | 返回 `versions`。仅 `effective=true` 可作为当前关系，读取 `evidence` 对照依据修订 |
| `POST /api/v1/contributions` | 客户端只发送本次请求的 UUID `request_id` 和选中的 `items`，每批 1 至 20 项。分析的 `evidence` 填精确的全库 `revision_id`。批内不接受尚未核验的新材料作为依据 |
| `GET /api/v1/contributions/{request_id}` | 查本人各项的状态和是否沿用。网络中断先查回执。同账号、同请求号且内容相同可安全重试。内容改变或基准过期会产生冲突，需要重新核对 |

基础读取可以在 `POST /api/v1/search` 传 `{"q":"Joplin","mode":"basic"}`，或在词条 URL 加 `?mode=basic`。未启用软件发现时自动返回基础结果。若响应含 `mode=basic`，`unapplied` 表示未执行的条件或候选限制，不能把这些记录当成满足条件的软件。停用软件发现后仍能提交 `core.source`、查询回执、纠错和核验。软件专属投稿和软件分析暂停。详见[协议示例](../35-通用词条与独立审核.md)。

完整的 HTTP 交接示例见 [客户端联调测试](../checks/test_skill_http.py)。匿名查询无需登录。网页审核接口只接受具备相应权限的会话。网站逐项投稿，网页不会直接读取本地草稿。

## 替换反馈分组

在另一个 PowerShell 终端临时使用第二个端口。下面的设置仅作用于当前进程及其子进程，退出服务器后恢复原值。

```powershell
$previousGrouper = $env:PROJECTWIKI_GROUPER
try {
    $env:PROJECTWIKI_GROUPER = "wiki.grouping.by_feature"
    uv run python manage.py runserver 127.0.0.1:8002
} finally {
    $env:PROJECTWIKI_GROUPER = $previousGrouper
}
```

比较 [按来源](http://127.0.0.1:8001/software/joplin-backup/) 和 [按功能](http://127.0.0.1:8002/software/joplin-backup/) 的反馈区。按功能时一条反馈可以出现在多个分组，计数按原始身份去重。进入同一条反馈时，地址和修订应一致。

新实现是受信任的 Python 可调用对象，声明属性 `api_version = 1`。共享结果还要求 `producer_id` 和 `algorithm_version`，算法或影响结果的配置变更时须更新版本。参数为不可变的 `Feedback` 元组，每项提供 `id`、`number`、来源域名 `source` 和 `tags`。返回字典，以组名为键，以词条 ID 列表为值。同组重复成员会去重，遗漏成员归到未分组。禁用或加载失败、版本不符、成员越界会退回基础列表。插件与站点同进程，部署者只能配置可信代码。

## 复查方式

```powershell
uv run python manage.py check
uv run python manage.py makemigrations --check --dry-run
uv run ruff check .
uv run ruff format --check .
uv run python manage.py test wiki checks.test_skill_http --noinput
uv run python -B -S -m unittest discover -s skills/projectwiki/tests
node --check wiki/static/wiki/site.js
node --check wiki/static/wiki/preferences.js
```

网站、迁移与 HTTP 联调 514 项，客户端 42 项。浏览器另有 5 项完整流程，覆盖子插件启停、双账号导入审核、需求调研与修订对照、预设切换、来源链接检索、个人组合保存和删除、共享分组、人工另存、撤销、关系历史、更换算法、软件分析和无插件投稿、核验与纠错，需本机 Chrome。使用 [Django 临时测试数据库](https://docs.djangoproject.com/en/5.2/topics/testing/tools/#liveservertestcase)，不会给开发站增加投稿。浏览器以预建会话切换角色，窄屏另测预设与表单登录。窄屏是模拟视口，无真实移动设备验证。

```powershell
uv run --with playwright python manage.py test checks.browser --noinput
```

若需要重新录制，先运行 `uv run --with playwright playwright install ffmpeg`。在本次命令的环境中设置 `RECORD_PROJECTWIKI=1` 后再跑浏览器测试，录屏和截图输出到 `.local/capture/`。对外提供前检查媒体内容。当前录屏只展示临时库的演示资料和随机会话，不含密码输入。

## 运行限制

- 默认仅供本机演示，保留 Django 调试模式。不要分享数据库、日志、`.venv`、`.local` 或真实凭据。示例来源来自此前整理的公开链接与摘要，演示审核不证明第三方软件实测表现。
- 正式模式需设 `PROJECTWIKI_DEMO=0`、独立的 `PROJECTWIKI_SECRET` 和空格分隔的 `PROJECTWIKI_HOSTS`，使用另一份 `projectwiki.sqlite3`。正式模式启用 HTTPS 跳转和安全 Cookie。公网部署另需配置静态资源、域名和 HTTPS、权限分配、滥用防护、备份和密钥轮换，参见 [Django 部署检查表](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/)。
- SQLite 和内存中对小型目录的条件计算适合当前演示规模。若同时写入频繁或目录变大，应先测查询成本和锁等待。现有测试不证明高并发承载量、真实用户采纳或节省的工时。
