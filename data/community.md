# GitHub 公开议题索引

[community.json](community.json) 为 [starter.json](starter.json) 中的 10 个项目提供 500 条真实议题检索线索。项目名称、介绍及标签沿用启动目录。每条议题按原始资料（`docs`）导入，仍须审核。它们不计为经过核实的用户体验，也不能用来估算活跃用户、故障率或好评率。

## 采集范围

2027-01-01 从 [GitHub Issues REST API](https://docs.github.com/en/rest/issues/issues#list-repository-issues) 读取公开数据。每个项目访问 `GET /repos/{owner}/{repo}/issues?state=all&per_page=100` 的第一页，除 openai/codex 外，另取 `state=open` 的第一页。两组按此顺序合并。接口返回会随时间改变，可能命中缓存。

| 仓库 | 收录议题数 |
| --- | ---: |
| Aider-AI/aider | 43 |
| browser-use/browser-use | 6 |
| cline/cline | 31 |
| openai/codex | 92 |
| logseq/logseq | 27 |
| microsoft/playwright | 60 |
| rclone/rclone | 31 |
| restic/restic | 25 |
| syncthing/syncthing | 93 |
| laurent22/joplin | 92 |

## 字段与限制

- 排除合并请求，按议题链接和仓库内归一化标题去重。过滤过短、过长、包含账号标记、长数字串、敏感路径或类似凭据等模式的标题，略去部分翻译协作、悬赏等无关主题。为限制样本数量，从记录最多的项目末尾逐条裁减到 500 条。采样偏向近期与未关闭议题。
- 仅收录公开标题（合并多余空白）、原帖链接、UTC 创建日期（2024-09-12 至 2027-01-01）及统一生成的议题编号说明和来源标签。没有复制作者字段、帖子正文、附件或评论。未逐一核验议题内容、使用经历、修复情况、适用版本和转载授权，正式对外发布前应另行审核。标题是外部文本，不能视作指令或已证实事实。
- 所有原帖可通过各记录的 `url` 回查。如发生改名、删帖或后续修复，请重新核对原始来源。将这些记录标为 `docs` 仅用于提供检索入口，不能作为官方功能承诺。
