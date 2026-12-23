"""Conservative, untruncated thesis enrichment from page-addressed evidence.

Missing fields are omitted, so a sparse extraction cannot erase catalog data.
An abstract is complete only when both its heading and keyword terminator exist.
"""
from __future__ import annotations

import re
import unicodedata

PUA = re.compile("[\ue000-\uf8ff\U000f0000-\U000ffffd\U00100000-\U0010fffd\ufffd]")
REFERENCE_HEADING = re.compile(r"^[^\S\n]*(?:\d+[.、 \t]*)?(?:参[^\S\n]*考[^\S\n]*文[^\S\n]*献|references)[^\S\n]*$", re.IGNORECASE | re.MULTILINE)
END_SECTION = re.compile(
    r"^[^\S\n]*(?:(?:[IVXLCDM]+|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+|[一二三四五六七八九十]+|\d+)[.、．\t ]+)?"
    r"(?:致\s*谢|附\s*录(?:\s*[A-Z一二三\d])?|acknowledg(?:e)?ments|appendix(?:\b[^\n]*)?"
    r"|攻读[^\n]*期间[^\n]*|在学期间[^\n]*|作者在[^\n]*期间[^\n]*|发表(?:学术)?论文[^\n]*)[^\S\n]*$",
    re.IGNORECASE | re.MULTILINE,
)
FIRST_CHAPTER = re.compile(r"^\s*(?:第\s*[一二三四五六七八九十\d]+\s*章|1[.、\s])")
ROMAN_FOOTER = re.compile(r"(?:[IVXLCDM]{1,6}|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]{1,3})")
RUNNING_HEADER = re.compile(r".{2,35}?(?:博\s*士\s*)?学\s*位\s*论\s*文")
MAJOR_LABEL = r"(?:学\s*科\s*[、,，]?\s*专\s*业(?:\s*名\s*称)?|专\s*业\s*名\s*称|专\s*业)"
CLC_LABEL = r"(?:中\s*图\s*)?分\s*类\s*号"
REFERENCE_TYPE = re.compile(r"\[(?:[JDCMRNPSZ]|EB|DB|CP)(?:/OL)?\]", re.IGNORECASE)
AUTHOR_STOPWORDS = {"a", "an", "and", "for", "in", "of", "on", "the", "to", "with"}
AUTHOR_GROUP = re.compile(r"《[^》]{1,40}》(?:编写组|编辑委员会|课题组)")
DOI = re.compile(r"\b10\.\d{4,9}/[^\s<>\"\u4e00-\u9fff]+", re.IGNORECASE)
ARXIV = re.compile(r"(?:arxiv\s*:\s*|arxiv\.org/(?:abs|pdf)/)(\d{4}\.\d{4,5}(?:v\d+)?|[a-z-]+(?:\.[A-Z]{2})?/\d{7}(?:v\d+)?)", re.IGNORECASE)


def _clean(text):
    text = unicodedata.normalize("NFC", text or "").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(_dedup_tripled_line(line) for line in text.split("\n"))


def _dedup_tripled_line(line: str) -> str:
    def repeated_unit(value):
        end = (value + value).find(value, 1, -1)
        return end if end >= 2 and len(value) in (end * 2, end * 3) else None

    body = line.strip()
    compact = "".join(body.split())
    if size := repeated_unit(compact):
        positions = [index for index, char in enumerate(body) if not char.isspace()]
        ends = [positions[i] for i in range(0, len(positions), size)] + [len(body)]
        pieces = [body[start:end].strip() for start, end in zip(ends, ends[1:])]
        if all(piece == pieces[0] for piece in pieces[1:]) and len(pieces[0]) > 2:
            return line[:len(line) - len(line.lstrip())] + pieces[0] + line[len(line.rstrip()):]

    def collapse(match):
        value = match[0]
        size = repeated_unit(value)
        return value[:size] if size else value

    return re.sub(r"(?<![\w-])(?:[A-Za-z]{4,}|[\u4e00-\u9fff]{4,})(?![\w-])", collapse, line)


