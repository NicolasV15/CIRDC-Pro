# CNKI 硕博论文元数据维护指南

[English](CNKI.md) | [简体中文](CNKI_CN.md) | [项目总览](../README_CN.md)

独立的 `siftra.cnki` 模块用于管理博士（`CDFD`）、硕士（`CMFD`）及未指定学位（`CDMD`）的论文元数据（同时预留 `CJFD`、`CPFD` 数据库代码）。MySQL 与本地 SQLite FTS5 共享同一套规范化、别名与摘要质量评估引擎，且与 IEEE、arXiv 及网站写边界完全隔离。完整 CLI 参数与底层契约见 [CNKI.md](CNKI.md)。

---

## 访问与数据来源边界

- 本引擎**绝不绕过**验证码（CAPTCHA）或任何反自动化限制。
- `probe` 为显式网络探测命令；所有入库命令均读取用户已合法导出的文献文件，不执行自动爬取，也不虚构元数据。
- 支持导出格式：**RefWorks 文本**、**EndNote**、**NoteFirst XML**、**RIS**、**CSV/TSV**、**Excel** 与 **JSONL**（XML 解析禁用外部实体与外网访问）。

---

## 私有配置与初始化

将私有配置保存在 Git 之外，指定 `raw_root`、`state_dir`、`index_path` 与稳定的 `database_id`（本地状态与 SQLite 须位于本机存储）。MySQL 使用独立的 CNKI 专用数据库与绑定身份，不兼容的既有库会被直接拒绝而非静默迁移：

```sh
python -m siftra.cnki.provision --config private/cnki-owner.json --database dedicated_cnki --output private/cnki-provision.sql
sh tools/cnki --config private/cnki.json initialize
sh tools/cnki --config private/cnki.json db-check
sh tools/cnki --config private/cnki.json doctor
```

---

## 分片规划、覆盖台账与路由入库

分片 ID 格式为 `{db_code}/{scope_type}/{scope_key}/{year}`，其中 `scope_type` 支持 `CLC`（中图分类号）、`UNIT`（培养单位）、`TOPIC`（主题）与 `ADHOC`（临时）。

```sh
# 规划单个分片并登记批次
sh tools/cnki --config private/cnki.json shard-plan --db-code CDFD --scope-type CLC --scope-key TN4 --year 2026 --expected-total 1240
sh tools/cnki --config private/cnki.json stage-batch exports/batch_1_500.txt --shard CDFD/CLC/TN4/2026 --items 1-500 --expected-total 1240
sh tools/cnki --config private/cnki.json shard-status

# 预置集成电路核心分片（552 个分片）或微电子单位预设，并自动路由导出文件
sh tools/cnki --config private/cnki.json seed-shards --preset ic-core --sync
sh tools/cnki --config private/cnki.json ingest-export exports/CDFD_TN43_2025_0001-0002_of_0005.jsonl
sh tools/cnki --config private/cnki.json ingest-export exports/CNKI-drop.xml --local
```

### 核心保障机制

- **严格覆盖台账**：`catalogInfo/shards.json` 与 `articleInfo/{db_code}/{scope_type}/{scope_key}/{year}.json` 精确记录声明总数、已覆盖条／页区间与 `missing_item_ranges` / `missing_page_ranges`，区分 `pending`、`partial`、`complete`、`source_no_data` 与 `split`（超 6000 条需拆分为子分片）。
- **原子落盘与原始证据留存**：所有批次原始字节留存于 `metadata/.evidence/batches/`，写入前先暂存并校验 SHA-256、在 `.backups/` 保留旧版后 `os.replace` 原子替换。
- **四级身份去重与学科分类体系**：支持多级规范化标识去重、冲突保留、摘要截断质量标记，以及面向集成电路／微电子领域的分层与七赛道分类标签（Track A/B）。
- **只读多节点状态看板**：管理台内置 CNKI 收件箱、分片台账与只读多节点协调器状态告警，不把任何私有节点配置带入公开仓库。
