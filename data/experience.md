# 第一人称使用反馈样本

[experience.json](experience.json) 于 2027-01-01 整理，包含 26 条 Hacker News 评论与 4 条 Joplin 论坛帖子，涉及 Aider、Joplin、Logseq、Syncthing 和 restic。30 个链接分别指向原评论或楼层，中文标题和正文为转述，未保存账号、头像或整段原文。

## 选取与标注

- 通过 [HN 搜索](https://hn.algolia.com/) 组合软件名称与使用年限、停止使用等英文关键词，筛选明确描述本人实际使用的内容，并按评论编号向 [HN 官方接口](https://github.com/HackerNews/API) 复查记录与开头文本。另读取 Joplin 论坛的[笔记迁移讨论](https://discourse.joplinapp.org/t/-/15390/1)及[误删和撤销讨论](https://discourse.joplinapp.org/t/-/5170/1)公开楼层数据。每项保留发帖日期，软件版本未明确时留空。
- 17 条描述持续使用，13 条提及具体问题，8 条提及已停用或曾停用，另有实际使用和回访标签。每条可有多个标签。例如[同步故障](https://news.ycombinator.com/item?id=27810997)只说明考虑弃用，[工作政策变化](https://news.ycombinator.com/item?id=39394339)则明确触发了弃用，不能把两者都归因于产品缺陷。
- 同帖回访可能来自同一人。反馈时间跨度较长，选择性检索会偏向表达强烈或明确说明时长的用户。记录数不等于用户数，个体报告不能证明故障因果、当前版本表现或真实留存率。请按链接和时间复核后使用。