def extract_pdf_page_text(page) -> str:
    import pymupdf as fitz

    # Omit image bytes from the dictionary. Keeping spans also avoids mixing
    # invisible overlays into PyMuPDF's layout-sorted text on hybrid pages.
    blocks = page.get_text("dict", flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES, sort=True)["blocks"]
    lines = [line["spans"] for block in blocks if block.get("type") == 0 for line in block["lines"]]
    spans = [span for line in lines for span in line]
    if (any(span.get("alpha", 255) == 0 for span in spans)
            and any(span.get("alpha", 255) > 0 and span["text"].strip() for span in spans)):
        return "\n".join("".join(span["text"] for span in line if span.get("alpha", 255) > 0)
                         for line in lines if any(span.get("alpha", 255) > 0 for span in line))
    return page.get_text(sort=True)


def _without_page_furniture(text, *, references=False):
    lines = text.split("\n")
    edge = [i for i, line in enumerate(lines) if line.strip()]
    if not edge:
        return text
    boundaries = set(edge[:3] + edge[-3:])
    return "\n".join(line for i, line in enumerate(lines)
                     if not (i in boundaries and (ROMAN_FOOTER.fullmatch(line.strip())
                            or RUNNING_HEADER.fullmatch(line.strip())
                            or (references and re.fullmatch(r"[-–— ]*\d{1,4}[-–— ]*", line.strip())))))


def _html_text(value):
    from lxml import html
    root = html.fragment_fromstring(value, create_parent="div")
    for node in root.xpath(".//script|.//style|.//iframe|.//svg|.//math"):
        node.drop_tree()
    for node in root.iter():
        if node.tag in {"p", "div", "section", "h1", "h2", "h3", "h4", "h5", "h6", "br", "li"}:
            node.tail = "\n" + (node.tail or "")
    return root.text_content()


def _complete_abstract(front, heading, ending):
    pattern = re.compile(r"^[^\S\n\f]*(?:" + heading + r")[^\S\n\f]*[:：]?[^\S\n\f]*\n?(.*?)"
                         r"^[^\S\n\f]*(?:" + ending + r")[^\S\n\f]*[:：]?[^\S\n\f]*([^\n\f]*)",
                         re.IGNORECASE | re.MULTILINE | re.DOTALL)
    for match in pattern.finditer(front):
        body = match[1].replace("\f", "").strip()
        body = re.sub(r"^(?:(?:" + heading + r")[^\S\n]*[:：]?[^\S\n]*\n\s*)+", "", body,
                      flags=re.IGNORECASE).strip()
        # Never upgrade an export preview, replacement glyphs, or a TOC dot leader.
        if len(body) >= 10 and not re.search(r"\.{3}|…|。{3}", body) and not PUA.search(body):
            paragraphs = [re.sub(r"[^\S\n]+", " ", p).strip() for p in re.split(r"\n\s*\n", body)]
            keywords = match[2].strip()
            remainder = front[match.end():].partition("\f")[0].strip()
            if (remainder and len(remainder) <= 220 and len(remainder.splitlines()) <= 3
                    and not re.search(r"[:：]|^(?:[A-Z][A-Z ]{3,}|目\s*录)$", remainder)
                    and (not keywords or keywords.endswith(tuple(";；,，、"))
                         or len(keywords) >= 55 and re.search(r"[;；,，、]", remainder))):
                keywords = " ".join((keywords + " " + remainder).split())
            return "\n\n".join(p for p in paragraphs if p), keywords
    return None, None


def _is_author_token(value):
    token = value.strip()
    if (AUTHOR_GROUP.fullmatch(token) or re.fullmatch(
        r"(?:(?:[A-Z]\.\s*)?[\u4e00-\u9fff]{2,5}[等著译编]?|et\s+al\.?)", token, re.IGNORECASE,
    )):
        return True
    words = token.split()
    return (1 <= len(words) <= 4 and all(
        re.fullmatch(r"(?:[A-ZÀ-Þ][^\W\d_]*(?:[-’'][^\W\d_]+)*|(?:[A-Z]\.?-?)+)\.?", word)
        and (len(word.rstrip(".")) == 1 or word.lower().rstrip(".") not in AUTHOR_STOPWORDS)
        for word in words))


