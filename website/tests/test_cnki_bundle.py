"""Synthetic-only CAJ-family and local reading-bundle contract tests."""
import hashlib
import io
import json
import sqlite3
import struct
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path

import pymupdf as fitz
import pytest
from lxml import html

from siftra.web.cnki_bundle import builder, converter, extractor, inspector, mineru, rendering
from siftra.web.cnki_bundle.cli import load_index, main, match_paper


def pdf_bytes(pages=3, *, toc=(), texts=()):
    with fitz.open() as pdf:
        for index in range(pages):
            page = pdf.new_page(width=240, height=320)
            if index < len(texts):
                page.insert_text((20, 30), texts[index], fontsize=9)
        if toc:
            pdf.set_toc(toc)
        return pdf.tobytes()


def toc_record(title, page, level=1):
    data = bytearray(308)
    title = title.encode("gb18030")
    data[:len(title)] = title
    page = str(page).encode()
    data[280:280 + len(page)] = page
    struct.pack_into("<i", data, 304, level)
    return bytes(data)


TOC = [("摘要", 1, 1), ("第一章 绪论", 2, 1), ("1.1 研究背景", 2, 2), ("参考文献", 3, 1)]


def container_bytes(variant, texts=None, *, toc=(), mode=2, compact=False):
    texts = texts if texts is not None else [b""] * 3
    count = len(texts)
    if variant == "CAJ":
        table = 0x114 + len(toc) * 308
        data = bytearray(table + count * 12)
        data[:4] = b"CAJ\0"
        struct.pack_into("<II", data, 0x10, count, table)
        struct.pack_into("<I", data, 0x110, len(toc))
        data[0x114:table] = b"".join(toc_record(*v) for v in toc)
        for i, text in enumerate(texts):
            struct.pack_into("<III", data, table + i * 12, len(data), len(text), i + 1)
            data.extend(text)
        return bytes(data)
    if variant == "C8":
        count_offset, table, row_size = 8, 0x50, 20
        data = bytearray(table + count * row_size)
        data[:4] = b"\xc8\0\0\0"
    elif variant == "HN-A":
        count_offset, table, row_size = 0x90, 0x15C + len(toc) * 308, 20
        data = bytearray(table + count * row_size)
        data[:8] = b"HN\0\0\x90\x01\0\0"
        struct.pack_into("<I", data, 0x158, len(toc))
        data[0x15C:table] = b"".join(toc_record(*v) for v in toc)
    else:
        count_offset, table, row_size = 0x90, 0xD8, 12 if compact else 20
        data = bytearray(table + count * row_size)
        data[:8] = b"HN\0\0\xc8\0\0\0"
        struct.pack_into("<I", data, 0x88, 0 if compact else 1)
    struct.pack_into("<II", data, count_offset, count, mode)
    for index, stream in enumerate(texts):
        struct.pack_into("<II", data, table + index * row_size, len(data), len(stream))
        data.extend(stream)
    return bytes(data)


def glyph_stream(value, mode=2):
    result = bytearray()
    for y, line in enumerate(value.split("\n"), 1):
        result.extend(struct.pack("<HH", 0x8001, y * 10))
        for x, char in enumerate(line):
            if char.isascii() and char.isalnum():
                code = 0xA000 + ord(char) + 0x80 if mode == 2 else 0xA3A0 + int(char) - 0x10 if char.isdigit() else None
                if mode == 0:
                    code = 0xA980 + ord(char) - ord("A") if char.isupper() else 0xA99A + ord(char) - ord("a") if char.islower() else 0xA3B0 + int(char)
            elif char == " ":
                code = 0xA1A1
            else:
                encoded = char.encode("gb18030")
                code = int.from_bytes(encoded, "big")
            result.extend(struct.pack("<HH", x * 10, code))
    result.extend(struct.pack("<HH", 0x8004, 0))
    return bytes(result)


def append_appinfo(data, xml):
    raw = xml.encode()
    offset = len(data)
    compressed = zlib.compress(raw)
    return data + struct.pack("<II", len(raw), len(compressed)) + compressed + f"APPINFOSIGN {offset}".encode()


def kdh_bytes(pdf):
    return b"KDH 2.00".ljust(0xFE, b"\0") + bytes(v ^ inspector.KDH_KEY[i % 6] for i, v in enumerate(pdf))


@pytest.mark.parametrize("variant", ["CAJ", "HN-A", "C8", "HN-B"])
def test_container_probe_all_pages_and_toc(variant):
    toc = TOC if variant in {"CAJ", "HN-A"} else ()
    report = inspector.inspect_bytes(container_bytes(variant, toc=toc))
    assert report["format"] == variant
    assert report["page_count"] == 3
    assert report["toc"] == [{"title": t, "page": p, "level": level} for t, p, level in toc]
    assert report["state"] == "supported"


@pytest.mark.parametrize("prefix", [b"", b"disguised caj header\0", b"a" * 1019])
def test_pdf_magic_ignores_extension_and_keeps_outlines(prefix):
    report = inspector.inspect_bytes(prefix + pdf_bytes(toc=[[1, "Intro", 2]]))
    assert report["format"] == "PDF"
    assert report["header_offset"] == len(prefix)
    assert report["toc"] == [{"title": "Intro", "page": 2, "level": 1}]


def test_pdf_kdh_decryption_and_nested_drm():
    pdf = pdf_bytes(toc=[[1, "References", 3]])
    report = inspector.inspect_bytes(kdh_bytes(pdf))
    assert report["format"] == "KDH" and report["page_count"] == 3
    assert inspector.decrypt_kdh(kdh_bytes(pdf)).rstrip() == pdf.rstrip()
    assert inspector.inspect_bytes(kdh_bytes(pdf + b"/TTKN.PubSec\n%%EOF"))["state"] == "unsupported_drm"


@pytest.mark.parametrize("data,expected", [
    (b"TEB\0" + b"opaque", "unsupported_drm"),
    (b"[TARGET]\nFILE=opaque", "descriptor_only"),
    (pdf_bytes() + b"/TTKN.PubSec", "unsupported_drm"),
    (pdf_bytes() + b"WebFastLoad\0", "unsupported_drm"),
    (b"unknown", "unsupported_format"),
])
def test_rejected_variants_have_explicit_diagnostics(data, expected):
    report = inspector.inspect_bytes(data)
    assert report["state"] == expected
    assert report["native_pages"] == []
    if expected != "unsupported_format":
        assert report["diagnostic"]["signature_hex"]


@pytest.mark.parametrize("data", [b"", b"CAJ\0", b"HN\0\0", b"HN\0\0xxxx", b"KDH 1.00", b"KDH 2.00".ljust(255, b"\0"), b"%PDF-invalid"])
def test_malformed_files_raise(data):
    with pytest.raises(inspector.ProbeError):
        inspector.inspect_bytes(data)


@pytest.mark.parametrize("record", [toc_record("标题", 0), toc_record("标题", 1, 0), toc_record("标题", 1, 3), toc_record("", 1)])
def test_toc_rejects_invalid_metadata(record):
    with pytest.raises(inspector.ProbeError):
        inspector.parse_toc_records(record, 0, 1)


