# Siftra 网站

[English](README.md) | [简体中文](README_CN.md) | [项目总览](../README_CN.md)

**Siftra**（原名 CIRDC-Pro）网站提供统一的多源科研文献库（**IEEE Xplore**、**arXiv** 与 **CNKI 硕博论文**）、独立的本机回环管理工作台，以及原生的 **AI Agent API 与站点托管 Streamable HTTP MCP** 接口。本目录包含 React + TypeScript 前端与 Starlette/Uvicorn Python API，由根目录 Git 仓库统一管理。

> **1 版本过渡兼容说明**：既有 MySQL `cirdc_identity` 表无需迁移。旧 `CIRDC_*` 环境变量、`cirdc.*` 插件入口组与 `/api/agent/v1/skills/cirdc-research/*` 路由保留 1 个版本的静默兼容回退。

长期元数据采集请使用[根目录元数据引擎](../README_CN.md#元数据维护引擎)；本包保留现有管理工作流所需的兼容模块。

---

## 读者端、管理端与 AI 能力

| 模块 | 能力 |
| --- | --- |
| **多源统一检索** | 同时或分库检索 **IEEE**、**arXiv** 与 **CNKI 硕博论文**；DOI／论文编号／arXiv ID／学位论文标识精确直达；精选 IEEE 刊会系列与可选降权分层；arXiv 学科分类导览；CNKI 中图分类号／学位／培养单位筛选；正文段落检索（`field=body`）。 |
| **论文详情与跨源互链** | 保留顺序的作者链接、精确来源 ID 检索、摘要、分类关键词、**IEEE ↔ arXiv 跨源版本互链**、参考文献、论文与专利被引、馆内被引面板。 |
| **增强阅读体验** | 桌面端与移动端自适应布局、中英文界面、六套外观主题与跟随系统、KaTeX 公式渲染、章节目录导航、矢量 PDF 阅读、升级版插图查看器（缩放、旋转、背景切换与格式化下载）。 |
| **账户、收藏与引用** | 自助注册与登录、跨设备设置同步、个人收藏夹、单篇与批量引用导出（**BibTeX**、**IEEE**、**GB/T 7714**）及经可用性校验的收藏 PDF 批量 ZIP 打包。 |
| **可选阅读资源插件** | 显式启用的 `siftra.web_resources` 插件提供缓存正文、插图、本地 PDF 与按需补齐（`POST ensure`），缺失状态清晰呈现。 |
| **AI Agent 与站点 MCP** | 公开 `/api/agent/v1` OpenAPI 接口、站点托管 Streamable HTTP MCP（`/api/agent/v1/mcp`）、在线 `siftra-research` Skill（`/api/agent/v1/skills/siftra-research/SKILL.md`）、`/developers/ai` 与 `/llms.txt`，与读者端同进程、同端口运行，无需本地适配器。 |
| **管理工作台** | 仅监听本机回环（`127.0.0.1`），采用 Argon2 与 CSRF 鉴权：账户审计、任务与索引状态及日志、预检、CNKI 收件箱与分片台账、多节点只读协调器看板、可选资源插件配置。 |

读者端运行后，打开 `/developers/ai` 可直接复制两段 Agent 提示词：绑定当前站点安装 `siftra-research` Skill，或在当前工作目录自动克隆、部署本地实例并绑定 Skill。详见 [研究 Agent API 与站点 MCP 指南](docs/agent-api_CN.md)（[English](docs/agent-api.md)）。

---

## 内部架构与源码布局

| 源码路径 | 职责 |
| --- | --- |
| [web/src/](web/src/) | React + TypeScript 读者端、插图查看器、账户与管理台界面 |
| [src/siftra/web/app.py](src/siftra/web/app.py) | Starlette API、读者／管理路由隔离、静态资源与站点托管 MCP |
| [src/siftra/web/index.py](src/siftra/web/index.py) | 基于 WAL 与提交代次的 SQLite FTS5 搜索投影、历史回填与增量同步 |
| [src/siftra/web/auth.py](src/siftra/web/auth.py) | Argon2 密码散列、会话、自助注册与账户审计 |
| [tests/](tests/) / [web/tests/](web/tests/) | Python/API 与前端行为测试集 |
| [deploy/](deploy/) / [tools/deploy_web.sh](tools/deploy_web.sh) | 服务模板与可回滚发布流程 |

论文详情直接读取 MySQL/MariaDB 权威元数据；搜索读取本地派生的 SQLite FTS5 索引。账户、会话、资源回执与索引状态保存在源码目录之外，由 `SIFTRA_WEB_STATE` 指定。

---

## 本机安装与运行

除特别说明外，以下命令均在**仓库根目录**执行。需要 Python 3.12、`uv`、Node.js 22.12+、npm 以及已由根目录包初始化并校验的元数据数据库。保持 `website/.venv-dev` 与根目录 `.venv` 隔离。

### 1. 安装依赖并构建

```sh
sh tools/web setup
sh tools/web build
uv pip install --python website/.venv-dev/bin/python --reinstall-package siftra --no-deps ./website
```

最后一条命令刷新开发环境中的常规安装包，使本机服务加载最新构建的前端资源。

### 2. 配置私有数据库文件与状态目录

参考 [config.example.json](config.example.json) 创建私有配置，填写网站主机可达的 MySQL 地址与数据路径（网站加载器不会自动转换根目录 CLI 的 SSH 目标配置）：

```sh
export SIFTRA_CONFIG=/path/to/private/reader.json
export SIFTRA_WEB_STATE="$HOME/.local/state/siftra-web-dev"
```

将 `SIFTRA_WEB_STATE` 放在本机存储上。全库首次搜索回填建议在索引卷预留至少 20 GiB 可用空间。

### 3. 初始化账户并运行索引器

仅面向**全新**网站状态目录：

```sh
website/.venv-dev/bin/python -m siftra.cli web init-users --username admin
```

也可省略 `--username`，在私有配置 `web.bootstrap_users` 中声明引导账户（至少包含一名 `admin`）。先用初始化凭证准备索引，再用受限账号运行索引器（分角色权限见[数据库权限说明](docs/database-access.md)）：

```sh
SIFTRA_CONFIG=/path/to/private/setup.json website/.venv-dev/bin/python -m siftra.cli web init-index
SIFTRA_CONFIG=/path/to/private/indexer.json website/.venv-dev/bin/python -m siftra.cli web index
```

可用 `--max-rows N` 限制初始回填条数，或用 `--once` 在完成一轮回填与增量同步后退出。

### 4. 启动读者端与管理端

```sh
SIFTRA_CONFIG=/path/to/private/reader.json sh tools/web serve --interface reader --host 127.0.0.1 --port 18090
SIFTRA_CONFIG=/path/to/private/writer.json sh tools/web serve --interface admin --host 127.0.0.1 --port 18091
```

分别访问 `http://127.0.0.1:18090/`（读者端）与 `http://127.0.0.1:18091/admin/`（管理端）。设置 `SIFTRA_WEB_READER_AUTH=public` 可开启匿名只读读者端，管理端始终保持本机回环监听与强制登录。

---

## 测试、打包与发布

```sh
sh tools/web test
sh tools/web build
```

网站 Python 数据库集成测试（在 `website/` 目录运行）：

```sh
cd website
SIFTRA_INTEGRATION=1 SIFTRA_CONFIG=/path/to/private/website-test-profile.json .venv-dev/bin/python -m pytest
```

向**已有且已配置的部署目标**发布（在仓库根目录运行）：

```sh
SIFTRA_WEB_ROOT=/path/to/existing/deployment sh tools/web deploy RELEASE_ID
```

发布脚本会在停止服务前构建源码快照、离线安装 wheel、保留依赖与插件版本，并在激活检查失败时自动回滚至上一版本。

---

## 延伸文档

| 文档 | 简体中文 | English |
| --- | --- | --- |
| 项目总览与元数据后端 | [../README_CN.md](../README_CN.md) | [../README.md](../README.md) |
| 网站行为、搜索一致性与部署回滚 | [docs/web_CN.md](docs/web_CN.md) | [docs/web.md](docs/web.md) |
| Agent API、站点 MCP 与在线 Skill | [docs/agent-api_CN.md](docs/agent-api_CN.md) | [docs/agent-api.md](docs/agent-api.md) |
| arXiv 多路径阅读与排版 | [docs/arxiv-reading_CN.md](docs/arxiv-reading_CN.md) | [docs/arxiv-reading.md](docs/arxiv-reading.md) |
| CNKI 阅读、矢量 PDF 与正文检索 | [docs/cnki-reading_CN.md](docs/cnki-reading_CN.md) | [docs/cnki-reading.md](docs/cnki-reading.md) |
| 显式单作者资料库 | [docs/authors_CN.md](docs/authors_CN.md) | [docs/authors.md](docs/authors.md) |
| 数据库权限与 IEEE 作者接口 | — | [docs/database-access.md](docs/database-access.md) · [docs/ieee-author-api.md](docs/ieee-author-api.md) |
| 统一开发与运行流程边界 | — | [../docs/LOCAL_REMOTE_WORKFLOW.md](../docs/LOCAL_REMOTE_WORKFLOW.md) |

采用 [CC BY 4.0 许可](LICENSE)。凭据、部署配置、账户状态、索引与文献存储均保留在 Git 之外。
