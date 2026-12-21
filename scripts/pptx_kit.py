"""Editable PPTX construction and part-level editing helpers.

Generate mode reuses the provided template's master/layouts/theme and clears
only example slides before adding new ones. Edit mode opens the starting deck
and changes only requested shapes/slides. Speaker notes, real figures, editable
tables, evidence markers and slide numbers are native PowerPoint objects.
"""
from __future__ import annotations

import copy
import io
import math
import os
import re
import shutil
import zipfile
from pathlib import Path
from typing import Any, Iterable

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE, MSO_SHAPE_TYPE, PP_PLACEHOLDER
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt
from lxml import etree

from common import allowed_media_roots, cjk_ratio, ensure_dir, is_path_within_roots, normalize_match, normalize_ws, sha256_bytes, sha256_text, truncate_text

try:
    from PIL import Image  # type: ignore
except Exception:  # pragma: no cover
    Image = None


def _enum_set(names: Iterable[str]) -> set[Any]:
    out: set[Any] = set()
    for n in names:
        v = getattr(PP_PLACEHOLDER, n, None)
        if v is not None:
            out.add(v)
    return out


TITLE_TYPES = _enum_set(["TITLE", "CENTER_TITLE", "VERTICAL_TITLE"])
SUBTITLE_TYPES = _enum_set(["SUBTITLE"])
BODY_TYPES = _enum_set(["BODY", "OBJECT", "VERTICAL_BODY", "VERTICAL_OBJECT"])
PICTURE_TYPES = _enum_set(["PICTURE", "BITMAP", "SLIDE_IMAGE"])
META_TYPES = _enum_set(["DATE", "FOOTER", "SLIDE_NUMBER", "HEADER"])

DEFAULT_STYLE = {
    "accent": RGBColor(0x1F, 0x4E, 0x79),
    "text": RGBColor(0x1F, 0x29, 0x37),
    "muted": RGBColor(0x5B, 0x65, 0x70),
    "bg": RGBColor(0xFF, 0xFF, 0xFF),
    "latin_font": "Arial",
    "ea_font": "Arial",
    "title_size": 30.0,
    "body_size": 17.0,
    "claim_size": 20.0,
    "min_title": 20.0,
    "min_body": 11.0,
}


# ---------------------------------------------------------------------------
# Package / snapshot helpers
# ---------------------------------------------------------------------------

def package_hashes(path: str | os.PathLike[str], prefixes: tuple[str, ...] = ("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/")) -> dict[str, str]:
    out: dict[str, str] = {}
    with zipfile.ZipFile(str(path)) as z:
        for name in sorted(z.namelist()):
            if name.endswith(".xml") and name.startswith(prefixes):
                out[name] = sha256_bytes(z.read(name))
    return out


def diff_hashes(before: dict[str, str], after: dict[str, str]) -> dict[str, Any]:
    changed = [k for k in sorted(set(before) & set(after)) if before[k] != after[k]]
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    # Adding a notes-master theme (e.g. theme2.xml) does not alter the original
    # template master/layout/theme. Added master/layout parts still count as a structural change.
    added_core = [
        k for k in added
        if k.startswith(("ppt/slideMasters/", "ppt/slideLayouts/"))
    ]
    added_notes_theme = [k for k in added if k.startswith("ppt/theme/") and k not in added_core]
    return {
        "changed": changed,
        "added": added,
        "removed": removed,
        "added_master_or_layout_parts": added_core,
        "added_theme_or_notes_parts": added_notes_theme,
        "unchanged": not (changed or removed or added_core),
    }


def _iter_shapes(shapes: Iterable[Any]) -> Iterable[Any]:
    for sh in shapes:
        yield sh
        if sh.shape_type == MSO_SHAPE_TYPE.GROUP:
            try:
                yield from _iter_shapes(sh.shapes)
            except Exception:
                pass


def _shape_text(sh: Any) -> str:
    try:
        if sh.has_text_frame:
            return sh.text_frame.text or ""
        if getattr(sh, "has_table", False) and sh.has_table:
            return "\n".join("\t".join(cell.text for cell in row.cells) for row in sh.table.rows)
    except Exception:
        pass
    return ""


def snapshot_deck(path: str | os.PathLike[str]) -> dict[str, Any]:
    prs = Presentation(str(path))
    slides: list[dict[str, Any]] = []
    for idx, slide in enumerate(prs.slides, start=1):
        title = _slide_title_text(slide)
        texts: list[str] = []
        images: list[str] = []
        shape_count = 0
        for sh in _iter_shapes(slide.shapes):
            shape_count += 1
            t = normalize_ws(_shape_text(sh))
            if t:
                texts.append(t)
            if sh.shape_type == MSO_SHAPE_TYPE.PICTURE:
                try:
                    images.append(sha256_bytes(sh.image.blob))
                except Exception:
                    pass
        notes = ""
        try:
            if slide.has_notes_slide:
                notes = normalize_ws(slide.notes_slide.notes_text_frame.text or "")
        except Exception:
            pass
        joined = "\n".join(texts)
        sig_src = "\n".join([title, joined, notes, ",".join(images)])
        slides.append({
            "index": idx,
            "layout": getattr(slide.slide_layout, "name", ""),
            "title": title,
            "text": joined,
            "notes": notes,
            "texts": texts,
            "images": images,
            "image_count": len(images),
            "shape_count": shape_count,
            "char_count": len(joined),
            "xml_hash": sha256_text(slide.element.xml),
            "signature": sha256_text(sig_src),
        })
    return {"slides": slides, "slide_count": len(slides)}


# ---------------------------------------------------------------------------
# Theme / layout discovery
# ---------------------------------------------------------------------------

def theme_style(prs: Presentation) -> dict[str, Any]:
    style = dict(DEFAULT_STYLE)
    try:
        theme_part = prs.slide_master.part.part_related_by(RT.THEME)
        root = etree.fromstring(theme_part.blob)
        ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
        latin = root.find(".//a:majorFont/a:latin", ns)
        ea = root.find(".//a:majorFont/a:ea", ns)
        minor_latin = root.find(".//a:minorFont/a:latin", ns)
        minor_ea = root.find(".//a:minorFont/a:ea", ns)
        if latin is not None and latin.get("typeface"):
            style["latin_font"] = latin.get("typeface")
        if ea is not None and ea.get("typeface"):
            style["ea_font"] = ea.get("typeface")
        if minor_latin is not None and minor_latin.get("typeface"):
            style["body_latin_font"] = minor_latin.get("typeface")
        if minor_ea is not None and minor_ea.get("typeface"):
            style["body_ea_font"] = minor_ea.get("typeface")
        if root.get("name"):
            style["theme_name"] = root.get("name")
        accent = root.find(".//a:clrScheme/a:accent1/a:srgbClr", ns)
        if accent is not None and accent.get("val"):
            val = accent.get("val")
            style["accent"] = RGBColor(int(val[0:2], 16), int(val[2:4], 16), int(val[4:6], 16))
        tx1 = root.find(".//a:clrScheme/a:dk1/a:srgbClr", ns)
        if tx1 is not None and tx1.get("val"):
            val = tx1.get("val")
            style["text"] = RGBColor(int(val[0:2], 16), int(val[2:4], 16), int(val[4:6], 16))
    except Exception:
        pass
    return style


def style_summary(style: dict[str, Any]) -> dict[str, Any]:
    def col(v: Any) -> str:
        try:
            return str(v)
        except Exception:
            return ""
    return {
        "theme_name": style.get("theme_name") or "",
        "latin_font": style.get("latin_font") or "",
        "ea_font": style.get("ea_font") or "",
        "body_latin_font": style.get("body_latin_font") or style.get("latin_font") or "",
        "body_ea_font": style.get("body_ea_font") or style.get("ea_font") or "",
        "accent": col(style.get("accent")),
        "text": col(style.get("text")),
        "bg": col(style.get("bg")),
        "title_size": style.get("title_size"),
        "body_size": style.get("body_size"),
    }


def _layout_profile(layout: Any) -> dict[str, Any]:
    types: list[Any] = []
    body_count = 0
    has_title = False
    has_subtitle = False
    has_picture = False
    for ph in layout.placeholders:
        try:
            t = ph.placeholder_format.type
        except Exception:
            t = None
        types.append(t)
        if t in TITLE_TYPES:
            has_title = True
        elif t in SUBTITLE_TYPES:
            has_subtitle = True
        elif t in PICTURE_TYPES:
            has_picture = True
        elif t in BODY_TYPES:
            body_count += 1
        elif ph.has_text_frame and (t not in META_TYPES or _is_named_body(ph)):
            body_count += 1
    return {
        "layout": layout,
        "name": getattr(layout, "name", "") or "",
        "types": types,
        "has_title": has_title,
        "has_subtitle": has_subtitle,
        "has_picture": has_picture,
        "body_count": body_count,
        "is_blank": not (has_title or has_subtitle or has_picture or body_count),
    }


def _slot_inventory(prs: Presentation) -> list[dict[str, Any]]:
    """Record template layouts/placeholders for template-slot review."""
    out: list[dict[str, Any]] = []
    try:
        for li, layout in enumerate(prs.slide_layouts):
            names = []
            for ph in layout.placeholders:
                try:
                    t = str(ph.placeholder_format.type)
                except Exception:
                    t = "unknown"
                names.append({"name": getattr(ph, "name", ""), "type": t})
            out.append({"index": li, "name": getattr(layout, "name", ""), "placeholders": names})
    except Exception:
        pass
    return out