def test_toc_rejects_truncation_and_hierarchy_jump():
    with pytest.raises(inspector.ProbeError, match="bounds"):
        inspector.parse_toc_records(b"\0" * 307, 0, 1)
    with pytest.raises(inspector.ProbeError, match="hierarchy"):
        inspector.parse_toc_records(toc_record("一", 1) + toc_record("二", 1, 3), 0, 2)


@pytest.mark.parametrize("variant,compact,mode", [("C8", False, 2), ("HN-B", True, 0), ("HN-B", False, 2)])
def test_native_glyph_stream_is_complete_and_untruncated(variant, compact, mode):
    text = "摘要\n" + "原生文字与测试ABC123" * 120 + "\n关键词"
    report = inspector.inspect_bytes(container_bytes(variant, [glyph_stream(text, mode)], mode=mode, compact=compact))
    page = report["native_pages"][0]
    assert page["text"] == text and page["text_state"] == "complete"


def test_legacy_hna_ocr_is_never_exposed_even_when_it_looks_readable():
    stream = b"12345678COMPRESSTEXT" + struct.pack("<I", 10) + zlib.compress(b"fake OCR")
    report = inspector.inspect_bytes(container_bytes("HN-A", [stream]))
    assert report["native_pages"][0] == {"page": 1, "text": "", "text_state": "unavailable", "source": "legacy_ocr_ignored"}
    patch = extractor.extract_thesis_enrich_patch([""], source_format="HN-A", native_pages=[
        {"page": 1, "text": "摘要\n这是伪装成完整摘要的错误旧层。\n关键词: 错误", "text_state": "complete", "source": "native_glyphs"}])
    assert "abstract" not in patch


def test_unknown_native_glyph_and_controls_mark_partial():
    report = inspector.decode_native_stream(struct.pack("<HHHH", 0, 0xFFFF, 0x9876, 0), 2)
    assert report["text_state"] == "partial" and report["unknown_records"] == 2
    assert inspector.decode_native_char(0, 0xA3C1) == "A"
    assert inspector.decode_native_char(2, 0xA0AE) == "．"


def test_appinfo_xml_full_references_and_doi():
    xml = '<Info><DOI>10.1234/example</DOI><NoteItems><Item><Title>Sample</Title><Text>Complete citation</Text></Item></NoteItems></Info>'
    report = inspector.inspect_bytes(append_appinfo(container_bytes("C8"), xml))
    assert report["appinfo"]["doi"] == "10.1234/example"
    assert report["appinfo"]["xml"] == xml
    assert report["appinfo"]["note_items"][0]["fields"]["title"] == "Sample"
    patch = extractor.extract_thesis_enrich_patch([""], appinfo=report["appinfo"])
    assert patch["references"][0]["title"] == "Sample"
    assert patch["enriched_sources"] == ["c8_appinfo"]


@pytest.mark.parametrize("xml", ['<!DOCTYPE a [<!ENTITY x SYSTEM "file:///not-readable">]><a>&x;</a>', '<a>broken'])
def test_appinfo_rejects_external_entities_and_bad_xml(xml):
    with pytest.raises(inspector.ProbeError):
        inspector.inspect_appinfo(append_appinfo(b"prefix", xml))


def test_appinfo_inflate_limit_and_bounds():
    with pytest.raises(inspector.ProbeError, match="length"):
        inspector._inflate(zlib.compress(b"text"), 3)
    with pytest.raises(inspector.ProbeError, match="limit"):
        inspector._inflate(zlib.compress(b"text"), inspector.MAX_XML + 1)
    with pytest.raises(inspector.ProbeError):
        inspector.inspect_appinfo(b"APPINFOSIGN 12345")


@pytest.fixture
def tool_config(tmp_path):
    tool = tmp_path / "caj2pdf"
    tool.write_bytes(b"synthetic executable placeholder, never executed")
    tool.chmod(0o700)
    return converter.ConverterConfig(str(tool), hashlib.sha256(tool.read_bytes()).hexdigest())


def mock_tool(monkeypatch, *, output=None, failure=None, pages=3, toc=(), version="0.8.1", format="CAJ"):
    calls = []
    def run(args, **kwargs):
        calls.append((args, kwargs))
        assert kwargs["stdin"] == subprocess.DEVNULL and 0 < kwargs["timeout"] <= 180
        assert kwargs["preexec_fn"] is converter._limits and kwargs["check"] is True
        assert kwargs["cwd"].is_dir() and kwargs["env"]["HOME"] == str(kwargs["cwd"])
        assert "HTTP_PROXY" not in kwargs["env"] and "PYTHONPATH" not in kwargs["env"]
        if args[1] == "--version":
            kwargs["stdout"].write(f"caj2pdf {version}".encode())
        elif args[1] == "inspect":
            assert args[-2:] == ["--json", "--bookmarks"]
            bookmarks = []
            for title, page, level in toc:
                assert level == 1
                bookmarks.append({"title": title, "page": page, "children": []})
            kwargs["stdout"].write(json.dumps({"format": format, "page_count": pages, "conversion_supported": True,
                                              "bookmarks": bookmarks}).encode())
        else:
            assert "--no-bundled-fonts" in args and "convert" not in args
            if failure:
                raise failure
            destination = Path(args[args.index("-o") + 1])
            assert destination.name.endswith(".part.pdf")
            destination.write_bytes(output if output is not None else pdf_bytes(pages))
        return subprocess.CompletedProcess(args, 0)
    monkeypatch.setattr(converter.subprocess, "run", run)
    return calls


def test_conversion_resource_limits(monkeypatch):
    import resource
    calls = []
    monkeypatch.setattr(resource, "setrlimit", lambda *args: calls.append(args))
    converter._limits()
    assert (resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3)) in calls


def test_restricted_convert_atomic_pdf_and_native_bookmarks(tmp_path, monkeypatch, tool_config):
    source, destination = tmp_path / "source.nh", tmp_path / "original" / "paper.pdf"
    source.write_bytes(container_bytes("CAJ", toc=[("参考文献", 3, 1)]))
    calls = mock_tool(monkeypatch, toc=[("参考文献", 3, 1)])
    report = converter.convert_file(source, destination, tool_config)
    assert report["page_count"] == 3 and len(calls) == 3
    assert not list(destination.parent.glob("cnki-convert-*"))
    with fitz.open(destination) as pdf:
        assert pdf.get_toc() == [[1, "参考文献", 3]]
    assert all(not kwargs["cwd"].exists() for _, kwargs in calls)


@pytest.mark.parametrize("failure", [subprocess.TimeoutExpired("caj2pdf", 180), subprocess.CalledProcessError(2, "caj2pdf")])
def test_failed_conversion_preserves_old_pdf_and_cleans_work(tmp_path, monkeypatch, tool_config, failure):
    source, destination = tmp_path / "source.caj", tmp_path / "paper.pdf"
    source.write_bytes(container_bytes("CAJ"))
    destination.write_bytes(b"old immutable output")
    mock_tool(monkeypatch, failure=failure)
    with pytest.raises(converter.ConversionError):
        converter.convert_file(source, destination, tool_config)
    assert destination.read_bytes() == b"old immutable output"
    assert not list(tmp_path.glob("cnki-convert-*"))


