"""Read-only website adapter for the independently maintained CNKI theses catalog."""
import base64
import copy
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import unicodedata
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pymysql
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route

from .cnki_taxonomy import VALID_IC_TRACKS, VALID_INST_TIERS, classify_ic_tracks, classify_institution, normalize_institution_key
from .query import normalize_doi, strip_identifier_wrappers

CNKI_HOSTS = {
    "kns.cnki.net",
    "link.cnki.net",
    "chn.oversea.cnki.net",
    "oversea.cnki.net",
    "wap.cnki.net",
    "www.cnki.net",
    "cdmd.cnki.com.cn",
}
FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]{4,80}$")
CNKI_ID_RE = re.compile(r"^(CDFD|CMFD|CDMD|CNKI):[A-Za-z0-9._-]{4,80}$")
CJK_CHAR = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
SEGMENT = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+|[A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)*")
QUOTED = re.compile(r'"([^"]+)"|“([^”]+)”|「([^」]+)」')
SEARCH_FIELDS = ("all", "title", "author", "advisor", "institution", "major", "keywords", "abstract", "clc", "body")

METRIC_SORTS = {"cited": "quote_count", "downloads": "download_count"}
NATIVE_FLAGS = {
    "excellent": ("is_excellent", "excellent_thesis"),
    "highly_cited": ("is_highly_cited", "highly_cited"),
    "hot": ("is_hot", "hot_paper"),
    "online_first": ("is_online_first", "online_first"),
}
FUND_FILTERS = ("any", "national", "nsfc", "provincial")


def _index_columns(read):
    return {row["name"] for row in read("PRAGMA table_info(documents)")}


def _native_column(columns, name):
    return f"d.{name}" if name in columns else f"json_extract(d.document,'$.{name}')"


def _flag_expression(columns, key):
    column, flag = NATIVE_FLAGS[key]
    if column in columns:
        return f"d.{column}=1"
    return (f"EXISTS (SELECT 1 FROM json_each(d.document,'$.native_flags') WHERE value='{flag}')"
            f" OR json_extract(d.document,'$.{column}')=1")


def _fund_expression(columns, key):
    level = _native_column(columns, "fund_level")
    fund = "lower(COALESCE(json_extract(d.document,'$.fund'),''))"
    if key == "any":
        return ("d.has_fund=1" if "has_fund" in columns else
                f"{fund}<>'' OR json_array_length(d.document,'$.funds')>0 OR COALESCE({level},'')<>''")
    if key == "nsfc":
        cond = f"(instr({fund},'国家自然科学基金')>0 OR instr({fund},'nsfc')>0)"
        return f"d.has_fund=1 AND {cond}" if "has_fund" in columns else cond
    if key in ("national", "provincial"):
        return f"{level}='{key}'"
    return f"instr({fund},lower(?))>0"


CONCEPTS = [
    {"id": "adc", "label": "ADC / 模数转换器", "forms": ["ADC", "模数转换器", "模拟数字转换器", "analog-to-digital converter"]},
    {"id": "sar-adc", "label": "SAR ADC / 逐次逼近型模数转换器", "forms": ["SAR ADC", "逐次逼近型模数转换器", "逐次逼近模数转换器", "逐次逼近ADC", "逐次逼近型ADC"]},
    {"id": "dac", "label": "DAC / 数模转换器", "forms": ["DAC", "数模转换器", "数字模拟转换器", "digital-to-analog converter"]},
    {"id": "delta-sigma", "label": "ΔΣ / Sigma-Delta 调制器", "forms": ["Delta-Sigma", "Sigma-Delta", "delta sigma", "sigma delta"]},
    {"id": "pll", "label": "PLL / 锁相环", "forms": ["PLL", "锁相环", "锁相环路", "phase-locked loop"]},
    {"id": "adpll", "label": "ADPLL / 全数字锁相环", "forms": ["ADPLL", "全数字锁相环", "all-digital PLL"]},
    {"id": "dll", "label": "DLL / 延迟锁相环", "forms": ["DLL", "延迟锁相环", "延时锁相环", "delay-locked loop"]},
    {"id": "vco", "label": "VCO / 压控振荡器", "forms": ["VCO", "压控振荡器", "voltage-controlled oscillator"]},
    {"id": "lna", "label": "LNA / 低噪声放大器", "forms": ["LNA", "低噪声放大器", "low-noise amplifier"]},
    {"id": "pa", "label": "功率放大器 / Power Amplifier", "forms": ["功率放大器", "power amplifier"]},
    {"id": "tia", "label": "TIA / 跨阻放大器", "forms": ["TIA", "跨阻放大器", "transimpedance amplifier"]},
    {"id": "ldo", "label": "LDO / 低压差线性稳压器", "forms": ["LDO", "低压差线性稳压器", "低压差稳压器", "low-dropout regulator"]},
    {"id": "opamp", "label": "运算放大器 / Op-Amp", "forms": ["运算放大器", "运放", "op-amp", "opamp", "operational amplifier"]},
    {"id": "bandgap", "label": "带隙基准 / Bandgap Reference", "forms": ["带隙基准", "带隙基准源", "带隙电压基准", "bandgap reference"]},
    {"id": "serdes", "label": "SerDes / 高速串行接口", "forms": ["SerDes", "高速串行接口", "高速串行收发器"]},
    {"id": "cdr", "label": "CDR / 时钟数据恢复", "forms": ["CDR", "时钟数据恢复", "时钟与数据恢复", "clock and data recovery"]},
    {"id": "tdc", "label": "TDC / 时间数字转换器", "forms": ["TDC", "时间数字转换器", "time-to-digital converter"]},
    {"id": "cim", "label": "CIM / 存算一体", "forms": ["存算一体", "存内计算", "compute-in-memory", "computing-in-memory"]},
    {"id": "sram", "label": "SRAM / 静态随机存储器", "forms": ["SRAM", "静态随机存储器", "静态存储器"]},
    {"id": "dram", "label": "DRAM / 动态随机存储器", "forms": ["DRAM", "动态随机存储器", "动态存储器"]},
    {"id": "cmos", "label": "CMOS", "forms": ["CMOS", "互补金属氧化物半导体"]},
    {"id": "gan", "label": "GaN / 氮化镓", "forms": ["GaN", "氮化镓"]},
    {"id": "sic", "label": "SiC / 碳化硅", "forms": ["SiC", "碳化硅"]},
    {"id": "igzo", "label": "IGZO / 氧化铟镓锌", "forms": ["IGZO", "氧化铟镓锌"]},
    {"id": "eda", "label": "EDA / 电子设计自动化", "forms": ["EDA", "电子设计自动化"]},
    {"id": "fpga", "label": "FPGA / 现场可编程门阵列", "forms": ["FPGA", "现场可编程门阵列"]},
    {"id": "ic", "label": "集成电路 / Integrated Circuit", "forms": ["集成电路", "integrated circuit"]},
    {"id": "cryo-cmos", "label": "低温CMOS / Cryo-CMOS", "forms": ["低温CMOS", "cryo-CMOS", "cryogenic CMOS"]},
]


def _normalize(text):
    return unicodedata.normalize("NFKC", str(text or ""))


def _fold(token):
    if token.isascii():
        return token.lower()
    return "".join(c for c in unicodedata.normalize("NFKD", token) if not unicodedata.combining(c)).casefold()


def _tokenize(text):
    result = []
    for match in SEGMENT.finditer(_normalize(text)):
        chunk = match.group(0)
        if CJK_CHAR.match(chunk[0]):
            result.extend(chunk)
        else:
            for part in re.findall(r"[A-Za-z0-9]+", chunk):
                result.append(_fold(part))
    return result


def _compile_concepts():
    table = {}
    for concept in CONCEPTS:
        variants = []
        for form in concept["forms"]:
            toks = tuple(_tokenize(form))
            if toks and toks not in variants:
                variants.append(toks)
        compiled = {**concept, "variants": variants}
        for variant in variants:
            table.setdefault(variant, compiled)
    return table


VARIANTS = _compile_concepts()
MAX_CONCEPT_WORDS = max(len(form.split()) for concept in CONCEPTS for form in concept["forms"])


