# 研究 Agent API、站点 MCP 与在线 Skill

[English](agent-api.md) | [简体中文](agent-api_CN.md) | [网站指南](../README_CN.md)

运行中的 Siftra（原名 CIRDC-Pro）读者端直接对外提供无需认证的 `/api/agent/v1` API、站点托管 **Streamable HTTP MCP**（`/api/agent/v1/mcp`）、AI 接入引导页（`/developers/ai`）、`/llms.txt` 以及在线 Skill 说明（`/api/agent/v1/skills/siftra-research/SKILL.md`，保留 `/api/agent/v1/skills/cirdc-research/*` 一版静默兼容）。调用方无需下载压缩包、无需部署本地适配器，也无需数据库权限或私有依赖包。

> 即使普通浏览器读者端启用了登录会话限制，`/api/agent/v1` 命名空间仍保持公开只读／按需研究接入；管理端与工作节点接口则严格保留各自鉴权。

- 详细 HTTP、CLI 与 MCP 调用示例见 [client reference](../.agents/skills/siftra-research/references/api.md)。
- 实时请求与响应契约见运行站点的 `/api/agent/v1/openapi.json`。
- `GET /api/agent/v1/capabilities` 返回当前站点实际已启用的资源插件能力；纯公开源码安装本身不附带文献正文文件。

---

## 接入方式与原生 Skill 安装

MCP 服务与读者端共享同一进程、端口与生命周期（基于官方 `mcp>=1.30,<2` SDK），无需额外守护进程：

1. **直连站点 MCP**：在 AI 宿主客户端添加 `<BASE_URL>/api/agent/v1/mcp`。
2. **在线 Skill 引导**：将 `<BASE_URL>/api/agent/v1/skills/siftra-research/SKILL.md` 提供给支持 HTTP 的 AI（MCP 初始化说明与 `siftra://research/skill` 资源也内置同一流程）。
3. **本机原生软链接安装**：在 AI 宿主发现技能的电脑上运行 `sh tools/install-skill --agent all`（支持 `codex`、`claude-code`、`all`），或在 `/developers/ai` 页面一键复制绑定当前站点／本地部署的提示词。

MCP 工具直接路由至同一应用内部，与 HTTP 接口共享参数校验、限流、队列与任务来源记录；不发起回环网络请求，也不接受任意外部目标 URL。传输层无状态，持久化资源回执在客户端断线后依然可通过 HTTP 或 MCP 续查。

---

## 按需资源请求与回执（`POST ensure`）

- 检索与详情复用网站元数据处理器；未知论文编号直接返回 `404`，不提交任何任务。
- 仅 `POST ensure` 可针对选定论文与资源类型提交补齐任务；默认等待最多 10 秒（支持 0–30 秒），随后返回持久化回执。
- 所有 `GET` 请求（包括回执轮询）均为严格只读，绝不触发新提交或重试。
- 同一论文／资源集合的并发请求自动复用活跃任务与同一回执；失败或部分成功项需显式 `retry` 才会重试，且保留历史失败记录。
- 回执保存在私有状态目录的 `agent-requests.sqlite` 中，通过非阻塞单篇文件锁串行化提交，升级或回滚网站时应随现有状态目录一并保留。

### 状态与边界约定

- 各类资源（正文、PDF 等）独立上报状态：`missing`、`pending`、`ready`、`partial`、`unavailable`、`failed`。
- 缓存正文在另一分支失败后依然可用；源站访问失败不会伪造“原站无 HTML”的结论；机构无下载权限属于正常的 `unavailable` 终态。
- 最终 PDF 输出边界统一执行文件可读性与轻量签名校验（覆盖 `GET`、`HEAD` 与 `Range` 请求）。
- 普通获取任务持久化排队无累计重试上限；PDF 转正文保留独立的有界恢复策略。返回 `pending=false, complete=false` 的终态回执时，客户端应向用户呈现结果而非自动循环重提。

---

## 可选阅读资源插件协议（`siftra.web_resources`）

网站仅发现显式启用的 `siftra.web_resources` 入口点（旧 `cirdc.*` 插件组保留 1 个版本静默兼容），公开源码绝不直接导入私有插件模块。插件可实现以下同步钩子（在线程池中执行）：

| 钩子方法 | 契约说明 |
| --- | --- |
| `agent_capabilities()` | 返回支持的 `content` / `pdf` 布尔映射；同一资源仅允许一个插件负责。 |
| `agent_snapshot(number, resource, reference=None)` | 只读查询规范化状态、不透明 `reference` 及关联 `jobs` 列表。 |
| `agent_ensure(number, resource, rate_key, retry=False)` | 复用已有缓存或活跃任务，仅提交缺失项；失败／部分项需显式 `retry=True`。 |
| `agent_document(number, version=None)` | 读取清洗后的 HTML、版本哈希、`source`、`toc`、`state` 与插图计数；指定版本须精确匹配不可变文档。 |
| `agent_document_catalog(cursor=None, limit=100)` | 可选只读目录枚举，供 `siftra web fulltext-index` 增量同步正文段落索引。 |
| `agent_file(number, asset_id=None, version=None)` | 解析服务器本地文件路径与 MIME 类型用于流式输出；服务器真实路径绝不泄露给客户端 JSON。 |