@pytest.mark.parametrize("output", [b"empty or invalid", pdf_bytes(1)])
def test_output_signature_and_page_count_gate(tmp_path, monkeypatch, tool_config, output):
    source, destination = tmp_path / "s.caj", tmp_path / "paper.pdf"
    source.write_bytes(container_bytes("CAJ"))
    mock_tool(monkeypatch, output=output)
    with pytest.raises((ValueError, converter.ConversionError)):
        converter.convert_file(source, destination, tool_config)
    assert not destination.exists()


def test_checksum_version_and_dual_probe_disagreement(tmp_path, monkeypatch, tool_config):
    source = tmp_path / "s.caj"
    source.write_bytes(container_bytes("CAJ"))
    calls = mock_tool(monkeypatch)
    with pytest.raises(converter.ConversionError, match="checksum"):
        converter.convert_file(source, tmp_path / "out.pdf", converter.ConverterConfig(tool_config.caj2pdf_bin, "0" * 64))
    assert not calls
    mock_tool(monkeypatch, version="0.9.0")
    with pytest.raises(converter.ConversionError, match="version"):
        converter.convert_file(source, tmp_path / "out.pdf", tool_config)
    mock_tool(monkeypatch, pages=2)
    with pytest.raises(converter.ConversionError, match="disagreement"):
        converter.convert_file(source, tmp_path / "out.pdf", tool_config)


@pytest.mark.parametrize("payload", [b"TEB\0", b"[TARGET]", pdf_bytes() + b"/TTKN.PubSec"])
def test_drm_rejected_before_any_external_process(tmp_path, monkeypatch, tool_config, payload):
    source = tmp_path / "source"
    source.write_bytes(payload)
    monkeypatch.setattr(converter.subprocess, "run", lambda *a, **kw: pytest.fail("must never execute DRM input"))
    with pytest.raises(converter.ConversionError):
        converter.convert_file(source, tmp_path / "out.pdf", tool_config)


@pytest.mark.parametrize("kdh", [False, True])
def test_direct_pdf_and_kdh_need_no_converter(tmp_path, kdh):
    source, destination = tmp_path / "misnamed.nh", tmp_path / "paper.pdf"
    original = pdf_bytes(toc=[[1, "Intro", 1]])
    source.write_bytes(kdh_bytes(original) if kdh else b"prefix" + original)
    result = converter.convert_file(source, destination)
    assert result["page_count"] == 3 and destination.read_bytes() == original


@pytest.mark.parametrize("kdh", [False, True])
def test_configured_converter_skips_inspect_for_direct_formats(tmp_path, monkeypatch, tool_config, kdh):
    def forbidden(*_args, **_kwargs):
        pytest.fail("direct conversion must not invoke caj2pdf")

    monkeypatch.setattr(converter, "_run", forbidden)
    toc = [[1, "Intro", 1]]
    source, out = tmp_path / "source.bin", tmp_path / "converted.pdf"
    original = pdf_bytes(1, toc=toc)
    source.write_bytes(kdh_bytes(original) if kdh else original)
    result = converter.convert_file(source, out, tool_config)
    assert result["tool_probe"] is None and result["deshelled"] is False
    assert inspector.inspect_file(source)["toc"] == [{"level": 1, "title": "Intro", "page": 1}]
    assert out.read_bytes() == original


@pytest.mark.parametrize("kdh", [False, True])
def test_direct_conversion_removes_empty_password_encryption(tmp_path, monkeypatch, tool_config, kdh):
    def forbidden(*_args, **_kwargs):
        pytest.fail("direct conversion must not invoke caj2pdf")

    monkeypatch.setattr(converter, "_run", forbidden)
    toc = [[1, "Intro", 1]]
    encrypted = tmp_path / "encrypted.pdf"
    with fitz.open(stream=pdf_bytes(1, toc=toc, texts=["Preserve this text"]), filetype="pdf") as document:
        document.save(encrypted, encryption=fitz.PDF_ENCRYPT_AES_128, owner_pw="owner", user_pw="")
    with fitz.open(encrypted) as document:
        assert not document.needs_pass
        assert document.xref_get_key(-1, "Encrypt")[0] != "null"
    source = tmp_path / "source.bin"
    original = encrypted.read_bytes()
    source.write_bytes(kdh_bytes(original) if kdh else original)
    out = tmp_path / "converted.pdf"
    result = converter.convert_file(source, out, tool_config)
    assert result["tool_probe"] is None and result["deshelled"] is True
    with fitz.open(out) as document:
        assert document.is_encrypted is False
        assert document.xref_get_key(-1, "Encrypt")[0] == "null"
        assert document.get_toc() == toc
        assert document[0].get_text().strip() == "Preserve this text"


def test_caj_stub_sanitization_preserves_header_offsets_and_newlines():
    prefix = b"\r\n842 0 obj\r<< /Payload (preserved) >>\rendobj\n"
    stub = b"832 0 obj\r<\r\n"
    suffix = b"843 0 obj\r<< >>\rendobj\n"
    data = container_bytes("CAJ", [prefix + stub + suffix], toc=TOC[:1])
    result = converter._sanitize_caj_aborted_objects(data)
    assert len(result) == len(data)
    assert result[:-len(stub + suffix)] == data[:-len(stub + suffix)]
    assert result.endswith(b"         \r \r\n" + suffix)
    assert inspector.inspect_bytes(result)["toc"] == inspector.inspect_bytes(data)["toc"]


def test_source_changed_guard(tmp_path):
    source = tmp_path / "source.pdf"
    source.write_bytes(pdf_bytes())
    with pytest.raises(converter.ConversionError, match="source_changed"):
        converter.convert_file(source, tmp_path / "out.pdf", probe={"sha256": "stale"})


def test_doctor_checks_system_fonts_and_tool(tmp_path, monkeypatch, tool_config):
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    for name in ("NotoSerifCJK-Regular.ttc", "DejaVuSans.ttf"):
        (fonts / name).touch()
    mock_tool(monkeypatch)
    config = converter.ConverterConfig(tool_config.caj2pdf_bin, tool_config.caj2pdf_sha256, (str(fonts),))
    assert converter.doctor(config)["ready"]
    assert not converter.doctor()["ready"]


ZH_ABSTRACT = "本文研究可复现的集成电路分析方法，并给出完整的实验结果。" * 95
EN_ABSTRACT = "This thesis develops a reproducible circuit analysis method with complete results. " * 80
FRONT = ("中图分类号: TN432; TN722.3\n学科专业: 微电子学与固体电子学\n英文题目: Reproducible Circuit Analysis\n"
         "摘 要\n" + ZH_ABSTRACT + "\n关键词: 集成电路；分析\nABSTRACT\n" + EN_ABSTRACT + "\nKey words: circuits; analysis\n")