def _choose_layout(prs: Presentation, hint: str, used: dict[int, int], force_blank: bool = False) -> tuple[Any, dict[str, Any]]:
    layouts = list(prs.slide_layouts)
    if not layouts:
        layouts = [prs.slide_layouts[0]]
    profiles = [_layout_profile(l) for l in layouts]
    if force_blank:
        # Default python-pptx template: layout 6 is blank. Otherwise choose the least-structured layout.
        idx = 6 if len(layouts) > 6 else min(range(len(profiles)), key=lambda i: sum([profiles[i]["has_title"], profiles[i]["has_subtitle"], profiles[i]["has_picture"], profiles[i]["body_count"]]))
        used[idx] = used.get(idx, 0) + 1
        return layouts[idx], profiles[idx]
    best_i = 0
    best_score = -1e9
    for i, p in enumerate(profiles):
        s = 0.0
        if p["is_blank"]:
            s -= 20.0
        if hint == "title":
            s += 12 if p["has_title"] and p["has_subtitle"] else (6 if p["has_title"] else 0)
            s -= 8 if p["has_picture"] else 0
            s -= 4 if p["body_count"] else 0
        elif hint == "section":
            s += 10 if p["has_title"] and not p["body_count"] and not p["has_picture"] else 4
            s += 3 if p["has_subtitle"] else 0
        elif hint == "figure":
            s += 12 if p["has_picture"] else 0
            s += 8 if p["has_title"] and (p["body_count"] or p["has_picture"]) else 0
            s += 2 if p["body_count"] == 1 else 0
            s -= 4 if p["body_count"] > 1 else 0
        elif hint == "two-column":
            s += 12 if p["body_count"] >= 2 else 0
            s += 6 if p["has_title"] else 0
        else:  # content
            s += 10 if p["has_title"] and p["body_count"] else 0
            s += 5 if p["body_count"] == 1 else (3 if p["body_count"] > 1 else 0)
            s -= 3 if p["has_picture"] else 0
            s += 2 if p["has_title"] else 0
        # Favor standard content layouts over title layouts for content slides.
        low = p["name"].lower()
        if hint != "title" and any(k in low for k in ("title slide", "title only")):
            s -= 5.0
        if used.get(i, 0):
            s -= 1.5
        if s > best_score:
            best_score = s
            best_i = i
    used[best_i] = used.get(best_i, 0) + 1
    return layouts[best_i], profiles[best_i]


# ---------------------------------------------------------------------------
# Geometry and text helpers
# ---------------------------------------------------------------------------

def _emu_in(v: float) -> int:
    return int(Inches(v))


def _remove_shape(shape: Any) -> None:
    try:
        el = shape._element
        el.getparent().remove(el)
    except Exception:
        pass


def _shape_rect(shape: Any) -> tuple[int, int, int, int]:
    return int(shape.left or 0), int(shape.top or 0), int(shape.width or 0), int(shape.height or 0)


def _rect_within(rect: tuple[int, int, int, int], sw: int, sh: int) -> tuple[int, int, int, int]:
    left, top, width, height = rect
    left = max(0, min(left, sw - 1))
    top = max(0, min(top, sh - 1))
    width = max(1, min(width, sw - left))
    height = max(1, min(height, sh - top))
    return left, top, width, height


def _set_rect(shape: Any, rect: tuple[int, int, int, int]) -> None:
    shape.left, shape.top, shape.width, shape.height = rect


def _estimate_height_pt(paragraphs: list[str], width_pt: float, font_pt: float) -> float:
    total = 0.0
    for text in paragraphs:
        if not text:
            total += font_pt * 1.2
            continue
        cjk = cjk_ratio(text)
        avg_char_w = font_pt * (0.50 + 0.50 * cjk)
        cpl = max(4, int(max(10.0, width_pt * 0.92) / avg_char_w))
        lines = max(1, math.ceil(len(text) / cpl))
        # Word wrapping and paragraph spacing safety.
        total += lines * font_pt * 1.22 + 4.0
    return total * 1.08


def _fit_font_size(paragraphs: list[str], width_emu: int, height_emu: int, base_pt: float, min_pt: float) -> float:
    width_pt = max(10.0, (width_emu / 12700.0) * 0.92)
    height_pt = max(8.0, (height_emu / 12700.0) * 0.92)
    size = base_pt
    while size > min_pt and _estimate_height_pt(paragraphs, width_pt, size) > height_pt:
        size -= 1.0
    return max(min_pt, size)


def _apply_font(run: Any, style: dict[str, Any], size: float | None = None, bold: bool | None = None,
                color: RGBColor | None = None, force_name: bool = False) -> None:
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.font.bold = bold
    if color is not None:
        run.font.color.rgb = color
    if force_name:
        run.font.name = style.get("latin_font") or "Arial"
        try:
            rPr = run._r.get_or_add_rPr()
            ea = rPr.find(qn("a:ea"))
            if ea is None:
                ea = etree.SubElement(rPr, qn("a:ea"))
            ea.set("typeface", style.get("ea_font") or style.get("latin_font") or "Arial")
        except Exception:
            pass


def _add_textbox(slide: Any, rect: tuple[int, int, int, int], style: dict[str, Any], vertical: Any = MSO_ANCHOR.TOP) -> Any:
    left, top, width, height = rect
    box = slide.shapes.add_textbox(left, top, width, height)
    tf = box.text_frame
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.vertical_anchor = vertical
    tf.margin_left = Inches(0.04)
    tf.margin_right = Inches(0.04)
    tf.margin_top = Inches(0.02)
    tf.margin_bottom = Inches(0.02)
    return box


def _write_title(shape: Any, text: str, style: dict[str, Any], force_name: bool = False) -> float:
    tf = shape.text_frame
    tf.clear()
    tf.word_wrap = True
    p = tf.paragraphs[0]
    run = p.add_run()
    run.text = normalize_ws(text) or "Untitled slide"
    base = float(style.get("title_size", 30.0))
    size = _fit_font_size([run.text], int(shape.width or 0), int(shape.height or 0), base, float(style.get("min_title", 20.0)))
    if force_name:
        _apply_font(run, style, size=size, bold=True, color=style.get("text"), force_name=True)
    elif size < base - 0.5:
        run.font.size = Pt(size)
    return size


def _write_subtitle(shape: Any, text: str, style: dict[str, Any], force_name: bool = False) -> float:
    tf = shape.text_frame
    tf.clear()
    tf.word_wrap = True
    p = tf.paragraphs[0]
    run = p.add_run()
    run.text = normalize_ws(text)
    base = 18.0
    size = _fit_font_size([run.text], int(shape.width or 0), int(shape.height or 0), base, 12.0)
    if force_name:
        _apply_font(run, style, size=size, bold=False, color=style.get("muted"), force_name=True)
    elif size < base - 0.5:
        run.font.size = Pt(size)
    return size


def _write_content(shape: Any, claim: str, bullets: list[str], style: dict[str, Any], force_name: bool = False,
                   bullet_prefix: bool = False, base_size: float | None = None, min_size: float | None = None) -> float:
    tf = shape.text_frame
    tf.clear()
    tf.word_wrap = True
    if force_name:
        tf.auto_size = MSO_AUTO_SIZE.NONE
        tf.margin_left = Inches(0.04)
        tf.margin_right = Inches(0.04)
        tf.margin_top = Inches(0.02)
        tf.margin_bottom = Inches(0.02)
    paras: list[tuple[str, bool]] = []
    if claim:
        paras.append((normalize_ws(claim), True))
    for b in bullets or []:
        b = normalize_ws(b)
        if b:
            paras.append((("• " + b) if bullet_prefix else b, False))
    if not paras:
        return 0.0
    texts = [p[0] for p in paras]
    base = float(base_size or (style.get("claim_size", 20.0) if len(paras) == 1 else style.get("body_size", 17.0)))
    minimum = float(min_size or style.get("min_body", 11.0))
    fit = _fit_font_size(texts, int(shape.width or 0), int(shape.height or 0), base, minimum)
    for i, (text, is_claim) in enumerate(paras):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.level = 0
        run = p.add_run()
        run.text = text
        if is_claim:
            size = max(fit, min(base, 20.0)) if len(paras) > 1 else fit
            size = min(size, base)
            if force_name:
                _apply_font(run, style, size=size, bold=True, color=style.get("accent"), force_name=True)
            else:
                run.font.bold = True
                if abs(size - base) > 0.5:
                    run.font.size = Pt(size)
                try:
                    run.font.color.rgb = style.get("accent")
                except Exception:
                    pass
        else:
            if force_name:
                _apply_font(run, style, size=fit, bold=False, color=style.get("text"), force_name=True)
            elif fit < base - 0.5:
                run.font.size = Pt(fit)
        if force_name:
            p.space_after = Pt(7 if not is_claim else 10)
    return fit


def _add_picture_fit(slide: Any, path: str | os.PathLike[str], rect: tuple[int, int, int, int], alt: str | None = None) -> Any | None:
    left, top, width, height = rect
    if width <= 0 or height <= 0 or not Path(path).exists():
        return None
    try:
        pic = slide.shapes.add_picture(str(path), left, top, width=width)
        if pic.height > height:
            ratio = height / float(pic.height)
            pic.width = int(pic.width * ratio)
            pic.height = int(height)
        if pic.width > width:
            ratio = width / float(pic.width)
            pic.width = int(width)
            pic.height = int(pic.height * ratio)
        pic.left = int(left + (width - pic.width) / 2)
        pic.top = int(top + (height - pic.height) / 2)
        if alt:
            try:
                cNvPr = pic._element.nvPicPr.cNvPr
                cNvPr.set("descr", normalize_ws(str(alt))[:500])
            except Exception:
                pass
        return pic
    except Exception:
        return None


