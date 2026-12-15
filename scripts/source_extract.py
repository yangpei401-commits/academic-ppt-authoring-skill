"""Extract page/chunk-level text and figure candidates from input materials.

Every extracted chunk gets a stable source_id, locator and hash so slides can
be traced back to the exact page/paragraph/table. No curves or data are
invented: figures are only saved from real embedded images or input images.
"""
from __future__ import annotations

import csv
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from common import ensure_dir, normalize_ws, read_json, read_text, sentence_split, sha256_bytes, sha256_file, write_json

CAPTION_RE = re.compile(r"^\s*((?:Fig(?:ure)?\.?)|(?:Table))\s*([0-9]+[A-Za-z]?)\b[.:]?\s*(.*)", re.I)
HEADING_RE = re.compile(
    r"^(?:\d+(?:\.\d+)*[.)]?\s+)?(?:Abstract|Introduction|Background|Related Work|Methods?|Materials and Methods|"
    r"Experimental|Results?|Discussion|Conclusions?|Limitations?|Future Work|References|Acknowledg(?:e)?ments?|"
    r"Appendix|摘要|引言|背景|方法|结果|讨论|结论|局限|参考文献)\b",
    re.I,
)


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _run(cmd: list[str], timeout: int = 120, cwd: str | None = None) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        return p.returncode, p.stdout.decode("utf-8", errors="ignore"), p.stderr.decode("utf-8", errors="ignore")
    except Exception as exc:
        return 999, "", str(exc)