def test_complete_bilingual_abstracts_metadata_and_toc_reference_interval():
    pages = [FRONT, "第一章 绪论\n[99] Body citation is not a reference", "参考文献\n[1] 张三. 测试标题[J]. 2022.\n跨行原文 DOI:10.1234/test.\n", "[2] Authors. Another title[J]. 2024. arXiv:2401.01234\n", "致谢\n[77] Must not leak into references"]
    toc = [{"title": "第一章 绪论", "page": 2, "level": 1}, {"title": "参考文献", "page": 3, "level": 1}, {"title": "致谢", "page": 5, "level": 1}]
    patch = extractor.extract_thesis_enrich_patch(pages, toc=toc, cnki_id="CDFD:fixture", paper_id=9)
    assert patch["abstract"] == ZH_ABSTRACT and patch["abstract_state"] == "complete"
    assert patch["abstract_en"] == EN_ABSTRACT.strip()
    assert patch["title_en"] == "Reproducible Circuit Analysis"
    assert patch["major"] == "微电子学与固体电子学"
    assert patch["clc_codes"] == ["TN432", "TN722.3"]
    assert patch["keywords_en"] == ["circuits", "analysis"]
    assert [v["order"] for v in patch["references"]] == [1, 2]
    assert patch["references"][0]["doi"] == "10.1234/test"
    assert patch["references"][0]["title"] == "测试标题"
    assert patch["references"][1]["arxiv_id"] == "2401.01234"
    assert patch["references"][1]["year"] == 2024


@pytest.mark.parametrize("body", ["不完整的摘要预览文字...", "含有旧文字\ue78f\ue792的错误摘要", "正文存在替换字符\ufffd导致内容不可靠"])
def test_abstract_preview_pua_replacement_never_upgrades(body):
    patch = extractor.extract_thesis_enrich_patch(text="摘要\n" + body + "\n关键词: 示例")
    assert "abstract_state" not in patch and "abstract" not in patch


def test_missing_keyword_terminator_never_marks_complete():
    assert "abstract" not in extractor.extract_thesis_enrich_patch(text="摘要\n" + ZH_ABSTRACT)


def test_native_complete_pages_feed_extractor_but_partial_pages_do_not():
    native = [{"page": 1, "source": "native_glyphs", "text_state": "complete", "text": FRONT}]
    assert extractor.extract_thesis_enrich_patch([""], native_pages=native, source_format="C8")["abstract"] == ZH_ABSTRACT
    native[0]["text_state"] = "partial"
    assert "abstract" not in extractor.extract_thesis_enrich_patch([""], native_pages=native, source_format="C8")


def test_reference_fallback_only_searches_last_quarter():
    pages = ["参考文献\n[88] Fake table of contents"] + ["body"] * 6 + ["参考文献\n[1] Author. End reference[J]. 2020.\n致谢\n[2] Not a reference"]
    assert [v["order"] for v in extractor.extract_thesis_enrich_patch(pages)["references"]] == [1]


def test_reference_same_page_end_and_nested_next_heading():
    pages = ["参考文献\n[1] Author. Complete title[J]. 2022.\n致谢\n[2] Wrong"]
    toc = [{"title": "参考文献", "page": 1, "level": 1}, {"title": "参考条目说明", "page": 1, "level": 2}, {"title": "致谢", "page": 1, "level": 1}]
    assert len(extractor.extract_thesis_enrich_patch(pages, toc=toc)["references"]) == 1


def test_toc_fusion_uses_native_levels_neighbour_pages_and_existing_anchors():
    root = html.fragment_fromstring('<article><h1 id="s1" data-page="2">第一章 绪论</h1><h1 id="wrong" data-page="2">图1 标题</h1><h1 id="s2" data-page="3">1.1 研究背景</h1></article>')
    toc = rendering.fuse_toc(root, [{"title": "第一章 绪论", "page": 2, "level": 1}, {"title": "1.1 研究背景", "page": 2, "level": 2}, {"title": "参考文献", "page": 10, "level": 1}])
    assert [v["level"] for v in toc] == [1, 2, 1]
    assert [v["alignment"] for v in toc] == ["page_and_title", "page_and_title", "native_anchor"]
    assert root.xpath(".//h2")[0].text == "1.1 研究背景"
    assert all(len(root.xpath('.//*[@id="' + v["id"] + '"]')) == 1 for v in toc)


def test_rendering_crops_300dpi_math_citations_and_sanitizes_tables(tmp_path):
    pdf = tmp_path / "source.pdf"
    pdf.write_bytes(pdf_bytes(1))
    blocks = [{"type": "text", "text": "Chapter", "text_level": 1, "page_idx": 0},
              {"type": "text", "text": r'A formula $\alpha+1$ and [7] <script>bad</script>', "page_idx": 0},
              {"type": "image", "page_idx": 0, "bbox": [0, 0, 500, 500]},
              {"type": "table", "table_body": '<table onclick="bad()"><tr><td>Safe<script>bad()</script><img src="x" onerror="bad()"></td></tr></table>', "page_idx": 0}]
    body, toc, assets, pages = rendering.render_blocks(blocks, pdf, tmp_path, tmp_path / "assets")
    root = html.fromstring(body)
    assert not root.xpath(".//script|.//*[@onclick]|.//*[@onerror]")
    assert root.xpath('.//span[@class="doc-math"]')[0].get("data-copy-tex") == r"\alpha+1"
    assert root.xpath('.//a[@data-citation-order="7"]')
    assert toc[0]["title"] == "Chapter" and pages[0].startswith("Chapter")
    assert assets[0]["dpi"] == 300 and assets[0]["width"] == 500
    assert assets[0]["height"] in {666, 667}


@pytest.mark.parametrize("bad", [{"bbox": [-1, 0, 500, 500], "page_idx": 0}, {"bbox": [0, 0, 500, 500], "page_idx": 5}, {"img_path": "../outside.png"}, {}])
def test_bad_asset_inputs_fail_instead_of_creating_broken_html(tmp_path, bad):
    pdf = tmp_path / "source.pdf"
    pdf.write_bytes(pdf_bytes(1))
    with pytest.raises((mineru.MinerUError, FileNotFoundError)):
        rendering.render_blocks([dict(bad, type="image")], pdf, tmp_path, tmp_path / "assets")


def test_bundle_without_mineru_preserves_original_and_enriches(tmp_path):
    source = tmp_path / "filename.nh"
    pdf = pdf_bytes(3, toc=[[1, "References", 3]], texts=["ABSTRACT\nA complete synthetic abstract for extraction.\nKeywords: circuits; tests", "body", "References\n[1] Author. A complete title[J]. 2020."])
    source.write_bytes(b"prefix" + pdf)
    result = builder.build_bundle(source, tmp_path / "raw", {"cnki_id": "CDFD:fixture", "paper_id": 7})
    target = Path(result["bundle"])
    assert (target / "original/source.pdf").read_bytes() == b"prefix" + pdf
    assert (target / "original/paper.pdf").read_bytes() == pdf
    manifest = result["manifest"]
    assert manifest["resources"]["pdf"]["state"] == "ready" and manifest["reading_state"] == "not_configured"
    assert manifest["toc_count"] == 1
    patch = json.loads(Path(result["enrich_patch"]).read_text())
    assert patch["abstract_en"] == "A complete synthetic abstract for extraction."
    assert patch["references"][0]["title"] == "A complete title"
    again = builder.build_bundle(source, tmp_path / "raw", {"cnki_id": "CDFD:fixture", "paper_id": 7})
    assert again["manifest"] == manifest