def _parse_query(query, terms="expand", *, compound_concepts=False):
    if terms not in ("expand", "exact"):
        raise ValueError("invalid_term_mode")
    text = _normalize(query).strip()
    if not text:
        return []
    groups = []
    for match in QUOTED.finditer(text):
        phrase = match.group(1) or match.group(2) or match.group(3) or ""
        toks = _tokenize(phrase)
        if toks:
            groups.append({"kind": "phrase", "text": phrase.strip(), "alternatives": [tuple(toks)]})
    quoted_count = len(groups)
    remainder = QUOTED.sub(" ", text)
    for clause in [part for part in re.split(r"[\s,，;；]+", remainder) if part]:
        toks = _tokenize(clause)
        if not toks:
            continue
        key = tuple(toks)
        concept = VARIANTS.get(key)
        if concept:
            alternatives = list(concept["variants"]) if terms == "expand" else [key]
            equivalents = [f for f in concept["forms"] if tuple(_tokenize(f)) != key] if terms == "expand" else []
            groups.append({
                "kind": "concept", "text": clause, "concept": concept["id"], "label": concept["label"],
                "alternatives": alternatives, "equivalents": equivalents, "related": [],
            })
        else:
            groups.append({"kind": "phrase" if len(toks) > 1 else "word", "text": clause, "alternatives": [key]})
    if len(groups) >= 2:
        merged = []
        i = 0
        while i < len(groups):
            found = None
            for span in range(MAX_CONCEPT_WORDS if compound_concepts else 3, 1, -1):
                candidates = groups[i:i + span]
                if len(candidates) != span:
                    continue
                if compound_concepts:
                    # In body search, prefer "SAR ADC" over separate SAR and ADC groups.
                    # Quoted clauses remain literal and do not join their neighbors.
                    if i < quoted_count:
                        continue
                    combined = tuple(token for g in candidates for token in _tokenize(g["text"]))
                elif all(g["kind"] in ("word", "phrase") for g in candidates):
                    combined = tuple(token for g in candidates for token in g["alternatives"][0])
                else:
                    continue
                if combined in VARIANTS:
                    found = (span, combined, VARIANTS[combined])
                    break
            if found:
                span, key, concept = found
                typed = " ".join(g["text"] for g in groups[i:i + span])
                alternatives = list(concept["variants"]) if terms == "expand" else [key]
                equivalents = [f for f in concept["forms"] if tuple(_tokenize(f)) != key] if terms == "expand" else []
                merged.append({
                    "kind": "concept", "text": typed, "concept": concept["id"], "label": concept["label"],
                    "alternatives": alternatives, "equivalents": equivalents, "related": [],
                })
                i += span
            else:
                merged.append(groups[i])
                i += 1
        groups = merged
    return groups[:30]


def _fts_expression(groups, field=None):
    parts = []
    for group in groups:
        options = ['"' + " ".join(alt).replace('"', '""') + '"' for alt in group["alternatives"] if alt]
        if options:
            parts.append(options[0] if len(options) == 1 else "(" + " OR ".join(options) + ")")
    if not parts:
        raise ValueError("invalid_query")
    expr = " AND ".join(parts)
    return field + ":(" + expr + ")" if field else expr


def _describe(groups):
    out = []
    for group in groups:
        if group["kind"] == "concept":
            out.append({
                "kind": "concept", "text": group["text"], "label": group["label"],
                "alternatives": [" ".join(v) for v in group["alternatives"]],
                "equivalents": group["equivalents"], "related": group.get("related", []),
            })
        else:
            out.append({"kind": group["kind"], "text": group["text"]})
    return out


def resolve(value, *, allow_bare=True):
    text = strip_identifier_wrappers(value)
    if not text:
        raise ValueError("invalid_identifier")
    if doi := normalize_doi(text):
        filename = doi.partition("/")[2]
        if filename.startswith("d.cnki.") and FILENAME_RE.fullmatch(filename):
            return None, filename
        raise ValueError("invalid_identifier")
    if "://" in text:
        parsed = urlsplit(text)
        if parsed.scheme not in ("http", "https") or (parsed.hostname or "").lower() not in CNKI_HOSTS:
            raise ValueError("invalid_identifier")
        qs = {k.lower(): v[0] for k, v in parse_qs(parsed.query).items() if v}
        db_code = (qs.get("dbcode") or qs.get("dbname") or "").strip().upper()[:4]
        filename = (qs.get("filename") or "").strip()
        if not filename:
            m = re.search(r"/(CDFD|CMFD)-([A-Za-z0-9._-]+?)\.htm", parsed.path, re.IGNORECASE)
            if m:
                db_code = db_code or m.group(1).upper()
                filename = m.group(2)
            else:
                dm = re.search(r"/doi/10\.\d{4,9}/(d\.cnki\.[A-Za-z0-9._-]+)", parsed.path, re.IGNORECASE)
                if dm:
                    return None, dm.group(1).lower()
        if not filename or not FILENAME_RE.fullmatch(filename):
            raise ValueError("invalid_identifier")
        prefix = db_code if db_code in ("CDFD", "CMFD", "CDMD") else "CDMD"
        return f"{prefix}:{filename}", filename
    if CNKI_ID_RE.fullmatch(text):
        prefix, _, rest = text.partition(":")
        return prefix.upper() + ":" + rest, rest if prefix.upper() != "CNKI" else None
    if text.upper().startswith(("CDFD:", "CMFD:", "CDMD:", "CNKI:")):
        prefix, _, rest = text.partition(":")
        if not FILENAME_RE.fullmatch(rest):
            raise ValueError("invalid_identifier")
        return prefix.upper() + ":" + rest, rest if prefix.upper() != "CNKI" else None
    if allow_bare and FILENAME_RE.fullmatch(text) and ("." in text or re.search(r"\d{6,}", text)):
        return None, text
    raise ValueError("invalid_identifier")


def _split_list(value):
    if not value:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [part.strip() for part in str(value).split(";") if part.strip()]

def _data(value):
    try:
        result = json.loads(value)
        if not isinstance(result, dict):
            raise TypeError("invalid_cnki_record")
        return result
    except (ValueError, TypeError) as exc:
        raise RuntimeError("invalid_cnki_record") from exc


def _parse_csv_keys(raw, *, allowed=None, max_items=32, max_len=120):
    if not raw:
        return ()
    if len(raw) > max_items * (max_len + 1):
        raise ValueError("invalid_taxonomy_filter")
    parts = raw.split(",")
    keys = tuple(part.strip() for part in parts)
    if len(keys) > max_items or any(
        not key or len(key) > max_len or any(ord(char) < 32 for char in key)
        or allowed is not None and key not in allowed for key in keys
    ):
        raise ValueError("invalid_taxonomy_filter")
    return tuple(sorted(set(keys)))


def _taxonomy_indexed(query):
    tables = query("SELECT name FROM sqlite_master WHERE type='table' "
                   "AND name IN ('paper_institution_tiers','paper_ic_tracks')")
    return len(tables) == 2 and bool(query("""
        SELECT EXISTS(SELECT 1 FROM paper_institution_tiers)
            OR EXISTS(SELECT 1 FROM paper_ic_tracks) AS populated
    """)[0]["populated"])


def _csv_placeholders(keys):
    return ",".join("?" for _ in keys)


def _track_badges(tracks):
    return [{"key": track["key"], "is_primary": bool(track["is_primary"])} for track in tracks]


