# IEEE 作者信息 API 调研

核对日期：2026-10-28（Asia/Shanghai）。本次只修改作者原页入口并查询官方文档，未批量采集作者主页，也未申请或使用 API key。

## 结论

IEEE 提供需要申请和审核 key 的官方 Metadata Search API。它可以补充论文层面的作者姓名、署名顺序、机构和作者主页 URL，但不能由此推断存在可直接批量下载完整作者主页资料的公开 API。当前公开 API 目录列出 Metadata Search、Open Access、Full-Text Access 和 DOI API，没有单独列出作者主页资料接口。[官方 API 目录](https://developer.ieee.org/docs/read/Home)

官方返回字段明确包含 `authors`、`full_name`、`author_order`、`affiliation` 和 `author_url`，并说明只返回已填充字段。`author_url` 是原始作者页的地址；该字段不是简介、照片或作者主页 JSON 的替代品。[返回字段](https://developer.ieee.org/docs/read/Metadata_API_responses)

作者姓名 `author` 和机构 `affiliation` 可用于论文检索，`d-au` 作者 facet 提供针对搜索结果的作者细化链接。当前参数列表没有独立记录 `author_id` 主页查询参数。不能用姓名搜索结果直接合并同名作者。[检索参数](https://developer.ieee.org/docs/read/Metadata_API_details)

## 能力边界

| 信息 | 官方文档支持的获取方式 | 建库时的含义 |
|---|---|---|
| 作者姓名、署名顺序 | 论文元数据 API | 属于某一篇论文的署名记录 |
| 机构 | 论文元数据 API 的 affiliation | 保留论文编号、年份和采样时间，不直接认定为作者当前单位 |
| IEEE 作者主页链接 | author_url | 校验原始链接中的来源 ID，与现有 `(source, author_id)` 关联 |
| 作者相关论文 | author 检索及 d-au 作者 facet 细化 | 必须按来源 ID 核对，不能仅按姓名归并 |
| 简介、照片、主页指标、主页 ORCID | 作者主页或作者管理门户中可见；当前公开 API 文档未列出对应独立资料接口 | 保持未知，不能声称 Metadata API 已返回这些资料 |

作者管理门户支持作者登录后修改姓名、照片、机构、研究主题和简介。这是作者管理自己的资料的入口，不能当作第三方作者资料读取 API。[官方作者资料管理说明](https://ieeexplore-custom.ieee.org/Xplorehelp/author-center/author-profile-management)

## 接入条件和后续步骤

1. 注册 IEEE API 账户，等待 key 审核。不要把 key 放进 Git、浏览器代码、日志或聊天内容。[Quick Start](https://developer.ieee.org/Quick_Start_Guide)
2. 如计划批量建立本地作者库，应向 IEEE 说明使用范围、数据保留方式和展示对象，确认许可和配额。公开条款对使用范围、批量内容和分发有约束，拥有 key 不等同于不受限制的批量收集许可。[官方条款](https://developer.ieee.org/API_Terms_of_Use2)
3. 先以已知论文编号取少量样本，核对作者链接、机构和缺失字段，再决定是否开发接入器。标准入口为 `https://ieeexploreapi.ieee.org/api/v1/search/articles`。[查询结构](https://developer.ieee.org/docs/read/Searching_the_IEEE_Xplore_Metadata_API)
4. 先复用现有来源 ID、名字变体和论文关系，新增机构观察记录应带论文来源和时间。由本库计算的论文数、合作者和关键词统计应标记为本库统计，不作为 IEEE 官方主页指标。
5. 若必须采集简介、照片、ORCID 或主页指标，向 IEEE API 支持确认作者资料 API 或数据服务。当前没有官方文档证据证明这些字段能通过上述 Metadata API 直接获取。[API 联系入口](https://developer.ieee.org/contact)

本次自动访问样例作者主页返回 HTTP 418，未读取到该主页内容。前端只在用户点击时打开原始网页，没有通过其他地址或身份规避访问限制。

## 已提供的网页入口

站内作者姓名链接继续按 ID 检索本库论文。选中作者和候选卡片另有“查看 IEEE Xplore 作者原始链接”；论文详情把各作者的原始链接放在默认折叠区域。原始页在新标签页打开，只有数值型 IEEE 来源 ID 才生成原页链接，其他来源或缺失 ID 不猜测。


## 架构解耦说明

公开仓库不内置任何针对第三方网站内部接口的作者抓取代码。本地作者仓储（`AuthorRepository`）负责规范化、校验与 MySQL 读写；如需按需拉取单作者资料，可通过外部 Python 插件注册 `siftra.author_providers` entry point 对接已授权数据源或官方 API（旧 `cirdc.author_providers` 入口组保留 1 个版本静默兼容）。