def mineru_fixture(directory, blocks):
    directory.mkdir()
    (directory / "content_list.json").write_text(json.dumps(blocks, ensure_ascii=False), encoding="utf-8")
    return directory


def test_bundle_import_mineru_versioned_toc_and_patch(tmp_path):
    source = tmp_path / "source.pdf"
    source.write_bytes(pdf_bytes(3, toc=[[1, "Chapter", 2], [2, "Background", 2]]))
    output = mineru_fixture(tmp_path / "mineru", [
        {"type": "text", "page_idx": 0, "text": FRONT},
        {"type": "text", "page_idx": 1, "text": "Chapter", "text_level": 1},
        {"type": "text", "page_idx": 1, "text": "Background", "text_level": 1},
        {"type": "image", "page_idx": 2, "bbox": [0, 0, 500, 500]}])
    result = builder.build_bundle(source, tmp_path / "raw", {"cnki_id": "CMFD:fixture", "paper_id": 8}, mineru_output=output)
    manifest, target = result["manifest"], Path(result["bundle"])
    derived = target / "derived" / manifest["active_render_id"]
    document = json.loads((derived / "document.json").read_text())
    assert document["state"] == "ready" and document["assets_ready"] == 1
    assert [v["level"] for v in document["toc"]] == [1, 2]
    assert json.loads(Path(result["enrich_patch"]).read_text())["abstract"] == ZH_ABSTRACT
    assert "version=" + document["version"] in (derived / "content.html").read_text()
    old_version = document["version"]
    fallback = builder.build_bundle(source, tmp_path / "raw", {"cnki_id": "CMFD:fixture", "paper_id": 8})
    assert fallback["manifest"]["active_render_id"] != old_version
    assert derived.exists()
    restored = builder.build_bundle(source, tmp_path / "raw", {"cnki_id": "CMFD:fixture", "paper_id": 8}, mineru_output=output)
    assert restored["manifest"]["active_render_id"] == old_version
    assert restored["manifest"]["reading_state"] == "ready"


def test_bundle_failure_preserves_success_and_forbids_conflicting_source(tmp_path):
    source = tmp_path / "s.pdf"
    source.write_bytes(pdf_bytes())
    result = builder.build_bundle(source, tmp_path / "raw", {"cnki_id": "CDFD:fixture"})
    manifest_path = Path(result["bundle"]) / "manifest.json"
    before = manifest_path.read_bytes()
    broken = mineru_fixture(tmp_path / "bad", [{"type": "image"}])
    with pytest.raises(mineru.MinerUError):
        builder.build_bundle(source, tmp_path / "raw", {"cnki_id": "CDFD:fixture"}, mineru_output=broken)
    assert manifest_path.read_bytes() == before
    source.write_bytes(pdf_bytes(2))
    with pytest.raises(ValueError, match="conflict"):
        builder.build_bundle(source, tmp_path / "raw", {"cnki_id": "CDFD:fixture"})
    assert manifest_path.read_bytes() == before


def test_bundle_paths_and_symlinks_are_confined(tmp_path):
    assert builder.safe_item_key("../attack").startswith("item-")
    assert builder.safe_item_key("10.1234/d.cnki.example").startswith("item-")
    source = tmp_path / "s.pdf"
    source.write_bytes(pdf_bytes())
    raw, outside = tmp_path / "raw", tmp_path / "outside"
    raw.mkdir()
    outside.mkdir()
    (raw / "papers").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="escape"):
        builder.build_bundle(source, raw, {"cnki_id": "CDFD:fixture"})
    assert not list(outside.iterdir())


def test_bundle_keeps_catalog_fingerprint_identity_as_reader_namespace(tmp_path):
    from siftra.web.cnki_resources import LocalBundleProvider

    source = tmp_path / "source.pdf"
    source.write_bytes(pdf_bytes(1))
    root = tmp_path / "raw"
    paper = {"cnki_id": "CNKI:0123456789abcdef0123", "db_code": "CDFD", "paper_id": 1}
    built = builder.build_bundle(source, root, paper)
    assert Path(built["bundle"]).parent.name == "CNKI"
    assert LocalBundleProvider(root).summary(paper)["resources"]["pdf"]["state"] == "ready"
    with pytest.raises(ValueError, match="cnki_db_code_mismatch"):
        builder.build_bundle(source, root, {**paper, "cnki_id": "CMFD:fixture"})


def zip_bytes(files):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for path, value in files.items():
            archive.writestr(path, value)
    return stream.getvalue()


@pytest.mark.parametrize("name", ["../escape", "/absolute", "images\\escape", "file:stream"])
def test_mineru_zip_traversal_rejected(tmp_path, name):
    with pytest.raises(mineru.MinerUError, match="unsafe"):
        mineru.safe_unpack(io.BytesIO(zip_bytes({name: "bad"})), tmp_path / "out")


class Response:
    def __init__(self, value=None, content=b"", status=200):
        self.value, self.content, self.status_code = value, content, status
    def json(self):
        return self.value
    def iter_content(self, size):
        yield self.content
    def close(self):
        pass
    def __enter__(self):
        return self
    def __exit__(self, *args):
        self.close()


class TaskSession:
    def __init__(self, *, state="completed", external=False, version="4.1.3"):
        self.calls, self.state, self.external, self.version = [], state, external, version
    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        api = "https://mineru.example"
        if method == "POST":
            return Response({"task_id": "job-test", "status": "waiting-file", "files": [
                {"file_id": "file-test", "status": "waiting-file", "upload": {"url": api + "/upload", "headers": {}}}]}, status=202)
        if method == "PUT":
            assert kwargs["data"].read(5) == b"%PDF-"
            return Response()
        if url == api + "/v1/tasks/job-test":
            return Response({"status": self.state, "files": [{"file_id": "file-test", "status": self.state,
                "parse": {"parser_version": self.version},
                "result_url": ("https://storage.example" if self.external else api) + "/result"}]})
        return Response(content=zip_bytes({"content_list.json": '[{"type":"text","text":"complete","page_idx":0}]'}))


@pytest.mark.parametrize("version", ["4.1.3", "4.2.3"])
def test_mineru_tasks_upload_poll_zip_and_secret_boundary(tmp_path, version):
    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(pdf_bytes())
    session = TaskSession(external=True, version=version)
    result = mineru.fetch_output(pdf, tmp_path / "output", {"endpoint": "https://mineru.example", "api_key": "synthetic-token",
                                  "allowed_origins": ["https://storage.example"]}, session=session, sleep=lambda _: None)
    assert result["parser_version"] == version
    assert (tmp_path / "output/content_list.json").exists()
    assert session.calls[0][2]["json"]["output_formats"] == ["default"]
    assert "Authorization" not in session.calls[-1][2]["headers"]
    assert all(call[2]["allow_redirects"] is False for call in session.calls)
    assert all(call[2]["timeout"] <= 30 for call in session.calls)