def _add_table(slide: Any, rect: tuple[int, int, int, int], rows: list[list[str]], style: dict[str, Any], font_size: float = 11.0) -> Any | None:
    if not rows or not rows[0]:
        return None
    left, top, width, height = rect
    nrows, ncols = min(len(rows), 12), min(max(len(r) for r in rows), 8)
    try:
        shape = slide.shapes.add_table(nrows, ncols, left, top, width, height)
        table = shape.table
        for r in range(nrows):
            for c in range(ncols):
                val = rows[r][c] if c < len(rows[r]) else ""
                cell = table.cell(r, c)
                cell.text = str(val)
                for p in cell.text_frame.paragraphs:
                    for run in p.runs:
                        run.font.size = Pt(font_size)
                        if r == 0:
                            run.font.bold = True
        return shape
    except Exception:
        return None


def _add_chart(slide: Any, rect: tuple[int, int, int, int], chart_obj: dict[str, Any], style: dict[str, Any]) -> Any | None:
    """Insert a native editable PowerPoint chart from real table columns."""
    try:
        from pptx.chart.data import CategoryChartData
        from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION

        categories = [str(c) for c in (chart_obj.get("categories") or [])]
        series_list = [s for s in (chart_obj.get("series") or []) if isinstance(s, dict)]
        if not categories or not series_list:
            return None
        data = CategoryChartData()
        data.categories = categories
        for s in series_list:
            values = [float(v) for v in (s.get("values") or [])]
            if len(values) < len(categories):
                values += [0.0] * (len(categories) - len(values))
            data.add_series(str(s.get("name") or "Series"), values[:len(categories)])
        kind = str(chart_obj.get("kind") or "column").lower()
        if kind == "pie":
            ctype = XL_CHART_TYPE.PIE
        elif kind == "line":
            ctype = XL_CHART_TYPE.LINE_MARKERS
        elif kind == "bar":
            ctype = XL_CHART_TYPE.BAR_CLUSTERED
        else:
            ctype = XL_CHART_TYPE.COLUMN_CLUSTERED
        left, top, width, height = rect
        gframe = slide.shapes.add_chart(ctype, left, top, width, height, data)
        chart = gframe.chart
        chart.has_title = True
        try:
            chart.chart_title.text_frame.text = str(chart_obj.get("title") or "Source data")
            for p in chart.chart_title.text_frame.paragraphs:
                for run in p.runs:
                    run.font.size = Pt(10.5)
                    run.font.bold = True
        except Exception:
            pass
        chart.has_legend = len(series_list) > 1
        if chart.has_legend:
            try:
                chart.legend.position = XL_LEGEND_POSITION.BOTTOM
                chart.legend.include_in_layout = False
            except Exception:
                pass
        try:
            chart.value_axis.has_major_gridlines = True
        except Exception:
            pass
        try:
            x_title = str(chart_obj.get("x_axis") or "")
            if x_title:
                chart.category_axis.has_title = True
                chart.category_axis.axis_title.text_frame.text = x_title
                for p in chart.category_axis.axis_title.text_frame.paragraphs:
                    for run in p.runs:
                        run.font.size = Pt(9.5)
            y_title = str(chart_obj.get("y_axis") or "")
            if y_title:
                chart.value_axis.has_title = True
                chart.value_axis.axis_title.text_frame.text = y_title
                for p in chart.value_axis.axis_title.text_frame.paragraphs:
                    for run in p.runs:
                        run.font.size = Pt(9.5)
            if chart_obj.get("number_format"):
                chart.value_axis.tick_labels.number_format = str(chart_obj.get("number_format"))
                try:
                    chart.value_axis.tick_labels.number_format_is_linked = False
                except Exception:
                    pass
            if chart_obj.get("data_labels"):
                plot = chart.plots[0]
                plot.has_data_labels = True
                try:
                    plot.data_labels.font.size = Pt(8.5)
                except Exception:
                    pass
        except Exception:
            pass
        return gframe
    except Exception:
        return None


def _get_ph_type(shape: Any) -> Any:
    try:
        if shape.is_placeholder:
            return shape.placeholder_format.type
    except Exception:
        pass
    return None


def _ph_name(shape: Any) -> str:
    try:
        return str(getattr(shape, "name", "") or "").strip().lower()
    except Exception:
        return ""


def _is_named_body(shape: Any) -> bool:
    return any(k in _ph_name(shape) for k in ("content", "body", "text placeholder", "main content", "takeaway", "key message", "bullet", "正文", "内容", "要点"))


def _slide_title_text(slide: Any) -> str:
    """Title text for both placeholder templates and bare textbox decks."""
    try:
        if slide.shapes.title is not None:
            t = normalize_ws(slide.shapes.title.text or "")
            if t:
                return t
    except Exception:
        pass
    for sh in slide.shapes:
        if _ph_name(sh) in {"title", "slide title", "标题"} and getattr(sh, "has_text_frame", False):
            t = normalize_ws(sh.text or "")
            if t:
                return t
    return ""


def _find_title_shape(slide: Any) -> Any | None:
    try:
        if slide.shapes.title is not None:
            return slide.shapes.title
    except Exception:
        pass
    for sh in slide.shapes:
        if _get_ph_type(sh) in TITLE_TYPES:
            return sh
    for sh in slide.shapes:
        if _ph_name(sh) in {"title", "slide title", "标题"}:
            return sh
    # Fallback: topmost text shape in the upper third with reasonable width.
    candidates = []
    for sh in _iter_shapes(slide.shapes):
        if sh.has_text_frame and (sh.text or "").strip():
            left, top, width, height = _shape_rect(sh)
            if top < Inches(2.2) and width > Inches(3.0):
                candidates.append((top, -width, sh))
    if candidates:
        return sorted(candidates, key=lambda x: (x[0], x[1]))[0][2]
    return None


def _find_subtitle_shape(slide: Any) -> Any | None:
    for sh in slide.shapes:
        if _get_ph_type(sh) in SUBTITLE_TYPES:
            return sh
    for sh in slide.shapes:
        if _ph_name(sh) in {"subtitle", "副标题"}:
            return sh
    return None


def _find_body_shapes(slide: Any, exclude: set[int] | None = None) -> list[Any]:
    exclude = exclude or set()
    out: list[Any] = []
    title = _find_title_shape(slide)
    title_el = getattr(title, "_element", None) if title is not None else None
    for sh in _iter_shapes(slide.shapes):
        if id(sh) in exclude:
            continue
        if title is not None and (sh is title or (title_el is not None and getattr(sh, "_element", None) is title_el)):
            continue
        t = _get_ph_type(sh)
        if t in TITLE_TYPES or t in SUBTITLE_TYPES or t in PICTURE_TYPES or t in META_TYPES:
            continue
        if not sh.has_text_frame:
            continue
        name = _ph_name(sh)
        if t not in BODY_TYPES and any(k in name for k in ("footer", "date", "slide number", "page number", "logo", "accent", "rule")):
            continue
        _, top, w, h = _shape_rect(sh)
        if h < Inches(0.3) or w < Inches(1.0):
            continue
        if t in BODY_TYPES or _is_named_body(sh):
            out.append(sh)
        else:
            out.append(sh)
    # Prefer placeholders first, then largest area.
    def score(sh: Any) -> tuple[int, int]:
        is_ph = 1 if (_get_ph_type(sh) in BODY_TYPES or _is_named_body(sh)) else 0
        _, _, w, h = _shape_rect(sh)
        return (is_ph, w * h)
    return sorted(out, key=score, reverse=True)


def _content_rect(slide: Any, title_shape: Any | None, slide_w: int, slide_h: int) -> tuple[int, int, int, int]:
    if title_shape is not None:
        l, t, w, h = _shape_rect(title_shape)
        left = max(Inches(0.4), min(l, slide_w - Inches(2.0)))
        top = t + h + Inches(0.12)
        right = max(left + Inches(2.0), min(l + w, slide_w - Inches(0.4)))
    else:
        left, top, right = Inches(0.65), Inches(1.05), slide_w - Inches(0.65)
    bottom = slide_h - Inches(0.62)
    if top > bottom - Inches(1.2):
        top = Inches(1.35)
        left, right = Inches(0.65), slide_w - Inches(0.65)
    width = max(Inches(2.0), right - left)
    height = max(Inches(1.2), bottom - top)
    return _rect_within((left, top, width, height), slide_w, slide_h)


def _add_slide_number(slide: Any, idx: int, total: int, style: dict[str, Any], slide_w: int, slide_h: int) -> None:
    # Avoid double numbering if the slide already has a slide-number placeholder.
    for ph in slide.placeholders:
        try:
            if ph.placeholder_format.type in META_TYPES and ph.placeholder_format.type == getattr(PP_PLACEHOLDER, "SLIDE_NUMBER", None):
                try:
                    ph.text_frame.text = str(idx)
                except Exception:
                    pass
                return
        except Exception:
            continue
    box = _add_textbox(slide, (slide_w - Inches(0.95), slide_h - Inches(0.37), Inches(0.65), Inches(0.24)), style)
    tf = box.text_frame
    tf.clear()
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.RIGHT
    run = p.add_run()
    run.text = f"{idx}/{total}"
    _apply_font(run, style, size=9.0, bold=False, color=style.get("muted"), force_name=True)


def _add_footer(slide: Any, text: str, style: dict[str, Any], slide_w: int, slide_h: int) -> None:
    if not text:
        return
    box = _add_textbox(slide, (Inches(0.6), slide_h - Inches(0.37), min(Inches(7.5), slide_w - Inches(2.0)), Inches(0.24)), style)
    tf = box.text_frame
    tf.clear()
    p = tf.paragraphs[0]
    run = p.add_run()
    run.text = truncate_text(text, 90)[0]
    _apply_font(run, style, size=8.5, bold=False, color=style.get("muted"), force_name=True)