def _clean_text(text: str) -> str:
    text = (text or "").replace("\x00", "")
    text = re.sub(r"\r\n?", "\n", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _looks_like_heading(line: str) -> bool:
    s = normalize_ws(line)
    if not (2 <= len(s) <= 90):
        return False
    if HEADING_RE.match(s):
        return True
    if re.match(r"^\d+(?:\.\d+)*[.)]?\s+[A-Z\u4e00-\u9fff]", s) and not s.endswith((".", "。", "?", "？", "!", "！")):
        return True
    if s.isupper() and len(s) <= 60 and not s.endswith((".", "。")):
        return True
    return False


def _split_paragraphs(text: str, max_chars: int = 1100) -> list[str]:
    text = _clean_text(text)
    if not text:
        return []
    raw = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if len(raw) == 1:
        lines = [ln.strip() for ln in raw[0].splitlines() if ln.strip()]
        raw = []
        buf: list[str] = []
        size = 0
        for ln in lines:
            if buf and size + len(ln) > 700:
                raw.append(" ".join(buf))
                buf = []
                size = 0
            buf.append(ln)
            size += len(ln) + 1
        if buf:
            raw.append(" ".join(buf))
    out: list[str] = []
    for block in raw:
        block = normalize_ws(block)
        if len(block) <= max_chars:
            out.append(block)
            continue
        buf = ""
        for sent in sentence_split(block):
            if buf and len(buf) + len(sent) + 1 > max_chars:
                out.append(buf.strip())
                buf = ""
            buf = (buf + " " + sent).strip()
        if buf:
            out.append(buf.strip())
    return out


def _pdf_pages(path: Path, work_dir: Path) -> tuple[list[str], str, list[str]]:
    warnings: list[str] = []
    # 1) PyMuPDF: best reading order when installed.
    if _has_module("fitz"):
        try:
            import fitz  # type: ignore

            doc = fitz.open(str(path))
            pages = [page.get_text("text") for page in doc]
            doc.close()
            if any(len(t.strip()) > 20 for t in pages):
                return [_clean_text(t) for t in pages], "pymupdf", warnings
        except Exception as exc:
            warnings.append(f"pymupdf_failed:{exc}")
    # 2) pdftotext default reading order (not -layout, which can merge two columns).
    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        tmp = Path(tempfile.mkstemp(prefix="src-", suffix=".txt", dir=str(work_dir))[1])
        code, _, err = _run([pdftotext, str(path), str(tmp)], timeout=120)
        if code == 0 and tmp.exists():
            text = tmp.read_text(encoding="utf-8", errors="ignore")
            pages = [p for p in text.split("\f")]
            if pages and not pages[-1].strip():
                pages = pages[:-1]
            try:
                tmp.unlink()
            except OSError:
                pass
            if any(len(t.strip()) > 20 for t in pages):
                return [_clean_text(t) for t in pages], "pdftotext", warnings
        else:
            warnings.append(f"pdftotext_failed:{err[:160]}")
    # 3) pypdf fallback.
    if _has_module("pypdf"):
        try:
            from pypdf import PdfReader  # type: ignore

            reader = PdfReader(str(path))
            if getattr(reader, "is_encrypted", False):
                try:
                    reader.decrypt("")
                except Exception:
                    warnings.append("pdf_encrypted")
            pages = []
            for page in reader.pages:
                try:
                    pages.append(page.extract_text() or "")
                except Exception:
                    pages.append("")
            if any(len(t.strip()) > 20 for t in pages):
                return [_clean_text(t) for t in pages], "pypdf", warnings
        except Exception as exc:
            warnings.append(f"pypdf_failed:{exc}")
    # 4) OCR fallback for scanned PDFs.
    pdftoppm = shutil.which("pdftoppm")
    tesseract = shutil.which("tesseract")
    if pdftoppm and tesseract:
        ocr_dir = ensure_dir(work_dir / "ocr" / path.stem)
        prefix = ocr_dir / "page"
        code, _, err = _run([pdftoppm, "-png", "-r", "150", str(path), str(prefix)], timeout=180)
        imgs = sorted(ocr_dir.glob("page-*.png"))
        if code == 0 and imgs:
            ocr_budget = float(os.environ.get("PPT_OCR_BUDGET_SEC", "180"))
            ocr_start = time.time()
            pages = []
            for img in imgs[:30]:
                elapsed = time.time() - ocr_start
                if elapsed >= ocr_budget:
                    warnings.append("ocr_budget_exhausted")
                    break
                remaining = max(10, int(ocr_budget - elapsed))
                code, out, err2 = _run([tesseract, str(img), "stdout", "-l", "eng+chi_sim"], timeout=min(90, remaining))
                if code != 0:
                    # Some containers ship only the English traineddata.
                    remaining = max(10, int(ocr_budget - (time.time() - ocr_start)))
                    code, out, err2 = _run([tesseract, str(img), "stdout", "-l", "eng"], timeout=min(90, remaining))
                pages.append(_clean_text(out) if code == 0 else "")
            if any(pages):
                warnings.append("ocr_used_for_scanned_pdf")
                return pages, "ocr_tesseract", warnings
        warnings.append(f"ocr_failed:{err[:160]}")
    return [], "none", warnings + ["pdf_text_extraction_failed"]


def _pdf_blocks(page_text: str) -> list[tuple[str, str]]:
    """Split a PDF page into (section, paragraph) blocks using line-level headings.

    pypdf/pdftotext often emit one visual line per text line without blank
    lines between paragraphs. Heading detection preserves section boundaries
    instead of concatenating headings into the next sentence.
    """
    lines = [ln.rstrip() for ln in _clean_text(page_text).splitlines()]
    blocks: list[tuple[str, str]] = []
    section = ""
    buf: list[str] = []

    def flush() -> None:
        nonlocal buf
        if not buf:
            return
        joined = "\n".join(buf)
        buf = []
        for para in _split_paragraphs(joined):
            if para:
                blocks.append((section, para))

    for line in lines:
        s = normalize_ws(line)
        if not s:
            flush()
            continue
        if _looks_like_heading(s):
            flush()
            section = s[:120]
            continue
        buf.append(line)
    flush()
    return blocks


def _title_candidate_from_lines(lines: list[str]) -> str:
    bad = re.compile(
        r"(arxiv|doi\b|https?://|www\.|proceedings|conference|journal|volume\b|vol\.\s*\d|copyright|©|"
        r"preprint|published as|under review|accepted (at|to)|ieee|acm|springer|elsevier|"
        r"^\s*(abstract|摘要|fig(?:ure)?\.?\s*\d|table\s*\d)\b)",
        re.I,
    )
    best = ""
    best_score = -1e9
    for idx, line in enumerate(lines[:24]):
        s = normalize_ws(line)
        if not s or len(s) < 8 or len(s) > 190:
            continue
        if _looks_like_heading(s) or bad.search(s):
            continue
        num_count = sum(ch.isdigit() for ch in s)
        if num_count > max(4, len(s) * 0.25):
            continue
        if s.endswith((".", "。")) and len(s) > 120:
            continue
        # Titles usually come early; do not let a long abstract sentence win.
        score = 62 - idx * 4
        if 18 <= len(s) <= 120:
            score += 18
        if re.search(r"[A-Za-z]", s) and sum(ch.isupper() for ch in s) >= 2:
            score += 5
        if s.endswith((".", "。", "?", "？", "!", "！")):
            score -= 10
        if re.match(r"^(we|this|these|our|the)\s+", s, re.I) and len(s) > 60:
            score -= 14
        score -= num_count * 3
        if score > best_score:
            best, best_score = s, score
    return best


def _extract_pdf_text(path: Path, source_id: str, work_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    pages, method, warnings = _pdf_pages(path, work_dir)
    chunks: list[dict[str, Any]] = []
    for pno, page_text in enumerate(pages, start=1):
        blocks = _pdf_blocks(page_text)
        for i, (block_section, para) in enumerate(blocks, start=1):
            section = block_section
            first = para.splitlines()[0] if para else ""
            if _looks_like_heading(first):
                section = normalize_ws(first)[:120]
            locator = f"p.{pno} ¶{i}"
            if section:
                locator += f" §{section}"
            chunks.append({
                "id": f"{source_id}-p{pno}-{i:02d}",
                "source_id": source_id,
                "locator": locator,
                "page": pno,
                "section": section,
                "text": para,
                "hash": sha256_bytes(para.encode("utf-8")),
            })
    title_candidate = ""
    if pages:
        title_candidate = _title_candidate_from_lines(pages[0].splitlines())
    meta = {"kind": "pdf", "pages": len(pages), "extraction_method": method, "warnings": warnings, "title_candidate": title_candidate or path.stem}
    return chunks, [], meta


def _extract_docx(path: Path, source_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    chunks: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    warnings: list[str] = []
    section = ""
    title_candidate = ""
    if _has_module("docx"):
        try:
            import docx  # type: ignore

            doc = docx.Document(str(path))
            for i, para in enumerate(doc.paragraphs, start=1):
                text = normalize_ws(para.text)
                if not text:
                    continue
                if not title_candidate and (i == 1 or "title" in (getattr(para.style, "name", "") or "").lower()):
                    title_candidate = text[:180]
                style = (getattr(para.style, "name", "") or "").lower()
                if "heading" in style or _looks_like_heading(text):
                    section = text[:120]
                locator = f"¶{i}" + (f" §{section}" if section else "")
                chunks.append({
                    "id": f"{source_id}-p{i:03d}",
                    "source_id": source_id,
                    "locator": locator,
                    "page": None,
                    "section": section,
                    "text": text,
                    "hash": sha256_bytes(text.encode("utf-8")),
                })
            for ti, table in enumerate(doc.tables, start=1):
                rows = [[normalize_ws(cell.text) for cell in row.cells] for row in table.rows]
                if not rows:
                    continue
                tbody = "\n".join(" | ".join(r) for r in rows)
                tables.append({"id": f"{source_id}-table{ti}", "source_id": source_id, "locator": f"Table {ti}", "rows": rows})
                chunks.append({
                    "id": f"{source_id}-t{ti}",
                    "source_id": source_id,
                    "locator": f"Table {ti} rows 1-{len(rows)}",
                    "page": None,
                    "section": section,
                    "text": tbody,
                    "hash": sha256_bytes(tbody.encode("utf-8")),
                })
            return chunks, tables, {"kind": "docx", "pages": None, "extraction_method": "python-docx", "warnings": warnings, "title_candidate": title_candidate or path.stem}
        except Exception as exc:
            warnings.append(f"python_docx_failed:{exc}")
    # XML fallback
    try:
        import zipfile
        import xml.etree.ElementTree as ET

        with zipfile.ZipFile(path) as zf:
            xml = zf.read("word/document.xml")
        root = ET.fromstring(xml)
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        paras = ["".join(t.text or "" for t in p.findall(".//w:t", ns)) for p in root.findall(".//w:p", ns)]
        for i, text in enumerate(paras, start=1):
            text = normalize_ws(text)
            if not text:
                continue
            if not title_candidate and i == 1:
                title_candidate = text[:180]
            if _looks_like_heading(text):
                section = text[:120]
            chunks.append({
                "id": f"{source_id}-p{i:03d}",
                "source_id": source_id,
                "locator": f"¶{i}" + (f" §{section}" if section else ""),
                "page": None,
                "section": section,
                "text": text,
                "hash": sha256_bytes(text.encode("utf-8")),
            })
        return chunks, [], {"kind": "docx", "pages": None, "extraction_method": "document_xml", "warnings": warnings, "title_candidate": title_candidate or path.stem}
    except Exception as exc:
        warnings.append(f"docx_xml_failed:{exc}")
    return chunks, tables, {"kind": "docx", "pages": None, "extraction_method": "none", "warnings": warnings + ["docx_extraction_failed"]}


def _extract_textdoc(path: Path, source_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    text = _clean_text(read_text(path))
    chunks: list[dict[str, Any]] = []
    section = ""
    title_candidate = ""
    for line in text.splitlines()[:20]:
        s = line.strip()
        if s.startswith("#"):
            cand = re.sub(r"^#{1,6}\s+", "", s).strip()
            if 4 <= len(cand) <= 180:
                title_candidate = cand
            break
        if s and 4 <= len(s) <= 180 and not _looks_like_heading(s):
            title_candidate = s
            break
    idx = 0
    lines = text.splitlines()
    buf: list[str] = []
    para_idx = 0

    def flush() -> None:
        nonlocal buf, para_idx, idx
        if not buf:
            return
        para = normalize_ws(" ".join(buf))
        buf = []
        if not para:
            return
        para_idx += 1
        for piece in _split_paragraphs(para):
            idx += 1
            locator = f"¶{para_idx}" + (f" §{section}" if section else "")
            chunks.append({
                "id": f"{source_id}-c{idx:03d}",
                "source_id": source_id,
                "locator": locator,
                "page": None,
                "section": section,
                "text": piece,
                "hash": sha256_bytes(piece.encode("utf-8")),
            })

    for line in lines:
        s = line.strip()
        if not s:
            flush()
            continue
        if re.match(r"^#{1,6}\s+", s):
            flush()
            section = re.sub(r"^#{1,6}\s+", "", s).strip()[:120]
            continue
        if _looks_like_heading(s) and not buf:
            section = s[:120]
            continue
        buf.append(s)
    flush()
    return chunks, [], {"kind": "text", "pages": None, "extraction_method": "plain_text", "warnings": [], "title_candidate": title_candidate or path.stem}


def _extract_csv(path: Path, source_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
    chunks: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    rows: list[list[str]] = []
    try:
        with open(path, "r", encoding="utf-8-sig", errors="ignore", newline="") as f:
            for row in csv.reader(f, delimiter=delimiter):
                rows.append([normalize_ws(c) for c in row])
    except Exception as exc:
        return chunks, tables, {"kind": "table", "pages": None, "extraction_method": "none", "warnings": [f"csv_failed:{exc}"]}
    rows = [r for r in rows if any(r)]
    if not rows:
        return chunks, tables, {"kind": "table", "pages": None, "extraction_method": "csv", "warnings": ["empty_table"], "title_candidate": path.stem}
    header = rows[0]
    body = rows[1:]
    tables.append({"id": f"{source_id}-table1", "source_id": source_id, "locator": f"rows 1-{len(rows)}", "rows": rows[:200]})
    for start in range(0, max(1, len(body)), 10):
        block = body[start:start + 10]
        lines = []
        for r in block:
            pairs = [f"{header[i] if i < len(header) else f'col{i+1}'}: {val}" for i, val in enumerate(r) if val]
            lines.append("; ".join(pairs))
        text = "\n".join(lines) if lines else " | ".join(header)
        locator = f"rows {start + 2}-{start + 1 + len(block)}"
        chunks.append({
            "id": f"{source_id}-r{start + 2:04d}",
            "source_id": source_id,
            "locator": locator,
            "page": None,
            "section": "",
            "text": text,
            "hash": sha256_bytes(text.encode("utf-8")),
        })
    return chunks, tables, {"kind": "table", "pages": None, "extraction_method": "csv", "warnings": [], "title_candidate": path.stem}


def _extract_xlsx(path: Path, source_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    chunks: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    rows_all: list[tuple[str, list[list[str]]]] = []
    warnings: list[str] = []
    try:
        if _has_module("openpyxl"):
            import openpyxl  # type: ignore

            wb = openpyxl.load_workbook(str(path), data_only=True, read_only=True)
            for ws in wb.worksheets:
                rows = [[normalize_ws("" if c is None else str(c)) for c in row] for row in ws.iter_rows(values_only=True)]
                rows = [r for r in rows if any(r)]
                if rows:
                    rows_all.append((ws.title, rows))
            wb.close()
        else:
            raise RuntimeError("openpyxl_not_installed")
    except Exception as exc:
        warnings.append(f"xlsx_extraction_failed:{exc}")
        return chunks, tables, {"kind": "table", "pages": None, "extraction_method": "none", "warnings": warnings}

    for si, (sheet, rows) in enumerate(rows_all, start=1):
        header = rows[0]
        body = rows[1:]
        tables.append({"id": f"{source_id}-sheet{si}", "source_id": source_id, "locator": f"sheet '{sheet}' rows 1-{len(rows)}", "rows": rows[:200]})
        for start in range(0, max(1, len(body)), 8):
            block = body[start:start + 8]
            lines = []
            for r in block:
                pairs = [f"{header[i] if i < len(header) else f'col{i+1}'}: {val}" for i, val in enumerate(r) if val]
                lines.append(f"[{sheet}] " + "; ".join(pairs))
            text = "\n".join(lines) if lines else f"[{sheet}] " + " | ".join(header)
            locator = f"sheet '{sheet}' rows {start + 2}-{start + 1 + len(block)}"
            chunks.append({
                "id": f"{source_id}-s{si}-r{start + 2:04d}",
                "source_id": source_id,
                "locator": locator,
                "page": None,
                "section": sheet,
                "text": text,
                "hash": sha256_bytes(text.encode("utf-8")),
            })
    return chunks, tables, {"kind": "table", "pages": None, "extraction_method": "openpyxl", "warnings": warnings, "title_candidate": path.stem}


def _extract_json_data(path: Path, source_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    obj = read_json(path, None)
    if obj is None:
        return [], [], {"kind": "data", "pages": None, "extraction_method": "none", "warnings": ["json_unreadable"]}
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    paras = _split_paragraphs(text)
    chunks = []
    for i, para in enumerate(paras, start=1):
        chunks.append({
            "id": f"{source_id}-j{i:02d}",
            "source_id": source_id,
            "locator": f"JSON block {i}",
            "page": None,
            "section": "",
            "text": para,
            "hash": sha256_bytes(para.encode("utf-8")),
        })
    return chunks, [], {"kind": "data", "pages": None, "extraction_method": "json", "warnings": [], "title_candidate": path.stem}


def _ocr_image(path: Path) -> str:
    tesseract = shutil.which("tesseract")
    if not tesseract:
        return ""
    code, out, _ = _run([tesseract, str(path), "stdout", "-l", "eng+chi_sim"], timeout=90)
    return _clean_text(out) if code == 0 else ""


def _image_info(path: Path) -> tuple[int | None, int | None]:
    try:
        from PIL import Image  # type: ignore

        with Image.open(path) as im:
            return im.size
    except Exception:
        return None, None


def _extract_pdf_figures(path: Path, source_id: str, figure_dir: Path) -> tuple[list[dict[str, Any]], list[str]]:
    figures: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen_hashes: dict[str, int] = {}
    if _has_module("fitz"):
        try:
            import fitz  # type: ignore

            doc = fitz.open(str(path))
            for pno, page in enumerate(doc, start=1):
                page_rect = page.rect
                page_start = len(figures)
                blocks = page.get_text("blocks")
                caption_blocks: list[tuple[float, float, float, float, str]] = []
                for b in blocks:
                    if len(b) >= 7 and b[6] != 0:
                        continue
                    text = normalize_ws(str(b[4]) if len(b) > 4 else "")
                    m = CAPTION_RE.match(text)
                    if m:
                        caption_blocks.append((float(b[0]), float(b[1]), float(b[2]), float(b[3]), text))
                for img_idx, img in enumerate(page.get_images(full=True), start=1):
                    xref, width, height = img[0], img[2], img[3]
                    if width < 120 or height < 90:
                        continue
                    try:
                        rects = page.get_image_rects(xref)
                    except Exception:
                        rects = []
                    if not rects:
                        continue
                    rect = rects[0]
                    info = doc.extract_image(xref)
                    data = info.get("image")
                    if not data:
                        continue
                    ext = (info.get("ext") or "png").lower()
                    if ext not in {"png", "jpg", "jpeg"}:
                        ext = "png"
                    digest = sha256_bytes(data)
                    if digest in seen_hashes:
                        idx = seen_hashes[digest]
                        if caption_blocks and not figures[idx].get("caption"):
                            nearest = sorted(caption_blocks, key=lambda c: min(abs(c[1] - rect.y1), abs(rect.y0 - c[3])))[0]
                            figures[idx].update({"caption": nearest[4][:500], "confidence": "high", "label": (CAPTION_RE.match(nearest[4]).group(1) + " " + CAPTION_RE.match(nearest[4]).group(2)) if CAPTION_RE.match(nearest[4]) else ""})
                        continue
                    label, caption, confidence = "", "", "medium"
                    if caption_blocks:
                        def dist(c: tuple[float, float, float, float, str]) -> float:
                            # Prefer captions directly below the image, then above.
                            if c[1] >= rect.y1 - 5:
                                return abs(c[1] - rect.y1) * 0.8
                            return abs(rect.y0 - c[3]) + 60.0
                        nearest = sorted(caption_blocks, key=dist)[0]
                        d = dist(nearest)
                        if d < max(page_rect.height * 0.55, 260):
                            caption = nearest[4][:500]
                            cm = CAPTION_RE.match(caption)
                            if cm:
                                label = f"{cm.group(1).replace('Figure', 'Fig.').rstrip('.')} {cm.group(2)}"
                            confidence = "high" if d < max(page_rect.height * 0.35, 180) else "medium"
                    fname = f"{source_id}_p{pno}_img{img_idx}.{ext if ext != 'jpg' else 'jpg'}"
                    out_path = figure_dir / fname
                    out_path.write_bytes(data)
                    rel = str(out_path)
                    figures.append({
                        "id": f"fig-{len(figures) + 1:03d}",
                        "path": rel,
                        "source_id": source_id,
                        "source_path": str(path),
                        "locator": f"p.{pno} embedded image {img_idx}" + (f" ({label})" if label else ""),
                        "label": label,
                        "caption": caption,
                        "confidence": confidence,
                        "width": width,
                        "height": height,
                        "sha256": digest,
                        "insertable": True,
                        "kind": "raster",
                        "extraction": "pymupdf_embedded_image",
                    })
                    seen_hashes[digest] = len(figures) - 1
                # Vector/multi-panel figures often have no embedded raster at all.
                # Save a labelled crop of the real PDF page around the caption.
                page_added = figures[page_start:]
                if caption_blocks and not any(f.get("caption") for f in page_added):
                    for ci, (cx0, cy0, cx1, cy1, ctext) in enumerate(caption_blocks[:2], start=1):
                        try:
                            cm = CAPTION_RE.match(ctext)
                            label = ""
                            if cm:
                                label = f"{cm.group(1).replace('Figure', 'Fig.').rstrip('.')} {cm.group(2)}"
                            margin = page_rect.width * 0.05
                            left = max(page_rect.x0 + 4, min(cx0, margin))
                            right = min(page_rect.x1 - 4, page_rect.x1 - margin)
                            top = max(page_rect.y0 + 4, cy0 - page_rect.height * 0.46)
                            bottom = min(page_rect.y1 - 4, cy1 + page_rect.height * 0.10)
                            if bottom - top < 90:
                                top = max(page_rect.y0 + 4, bottom - page_rect.height * 0.35)
                            clip = fitz.Rect(left, top, right, bottom)
                            pix = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), clip=clip, alpha=False)
                            data = pix.tobytes("png")
                            digest = sha256_bytes(data)
                            if digest in seen_hashes:
                                continue
                            fname = f"{source_id}_p{pno}_crop{ci}.png"
                            out_path = figure_dir / fname
                            out_path.write_bytes(data)
                            figures.append({
                                "id": f"fig-{len(figures) + 1:03d}",
                                "path": str(out_path),
                                "source_id": source_id,
                                "source_path": str(path),
                                "locator": f"p.{pno} page crop" + (f" ({label})" if label else ""),
                                "label": label,
                                "caption": ctext[:500],
                                "confidence": "medium" if label else "low",
                                "width": pix.width,
                                "height": pix.height,
                                "sha256": digest,
                                "insertable": True,
                                "kind": "page_crop",
                                "content_kind": "table" if ctext.lower().lstrip().startswith("table") else "figure",
                                "extraction": "pymupdf_page_crop",
                                "crop_box": [round(left, 1), round(top, 1), round(right, 1), round(bottom, 1)],
                            })
                            seen_hashes[digest] = len(figures) - 1
                        except Exception as crop_exc:
                            warnings.append(f"page_crop_failed:p{pno}:{crop_exc}")
            doc.close()
            if figures:
                return figures, warnings
        except Exception as exc:
            warnings.append(f"fitz_figure_extraction_failed:{exc}")
    # pypdf embedded images, no caption association.
    if _has_module("pypdf"):
        try:
            from pypdf import PdfReader  # type: ignore

            reader = PdfReader(str(path))
            for pno, page in enumerate(reader.pages, start=1):
                try:
                    images = list(page.images)
                except Exception:
                    images = []
                for idx, image in enumerate(images, start=1):
                    data = getattr(image, "data", None)
                    if not data:
                        continue
                    digest = sha256_bytes(data)
                    if digest in seen_hashes:
                        continue
                    try:
                        from PIL import Image  # type: ignore

                        with Image.open(io.BytesIO(data)) as im:
                            w, h = im.size
                            if w < 120 or h < 90:
                                continue
                            buf = io.BytesIO()
                            im.convert("RGB").save(buf, format="PNG")
                            data = buf.getvalue()
                    except Exception:
                        w = h = None
                    out_path = figure_dir / f"{source_id}_p{pno}_img{idx}.png"
                    out_path.write_bytes(data)
                    figures.append({
                        "id": f"fig-{len(figures) + 1:03d}",
                        "path": str(out_path),
                        "source_id": source_id,
                        "source_path": str(path),
                        "locator": f"p.{pno} embedded image {idx}",
                        "label": "",
                        "caption": "",
                        "confidence": "medium",
                        "width": w,
                        "height": h,
                        "sha256": digest,
                        "insertable": True,
                        "kind": "raster",
                        "extraction": "pypdf_embedded_image",
                    })
                    seen_hashes[digest] = len(figures) - 1
        except Exception as exc:
            warnings.append(f"pypdf_figure_extraction_failed:{exc}")
    return figures, warnings


def extract_all(spec: dict[str, Any], work_dir: str | os.PathLike[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    work_dir = ensure_dir(work_dir).resolve()
    figure_dir = ensure_dir(work_dir / "figures").resolve()
    documents: list[dict[str, Any]] = []
    chunks: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    figures: list[dict[str, Any]] = []
    warnings: list[str] = []
    used_ids: dict[str, int] = {}

    def unique_id(name: str) -> str:
        base = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name).stem)[:48] or "source"
        count = used_ids.get(base, 0) + 1
        used_ids[base] = count
        return base if count == 1 else f"{base}_{count}"

    for item in spec.get("source_files", []):
        path = Path(item["path"])
        if not path.exists():
            warnings.append(f"source_missing:{path}")
            continue
        ext = path.suffix.lower()
        source_id = unique_id(path.name)
        meta: dict[str, Any] = {"kind": ext.lstrip("."), "pages": None, "extraction_method": "none", "warnings": []}
        doc_chunks: list[dict[str, Any]] = []
        doc_tables: list[dict[str, Any]] = []
        try:
            if ext == ".pdf":
                doc_chunks, doc_tables, meta = _extract_pdf_text(path, source_id, work_dir)
                figs, fwarn = _extract_pdf_figures(path, source_id, figure_dir)
                figures.extend(figs)
                warnings.extend(fwarn)
            elif ext == ".docx":
                doc_chunks, doc_tables, meta = _extract_docx(path, source_id)
            elif ext in {".txt", ".md", ".rtf"}:
                doc_chunks, doc_tables, meta = _extract_textdoc(path, source_id)
            elif ext in {".csv", ".tsv"}:
                doc_chunks, doc_tables, meta = _extract_csv(path, source_id)
            elif ext in {".xlsx", ".xls"}:
                doc_chunks, doc_tables, meta = _extract_xlsx(path, source_id)
            elif ext in {".json", ".jsonl"}:
                doc_chunks, doc_tables, meta = _extract_json_data(path, source_id)
            elif ext in {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp", ".svg"}:
                w, h = _image_info(path)
                insertable = ext != ".svg"
                if ext == ".svg":
                    warnings.append(f"svg_not_directly_insertable:{path.name}")
                figures.append({
                    "id": f"fig-{len(figures) + 1:03d}",
                    "path": str(path.resolve()),
                    "source_id": source_id,
                    "source_path": str(path.resolve()),
                    "locator": f"input image {path.name}",
                    "label": "",
                    "caption": "",
                    "confidence": "medium",
                    "width": w,
                    "height": h,
                    "sha256": sha256_file(path),
                    "insertable": insertable,
                    "kind": "image",
                    "extraction": "input_image",
                })
                ocr_text = _ocr_image(path) if ext != ".svg" else ""
                if len(ocr_text) >= 30:
                    chunks.append({
                        "id": f"{source_id}-ocr",
                        "source_id": source_id,
                        "locator": "image OCR",
                        "page": None,
                        "section": "",
                        "text": ocr_text,
                        "hash": sha256_bytes(ocr_text.encode("utf-8")),
                    })
                    doc_chunks.append(chunks[-1])
                    meta = {"kind": "image", "pages": None, "extraction_method": "image_ocr", "warnings": []}
                else:
                    meta = {"kind": "image", "pages": None, "extraction_method": "none", "warnings": []}
            else:
                meta["warnings"] = [f"unsupported_source_extension:{ext}"]
        except Exception as exc:
            meta["warnings"] = [f"extraction_exception:{exc}"]
            warnings.append(f"source_extraction_failed:{path.name}:{exc}")
        documents.append({
            "source_id": source_id,
            "path": str(path.resolve()),
            "name": path.name,
            "kind": meta.get("kind", ext.lstrip(".")),
            "pages": meta.get("pages"),
            "extraction_method": meta.get("extraction_method", "none"),
            "title_candidate": meta.get("title_candidate") or path.stem,
            "warnings": meta.get("warnings", []),
            "sha256": sha256_file(path),
            "size_bytes": path.stat().st_size,
            "chunk_count": len(doc_chunks),
        })
        chunks.extend(doc_chunks)
        tables.extend(doc_tables)
        for w in meta.get("warnings", []):
            if w not in warnings:
                warnings.append(w)

    # Deduplicate chunks while preserving order.
    seen_chunk: set[str] = set()
    unique_chunks: list[dict[str, Any]] = []
    for c in chunks:
        if c["id"] not in seen_chunk:
            seen_chunk.add(c["id"])
            unique_chunks.append(c)
    source_index = {
        "schema_version": "source-index/v1",
        "documents": documents,
        "chunks": unique_chunks,
        "tables": tables,
        "warnings": warnings,
        "stats": {
            "documents": len(documents),
            "chunks": len(unique_chunks),
            "tables": len(tables),
            "figures": len(figures),
        },
    }
    figure_index = {
        "schema_version": "figure-index/v1",
        "figures": figures,
        "warnings": sorted(set(warnings)),
    }
    write_json(work_dir / "source_index.json", source_index)
    write_json(work_dir / "figure_index.json", figure_index)
    return source_index, figure_index
