# 空库结构与表契约

[English](README.md) | [简体中文](README_CN.md) | [项目总览](../README_CN.md)

[schema.sql](schema.sql) 仅包含 `CREATE TABLE` 建表语句，不含任何数据行或部署配置。请在仓库外自行准备数据库与应用账户，使用数据库客户端导入 `schema.sql` 后，再执行 `db-init`。

`db-init` 会在运行时写入应用身份与迁移版本元数据，所有业务表保持为空。切勿从其他数据库复制 `siftra_identity` 的 UUID。

## 表结构清单

| 表名 | 用途 |
| --- | --- |
| `siftra_identity` | 应用标识、Schema 版本与自动生成的数据库 UUID（兼容既有旧库 `cirdc_identity` 表，无需立即迁移） |
| `schema_migrations` | 已应用的数据库迁移版本记录 |
| `venues` | 期刊与会议系列目录元数据 |
| `papers` | 论文编号、基础文献元数据与字段补全状态 |
| `paper_files` | 论文与 JSON 快照文件的映射及顺序 |
| `manifests` | 导入／导出内容摘要校验 |
| `sync_cursors` | 分片覆盖范围与断点续跑检查点 |
| `runs` | 持久化维护任务、统计计数、心跳与执行节点 |
| `tasks` | 待办／运行／完成／失败任务队列与重试记录 |
| `exports` | 共享暂存区与原子 JSON 发布确认记录 |

所有字段定义、主／唯一键、默认值与队列索引均定义于 [schema.sql](schema.sql)，并由校验器对照 [src/siftra/schema_contract.json](../src/siftra/schema_contract.json) 严格核验。[schema.sql](schema.sql) 须与 `src/siftra/schema_ddl.py` 保持一致；仓库不包含任何数据转储文件。
