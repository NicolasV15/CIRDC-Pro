# Siftra

[English](README.md) | [简体中文](README_CN.md)

**Siftra**（原名 CIRDC-Pro）是一个现代化的自托管多源科研文献平台，将 **IEEE Xplore**、**arXiv** 与 **CNKI 硕博论文** 元数据整合在同一套检索、阅读、引用与 **AI Agent（MCP + Skill）** 工作空间中；底层配套持久化元数据管理与搜索索引引擎，全部在单个 Git 仓库内统一演进。

> **1 版本过渡兼容说明**：既有 MySQL `cirdc_identity` 表无需迁移。旧 `CIRDC_*` 环境变量、`cirdc.*` 插件入口组与 `/api/agent/v1/skills/cirdc-research/*` 路由保留 1 个版本的静默兼容回退。

> **合规与版权声明**：本公开仓库仅提供自托管文献索引、阅读器、引用导出与 AI MCP 软件框架，**不包含任何第三方网站爬虫、受版权保护的论文全文或商用数据集**。上游元数据采集器与阅读资源适配器均通过显式 Python 插件协议（`siftra.metadata_providers`、`siftra.author_providers`、`siftra.web_resources`）与公开源码解耦。使用者须自行确保接入的任何数据源符合其服务条款（ToS）、版权许可与机构授权范围。

---

## 界面预览

<table>
  <tr>
    <td colspan="2" align="center">
      <img src="website/docs/assets/screenshot-search_cn.png" alt="Siftra 多源统一检索界面" width="100%"/>
      <br/>
      <sub><strong>多源统一检索</strong> — 同框检索 IEEE、arXiv 与 CNKI 硕博论文，支持预设刊会分级筛选、等价拼写扩展与批量引用／文献打包。</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="website/docs/assets/screenshot-reader_cn.png" alt="论文详情与阅读资源状态" width="100%"/>
      <br/>
      <sub><strong>论文详情与多路径阅读资源</strong> — KaTeX 数学公式渲染、版本切换、HTML／原件／TeX 缓存状态与增强阅读器。</sub>
    </td>
    <td width="50%" align="center">
      <img src="website/docs/assets/screenshot-ai_cn.png" alt="AI 接入与 Skill 安装引导" width="100%"/>
      <br/>
      <sub><strong>原生 AI 接入（<code>/developers/ai</code>）</strong> — 一键复制 <code>siftra-research</code> Skill 绑定或本机部署提示词，同时提供站点托管的 Streamable HTTP MCP。</sub>
    </td>
  </tr>
</table>

---

## 核心能力

| 模块 | 能力亮点 |
| --- | --- |
| **多源统一检索** | 同时或分库检索 **IEEE**、**arXiv** 与 **CNKI 硕博论文**；支持 DOI、论文编号、arXiv ID 与学位论文标识精确直达；内置精选刊会系列、arXiv 学科分类导览、CNKI 中图分类号／学位／培养单位筛选、正文段落检索（`field=body`）及可选的 IEEE 结果降权分层。 |
| **跨源互链与文献详情** | 保留顺序的作者身份链接、分类关键词、完整摘要、**IEEE ↔ arXiv 跨源版本互链**、参考文献、论文被引、专利被引（跳转 Google Patents）与馆内被引面板。 |
| **现代化阅读体验** | 桌面端与移动端自适应布局、中英文界面、六套外观主题与跟随系统、KaTeX 公式渲染、章节目录导航、矢量文档阅读，以及升级版插图查看器（缩放、旋转、深浅背景切换与格式化下载）。 |
| **账户、收藏与引用导出** | 自助注册与登录、跨设备阅读偏好同步、个人收藏夹、单篇或批量引用导出（**BibTeX**、**IEEE**、**GB/T 7714**）及经可用性校验的收藏文献批量 ZIP 打包。 |
| **原生 AI Agent 与 MCP 层** | 公开 `/api/agent/v1` OpenAPI 接口、与读者端同进程托管的 **Streamable HTTP MCP**（`/api/agent/v1/mcp`，零本地适配器）、在线 **`siftra-research` Skill（v1.6.0）**、持久化按需补齐回执与版本锁定的 Markdown／插图／原件读取。 |
| **可选阅读资源插件协议** | 通过显式启用的 `siftra.web_resources` 插件接口接入缓存正文、插图资产、本地文献原件与按需补齐（`POST ensure`），与公开元数据代码库清晰解耦。 |
| **元数据维护与索引引擎** | 支持断点续跑的 IEEE 目录／元数据／摘要补全 CLI 与 stdio MCP（`src/siftra/`）、基于导出文件的 CNKI 硕博分片入库引擎（`siftra.cnki`）、MySQL/MariaDB 严格表结构校验、原子 JSON 快照，以及基于 WAL 与提交代次的 SQLite FTS5 搜索索引。 |
| **本机回环管理工作台** | 读者端与管理端路由和会话完全隔离，管理端仅监听 `127.0.0.1`，提供账户审计、任务与索引监控、日志与预检、CNKI 收件箱与分片台账、只读多节点协调器看板及可选资源插件配置。 |

