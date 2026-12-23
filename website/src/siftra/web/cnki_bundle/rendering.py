"""Deterministic HTML, raster assets, and native-outline alignment."""
from __future__ import annotations

import html
import math
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

from lxml import etree
from lxml import html as lhtml

from .converter import file_sha256
from .mineru import MinerUError


def _inline(value):
    # Escape prose first. Only generated math and numeric citation markup enters
    # HTML. Neither Markdown nor MinerU-supplied HTML is executed/interpolated.
    pattern = re.compile(r"\$\$(.+?)\$\$|\$(?!\$)(.+?)\$|\\\((.+?)\\\)", re.DOTALL)
    output, end = [], 0
    def prose(text):
        return re.sub(r"\[(\d{1,4})\]", lambda m: (
            f'<a href="#ref-{m[1]}" data-citation-order="{int(m[1])}">[{m[1]}]</a>'), html.escape(text))
    for match in pattern.finditer(value):
        output.append(prose(value[end:match.start()]))
        tex = next(v for v in match.groups() if v is not None)
        output.append(f'<span class="doc-math" data-copy-tex="{html.escape(tex, quote=True)}">{html.escape(tex)}</span>')
        end = match.end()
    output.append(prose(value[end:]))
    return "".join(output)


def sanitize_table(value):
    root = lhtml.fragment_fromstring(value or "", create_parent="div")
    for node in list(root.iterdescendants()):
        if not isinstance(node.tag, str):
            node.getparent().remove(node)
            continue
        if node.tag.lower() in {"script", "style", "iframe", "object", "embed", "svg", "math", "template", "img"}:
            node.drop_tree()
            continue
        if node.tag.lower() not in {"table", "thead", "tbody", "tfoot", "tr", "td", "th", "p", "br", "b", "strong", "em", "i", "span", "sup", "sub"}:
            node.drop_tag()
            continue
        attrs = {k: v for k, v in node.attrib.items() if k in {"colspan", "rowspan"} and v.isdecimal() and 1 <= int(v) <= 100}
        node.attrib.clear()
        node.attrib.update(attrs)
    return html.escape(root.text or "") + "".join(etree.tostring(n, encoding="unicode", method="html") for n in root)


def _normal_title(value):
    value = re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", value)).casefold()
    chapter = re.match(r"^第([一二三四五六七八九十〇零两0-9]+)章", value)
    if not chapter:
        return value
    number = chapter[1].replace("两", "二").replace("零", "〇")
    digits = "〇一二三四五六七八九"
    if "十" in number:
        tens, units = number.split("十", 1)
        number = str(10 * (digits.find(tens) if tens else 1) + (digits.find(units) if units else 0))
    else:
        number = number.translate(str.maketrans(digits, "0123456789"))
    return number + value[chapter.end():]


def fuse_toc(root, native_toc):
    headings = root.xpath(".//h1|.//h2|.//h3|.//h4|.//h5|.//h6")
    used, result = set(), []
    if not native_toc:
        return [{"id": n.get("id"), "title": n.text_content(), "level": int(n.tag[1]),
                 "page": int(n.get("data-page")) if n.get("data-page") else None} for n in headings]
    for index, entry in enumerate(native_toc, 1):
        anchor = f"cnki-section-{index:04d}"
        title, page, level = entry["title"], entry["page"], entry["level"]
        choices = []
        for node in headings:
            if node in used:
                continue
            node_page = int(node.get("data-page")) if node.get("data-page") else None
            if node_page is not None and abs(node_page - page) > 2:
                continue
            score = SequenceMatcher(None, _normal_title(title), _normal_title(node.text_content())).ratio()
            if score >= (0.6 if node_page is not None else 0.95):
                choices.append((score, -abs(node_page - page) if node_page is not None else -3, node))
        choices.sort(key=lambda v: v[:2], reverse=True)
        if choices and (len(choices) == 1 or choices[0][:2] > choices[1][:2]):
            node = choices[0][2]
            used.add(node)
            node.set("id", anchor)
            node.tag = "h" + str(min(level, 6))
            alignment = "page_and_title" if node.get("data-page") else "title_only"
        else:
            node = lhtml.Element("h" + str(min(level, 6)), id=anchor)
            node.text = title
            node.set("data-page", str(page))
            target = next((v for v in root if v.get("data-page") and int(v.get("data-page")) >= page), None)
            if target is not None:
                target.addprevious(node)
            else:
                root.append(node)
            alignment = "native_anchor"
        result.append(dict(entry, id=anchor, alignment=alignment))
    return result


def _markdown_blocks(value):
    blocks, paragraph, equation = [], [], None
    def flush():
        if paragraph:
            blocks.append({"type": "text", "text": "\n".join(paragraph)})
            paragraph.clear()
    for line in value.splitlines():
        if line.strip() == "$$":
            flush()
            if equation is None:
                equation = []
            else:
                blocks.append({"type": "equation", "text": "\n".join(equation)})
                equation = None
        elif equation is not None:
            equation.append(line)
        elif match := re.fullmatch(r"(#{1,6})\s+(.+)", line):
            flush()
            blocks.append({"type": "text", "text": match[2], "text_level": len(match[1])})
        elif match := re.fullmatch(r"!\[([^\]]*)\]\(([^)]+)\)", line.strip()):
            flush()
            blocks.append({"type": "image", "img_path": match[2], "image_caption": [match[1]]})
        elif line.strip():
            paragraph.append(line)
        else:
            flush()
    if equation is not None:
        raise MinerUError("unclosed_markdown_equation")
    flush()
    return blocks