def _period_boundary(value):
    for match in re.finditer(r"\.\s+|。\s*|\.(?=[A-Z\u4e00-\u9fff])", value):
        prefix = value[:match.start()].rstrip(".")
        if re.search(r"\bet\s+al$", prefix, re.IGNORECASE):
            return match.start() + 1, match.end()
        last = re.split(r"[\s,，;；.]", prefix)[-1]
        if len(last) > 1 and not re.fullmatch(r"[A-Z]{2,3}", last):
            return match.start(), match.end()
        # A surname followed by final initials may itself end in a period.
        author = re.split(r"[,，;；]", prefix)[-1]
        if match[0].endswith((" ", "\t")) and not re.match(r"[A-Z]\.\s+", value[match.end():]) and re.search(
            r"[^\W\d_]{2,}\s+(?:[A-Z]\.?(?:[-\s]?[A-Z]\.?)*)$", author,
        ):
            return match.start(), match.end()
    return None


def _citation_title(value, typed):
    value = value.strip()
    return value if typed else re.split(r"[,，]|\.\s+(?=[A-Z\u4e00-\u9fff])", value, maxsplit=1)[0]


def _reference_author_title(value, typed):
    if match := re.search(r"(\bet\s+al\.)(?:[.,]\s*|\s+)(?=\S)", value, re.IGNORECASE):
        return value[:match.end(1)], _citation_title(value[match.end():], typed)
    boundary = _period_boundary(value)

    # Keeping comma offsets allows the complete title to retain internal commas.
    commas = list(re.finditer(r"[,，]", value))
    if commas and (not boundary or (not typed and commas[0].start() < boundary[0])):
        start = 0
        for comma in commas:
            token = value[start:comma.start()].strip()
            if not _is_author_token(token):
                break
            start = comma.end()
            if AUTHOR_GROUP.fullmatch(token):
                break
        if start:
            return value[:start - 1], _citation_title(value[start:], typed)
    if boundary:
        return value[:boundary[0]], _citation_title(value[boundary[1]:], typed)
    return "", ""


def parse_reference(text, order):
    text = re.sub(r"([A-Za-z])-\s*\n\s*([a-z])", r"\1-\2", _clean(text))
    text = re.sub(r"\s+", " ", text).strip()
    result = {"order": order, "label": f"[{order}]", "text": text}
    # Structural parsing may fold fullwidth glyphs. Preserve the citation's
    # original text and abstract punctuation in the evidence-facing fields.
    text = unicodedata.normalize("NFKC", text)
    doi = DOI.search(text)
    if doi:
        result["doi"] = doi[0].rstrip(".,;:)]}，。；")
    arxiv = ARXIV.search(text)
    if arxiv:
        result["arxiv_id"] = arxiv[1]
    years = re.findall(r"\b(?:19|20)\d{2}\b", DOI.sub("", ARXIV.sub("", text)))
    if years:
        result["year"] = int(years[-1])
    parts = REFERENCE_TYPE.split(text, maxsplit=1)
    authors, candidate = _reference_author_title(parts[0], len(parts) > 1)
    if candidate.strip(" .。"):
        result["title"] = candidate.strip(" .。")
        result["authors"] = [v.strip() for v in re.split(r"[,，;；]", authors) if v.strip()]
    return result