class Catalog:
    def __init__(self, profile, *, resources=None):
        from .cnki_resources import LocalBundleProvider
        self.config = dict(profile) if isinstance(profile, dict) else json.loads(Path(profile).read_text(encoding="utf-8"))
        self.local_preview = self.config.get("mode") == "local_preview" or not self.config.get("mysql")
        if self.config.get("resource_backend", "local") not in {"local", "external"}:
            raise ValueError("invalid_cnki_resource_backend")
        self.resources = resources or LocalBundleProvider(
            self.config.get("raw_root"),
            projection_path=self.config.get("resource_index_path"),
        )
        if not self.local_preview and self.config["mysql"].get("database") in ("cirdc", "cirdc_arxiv", "siftra", "siftra_arxiv"):
            raise ValueError("cnki_database_required")
        self._overview_lock = threading.Lock()
        self._overview_cache = None
        self._timeout_dialect = None

    @contextmanager
    def connection(self):
        allowed = ("host", "port", "user", "password", "unix_socket", "database")
        with closing(pymysql.connect(
            **{k: v for k, v in self.config["mysql"].items() if k in allowed},
            charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor,
            connect_timeout=8, read_timeout=8, write_timeout=8,
        )) as db, db.cursor() as cur:
            if self._timeout_dialect == "mariadb":
                cur.execute("SET SESSION max_statement_time=8")
            elif self._timeout_dialect == "mysql":
                cur.execute("SET SESSION MAX_EXECUTION_TIME=8000")
            else:
                try:
                    cur.execute("SET SESSION MAX_EXECUTION_TIME=8000")
                    self._timeout_dialect = "mysql"
                except pymysql.err.OperationalError as exc:
                    if exc.args and exc.args[0] == 1193:
                        cur.execute("SET SESSION max_statement_time=8")
                        self._timeout_dialect = "mariadb"
                    else:
                        raise
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SELECT application,instance_id,schema_version FROM cnki_identity WHERE singleton=1")
            identity = cur.fetchone()
            if (not identity or identity["application"] not in ("siftra-cnki", "cirdc-cnki")
                    or identity["instance_id"] != self.config["database_id"] or identity["schema_version"] != 1):
                raise RuntimeError("cnki_identity_mismatch")
            try:
                yield cur
            finally:
                db.rollback()

    def index_connection(self):
        db = sqlite3.connect(Path(self.config["index_path"]).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            identity = db.execute("SELECT database_id,schema_version FROM identity").fetchall()
            if [(r["database_id"], r["schema_version"]) for r in identity] != [(self.config["database_id"], 1)]:
                raise RuntimeError("cnki_index_identity_mismatch")
            deadline = time.monotonic() + 8
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 20000)
            return db
        except BaseException:
            db.close()
            raise

    @contextmanager
    def reader(self):
        if self.local_preview:
            with closing(self.index_connection()) as db:
                yield lambda sql, args=(): [dict(r) for r in db.execute(sql, args).fetchall()]
        else:
            with self.connection() as cur:
                def query(sql, args=()):
                    cur.execute(sql.replace("?", "%s"), tuple(args))
                    return cur.fetchall()
                yield query

    @contextmanager
    def index_reader(self):
        with closing(self.index_connection()) as db:
            yield lambda sql, args=(): [dict(r) for r in db.execute(sql, args).fetchall()]

    @property
    def table(self):
        return "documents" if self.local_preview else "papers"

    @staticmethod
    def _indexed_tracks(query, ids):
        tracks = {row_id: [] for row_id in ids}
        if tracks:
            for row in query(
                "SELECT paper_id, track_key AS key, is_primary FROM paper_ic_tracks "
                f"WHERE paper_id IN ({_csv_placeholders(tracks)}) ORDER BY paper_id,is_primary DESC,track_key",
                tuple(tracks),
            ):
                tracks[row["paper_id"]].append(row)
        return tracks

    def _projection_context(self):
        from .cnki_resources import LocalBundleProvider
        if not isinstance(self.resources, LocalBundleProvider):
            return "external", {
                "state": "external",
                "ready_bundles": None,
                "total_bundles": None,
                "corrupt_bundles": 0,
                "synced_at": None,
                "updated_at": None,
            }
        status = self.resources.projection_status()
        public = {
            key: status[key]
            for key in ("state", "ready_bundles", "total_bundles", "corrupt_bundles", "synced_at", "updated_at")
        }
        state = status["state"]
        if state == "not_configured":
            return "not_configured", public
        if state == "missing" and status.get("empty_library"):
            return "empty", public
        return state, public

    def _search_projection(self, has_fulltext):
        from .cnki_resources import ResourceError
        mode, public = self._projection_context()
        if has_fulltext and mode in ("missing", "unavailable"):
            raise ResourceError("resource_projection_" + mode, 503)
        # Both the ready set and its complement depend on projection coverage.
        partial = bool(has_fulltext) and mode == "stale"
        return mode, {"resource_projection": public, "partial": partial, "total_exact": not partial}

    @contextmanager
    def _search_index(self, mode, *, required):
        from .cnki_resources import ResourceError
        attach = mode in ("ready", "stale")
        res_ctx = self.resources.projection_uri() if attach else nullcontext(None)
        with res_ctx as uri, closing(self.index_connection()) as db:
            if attach:
                if uri is None:
                    mode = "unavailable"
                else:
                    try:
                        db.execute("ATTACH DATABASE ? AS res", (uri,))
                    except sqlite3.Error as exc:
                        if required:
                            raise ResourceError("resource_projection_unavailable", 503) from exc
                        mode = "unavailable"
                if required and mode == "unavailable":
                    raise ResourceError("resource_projection_unavailable", 503)
            yield db, mode

    def _safe_resource_summary(self, item):
        from .cnki_resources import ResourceError
        try:
            return self.resources.summary(item)
        except ResourceError as exc:
            code = exc.code
        except (OSError, ValueError):
            code = "cnki_resource_unavailable"
        return {
            "state": "unavailable",
            "reading_ready": False,
            "source_format": None,
            "toc_count": 0,
            "error": code,
            "resources": {
                "caj": {"state": "unavailable"},
                "pdf": {"state": "unavailable"},
                "document": {"state": "unavailable", "version": None},
            },
        }

    def _format_detail(self, row_id, doc, tracks=None, *, resource_summary=None):
        item = {k: doc.get(k) for k in (
            "cnki_id", "title_en", "degree_year", "abstract_en", "doi", "cnki_url", "fund", "pages",
            "metadata_source", "unit_code", "issue_code", "kns_filename",
            "quote_count", "download_count", "pcsi", "fund_level", "album", "special_topic", "sub_topic",
            "degree_type", "publish_date", "defense_date", "page_count", "file_size_kb", "issn_or_cn",
        )}
        item.update(paper_id=str(row_id), db_code=doc.get("db_code") or doc["cnki_id"].partition(":")[0],
                    filename=doc.get("kns_filename") or doc.get("filename"), degree=doc.get("degree") or "unknown",
                    language=doc.get("language") or "zh", source_database=doc.get("source_database") or "CNKI",
                    source="cnki", metadata_coverage={"scope": "metadata"},
                    abstract_state=doc.get("abstract_state") or "pending")
        for key in ("title", "author", "institution", "major", "abstract"):
            item[key] = doc.get(key) or ""
        for key in ("advisors", "clc_codes", "keywords", "keywords_en", "enriched_sources", "native_flags", "funds"):
            item[key] = doc.get(key) or []
        item["advisor_ranks"] = doc.get("advisor_ranks") or [
            {"name": name, "role": "primary" if i == 0 else "co_advisor"}
            for i, name in enumerate(_split_list(item["advisors"]))
        ]
        label = "中国学位论文全文数据库"
        if item["db_code"] == "CDFD" or item["degree"] == "doctoral":
            label = "中国博士学位论文全文数据库"
        elif item["db_code"] == "CMFD" or item["degree"] == "master":
            label = "中国优秀硕士学位论文全文数据库"
        item["source_database_label"] = doc.get("source_database_label") or label
        classification = classify_institution(doc.get("institution"), doc.get("unit_code"))
        item.update(institution_key=classification["inst_key"], institution_tiers=classification["tiers"],
                    ic_tracks=_track_badges(classify_ic_tracks(doc) if tracks is None else tracks))
        resource = resource_summary if resource_summary is not None else self._safe_resource_summary(item)
        fulltext_ready = resource["state"] == "ready"
        item.update(has_document=bool(resource.get("reading_ready")), has_fulltext=fulltext_ready,
                    fulltext_ready=fulltext_ready, resources=resource,
                    pdf_stage=resource.get("resources", {}).get("pdf", {}).get("state", "unavailable"))
        return item

    def _lookup(self, query, *, paper_id=None, cnki_id=None, filename=None):
        if paper_id is not None:
            rows = query(f"SELECT id,document FROM {self.table} WHERE id=? AND deleted=0", (paper_id,))
        else:
            key = cnki_id or filename
            if not key:
                return None
            low = key.lower()
            rows = query(
                f"SELECT p.id,p.document FROM {self.table} p WHERE p.deleted=0 AND p.id IN ("
                f"SELECT id FROM {self.table} WHERE cnki_id=? "
                f"UNION SELECT id FROM {self.table} WHERE lower(filename)=? "
                f"UNION SELECT id FROM {self.table} WHERE lower(doi)=? "
                f"UNION SELECT paper_id FROM paper_aliases WHERE alias_value IN (?,?))",
                (key, low, low, key, low),
            )
        if len(rows) > 1:
            raise ValueError("ambiguous_cnki_alias")
        return rows[0] if rows else None

    def paper(self, paper_id=None, cnki_id=None, filename=None):
        with self.reader() as query:
            row = self._lookup(query, paper_id=paper_id, cnki_id=cnki_id, filename=filename)
        return self._format_detail(row["id"], _data(row["document"])) if row else None

    def papers_by_ids(self, paper_ids):
        ids = [int(pid) for pid in dict.fromkeys(str(p) for p in paper_ids) if re.fullmatch(r"[0-9]{1,64}", pid)]
        if not ids:
            return {}
        result = {}
        with self.reader() as query:
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                rows = query(
                    f"SELECT id,document FROM {self.table} WHERE id IN ({_csv_placeholders(chunk)}) AND deleted=0",
                    tuple(chunk),
                )
                for row in rows:
                    doc = _data(row["document"])
                    pid = str(row["id"])
                    result[pid] = {
                        "paper_id": pid,
                        "cnki_id": doc["cnki_id"],
                        "title": doc.get("title") or "",
                        "degree_year": doc.get("degree_year"),
                        "source": "cnki",
                    }
        return result

    def resource_paper(self, paper_id):
        """Resolve identity without inspecting unrelated reading artifacts."""
        with self.reader() as query:
            row = self._lookup(query, paper_id=paper_id)
        if not row:
            return None
        return {"paper_id": str(row["id"]), "cnki_id": _data(row["document"])["cnki_id"]}

    def _overview_cache_key(self, proj_mode, proj_public):
        if proj_mode == "external":
            return None
        index_path = self.config.get("index_path")
        if not index_path:
            return None
        resolved = Path(index_path).resolve()
        try:
            st = resolved.stat()
        except OSError:
            return None
        wal = Path(str(resolved) + "-wal")
        try:
            wst = wal.stat()
            wal_sig = (wst.st_ino, wst.st_mtime_ns, wst.st_size)
        except OSError:
            wal_sig = None
        return (
            (st.st_ino, st.st_mtime_ns, st.st_size),
            wal_sig,
            proj_mode,
            proj_public.get("state"),
            proj_public.get("ready_bundles"),
            proj_public.get("total_bundles"),
            proj_public.get("corrupt_bundles"),
            proj_public.get("synced_at"),
            proj_public.get("updated_at"),
        )

    def overview(self):
        proj_mode, proj_public = self._projection_context()
        cache_key = self._overview_cache_key(proj_mode, proj_public)
        if cache_key is not None:
            with self._overview_lock:
                if self._overview_cache is not None and self._overview_cache[0] == cache_key:
                    return copy.deepcopy(self._overview_cache[1])
        ready = None
        if proj_mode == "external":
            ready = self.resources.ready_ids()
            proj_public["ready_bundles"] = len(ready)
            proj_public["total_bundles"] = len(ready)
        res_ctx = self.resources.projection_uri() if proj_mode in ("ready", "stale") else nullcontext(None)
        with res_ctx as res_uri, closing(self.index_connection()) as db:
            if proj_mode in ("ready", "stale"):
                if res_uri is None:
                    proj_mode = "unavailable"
                    proj_public["state"] = "unavailable"
                else:
                    try:
                        db.execute("ATTACH DATABASE ? AS res", (res_uri,))
                    except sqlite3.Error:
                        proj_mode = "unavailable"
                        proj_public["state"] = "unavailable"

            def query(sql, args=()):
                return [dict(r) for r in db.execute(sql, args).fetchall()]

            columns = _index_columns(query)
            unit = _native_column(columns, "unit_code")
            db_code = _native_column(columns, "db_code")
            if "db_code" not in columns:
                db_code = f"COALESCE({db_code},substr(d.cnki_id,1,4))"
            flags = {key: _flag_expression(columns, key) for key in NATIVE_FLAGS}
            flags["cmfd_total"] = f"{db_code}='CMFD'"
            funds = {key: _fund_expression(columns, key) for key in FUND_FILTERS}
            scalar_funds = {key: expr for key, expr in funds.items() if key != "nsfc"}
            counts_by_filter = [
                f'COUNT(CASE WHEN d.deleted=0 AND ({expr}) THEN 1 END) AS "{prefix}_{key}"'
                for prefix, filters in (("flag", flags), ("fund", scalar_funds)) for key, expr in filters.items()
            ]
            # Single-pass sequential scan avoids 376k+ random rowid lookups on docs_institution
            # and keeps d.document JSON out of the GROUP BY temp B-tree.
            grouped_rows = query(
                f"SELECT CASE WHEN d.deleted=0 THEN 0 ELSE 1 END AS _del,"
                f"CASE WHEN d.deleted=0 THEN d.institution END AS name,"
                f"CASE WHEN d.deleted=0 THEN {unit} END AS unit_code,"
                f"COUNT(*) AS cnt,"
                f"SUM(CASE WHEN d.deleted=0 AND d.degree='doctoral' THEN 1 ELSE 0 END) AS doctoral,"
                f"SUM(CASE WHEN d.deleted=0 AND d.degree='master' THEN 1 ELSE 0 END) AS master,"
                f"MIN(CASE WHEN d.deleted=0 THEN d.degree_year END) AS min_year,"
                f"MAX(CASE WHEN d.deleted=0 THEN d.degree_year END) AS max_year,"
                f"CASE WHEN SUM(CASE WHEN d.deleted<>0 THEN 1 ELSE 0 END)<=500 "
                f"THEN group_concat(CASE WHEN d.deleted<>0 THEN d.id END) END AS del_ids," +
                ",".join(counts_by_filter) +
                f" FROM documents d NOT INDEXED "
                f"GROUP BY CASE WHEN d.deleted=0 THEN 0 ELSE 1 END,"
                f"CASE WHEN d.deleted=0 THEN d.institution END,"
                f"CASE WHEN d.deleted=0 THEN {unit} END"
            )
            counts = {
                "total": 0, "doctoral": 0, "master": 0, "min_year": None, "max_year": None,
                **{f"flag_{key}": 0 for key in flags},
                **{f"fund_{key}": 0 for key in funds},
            }
            institutions = []
            deleted_total = 0
            deleted_ids = []
            for row in grouped_rows:
                if row["_del"]:
                    deleted_total += int(row["cnt"] or 0)
                    if row["del_ids"]:
                        deleted_ids.extend(int(part) for part in str(row["del_ids"]).split(",") if part)
                    continue
                cnt = int(row["cnt"] or 0)
                counts["total"] += cnt
                counts["doctoral"] += int(row["doctoral"] or 0)
                counts["master"] += int(row["master"] or 0)
                if row["min_year"] is not None:
                    counts["min_year"] = (row["min_year"] if counts["min_year"] is None
                                          else min(counts["min_year"], row["min_year"]))
                if row["max_year"] is not None:
                    counts["max_year"] = (row["max_year"] if counts["max_year"] is None
                                          else max(counts["max_year"], row["max_year"]))
                for key in flags:
                    counts[f"flag_{key}"] += int(row[f"flag_{key}"] or 0)
                for key in scalar_funds:
                    counts[f"fund_{key}"] += int(row[f"fund_{key}"] or 0)
                if row["name"] is not None and row["name"] != "":
                    institutions.append({"name": row["name"], "unit_code": row["unit_code"], "count": cnt})
            institutions.sort(key=lambda item: (
                -item["count"], item["name"], item["unit_code"] is not None, item["unit_code"] or ""
            ))
            institutions = institutions[:100]
            if counts["total"] and ("has_fund" not in columns or counts["fund_any"] > 0):
                counts["fund_nsfc"] = int(query(
                    f"SELECT COUNT(*) AS n FROM documents d WHERE d.deleted=0 AND ({funds['nsfc']})"
                )[0]["n"] or 0)
            majors = query("SELECT major AS name,COUNT(*) AS count FROM documents WHERE deleted=0 "
                           "AND major IS NOT NULL AND major<>'' GROUP BY major ORDER BY count DESC,major LIMIT 30")
            topic = _native_column(columns, "special_topic")
            topics = query(f"SELECT {topic} AS name,COUNT(*) AS count FROM documents d "
                           f"WHERE deleted=0 AND trim(COALESCE({topic},''))<>'' "
                           f"GROUP BY {topic} ORDER BY count DESC,name LIMIT 30")
            if proj_mode in ("ready", "stale"):
                try:
                    fulltext = query(
                        "SELECT COUNT(*) AS n FROM main.documents d "
                        "JOIN res.resource_availability r ON r.cnki_id=d.cnki_id "
                        "WHERE d.deleted=0 AND r.state='ready'"
                    )[0]["n"]
                except sqlite3.Error:
                    proj_public["state"] = "unavailable"
                    fulltext = None
            elif proj_mode in ("not_configured", "empty"):
                fulltext = 0
            elif proj_mode == "external":
                fulltext = query("SELECT COUNT(*) AS n FROM documents WHERE deleted=0 AND cnki_id IN (" +
                                 ",".join("?" for _ in ready) + ")", ready)[0]["n"] if ready else 0
            else:
                fulltext = None
            tier_counts = dict.fromkeys(VALID_INST_TIERS, 0)
            track_counts = dict.fromkeys(VALID_IC_TRACKS, 0)
            if counts["total"] and _taxonomy_indexed(query):
                use_covering = deleted_total == 0 or (deleted_total <= 500 and len(deleted_ids) == deleted_total)
                for table, column, counts_by_key in (
                    ("paper_institution_tiers", "tier_key", tier_counts),
                    ("paper_ic_tracks", "track_key", track_counts),
                ):
                    if use_covering and deleted_total == 0:
                        tax_rows = query(f"SELECT {column} AS key,COUNT(DISTINCT paper_id) AS n "
                                         f"FROM {table} GROUP BY {column}")
                    elif use_covering:
                        tax_rows = query(
                            f"SELECT {column} AS key,COUNT(DISTINCT paper_id) AS n "
                            f"FROM {table} WHERE paper_id NOT IN ({_csv_placeholders(deleted_ids)}) "
                            f"GROUP BY {column}",
                            deleted_ids,
                        )
                    else:
                        tax_rows = query(f"SELECT {column} AS key,COUNT(DISTINCT t.paper_id) AS n "
                                         f"FROM {table} t JOIN documents d ON d.id=t.paper_id AND d.deleted=0 "
                                         f"GROUP BY {column}")
                    for row in tax_rows:
                        if row["key"] in counts_by_key:
                            counts_by_key[row["key"]] = row["n"]
            elif counts["total"]:
                for row in query(f"SELECT institution,{unit} AS unit_code,document FROM documents d WHERE deleted=0"):
                    doc = _data(row["document"])
                    for tier in classify_institution(doc.get("institution") or row["institution"],
                                                     doc.get("unit_code") or row["unit_code"])["tiers"]:
                        tier_counts[tier] += 1
                    for track in classify_ic_tracks(doc):
                        track_counts[track["key"]] += 1
        tier_institutions = {key: [] for key in VALID_INST_TIERS}
        for institution in institutions:
            institution.update(classify_institution(institution["name"], institution["unit_code"]))
            for tier in institution["tiers"]:
                tier_institutions[tier].append(institution)
        total_papers = int(counts["total"] or 0)
        fulltext_count = int(fulltext) if fulltext is not None else None
        result = {"scope": "metadata", "indexed": total_papers, "papers_total": total_papers,
                  "doctoral": int(counts["doctoral"] or 0), "master": int(counts["master"] or 0),
                  "fulltext_ready": fulltext_count, "fulltext_ready_total": fulltext_count,
                  "resource_projection": proj_public,
                  "year_range": {"min": counts["min_year"] or 1999,
                                 "max": counts["max_year"] or datetime.now(timezone.utc).year},
                  "institutions": institutions, "majors": majors,
                  "flag_counts": {key: counts[f"flag_{key}"] for key in flags},
                  "fund_counts": {key: counts[f"fund_{key}"] for key in funds}, "special_topics": topics,
                  "tier_counts": tier_counts, "track_counts": track_counts, "tier_institutions": tier_institutions}
        if cache_key is not None and proj_public.get("state") != "unavailable":
            with self._overview_lock:
                self._overview_cache = (cache_key, copy.deepcopy(result))
        return result

    def advisors(self, *, institution="", q="", degree="", limit=30):
        if len(institution) > 120 or len(q) > 120 or degree not in ("", "master", "doctoral") or not 1 <= limit <= 100:
            raise ValueError("invalid_advisor_query")
        where, values = ["p.deleted=0"], []
        if institution:
            where.append("a.institution=?")
            values.append(institution)
        if q:
            where.append("instr(lower(a.advisor_name),lower(?))>0")
            values.append(q)
        if degree:
            where.append("a.degree=?")
            values.append(degree)
        clause = " FROM paper_advisors a JOIN documents p ON p.id=a.paper_id WHERE " + " AND ".join(where)
        with self.index_reader() as query:
            groups = query("SELECT a.institution,a.advisor_name AS advisor,COUNT(DISTINCT a.paper_id) AS total,"
                           "SUM(CASE WHEN a.degree='doctoral' THEN 1 ELSE 0 END) AS doctoral,"
                           "SUM(CASE WHEN a.degree='master' THEN 1 ELSE 0 END) AS master,"
                           "MIN(a.degree_year) AS year_from,MAX(a.degree_year) AS year_to" + clause +
                           " GROUP BY a.institution,a.advisor_name ORDER BY total DESC,a.institution,a.advisor_name LIMIT ?",
                           (*values, limit))
            if groups:
                from collections import Counter
                pair_set = {(g["institution"], g["advisor"]) for g in groups}
                insts = list(dict.fromkeys(g["institution"] for g in groups))
                advs = list(dict.fromkeys(g["advisor"] for g in groups))
                detail_rows = query(
                    "SELECT a.institution,a.advisor_name AS advisor,a.major,json_extract(p.document,'$.keywords') AS keywords_json"
                    + clause +
                    f" AND a.institution IN ({_csv_placeholders(insts)}) AND a.advisor_name IN ({_csv_placeholders(advs)})",
                    (*values, *insts, *advs),
                )
                majors_by_pair = {}
                keywords_by_pair = {}
                for row in detail_rows:
                    pair = (row["institution"], row["advisor"])
                    if pair not in pair_set:
                        continue
                    if row["major"]:
                        majors_by_pair.setdefault(pair, Counter())[row["major"]] += 1
                    raw_kw = row["keywords_json"]
                    if raw_kw:
                        try:
                            kw_list = json.loads(raw_kw) if isinstance(raw_kw, str) else raw_kw
                        except ValueError:
                            kw_list = None
                        if isinstance(kw_list, list):
                            keywords_by_pair.setdefault(pair, Counter()).update(set(kw_list))
                for group in groups:
                    pair = (group["institution"], group["advisor"])
                    majors = majors_by_pair.get(pair, Counter())
                    keywords = keywords_by_pair.get(pair, Counter())
                    group.update(
                        top_majors=[{"name": name, "count": count} for name, count in sorted(majors.items(), key=lambda v: (-v[1], v[0]))[:5]],
                        top_keywords=[{"name": name, "count": count} for name, count in sorted(keywords.items(), key=lambda v: (-v[1], v[0]))[:10]],
                    )
                    group["doctoral"], group["master"] = int(group["doctoral"] or 0), int(group["master"] or 0)
        return {"items": groups}

    def references(self, paper_id, *, offset=0, limit=50, version=None, order=None):
        if (not 0 <= offset <= 10000000 or not 1 <= limit <= 100 or
                order is not None and not 1 <= order <= 1000000 or
                version is not None and not re.fullmatch(r"[a-f0-9]{32}", version)):
            raise ValueError("invalid_reference_page")
        with self.reader() as query:
            if not self._lookup(query, paper_id=paper_id):
                raise CatalogNotFound("not_found")
            states = query("SELECT * FROM cnki_reference_state WHERE paper_id=?", (paper_id,))
            current = states[0] if states else {"state": "missing", "version": None, "total": 0, "expected_total": None,
                                               "source_presence": "unknown", "empty_reason": None, "checked_at": None, "error": None}
            out = {"number": str(paper_id), **{k: current[k] for k in (
                "state", "version", "total", "expected_total", "source_presence", "empty_reason", "checked_at", "error")},
                "offset": offset, "limit": limit, "next_offset": None, "items": []}
            if out["checked_at"] is not None:
                out["checked_at"] = str(out["checked_at"])
            selected = version or current["version"]
            if not selected:
                if order is not None:
                    raise CatalogNotFound("reference_not_found")
                return out
            snapshots = query("SELECT * FROM cnki_reference_snapshots WHERE paper_id=? AND version=?", (paper_id, selected))
            if not snapshots:
                raise CatalogNotFound("reference_version_not_found")
            snapshot = snapshots[0]
            out.update(version=selected, total=snapshot["total"], expected_total=snapshot["expected_total"])
            if version:
                out.update(state=snapshot["state"], checked_at=snapshot["fetched_at"], error=None)
            if order is not None:
                rows = query("SELECT data FROM cnki_references WHERE paper_id=? AND version=? AND ordinal=?", (paper_id, selected, order))
                if not rows:
                    raise CatalogNotFound("reference_not_found")
                return {"number": str(paper_id), "version": selected, "item": _reference_item(_data(rows[0]["data"]))}
            rows = query("SELECT data FROM cnki_references WHERE paper_id=? AND version=? ORDER BY ordinal LIMIT ? OFFSET ?",
                         (paper_id, selected, limit, offset))
            out["items"] = [_reference_item(_data(row["data"])) for row in rows]
            end = offset + len(rows)
            out["next_offset"] = end if end < out["total"] else None
            if out["checked_at"] is not None:
                out["checked_at"] = str(out["checked_at"])
            return out

    def cited_by(self, paper_id):
        with self.reader() as query:
            target = self._lookup(query, paper_id=paper_id)
            if not target:
                raise CatalogNotFound("not_found")
            target_id = str(target["id"])
            rows = query(f"""SELECT p.id,p.document,r.ordinal,r.data FROM cnki_references r
                LEFT JOIN cnki_reference_state s ON s.paper_id=r.paper_id
                JOIN {self.table} p ON p.id=r.paper_id
                WHERE r.target_kind='cnki_paper' AND r.target_id=? AND p.deleted=0 AND p.id<>?
                  AND (s.version IS NULL OR s.version=r.version)
                ORDER BY COALESCE(p.degree_year,0) DESC,p.id DESC,r.ordinal""", (target_id, target["id"]))
        citing = {}
        for row in rows:
            pid = str(row["id"])
            if pid in citing:
                continue
            doc = _data(row["document"])
            ref = _data(row["data"]) if row["data"] else {}
            item = {k: doc.get(k) or "" for k in ("cnki_id", "title", "author", "institution", "major")}
            citing[pid] = dict(item, source="cnki", paper_id=pid, db_code=doc.get("db_code") or item["cnki_id"].partition(":")[0],
                               degree=doc.get("degree") or "unknown", authors=_split_list(item["author"]),
                               advisors=doc.get("advisors") or [], degree_year=doc.get("degree_year"), year=doc.get("degree_year"),
                               ref_index=int(row["ordinal"]), raw_text=ref.get("text") or ref.get("title") or "",
                               target_url="/cnki/papers/" + pid)
        doi = (_data(target["document"]).get("doi") or "").strip().lower()
        ieee = _ieee_citing(self.config.get("ieee_references_sqlite_path"), doi)
        return {"paper_id": target_id, "scope": "in_library", "total": len(citing) + len(ieee),
                "cnki_citing": list(citing.values()), "ieee_citing": ieee}

    def _search_filters(self, columns, *, degree, institution, major, clc, advisor, low, high, has_fulltext,
                        cnki_flag, fund_filter, special_topic, inst_tiers="", inst_any="", ic_tracks="",
                        indexed=True, resource_projection_state):
        where, values = ["d.deleted=0"], []
        if degree:
            where.append("d.degree=?")
            values.append(degree)
        for name, value in (("institution", institution), ("major", major), ("clc_codes", clc)):
            if value.strip():
                where.append(f"instr(lower(COALESCE(d.{name},'')),lower(?))>0")
                values.append(value.strip())
        if advisor:
            where.append("EXISTS (SELECT 1 FROM paper_advisors a WHERE a.paper_id=d.id AND a.advisor_name=?)")
            values.append(advisor)
        if low is not None:
            where.append("d.degree_year>=?")
            values.append(low)
        if high is not None:
            where.append("d.degree_year<=?")
            values.append(high)
        if has_fulltext:
            if resource_projection_state in ("ready", "stale"):
                expr = "EXISTS (SELECT 1 FROM res.resource_availability r WHERE r.cnki_id=d.cnki_id AND r.state='ready')"
                where.append("NOT " + expr if has_fulltext == "0" else expr)
            elif resource_projection_state in ("not_configured", "empty"):
                where.append("1=1" if has_fulltext == "0" else "1=0")
            elif resource_projection_state == "external":
                ready = self.resources.ready_ids()
                expr = "d.cnki_id IN (" + ",".join("?" for _ in ready) + ")" if ready else "1=0"
                where.append("NOT (" + expr + ")" if has_fulltext == "0" else expr)
                values.extend(ready)
            else:
                raise ValueError("invalid_resource_projection_state")
        if cnki_flag:
            where.append("(" + " OR ".join(_flag_expression(columns, key) for key in cnki_flag) + ")")
        if fund_filter:
            where.append("(" + _fund_expression(columns, fund_filter) + ")")
            if fund_filter not in FUND_FILTERS:
                values.append(fund_filter)
        if special_topic:
            topic_fields = " || ' ' || ".join(
                f"COALESCE({_native_column(columns, name)},'')" for name in ("special_topic", "sub_topic", "album"))
            where.append(f"instr(lower({topic_fields}),lower(?))>0")
            values.append(special_topic)
        unit = _native_column(columns, "unit_code")
        for keys, table, column, fallback in (
            (_parse_csv_keys(inst_tiers, allowed=VALID_INST_TIERS), "paper_institution_tiers", "tier_key",
             f"cnki_tiers(d.institution,{unit})"),
            (_parse_csv_keys(ic_tracks, allowed=VALID_IC_TRACKS), "paper_ic_tracks", "track_key",
             "cnki_tracks(d.document)"),
        ):
            if keys:
                clause = f"{column} IN ({_csv_placeholders(keys)})" if indexed else f"value IN ({_csv_placeholders(keys)})"
                subquery = f"{table} WHERE paper_id=d.id AND " if indexed else f"json_each({fallback}) WHERE "
                where.append(f"EXISTS (SELECT 1 FROM {subquery}{clause})")
                values.extend(keys)
        schools = _parse_csv_keys(inst_any)
        if schools:
            keys = tuple(sorted({normalize_institution_key(school, school) for school in schools}))
            raw_matches = _csv_placeholders(schools)
            key_matches = _csv_placeholders(keys)
            normalized = (f"EXISTS (SELECT 1 FROM paper_institution_tiers WHERE paper_id=d.id AND inst_key IN ({key_matches}))"
                          if indexed else f"cnki_institution_key(d.institution,{unit}) IN ({key_matches})")
            where.append(f"(lower(d.institution) IN ({raw_matches}) OR lower(COALESCE({unit},'')) "
                         f"IN ({raw_matches}) OR {normalized})")
            values.extend((*map(str.lower, schools), *map(str.lower, schools), *keys))
        return where, values

    def _taxonomy_filter_state(self, db, filters):
        indexed = _taxonomy_indexed(lambda sql: db.execute(sql).fetchall())
        if not indexed and any(filters.get(key) for key in ("inst_tiers", "inst_any", "ic_tracks")):
            # Older snapshots remain readable during rollout. Indexed snapshots use SQL only for filtering.
            db.create_function("cnki_tiers", 2,
                               lambda name, code: json.dumps(classify_institution(name, code)["tiers"]),
                               deterministic=True)
            db.create_function("cnki_tracks", 1,
                               lambda doc: json.dumps([track["key"] for track in classify_ic_tracks(_data(doc))]),
                               deterministic=True)
            db.create_function("cnki_institution_key", 2, normalize_institution_key, deterministic=True)
        return indexed

    def passages(self, paper_id, *, q="", terms="expand", offset=0, limit=50):
        from .cnki_fulltext import paper_passages
        with self.reader() as read:
            rows = read(f"SELECT cnki_id FROM {self.table} WHERE id=? AND deleted=0", (paper_id,))
        if not rows or not rows[0]["cnki_id"]:
            raise CatalogNotFound("not_found")
        if terms not in ("", "expand", "exact") or not 0 <= offset <= 10000000 or not 1 <= limit <= 200 or len(q) > 600:
            raise ValueError("invalid_cnki_query")
        return paper_passages(self.config, int(paper_id), cnki_id=rows[0]["cnki_id"],
                              q=q, terms=terms or "expand", offset=offset, limit=limit)

    def search(self, query, limit=20, cursor=None, *, field="all", sort="relevance", view="", k="20", terms="expand",
               degree="", institution="", major="", clc="", year_from="", year_to="", totals="", advisor="", has_fulltext="",
               cnki_flag="", fund_filter="", special_topic="", inst_tiers="", inst_any="", ic_tracks=""):
        if (not 1 <= limit <= 100 or field not in SEARCH_FIELDS or sort not in ("relevance", "year", *METRIC_SORTS) or
                view not in ("", "top") or terms not in ("", "expand", "exact") or degree not in ("", "doctoral", "master") or
                totals not in ("", "only", "defer") or has_fulltext not in ("", "0", "1")):
            raise ValueError("invalid_search_options")
        flag_keys = tuple(token.strip() for token in cnki_flag.split(",")) if cnki_flag else ()
        if len(flag_keys) > len(NATIVE_FLAGS) or any(key not in NATIVE_FLAGS for key in flag_keys):
            raise ValueError("invalid_cnki_flag")
        if max(len(fund_filter), len(special_topic)) > 80:
            raise ValueError("invalid_native_filter")
        fund_filter, special_topic = fund_filter.strip(), special_topic.strip()
        max_query_len = 600 if field == "body" else 200
        if (len(query) > max_query_len or max(len(institution), len(major), len(advisor)) > 120 or len(clc) > 32 or
                clc and not re.fullmatch(r"[A-Za-z0-9.+/-]+", clc)):
            raise ValueError("invalid_query")
        low, high = int(year_from) if year_from else None, int(year_to) if year_to else None
        if any(v is not None and not 1950 <= v <= 2200 for v in (low, high)) or low and high and low > high:
            raise ValueError("invalid_year_range")
        top = int(k or 20)
        if top not in (10, 20, 50, 100):
            raise ValueError("invalid_top_k")
        if view == "top":
            limit, sort = top, "relevance"
        signature = hashlib.sha256(json.dumps([query, field, sort, view, top, terms, degree, institution, major, clc,
                                               low, high, advisor, has_fulltext, cnki_flag, fund_filter, special_topic]).encode()).hexdigest()
        taxonomy = {
            key: ",".join(_parse_csv_keys(raw, allowed=allowed)) for key, raw, allowed in (
                ("inst_tiers", inst_tiers, VALID_INST_TIERS), ("inst_any", inst_any, None),
                ("ic_tracks", ic_tracks, VALID_IC_TRACKS),
            )
        }
        if any(taxonomy.values()):
            signature = hashlib.sha256((signature + json.dumps(taxonomy, sort_keys=True)).encode()).hexdigest()
        offset = 0
        if cursor:
            try:
                saved = json.loads(base64.urlsafe_b64decode(cursor))
                if saved["q"] != signature or type(saved["offset"]) is not int or not 0 <= saved["offset"] <= 10000000:
                    raise ValueError()
                offset = saved["offset"]
            except (ValueError, KeyError, TypeError):
                raise ValueError("invalid_cursor") from None
        term_mode = "exact" if terms == "exact" else "expand"
        filters = {
            "degree": degree, "institution": institution, "major": major, "clc": clc, "advisor": advisor,
            "low": low, "high": high, "has_fulltext": has_fulltext, "cnki_flag": flag_keys,
            "fund_filter": fund_filter, "special_topic": special_topic, **taxonomy,
        }
        exact_id = exact_filename = None
        if query.strip():
            try:
                exact_id, exact_filename = resolve(query, allow_bare=field == "all")
            except ValueError:
                pass
        if field == "body" and not (exact_id or exact_filename):
            from .cnki_fulltext import search_body
            return search_body(self, query, limit=limit, offset=offset, signature=signature, sort=sort, view=view,
                               top=top, terms=term_mode, totals=totals, **filters)
        groups = _parse_query(query, terms=term_mode) if query.strip() and not (exact_id or exact_filename) else []
        if query.strip() and not (exact_id or exact_filename) and not groups:
            raise ValueError("invalid_query")
        from_sql = "documents d"
        match_expr = _fts_expression(groups, field=None if field == "all" else field) if groups else ""
        explanation = {"terms": term_mode, "groups": _describe(groups)}
        if exact_id or exact_filename:
            explanation["number"] = exact_id or exact_filename
        from .cnki_resource_index import summary_from_projection_row
        proj_mode, coverage = self._search_projection(has_fulltext)
        res_by_cnki_id = {}
        with self._search_index(proj_mode, required=bool(has_fulltext)) as (db, proj_mode):
            if proj_mode == "unavailable":
                coverage["resource_projection"]["state"] = proj_mode
            indexed = self._taxonomy_filter_state(db, filters)

            def read(sql, args=()):
                return db.execute(sql, args).fetchall()

            columns = _index_columns(read)
            where, values = self._search_filters(columns, **filters, indexed=indexed,
                                                 resource_projection_state=proj_mode)
            if match_expr:
                from_sql = "metadata_fts f JOIN documents d ON d.id=f.rowid"
                where.append("metadata_fts MATCH ?")
                values.append(match_expr)
            if key := exact_id or exact_filename:
                where.append("(d.cnki_id=? OR lower(d.filename)=? OR d.id IN "
                             "(SELECT paper_id FROM paper_aliases WHERE alias_value=? OR alias_value=?))")
                values.extend((key, key.lower(), key, key.lower()))
            clause = " WHERE " + " AND ".join(where)
            total = read("SELECT COUNT(*) AS n FROM " + from_sql + clause, values)[0]["n"] if totals != "defer" else None
            rows = []
            if totals != "only":
                ordering = "COALESCE(d.degree_year,0) DESC,d.id DESC"
                if sort in METRIC_SORTS:
                    metric = _native_column(columns, METRIC_SORTS[sort])
                    ordering = f"({metric} IS NULL) ASC,COALESCE({metric},0) DESC," + ordering
                elif match_expr and sort == "relevance":
                    ordering = "bm25(metadata_fts) ASC," + ordering
                rows = read("SELECT d.id,d.document FROM " + from_sql + clause + " ORDER BY " + ordering + " LIMIT ? OFFSET ?",
                            (*values, limit + 1, offset))
            page_rows = [(row["id"], _data(row["document"])) for row in rows[:limit]]
            tracks = self._indexed_tracks(read, [row_id for row_id, _ in page_rows]) if indexed else {}
            if proj_mode in ("ready", "stale") and page_rows:
                cnki_ids = list(dict.fromkeys(doc["cnki_id"] for _, doc in page_rows if doc.get("cnki_id")))
                if cnki_ids:
                    for res_row in read(
                        "SELECT cnki_id, paper_id, db_code, item_key, state, reading_ready, pdf_state, "
                        "caj_state, document_state, document_version, source_format, toc_count, error_code "
                        f"FROM res.resource_availability WHERE cnki_id IN ({_csv_placeholders(cnki_ids)})",
                        cnki_ids,
                    ):
                        res_by_cnki_id[res_row["cnki_id"]] = dict(res_row)
        items = []
        for position, (row_id, doc) in enumerate(page_rows, offset + 1):
            if proj_mode in ("ready", "stale"):
                resource_summary = summary_from_projection_row(str(row_id), res_by_cnki_id.get(doc.get("cnki_id")),
                                                               absent="missing")
            elif proj_mode == "not_configured":
                resource_summary = summary_from_projection_row(str(row_id), None, absent="not_configured")
            elif proj_mode == "empty":
                resource_summary = summary_from_projection_row(str(row_id), None, absent="missing")
            else:
                resource_summary = None
            item = self._format_detail(row_id, doc, tracks.get(row_id), resource_summary=resource_summary)
            item["year"] = item["degree_year"]
            if view == "top":
                item["position"] = position
            items.append(item)
        return {"scope": "metadata", "items": items, "query": explanation, "total": total, **coverage,
                "next_cursor": base64.urlsafe_b64encode(json.dumps({"q": signature, "offset": offset + limit}).encode()).decode()
                if len(rows) > limit and view != "top" else None}