def render_blocks(blocks, pdf_path, input_root, assets_dir, native_toc=(), *, asset_url=None):
    import pymupdf as fitz
    input_root, assets_dir = Path(input_root).resolve(), Path(assets_dir)
    assets_dir.mkdir(parents=True, exist_ok=True)
    root, assets = lhtml.Element("article"), []
    root.set("class", "cnki-document")
    with fitz.open(pdf_path) as pdf:
        pages = [""] * pdf.page_count
        expanded = []
        for block in blocks:
            expanded.extend(_markdown_blocks(block["text"]) if block.get("type") == "markdown" else [block])
        for index, block in enumerate(expanded, 1):
            kind = block.get("type", "text")
            page_idx = block.get("page_idx")
            if page_idx is not None and (type(page_idx) is not int or not 0 <= page_idx < pdf.page_count):
                raise MinerUError("mineru_page_out_of_bounds")
            text = block.get("text", block.get("content", ""))
            if not isinstance(text, str):
                text = ""
            if page_idx is not None:
                pages[page_idx] += text + "\n"
            level = block.get("text_level")
            if level is not None and (type(level) is not int or not 1 <= level <= 6):
                raise MinerUError("invalid_heading_level")
            tag = "h" + str(level) if level else "p"
            if kind in {"equation", "interline_equation"}:
                tex = text.strip().removeprefix("$$").removesuffix("$$").strip()
                markup = f'<p><span class="doc-math" data-copy-tex="{html.escape(tex, quote=True)}">{html.escape(tex)}</span></p>'
            elif kind in {"image", "table", "chart"}:
                content = block.get("content", {})
                image_path = block.get("img_path") or (content.get("image_path") if isinstance(content, dict) else None)
                bbox = block.get("bbox")
                if bbox is not None and page_idx is not None:
                    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in bbox):
                        raise MinerUError("invalid_asset_bbox")
                    page = pdf[page_idx]
                    x0, y0, x1, y1 = bbox
                    space = block.get("bbox_space", "normalized_1000")
                    if space == "normalized_1":
                        if not 0 <= x0 < x1 <= 1.05 or not 0 <= y0 < y1 <= 1.05:
                            raise MinerUError("asset_bbox_out_of_bounds")
                        x0, x1 = x0 * page.rect.width, min(x1, 1) * page.rect.width
                        y0, y1 = y0 * page.rect.height, min(y1, 1) * page.rect.height
                    elif space == "normalized_1000":
                        x0, x1 = x0 * page.rect.width / 1000, x1 * page.rect.width / 1000
                        y0, y1 = y0 * page.rect.height / 1000, y1 * page.rect.height / 1000
                    elif space != "pdf_points":
                        raise MinerUError("unknown_bbox_space")
                    if not 0 <= x0 < x1 <= page.rect.width or not 0 <= y0 < y1 <= page.rect.height:
                        raise MinerUError("asset_bbox_out_of_bounds")
                    if (x1 - x0) * (y1 - y0) * (300 / 72)**2 > 60000000:
                        raise MinerUError("asset_pixel_limit")
                    pixmap = page.get_pixmap(dpi=300, clip=fitz.Rect(x0, y0, x1, y1), alpha=False)
                elif image_path:
                    path = (input_root / image_path).resolve(strict=True)
                    if not path.is_relative_to(input_root) or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
                        raise MinerUError("unsafe_asset_path")
                    with path.open("rb") as stream:
                        head = stream.read(12)
                    if not (head.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) or head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
                        raise MinerUError("invalid_raster_signature")
                    pixmap = fitz.Pixmap(path)
                    if pixmap.width * pixmap.height > 60000000:
                        raise MinerUError("asset_pixel_limit")
                    if pixmap.colorspace and pixmap.colorspace.n > 3:
                        pixmap = fitz.Pixmap(fitz.csRGB, pixmap)
                elif kind == "table" and block.get("table_body"):
                    markup = '<div class="doc-table">' + sanitize_table(block["table_body"]) + "</div>"
                    node = lhtml.fragment_fromstring(markup)
                    if page_idx is not None:
                        node.set("data-page", str(page_idx + 1))
                    root.append(node)
                    continue
                else:
                    raise MinerUError("missing_asset_source")
                asset_id = f"fig_{len(assets) + 1:04d}.png"
                output = assets_dir / asset_id
                pixmap.set_dpi(300, 300)
                pixmap.save(output)
                assets.append({"id": asset_id, "path": "assets/" + asset_id, "state": "ready", "media_type": "image/png",
                               "sha256": file_sha256(output), "width": pixmap.width, "height": pixmap.height, "dpi": 300})
                caption = block.get("image_caption") or block.get("table_caption") or []
                caption = " ".join(caption) if isinstance(caption, list) else str(caption)
                src = asset_url(asset_id) if asset_url else "assets/" + asset_id
                markup = (f'<figure><img src="{html.escape(src, quote=True)}" data-asset-id="{asset_id}" '
                          f'alt="{html.escape(caption, quote=True)}"><figcaption>{_inline(caption)}</figcaption></figure>')
            else:
                markup = f"<{tag}>" + _inline(text) + f"</{tag}>"
            node = lhtml.fragment_fromstring(markup)
            if page_idx is not None:
                node.set("data-page", str(page_idx + 1))
            if level:
                node.set("id", f"section-{index:04d}")
            elif match := re.match(r"^\s*\[(\d{1,4})\]", text):
                node.set("id", "ref-" + match[1])
            root.append(node)
        toc = fuse_toc(root, native_toc)
        return etree.tostring(root, encoding="unicode", method="html"), toc, assets, pages