def _evidence_marker_text(plan: dict[str, Any]) -> str:
    items: list[str] = []
    seen: set[str] = set()
    for ev in plan.get("evidence", [])[:3]:
        sid = ev.get("source_id") or "source"
        loc = ev.get("locator") or ""
        item = f"{sid} {loc}".strip()
        if item and item not in seen:
            seen.add(item)
            items.append(item)
        if len(items) >= 2:
            break
    if plan.get("figure"):
        fig = plan["figure"]
        loc = fig.get("locator") or ""
        if loc and not any(loc in x for x in items):
            items.append(loc)
    if not items:
        return ""
    return "Evidence: " + " · ".join(items)


def _add_evidence_marker(slide: Any, plan: dict[str, Any], style: dict[str, Any], slide_w: int, slide_h: int) -> None:
    text = _evidence_marker_text(plan)
    if not text:
        return
    box = _add_textbox(slide, (Inches(0.6), slide_h - Inches(0.63), min(Inches(9.0), slide_w - Inches(1.5)), Inches(0.24)), style)
    tf = box.text_frame
    tf.clear()
    p = tf.paragraphs[0]
    run = p.add_run()
    run.text = truncate_text(text, 130)[0]
    _apply_font(run, style, size=8.5, bold=False, color=style.get("muted"), force_name=True)


# ---------------------------------------------------------------------------
# Slide population
# ---------------------------------------------------------------------------

def _add_bare_chrome(slide: Any, style: dict[str, Any], title_slide: bool, slide_w: int, slide_h: int) -> None:
    """Restrained accent geometry for the fallback bare deck only."""
    try:
        if title_slide:
            shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(0.18), slide_h)
        else:
            shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.65), Inches(1.32), Inches(1.15), Inches(0.055))
        shape.name = "Bare accent"
        shape.fill.solid()
        shape.fill.fore_color.rgb = style.get("accent")
        shape.line.fill.background()
        try:
            shape.shadow.inherit = False
        except Exception:
            pass
    except Exception:
        pass