class CatalogNotFound(LookupError):
    pass


def _ieee_citing(path, doi):
    if not path or not doi:
        return []
    try:
        db = sqlite3.connect(Path(path).expanduser().resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    except sqlite3.OperationalError:
        return []
    with closing(db):
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        deadline = time.monotonic() + 8
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 20000)
        db.execute("BEGIN")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        refs = next((t for t in ("paper_references", "references", "ieee_references") if t in tables), None)
        if refs is None:
            return []

        def columns(table):
            return {r[1] for r in db.execute(f'PRAGMA table_info("{table}")')}

        def key(cols):
            return next((k for k in ("number", "citing_number", "paper_number", "paper_id", "article_number") if k in cols), None)

        cols = columns(refs)
        number = key(cols)
        predicates = [f"lower(r.{col})=?" for col in ("ref_doi", "doi") if col in cols]
        if "data" in cols:
            predicates.append("lower(json_extract(r.data,'$.doi'))=?")
        if not number or not predicates:
            return []
        joins = []
        where = ["(" + " OR ".join(predicates) + ")"]
        if "paper_reference_state" in tables and "version" in cols:
            state_cols = columns("paper_reference_state")
            state_key = key(state_cols)
            if state_key and "version" in state_cols:
                joins.append(f"LEFT JOIN paper_reference_state s ON s.{state_key}=r.{number}")
                where.append("(s.version IS NULL OR s.version=r.version)")
        select = ["r.*"]
        for table in ("papers", "docs"):
            if table not in tables:
                continue
            metadata = columns(table)
            pk = key(metadata) or ("id" if "id" in metadata else None)
            if pk:
                joins.append(f"JOIN {table} p ON p.{pk}=r.{number}")
                if "deleted" in metadata:
                    where.append("p.deleted=0")
                select.extend(f"p.{k} AS paper_{k}" for k in
                              ("title", "authors", "publication", "year", "doi", "document", "data") if k in metadata)
                break
        ordinal = next((k for k in ("ordinal", "ref_index") if k in cols), None)
        sql = (f'SELECT {",".join(select)} FROM "{refs}" r ' + " ".join(joins) + " WHERE " + " AND ".join(where)
               + f" ORDER BY r.{number}" + (f",r.{ordinal}" if ordinal else ""))
        papers = {}
        for row in db.execute(sql, [doi] * len(predicates)):
            r = dict(row)
            pid = str(r[number])
            if pid in papers or not re.fullmatch(r"[0-9]+", pid):
                continue
            ref = _data(r["data"]) if r.get("data") else {}
            raw_doc = r.get("paper_document") or r.get("paper_data")
            doc = _data(raw_doc) if raw_doc else {}

            def field(name, record_key=None):
                return (r.get("paper_" + name) or doc.get(name) or doc.get(record_key)
                        or r.get("citing_" + name) or ref.get("citing_" + name))


            authors = field("authors") or r.get("authors") or ""
            if isinstance(authors, list):
                authors = "; ".join(a if isinstance(a, str) else a.get("preferredName") or
                                    " ".join(filter(None, (a.get("firstName"), a.get("lastName")))) for a in authors)
            year = field("year", "publicationYear") or r.get("year")
            papers[pid] = dict(source="ieee", number=pid, paper_id=pid, title=field("title", "articleTitle") or r.get("title") or "",
                               authors=authors,
                               publication=field("publication", "publicationTitle") or r.get("publication") or "", year=int(year) if year else None,
                               doi=field("doi") or "", ref_index=int(r.get(ordinal) or 1),
                               raw_text=r.get("raw_text") or ref.get("text") or ref.get("title") or "",
                               target_url="/papers/" + pid)
        return list(papers.values())


