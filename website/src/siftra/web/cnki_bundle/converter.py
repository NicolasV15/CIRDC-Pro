"""Bounded caj2pdf-rust v0.8.1 invocation and atomic PDF publication."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from siftra.web.pdf_files import pdf_file_stat

from .inspector import decrypt_kdh, inspect_file

MEMORY_LIMIT = 2 * 1024**3
TIMEOUT = 180
TOOL_VERSION = "0.8.1"


class ConversionError(RuntimeError):
    """Sanitized conversion failure. Existing published output remains intact."""


@dataclass(frozen=True)
class ConverterConfig:
    caj2pdf_bin: str | None = None
    caj2pdf_sha256: str | None = None
    font_dirs: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, value):
        return cls(value.get("caj2pdf_bin"), value.get("caj2pdf_sha256"), tuple(value.get("font_dirs", ())))


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _limits():
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _tool_path(config):
    if not config.caj2pdf_bin:
        raise ConversionError("caj2pdf_not_configured")
    path = Path(config.caj2pdf_bin).expanduser().resolve(strict=True)
    if not path.is_file() or not os.access(path, os.X_OK):
        raise ConversionError("caj2pdf_not_executable")
    if config.caj2pdf_sha256:
        expected = config.caj2pdf_sha256.lower()
        if not re.fullmatch(r"[a-f0-9]{64}", expected) or file_sha256(path) != expected:
            raise ConversionError("caj2pdf_checksum_mismatch")
    return path


def _run(config, args, cwd, *, deadline=None):
    if os.name != "posix":
        raise ConversionError("rlimit_unavailable")
    executable = _tool_path(config)
    remaining = TIMEOUT if deadline is None else min(TIMEOUT, deadline - time.monotonic())
    if remaining <= 0:
        raise ConversionError("caj2pdf_timeout")
    # Never inherit proxy settings, credentials, Python paths or font overrides.
    env = {"PATH": os.defpath, "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "HOME": str(cwd), "TMPDIR": str(cwd)}
    if config.font_dirs:
        env["CAJ2PDF_FONT_DIRS"] = os.pathsep.join(str(Path(p).expanduser().resolve()) for p in config.font_dirs)
    with tempfile.TemporaryFile(dir=cwd) as stdout, tempfile.TemporaryFile(dir=cwd) as stderr:
        try:
            subprocess.run([str(executable), *map(str, args)], cwd=cwd, env=env,
                           stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                           check=True, timeout=remaining, preexec_fn=_limits, close_fds=True)
        except subprocess.TimeoutExpired as exc:
            raise ConversionError("caj2pdf_timeout") from exc
        except subprocess.CalledProcessError as exc:
            raise ConversionError(f"caj2pdf_exit:{exc.returncode}") from exc
        stdout.seek(0)
        payload = stdout.read(8 * 1024 * 1024 + 1)
        if len(payload) > 8 * 1024 * 1024:
            raise ConversionError("caj2pdf_report_limit")
        return payload


def _version(config, cwd, *, deadline=None):
    result = _run(config, ["--version"], cwd, deadline=deadline).decode("utf-8").strip()
    if not re.search(r"\b0\.8\.1\b", result):
        raise ConversionError("caj2pdf_version_mismatch")
    return TOOL_VERSION


def _external_inspect(config, source, probe, cwd, *, deadline=None):
    try:
        report = json.loads(_run(config, ["inspect", source, "--json", "--bookmarks"], cwd, deadline=deadline))
    except (ValueError, UnicodeError) as exc:
        raise ConversionError("invalid_caj2pdf_report") from exc
    variant = report.get("variant") or report.get("format")
    if variant != probe["format"] or report.get("conversion_supported") is not True:
        raise ConversionError("probe_format_disagreement")
    if report.get("page_count") != probe.get("page_count"):
        raise ConversionError("probe_page_disagreement")
    if report.get("outline_warnings", 0):
        raise ConversionError("probe_outline_warning")
    def flatten(nodes, level=1):
        result = []
        for node in nodes:
            result.append({"title": node["title"], "page": node["page"], "level": level})
            result.extend(flatten(node.get("children", []), level + 1))
        return result
    if probe["format"] in {"CAJ", "HN-A"} and flatten(report.get("bookmarks", [])) != probe["toc"]:
        raise ConversionError("probe_toc_disagreement")
    return report


def validate_pdf(path, expected_pages=None):
    import pymupdf as fitz
    info = pdf_file_stat(path, signature=True)
    with Path(path).open("rb") as stream:
        if stream.read(5) != b"%PDF-":
            raise ConversionError("pdf_header_not_at_zero")
    try:
        with fitz.open(path) as pdf:
            if pdf.needs_pass or pdf.page_count < 1:
                raise ConversionError("invalid_pdf_pages")
            if expected_pages is not None and pdf.page_count != expected_pages:
                raise ConversionError("pdf_page_count_mismatch")
            count = pdf.page_count
    except (fitz.FileDataError, RuntimeError) as exc:
        if isinstance(exc, ConversionError):
            raise
        raise ConversionError("invalid_pdf_output") from exc
    return {"page_count": count, "size_bytes": info.st_size, "sha256": file_sha256(path)}


def _sanitize_caj_aborted_objects(data: bytes) -> bytes:
    if not data.startswith(b"CAJ\0"):
        return data
    pages, table = struct.unpack_from("<II", data, 0x10)
    if not pages:
        return data
    first_offset = min(struct.unpack_from("<III", data, table + i * 12)[0] for i in range(pages))
    markers = re.compile(rb"(?:^|(?<=[\r\n]))(\d+\s+0\s+obj\b)")
    starts = [match.start(1) for match in markers.finditer(data, first_offset)]
    sanitized = None
    for start, end in zip(starts, starts[1:] + [len(data)]):
        chunk = data[start:end]
        if b"endobj" not in chunk:
            if sanitized is None:
                sanitized = bytearray(data)
            sanitized[start:end] = re.sub(rb"[^\r\n]+", lambda m: b" " * len(m[0]), chunk)
    return bytes(sanitized) if sanitized is not None else data


def convert_file(source, destination, config=None, *, probe=None):
    """Copy/decrypt or convert, validate both probes, then replace one output."""
    import pymupdf as fitz

    config = config or ConverterConfig()
    deadline = time.monotonic() + TIMEOUT
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cnki-convert-", dir=destination.parent) as tmp:
        cwd = Path(tmp)
        staged = cwd / "input.bin"
        shutil.copyfile(source, staged)
        current = inspect_file(staged)
        if probe is not None and current["sha256"] != probe["sha256"]:
            raise ConversionError("source_changed")
        probe = current
        if probe["state"] != "supported":
            raise ConversionError(probe["state"])
        output = cwd / "paper.part.pdf"
        tool_report = None
        magic_format = probe["format"]
        skip_external_inspect = magic_format in {"PDF", "KDH"}
        version = "python-direct-v1"
        if config.caj2pdf_bin and not skip_external_inspect:
            version = _version(config, cwd, deadline=deadline)
            if magic_format == "CAJ":
                staged.write_bytes(_sanitize_caj_aborted_objects(staged.read_bytes()))
            tool_report = _external_inspect(config, staged, probe, cwd, deadline=deadline)
        if magic_format == "PDF":
            with staged.open("rb") as src, output.open("wb") as dst:
                src.seek(probe["header_offset"])
                shutil.copyfileobj(src, dst)
        elif magic_format == "KDH":
            output.write_bytes(decrypt_kdh(staged.read_bytes()))
        else:
            if tool_report is None:
                raise ConversionError("caj2pdf_not_configured")
            # v0.8.1 conversion uses INPUT directly, without a 'convert' verb.
            _run(config, [staged, "--no-bundled-fonts", "-o", output], cwd, deadline=deadline)
        result = validate_pdf(output, probe.get("page_count"))
        bookmarked = cwd / "bookmarked.part.pdf"
        with fitz.open(output) as pdf:
            wanted = [[v["level"], v["title"], v["page"]] for v in probe["toc"]]
            if any(v[2] > pdf.page_count for v in wanted):
                raise ConversionError("toc_page_out_of_bounds")
            toc_changed = bool(wanted and pdf.get_toc() != wanted)
            # MuPDF can open with the empty user password during fitz.open().
            has_encryption = pdf.is_encrypted or pdf.xref_get_key(-1, "Encrypt")[0] != "null"
            needs_deshell = has_encryption and not pdf.needs_pass
            if toc_changed:
                pdf.set_toc(wanted)
            if toc_changed or needs_deshell:
                pdf.save(bookmarked, encryption=fitz.PDF_ENCRYPT_NONE)
        if toc_changed or needs_deshell:
            os.replace(bookmarked, output)
            result = validate_pdf(output, probe.get("page_count"))
        with output.open("rb") as stream:
            os.fsync(stream.fileno())
        if time.monotonic() > deadline:
            raise ConversionError("caj2pdf_timeout")
        os.replace(output, destination)
    return dict(result, converter_version=version, tool_probe=tool_report, deshelled=needs_deshell)


def doctor(config=None):
    config = config or ConverterConfig()
    checks = {}
    try:
        import pymupdf as fitz
        checks["pymupdf"] = {"ready": True, "version": fitz.VersionBind}
    except ImportError:
        checks["pymupdf"] = {"ready": False}
    checks["rlimit"] = {"ready": os.name == "posix"}
    try:
        with tempfile.TemporaryDirectory(prefix="cnki-doctor-") as tmp:
            version = _version(config, Path(tmp))
        checks["caj2pdf"] = {"ready": True, "version": version, "checksum_checked": bool(config.caj2pdf_sha256)}
    except (ConversionError, OSError) as exc:
        checks["caj2pdf"] = {"ready": False, "error": str(exc) if isinstance(exc, ConversionError) else "tool_unavailable"}
    roots = [Path(p).expanduser() for p in config.font_dirs] or [Path("/usr/share/fonts"), Path("/usr/local/share/fonts")]
    names = {p.name.lower() for root in roots if root.is_dir() for p in root.rglob("*") if p.is_file()}
    checks["noto_cjk"] = {"ready": any(n.startswith(("notoserifcjk", "notosanscjk")) for n in names)}
    checks["dejavu_sans"] = {"ready": "dejavusans.ttf" in names}
    return {"ready": all(v["ready"] for v in checks.values()), "checks": checks,
            "pdf_direct_ready": checks["pymupdf"]["ready"]}