> 作者资料库为可选能力，仅在显式触发单个作者操作时获取；日常浏览作者身份不会触发远端抓取。文献正文与文件资源插件与公开源码仓保持解耦。

---

## 系统整体架构

<p align="center">
  <img src="website/docs/assets/architecture_cn.svg" alt="Siftra 系统整体架构" width="100%"/>
</p>

MySQL/MariaDB 保存权威元数据、持久化任务与绑定 UUID 的表结构身份；JSON 快照保留兼容的 `publicationInfo/` 与 `articleInfo/` 目录结构。网站通过独立的增量索引器将可检索元数据及可选正文段落投影至本地 SQLite FTS5（采用 WAL 模式与提交代次原子切换），论文详情页则直接读取权威元数据。

### 仓库目录职责

| 路径 | 职责 |
| --- | --- |
| [src/siftra/](src/siftra/) | 长期维护的 Python 元数据引擎（IEEE + CNKI）、CLI 与 stdio MCP |
| [website/src/siftra/web/](website/src/siftra/web/) | Starlette/Uvicorn 网站 API、认证与账户、FTS5 索引器与站点托管 MCP |
| [website/web/](website/web/) | React + TypeScript + Vite 前端（KaTeX 公式、插图查看器、响应式界面） |
| [database/](database/) | 空库建表语句（[schema.sql](database/schema.sql)）与表结构说明 |
| [tools/](tools/) | 统一命令行入口：`setup.sh`、`siftra`、`cnki`、`web`、`install-skill`、`check_release.py` |
| [docs/](docs/) 与 [website/docs/](website/docs/) | 中英文用户指南与技术参考文档 |
| [tests/](tests/) / [website/tests/](website/tests/) / [website/web/tests/](website/web/tests/) | 元数据后端、网站 API 与前端行为测试集 |

> **Python 环境隔离**：根目录维护包与网站包分发名与导入名均为 `siftra`，必须分环境安装：元数据维护使用 `.venv`，网站开发使用 `website/.venv-dev`。

---

## 科研阅读与 AI 智能体双轨工作流

<p align="center">
  <img src="website/docs/assets/workflow_cn.svg" alt="Siftra 科研阅读与 AI 智能体双轨工作流" width="100%"/>
</p>

---

## AI Agent 与研究 Skill 接入

仓库内置 **`siftra-research`** Skill（`website/.agents/skills/siftra-research/`），支持跨 IEEE、arXiv、CNKI 检索文献、按版本锁定分页读取正文 Markdown、获取插图与原始文献，以及续查按需补齐任务。

### 从源码安装本地原生 Skill

在 AI 工具发现技能的电脑上执行（需 Python 3.10+）：

