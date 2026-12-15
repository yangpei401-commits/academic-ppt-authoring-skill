"""Evidence verification, numeric audit, structural checks and export rendering.

All checks are grounded in the actual deck and source index. When a real
Office renderer is unavailable, the module writes clearly labelled Pillow
layout-proxy previews and reports render_status=proxy_only instead of
pretending a real Office PDF exists.
"""
from __future__ import annotations

import importlib.util
import io
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

from common import ensure_dir, normalize_match, normalize_ws, numeric_tokens, read_json, sha256_file, truncate_text, write_json


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _run(cmd: list[str], timeout: int = 180, cwd: str | None = None) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        return p.returncode, p.stdout.decode("utf-8", errors="ignore"), p.stderr.decode("utf-8", errors="ignore")
    except Exception as exc:
        return 999, "", str(exc)


# ---------------------------------------------------------------------------
# Evidence verification
# ---------------------------------------------------------------------------

def _locator_base(locator: str) -> str:
    s = normalize_ws(locator or "")
    return s.split(" §")[0].strip().lower()


def _strip_punct(s: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", normalize_match(s))


def _quote_matches_chunk(quote: str, chunk_text: str) -> tuple[bool, str]:
    q = normalize_match(quote)
    t = normalize_match(chunk_text)
    if not q:
        return False, "empty_quote"
    if q in t:
        return True, "exact_normalized"
    if "..." in q or "…" in q:
        parts = [p.strip() for p in re.split(r"\.\.\.|…", q) if p.strip()]
        if parts:
            pos = 0
            ok = True
            for p in parts:
                idx = t.find(p, pos)
                if idx < 0:
                    ok = False
                    break
                pos = idx + len(p)
            if ok:
                return True, "ellipsis_segments"
    qs, ts = _strip_punct(quote), _strip_punct(chunk_text)
    if qs and qs in ts:
        return True, "alnum_normalized"
    return False, "not_found"


def verify_evidence(workorder: dict[str, Any], source_index: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    chunks = source_index.get("chunks", [])
    by_source: dict[str, list[dict[str, Any]]] = {}
    for c in chunks:
        by_source.setdefault(c.get("source_id", ""), []).append(c)
    slides_out: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    total_ev = 0
    verified_ev = 0

    for idx, s in enumerate(workorder.get("slides") or [], start=1):
        slide_evidence: list[dict[str, Any]] = []
        optional = bool(s.get("evidence_optional") or s.get("role") in {"title", "sources"})
        for ev in s.get("evidence") or []:
            total_ev += 1
            source_id = ev.get("source_id") or ""
            locator = ev.get("locator") or ""
            quote = ev.get("quote") or ""
            candidates: list[dict[str, Any]] = []
            if source_id and source_id in by_source:
                candidates = by_source[source_id]
            else:
                candidates = chunks
            specific = [c for c in candidates if _locator_base(c.get("locator", "")) == _locator_base(locator)]
            ordered = specific + [c for c in candidates if c not in specific]
            matched_chunk = None
            method = "not_found"
            for c in ordered:
                ok, why = _quote_matches_chunk(quote, c.get("text", ""))
                if ok:
                    matched_chunk = c
                    method = why
                    break
            verified = matched_chunk is not None
            locator_corrected = False
            if verified:
                verified_ev += 1
                matched_loc = matched_chunk.get("locator", "")
                if _locator_base(matched_loc) != _locator_base(locator) or matched_chunk.get("source_id") != source_id:
                    locator_corrected = True
            else:
                issues.append({
                    "type": "evidence_quote_not_found",
                    "slide": idx,
                    "source_id": source_id,
                    "locator": locator,
                    "quote_excerpt": truncate_text(quote, 160)[0],
                    "severity": "error",
                })
            slide_evidence.append({
                "source_id": source_id,
                "locator": locator,
                "quote": quote,
                "role": ev.get("role") or "claim",
                "verified": verified,
                "verification_method": method,
                "matched_source_id": matched_chunk.get("source_id") if matched_chunk else None,
                "matched_locator": matched_chunk.get("locator") if matched_chunk else None,
                "locator_corrected": locator_corrected,
            })
        verified_count = sum(1 for e in slide_evidence if e["verified"])
        unverified_count = len(slide_evidence) - verified_count
        if not optional and unverified_count > 0:
            issues.append({
                "type": "slide_has_unverified_evidence",
                "slide": idx,
                "unverified_count": unverified_count,
                "severity": "warning",
            })
        if not optional and not slide_evidence:
            issues.append({
                "type": "content_slide_missing_evidence",
                "slide": idx,
                "severity": "warning",
            })
        slides_out.append({
            "slide": idx,
            "id": s.get("id") or f"S{idx}",
            "role": s.get("role"),
            "title": s.get("title"),
            "claim": s.get("claim") or "",
            "evidence": slide_evidence,
            "figure": s.get("figure"),
            "evidence_optional": optional,
            "verified_count": verified_count,
            "unverified_count": unverified_count,
            "evidence_status": "not_required" if optional and not slide_evidence else ("verified" if unverified_count == 0 and verified_count > 0 else "unverified"),
        })

    evidence_map = {
        "schema_version": "content-map/v1",
        "case_id": workorder.get("case_id"),
        "slides": slides_out,
        "summary": {
            "slides": len(slides_out),
            "evidence_items": total_ev,
            "verified_items": verified_ev,
            "unverified_items": total_ev - verified_ev,
            "issues": len(issues),
        },
    }
    verification = {
        "evidence_items": total_ev,
        "verified_items": verified_ev,
        "unverified_items": total_ev - verified_ev,
        "all_content_slides_verified": not any(i["type"] in {"slide_has_unverified_evidence", "content_slide_missing_evidence"} for i in issues),
        "issues": issues,
    }
    return evidence_map, verification


# ---------------------------------------------------------------------------
# Numeric audit
# ---------------------------------------------------------------------------

def _allowed_numbers(source_index: dict[str, Any], workorder: dict[str, Any], spec: dict[str, Any]) -> set[str]:
    allowed: set[str] = set()
    for c in source_index.get("chunks", []):
        allowed.update(numeric_tokens(c.get("text", "")))
    for s in workorder.get("slides") or []:
        for ev in s.get("evidence") or []:
            allowed.update(numeric_tokens(ev.get("quote", "")))
            allowed.update(numeric_tokens(ev.get("locator", "")))
        if s.get("figure"):
            allowed.update(numeric_tokens(str(s["figure"].get("locator") or "")))
            allowed.update(numeric_tokens(str(s["figure"].get("caption") or "")))
    # Metadata numbers (slide count, audience/time constraints, source names).
    for key in ("title", "audience", "case_id", "footer"):
        allowed.update(numeric_tokens(str(spec.get(key) or "")))
    for d in source_index.get("documents", []):
        allowed.update(numeric_tokens(d.get("name", "")))
    allowed.update({str(i) for i in range(1, 41)})
    return allowed


def numeric_audit(workorder: dict[str, Any], source_index: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    allowed = _allowed_numbers(source_index, workorder, spec)
    issues: list[dict[str, Any]] = []
    checked = 0
    for idx, s in enumerate(workorder.get("slides") or [], start=1):
        # Strict content fields.
        content_fields: list[tuple[str, str]] = [
            ("title", str(s.get("title") or "")),
            ("claim", str(s.get("claim") or "")),
        ]
        for bi, b in enumerate(s.get("bullets") or [], start=1):
            content_fields.append((f"bullet_{bi}", str(b)))
        for key, text in content_fields:
            for tok in numeric_tokens(text):
                checked += 1
                if tok not in allowed:
                    issues.append({
                        "type": "numeric_token_not_in_source",
                        "slide": idx,
                        "field": key,
                        "token": tok,
                        "context": truncate_text(text, 130)[0],
                        "severity": "error",
                    })
        # Notes: allow slide/page locator numbers and small slide numbers.
        notes = str(s.get("notes") or "")
        notes_allowed = set(allowed)
        notes_allowed.update({str(i) for i in range(1, 41)})
        for tok in numeric_tokens(notes):
            checked += 1
            if tok not in notes_allowed:
                issues.append({
                    "type": "numeric_token_not_in_source_notes",
                    "slide": idx,
                    "field": "notes",
                    "token": tok,
                    "context": truncate_text(notes, 130)[0],
                    "severity": "warning",
                })
    return {
        "checked_tokens": checked,
        "issue_count": len(issues),
        "issues": issues,
        "allowed_token_count": len(allowed),
    }


# ---------------------------------------------------------------------------
# Structural checks
# ---------------------------------------------------------------------------

def _shape_text(sh: Any) -> str:
    try:
        if sh.has_text_frame:
            return sh.text_frame.text or ""
        if getattr(sh, "has_table", False) and sh.has_table:
            return "\n".join("\t".join(c.text for c in row.cells) for row in sh.table.rows)
    except Exception:
        pass
    return ""


def _iter_shapes(shapes: Any):
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    for sh in shapes:
        yield sh
        if sh.shape_type == MSO_SHAPE_TYPE.GROUP:
            try:
                yield from _iter_shapes(sh.shapes)
            except Exception:
                pass


def _estimate_height_pt(paragraphs: list[str], width_pt: float, font_pt: float) -> float:
    import math

    from common import cjk_ratio

    total = 0.0
    for text in paragraphs:
        if not text:
            continue
        cjk = cjk_ratio(text)
        avg_w = font_pt * (0.50 + 0.50 * cjk)
        cpl = max(4, int(max(10.0, width_pt * 0.92) / avg_w))
        lines = max(1, math.ceil(len(text) / cpl))
        total += lines * font_pt * 1.22 + 4.0
    return total * 1.08


def _effective_font_size(sh: Any, is_title: bool = False) -> float:
    sizes: list[float] = []
    try:
        for p in sh.text_frame.paragraphs:
            try:
                if p.font.size is not None:
                    sizes.append(float(p.font.size.pt))
            except Exception:
                pass
            for r in p.runs:
                try:
                    if r.font.size is not None:
                        sizes.append(float(r.font.size.pt))
                except Exception:
                    pass
    except Exception:
        pass
    return max(sizes) if sizes else (30.0 if is_title else 16.0)


def structural_checks(pptx_path: str | os.PathLike[str], spec: dict[str, Any], build_info: dict[str, Any], workorder: dict[str, Any]) -> dict[str, Any]:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    prs = Presentation(str(pptx_path))
    sw, sh = int(prs.slide_width), int(prs.slide_height)
    issues: list[dict[str, Any]] = []
    slide_reports: list[dict[str, Any]] = []
    slides = list(prs.slides)
    n = len(slides)
    target = spec.get("slide_count")
    exact = bool(spec.get("slide_count_exact"))
    if spec.get("mode") == "generate" and exact and target and n != int(target):
        issues.append({"type": "slide_count_mismatch", "expected": int(target), "actual": n, "severity": "error"})
    if spec.get("min_slides") and n < int(spec["min_slides"]):
        issues.append({"type": "slide_count_below_min", "min": spec["min_slides"], "actual": n, "severity": "error"})
    if spec.get("max_slides") and n > int(spec["max_slides"]):
        issues.append({"type": "slide_count_above_max", "max": spec["max_slides"], "actual": n, "severity": "error"})

    for idx, slide in enumerate(slides, start=1):
        sl_issues: list[str] = []
        title = ""
        try:
            if slide.shapes.title is not None:
                title = normalize_ws(slide.shapes.title.text)
        except Exception:
            pass
        all_texts: list[str] = []
        overflow_shapes: list[dict[str, Any]] = []
        out_of_bounds: list[dict[str, Any]] = []
        stretched: list[dict[str, Any]] = []
        tol = int(min(sw, sh) * 0.01)
        for s in _iter_shapes(slide.shapes):
            text = _shape_text(s)
            if text.strip():
                all_texts.append(text.strip())
            left, top, width, height = int(s.left or 0), int(s.top or 0), int(s.width or 0), int(s.height or 0)
            if left < -tol or top < -tol or left + width > sw + tol or top + height > sh + tol:
                out_of_bounds.append({"name": getattr(s, "name", ""), "rect": [left, top, width, height]})
            if s.has_text_frame and text.strip() and width > int(sw * 0.12) and height > int(sh * 0.055):
                is_title = False
                try:
                    is_title = s == slide.shapes.title or (getattr(s, "is_placeholder", False) and str(s.placeholder_format.type).startswith("PP_PLACEHOLDER_TYPE.TITLE"))
                except Exception:
                    pass
                font_pt = _effective_font_size(s, is_title=is_title)
                paragraphs = [p.text for p in s.text_frame.paragraphs if p.text.strip()]
                req = _estimate_height_pt(paragraphs, width / 12700.0, font_pt)
                avail = height / 12700.0
                if req > avail * 1.18 + 4.0:
                    overflow_shapes.append({"name": getattr(s, "name", ""), "required_pt": round(req, 1), "available_pt": round(avail, 1), "font_pt": font_pt})
            if s.shape_type == MSO_SHAPE_TYPE.PICTURE:
                try:
                    iw, ih = s.image.size
                    if iw and ih and width and height:
                        src_ratio = iw / float(ih)
                        dst_ratio = width / float(height)
                        if abs(src_ratio - dst_ratio) / max(src_ratio, 1e-6) > 0.04:
                            stretched.append({"name": getattr(s, "name", ""), "source_ratio": round(src_ratio, 4), "display_ratio": round(dst_ratio, 4)})
                except Exception:
                    pass
        joined = "\n".join(all_texts)
        if not title:
            sl_issues.append("missing_title")
        if re.search(r"(click to add|单击此处添加|lorem ipsum|\bTODO\b|\bTBD\b|placeholder text)", joined, re.I):
            sl_issues.append("unresolved_placeholder_text")
        if out_of_bounds:
            sl_issues.append("shape_out_of_slide_bounds")
            issues.append({"type": "shape_out_of_slide_bounds", "slide": idx, "shapes": out_of_bounds[:5], "severity": "warning"})
        if overflow_shapes:
            sl_issues.append("possible_text_overflow")
            issues.append({"type": "possible_text_overflow", "slide": idx, "shapes": overflow_shapes[:5], "severity": "warning"})
        if stretched:
            sl_issues.append("image_aspect_distorted")
            issues.append({"type": "image_aspect_distorted", "slide": idx, "images": stretched[:3], "severity": "warning"})
        notes = ""
        try:
            if slide.has_notes_slide:
                notes = normalize_ws(slide.notes_slide.notes_text_frame.text or "")
        except Exception:
            pass
        if not notes:
            sl_issues.append("missing_speaker_notes")
            issues.append({"type": "missing_speaker_notes", "slide": idx, "severity": "warning"})
        if len(joined) > 2200:
            sl_issues.append("excessive_text_density")
            issues.append({"type": "excessive_text_density", "slide": idx, "chars": len(joined), "severity": "warning"})
        slide_reports.append({
            "slide": idx,
            "title": title,
            "char_count": len(joined),
            "notes_chars": len(notes),
            "shape_count": len(list(_iter_shapes(slide.shapes))),
            "issues": sl_issues,
        })

    template_ok = build_info.get("template_master_unchanged")
    if template_ok is False:
        issues.append({"type": "template_master_or_layout_changed", "detail": build_info.get("template_integrity"), "severity": "error"})
    return {
        "slide_count": n,
        "slide_count_target": target,
        "slide_count_exact": exact,
        "slides": slide_reports,
        "template_master_unchanged": template_ok,
        "template_integrity": build_info.get("template_integrity"),
        "issue_count": len(issues),
        "issues": issues,
        "passed": len([i for i in issues if i.get("severity") == "error"]) == 0,
    }


# ---------------------------------------------------------------------------
# Render / export
# ---------------------------------------------------------------------------

def _find_renderer() -> tuple[str | None, str | None]:
    explicit = os.environ.get("OFFICE_RENDERER_BIN")
    if explicit and (Path(explicit).exists() or shutil.which(explicit)):
        return explicit, "env:OFFICE_RENDERER_BIN"
    for name in ("soffice", "libreoffice", "office-renderer", "office_renderer", "office-render", "office_render", "office-renderer-cli", "pptx-renderer", "onlyoffice", "unoconv"):
        p = shutil.which(name)
        if p:
            return p, f"PATH:{name}"
    candidates = [
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        "/usr/bin/soffice",
        "/usr/bin/libreoffice",
        "/opt/libreoffice/program/soffice",
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    ]
    for c in candidates:
        if Path(c).exists():
            return c, "known_path"
    return None, None


def _copy_pdf(src: Path, out_dir: Path, preferred_name: str | None = None) -> Path | None:
    if not src.exists():
        return None
    target = out_dir / (preferred_name or src.name)
    if src.resolve() != target.resolve():
        shutil.copyfile(src, target)
    return target


def _pdf_page_count(pdf_path: Path) -> tuple[int | None, str]:
    if _has_module("pypdf"):
        try:
            from pypdf import PdfReader  # type: ignore

            return len(PdfReader(str(pdf_path)).pages), "pypdf"
        except Exception as exc:
            return None, f"pypdf_failed:{exc}"
    try:
        import fitz  # type: ignore

        doc = fitz.open(str(pdf_path))
        n = doc.page_count
        doc.close()
        return n, "pymupdf"
    except Exception as exc:
        return None, f"unavailable:{exc}"


def _pdf_to_png(pdf_path: Path, out_dir: Path, work_dir: Path, target_pages: int | None) -> tuple[list[str], str, list[str]]:
    errors: list[str] = []
    preview_dir = ensure_dir(out_dir / "previews")
    # Prefer PyMuPDF if present.
    if _has_module("fitz"):
        try:
            import fitz  # type: ignore

            doc = fitz.open(str(pdf_path))
            files: list[str] = []
            for i, page in enumerate(doc, start=1):
                pix = page.get_pixmap(matrix=fitz.Matrix(1.6, 1.6), alpha=False)
                p1 = preview_dir / f"slide_{i:02d}.png"
                pix.save(str(p1))
                p2 = out_dir / f"preview-{i:02d}.png"
                shutil.copyfile(p1, p2)
                files.append(str(p2))
            doc.close()
            return files, "pymupdf_pdf_pages", errors
        except Exception as exc:
            errors.append(f"fitz_png_failed:{exc}")
    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm:
        tmp_prefix = ensure_dir(work_dir / "render" / "pages") / "slide"
        for old in (ensure_dir(work_dir / "render" / "pages")).glob("slide-*.png"):
            try:
                old.unlink()
            except OSError:
                pass
        code, out, err = _run([pdftoppm, "-png", "-r", "120", str(pdf_path), str(tmp_prefix)], timeout=180)
        imgs = sorted((ensure_dir(work_dir / "render" / "pages")).glob("slide-*.png"), key=lambda p: int(re.search(r"(\d+)$", p.stem).group(1)) if re.search(r"(\d+)$", p.stem) else 0)
        if code == 0 and imgs:
            files = []
            for i, img in enumerate(imgs, start=1):
                p1 = preview_dir / f"slide_{i:02d}.png"
                shutil.copyfile(img, p1)
                p2 = out_dir / f"preview-{i:02d}.png"
                shutil.copyfile(p1, p2)
                files.append(str(p2))
            return files, "pdftoppm_pdf_pages", errors
        errors.append(f"pdftoppm_failed:{err[:200]}")
    return [], "none", errors + ["pdf_to_png_unavailable"]


def _pillow_font(size: int, bold: bool = False):
    from PIL import ImageFont  # type: ignore

    candidates = []
    if bold:
        candidates += [r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
    candidates += [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"]
    for c in candidates:
        try:
            if Path(c).exists():
                return ImageFont.truetype(c, max(8, size))
        except Exception:
            continue
    return ImageFont.load_default()


def _wrap_text(draw: Any, text: str, font: Any, max_width: int) -> list[str]:
    lines: list[str] = []
    for para in (text or "").splitlines():
        if not para.strip():
            lines.append("")
            continue
        current = ""
        tokens = re.findall(r"[\u4e00-\u9fff]|[^\s\u4e00-\u9fff]+|\s+", para)
        for tok in tokens:
            trial = current + tok
            try:
                w = draw.textlength(trial, font=font)
            except Exception:
                w = len(trial) * max(6, getattr(font, "size", 12))
            if current and w > max_width:
                lines.append(current.rstrip())
                current = tok.lstrip()
            else:
                current = trial
        if current.strip():
            lines.append(current.rstrip())
    return lines


def _proxy_previews(pptx_path: str | os.PathLike[str], out_dir: Path) -> tuple[list[str], str, list[str]]:
    if not _has_module("PIL") or not _has_module("pptx"):
        return [], "none", ["pillow_or_pptx_unavailable_for_proxy"]
    try:
        from PIL import Image, ImageDraw  # type: ignore
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE

        prs = Presentation(str(pptx_path))
        sw, sh = int(prs.slide_width), int(prs.slide_height)
        target_w = 1280
        scale = target_w / float(sw)
        target_h = max(1, int(round(sh * scale)))
        preview_dir = ensure_dir(out_dir / "previews")
        files: list[str] = []
        for idx, slide in enumerate(prs.slides, start=1):
            img = Image.new("RGB", (target_w, target_h), (255, 255, 255))
            draw = ImageDraw.Draw(img)
            for s in _iter_shapes(slide.shapes):
                left, top = int((s.left or 0) * scale), int((s.top or 0) * scale)
                width, height = int((s.width or 0) * scale), int((s.height or 0) * scale)
                if width <= 0 or height <= 0:
                    continue
                if s.shape_type == MSO_SHAPE_TYPE.PICTURE:
                    try:
                        from PIL import Image as PILImage  # type: ignore

                        pic = PILImage.open(io.BytesIO(s.image.blob)).convert("RGB")
                        pic.thumbnail((max(1, width), max(1, height)))
                        xx = left + (width - pic.width) // 2
                        yy = top + (height - pic.height) // 2
                        img.paste(pic, (xx, yy))
                    except Exception:
                        draw.rectangle([left, top, left + width, top + height], outline=(180, 180, 180))
                    continue
                if getattr(s, "has_table", False) and s.has_table:
                    rows = len(s.table.rows)
                    cols = len(s.table.columns)
                    cell_h = max(1, height // max(1, rows))
                    cell_w = max(1, width // max(1, cols))
                    for r in range(rows):
                        for c in range(cols):
                            try:
                                txt = s.table.cell(r, c).text
                            except Exception:
                                txt = ""
                            x0, y0 = left + c * cell_w, top + r * cell_h
                            draw.rectangle([x0, y0, x0 + cell_w, y0 + cell_h], outline=(190, 195, 202))
                            fscale = max(8, int(11 * scale * 12700 / 12700))
                            font = _pillow_font(fscale, bold=(r == 0))
                            draw.text((x0 + 3, y0 + 2), truncate_text(txt, 30)[0], fill=(35, 35, 35), font=font)
                    continue
                if not s.has_text_frame or not (s.text or "").strip():
                    continue
                size_pt = _effective_font_size(s, is_title=(idx == 1 and top < target_h * 0.35))
                px_size = max(8, int(round(size_pt * scale * 12700)))
                font = _pillow_font(px_size, bold=(size_pt >= 20))
                text = s.text_frame.text or ""
                lines = _wrap_text(draw, text, font, max(8, width - 6))
                y = top
                for line in lines:
                    if y > top + height:
                        break
                    draw.text((left + 3, y), line, fill=(31, 41, 55), font=font)
                    y += int(px_size * 1.25)
            # Honest watermark so proxy previews cannot be mistaken for Office renders.
            try:
                wm_font = _pillow_font(14, bold=True)
                wm = "LAYOUT PROXY — NOT OFFICE RENDER"
                tw = draw.textlength(wm, font=wm_font)
                draw.rectangle([target_w - tw - 20, target_h - 30, target_w, target_h], fill=(255, 245, 235))
                draw.text((target_w - tw - 10, target_h - 26), wm, fill=(170, 60, 30), font=wm_font)
            except Exception:
                pass
            p1 = preview_dir / f"slide_{idx:02d}.png"
            img.save(p1)
            p2 = out_dir / f"preview-{idx:02d}.png"
            shutil.copyfile(p1, p2)
            files.append(str(p2))
        return files, "pillow_layout_proxy", []
    except Exception as exc:
        return [], "none", [f"proxy_render_failed:{exc}"]


def _page_sort_key(path: Path) -> tuple[int, str]:
    m = re.search(r"(\d+)", path.stem)
    return (int(m.group(1)) if m else 10**9, path.name.lower())


def _copy_rendered_images(out_dir: Path, images: list[Path], slide_count: int, preferred_pdf_name: str | None = None) -> tuple[list[str], str | None, int, list[str]]:
    """Copy real Office-rendered page images to previews and optionally assemble a PDF."""
    warnings: list[str] = []
    preview_dir = ensure_dir(out_dir / "previews")
    files: list[str] = []
    pil_images = []
    try:
        from PIL import Image  # type: ignore
    except Exception:
        Image = None  # type: ignore
    for i, src in enumerate(sorted(images, key=_page_sort_key), start=1):
        target = out_dir / f"preview-{i:02d}.png"
        copied = False
        if Image is not None:
            try:
                img = Image.open(src).convert("RGB")
                img.save(target)
                pil_images.append(img.copy())
                copied = True
            except Exception:
                copied = False
        if not copied:
            target = out_dir / f"preview-{i:02d}{src.suffix.lower() or '.png'}"
            shutil.copyfile(src, target)
        shutil.copyfile(target, preview_dir / f"slide_{i:02d}{target.suffix.lower()}")
        files.append(str(target))
    pdf_path = None
    if pil_images and len(pil_images) == len(files):
        try:
            pdf_path = str(out_dir / (preferred_pdf_name or "presentation.pdf"))
            pil_images[0].save(pdf_path, "PDF", save_all=True, append_images=pil_images[1:], resolution=120.0)
            warnings.append("pdf_assembled_from_real_office_rendered_images")
        except Exception as exc:
            warnings.append(f"pdf_assembly_failed:{exc}")
            pdf_path = None
    if len(images) != slide_count:
        warnings.append(f"rendered_image_count_mismatch:{len(images)}_vs_{slide_count}")
    return files, pdf_path, len(images), warnings


def render_deck(pptx_path: str | os.PathLike[str], out_dir: str | os.PathLike[str], work_dir: str | os.PathLike[str], slide_count: int, preferred_pdf_name: str | None = None) -> dict[str, Any]:
    pptx_path = Path(pptx_path).resolve()
    out_dir = Path(out_dir)
    work_dir = Path(work_dir)
    render_dir = ensure_dir(work_dir / "render").resolve()
    renderer, renderer_source = _find_renderer()
    errors: list[str] = []
    warnings: list[str] = []
    pdf_path: Path | None = None
    used_renderer = None
    preview_kind = "none"
    preview_files: list[str] = []
    preview_method = "none"
    existing_render_files = {p.resolve() for p in render_dir.rglob("*") if p.is_file()}
    rendered_images: list[Path] = []

    def _new_files(suffixes: tuple[str, ...], search_parent: bool = False) -> list[Path]:
        found: list[Path] = []
        for p in render_dir.rglob("*"):
            if p.is_file() and p.suffix.lower() in suffixes and p.resolve() not in existing_render_files:
                found.append(p)
        if search_parent:
            for p in pptx_path.parent.glob(pptx_path.stem + "*"):
                if p.is_file() and p.suffix.lower() in suffixes and p.resolve() not in existing_render_files:
                    found.append(p)
        return sorted(set(found), key=_page_sort_key)

    custom_cmd = os.environ.get("OFFICE_RENDERER_CMD")
    if custom_cmd:
        try:
            if os.name == "nt":
                # Windows paths use backslashes; posix shlex would eat them.
                parts = [p.strip('"') for p in shlex.split(custom_cmd, posix=False)]
            else:
                parts = shlex.split(custom_cmd)
            cmd = [p.format(input=str(pptx_path), outdir=str(render_dir), name=pptx_path.stem) for p in parts]
            code, _, err = _run(cmd, timeout=240)
            if code != 0:
                errors.append(f"custom_renderer_failed:{err[:200]}")
            new_pdfs = _new_files((".pdf",), search_parent=True)
            if new_pdfs:
                pdf_path = _copy_pdf(max(new_pdfs, key=lambda p: p.stat().st_mtime), out_dir, preferred_pdf_name or (pptx_path.stem + ".pdf"))
                used_renderer = "OFFICE_RENDERER_CMD"
            else:
                rendered_images = _new_files((".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"))
                if rendered_images:
                    used_renderer = "OFFICE_RENDERER_CMD"
                    warnings.append("custom_renderer_returned_images_only")
        except Exception as exc:
            errors.append(f"custom_renderer_exception:{exc}")

    if pdf_path is None and not rendered_images and renderer:
        bname = Path(renderer).name.lower()
        attempts: list[list[str]] = []
        if "soffice" in bname or "libreoffice" in bname:
            attempts.append([renderer, "--headless", "--convert-to", "pdf", "--outdir", str(render_dir), str(pptx_path)])
        elif "unoconv" in bname:
            attempts.append([renderer, "-f", "pdf", "-o", str(render_dir), str(pptx_path)])
        elif "office-render" in bname or "office_render" in bname:
            attempts.append([renderer, "render", "--input", str(pptx_path), "--output-dir", str(render_dir)])
            attempts.append([renderer, "--input", str(pptx_path), "--output-dir", str(render_dir)])
            attempts.append([renderer, str(pptx_path), str(render_dir)])
        else:
            attempts.append([renderer, "--headless", "--convert-to", "pdf", "--outdir", str(render_dir), str(pptx_path)])
            attempts.append([renderer, str(pptx_path), "--output", str(render_dir)])
            attempts.append([renderer, "convert", str(pptx_path), "--outdir", str(render_dir)])
            attempts.append([renderer, "--input", str(pptx_path), "--output", str(render_dir)])
            attempts.append([renderer, "-i", str(pptx_path), "-o", str(render_dir)])
            attempts.append([renderer, "render", "--input", str(pptx_path), "--output-dir", str(render_dir)])
            attempts.append([renderer, str(pptx_path), str(render_dir)])
            attempts.append([renderer, str(pptx_path), str(render_dir / (pptx_path.stem + ".pdf"))])
        for cmd in attempts:
            code, out, err = _run(cmd, timeout=240)
            if code != 0:
                errors.append(f"renderer_exit_{code}:{err[:200]}")
                continue
            new_pdfs = _new_files((".pdf",), search_parent=True)
            if new_pdfs:
                src = max(new_pdfs, key=lambda p: p.stat().st_mtime)
                pdf_path = _copy_pdf(src, out_dir, preferred_pdf_name or (pptx_path.stem + ".pdf"))
                used_renderer = renderer
                break
            rendered_images = _new_files((".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"))
            if rendered_images:
                used_renderer = renderer
                warnings.append("renderer_returned_images_only")
                break
            warnings.append("renderer_returned_zero_but_no_pdf_found")

    if pdf_path is None and rendered_images:
        preview_files, img_pdf, img_count, img_warnings = _copy_rendered_images(
            out_dir, rendered_images, slide_count, preferred_pdf_name or (pptx_path.stem + ".pdf")
        )
        warnings.extend(img_warnings)
        status = "rendered" if img_count == slide_count else "rendered_with_warnings"
        return {
            "render_status": status,
            "renderer": used_renderer,
            "renderer_source": renderer_source,
            "pdf_path": img_pdf,
            "pdf_page_count": img_count,
            "page_count_method": "office_renderer_images",
            "preview_files": preview_files,
            "preview_kind": "office_render_images_pdf_assembled" if img_pdf else "office_render_images",
            "preview_method": "office_renderer_images",
            "errors": errors,
            "warnings": warnings,
        }

    if pdf_path is not None and pdf_path.exists():
        page_count, count_method = _pdf_page_count(pdf_path)
        preview_files, preview_method, png_errors = _pdf_to_png(pdf_path, out_dir, work_dir, slide_count)
        errors.extend(png_errors)
        if page_count is not None and page_count != slide_count:
            warnings.append(f"rendered_page_count_mismatch:{page_count}_vs_{slide_count}")
        if preview_files:
            preview_kind = "office_pdf_render"
            status = "rendered" if (page_count in (None, slide_count) and len(preview_files) == slide_count) else "rendered_with_warnings"
        else:
            status = "pdf_rendered_preview_missing"
            preview_kind = "pdf_only"
        return {
            "render_status": status,
            "renderer": used_renderer,
            "renderer_source": renderer_source,
            "pdf_path": str(pdf_path),
            "pdf_page_count": page_count,
            "page_count_method": count_method,
            "preview_files": preview_files,
            "preview_kind": preview_kind,
            "preview_method": preview_method,
            "errors": errors,
            "warnings": warnings,
        }

    # No real Office render: produce an honest layout-proxy preview.
    if not renderer:
        warnings.append("office_renderer_not_found")
    preview_files, preview_kind, proxy_errors = _proxy_previews(pptx_path, out_dir)
    errors.extend(proxy_errors)
    return {
        "render_status": "proxy_only" if preview_files else "render_unavailable",
        "renderer": used_renderer,
        "renderer_source": renderer_source,
        "pdf_path": None,
        "pdf_page_count": None,
        "page_count_method": None,
        "preview_files": preview_files,
        "preview_kind": preview_kind,
        "preview_method": "pillow_layout_proxy" if preview_files else "none",
        "errors": errors,
        "warnings": warnings,
    }