def test_mineru_failed_and_timeout_do_not_report_ready(tmp_path):
    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(pdf_bytes())
    with pytest.raises(mineru.MinerUError, match="failed"):
        mineru.fetch_output(pdf, tmp_path / "out", {"endpoint": "https://mineru.example"}, session=TaskSession(state="failed"), sleep=lambda _: None)
    ticks = iter([0, 0, 0, 901])
    with pytest.raises(mineru.MinerUError, match="timeout"):
        mineru.fetch_output(pdf, tmp_path / "out", {"endpoint": "https://mineru.example"}, session=TaskSession(state="running"), clock=lambda: next(ticks), sleep=lambda _: None)
    queued_ticks = iter([0, 0, 0, 901])
    with pytest.raises(mineru.MinerUError, match="timeout"):
        mineru.fetch_output(pdf, tmp_path / "out", {"endpoint": "https://mineru.example"}, session=TaskSession(state="queued"), clock=lambda: next(queued_ticks), sleep=lambda _: None)


def test_current_structured_content_and_markdown_import(tmp_path):
    structured = tmp_path / "structured"
    structured.mkdir()
    (structured / "structured_content.json").write_text(json.dumps({"pages": [{"page_idx": 0, "blocks": [
        {"type": "heading", "content": "Chapter", "level": 2}, {"type": "text", "content": FRONT}]}], "is_full_document": True}))
    blocks, _, info = mineru.read_output(structured)
    assert blocks[0]["text_level"] == 2 and blocks[1]["text"] == FRONT
    assert info["format"] == "structured_content"
    markdown = tmp_path / "md"
    markdown.mkdir()
    (markdown / "markdown.md").write_text("# Chapter\n\n" + FRONT)
    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(pdf_bytes())
    result = builder.build_bundle(pdf, tmp_path / "raw", {"cnki_id": "CDFD:fixture"}, mineru_output=markdown)
    assert json.loads(Path(result["enrich_patch"]).read_text())["abstract"] == ZH_ABSTRACT


def test_paper_matching_filename_doi_title_ambiguous_and_explicit():
    record = {"cnki_id": "CDFD:fixture.nh", "kns_filename": "fixture.nh", "doi": "10.1234/d.cnki.example.2024.000001", "title": "合成论文标题", "author": "甲"}
    for name, selectors in [("fixture.nh", {}), ("unknown.pdf", {"doi": record["doi"]}), ("合成论文标题_甲.pdf", {}), ("x.pdf", {"title": record["title"]})]:
        assert match_paper([record], name, **selectors) == record
    with pytest.raises(ValueError, match="ambiguous"):
        match_paper([record, dict(record)], "fixture.nh")
    with pytest.raises(ValueError, match="not_found"):
        match_paper([record], "unmatched.pdf")


def test_cli_ingest_one_command_and_sanitized_errors(tmp_path, capsys):
    source, raw = tmp_path / "fixture.pdf", tmp_path / "raw"
    source.write_bytes(pdf_bytes())
    assert main(["ingest-file", str(source), "--raw-root", str(raw), "--cnki-id", "CDFD:fixture"]) == 0
    assert Path(json.loads(capsys.readouterr().out)["enrich_patch"]).exists()
    assert main(["ingest-file", str(source), "--raw-root", str(raw)]) == 1
    assert json.loads(capsys.readouterr().err)["error"] == "catalog_or_explicit_identity_required"
    source.write_bytes(b"TEB\0")
    assert main(["ingest-file", str(source), "--raw-root", str(raw), "--cnki-id", "CDFD:another"]) == 1
    assert json.loads(capsys.readouterr().err)["error"] == "unsupported_drm"


def test_local_index_identity_and_readonly_matching(tmp_path):
    path = tmp_path / "index.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE identity(database_id TEXT)")
        db.execute("INSERT INTO identity VALUES ('synthetic-id')")
        db.execute("CREATE TABLE documents(id INTEGER, cnki_id TEXT, document TEXT, deleted INTEGER)")
        db.execute("INSERT INTO documents VALUES (1, ?, ?, 0)", ("CDFD:fixture.nh", json.dumps({"cnki_id": "CDFD:fixture.nh"})))
        db.execute("INSERT INTO documents VALUES (2, ?, ?, 0)", ("CMFD:other.nh", "{broken-json"))
    before = path.read_bytes()
    assert load_index(path, "synthetic-id", paper_id=1) == [{"cnki_id": "CDFD:fixture.nh", "paper_id": 1}]
    assert load_index(path, "synthetic-id", cnki_id="CDFD:fixture.nh") == [{"cnki_id": "CDFD:fixture.nh", "paper_id": 1}]
    assert path.read_bytes() == before
    with pytest.raises(ValueError, match="identity"):
        load_index(path, "wrong-id")


def test_real_child_limits_clean_environment_and_closed_stdin(tmp_path, monkeypatch):
    script = tmp_path / "synthetic-tool"
    script.write_text("#!" + sys.executable + "\n" +
                      "import json, os, resource, sys\n"
                      "print(json.dumps({'limits':resource.getrlimit(resource.RLIMIT_AS),"
                      "'stdin':sys.stdin.read(),'secret':os.environ.get('CNKI_SYNTHETIC_SECRET'),"
                      "'cwd':os.getcwd()}))\n")
    script.chmod(0o700)
    monkeypatch.setenv("CNKI_SYNTHETIC_SECRET", "must-not-reach-child")
    payload = json.loads(converter._run(converter.ConverterConfig(str(script)), [], tmp_path))
    assert payload["limits"] == [2 * 1024**3] * 2
    assert payload["stdin"] == "" and payload["secret"] is None
    assert payload["cwd"] == str(tmp_path)


def test_module_cli_entrypoint_uses_own_website_package(tmp_path):
    source = tmp_path / "source.pdf"
    source.write_bytes(pdf_bytes(1))
    result = subprocess.run([sys.executable, "-m", "siftra.web.cnki_bundle", "ingest-file", str(source),
                             "--raw-root", str(tmp_path / "raw"), "--cnki-id", "CDFD:module-fixture"],
                            capture_output=True, text=True, timeout=30, check=True)
    assert json.loads(result.stdout)["manifest"]["page_count"] == 1


def test_abstract_spanning_physical_pages_is_not_clipped():
    first, second = ZH_ABSTRACT[:1100], ZH_ABSTRACT[1100:]
    patch = extractor.extract_thesis_enrich_patch(["摘要\n" + first, second + "\n关键词: 保真", "第一章 正文"],
                                                 toc=[{"title": "第一章 正文", "page": 3, "level": 1}])
    assert patch["abstract"].replace("\n", "") == ZH_ABSTRACT
    assert patch["abstract_state"] == "complete"


