# 冷启动项目清单

[starter.json](starter.json) 记录 2027-01-01 从 GitHub 公共 REST API 取得的 61 个仓库。AI 编程 15 个，桌面与浏览器自动化 16 个，笔记 14 个，文件同步与备份 16 个。包含应用、库、模型、集成工具和示例，适合按需求找候选或开发参考。

## 采集和核对

通过 [GitHub 仓库搜索](https://docs.github.com/en/rest/search/search#search-repositories) 查询以下六组关键词。各取排除归档和分叉后的 Star 降序前 50 条，从中按用途筛选，再用[单仓库接口](https://docs.github.com/en/rest/repos/repos#get-a-repository)补充已知项目。

- `coding agent`
- `computer use`
- `browser automation`
- `note taking`
- `file sync`
- `backup`

以 API 返回的 `full_name` 和 `html_url` 核对每个公开仓库，按链接忽略大小写去重。每条记录的 `url` 指向对应仓库。将 `name` 代入 `https://api.github.com/repos/{name}` 可复核当前元数据。仓库迁移、更新和删除均可能改变查询结果。

## 如何解读

- `summary` 是依据仓库介绍整理的中文用途摘要，未安装或实测。主题和用途标签由编者归纳，API 有 `language` 时附上仓库主语言，不能据此判断可调用的 SDK。
- `updated_at` 取 GitHub 仓库更新时间的 UTC 日期，不能推断发版日期或用户反馈的新鲜度。
- 按热门仓库找样本会低估小众项目。Star 不参与质量评判。示例代码也可能只有部分能力，如 MiniSkydive 的全双工目标仍需独立证据验证。
- `records` 留空。仓库介绍不计入用户反馈，清单也不代表已通过审核。
