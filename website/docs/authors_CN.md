# 显式单作者资料库

[English](authors.md) | [简体中文](authors_CN.md) | [网站指南](../README_CN.md)

可选的 `authors` 表与 `papers` 表共存于已配置的元数据数据库中，初始化后默认为空。页面访问与所有 `GET` 请求**绝不**自动触发远端作者资料抓取；仅当用户显式发起单作者 `POST` 操作或管理员启用受控队列补齐时，才通过持久化队列按需采集，且绝不递归遍历合著者。完整字段规范、快照校验与队列部署细节见 [authors.md](authors.md)。

---

## 命令行与 MCP 工具

在独立 Python 3.12 环境中使用（CLI 与 stdio MCP 共享同一实现）：

```sh
siftra doctor --json
siftra author init --json
siftra author fetch AUTHOR_ID --output author.json --json
siftra author import author.json --json
siftra author update AUTHOR_ID --json
siftra author show AUTHOR_ID --json
```

- `fetch` 无需数据库凭据，可在允许访问源站的机器上执行，仅将脱敏 JSON 快照传回数据库主机后执行 `import`。
- `update` 在本机对单个 `AUTHOR_ID` 执行拉取与入库；`show` 为纯本地读取。
- `init` 仅校验论文库并创建独立的 `authors` 表（表注释保留兼容标识 `cirdc-author-schema:1`），不修改 `papers` 表或触发任何论文维护任务。
- 对应 MCP 工具：`author_init`、`author_fetch`、`author_import`、`author_update`、`author_show`（均不枚举作者 ID）。

---

## 表结构与脱敏边界

- 模板参考：[SQL 模板](author-schema.sql)、[字段清单 CSV](author-columns.csv)、[合成 JSON 示例](author-example.json)。
- 主键为 `(source, author_id)`（二进制排序字符串，非数值 ID），同名作者严格区分，ORCID 允许为空且不作为强行合并键。
- 仅白名单字段进入快照与数据库；不保存任何头像图片二进制、图片链接或图片列；简介清洗为纯文本；上游响应体、Cookie 与请求头绝不写入日志。
- `fetch_state` 明确区分 `complete`、`hidden`、`blocked`、`failed`（缺行表示未抓取）；字段级状态区分完整、源站确认空与未返回；失败刷新保留先前成功的资料与时间戳。

---

## 网站集成与回滚

- 读者页路径：`/authors/ieee/ID`；接口：`GET /api/author-profiles/ieee/ID`（只读）与 `POST /api/author-profiles/ieee/ID/ensure`（显式获取或刷新）。
- 论文列表中的作者姓名继续链接到精确作者 ID 论文检索；作者身份卡片可进入独立资料页，并将来源发文／被引统计与本地已索引论文数清晰区分。
- 网站回滚时直接切换 `current` 软链接并重启服务，保留 `authors` 表与快照即可，切勿在应用回滚时删表。