def _reference_item(item):
    item = {k: v for k, v in item.items() if k in {"order", "label", "text", "title", "authors", "year", "doi",
            "arxiv_id", "cnki_key", "target_kind", "target_id", "target_number", "target_url"}}
    kind, target = item.get("target_kind"), str(item.get("target_number") or item.get("target_id") or "")
    expected = {"ieee_paper": "/papers/", "arxiv_paper": "/arxiv/papers/", "cnki_paper": "/cnki/papers/"}
    if kind in expected and re.fullmatch(r"[0-9]{1,64}", target):
        return dict(item, target_number=target, target_url=expected[kind] + target)
    if kind == "scholar":
        from urllib.parse import urlencode
        return dict(item, target_url="https://scholar.google.com/scholar?" + urlencode({"q": item.get("title") or item.get("text") or ""}))
    raise RuntimeError("invalid_cnki_reference_target")


def routes(catalog=None, *, resource_provider=None, prefix="/api/cnki"):
    from ..compat import env_get
    from .cnki_acquisition import AGENT_REQUESTS, READER_REQUESTS, acquisition_status
    from .cnki_agent import agent_resource_summary
    from .cnki_resources import ResourceError, resource_routes
    profile = env_get("SIFTRA_CNKI_READER_CONFIG", "CIRDC_CNKI_READER_CONFIG")
    if catalog is None and not profile:
        return []
    catalog = catalog or Catalog(profile, resources=resource_provider)
    if resource_provider is not None:
        catalog.resources = resource_provider
    is_agent = prefix.startswith("/api/agent/v1/")

    async def endpoint(request):
        try:
            params, path = request.query_params, request.url.path
            paper_id = request.path_params.get("paper_id")
            if path.endswith("/overview"):
                value = await run_in_threadpool(catalog.overview)
            elif path.endswith("/advisors"):
                value = await run_in_threadpool(catalog.advisors, institution=params.get("institution", ""), q=params.get("q", ""),
                                                degree=params.get("degree", ""), limit=int(params.get("limit", 30)))
            elif path.endswith("/resolve"):
                cnki_id, filename = resolve(params.get("id", ""))
                paper = await run_in_threadpool(catalog.paper, cnki_id=cnki_id, filename=filename)
                if not paper:
                    raise CatalogNotFound("not_found")
                if is_agent:
                    paper = {**paper, "resources": agent_resource_summary(paper["resources"], paper["paper_id"])}
                value = {"paper": paper}
            elif path.endswith("/passages"):
                value = await run_in_threadpool(catalog.passages, paper_id, q=params.get("q", ""),
                                                terms=params.get("terms", "expand"), offset=int(params.get("offset", 0)),
                                                limit=int(params.get("limit", 50)))
            elif path.endswith("/cited-by"):
                value = await run_in_threadpool(catalog.cited_by, paper_id)
            elif "/references" in path:
                value = await run_in_threadpool(catalog.references, paper_id, offset=int(params.get("offset", 0)),
                                                limit=int(params.get("limit", 50)), version=params.get("version"),
                                                order=request.path_params.get("order"))
            elif paper_id is not None:
                paper = await run_in_threadpool(catalog.paper, paper_id=paper_id)
                if not paper:
                    raise CatalogNotFound("not_found")
                acquisition = await run_in_threadpool(
                    acquisition_status, catalog.config, paper_id, paper["resources"],
                    status_prefix=AGENT_REQUESTS if is_agent else READER_REQUESTS,
                )
                if is_agent:
                    paper = {**paper, "resources": agent_resource_summary(paper["resources"], paper["paper_id"])}
                value = {"paper": {**paper, "acquisition": acquisition}}
            else:
                options = {key: params[key] for key in ("field", "sort", "view", "k", "terms", "degree", "institution", "major",
                                                        "clc", "year_from", "year_to", "totals", "advisor", "has_fulltext",
                                                        "cnki_flag", "fund_filter", "special_topic", "inst_tiers", "inst_any", "ic_tracks") if key in params}
                value = await run_in_threadpool(catalog.search, params.get("q", ""), int(params.get("limit", 20)), params.get("cursor"), **options)
                if is_agent:
                    value = {**value, "items": [
                        {**item, "resources": agent_resource_summary(item["resources"], item["paper_id"])}
                        if isinstance(item, dict) and "resources" in item else item
                        for item in value.get("items", [])
                    ]}
            return JSONResponse(value, headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})
        except CatalogNotFound as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        except ResourceError as exc:
            return JSONResponse({"error": exc.code}, status_code=exc.status)
        except ValueError:
            return JSONResponse({"error": "invalid_cnki_query"}, status_code=422)
        except (OSError, RuntimeError, sqlite3.Error, pymysql.MySQLError):
            return JSONResponse({"error": "cnki_catalog_unavailable"}, status_code=503)

    base = prefix.rstrip("/")
    catalog_routes = [Route(base + suffix, endpoint) for suffix in (
        "/papers", "/overview", "/advisors", "/resolve",
        "/papers/{paper_id:int}/passages", "/papers/{paper_id:int}/cited-by",
        "/papers/{paper_id:int}", "/papers/{paper_id:int}/references", "/papers/{paper_id:int}/references/{order:int}",
    )]
    if is_agent or catalog.config.get("resource_backend", "local") == "external":
        return catalog_routes
    return catalog_routes + resource_routes(catalog, catalog.resources)
