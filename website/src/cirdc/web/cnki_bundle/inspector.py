"""Bounds-checked probes for the CAJ family, independent of file extensions.

Offsets follow the assigned CNKI binary research. Native text is evidence, not
an OCR fallback: unrecognised glyphs/controls make that page explicitly partial.
"""
from __future__ import annotations

import hashlib
import re
import struct
import zlib
from pathlib import Path

MAX_INPUT = 512 * 1024 * 1024
MAX_XML = 8 * 1024 * 1024
MAX_PAGES = 10000
KDH_KEY = b"FZHMEI"


class ProbeError(ValueError):
    """Malformed or unsupported binary structure (not missing evidence)."""


class UnsupportedSource(ProbeError):
    def __init__(self, report):
        super().__init__(report["state"])
        self.report = report


def _span(data, offset, size):
    if offset < 0 or size < 0 or offset + size > len(data):
        raise ProbeError(f"invalid_bounds:{offset}:{size}")
    return data[offset:offset + size]


def _u32(data, offset):
    return struct.unpack("<I", _span(data, offset, 4))[0]


def _count(value, maximum, field):
    if not 0 <= value <= maximum:
        raise ProbeError(f"invalid_{field}")
    return value


def parse_toc_records(data: bytes, offset: int, count: int) -> list[dict]:
    _count(count, 20000, "toc_count")
    _span(data, offset, count * 308)
    result = []
    for index in range(count):
        rec = data[offset + index * 308:offset + (index + 1) * 308]
        try:
            title = rec[:256].split(b"\0", 1)[0].decode("gb18030").strip()
            page = rec[280:292].split(b"\0", 1)[0].decode("ascii").strip()
        except UnicodeError as exc:
            raise ProbeError("invalid_toc_encoding") from exc
        level = struct.unpack_from("<i", rec, 304)[0]
        if not title or not page.isdecimal() or int(page) < 1 or not 1 <= level <= 6:
            raise ProbeError(f"invalid_toc_record:{index + 1}")
        if index == 0 and level != 1 or result and level > result[-1]["level"] + 1:
            raise ProbeError("invalid_toc_hierarchy")
        result.append({"title": title, "page": int(page), "level": level})
    return result


def decrypt_kdh(data: bytes) -> bytes:
    if not data.startswith(b"KDH 2.00"):
        raise ProbeError("unsupported_kdh_version")
    encrypted = _span(data, 0xFE, len(data) - 0xFE)
    decoded = bytes(value ^ KDH_KEY[i % 6] for i, value in enumerate(encrypted))
    end = decoded.rfind(b"%%EOF")
    if not decoded.startswith(b"%PDF-") or end < 0:
        raise ProbeError("invalid_kdh_payload")
    return decoded[:end + 5] + b"\n"


def _inflate(data, expected):
    if not 0 <= expected <= MAX_XML:
        raise ProbeError("decompression_limit")
    decoder = zlib.decompressobj()
    try:
        output = decoder.decompress(data, MAX_XML + 1)
    except zlib.error as exc:
        raise ProbeError("invalid_compressed_stream") from exc
    if len(output) > MAX_XML or not decoder.eof or decoder.unused_data or len(output) != expected:
        raise ProbeError("invalid_compressed_length")
    return output


def inspect_appinfo(data: bytes) -> dict | None:
    marker = re.search(rb"APPINFOSIGN (\d+)\s*$", data[-96:])
    if marker is None:
        return None
    start = int(marker[1])
    marker_pos = len(data) - min(96, len(data)) + marker.start()
    expected, compressed = struct.unpack("<II", _span(data, start, 8))
    if start + 8 + compressed > marker_pos:
        raise ProbeError("invalid_appinfo_bounds")
    xml = _inflate(_span(data, start + 8, compressed), expected)
    if b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
        raise ProbeError("unsafe_appinfo_xml")
    from lxml import etree
    try:
        root = etree.fromstring(xml, etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))
    except etree.XMLSyntaxError as exc:
        raise ProbeError("invalid_appinfo_xml") from exc
    def tag(node):
        return etree.QName(node).localname.lower() if isinstance(node.tag, str) else ""
    doi = next(("".join(n.itertext()).strip() for n in root.iter() if tag(n) == "doi"), None)
    notes = []
    for container in root.iter():
        if tag(container) != "noteitems":
            continue
        for node in container:
            if tag(node) != "item":
                continue
            fields = {tag(child): "".join(child.itertext()).strip() for child in node}
            notes.append({"text": " ".join(node.itertext()).strip(), "fields": fields})
    return {"doi": doi, "note_items": notes, "xml": xml.decode("utf-8-sig"),
            "offset": start, "decoded_bytes": len(xml)}