```sh
sh tools/install-skill --agent codex
sh tools/install-skill --agent claude-code
# 或一次同时链接到 Codex 与 Claude Code：
sh tools/install-skill --agent all
```

- 自动创建指向仓库源码的软链接（`~/.agents/skills/siftra-research` 与 `~/.claude/skills/siftra-research`）。
- 首次终端安装会引导选择目标站点（默认 `http://127.0.0.1:18088`），校验研究 API 后保存至 `~/.config/siftra/research.json`。
- 远程站点或脚本安装：`sh tools/install-skill --agent all --base-url https://papers.example.org`
- 更换站点：`sh tools/install-skill --configure` · 离线安装：附加 `--skip-check` · 卸载链接：附加 `--uninstall`。
- 安装后在 Codex 新会话中使用 `$siftra-research`；在 Claude Code 中运行 `/reload-skills` 后使用 `/siftra-research`。

### 站点托管 MCP 与在线 Skill

读者端启动后，同进程、同端口直接对外提供以下 AI 接入入口，无需额外部署守护进程或本地适配器：

- **AI 接入引导页**：`/developers/ai`（以及 `/llms.txt`）
- **Streamable HTTP MCP**：`/api/agent/v1/mcp`
- **在线 Skill 说明**：`/api/agent/v1/skills/siftra-research/SKILL.md`（保留 `/api/agent/v1/skills/cirdc-research/SKILL.md` 一版静默兼容）
- **OpenAPI 契约**：`/api/agent/v1/openapi.json`