def test_online_builder_uses_900s_400page_configuration(tmp_path, monkeypatch):
    source = tmp_path / "p.pdf"
    source.write_bytes(pdf_bytes(3))
    calls = []
    def fetch(pdf, out, config):
        calls.append(config)
        mineru_fixture(out, [{"type": "text", "text": FRONT, "page_idx": 0}])
        return {"parser_version": "4.1.3", "task_id": "synthetic"}
    monkeypatch.setattr(builder, "fetch_output", fetch)
    config = {"endpoint": "https://mineru.example", "poll_budget": 900, "max_pages": 400}
    result = builder.build_bundle(source, tmp_path / "raw", {"cnki_id": "CDFD:online"}, mineru_config=config)
    assert result["manifest"]["reading_state"] == "ready" and calls == [config]
    with pytest.raises(mineru.MinerUError, match="page_limit"):
        builder.build_bundle(source, tmp_path / "raw", {"cnki_id": "CDFD:too-long"}, mineru_config=dict(config, max_pages=2))
    assert calls == [config]


def test_empty_page_counts_and_oob_toc_are_rejected(tmp_path, monkeypatch, tool_config):
    for kind in ("CAJ", "C8", "HN-A", "HN-B"):
        with pytest.raises(inspector.ProbeError, match="empty"):
            inspector.inspect_bytes(container_bytes(kind, []))
    source = tmp_path / "s.caj"
    source.write_bytes(container_bytes("CAJ", toc=[("Bad", 99, 1)]))
    mock_tool(monkeypatch, toc=[("Bad", 99, 1)])
    with pytest.raises(converter.ConversionError, match="toc_page"):
        converter.convert_file(source, tmp_path / "out.pdf", tool_config)
    mock_tool(monkeypatch, toc=[("Other", 1, 1)])
    with pytest.raises(converter.ConversionError, match="toc_disagreement"):
        converter.convert_file(source, tmp_path / "out.pdf", tool_config)
    mock_tool(monkeypatch, format="HN")
    with pytest.raises(converter.ConversionError, match="format_disagreement"):
        converter.convert_file(source, tmp_path / "out.pdf", tool_config)


def test_expired_conversion_deadline_fails_before_launch(tmp_path, tool_config, monkeypatch):
    monkeypatch.setattr(converter.time, "monotonic", lambda: 1000)
    monkeypatch.setattr(converter.subprocess, "run", lambda *a, **k: pytest.fail("expired process must not start"))
    with pytest.raises(converter.ConversionError, match="timeout"):
        converter._run(tool_config, [], tmp_path, deadline=999)


def test_mineru_import_refuses_symlinks_multiple_outputs_and_partial_document(tmp_path):
    root = tmp_path / "output"
    root.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text("[]")
    symlink = root / "content_list.json"
    symlink.symlink_to(outside)
    with pytest.raises(mineru.MinerUError, match="unsafe"):
        mineru.read_output(root)
    symlink.unlink()
    for name in ("a_content_list.json", "b_content_list.json"):
        (root / name).write_text("[]")
    with pytest.raises(mineru.MinerUError, match="ambiguous"):
        mineru.read_output(root)
    (root / "structured_content.json").write_text('{"is_full_document":false,"pages":[]}')
    with pytest.raises(mineru.MinerUError, match="partial"):
        mineru.read_output(root)


def test_imported_raster_and_markdown_math(tmp_path):
    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(pdf_bytes(1))
    image = tmp_path / "image.png"
    with fitz.open(pdf) as doc:
        doc[0].get_pixmap().save(image)
    blocks = [{"type": "markdown", "text": "# Title\n\n$$\nE=mc^2\n$$\n\n![A figure](image.png)\n\nText"}]
    body, toc, assets, _ = rendering.render_blocks(blocks, pdf, tmp_path, tmp_path / "assets")
    assert toc[0]["title"] == "Title" and assets[0]["width"] == 240
    assert html.fromstring(body).xpath('.//span[@data-copy-tex="E=mc^2"]')
    assert (tmp_path / "assets/fig_0001.png").read_bytes().startswith(b"\x89PNG")
    image.write_text('<svg onload="bad()"/>')
    with pytest.raises(mineru.MinerUError, match="signature"):
        rendering.render_blocks([{"type": "image", "img_path": "image.png"}], pdf, tmp_path, tmp_path / "bad-assets")


def test_mineru_unapproved_origin_and_bad_budget(tmp_path):
    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(pdf_bytes())
    with pytest.raises(mineru.MinerUError, match="origin"):
        mineru.fetch_output(pdf, tmp_path / "out", {"endpoint": "https://mineru.example"}, session=TaskSession(external=True), sleep=lambda _: None)
    with pytest.raises(mineru.MinerUError, match="budget"):
        mineru.fetch_output(pdf, tmp_path / "out", {"endpoint": "https://mineru.example", "poll_budget": 901})


def test_cli_config_catalog_doi_and_doctor(tmp_path, monkeypatch, tool_config, capsys):
    source = tmp_path / "other.pdf"
    source.write_bytes(pdf_bytes(1))
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"records": [{"cnki_id": "CDFD:matched", "doi": "10.1234/d.cnki.example.2024.000001"}]}))
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"raw_root": str(tmp_path / "raw"), "catalog_path": str(catalog)}))
    assert main(["--config", str(config), "ingest-file", str(source), "--doi", "10.1234/d.cnki.example.2024.000001", "--paper-id", "42"]) == 0
    assert json.loads(capsys.readouterr().out)["manifest"]["paper_id"] == 42
    monkeypatch.setattr("siftra.web.cnki_bundle.cli.doctor", lambda _: {"ready": True})
    assert main(["doctor", "--config", str(config)]) == 0
    assert json.loads(capsys.readouterr().out)["ready"] is True


def test_render_hash_corruption_is_never_reused(tmp_path):
    source = tmp_path / "s.pdf"
    source.write_bytes(pdf_bytes())
    result = builder.build_bundle(source, tmp_path / "raw", {"cnki_id": "CDFD:fixture"})
    Path(result["enrich_patch"]).write_text("tampered")
    with pytest.raises(ValueError, match="render_corrupt"):
        builder.build_bundle(source, tmp_path / "raw", {"cnki_id": "CDFD:fixture"})


def test_reference_author_initials_and_identifier_year_do_not_corrupt_metadata():
    ref = extractor.parse_reference("J. Smith, A. Doe. Complete circuit analysis[J]. Journal, 2022. DOI:10.1234/d.cnki.example.2024.000001", 1)
    assert ref["title"] == "Complete circuit analysis"
    assert ref["authors"] == ["J. Smith", "A. Doe"]
    assert ref["year"] == 2022


def test_native_ascii_punctuation_and_fullwidth_reference_structure():
    assert inspector.decode_native_char(2, 0xA0DB) == "["
    assert inspector.decode_native_char(2, 0xA0DD) == "]"
    patch = extractor.extract_thesis_enrich_patch(text="参考文献\n［１］ 张三． 完整标题［Ｊ］． 2022．")
    assert patch["references"][0]["title"] == "完整标题"
    assert patch["references"][0]["text"] == "张三． 完整标题［Ｊ］． 2022．"