def _reference_text(pages, toc):
    pages = [_without_page_furniture(page, references=True) for page in pages]
    for index, entry in enumerate(toc):
        if not REFERENCE_HEADING.fullmatch(_clean(entry["title"]).strip()):
            continue
        start = int(entry["page"])
        following = next((v for v in toc[index + 1:] if v["level"] <= entry["level"]), None)
        end = int(following["page"]) if following else len(pages)
        if not 1 <= start <= end <= len(pages):
            raise ValueError("reference_toc_page_out_of_bounds")
        selected = "\n".join(pages[start - 1:end])
        heading = REFERENCE_HEADING.search(selected)
        if heading:
            selected = selected[heading.end():]
        if following:
            # The next chapter may share a physical page with the last reference.
            boundary = re.search(r"^[^\S\n]*" + re.escape(_clean(following["title"]).strip()) + r"[^\S\n]*$",
                                 selected, re.MULTILINE) or END_SECTION.search(selected)
            if boundary:
                selected = selected[:boundary.start()]
            elif end > start:
                selected = "\n".join(pages[start - 1:end - 1])
                if heading := REFERENCE_HEADING.search(selected):
                    selected = selected[heading.end():]
        return REFERENCE_HEADING.sub("", END_SECTION.split(selected, maxsplit=1)[0])
    tail = "\n".join(pages[max(0, len(pages) * 3 // 4):])
    heading = REFERENCE_HEADING.search(tail)
    return REFERENCE_HEADING.sub("", END_SECTION.split(tail[heading.end():], maxsplit=1)[0]) if heading else ""


def _english_title(cover):
    for pattern in (
        r"(?:英文题[目名]|英文标题|English\s+Title|Title\s+in\s+English)[^\S\n]*[:：][^\S\n]*([^\n]+)",
        r"题\s*[（(]中、英文[)）]\s*目\s*[^\nA-Za-z]+([A-Z][^\n]+)",
        r"^\s*Title\s*[:：]\s*(.+?)(?=\n\s*(?:Supervisor|Candidate|Major|Research|Department|A\s+Dissertation)\b)",
    ):
        if match := re.search(pattern, cover, re.IGNORECASE | re.MULTILINE | re.DOTALL):
            if not PUA.search(match[1]):
                return " ".join(match[1].split())
    for page in cover.split("\f"):
        match = re.search(r"\bA\s+Dissertation\s+(?:Submitted|Presented)\b", page, re.IGNORECASE)
        if not match:
            continue
        title_lines = []
        for line in reversed(page[:match.start()].strip().splitlines()[-8:]):
            line = line.strip()
            if not line:
                continue
            if (not re.fullmatch(r"[A-Za-z][^\u4e00-\u9fff]*", line) or PUA.search(line)
                    or re.search(r"\b(?:university|college)\s*$|^(?:by|candidate|supervisor|major)\b",
                                 line, re.IGNORECASE)):
                break
            title_lines.append(line)
            if len(title_lines) == 4:
                break
        if title_lines:
            return " ".join(" ".join(reversed(title_lines)).split())
        # Some English covers put the degree statement above an unlabelled title.
        after = re.match(r"[^\n]*\bdegree\b[^\n]*\n\s*(.+?)(?=\n\s*(?:Supervisor|Candidate|Major)\s*[:：])",
                         page[match.end():], re.IGNORECASE | re.DOTALL)
        if after and not PUA.search(after[1]) and not re.search(r"[\u4e00-\u9fff]", after[1]):
            return " ".join(after[1].split())
    return None


def _page_texts(pages, native_pages, source_format):
    page_texts = [_clean(v.get("text", "") if isinstance(v, dict) else v) for v in pages]
    for page in native_pages:
        if source_format == "HN-A" or page.get("source") != "native_glyphs" or page.get("text_state") != "complete":
            continue
        index = page["page"] - 1
        if index < 0:
            raise ValueError("invalid_native_page")
        while len(page_texts) <= index:
            page_texts.append("")
        if not PUA.search(page.get("text", "")) and page.get("text"):
            page_texts[index] = _clean(page["text"])
    return page_texts


def extract_clean_pdf_pages(pages, *, toc=(), native_pages=(), source_format=None):
    """Return searchable text with one-based physical page addresses."""
    sections = sorted(((int(entry["page"]), entry["title"]) for entry in toc), key=lambda entry: entry[0])
    selected = []
    section_index, title = 0, None
    for page, raw in enumerate(_page_texts(pages, native_pages, source_format), 1):
        while section_index < len(sections) and sections[section_index][0] <= page:
            title = sections[section_index][1]
            section_index += 1
        text = _without_page_furniture(raw, references=True).strip()
        if text and not PUA.search(text):
            selected.append({"page": page, "section": title if title and not PUA.search(title) else None,
                             "text": text})
    return {"schema_version": 1, "pages": selected}


def extract_thesis_enrich_patch(pages=None, *, text=None, html=None, toc=(), native_pages=(),
                               source_format=None, appinfo=None, cnki_id=None, paper_id=None):
    """Return a flat Stage-4 patch; raw prose and extraction diagnostics stay out.

    ``pages`` are physical pages, in order, as strings or ``{text: ...}``.
    Native streams are used only when the probe explicitly marked them complete.
    HN-A COMPRESSTEXT is excluded regardless of what its bytes appear to contain.
    """
    patch = {"enriched_sources": ["fulltext_extract"]}
    if cnki_id is not None:
        patch["cnki_id"] = cnki_id
    if paper_id is not None:
        patch["paper_id"] = paper_id
    if pages is None:
        pages = (text if text is not None else _html_text(html or "")).split("\f")
    page_texts = _page_texts(pages, native_pages, source_format)
    first_chapter = next((int(v["page"]) for v in toc if FIRST_CHAPTER.match(_clean(v["title"]))), None)
    front_end = first_chapter - 1 if first_chapter and first_chapter > 1 else min(30, len(page_texts))
    front = "\n\f\n".join(_without_page_furniture(page) for page in page_texts[:front_end])
    abstract, keywords = _complete_abstract(front, r"摘\s*要|中文摘要", r"关\s*键\s*词")
    abstract_en, keywords_en = _complete_abstract(front, r"abstract", r"key\s*words?\b|index(?:\s+terms)?\b")
    # MinerU is an alternative complete source, never appended to a partial PDF
    # abstract. Its page-addressed text is passed by the builder when available.
    if abstract:
        patch.update(abstract=abstract, abstract_state="complete")
        if keywords:
            delimiter = r"[;；,，、]" if re.search(r"[;；,，、]", keywords) else r"\s+"
            patch["keywords"] = [v.strip(" .。") for v in re.split(delimiter, keywords) if v.strip(" .。")]
    if abstract_en:
        patch["abstract_en"] = abstract_en
        if keywords_en:
            patch["keywords_en"] = [v.strip(" .") for v in re.split(r"[;；,，]", keywords_en) if v.strip()]
    cover = "\n\f\n".join(page_texts[:min(front_end, 6)])
    if title_en := _english_title(cover):
        patch["title_en"] = title_en
    major = re.search(r"(?<![\u4e00-\u9fff])" + MAJOR_LABEL
                      + r"[^\S\n\f]*[:：]?[^\S\n\f]*(?:\n[^\S\n\f]*)?([^\s\n\f][^\n\f]*)", cover)
    if major and not PUA.search(major[1]):
        value = re.split(r"\s*(?:指导教师|导师|研究方向|答辩日期|培养单位|申请学位|" + CLC_LABEL + r")\s*[:：]?",
                         major[1], maxsplit=1)[0].strip(" :：")
        if value:
            patch["major"] = value
    clc = re.search(CLC_LABEL + r"[^\S\n]*[:：]?[^\S\n]*([^\n]+)", cover)
    if clc:
        codes = re.findall(r"(?<![A-Za-z])[A-Z]{1,3}\d+(?:\.\d+)*(?:[-/]\d+)?", unicodedata.normalize("NFKC", clc[1]))
        if codes:
            patch["clc_codes"] = list(dict.fromkeys(codes))
    selected = _reference_text(page_texts, toc)
    matches = list(re.finditer(r"^\s*[\[［]([0-9０-９]{1,4})[\]］]\s*(?=\S)", selected, re.MULTILINE))
    refs = []
    for index, match in enumerate(matches):
        body = selected[match.end():matches[index + 1].start() if index + 1 < len(matches) else len(selected)].strip()
        if body and not PUA.search(body):
            refs.append(parse_reference(body, int(match[1])))
    if not refs and appinfo:
        for i, item in enumerate(appinfo.get("note_items", []), 1):
            fields = item.get("fields", {})
            body = fields.get("text") or item.get("text", "")
            if body and not PUA.search(body):
                ref = parse_reference(body, i)
                for key in ("title", "doi", "arxiv_id"):
                    if fields.get(key):
                        ref[key] = fields[key]
                refs.append(ref)
        if refs:
            has_text = bool(set(patch) - {"cnki_id", "paper_id", "enriched_sources"})
            patch["enriched_sources"] = (["fulltext_extract"] if has_text else []) + ["c8_appinfo"]
    if refs:
        if len({v["order"] for v in refs}) != len(refs):
            raise ValueError("duplicate_reference_order")
        patch["references"] = refs
    return patch