详见 [研究 Agent API 与站点 MCP 指南](website/docs/agent-api_CN.md)（[English](website/docs/agent-api.md)）及[源码与 SSH 环境安装说明](website/.agents/skills/siftra-research/references/api.md#install-from-source-or-an-ssh-checkout)。

---

## 快速开始：网站读者端与管理端

克隆仓库（需要 Git、Python 3.12、`uv`、Node.js 22.12+、npm 及可用的 MySQL/MariaDB 数据库）：

```sh
git clone https://github.com/NicolasV15/Siftra.git
cd Siftra
```

### 1. 安装依赖并构建前端与网站包

```sh
sh tools/web setup
sh tools/web build
uv pip install --python website/.venv-dev/bin/python --reinstall-package siftra --no-deps ./website
```

### 2. 配置私有数据库文件与本地状态目录

参考 [website/config.example.json](website/config.example.json) 在 Git 工作区外创建私有配置，填入网站主机可访问的 MySQL/MariaDB 地址，并指定本地状态目录：

```sh
export SIFTRA_CONFIG=/path/to/private/reader.json
export SIFTRA_WEB_STATE="$HOME/.local/state/siftra-web-dev"
```

### 3. 初始化账户、构建索引并启动服务

全新状态目录需先初始化管理员账户并启动搜索索引器（分角色数据库权限配置见[网站指南](website/README_CN.md)）：

```sh
website/.venv-dev/bin/python -m siftra.cli web init-users --username admin
SIFTRA_CONFIG=/path/to/private/setup.json website/.venv-dev/bin/python -m siftra.cli web init-index
SIFTRA_CONFIG=/path/to/private/indexer.json website/.venv-dev/bin/python -m siftra.cli web index
```

分别启动读者端与仅监听本机回环的管理端：

```sh
sh tools/web serve --interface reader --host 127.0.0.1 --port 18090
sh tools/web serve --interface admin --host 127.0.0.1 --port 18091
```

访问 `http://127.0.0.1:18090/` 打开读者端，`http://127.0.0.1:18091/admin/` 打开管理台。设置 `SIFTRA_WEB_READER_AUTH=public` 可开启匿名只读浏览，管理端始终保持强制登录与 CSRF 校验。

---

## 元数据维护引擎

### IEEE 元数据后端（`tools/siftra`）

在根目录独立环境 `.venv` 中安装：

```sh
sh tools/setup.sh
sh tools/siftra --help
```

配置本机数据库或通过 SSH 别名连接已有共享库（配置均保存在 Git 之外，模板见 [config.example.json](config.example.json) 与 [config.ssh.example.json](config.ssh.example.json)）：

```sh
# 本机数据库配置
sh tools/siftra config-init --output ~/.config/siftra/targets/local.json
sh tools/siftra --config ~/.config/siftra/targets/local.json db-check --json
sh tools/siftra --config ~/.config/siftra/targets/local.json target-select --project "$PWD" --json

# 或通过 SSH 别名接入共享库
sh tools/siftra target-init --ssh YOUR_SSH_ALIAS --remote-config '~/.config/siftra/config.json' --output ~/.config/siftra/targets/shared.json --workers 4 --json
sh tools/siftra --config ~/.config/siftra/targets/shared.json db-check --json
sh tools/siftra --config ~/.config/siftra/targets/shared.json target-select --project "$PWD" --json
```

> IEEE HTTP 请求始终在启动 worker 的电脑上发出；SSH 仅负责数据库转发与远端 JSON 存储，不会改变网络路由。

#### 空库示例与严格识别

[database/schema.sql](database/schema.sql) 提供 10 张空表结构。可使用 `.venv/bin/python tools/bootstrap_mysql.py --output ~/.config/siftra/targets/new-local.json --data-root "$HOME/.local/share/siftra/collection"` 创建隔离测试/本地库，或手动建库后执行 `db-check` 与 `db-init`。校验覆盖字段、默认值、索引、InnoDB/utf8mb4、迁移版本、应用身份与绑定 UUID；旧版 v2/v3 结构需显式执行 `db-init --adopt`。既有 `cirdc_identity` 表无需迁移。详见[数据库表结构指南](database/README_CN.md)（[English](database/README.md)）。

#### 维护阶段与断点恢复

```sh
sh tools/siftra doctor --json
sh tools/siftra plan --publication PUBLICATION_ID --year YEAR --stage enrich --json
sh tools/siftra update --publication PUBLICATION_ID --year YEAR --stage enrich --skip-import --skip-catalog --workers 4 --json
sh tools/siftra status RUN_ID --json
sh tools/siftra resume RUN_ID --workers 4 --json
sh tools/siftra retry RUN_ID --workers 4 --json
sh tools/siftra paper ARTICLE_NUMBER --json
```

| 阶段 | 职责 |
| --- | --- |
| `catalog` | 发现期刊／会议系列并归并出版物目录（全新空库需优先执行） |
| `metadata` | 更新基础文献字段，复查指定范围内的 Early Access 记录 |
| `enrich` | 补查缺失的摘要与分类关键词 |
| `all` | 按序执行全部维护阶段 |

参考文献、论文被引与专利被引以可选扩展形式运行，仅响应显式编号或读者按需触发，不引入周期性全库扫描：[参考文献扩展](docs/REFERENCES.md)、[论文被引扩展](docs/CITATIONS.md)、[专利被引扩展](docs/PATENT_CITATIONS.md)。引用关系分析通过 `sh tools/siftra analyze` 显式调用。

### CNKI 硕博论文引擎（`tools/cnki`）

独立的 `siftra.cnki` 模块支持博士（`CDFD`）与硕士（`CMFD`）论文元数据管理，基于导出文件入库（RefWorks、EndNote、NoteFirst XML、RIS、CSV/TSV、JSONL），内置分片覆盖台账、集成电路核心分片预设、四级身份去重与正文段落检索，不绕过任何验证码或反爬校验。详见 [CNKI 硕博元数据维护指南](docs/CNKI_CN.md)（[English](docs/CNKI.md)）。

---

## 开发、测试与发布脱敏检查

| 模块 | 测试命令 | 构建命令 |
| --- | --- | --- |
| 元数据后端 | `.venv/bin/python -m pytest` | `.venv/bin/python -m build` |
| 网站 API 与前端 | `sh tools/web test` | `sh tools/web build` |

对外发布前，请在独立测试库运行集成测试，并执行双包脱敏检查：

```sh
SIFTRA_INTEGRATION=1 SIFTRA_CONFIG=/path/to/private/test-profile.json .venv/bin/python -m pytest
(cd website && SIFTRA_INTEGRATION=1 SIFTRA_CONFIG=/path/to/private/website-test-profile.json .venv-dev/bin/python -m pytest)
.venv/bin/python tools/check_release.py --component all --private-profile /path/to/private/profile.json --private-values-file /path/to/private/release-values.json
```

所有真实主机地址、IP、SSH 别名、数据目录、账户名单与凭据均必须保存在 Git 之外的私有配置中。

---

## 文档导航

| 主题 | 简体中文 | English |
| --- | --- | --- |
| 网站安装、索引与发布 | [website/README_CN.md](website/README_CN.md) | [website/README.md](website/README.md) |
| 网站架构、权限控制与回滚 | [website/docs/web_CN.md](website/docs/web_CN.md) | [website/docs/web.md](website/docs/web.md) |
| AI Agent API、站点 MCP 与 Skill | [website/docs/agent-api_CN.md](website/docs/agent-api_CN.md) | [website/docs/agent-api.md](website/docs/agent-api.md) |
| arXiv 多路径阅读与排版 | [website/docs/arxiv-reading_CN.md](website/docs/arxiv-reading_CN.md) | [website/docs/arxiv-reading.md](website/docs/arxiv-reading.md) |
| CNKI 阅读、矢量文档与正文检索 | [website/docs/cnki-reading_CN.md](website/docs/cnki-reading_CN.md) | [website/docs/cnki-reading.md](website/docs/cnki-reading.md) |
| 显式单作者资料库 | [website/docs/authors_CN.md](website/docs/authors_CN.md) | [website/docs/authors.md](website/docs/authors.md) |
| 空库结构与表契约 | [database/README_CN.md](database/README_CN.md) | [database/README.md](database/README.md) |
| CNKI 硕博元数据维护 | [docs/CNKI_CN.md](docs/CNKI_CN.md) | [docs/CNKI.md](docs/CNKI.md) |
| 开发与运行流程边界 | — | [docs/LOCAL_REMOTE_WORKFLOW.md](docs/LOCAL_REMOTE_WORKFLOW.md) |
| 维护生命周期与字段阶段 | — | [docs/MAINTENANCE_LIFECYCLE.md](docs/MAINTENANCE_LIFECYCLE.md) · [docs/METADATA_STAGES.md](docs/METADATA_STAGES.md) |
| 参考文献、论文被引与专利被引扩展 | — | [docs/REFERENCES.md](docs/REFERENCES.md) · [docs/CITATIONS.md](docs/CITATIONS.md) · [docs/PATENT_CITATIONS.md](docs/PATENT_CITATIONS.md) |
| 数据库分角色权限与 IEEE 作者接口 | — | [website/docs/database-access.md](website/docs/database-access.md) · [website/docs/ieee-author-api.md](website/docs/ieee-author-api.md) |

仓库维护 Agent 入口见 [AGENTS.md](AGENTS.md)、[CLAUDE.md](CLAUDE.md) 与 [.agents/skills/siftra-maintenance/SKILL.md](.agents/skills/siftra-maintenance/SKILL.md)（MCP 配置位于 `.mcp.json` / `.codex/config.toml`）。

---

## 许可与致谢

本项目采用 [MIT 许可协议](LICENSE)。IEEE 元数据基础表结构脉络源自开源 CIRDC 数据集描述工作（Y. Zhang, Y. Li, S. Makonin, R. Kumar, *IEEE Data Descriptions*, vol. 1, pp. 80–86, 2024, article 10716731）。