公开响应严格使用字段白名单，不暴露部署路径、凭据、节点名或租约细节。

---

## 正文分页与格式化输出

- 服务端在无浏览器、无外网请求的前提下解析缓存 HTML。
- Markdown 输出保留 TeX 数学公式、图注与插图引用；表格保留 HTML 以维持跨行跨列结构；纯文本模式则对表格做扁平化标注。
- 正文按完整语义块并绑定精确文档版本与哈希进行游标分页；单个超大语义块完整返回并附带告警，不会截断或改写缓存原文。
- 插图就绪进度可独立推进，同时正文内容与分页游标始终锁定在同一不可变版本上。

---

## 三层鉴权边界与能力声明契约

网站在 `Guard` 中严格隔离三层权限边界，绝不通过放宽浏览器读者鉴权或绕过 `Guard` 来适配 Agent：

1. **公开 Agent / MCP 层（`/api/agent/v1/*`）**：无需登录会话、不读取用户 Cookie、支持无凭据 CORS。默认严格只读（`GET`/`HEAD`），仅对精确 `POST` 白名单与请求体上限放行写操作：
   - `POST /api/agent/v1/mcp`（上限 65,536 字节）
   - `POST /api/agent/v1/papers/{number}/ensure`（上限 4,096 字节）
   - `POST /api/agent/v1/cnki/papers/{paper_id}/ensure`（上限 1,024 字节）
   - `POST /api/agent/v1/arxiv/papers/{paper_id}/versions/{version}/ensure`（上限 1,024 字节，仅当 `arxiv-resources` 插件启用时放行）
   同时对 `/api/agent/v1/papers`、`/api/agent/v1/search`、`/api/agent/v1/arxiv/papers`、`/api/agent/v1/cnki/papers` 施加与读者端一致的检索限流。
2. **浏览器读者层（`/api/papers`、`/api/arxiv/*`、`/api/cnki/*`、`/api/resources/*`、`/api/search/unified`、`/api/me/*`）**：受 `SIFTRA_WEB_READER_AUTH` 控制（默认 `required`）。在 `required` 模式下，匿名直访读者路由继续返回 `401 authentication_required`；个人 `/api/me/*` 路由始终要求已登录读者会话。
3. **管理端层（`/admin/*`、`/api/admin/*`）**：独立回环监听与管理员会话隔离，读者端恒返回 `404`；Agent REST 与 MCP 均强制拒绝路径穿越以及向 `/api/admin/*`、`/api/me/*` 转发。

### 统一 `/api/agent/v1` 命名空间与单一事实能力源

- **IEEE**：`api_base` 为 `/api/agent/v1`，按实际是否挂载 `content`/`pdf` 插件如实声明 `ensure` 与 `read_only`。
- **arXiv**：配置 `SIFTRA_ARXIV_READER_CONFIG` 后挂载 `/api/agent/v1/arxiv` 只读路由（`/papers`、`/overview`、`/resolve`、`/papers/{paper_id}`、`/papers/{paper_id}/versions`）；仅当 `arxiv-resources` 插件同时启用时，额外委托挂载 4 个资源路由（`.../resources`、`.../content`、`POST .../ensure`、`/requests/{request_id}`）并声明 `resources_enabled=true`、`ensure=true`。
- **CNKI**：配置 `SIFTRA_CNKI_READER_CONFIG` 后挂载 `/api/agent/v1/cnki` 只读路由（`/papers`、`/overview`、`/resolve`、`/advisors`、`/papers/{paper_id}`、`/references`、`/references/{order}`、`/resources`、`/content`、`/passages`、`/cited-by` 及本地 PDF/插图下载）与 `POST .../ensure`、`GET /requests/{request_id}`，且详情与资源状态中的 `acquisition.status_url` 指向 `/api/agent/v1/cnki/requests/...`。**仅当真实配置了回环 coordinator 时，`sources.cnki.ensure` 才为 `true`**；未配置 coordinator 时绝不虚报 `ensure=true`，且 `POST .../ensure` 返回 `503`。
- **REST / MCP / OpenAPI 一致性**：`/api/agent/v1/capabilities`、MCP `tools/list` 与 `/api/agent/v1/openapi.json` 共享同一份 `AgentAPI.describe_capabilities()` 实时配置；所有 MCP 工具全部转发至 `/api/agent/v1/...`，联合检索 `/api/agent/v1/search` 返回的 `detail_url` 也全部指向 `/api/agent/v1/...`，确保在读者端 `required` 鉴权模式下匿名 Agent 与 MCP 不再撞 401。

> 完整英文规范与全部边界细节见 [agent-api.md](agent-api.md)。