def _populate_slide(
    prs: Presentation,
    slide: Any,
    profile: dict[str, Any],
    plan: dict[str, Any],
    idx: int,
    total: int,
    style: dict[str, Any],
    spec: dict[str, Any],
    template_used: bool,
    work_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    slide_w, slide_h = int(prs.slide_width), int(prs.slide_height)
    hint = plan.get("layout_hint") or plan.get("role") or "content"
    title_text = plan.get("title") or ""
    claim = plan.get("claim") or ""
    bullets = [normalize_ws(b) for b in (plan.get("bullets") or []) if normalize_ws(b)]
    notes = plan.get("notes") or ""
    figure = plan.get("figure") or None
    table_obj = plan.get("table") if isinstance(plan.get("table"), dict) else None
    chart_obj = plan.get("chart") if isinstance(plan.get("chart"), dict) else None
    table_rows: list[list[str]] = []
    if table_obj:
        for row in (table_obj.get("rows") or [])[:12]:
            if isinstance(row, list) and row:
                table_rows.append([normalize_ws("" if c is None else str(c)) for c in row[:8]])
        table_rows = [r for r in table_rows if any(r)]
        if not table_rows:
            table_obj = None
    info: dict[str, Any] = {"warnings": [], "font_sizes": {}, "title": title_text}
    if not template_used:
        _add_bare_chrome(slide, style, hint == "title" or plan.get("role") == "title", slide_w, slide_h)

    title_shape = _find_title_shape(slide)
    subtitle_shape = _find_subtitle_shape(slide)

    if hint == "title" or plan.get("role") == "title":
        # Title slide: prefer title + subtitle placeholders.
        if title_shape is not None:
            title_size = _write_title(title_shape, title_text, style, force_name=not template_used)
        else:
            title_box = _add_textbox(slide, (Inches(0.75), Inches(1.25), slide_w - Inches(1.5), Inches(1.5)), style)
            title_box.name = "Title"
            title_shape = title_box
            title_size = _write_title(title_box, title_text, style, force_name=True)
        info["font_sizes"]["title"] = title_size
        subtitle = plan.get("subtitle") or ""
        if subtitle:
            if subtitle_shape is not None:
                sub_size = _write_subtitle(subtitle_shape, subtitle, style, force_name=not template_used)
            else:
                sub_box = _add_textbox(slide, (Inches(0.8), Inches(max(2.9, (title_shape.top + title_shape.height + Inches(0.2)) / 914400.0)), slide_w - Inches(1.6), Inches(0.8)), style)
                sub_box.name = "Subtitle"
                sub_size = _write_subtitle(sub_box, subtitle, style, force_name=True)
            info["font_sizes"]["subtitle"] = sub_size
        # If the title layout has body placeholders, remove unused ones to avoid clutter.
        for ph in list(slide.placeholders):
            if _get_ph_type(ph) in BODY_TYPES and not (ph.text or "").strip():
                _remove_shape(ph)
        if bullets:
            # Rare for title slides: put bullets under subtitle.
            top = Inches(3.8) if subtitle else Inches(2.9)
            body_box = _add_textbox(slide, (Inches(0.8), min(top, slide_h - Inches(2.0)), slide_w - Inches(1.6), Inches(1.6)), style)
            _write_content(body_box, "", bullets, style, force_name=not template_used, bullet_prefix=True)
        if template_used:
            _add_slide_number(slide, idx, total, style, slide_w, slide_h)
            if spec.get("footer"):
                _add_footer(slide, spec["footer"], style, slide_w, slide_h)
        else:
            _add_slide_number(slide, idx, total, style, slide_w, slide_h)
            _add_footer(slide, spec.get("footer") or spec.get("title") or "Academic Presentation", style, slide_w, slide_h)
        if notes:
            slide.notes_slide.notes_text_frame.text = notes
        return info

    # Content-oriented slides.
    if title_shape is not None:
        title_size = _write_title(title_shape, title_text, style, force_name=not template_used)
    else:
        title_box = _add_textbox(slide, (Inches(0.65), Inches(0.42), slide_w - Inches(1.3), Inches(0.9)), style)
        title_box.name = "Title"
        title_shape = title_box
        title_size = _write_title(title_box, title_text, style, force_name=True)
    info["font_sizes"]["title"] = title_size

    body_shapes = _find_body_shapes(slide, exclude={id(title_shape)} if title_shape is not None else set())
    body_shape = body_shapes[0] if body_shapes else None
    secondary_bodies = body_shapes[1:] if len(body_shapes) > 1 else []

    # Remove unused secondary body placeholders to avoid nested placeholder prompts.
    for sec in secondary_bodies:
        if not (sec.text or "").strip():
            _remove_shape(sec)

    pic_placeholders = [ph for ph in list(slide.shapes) if _get_ph_type(ph) in PICTURE_TYPES]
    image_rect: tuple[int, int, int, int] | None = None

    content = _content_rect(slide, title_shape, slide_w, slide_h)
    table_rect: tuple[int, int, int, int] | None = None
    if figure:
        # Reserve the right side for the real figure; keep text in the left half.
        if pic_placeholders:
            image_rect = _shape_rect(pic_placeholders[0])
            for ph in pic_placeholders:
                _remove_shape(ph)
            avail = content
            text_w = int(avail[2] * 0.48)
            text_rect = (avail[0], avail[1], text_w, avail[3])
            img_left = max(avail[0] + text_w + Inches(0.2), image_rect[0])
            image_rect = (img_left, avail[1], max(Inches(2.0), avail[0] + avail[2] - img_left), max(Inches(1.4), int(avail[3] * 0.78)))
        else:
            text_w = int(content[2] * 0.50)
            text_rect = (content[0], content[1], text_w, content[3])
            img_left = content[0] + text_w + Inches(0.22)
            img_w = max(Inches(2.0), content[0] + content[2] - img_left)
            img_h = max(Inches(1.4), int(content[3] * 0.78))
            image_rect = (img_left, content[1], img_w, img_h)
        if body_shape is not None:
            _set_rect(body_shape, _rect_within(text_rect, slide_w, slide_h))
        else:
            body_shape = _add_textbox(slide, text_rect, style)
    elif table_obj or chart_obj:
        # Real source table/chart on the right, claim/bullets on the left.
        for ph in pic_placeholders:
            _remove_shape(ph)
        text_w = int(content[2] * 0.47)
        text_rect = (content[0], content[1], text_w, content[3])
        if body_shape is not None:
            _set_rect(body_shape, _rect_within(text_rect, slide_w, slide_h))
        else:
            body_shape = _add_textbox(slide, text_rect, style)
        table_left = content[0] + text_w + Inches(0.22)
        table_rect = (table_left, content[1], max(Inches(2.2), content[0] + content[2] - table_left), max(Inches(1.5), int(content[3] * 0.78)))
    else:
        for ph in pic_placeholders:
            _remove_shape(ph)
        if body_shape is not None:
            # Clamp body placeholder to the usable content area below the title and above footers.
            l, t, w, h = _shape_rect(body_shape)
            clamped = _rect_within((max(l, content[0]), max(t, content[1]), min(w, content[0] + content[2] - max(l, content[0])), min(h, content[1] + content[3] - max(t, content[1]))), slide_w, slide_h)
            if clamped[2] > Inches(1.5) and clamped[3] > Inches(0.8):
                _set_rect(body_shape, clamped)
        else:
            body_shape = _add_textbox(slide, content, style)

    if body_shape is not None:
        # If there are two body placeholders and no figure, use the second for remaining bullets.
        if not figure and secondary_bodies and len(bullets) >= 2:
            split = max(1, len(bullets) // 2)
            body1_rect = _shape_rect(body_shape)
            body2_rect = _shape_rect(secondary_bodies[0])
            # If they overlap heavily, fall back to single-column.
            overlap = not (body1_rect[0] + body1_rect[2] <= body2_rect[0] or body2_rect[0] + body2_rect[2] <= body1_rect[0])
            if not overlap:
                fit = _write_content(body_shape, claim, bullets[:split], style, force_name=not template_used, bullet_prefix=not template_used)
                _write_content(secondary_bodies[0], "", bullets[split:], style, force_name=not template_used, bullet_prefix=not template_used, base_size=style.get("body_size"), min_size=style.get("min_body"))
                info["font_sizes"]["body"] = fit
                body_shape = body_shape
                secondary_bodies = []
            else:
                fit = _write_content(body_shape, claim, bullets, style, force_name=not template_used, bullet_prefix=not template_used)
                info["font_sizes"]["body"] = fit
        else:
            fit = _write_content(body_shape, claim, bullets, style, force_name=not template_used, bullet_prefix=not template_used)
            info["font_sizes"]["body"] = fit
    else:
        info["warnings"].append("no_body_shape")

    # Add figure and caption only after text layout is settled.
    if figure:
        fig_path = figure.get("path") or ""
        if fig_path and not is_path_within_roots(fig_path, allowed_media_roots(spec, work_dir)):
            info["warnings"].append("figure_path_outside_allowed_roots")
            fig_path = ""
        if image_rect and fig_path and Path(fig_path).exists():
            pic = _add_picture_fit(slide, fig_path, _rect_within(image_rect, slide_w, slide_h), alt=str(figure.get("caption") or figure.get("locator") or "Source figure"))
            if pic is None:
                info["warnings"].append("figure_insert_failed")
            else:
                cap_top = min(int(pic.top + pic.height + Inches(0.06)), slide_h - Inches(0.95))
                cap_h = max(Inches(0.35), min(Inches(0.8), slide_h - Inches(0.68) - cap_top))
                cap_box = _add_textbox(slide, _rect_within((image_rect[0], cap_top, image_rect[2], cap_h), slide_w, slide_h), style)
                cap_text = normalize_ws(figure.get("caption") or "Source figure")
                loc = normalize_ws(figure.get("locator") or "")
                if loc and loc.lower() not in cap_text.lower():
                    cap_text = f"{cap_text} [{loc}]"
                cap_text, _ = truncate_text(cap_text, 220)
                _write_content(cap_box, "", [cap_text], style, force_name=True, base_size=9.5, min_size=7.5)
                info["figure_inserted"] = True
        else:
            info["warnings"].append("figure_missing")
    else:
        info["figure_inserted"] = False

    if chart_obj and table_rect and not figure:
        cshape = _add_chart(slide, _rect_within(table_rect, slide_w, slide_h), chart_obj, style)
        if cshape is None:
            info["warnings"].append("chart_insert_failed")
            info["chart_inserted"] = False
        else:
            info["chart_inserted"] = True
            cap_top = min(int(cshape.top + cshape.height + Inches(0.05)), slide_h - Inches(0.95))
            cap_h = max(Inches(0.28), min(Inches(0.72), slide_h - Inches(0.66) - cap_top))
            cap_box = _add_textbox(slide, _rect_within((table_rect[0], cap_top, table_rect[2], cap_h), slide_w, slide_h), style)
            cap_parts = [normalize_ws(chart_obj.get("caption") or "Source chart")]
            loc = normalize_ws(chart_obj.get("locator") or "")
            if loc and loc.lower() not in cap_parts[0].lower():
                cap_parts.append(f"[{loc}]")
            if chart_obj.get("truncated"):
                cap_parts.append("excerpt: first 12 categories")
            _write_content(cap_box, "", [" ".join(cap_parts)], style, force_name=True, base_size=8.5, min_size=7.0)
    else:
        info["chart_inserted"] = False

    if table_obj and table_rect and not figure and not chart_obj:
        # Smaller font when the table has more rows; still a native editable table.
        tfont = max(7.5, min(11.0, 11.0 - 0.45 * max(0, len(table_rows) - 6)))
        tshape = _add_table(slide, _rect_within(table_rect, slide_w, slide_h), table_rows, style, font_size=tfont)
        if tshape is None:
            info["warnings"].append("table_insert_failed")
            info["table_inserted"] = False
        else:
            info["table_inserted"] = True
            cap_top = min(int(tshape.top + tshape.height + Inches(0.05)), slide_h - Inches(0.95))
            cap_h = max(Inches(0.28), min(Inches(0.72), slide_h - Inches(0.66) - cap_top))
            cap_box = _add_textbox(slide, _rect_within((table_rect[0], cap_top, table_rect[2], cap_h), slide_w, slide_h), style)
            cap_parts = [normalize_ws(table_obj.get("caption") or "Source table")]
            loc = normalize_ws(table_obj.get("locator") or "")
            if loc and loc.lower() not in cap_parts[0].lower():
                cap_parts.append(f"[{loc}]")
            if table_obj.get("truncated"):
                cap_parts.append("excerpt: first 10 rows")
            _write_content(cap_box, "", [" ".join(cap_parts)], style, force_name=True, base_size=8.5, min_size=7.0)
    else:
        info["table_inserted"] = False

    _add_evidence_marker(slide, plan, style, slide_w, slide_h)
    _add_slide_number(slide, idx, total, style, slide_w, slide_h)
    if not template_used:
        _add_footer(slide, spec.get("footer") or spec.get("title") or "Academic Presentation", style, slide_w, slide_h)
    elif spec.get("footer"):
        _add_footer(slide, spec["footer"], style, slide_w, slide_h)

    if notes:
        slide.notes_slide.notes_text_frame.text = notes
    return info


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------

def _pad_plan_slides(plan: dict[str, Any], target: int | None, exact: bool, spec: dict[str, Any], source_index: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    slides = list(plan.get("slides") or [])
    if not target:
        return plan, warnings
    if len(slides) > target:
        warnings.append(f"plan_slide_count_trimmed:{len(slides)}->{target}")
        slides = slides[:target]
    elif len(slides) < target and exact:
        docs = source_index.get("documents", [])
        k = 0
        while len(slides) < target:
            k += 1
            bullets = []
            for d in docs:
                bullets.append(f"{d['name']} — extraction: {d.get('extraction_method')}; locator index: source_index.json")
            if not bullets:
                bullets = ["Source index unavailable; no content invented for this appendix slide."]
            slides.append({
                "id": f"S{len(slides) + 1}",
                "role": "evidence",
                "title": f"Appendix: source locator index {k}",
                "claim": "",
                "bullets": bullets,
                "evidence": [],
                "figure": None,
                "evidence_optional": True,
                "notes": "Appendix slide generated to satisfy the exact requested slide count. It lists real source files and locator references only.",
                "layout_hint": "content",
            })
        warnings.append(f"plan_slide_count_padded:{len(plan.get('slides') or [])}->{target}")
    elif len(slides) < target:
        warnings.append(f"plan_slide_count_below_target_non_exact:{len(slides)}<{target}")
    out = dict(plan)
    out["slides"] = slides
    return out, warnings


def build_generate(spec: dict[str, Any], plan: dict[str, Any], source_index: dict[str, Any], out_path: str | os.PathLike[str], work_dir: str | os.PathLike[str]) -> dict[str, Any]:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    template_path = spec.get("template_path")
    template_used = bool(template_path and Path(template_path).exists())
    warnings: list[str] = []
    target = spec.get("slide_count")
    exact = bool(spec.get("slide_count_exact"))
    plan, pad_warn = _pad_plan_slides(plan, target, exact, spec, source_index)
    warnings.extend(pad_warn)

    template_fallback: dict[str, Any] = {}
    if template_used:
        try:
            prs = Presentation(str(template_path))
            before_hashes = package_hashes(template_path)
            # Delete sample slides; master/layouts/theme stay untouched.
            sld_ids = prs.slides._sldIdLst
            for sld_id in list(sld_ids):
                r_id = sld_id.get(qn("r:id"))
                try:
                    prs.part.drop_rel(r_id)
                except Exception:
                    pass
                sld_ids.remove(sld_id)
        except Exception as exc:
            # A corrupt or unsupported template must not kill the whole run:
            # build a clean 16:9 deck and report the fallback explicitly.
            warnings.append(f"template_unusable_fallback_bare:{type(exc).__name__}:{exc}")
            template_fallback = {"from": str(template_path), "reason": f"{type(exc).__name__}: {exc}"}
            template_path = None
            template_used = False
            prs = Presentation()
            prs.slide_width = Inches(13.333)
            prs.slide_height = Inches(7.5)
            before_hashes = {}
    else:
        prs = Presentation()
        prs.slide_width = Inches(13.333)
        prs.slide_height = Inches(7.5)
        before_hashes = {}
        warnings.append("template_missing_using_bare_16x9_deck" if spec.get("template_requested") else "bare_16x9_deck_used")

    style = theme_style(prs)
    slide_inventory = _slot_inventory(prs)
    used_layouts: dict[int, int] = {}
    slides = plan.get("slides") or []
    total = len(slides)
    slide_infos: list[dict[str, Any]] = []
    for idx, slide_plan in enumerate(slides, start=1):
        hint = slide_plan.get("layout_hint") or slide_plan.get("role") or "content"
        if not template_used:
            layout, profile = _choose_layout(prs, hint, used_layouts, force_blank=True)
        else:
            layout, profile = _choose_layout(prs, hint, used_layouts)
        slide = prs.slides.add_slide(layout)
        info = _populate_slide(prs, slide, profile, slide_plan, idx, total, style, spec, template_used, work_dir)
        info.update({"index": idx, "role": slide_plan.get("role"), "layout": profile["name"]})
        slide_infos.append(info)
        for w in info.get("warnings", []):
            if w not in warnings:
                warnings.append(w)
    prs.save(str(out_path))
    after_hashes = package_hashes(out_path) if template_used else {}
    template_diff = diff_hashes(before_hashes, after_hashes) if template_used else {"changed": [], "added": [], "removed": [], "unchanged": True, "not_applicable": True}
    return {
        "mode": "generate",
        "output_path": str(out_path),
        "template_path": template_path if template_used else None,
        "template_used": template_used,
        "template_integrity": template_diff,
        "template_master_unchanged": bool(template_diff.get("unchanged", True)) if template_used else None,
        "template_fallback": template_fallback,
        "theme": style_summary(style),
        "slide_count": len(prs.slides),
        "slides": slide_infos,
        "slots": slide_inventory,
        "layout_usage": {str(k): v for k, v in used_layouts.items()},
        "warnings": warnings,
        "plan_slide_count": total,
    }


# ---------------------------------------------------------------------------
# Editing operations
# ---------------------------------------------------------------------------

def _get_slide(prs: Presentation, number: int) -> Any | None:
    try:
        slides = list(prs.slides)
        if 1 <= number <= len(slides):
            return slides[number - 1]
    except Exception:
        pass
    return None


def _slide_text_before(slide: Any) -> dict[str, Any]:
    texts = [_shape_text(sh) for sh in _iter_shapes(slide.shapes)]
    title = ""
    tsh = _find_title_shape(slide)
    if tsh is not None:
        title = tsh.text_frame.text or ""
    notes = ""
    try:
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text or ""
    except Exception:
        pass
    return {"title": title, "text": "\n".join(t for t in texts if t), "notes": notes}


def _replace_in_text_frame(tf: Any, find: str, replace: str, case_insensitive: bool = False) -> int:
    count = 0
    if not find:
        return 0
    for p in list(tf.paragraphs):
        original = p.text or ""
        if not original:
            continue
        if case_insensitive:
            pattern = re.compile(re.escape(find), re.I)
            if not pattern.search(original):
                continue
            new_text = pattern.sub(replace, original)
        else:
            if find not in original:
                continue
            new_text = original.replace(find, replace)
        count += 1
        runs = list(p.runs)
        rpr = None
        if runs:
            try:
                if runs[0]._r.rPr is not None:
                    rpr = copy.deepcopy(runs[0]._r.rPr)
            except Exception:
                rpr = None
            for r in runs:
                try:
                    r._r.getparent().remove(r._r)
                except Exception:
                    pass
        run = p.add_run()
        run.text = new_text
        if rpr is not None:
            try:
                run._r.insert(0, rpr)
            except Exception:
                pass
    return count


def _replace_in_slide(slide: Any, find: str, replace: str, case_insensitive: bool = False) -> int:
    total = 0
    for sh in _iter_shapes(slide.shapes):
        if sh.has_text_frame:
            total += _replace_in_text_frame(sh.text_frame, find, replace, case_insensitive)
        elif getattr(sh, "has_table", False) and sh.has_table:
            for row in sh.table.rows:
                for cell in row.cells:
                    total += _replace_in_text_frame(cell.text_frame, find, replace, case_insensitive)
    return total


def _set_title_shape_text(slide: Any, text: str, style: dict[str, Any], prs: Presentation, force_name: bool = False) -> bool:
    sh = _find_title_shape(slide)
    if sh is None:
        rect = (Inches(0.65), Inches(0.42), int(prs.slide_width) - Inches(1.3), Inches(0.95))
        sh = _add_textbox(slide, rect, style)
        _write_title(sh, text, style, force_name=True)
        return True
    _write_title(sh, text, style, force_name=force_name)
    return True


def _textbox_in_content(prs: Presentation, slide: Any, style: dict[str, Any], width_ratio: float = 1.0, height_ratio: float = 1.0) -> Any:
    sw, sh = int(prs.slide_width), int(prs.slide_height)
    title = _find_title_shape(slide)
    rect = _content_rect(slide, title, sw, sh)
    l, t, w, h = rect
    return _add_textbox(slide, _rect_within((l, t, int(w * width_ratio), int(h * height_ratio)), sw, sh), style)


def _set_bullets_on_slide(prs: Presentation, slide: Any, bullets: list[str], style: dict[str, Any], append: bool = False, force_name: bool = False) -> int:
    bullets = [normalize_ws(b) for b in bullets if normalize_ws(b)]
    body = None
    candidates = _find_body_shapes(slide, exclude={id(_find_title_shape(slide))} if _find_title_shape(slide) is not None else set())
    if candidates:
        body = candidates[0]
    if body is None:
        body = _textbox_in_content(prs, slide, style)
        force_name = True
    tf = body.text_frame
    if append:
        start_idx = 0
        for b in bullets:
            p = tf.add_paragraph()
            p.level = 0
            run = p.add_run()
            run.text = ("• " + b) if force_name else b
            if force_name:
                _apply_font(run, style, size=style.get("body_size", 17.0), bold=False, color=style.get("text"), force_name=True)
                p.space_after = Pt(7)
            start_idx += 1
        return start_idx
    _write_content(body, "", bullets, style, force_name=force_name, bullet_prefix=force_name)
    return len(bullets)


def _apply_notes(slide: Any, text: str, append: bool) -> tuple[str, str]:
    old = ""
    try:
        if slide.has_notes_slide:
            old = slide.notes_slide.notes_text_frame.text or ""
    except Exception:
        old = ""
    new = ((old.rstrip() + "\n\n" + text.strip()) if append and old.strip() else text.strip())
    slide.notes_slide.notes_text_frame.text = new
    return old, new


def _delete_slide_at(prs: Presentation, idx: int) -> bool:
    sld_ids = prs.slides._sldIdLst
    items = list(sld_ids)
    if not (1 <= idx <= len(items)):
        return False
    sld_id = items[idx - 1]
    r_id = sld_id.get(qn("r:id"))
    try:
        prs.part.drop_rel(r_id)
    except Exception:
        pass
    sld_ids.remove(sld_id)
    return True


def _move_slide(prs: Presentation, from_idx: int, to_idx: int) -> bool:
    sld_ids = prs.slides._sldIdLst
    items = list(sld_ids)
    n = len(items)
    if not (1 <= from_idx <= n and 1 <= to_idx <= n):
        return False
    elem = items[from_idx - 1]
    sld_ids.remove(elem)
    current = list(sld_ids)
    insert_at = max(0, min(len(current), to_idx - 1))
    if insert_at >= len(current):
        sld_ids.append(elem)
    else:
        sld_ids.insert(insert_at, elem)
    return True


def _reorder_slides(prs: Presentation, order: list[int]) -> bool:
    sld_ids = prs.slides._sldIdLst
    items = list(sld_ids)
    n = len(items)
    if n == 0 or len(order) != n or sorted(order) != list(range(1, n + 1)):
        return False
    for item in list(sld_ids):
        sld_ids.remove(item)
    for idx in order:
        sld_ids.append(items[idx - 1])
    return True


def _duplicate_slide(prs: Presentation, src_idx: int, insert_to: int | None, style: dict[str, Any], spec: dict[str, Any], template_used: bool) -> tuple[bool, str]:
    src = _get_slide(prs, src_idx)
    if src is None:
        return False, "source_slide_not_found"
    try:
        new_slide = prs.slides.add_slide(src.slide_layout)
    except Exception as exc:
        return False, f"add_slide_failed:{exc}"
    title = ""
    tsh = _find_title_shape(src)
    if tsh is not None:
        title = tsh.text_frame.text or ""
    body_line_groups: list[list[str]] = []
    for sh in _iter_shapes(src.shapes):
        if sh is tsh or not sh.has_text_frame:
            continue
        lines = [normalize_ws(x) for x in (sh.text_frame.text or "").splitlines() if normalize_ws(x)]
        if lines and _get_ph_type(sh) not in META_TYPES:
            body_line_groups.append(lines)
    if title:
        _set_title_shape_text(new_slide, title, style, prs, force_name=not template_used)
    # Fill first body placeholder (or add a textbox) with non-title lines.
    non_title = []
    for lines in body_line_groups:
        for ln in lines:
            if normalize_ws(ln) != normalize_ws(title) and ln not in non_title:
                non_title.append(ln)
    if non_title:
        _set_bullets_on_slide(prs, new_slide, non_title, style, append=False, force_name=not template_used)
    # Copy pictures as real image objects.
    for sh in _iter_shapes(src.shapes):
        if sh.shape_type == MSO_SHAPE_TYPE.PICTURE:
            try:
                rect = _shape_rect(sh)
                data = sh.image.blob
                ext = (getattr(sh.image, "ext", None) or "png").lower()
                tmp = ensure_dir(Path(spec.get("work_dir") or ".") / "tmp_edit") / f"dup_{src_idx}_{abs(hash(data))}.{ext}"
                tmp.write_bytes(data)
                _add_picture_fit(new_slide, tmp, rect)
            except Exception:
                pass
    # Copy notes.
    try:
        if src.has_notes_slide and (src.notes_slide.notes_text_frame.text or "").strip():
            new_slide.notes_slide.notes_text_frame.text = src.notes_slide.notes_text_frame.text
    except Exception:
        pass
    # Move the newly appended slide into position.
    new_idx = len(prs.slides)
    target = insert_to if insert_to and 1 <= insert_to <= new_idx else min(new_idx, src_idx + 1)
    if target != new_idx:
        _move_slide(prs, new_idx, target)
    return True, "duplicate_simplified_text_and_images"


def _insert_slide_from_op(prs: Presentation, op: dict[str, Any], style: dict[str, Any], spec: dict[str, Any], template_used: bool, used_layouts: dict[int, int]) -> tuple[bool, str, int | None]:
    plan = op.get("plan") if isinstance(op.get("plan"), dict) else None
    if plan is None:
        plan = {
            "id": f"S{len(prs.slides) + 1}",
            "role": op.get("role", "content"),
            "title": op.get("title", "New slide"),
            "claim": op.get("claim", ""),
            "bullets": op.get("bullets", []),
            "evidence": op.get("evidence", []),
            "figure": op.get("figure"),
            "notes": op.get("notes", ""),
            "layout_hint": op.get("layout_hint", "content"),
        }
    hint = plan.get("layout_hint") or "content"
    layout, profile = _choose_layout(prs, hint, used_layouts, force_blank=not template_used)
    new_slide = prs.slides.add_slide(layout)
    _populate_slide(prs, new_slide, profile, plan, len(prs.slides), len(prs.slides) + 1, style, spec, template_used, spec.get("_work_dir"))
    after = op.get("to") or op.get("after") or op.get("slide")
    new_idx = len(prs.slides)
    if isinstance(after, int) and 1 <= after <= new_idx and op.get("after") is not None:
        _move_slide(prs, new_idx, after + 1)
        new_idx = after + 1
    elif isinstance(after, int) and 1 <= after <= new_idx and op.get("to") is not None:
        _move_slide(prs, new_idx, after)
        new_idx = after
    return True, "inserted", new_idx


def _body_shape_for_edit(prs: Presentation, slide: Any, style: dict[str, Any], force_name: bool = False) -> tuple[Any, bool]:
    title = _find_title_shape(slide)
    candidates = _find_body_shapes(slide, exclude={id(title)} if title is not None else set())
    if candidates:
        return candidates[0], force_name
    return _textbox_in_content(prs, slide, style), True


def _set_claim_on_slide(prs: Presentation, slide: Any, text: str, style: dict[str, Any], force_name: bool = False) -> None:
    body, force = _body_shape_for_edit(prs, slide, style, force_name)
    tf = body.text_frame
    first = tf.paragraphs[0] if tf.paragraphs else None
    if first is None:
        first = tf.add_paragraph()
    runs = list(first.runs)
    if runs:
        runs[0].text = text
        for r in runs[1:]:
            r._r.getparent().remove(r._r)
    else:
        r = first.add_run()
        r.text = text
        if force:
            _apply_font(r, style, size=style.get("claim_size", 20.0), bold=True, color=style.get("accent"), force_name=True)
        else:
            r.font.bold = True
            try:
                r.font.color.rgb = style.get("accent")
            except Exception:
                pass


def _delete_bullet_on_slide(prs: Presentation, slide: Any, style: dict[str, Any], index: int | None = None, text: str | None = None) -> tuple[bool, str, int]:
    body, _ = _body_shape_for_edit(prs, slide, style)
    tf = body.text_frame
    paras = list(tf.paragraphs)
    if len(paras) <= 1:
        return False, "no_bullets_to_delete", 0
    first_is_claim = any(getattr(r.font, "bold", False) for r in paras[0].runs)
    offset = 1 if first_is_claim and len(paras) > 1 else 0
    target = None
    if index is not None:
        pos = offset + index - 1
        if 0 <= pos < len(paras):
            target = paras[pos]
    elif text:
        nt = normalize_match(text)
        for p in paras[offset:]:
            if nt and nt in normalize_match(p.text or ""):
                target = p
                break
    if target is None:
        return False, "bullet_not_found", 0
    target._p.getparent().remove(target._p)
    return True, "bullet_deleted", len(paras) - 1


def _compress_slide_on_slide(prs: Presentation, slide: Any, style: dict[str, Any], max_bullets: int = 2, max_chars: int | None = None) -> tuple[int, bool, int]:
    body, _ = _body_shape_for_edit(prs, slide, style)
    tf = body.text_frame
    paras = list(tf.paragraphs)
    if not paras:
        return 0, False, 0
    first_is_claim = len(paras) > 1 and any(getattr(r.font, "bold", False) for r in paras[0].runs)
    offset = 1 if first_is_claim else 0
    removed = 0
    for p in paras[offset + max(0, max_bullets):]:
        if p.text.strip():
            removed += 1
        p._p.getparent().remove(p._p)
    truncated = False
    if max_chars and first_is_claim and paras[0].runs:
        from common import truncate_text as _trunc
        new_text, was_trunc = _trunc(paras[0].text or "", max_chars)
        if was_trunc:
            runs = list(paras[0].runs)
            runs[0].text = new_text
            for r in runs[1:]:
                r._r.getparent().remove(r._r)
            truncated = True
    return removed, truncated, len([p for p in tf.paragraphs[offset:] if p.text.strip()])


def apply_edit_ops(prs: Presentation, ops: list[dict[str, Any]], style: dict[str, Any], spec: dict[str, Any], template_used: bool, used_layouts: dict[int, int]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for i, op in enumerate(ops or [], start=1):
        name = str(op.get("op") or "").strip().lower()
        res: dict[str, Any] = {"index": i, "op": name, "slide": op.get("slide"), "status": "failed", "detail": ""}
        try:
            if name in {"delete_slide", "move_slide", "duplicate_slide"}:
                src = op.get("slide")
                if not isinstance(src, int):
                    res["detail"] = "invalid_slide_number"
                    results.append(res)
                    continue
                if name == "delete_slide":
                    ok = _delete_slide_at(prs, src)
                    res["status"] = "completed" if ok else "failed"
                    res["detail"] = "deleted" if ok else "slide_not_found"
                elif name == "move_slide":
                    to = op.get("to")
                    if not isinstance(to, int):
                        res["detail"] = "missing_target_slide"
                    else:
                        ok = _move_slide(prs, src, to)
                        res["status"] = "completed" if ok else "failed"
                        res["detail"] = f"moved_to_{to}" if ok else "invalid_move"
                else:
                    ok, detail = _duplicate_slide(prs, src, op.get("to"), style, spec, template_used)
                    res["status"] = "completed" if ok else "failed"
                    res["detail"] = detail
                results.append(res)
                continue

            if name == "reorder_slides":
                order = op.get("order") or op.get("slides_order")
                if isinstance(order, list):
                    try:
                        order = [int(x) for x in order]
                    except Exception:
                        order = []
                if _reorder_slides(prs, order):
                    res["status"] = "completed"
                    res["detail"] = "slides_reordered"
                    res["order"] = order
                else:
                    res["detail"] = "invalid_or_incomplete_order"
                results.append(res)
                continue

            if name == "insert_slide":
                ok, detail, new_idx = _insert_slide_from_op(prs, op, style, spec, template_used, used_layouts)
                res["status"] = "completed" if ok else "failed"
                res["detail"] = detail
                res["new_slide_index"] = new_idx
                results.append(res)
                continue

            if op.get("scope") == "all" and name == "replace_text":
                find = op.get("find") or op.get("old") or op.get("text") or ""
                repl = op.get("replace") if "replace" in op else op.get("new", op.get("replacement", ""))
                total = 0
                if find:
                    for s_all in prs.slides:
                        total += _replace_in_slide(s_all, find, str(repl), case_insensitive=bool(op.get("case_insensitive")))
                res["status"] = "completed" if total else "failed"
                res["detail"] = f"replaced_{total}_occurrences_all_slides"
                results.append(res)
                continue

            src = op.get("slide")
            slide = _get_slide(prs, src) if isinstance(src, int) else None
            if slide is None:
                res["detail"] = "slide_not_found"
                results.append(res)
                continue
            before = _slide_text_before(slide)

            if name in {"translate_slide", "adapt_audience"}:
                title_t = op.get("title")
                claim_t = op.get("claim") or op.get("text")
                bullets_t = op.get("bullets")
                notes_t = op.get("notes")
                if not any([title_t, claim_t, bullets_t, notes_t]):
                    res["detail"] = "requires_authored_rewrite: provide title/claim/bullets/notes explicitly"
                else:
                    changed = []
                    if title_t:
                        _set_title_shape_text(slide, str(title_t), style, prs, force_name=not template_used)
                        changed.append("title")
                    if claim_t:
                        _set_claim_on_slide(prs, slide, str(claim_t), style, force_name=not template_used)
                        changed.append("claim")
                    if isinstance(bullets_t, list) and bullets_t:
                        _set_bullets_on_slide(prs, slide, [str(b) for b in bullets_t], style, append=False, force_name=not template_used)
                        changed.append("bullets")
                    if notes_t:
                        _apply_notes(slide, str(notes_t), append=False)
                        changed.append("notes")
                    res["status"] = "completed"
                    res["detail"] = "rewrote_" + ",".join(changed)
                    if op.get("evidence"):
                        res["evidence"] = op.get("evidence")
            elif name == "set_claim":
                text = op.get("text") or op.get("claim") or op.get("value") or ""
                if not text:
                    res["detail"] = "empty_claim_text"
                else:
                    _set_claim_on_slide(prs, slide, str(text), style, force_name=not template_used)
                    res["status"] = "completed"
                    res["detail"] = "claim_updated"
                    if op.get("evidence"):
                        res["evidence"] = op.get("evidence")
            elif name == "delete_bullet":
                idx_val = op.get("index", op.get("bullet_index", op.get("number")))
                try:
                    idx_val = int(idx_val) if idx_val is not None else None
                except Exception:
                    idx_val = None
                ok, detail, remaining = _delete_bullet_on_slide(prs, slide, style, index=idx_val, text=op.get("text") or op.get("match"))
                res["status"] = "completed" if ok else "failed"
                res["detail"] = detail
                res["remaining_bullets"] = remaining
            elif name == "compress_slide":
                try:
                    max_b = int(op.get("max_bullets", op.get("max_items", 2)))
                except Exception:
                    max_b = 2
                try:
                    max_c = int(op.get("max_chars")) if op.get("max_chars") else None
                except Exception:
                    max_c = None
                removed, truncated, remaining = _compress_slide_on_slide(prs, slide, style, max_bullets=max_b, max_chars=max_c)
                res["status"] = "completed"
                res["detail"] = f"removed_{removed}_bullets_remaining_{remaining}" + ("_claim_truncated" if truncated else "")
                res["removed_bullets"] = removed
                res["remaining_bullets"] = remaining
                res["claim_truncated"] = truncated
            elif name == "set_title":
                text = op.get("text") or op.get("value") or op.get("title") or ""
                if not text:
                    res["detail"] = "empty_title_text"
                else:
                    _set_title_shape_text(slide, text, style, prs, force_name=not template_used)
                    res["status"] = "completed"
                    res["detail"] = "title_updated"
            elif name == "set_subtitle":
                text = op.get("text") or op.get("value") or ""
                sub = _find_subtitle_shape(slide)
                if sub is None:
                    sw, sh = int(prs.slide_width), int(prs.slide_height)
                    sub = _add_textbox(slide, (Inches(0.8), Inches(2.6), sw - Inches(1.6), Inches(0.8)), style)
                _write_subtitle(sub, text, style, force_name=not template_used)
                res["status"] = "completed"
                res["detail"] = "subtitle_updated"
            elif name == "replace_text":
                find = op.get("find") or op.get("old") or op.get("text") or ""
                repl = op.get("replace") if "replace" in op else op.get("new", op.get("replacement", ""))
                if not find:
                    res["detail"] = "empty_find_text"
                else:
                    count = _replace_in_slide(slide, find, str(repl), case_insensitive=bool(op.get("case_insensitive")))
                    if count == 0:
                        count = _replace_in_slide(slide, find, str(repl), case_insensitive=True)
                        res["detail"] = f"replaced_{count}_occurrences_case_insensitive"
                    else:
                        res["detail"] = f"replaced_{count}_occurrences"
                    res["status"] = "completed" if count else "failed"
            elif name in {"set_bullets", "append_bullets"}:
                bullets = op.get("bullets")
                if bullets is None and op.get("text"):
                    bullets = [op["text"]]
                if isinstance(bullets, str):
                    bullets = [bullets]
                bullets = [str(b) for b in (bullets or [])]
                if not bullets:
                    res["detail"] = "empty_bullets"
                else:
                    _set_bullets_on_slide(prs, slide, bullets, style, append=(name == "append_bullets"), force_name=not template_used)
                    res["status"] = "completed"
                    res["detail"] = f"{name}_count_{len(bullets)}"
            elif name in {"set_notes", "add_notes"}:
                text = op.get("text") or op.get("notes") or op.get("value") or ""
                if not text:
                    res["detail"] = "empty_notes_text"
                else:
                    _apply_notes(slide, str(text), append=(name == "add_notes"))
                    res["status"] = "completed"
                    res["detail"] = name
            elif name == "replace_image":
                path = op.get("path") or op.get("image") or ""
                if path and not is_path_within_roots(path, allowed_media_roots(spec, spec.get("_work_dir"))):
                    res["status"] = "failed"
                    res["detail"] = "image_path_outside_allowed_roots"
                    results.append(res)
                    continue
                target = None
                for sh in slide.shapes:
                    if sh.shape_type == MSO_SHAPE_TYPE.PICTURE:
                        target = sh
                        break
                if not path or not Path(path).exists():
                    res["detail"] = "image_path_missing"
                else:
                    if target is not None:
                        rect = _shape_rect(target)
                        _remove_shape(target)
                    else:
                        sw, sh = int(prs.slide_width), int(prs.slide_height)
                        rect = _content_rect(slide, _find_title_shape(slide), sw, sh)
                    pic = _add_picture_fit(slide, path, rect)
                    if pic is None:
                        res["detail"] = "image_add_failed"
                    else:
                        res["status"] = "completed"
                        res["detail"] = "image_replaced_aspect_fit"
            else:
                res["detail"] = "unsupported_op"
            after = _slide_text_before(slide) if _get_slide(prs, src) is not None else {}
            if before.get("title") != after.get("title"):
                res["title_before"] = before.get("title")
                res["title_after"] = after.get("title")
            if before.get("text") != after.get("text"):
                res["text_changed"] = True
            if before.get("notes") != after.get("notes"):
                res["notes_changed"] = True
        except Exception as exc:
            res["status"] = "failed"
            res["detail"] = f"exception:{type(exc).__name__}:{exc}"
        results.append(res)
    return results


def build_edit(spec: dict[str, Any], plan: dict[str, Any], source_index: dict[str, Any], out_path: str | os.PathLike[str], work_dir: str | os.PathLike[str]) -> dict[str, Any]:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    starting = spec.get("starting_deck_path")
    warnings: list[str] = []
    if not starting or not Path(starting).exists():
        raise FileNotFoundError("starting_deck_missing")
    shutil.copyfile(starting, out_path)
    before_hashes = package_hashes(out_path)
    before_snapshot = snapshot_deck(out_path)
    prs = Presentation(str(out_path))
    style = theme_style(prs)
    used_layouts: dict[int, int] = {}
    ops = plan.get("ops") or []
    spec = dict(spec)
    spec["_work_dir"] = str(work_dir)
    try:
        op_results = apply_edit_ops(prs, ops, style, spec, template_used=True, used_layouts=used_layouts)
        if not ops:
            warnings.append("edit_ops_empty_deck_left_unchanged")
        prs.save(str(out_path))
    except Exception as exc:
        # A mid-edit exception must not leave a half-edited deck as the deliverable.
        try:
            shutil.copyfile(starting, out_path)
        except Exception:
            pass
        warnings.append(f"edit_aborted_restored_starting_deck:{exc}")
        op_results = [{"index": 0, "op": "build_edit", "status": "failed", "detail": str(exc)}]
    after_hashes = package_hashes(out_path)
    after_snapshot = snapshot_deck(out_path)
    template_diff = diff_hashes(before_hashes, after_hashes)
    for r in op_results:
        if r.get("status") != "completed":
            warnings.append(f"op_{r.get('index')}_{r.get('op')}_failed:{r.get('detail')}")
    return {
        "mode": "edit",
        "output_path": str(out_path),
        "starting_deck_path": starting,
        "template_used": True,
        "template_integrity": template_diff,
        "template_master_unchanged": bool(template_diff.get("unchanged")),
        "theme": style_summary(style),
        "slide_count": len(prs.slides),
        "ops": op_results,
        "before_snapshot": before_snapshot,
        "after_snapshot": after_snapshot,
        "warnings": warnings,
    }


def diff_snapshots(before: dict[str, Any], after: dict[str, Any], op_results: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    before_slides = before.get("slides", [])
    after_slides = after.get("slides", [])
    used_before: set[int] = set()
    per_slide: list[dict[str, Any]] = []
    for ai, a in enumerate(after_slides, start=1):
        match_idx = None
        status = "added"
        # Exact XML hash match.
        for bi, b in enumerate(before_slides, start=1):
            if bi in used_before:
                continue
            if a["xml_hash"] == b["xml_hash"]:
                match_idx, status = bi, ("unchanged" if bi == ai else "moved")
                break
        if match_idx is None:
            for bi, b in enumerate(before_slides, start=1):
                if bi in used_before:
                    continue
                if a["signature"] == b["signature"]:
                    match_idx, status = bi, ("unchanged" if bi == ai else "moved")
                    break
        if match_idx is None:
            for bi, b in enumerate(before_slides, start=1):
                if bi in used_before:
                    continue
                if normalize_ws(a.get("title", "")).lower() == normalize_ws(b.get("title", "")).lower() and a.get("text", "") and b.get("text", ""):
                    # Same title but content changed: preferred modified pairing.
                    match_idx, status = bi, "modified"
                    break
        if match_idx is None:
            for bi, b in enumerate(before_slides, start=1):
                if bi in used_before:
                    continue
                # Last resort: best text overlap.
                aw = set(re.findall(r"\w+", a.get("text", "").lower()))
                bw = set(re.findall(r"\w+", b.get("text", "").lower()))
                if aw and bw and len(aw & bw) / max(1, len(aw | bw)) > 0.5:
                    match_idx, status = bi, "modified"
                    break
        if match_idx is not None:
            used_before.add(match_idx)
            b = before_slides[match_idx - 1]
            if a["xml_hash"] != b["xml_hash"] and status == "unchanged":
                status = "modified" if a["signature"] != b["signature"] else "reformatted"
            if status in {"modified", "reformatted"}:
                # If only index differs and signature matches, classify as moved.
                if a["signature"] == b["signature"] and match_idx != ai:
                    status = "moved"
            fields = []
            if a.get("title") != b.get("title"):
                fields.append("title")
            if a.get("text") != b.get("text"):
                fields.append("text")
            if a.get("notes") != b.get("notes"):
                fields.append("notes")
            if a.get("images") != b.get("images"):
                fields.append("images")
            if a.get("layout") != b.get("layout"):
                fields.append("layout")
            per_slide.append({
                "slide": ai,
                "matched_before_slide": match_idx,
                "status": status,
                "changed_fields": fields,
                "before": {"title": b.get("title"), "text": b.get("text"), "notes": b.get("notes"), "image_count": b.get("image_count")},
                "after": {"title": a.get("title"), "text": a.get("text"), "notes": a.get("notes"), "image_count": a.get("image_count")},
            })
        else:
            per_slide.append({
                "slide": ai, "matched_before_slide": None, "status": "added", "changed_fields": ["new_slide"],
                "before": None,
                "after": {"title": a.get("title"), "text": a.get("text"), "notes": a.get("notes"), "image_count": a.get("image_count")},
            })
    removed: list[int] = [bi for bi in range(1, len(before_slides) + 1) if bi not in used_before]
    return {
        "before_slide_count": len(before_slides),
        "after_slide_count": len(after_slides),
        "per_slide": per_slide,
        "removed_slides": removed,
        "ops": op_results or [],
        "summary": {
            "unchanged": sum(1 for x in per_slide if x["status"] == "unchanged"),
            "modified": sum(1 for x in per_slide if x["status"] in {"modified", "reformatted"}),
            "moved": sum(1 for x in per_slide if x["status"] == "moved"),
            "added": sum(1 for x in per_slide if x["status"] == "added"),
            "removed": len(removed),
        },
    }