def test_appinfo_citations_and_ocr_abstract_both_retain_attribution(tmp_path, monkeypatch, tool_config):
    source = tmp_path / "source.caj"
    source.write_bytes(append_appinfo(container_bytes("C8"), '<Info><NoteItems><Item><Title>Reference</Title><Text>A complete citation</Text></Item></NoteItems></Info>'))
    mock_tool(monkeypatch, format="C8")
    output = mineru_fixture(tmp_path / "mineru", [{"type": "text", "text": FRONT, "page_idx": 0}])
    result = builder.build_bundle(source, tmp_path / "raw", {"cnki_id": "CDFD:fixture"}, converter_config=tool_config, mineru_output=output)
    patch = json.loads(Path(result["enrich_patch"]).read_text())
    assert patch["abstract"] == ZH_ABSTRACT
    assert patch["references"][0]["title"] == "Reference"
    assert set(patch["enriched_sources"]) == {"fulltext_extract", "c8_appinfo"}


def test_visible_vector_text_excludes_hidden_overlays_but_ocr_only_survives():
    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((20, 30), "Visible")
        page.insert_text((20, 30), "Hidden", render_mode=3)
        page.insert_text((20, 30), "Hidden", render_mode=3)
        ocr = pdf.new_page()
        ocr.insert_text((20, 30), "OCR only", render_mode=3)
        assert extractor.extract_pdf_page_text(pdf[0]).strip() == "Visible"
        assert extractor.extract_pdf_page_text(pdf[1]).strip() == "OCR only"
    assert extractor._dedup_tripled_line("WithWithWith improved results") == "With improved results"
    assert extractor._dedup_tripled_line("测试文本测试文本测试文本") == "测试文本"


def test_calibrated_legacy_cover_and_multipage_abstract():
    patch = extractor.extract_thesis_enrich_patch([
        "分类号 TN2 密级：公开\n申请学位 博士   学科、专业 物理电子学 导师：某某\n"
        "Fixture University\nA Waveguide Research Thesis\nfor Optical Systems\nA Dissertation Submitted to",
        "示例大学博士学位论文\n摘 要\n\n摘 要\n这是足够完整的中文摘要正文。\nI",
        "示例大学博士学位论文\n这一段在下一页继续。\n关键词：光波导 激光扫描\nII",
        "ABSTRACT\n\nABSTRACT\nThis abstract has enough text.\nIII",
        "It also spans multiple pages.\nIndex: optical waveguides; optical phased arrays; "
        "scanning and beam\npropagation; diffraction analysis\nIV",
    ])
    assert patch["abstract"] == "这是足够完整的中文摘要正文。\n\n这一段在下一页继续。"
    assert patch["abstract_en"] == "This abstract has enough text.\n\nIt also spans multiple pages."
    assert patch["keywords"] == ["光波导", "激光扫描"]
    assert patch["keywords_en"][-2:] == ["scanning and beam propagation", "diffraction analysis"]
    assert patch["title_en"] == "A Waveguide Research Thesis for Optical Systems"
    assert patch["major"] == "物理电子学" and patch["clc_codes"] == ["TN2"]


@pytest.mark.parametrize(("citation", "authors", "title"), [
    ("Won Namgoong，Teresa H Meng.Direct-Conversion RF Receiver Design[J]. 2000.",
     ["Won Namgoong", "Teresa H Meng"], "Direct-Conversion RF Receiver Design"),
    ("Loh G.H., Xie Y., Black B., Processor design for 3D integration[J]. 2008.",
     ["Loh G.H.", "Xie Y.", "Black B."], "Processor design for 3D integration"),
    ("Sridhar A, Vincenzi A, et al., 3D-ICE thermal model[J]. 2014.",
     ["Sridhar A", "Vincenzi A", "et al."], "3D-ICE thermal model"),
    ("Rahman A, Reif R, System-level perform-\nance evaluation[J]. 2001.",
     ["Rahman A", "Reif R"], "System-level perform-ance evaluation"),
    ("Ninomiya Y., Ultrahigh resolving electrooptic prism array light deflectors, IEEE J. Quantum Electro. 1973, 791-795",
     ["Ninomiya Y."], "Ultrahigh resolving electrooptic prism array light deflectors"),
    ("梁华伟, 石顺祥, 李家立, 非平行波导耦合理论研究, 物理学报, 2007, 56(4), 2293-2297",
     ["梁华伟", "石顺祥", "李家立"], "非平行波导耦合理论研究"),
    ("A. 示例夫，P. 叶著，于某译，光学材料中的波传播，示例出版社，1991",
     ["A. 示例夫", "P. 叶著", "于某译"], "光学材料中的波传播"),
    ("《光学手册》编写组，光学手册，北京，示例出版社，2004",
     ["《光学手册》编写组"], "光学手册"),
])
def test_legacy_author_title_separators(citation, authors, title):
    ref = extractor.parse_reference(citation, 1)
    assert ref["authors"] == authors and ref["title"] == title and ref["year"] >= 1973


def test_reference_page_furniture_and_numbered_publications_heading():
    pages = [
        "参考文献\n[1] Unrelated. A first reference[J].\n100",
        "示例大学博士学位论文\n参考文献\nVolume 2.\n[2] Unrelated. A second reference[J].\n"
        "二、发表学术论文情况\n[3] Excluded. 101",
    ]
    refs = extractor.extract_thesis_enrich_patch(
        pages, toc=[{"title": "参考文献", "page": 1, "level": 1}])["references"]
    assert [ref["order"] for ref in refs] == [1, 2]
    assert refs[0]["text"].endswith("Volume 2.")


def test_mineru_413_headings_page_furniture_and_unit_bbox(tmp_path):
    path = tmp_path / "structured_content.json"
    path.write_text(json.dumps({"pages": [{"page_idx": 2, "blocks": [
        {"type": "doc_title", "content": "1. 绪论", "level": 8},
        {"type": "paragraph_title", "content": "1.1 研究", "level": 2},
        *({"type": kind, "content": "Discard"} for kind in sorted(mineru.PAGE_FURNITURE)),
        {"type": "image", "content": "", "image_source": "images/figure.jpg",
         "captions": [{"content": "图 1"}, "Caption"], "bbox": [.5, .5, 1.02, 1.01]},
    ]}]}))
    blocks, directory, _info = mineru.read_output(tmp_path)
    assert [block.get("text_level") for block in blocks] == [6, 2, None]
    assert blocks[-1]["img_path"] == "images/figure.jpg"
    assert blocks[-1]["bbox_space"] == "normalized_1"
    pdf = tmp_path / "source.pdf"
    pdf.write_bytes(pdf_bytes())
    body, toc, assets, pages = rendering.render_blocks(
        blocks, pdf, directory, tmp_path / "assets", [{"title": "第一章 绪论", "level": 1, "page": 1}])
    assert toc[0]["alignment"] == "page_and_title"
    assert "Discard" not in body and "图 1 Caption" in body and "Discard" not in pages[2]
    assert assets[0]["width"] == 500
