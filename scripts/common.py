"""Shared utilities for the academic presentation skill.

Standard library only. Keeps text normalization, hashing, logging and JSON IO
consistent across the pipeline so evidence checks and diffs are reproducible.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

SKILL_VERSION = "0.6.0"
SCHEMA_VERSION = "academic-slide-result/v1"
EXTRACTOR_VERSION = "extract-0.6.0-table-figure-cache"


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def extractor_options() -> dict[str, Any]:
    """Options that affect extraction output and therefore cache validity."""
    return {
        "extractor_version": EXTRACTOR_VERSION,
        "ocr_budget_sec": os.environ.get("PPT_OCR_BUDGET_SEC", "180"),
        "render_budget_sec": os.environ.get("PPT_RENDER_BUDGET_SEC", "300"),
        "allow_external_figures": os.environ.get("PPT_ALLOW_EXTERNAL_FIGURES", ""),
    }


def tool_versions() -> dict[str, str]:
    out: dict[str, str] = {
        "python": sys.version.split()[0],
        "skill": SKILL_VERSION,
        "extractor": EXTRACTOR_VERSION,
    }
    try:
        from importlib import metadata
        for pkg in ("python-pptx", "lxml", "Pillow", "python-docx", "pdfplumber"):
            try:
                out[pkg] = metadata.version(pkg)
            except Exception:
                out[pkg] = "unavailable"
    except Exception:
        pass
    for name in ("pdftotext", "pdftoppm", "pdfinfo", "pdffonts", "tesseract", "soffice"):
        try:
            import shutil
            out[name] = "found" if shutil.which(name) else "missing"
        except Exception:
            out[name] = "unknown"
    return out


def source_fingerprint(spec: dict[str, Any], extra: str | None = None) -> str:
    """Content + extractor-version fingerprint of source inputs.

    Templates and starting decks are intentionally excluded: changing a
    workorder or a template should not force PDF/OCR extraction again.
    """
    h = hashlib.sha256()
    h.update(SKILL_VERSION.encode("utf-8"))
    h.update(json.dumps(extractor_options(), ensure_ascii=False, sort_keys=True).encode("utf-8"))
    if extra:
        h.update(str(extra).encode("utf-8"))
    paths: list[Path] = []
    for key in ("case_file", "task_file"):
        if spec.get(key):
            paths.append(Path(str(spec[key])))
    for item in (spec.get("source_files") or []) + (spec.get("figure_files") or []):
        p = item.get("path") if isinstance(item, dict) else item
        if p:
            paths.append(Path(str(p)))
    seen: set[str] = set()
    for p in sorted(paths, key=lambda x: str(x)):
        try:
            if not p.exists() or not p.is_file():
                continue
            key = str(p.resolve())
            if key in seen:
                continue
            seen.add(key)
            h.update(p.name.encode("utf-8", "ignore"))
            h.update(str(p.stat().st_size).encode("ascii"))
            with p.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    h.update(chunk)
        except Exception:
            h.update(str(p).encode("utf-8", "ignore"))
    return h.hexdigest()


def ensure_dir(path: str | os.PathLike[str]) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p


def read_text(path: str | os.PathLike[str], default: str = "") -> str:
    p = Path(path)
    if not p.exists():
        return default
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return p.read_text(encoding=enc)
        except UnicodeDecodeError:
            continue
    return p.read_bytes().decode("utf-8", errors="ignore")


def read_json(path: str | os.PathLike[str], default: Any = None) -> Any:
    p = Path(path)
    if not p.exists():
        return default
    try:
        return json.loads(read_text(p))
    except Exception:
        return default


def write_json(path: str | os.PathLike[str], obj: Any) -> str:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return str(p)


def write_text(path: str | os.PathLike[str], text: str) -> str:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return str(p)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | os.PathLike[str]) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def append_log(log_path: str | os.PathLike[str], message: str) -> None:
    p = Path(log_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    line = f"- {now_iso()} | {message.strip()}\n"
    if not p.exists():
        p.write_text("# Run log\n\n", encoding="utf-8")
    with open(p, "a", encoding="utf-8") as f:
        f.write(line)


def normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def normalize_match(text: str) -> str:
    """Normalize text for evidence substring checks.

    Folds full-width characters, curly quotes/dashes, soft hyphens, line-break
    hyphenation and whitespace. Numbers and words are otherwise preserved.
    """
    s = unicodedata.normalize("NFKC", text or "")
    s = s.replace("\u00ad", "")
    s = s.replace("\u2018", "'").replace("\u2019", "'")
    s = s.replace("\u201c", '"').replace("\u201d", '"')
    s = s.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    s = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip().lower()


def cjk_ratio(text: str) -> float:
    chars = [c for c in (text or "") if not c.isspace()]
    if not chars:
        return 0.0
    cjk = sum(1 for c in chars if "\u4e00" <= c <= "\u9fff" or "\u3400" <= c <= "\u4dbf")
    return cjk / len(chars)


def detect_language(*texts: str, default: str = "en") -> str:
    joined = " ".join(t for t in texts if t)
    if not joined.strip():
        return default
    return "zh" if cjk_ratio(joined) >= 0.12 else "en"


_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:\d+(?:\.\d+)?\s*[×xX]\s*10\s*(?:\^|\u00b2)?\s*[-+]?\s*\d+"
    r"|\d+(?:[.,]\d+)?\s*[%％]?)"
)


def numeric_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for m in _NUM_RE.finditer(text or ""):
        tok = m.group(0)
        tok = re.sub(r"\s+", "", tok)
        tok = tok.replace("％", "%").replace("−", "-")
        tokens.append(tok)
    return tokens


def sentence_split(text: str) -> list[str]:
    text = normalize_ws(text)
    if not text:
        return []
    # Protect common abbreviations and decimal points before splitting.
    protected = text
    for abbr in ("e.g.", "i.e.", "et al.", "Fig.", "Figs.", "Eq.", "vs.", "Dr.", "Prof.", "No."):
        protected = protected.replace(abbr, abbr.replace(".", "\u2024"))
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9(\[])|(?<=[。！？])", protected)
    out: list[str] = []
    for p in parts:
        p = p.replace("\u2024", ".").strip()
        if p:
            out.append(p)
    return out


def truncate_text(text: str, max_chars: int) -> tuple[str, bool]:
    text = normalize_ws(text)
    if len(text) <= max_chars:
        return text, False
    cut = text[: max(1, max_chars - 1)]
    # Prefer the last sentence or word boundary.
    boundary = max(cut.rfind(". "), cut.rfind("。"), cut.rfind("; "), cut.rfind("；"), cut.rfind(" "))
    if boundary >= int(max_chars * 0.6):
        cut = cut[: boundary + 1]
    cut = cut.rstrip(" ,;，；")
    return cut + "…", True


def slugify(text: str, fallback: str = "case") -> str:
    s = unicodedata.normalize("NFKD", text or "")
    s = s.encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", s).strip("-._")
    return s[:80] or fallback


def rel_or_abs(path: str | os.PathLike[str], base: str | os.PathLike[str] | None = None) -> str:
    p = Path(path).resolve()
    if base is not None:
        try:
            return str(p.relative_to(Path(base).resolve()))
        except ValueError:
            pass
    return str(p)


def flatten_strings(value: Any, limit: int = 2000) -> list[str]:
    out: list[str] = []
    if isinstance(value, str):
        s = value.strip()
        if s:
            out.append(s)
    elif isinstance(value, dict):
        for v in value.values():
            out.extend(flatten_strings(v, limit))
    elif isinstance(value, list):
        for v in value:
            out.extend(flatten_strings(v, limit))
    if len(out) > limit:
        return out[:limit]
    return out


def allowed_media_roots(spec: dict[str, Any], work_dir: str | os.PathLike[str] | None = None) -> list[Path]:
    roots: list[Path] = []
    for key in ("input_dir",):
        if spec.get(key):
            roots.append(Path(str(spec[key])).resolve())
    if work_dir:
        roots.append(Path(work_dir).resolve())
    if spec.get("_work_dir"):
        roots.append(Path(str(spec["_work_dir"])).resolve())
    for src in spec.get("source_files") or []:
        try:
            roots.append(Path(str(src.get("path") if isinstance(src, dict) else src)).resolve().parent)
        except Exception:
            pass
    for key in ("template_path", "starting_deck_path"):
        if spec.get(key):
            try:
                roots.append(Path(str(spec[key])).resolve().parent)
            except Exception:
                pass
    out: list[Path] = []
    seen: set[str] = set()
    for r in roots:
        k = str(r)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def is_path_within_roots(path: str | os.PathLike[str], roots: list[Path]) -> bool:
    try:
        p = Path(path).resolve()
    except Exception:
        return False
    if os.environ.get("PPT_ALLOW_EXTERNAL_FIGURES", "").strip().lower() in {"1", "true", "yes"}:
        return True
    for r in roots:
        try:
            p.relative_to(Path(r).resolve())
            return True
        except Exception:
            continue
    return False


def unique_preserve(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = item.strip()
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out
