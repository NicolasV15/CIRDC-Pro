# CNKI 硕博论文阅读包、矢量 PDF 与正文检索

[English](cnki-reading.md) | [简体中文](cnki-reading_CN.md) | [网站指南](../README_CN.md)

Siftra（原名 CIRDC-Pro）将 CNKI 硕博论文（博士 `CDFD` / 硕士 `CMFD`）无缝接入多源统一检索与阅读界面，支持高校／导师／专业／中图分类号筛选、正文段落检索（`field=body`）、馆内被引面板、本地矢量 PDF 阅读，以及与 `siftra-research` Skill 1.5.0 对齐的按需全文补齐（`POST ensure`）与版本锁定读取。完整底层格式与参数契约见 [cnki-reading.md](cnki-reading.md)。

---

## 统一首页接入与研究 Skill 集成

- 配置 `SIFTRA_CNKI_READER_CONFIG` 后，首页自动将 CNKI 硕博论文纳入统一检索（未配置时保持 IEEE + arXiv 默认体验）。
- 兼容 `sources=cnki` 与 `source=cnki`，支持按学位级别、培养单位、导师、专业、中图分类号（CLC）及学科层级筛选。
- 登录用户的收藏夹与批量 ZIP 打包直接支持已验证的 CNKI 论文标识，无需额外账户表迁移。
- `siftra-research` Skill（1.5.0）支持 CNKI 硕博论文检索、元数据、参考文献、导师谱系、资源状态检查、按需全文补齐与版本锁定正文读取（详见 [references/cnki.md](../.agents/skills/siftra-research/references/cnki.md)）。

---

## 本地阅读包转换与环境配置

本模块运行在网站独立环境（`website/.venv-dev`）中，显式依赖 `PyMuPDF>=1.24,<2`（不侵入根目录维护包）。如需转换 CAJ/NH 文件，可在仓库外安装经 SHA-256 校验的 `caj2pdf-rust` v0.8.1 与系统字体（Noto CJK、DejaVu Sans），并在私有配置（`--config` 或 `SIFTRA_CNKI_BUNDLE_CONFIG`）中声明路径。纯 PDF/KDH 路径不依赖外部转换工具。

```sh
python -m siftra.web.cnki_bundle --config "$BUNDLE_PROFILE" doctor
python -m siftra.web.cnki_bundle --config "$BUNDLE_PROFILE" ingest-file "$SOURCE_FILE"
python -m siftra.web.cnki_bundle ingest-file "$SOURCE_FILE" --raw-root "$RAW_ROOT" --cnki-id 'CDFD:synthetic-example.nh' --no-mineru
```

---

## 支持的格式识别与安全边界

| 文件探测结果 | 处理策略 |
| --- | --- |
| PDF（含前 1024 字节带前缀的 PDF） | 仅剥离前缀并校验页数，保留原始书签大纲与矢量 PDF 字节。 |
| `CAJ\0` / `HN-A` / `C8` / `HN-B` | 解析原生大纲与页表，在隔离临时目录、2 GiB 内存上限与 180 秒单篇超时下转换校验；不采用不可靠旧压缩文本层。 |
| KDH 2.00 | 还原 PDF 并校验书签大纲。 |
| TEB / TTKN | 直接返回 `unsupported_drm`，不调用任何转换器。 |
| CAA `[TARGET]` | 返回 `descriptor_only`，绝不跟踪其目标路径。 |

所有外部 XML 解析均禁用外部实体与网络加载；损坏头、解压炸弹、符号链接穿越与歧义身份匹配均直接显式报错，绝不静默覆盖既有良性缓存。

---

## 阅读包目录结构与不可变版本

```text
papers/{db_code}/{safe_item_key}/
  manifest.json
  original/
    source.{pdf|caj|nh|kdh}
    source_probe.json
    paper.pdf
  derived/{render_id}/
    document.json
    content.html
    assets/fig_0001.png
    enrich_patch.json
```

- 原始文件字节与 SHA-256 不可变，同一标识的冲突源会拒绝静默覆盖。
- `render_id` 由 `paper.pdf` 摘要与转换器／解析器版本哈希共同派生，每次解析升级都会生成新的不可变版本并在全部文件落盘校验后原子切换 `manifest.json`。
- 详情页与 Agent API 通过 `?version=HASH` 精确绑定正文与插图版本，普通 `GET` 阅读绝不触发后台转换。