def decode_native_char(mode: int, code: int) -> str | None:
    if mode == 2:
        special = {0xA0A6: "＆", 0xA0AD: "－", 0xA0AE: "．", 0xA0AF: "／",
                   0xA0BA: ":", 0xAAB1: "∙", 0xAAB2: "-", 0xAAB3: "∗", 0xACA3: "►"}
        if code in special:
            return special[code]
        if code >> 8 == 0xA0 and (code & 255) >= 0x80:
            char = chr((code & 255) - 0x80)
            return char if 0x20 <= ord(char) <= 0x7E else None
    elif mode == 0:
        for low, high, base in [(0xA980, 0xA999, "A"), (0xA99A, 0xA9B3, "a"),
                                (0xA3C1, 0xA3DA, "A"), (0xA3E1, 0xA3FA, "a"),
                                (0xA3B0, 0xA3B9, "0")]:
            if low <= code <= high:
                return chr(ord(base) + code - low)
    else:
        return None
    try:
        char = bytes([code >> 8, code & 255]).decode("gb18030")
    except UnicodeError:
        return None
    if len(char) != 1 or 0xE000 <= ord(char) <= 0xF8FF or ord(char) < 32:
        return None
    return char


def decode_native_stream(data: bytes, mode: int) -> dict:
    position, y, chars, unknown = 0, None, [], 0
    simple = {0x8002, 0x801D, 0x801C, 0x8067, 0x8069, 0x80CE, 0x8070,
              0x8071, 0x8072, 0x8073, 0x8074, 0x8024, 0xC053, 0xC054, 0xFFFF}
    while position + 4 <= len(data):
        tag, value = struct.unpack_from("<HH", data, position)
        step = 4
        if tag == 0x8004:
            position = len(data)
            break
        if tag == 0x8001:
            if y is not None and value != y:
                chars.append("\n")
            y = value
        elif tag in simple:
            pass
        elif tag == 0x81FF or (tag, value) in {(0x80CC, 0x0204), (0xC052, 0xA385)}:
            step = 8
        elif tag == 0x80CC and value >> 8 == 1:
            step = max(4, (value & 255) * 2)
        elif tag in (0x8006, 0x8010):
            step = 12
        elif tag in (0x800A, 0x810A) and value == 0xD300:
            # Referenced-image names are not yet a verified text framing.
            step = 28
            unknown += tag == 0x810A
        elif tag < 0x8000:
            char = decode_native_char(mode, value)
            chars.append(char if char is not None else "\ufffd")
            unknown += char is None
        else:
            unknown += 1
        _span(data, position, step)
        position += step
    unknown += position != len(data)
    return {"text": "".join(chars), "text_state": "partial" if unknown else "complete",
            "unknown_records": unknown, "source": "native_glyphs"}


def _pdf_metadata(data):
    import pymupdf as fitz
    try:
        with fitz.open(stream=data, filetype="pdf") as pdf:
            if pdf.needs_pass:
                return {"state": "unsupported_drm", "diagnostic": "encrypted_pdf"}
            if pdf.page_count < 1:
                raise ProbeError("empty_pdf")
            return {"page_count": pdf.page_count,
                    "toc": [{"level": row[0], "title": row[1], "page": row[2]}
                            for row in pdf.get_toc() if row[2] > 0]}
    except (fitz.FileDataError, RuntimeError) as exc:
        raise ProbeError("invalid_pdf") from exc


def inspect_bytes(data: bytes) -> dict:
    if not data or len(data) > MAX_INPUT:
        raise ProbeError("input_size_limit")
    info = {"size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "magic_hex": data[:8].hex(), "state": "supported", "toc": [], "native_pages": []}
    drm = next((marker for marker in (b"/TTKN.PubSec", b"WebFastLoad\0") if marker in data), None)
    if drm or data.startswith(b"TEB\0"):
        marker = drm or b"TEB\0"
        return dict(info, format="TTKN" if drm else "TEB", state="unsupported_drm",
                    diagnostic={"signature_hex": marker.hex(), "offset": data.find(marker)})
    if data[:1024].lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"[TARGET]"):
        return dict(info, format="CAA", state="descriptor_only",
                    diagnostic={"signature_hex": b"[TARGET]".hex(), "offset": data.find(b"[TARGET]")})
    pdf_offset = data[:1024].find(b"%PDF-")
    if pdf_offset >= 0 and not data.startswith((b"CAJ\0", b"HN\0\0", b"\xc8\0\0\0", b"KDH")):
        return dict(info, format="PDF", header_offset=pdf_offset, **_pdf_metadata(data[pdf_offset:]))
    if data.startswith(b"KDH"):
        decoded = decrypt_kdh(data)
        # Re-run DRM detection after decoding; never pass TTKN to a converter.
        inner = inspect_bytes(decoded)
        return dict(info, format="KDH", page_count=inner.get("page_count"), toc=inner["toc"],
                    state=inner["state"], diagnostic=inner.get("diagnostic"))
    if data.startswith(b"CAJ\0"):
        pages = _count(_u32(data, 0x10), MAX_PAGES, "page_count")
        if pages == 0:
            raise ProbeError("empty_document")
        table = _u32(data, 0x14)
        toc = parse_toc_records(data, 0x114, _u32(data, 0x110))
        _span(data, table, pages * 12)
        for i in range(pages):
            offset, size, _ = struct.unpack_from("<III", data, table + i * 12)
            _span(data, offset, size)
        return dict(info, format="CAJ", page_count=pages, toc=toc)
    if data.startswith(b"\xc8\0\0\0"):
        variant, count_offset, table, row_size, toc = "C8", 8, 0x50, 20, []
    elif data.startswith(b"HN\0\0"):
        if _u32(data, 4) == 0x190:
            variant, count_offset, row_size = "HN-A", 0x90, 20
            toc = parse_toc_records(data, 0x15C, _u32(data, 0x158))
            table = 0x15C + len(toc) * 308
        elif _u32(data, 4) == 0xC8:
            variant, count_offset, table, toc = "HN-B", 0x90, 0xD8, []
            row_size = 12 if _u32(data, 0x88) == 0 else 20
        else:
            raise ProbeError("unsupported_hn_variant")
    else:
        return dict(info, format="UNKNOWN", state="unsupported_format")
    pages = _count(_u32(data, count_offset), MAX_PAGES, "page_count")
    if pages == 0:
        raise ProbeError("empty_document")
    _span(data, table, pages * row_size)
    mode = _u32(data, count_offset + 4) if variant != "HN-A" else None
    native = []
    for i in range(pages):
        offset, size = struct.unpack_from("<II", data, table + i * row_size)
        stream = _span(data, offset, size)
        if variant == "HN-A" or stream.startswith(b"COMPRESSTEXT") or stream[8:20] == b"COMPRESSTEXT":
            detail = {"text": "", "text_state": "unavailable", "source": "legacy_ocr_ignored"}
        elif not stream:
            detail = {"text": "", "text_state": "unavailable", "source": "image_page"}
        else:
            detail = decode_native_stream(stream, mode)
        native.append(dict(detail, page=i + 1))
    return dict(info, format=variant, page_count=pages, toc=toc, native_mode=mode,
                native_pages=native, appinfo=inspect_appinfo(data))


def inspect_file(path: Path | str) -> dict:
    path = Path(path)
    if not path.is_file() or path.stat().st_size > MAX_INPUT:
        raise ProbeError("invalid_input_file")
    return inspect_bytes(path.read_bytes())
