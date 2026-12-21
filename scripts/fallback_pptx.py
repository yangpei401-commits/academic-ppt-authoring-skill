"""Standard-library OOXML fallback used only when python-pptx is unavailable.

It reuses the text-only base package in assets/bare_pptx_parts.json or an
existing template package, creates real editable slides/notes/images and
supports the common edit operations at the XML part level. The primary
python-pptx path remains the default; this fallback prevents total failure in
minimal Python environments.
"""
from __future__ import annotations

import base64
import copy
import io
import json
import math
import os
import re
import shutil
import struct
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

from common import allowed_media_roots, cjk_ratio, ensure_dir, is_path_within_roots, normalize_match, normalize_ws, sha256_bytes, sha256_text, truncate_text

NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
NS_CT = "http://schemas.openxmlformats.org/package/2006/content-types"

NS = {"a": NS_A, "p": NS_P, "r": NS_R}

for prefix, uri in (("a", NS_A), ("p", NS_P), ("r", NS_R)):
    ET.register_namespace(prefix, uri)

BASE_PARTS_PATH = Path(__file__).resolve().parent.parent / "assets" / "bare_pptx_parts.json"

REL_LAYOUT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout"
REL_NOTES_SLIDE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide"
REL_NOTES_MASTER = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster"
REL_SLIDE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide"
REL_IMAGE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
REL_THEME = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme"

CT_SLIDE = "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"
CT_NOTES_SLIDE = "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"
CT_NOTES_MASTER = "application/vnd.openxmlformats-officedocument.presentationml.notesMaster+xml"
CT_THEME = "application/vnd.openxmlformats-officedocument.theme+xml"

DEFAULT_STYLE = {
    "accent": "1F4E79",
    "text": "1F2937",
    "muted": "5B6570",
    "latin_font": "Arial",
    "ea_font": "Arial",
}


def available() -> bool:
    return BASE_PARTS_PATH.exists()


def _load_base() -> dict[str, bytes]:
    obj = json.loads(BASE_PARTS_PATH.read_text(encoding="utf-8"))
    parts: dict[str, bytes] = {}
    for name, text in (obj.get("text") or {}).items():
        parts[name] = text.encode("utf-8")
    for name, b64 in (obj.get("binary_b64") or {}).items():
        parts[name] = base64.b64decode(b64)
    return parts


def _read_pkg(path: str | os.PathLike[str]) -> dict[str, bytes]:
    with zipfile.ZipFile(str(path)) as z:
        return {n: z.read(n) for n in z.namelist()}


def _write_pkg(path: str | os.PathLike[str], parts: dict[str, bytes]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(str(p), "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(parts):
            z.writestr(name, parts[name])


def _xml_bytes(root: ET.Element, default_ns: str | None = None, prefix: str | None = None) -> bytes:
    if default_ns and prefix is None:
        ET.register_namespace("", default_ns)
    body = ET.tostring(root, encoding="unicode")
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + body).encode("utf-8")


def _parse(data: bytes) -> ET.Element:
    return ET.fromstring(data)


def _q(ns: str, tag: str) -> str:
    return f"{{{ns}}}{tag}"


def _part_map(path: str | os.PathLike[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    with zipfile.ZipFile(str(path)) as z:
        for n in sorted(z.namelist()):
            if n.endswith(".xml") and n.startswith(("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/")):
                out[n] = sha256_bytes(z.read(n))
    return out


def _diff_hashes(before: dict[str, str], after: dict[str, str]) -> dict[str, Any]:
    changed = [k for k in sorted(set(before) & set(after)) if before[k] != after[k]]
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    added_core = [k for k in added if k.startswith(("ppt/slideMasters/", "ppt/slideLayouts/"))]
    added_theme = [k for k in added if k not in added_core]
    return {
        "changed": changed, "added": added, "removed": removed,
        "added_master_or_layout_parts": added_core,
        "added_theme_or_notes_parts": added_theme,
        "unchanged": not (changed or removed or added_core),
    }


# ---------------------------------------------------------------------------
# Image size / theme / layout helpers
# ---------------------------------------------------------------------------

def _image_size(path: Path) -> tuple[int, int] | None:
    try:
        data = path.read_bytes()
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", data[16:24])
            return int(w), int(h)
        if data[:2] == b"BM":
            w, h = struct.unpack("<ii", data[18:26])
            return abs(int(w)), abs(int(h))
        if data[:6] in (b"GIF87a", b"GIF89a"):
            w, h = struct.unpack("<HH", data[6:10])
            return int(w), int(h)
        if data[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return int(w), int(h)
                if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                seglen = struct.unpack(">H", data[i + 2:i + 4])[0]
                i += 2 + seglen
    except Exception:
        pass
    return None


def _theme_style(parts: dict[str, bytes]) -> dict[str, str]:
    style = dict(DEFAULT_STYLE)
    theme = parts.get("ppt/theme/theme1.xml")
    if not theme:
        return style
    try:
        root = _parse(theme)
        def find_text(path: str, attr: str = "typeface") -> str:
            el = root.find(path, NS)
            return el.get(attr) if el is not None and el.get(attr) else ""
        lat = find_text(".//a:majorFont/a:latin")
        ea = find_text(".//a:majorFont/a:ea")
        if lat:
            style["latin_font"] = lat
        if ea:
            style["ea_font"] = ea
        for key, path in (("accent", ".//a:clrScheme/a:accent1/a:srgbClr"), ("text", ".//a:clrScheme/a:dk1/a:srgbClr")):
            el = root.find(path, NS)
            if el is not None and el.get("val"):
                style[key] = el.get("val")
    except Exception:
        pass
    return style


def _slide_size(parts: dict[str, bytes]) -> tuple[int, int]:
    try:
        root = _parse(parts["ppt/presentation.xml"])
        sz = root.find("./p:sldSz", NS)
        if sz is not None:
            return int(sz.get("cx")), int(sz.get("cy"))
    except Exception:
        pass
    return 12192000, 6858000


def _layout_profile(parts: dict[str, bytes], path: str) -> dict[str, Any]:
    root = _parse(parts[path])
    c_sld = root.find("./p:cSld", NS)
    name = c_sld.get("name") if c_sld is not None else ""
    types = []
    for sp in root.findall(".//p:sp", NS):
        ph = sp.find("./p:nvSpPr/p:nvPr/p:ph", NS)
        if ph is not None:
            types.append(ph.get("type") or "body")
    return {
        "path": path,
        "name": name or Path(path).stem,
        "types": types,
        "has_title": any(t in ("title", "ctrTitle") for t in types),
        "has_subtitle": any(t in ("subTitle", "subtitle") for t in types),
        "has_body": any(t in ("body", "obj", "content") or t is None for t in types),
        "has_picture": any(t in ("pic", "bitmap") for t in types),
        "body_count": sum(1 for t in types if t in ("body", "obj", "content") or t is None),
        "is_blank": not types,
    }


def _choose_layout(parts: dict[str, bytes], hint: str) -> dict[str, Any]:
    layouts = sorted([n for n in parts if n.startswith("ppt/slideLayouts/") and n.endswith(".xml") and "/_rels/" not in n])
    if not layouts:
        layouts = ["ppt/slideLayouts/slideLayout7.xml"] if "ppt/slideLayouts/slideLayout7.xml" in parts else []
    if not layouts:
        return {"path": None, "name": "none", "has_title": False, "has_body": False, "has_subtitle": False, "has_picture": False}
    profiles = [_layout_profile(parts, p) for p in layouts]
    best = profiles[0]
    best_s = -1e9
    for p in profiles:
        s = 0.0
        low = p["name"].lower()
        if p["is_blank"]:
            s -= 10
        if hint == "title":
            s += 12 if p["has_title"] and p["has_subtitle"] else (5 if p["has_title"] else 0)
            s += 4 if "title slide" in low else 0
            s -= 5 if p["has_body"] else 0
        elif hint == "figure":
            s += 8 if p["has_title"] and p["has_body"] else 0
            s += 3 if p["has_picture"] else 0
            s += 2 if "content" in low or "picture" in low else 0
        else:
            s += 10 if p["has_title"] and p["has_body"] else 0
            s += 3 if "title and content" in low else 0
            s += 2 if "blank" in low else 0
        if s > best_s:
            best_s, best = s, p
    return best


def _layout_boxes(parts: dict[str, bytes], layout_path: str | None, sw: int, sh: int) -> dict[str, tuple[int, int, int, int]]:
    out: dict[str, tuple[int, int, int, int]] = {}
    if not layout_path or layout_path not in parts:
        return out
    try:
        root = _parse(parts[layout_path])
        for sp in root.findall(".//p:sp", NS):
            ph = sp.find("./p:nvSpPr/p:nvPr/p:ph", NS)
            if ph is None:
                continue
            typ = ph.get("type") or "body"
            xfrm = sp.find("./p:spPr/a:xfrm", NS)
            if xfrm is None:
                continue
            off = xfrm.find("./a:off", NS)
            ext = xfrm.find("./a:ext", NS)
            if off is None or ext is None:
                continue
            x, y = int(off.get("x", "0")), int(off.get("y", "0"))
            w, h = int(ext.get("cx", "0")), int(ext.get("cy", "0"))
            if w <= 0 or h <= 0:
                continue
            if typ in ("title", "ctrTitle"):
                out["title"] = (x, y, w, h)
            elif typ in ("subTitle", "subtitle"):
                out["subtitle"] = (x, y, w, h)
            elif typ in ("body", "obj", "content") or typ is None:
                if "body" not in out or w * h > out["body"][2] * out["body"][3]:
                    out["body"] = (x, y, w, h)
    except Exception:
        pass
    return out


def _fit_rect(src_w: int, src_h: int, box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    x, y, w, h = box
    if src_w <= 0 or src_h <= 0:
        return box
    scale = min(w / float(src_w), h / float(src_h))
    nw, nh = max(1, int(src_w * scale)), max(1, int(src_h * scale))
    return int(x + (w - nw) / 2), int(y + (h - nh) / 2), nw, nh


# ---------------------------------------------------------------------------
# XML shape builders
# ---------------------------------------------------------------------------

def _run_rpr(tag: str, size_pt: float, bold: bool, color: str, font: str) -> str:
    b = ' b="1"' if bold else ""
    return (
        f'<a:{tag} lang="en-US" sz="{int(round(size_pt * 100))}"{b} dirty="0">'
        f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'
        f'<a:latin typeface="{xml_escape(font)}"/><a:ea typeface="{xml_escape(font)}"/></a:{tag}>'
    )


def _paragraph_xml(text: str, size: float, bold: bool, color: str, font: str, bullet: bool = False, space_after: int = 500) -> str:
    if bullet:
        ppr = f'<a:pPr marL="228600" indent="-228600" algn="l"><a:buChar char="•"/><a:spcAft><a:spcPts val="{space_after}"/></a:spcAft></a:pPr>'
    else:
        ppr = f'<a:pPr marL="0" indent="0" algn="l"><a:buNone/><a:spcAft><a:spcPts val="{space_after}"/></a:spcAft></a:pPr>'
    if not text:
        return f'<a:p>{ppr}<a:endParaRPr lang="en-US"/></a:p>'
    return f'<a:p>{ppr}<a:r>{_run_rpr("rPr", size, bold, color, font)}<a:t>{xml_escape(text)}</a:t></a:r></a:p>'


def _textbox_xml(shape_id: int, name: str, rect: tuple[int, int, int, int], paragraphs: list[dict[str, Any]], anchor: str = "t", fill: str | None = None, ph_type: str | None = None) -> str:
    x, y, w, h = rect
    ps = "".join(
        _paragraph_xml(
            p.get("text", ""), float(p.get("size", 16)), bool(p.get("bold")), p.get("color", "1F2937"),
            p.get("font", "Arial"), bool(p.get("bullet")), int(p.get("space_after", 500)),
        )
        for p in paragraphs
    )
    fill_xml = f'<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill>' if fill else '<a:noFill/>'
    if ph_type:
        nv = f'<p:nvSpPr><p:cNvPr id="{shape_id}" name="{xml_escape(name)}"/><p:cNvSpPr/><p:nvPr><p:ph type="{ph_type}"/></p:nvPr></p:nvSpPr>'
    else:
        nv = f'<p:nvSpPr><p:cNvPr id="{shape_id}" name="{xml_escape(name)}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
    return (
        f'<p:sp>{nv}'
        f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>{fill_xml}<a:ln><a:noFill/></a:ln></p:spPr>'
        f'<p:txBody><a:bodyPr wrap="square" lIns="45720" tIns="22860" rIns="45720" bIns="22860" anchor="{anchor}"><a:noAutofit/></a:bodyPr>'
        f'<a:lstStyle/>{ps}</p:txBody></p:sp>'
    )


def _rect_xml(shape_id: int, name: str, rect: tuple[int, int, int, int], fill: str) -> str:
    x, y, w, h = rect
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{shape_id}" name="{xml_escape(name)}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:srgbClr val="{fill}"/></a:solidFill><a:ln><a:noFill/></a:ln></p:spPr>'
        f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp>'
    )


def _pic_xml(shape_id: int, name: str, rid: str, rect: tuple[int, int, int, int], descr: str = "") -> str:
    x, y, w, h = rect
    return (
        f'<p:pic><p:nvPicPr><p:cNvPr id="{shape_id}" name="{xml_escape(name)}" descr="{xml_escape(descr)}"/>'
        f'<p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/></p:nvPicPr>'
        f'<p:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
        f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'
    )


def _table_xml(shape_id: int, name: str, rect: tuple[int, int, int, int], rows: list[list[str]], style: dict[str, str], font_size: float = 9.5) -> str:
    x, y, w, h = rect
    clean_rows: list[list[str]] = []
    for row in rows[:10]:
        if not isinstance(row, list):
            continue
        clean_rows.append([normalize_ws("" if c is None else str(c)) for c in row[:6]])
    if not clean_rows:
        return ""
    ncols = max(len(r) for r in clean_rows)
    nrows = len(clean_rows)
    for r in clean_rows:
        while len(r) < ncols:
            r.append("")
    col_w = max(1, int(w / max(1, ncols)))
    row_h = max(int(0.28 * 914400), int(h / max(1, nrows)))
    accent, text_color, font = style.get("accent", "1F4E79"), style.get("text", "1F2937"), style.get("latin_font", "Arial")
    grid = "".join(f'<a:gridCol w="{col_w}"/>' for _ in range(ncols))
    trs = []
    for ri, row in enumerate(clean_rows):
        tcs = []
        for ci, cell in enumerate(row):
            header = ri == 0
            fill = accent if header else ("F2F6FB" if ri % 2 == 0 else "FFFFFF")
            color = "FFFFFF" if header else text_color
            tx = _paragraph_xml(cell, font_size, header, color, font, bullet=False, space_after=0)
            tcs.append(
                f'<a:tc><a:txBody><a:bodyPr/><a:lstStyle/>{tx}</a:txBody>'
                f'<a:tcPr marL="45720" marR="45720" marT="22860" marB="22860" anchor="ctr">'
                f'<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill></a:tcPr></a:tc>'
            )
        trs.append(f'<a:tr h="{row_h}">{"".join(tcs)}</a:tr>')
    return (
        f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{shape_id}" name="{xml_escape(name)}"/>'
        f'<p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr>'
        f'<p:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></p:xfrm>'
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
        f'<a:tbl><a:tblPr firstRow="1" bandRow="1"><a:tableStyleId>{{5C22544A-7EE6-4342-B048-85BDC9FD1C3A}}</a:tableStyleId></a:tblPr>'
        f'<a:tblGrid>{grid}</a:tblGrid>{"".join(trs)}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>'
    )


def _wrap_slide(shapes: list[str]) -> bytes:
    inner = "".join(shapes)
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<p:sld xmlns:a="{NS_A}" xmlns:p="{NS_P}" xmlns:r="{NS_R}"><p:cSld><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        f'{inner}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>'
    )
    return xml.encode("utf-8")


def _fit_font(texts: list[str], width_emu: int, height_emu: int, base: float, minimum: float) -> float:
    width_pt = max(10.0, (width_emu / 12700.0) * 0.9)
    height_pt = max(8.0, (height_emu / 12700.0) * 0.9)
    size = base
    while size > minimum:
        total = 0.0
        for t in texts:
            cjk = cjk_ratio(t)
            avg = size * (0.50 + 0.50 * cjk)
            cpl = max(4, int(width_pt / max(1.0, avg)))
            total += max(1, math.ceil(len(t) / cpl)) * size * 1.22 + 4
        if total * 1.08 <= height_pt:
            break
        size -= 1
    return max(minimum, size)


def _shape_plan_slide(
    plan: dict[str, Any], idx: int, total: int, sw: int, sh: int, style: dict[str, str],
    layout_boxes: dict[str, tuple[int, int, int, int]], image_info: dict[str, Any] | None,
    template_used: bool, spec: dict[str, Any],
) -> tuple[bytes, list[dict[str, Any]]]:
    shapes: list[str] = []
    sid = 2
    warnings: list[str] = []
    hint = plan.get("layout_hint") or plan.get("role") or "content"
    title_text = doc_text = normalize_ws(plan.get("title") or "")
    claim = normalize_ws(plan.get("claim") or "")
    bullets = [normalize_ws(b) for b in (plan.get("bullets") or []) if normalize_ws(b)]
    table_obj = plan.get("table") if isinstance(plan.get("table"), dict) else None
    chart_obj = plan.get("chart") if isinstance(plan.get("chart"), dict) else None
    if chart_obj and not table_obj:
        # No chart part writer in the stdlib fallback: keep the bound data as a
        # native table and state the downgrade explicitly.
        cats = list(chart_obj.get("categories") or [])
        series = [s for s in (chart_obj.get("series") or []) if isinstance(s, dict)]
        if cats and series:
            rows = [["Category"] + [str(s.get("name") or "Series") for s in series]]
            for i, cat in enumerate(cats):
                row = [str(cat)]
                for s in series:
                    raw = s.get("values_raw") if isinstance(s.get("values_raw"), list) else []
                    vals = s.get("values") if isinstance(s.get("values"), list) else []
                    row.append(str(raw[i]) if i < len(raw) else (str(vals[i]) if i < len(vals) else ""))
                rows.append(row)
            table_obj = {
                "rows": rows[:13],
                "caption": normalize_ws(chart_obj.get("caption") or "Source chart data"),
                "locator": chart_obj.get("locator") or "",
                "truncated": bool(chart_obj.get("truncated")),
            }
            warnings.append("chart_downgraded_to_table_in_fallback")
    if table_obj and image_info:
        table_obj = None
    notes = plan.get("notes") or ""
    accent, text_color, muted, font = style["accent"], style["text"], style["muted"], style["latin_font"]

    def add_textbox(name: str, rect: tuple[int, int, int, int], paragraphs: list[dict[str, Any]], anchor: str = "t", fill: str | None = None, ph_type: str | None = None) -> None:
        nonlocal sid
        shapes.append(_textbox_xml(sid, name, rect, paragraphs, anchor=anchor, fill=fill, ph_type=ph_type))
        sid += 1

    if hint == "title" or plan.get("role") == "title":
        if layout_boxes.get("title"):
            tbox = layout_boxes["title"]
        else:
            tbox = (int(0.8 * 914400), int(2.1 * 914400), sw - int(1.6 * 914400), int(1.45 * 914400))
        tsize = _fit_font([title_text], tbox[2], tbox[3], 32, 20)
        add_textbox("Title", tbox, [{"text": title_text, "size": tsize, "bold": True, "color": text_color, "font": font, "bullet": False}], anchor="ctr", ph_type="title")
        subtitle = normalize_ws(plan.get("subtitle") or "")
        if subtitle:
            sbox = layout_boxes.get("subtitle") or (int(0.85 * 914400), tbox[1] + tbox[3] + int(0.15 * 914400), sw - int(1.7 * 914400), int(0.8 * 914400))
            ssize = _fit_font([subtitle], sbox[2], sbox[3], 18, 12)
            add_textbox("Subtitle", sbox, [{"text": subtitle, "size": ssize, "bold": False, "color": muted, "font": font, "bullet": False}], ph_type="subTitle")
        if not template_used:
            shapes.append(_rect_xml(sid, "Accent bar", (0, 0, int(0.24 * 914400), sh), accent))
            sid += 1
    else:
        if layout_boxes.get("title"):
            title_rect = layout_boxes["title"]
        else:
            title_rect = (int(0.7 * 914400), int(0.45 * 914400), sw - int(1.4 * 914400), int(0.9 * 914400))
        tsize = _fit_font([title_text], title_rect[2], title_rect[3], 28, 18)
        add_textbox("Title", title_rect, [{"text": title_text, "size": tsize, "bold": True, "color": text_color, "font": font, "bullet": False}], ph_type="title")
        if not template_used:
            shapes.append(_rect_xml(sid, "Accent rule", (title_rect[0], title_rect[1] + title_rect[3] + int(0.04 * 914400), int(1.15 * 914400), int(0.055 * 914400)), accent))
            sid += 1

        if layout_boxes.get("body"):
            body_rect = layout_boxes["body"]
        else:
            body_rect = (int(0.75 * 914400), int(1.55 * 914400), sw - int(1.5 * 914400), int(5.05 * 914400))
        body_rect = (max(0, body_rect[0]), max(int(0.95 * 914400), body_rect[1]), max(int(2.0 * 914400), body_rect[2]), max(int(1.0 * 914400), body_rect[3]))
        image_rect = None
        table_rect = None
        text_rect = body_rect
        if image_info:
            text_rect = (body_rect[0], body_rect[1], int(body_rect[2] * 0.49), body_rect[3])
            img_left = body_rect[0] + text_rect[2] + int(0.22 * 914400)
            image_rect = (img_left, body_rect[1], max(int(1.8 * 914400), body_rect[0] + body_rect[2] - img_left), max(int(1.2 * 914400), int(body_rect[3] * 0.78)))
        elif table_obj:
            text_rect = (body_rect[0], body_rect[1], int(body_rect[2] * 0.47), body_rect[3])
            table_left = body_rect[0] + text_rect[2] + int(0.22 * 914400)
            table_rect = (table_left, body_rect[1], max(int(2.2 * 914400), body_rect[0] + body_rect[2] - table_left), max(int(1.5 * 914400), int(body_rect[3] * 0.78)))
        paragraphs: list[dict[str, Any]] = []
        if claim:
            csize = _fit_font([claim] + bullets, text_rect[2], text_rect[3], 19, 12)
            paragraphs.append({"text": claim, "size": min(csize, 20), "bold": True, "color": accent, "font": font, "bullet": False, "space_after": 900})
        if bullets:
            bsize = _fit_font([claim] + bullets, text_rect[2], text_rect[3], 16, 11)
            for b in bullets:
                paragraphs.append({"text": b, "size": bsize, "bold": False, "color": text_color, "font": font, "bullet": True, "space_after": 600})
        if not paragraphs:
            paragraphs = [{"text": "", "size": 16, "bold": False, "color": text_color, "font": font, "bullet": False}]
        add_textbox("Body", text_rect, paragraphs, ph_type="body")
        if image_info and image_rect:
            add_textbox("Figure caption", (image_rect[0], image_rect[1] + image_rect[3] + int(0.06 * 914400), image_rect[2], int(0.75 * 914400)),
                        [{"text": image_info["caption"], "size": 9.5, "bold": False, "color": muted, "font": font, "bullet": False}],)
        if table_obj and table_rect:
            rows = table_obj.get("rows") or []
            tfont = max(7.5, min(10.5, 10.5 - 0.4 * max(0, len(rows) - 5)))
            table_xml = _table_xml(sid, "Source table", table_rect, rows, style, font_size=tfont)
            if table_xml:
                shapes.append(table_xml)
                sid += 1
                cap_top = min(table_rect[1] + table_rect[3] + int(0.05 * 914400), sh - int(0.95 * 914400))
                cap_h = max(int(0.28 * 914400), min(int(0.72 * 914400), sh - int(0.66 * 914400) - cap_top))
                cap_parts = [normalize_ws(table_obj.get("caption") or "Source table")]
                loc = normalize_ws(table_obj.get("locator") or "")
                if loc and loc.lower() not in cap_parts[0].lower():
                    cap_parts.append(f"[{loc}]")
                if table_obj.get("truncated"):
                    cap_parts.append("excerpt: first 10 rows")
                add_textbox("Table caption", (table_rect[0], cap_top, table_rect[2], cap_h),
                            [{"text": truncate_text(" ".join(cap_parts), 180)[0], "size": 8.5, "bold": False, "color": muted, "font": font, "bullet": False}])

    # Evidence marker + footer + page number.
    ev = []
    for e in (plan.get("evidence") or [])[:3]:
        item = f"{e.get('source_id') or 'source'} {e.get('locator') or ''}".strip()
        if item and item not in ev:
            ev.append(item)
        if len(ev) >= 2:
            break
    if ev:
        add_textbox("Evidence", (int(0.6 * 914400), sh - int(0.63 * 914400), min(int(9.0 * 914400), sw - int(1.5 * 914400)), int(0.24 * 914400)),
                    [{"text": truncate_text("Evidence: " + " · ".join(ev), 130)[0], "size": 8.5, "bold": False, "color": muted, "font": font, "bullet": False}])
    footer_text = spec.get("footer") or (spec.get("title") or "Academic Presentation")
    if not template_used:
        add_textbox("Footer", (int(0.6 * 914400), sh - int(0.37 * 914400), min(int(7.5 * 914400), sw - int(2.0 * 914400)), int(0.24 * 914400)),
                    [{"text": truncate_text(footer_text, 90)[0], "size": 8.5, "bold": False, "color": muted, "font": font, "bullet": False}])
    add_textbox("Slide number", (sw - int(0.95 * 914400), sh - int(0.37 * 914400), int(0.65 * 914400), int(0.24 * 914400)),
                [{"text": f"{idx}/{total}", "size": 9, "bold": False, "color": muted, "font": font, "bullet": False}])
    return _wrap_slide(shapes), warnings


def _notes_xml(base_notes: str, notes_text: str) -> bytes:
    text = xml_escape(normalize_ws(notes_text or "No speaker notes supplied."))
    return base_notes.replace("Base placeholder notes", text).encode("utf-8")


def _rels_xml(rels: list[tuple[str, str, str]]) -> bytes:
    items = "".join(f'<Relationship Id="{rid}" Type="{typ}" Target="{target}"/>' for rid, typ, target in rels)
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            f'<Relationships xmlns="{NS_REL}">{items}</Relationships>').encode("utf-8")


def _parse_rels(data: bytes) -> list[tuple[str, str, str]]:
    root = _parse(data)
    out = []
    for r in root:
        out.append((r.get("Id", ""), r.get("Type", ""), r.get("Target", "")))
    return out


def _next_rid(rels: list[tuple[str, str, str]]) -> str:
    nums = []
    for rid, _, _ in rels:
        m = re.match(r"rId(\d+)$", rid or "")
        if m:
            nums.append(int(m.group(1)))
    return f"rId{max(nums, default=0) + 1}"


def _add_content_override(parts: dict[str, bytes], part_name: str, content_type: str) -> None:
    root = _parse(parts["[Content_Types].xml"])
    CT_NS = f"{{{NS_CT}}}"
    for el in list(root):
        if el.tag == CT_NS + "Override" and el.get("PartName") == "/" + part_name:
            el.set("ContentType", content_type)
            parts["[Content_Types].xml"] = _xml_bytes(root, NS_CT)
            return
    ET.SubElement(root, CT_NS + "Override", {"PartName": "/" + part_name, "ContentType": content_type})
    parts["[Content_Types].xml"] = _xml_bytes(root, NS_CT)


def _ensure_content_default(parts: dict[str, bytes], ext: str, content_type: str) -> None:
    root = _parse(parts["[Content_Types].xml"])
    CT_NS = f"{{{NS_CT}}}"
    for el in list(root):
        if el.tag == CT_NS + "Default" and (el.get("Extension") or "").lower() == ext.lower():
            return
    default = ET.Element(CT_NS + "Default", {"Extension": ext, "ContentType": content_type})
    root.insert(0, default)
    parts["[Content_Types].xml"] = _xml_bytes(root, NS_CT)


def _ensure_notes_master(parts: dict[str, bytes]) -> tuple[str, str]:
    """Return (notes_master_part, notes_master_rels_part) adding base ones if absent."""
    existing = sorted(n for n in parts if re.fullmatch(r"ppt/notesMasters/notesMaster\d+\.xml", n))
    if existing:
        nm = existing[0]
        return nm, nm.replace("notesMasters/", "notesMasters/_rels/") + ".rels"
    base = _load_base()
    nm = "ppt/notesMasters/notesMaster1.xml"
    theme_part = "ppt/theme/notesTheme1.xml"
    # Use base notes master with a unique notes theme.
    parts[nm] = base["ppt/notesMasters/notesMaster1.xml"]
    parts[theme_part] = base["ppt/theme/theme2.xml"]
    parts[nm.replace("notesMasters/", "notesMasters/_rels/") + ".rels"] = _rels_xml([("rId1", REL_THEME, "../theme/notesTheme1.xml")])
    _add_content_override(parts, nm, CT_NOTES_MASTER)
    _add_content_override(parts, theme_part, CT_THEME)
    # Add presentation relationship to notes master.
    rels = _parse_rels(parts["ppt/_rels/presentation.xml.rels"])
    if not any(t == REL_NOTES_MASTER for _, t, _ in rels):
        rels.append((_next_rid(rels), REL_NOTES_MASTER, "notesMasters/notesMaster1.xml"))
        parts["ppt/_rels/presentation.xml.rels"] = _rels_xml(rels)
    return nm, nm.replace("notesMasters/", "notesMasters/_rels/") + ".rels"


def _clear_existing_slides(parts: dict[str, bytes]) -> None:
    # Remove slide and notes-slide parts and overrides.
    for n in list(parts):
        if n.startswith("ppt/slides/") or n.startswith("ppt/notesSlides/"):
            parts.pop(n, None)
    # Remove overrides for slides/notesSlides.
    root = _parse(parts["[Content_Types].xml"])
    CT_NS = f"{{{NS_CT}}}"
    for el in list(root):
        if el.tag == CT_NS + "Override" and (el.get("PartName") or "").startswith(("/ppt/slides/", "/ppt/notesSlides/")):
            root.remove(el)
    parts["[Content_Types].xml"] = _xml_bytes(root, NS_CT)
    # Presentation sldIdLst empty; remove old slide rels.
    pres = _parse(parts["ppt/presentation.xml"])
    sld_list = pres.find("./p:sldIdLst", NS)
    if sld_list is not None:
        for child in list(sld_list):
            sld_list.remove(child)
    parts["ppt/presentation.xml"] = _xml_bytes(pres)
    rels = _parse_rels(parts["ppt/_rels/presentation.xml.rels"])
    rels = [r for r in rels if r[1] != REL_SLIDE]
    parts["ppt/_rels/presentation.xml.rels"] = _rels_xml(rels)


def _register_slide(parts: dict[str, bytes], slide_no: int, rid: str, notes_no: int) -> None:
    pres = _parse(parts["ppt/presentation.xml"])
    sld_list = pres.find("./p:sldIdLst", NS)
    if sld_list is None:
        sld_list = ET.SubElement(pres, _q(NS_P, "sldIdLst"))
    # Ensure sldIdLst is placed before sldSz if newly created.
    el = ET.SubElement(sld_list, _q(NS_P, "sldId"))
    el.set("id", str(255 + slide_no))
    el.set(_q(NS_R, "id"), rid)
    parts["ppt/presentation.xml"] = _xml_bytes(pres)
    _add_content_override(parts, f"ppt/slides/slide{slide_no}.xml", CT_SLIDE)
    _add_content_override(parts, f"ppt/notesSlides/notesSlide{notes_no}.xml", CT_NOTES_SLIDE)


def _append_presentation_rel(parts: dict[str, bytes], typ: str, target: str) -> str:
    rels = _parse_rels(parts["ppt/_rels/presentation.xml.rels"])
    rid = _next_rid(rels)
    rels.append((rid, typ, target))
    parts["ppt/_rels/presentation.xml.rels"] = _rels_xml(rels)
    return rid


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------

def _build_generation_parts(template_path: str | None, spec: dict[str, Any], plan: dict[str, Any], source_index: dict[str, Any]) -> tuple[dict[str, bytes], dict[str, Any]]:
    warnings: list[str] = []
    template_used = bool(template_path and Path(template_path).exists())
    if template_used:
        parts = _read_pkg(template_path)
        before_hashes = _part_map(template_path)
        _clear_existing_slides(parts)
    else:
        parts = _load_base()
        before_hashes = {}
        _clear_existing_slides(parts)
        warnings.append("fallback_pptx_without_python_pptx")
        warnings.append("template_missing_using_bare_16x9_deck" if spec.get("template_requested") else "bare_16x9_deck_used")
    sw, sh = _slide_size(parts)
    style = _theme_style(parts)
    notes_master, _ = _ensure_notes_master(parts)
    base = _load_base()
    base_notes = base["ppt/notesSlides/notesSlide1.xml"].decode("utf-8")
    layout_usage: dict[str, int] = {}
    target = spec.get("slide_count")
    exact = bool(spec.get("slide_count_exact"))
    slides = list(plan.get("slides") or [])
    if target and len(slides) > target:
        slides = slides[:target]
        warnings.append(f"plan_slide_count_trimmed:{len(plan.get('slides') or [])}->{target}")
    elif target and len(slides) < target and exact:
        docs = source_index.get("documents", [])
        k = 0
        while len(slides) < target:
            k += 1
            slides.append({
                "id": f"S{len(slides) + 1}", "role": "evidence", "title": f"Appendix: source locator index {k}",
                "claim": "", "bullets": [f"{d['name']} — see source_index.json" for d in docs] or ["No source index available."],
                "evidence": [], "figure": None, "evidence_optional": True,
                "notes": "Appendix slide generated to satisfy the exact requested slide count; lists real source files only.",
                "layout_hint": "content",
            })
        warnings.append(f"plan_slide_count_padded:{len(plan.get('slides') or [])}->{target}")

    slide_infos = []
    media_no = 1
    for idx, sp in enumerate(slides, start=1):
        hint = sp.get("layout_hint") or sp.get("role") or "content"
        profile = _choose_layout(parts, hint)
        layout_path = profile.get("path")
        layout_usage[profile.get("name", "none")] = layout_usage.get(profile.get("name", "none"), 0) + 1
        boxes = _layout_boxes(parts, layout_path, sw, sh)
        image_info = None
        fig = sp.get("figure") or None
        if fig and fig.get("path") and is_path_within_roots(fig["path"], allowed_media_roots(spec, spec.get("_work_dir"))) and Path(fig["path"]).exists():
            fig_path = Path(fig["path"])
            ext = fig_path.suffix.lower().lstrip(".") or "png"
            if ext == "jpg":
                ext = "jpeg"
            media_name = f"ppt/media/image{media_no}.{ext}"
            media_no += 1
            parts[media_name] = fig_path.read_bytes()
            _ensure_content_default(parts, ext, f"image/{'jpeg' if ext in ('jpg', 'jpeg') else ext}")
            image_info = {"media_part": media_name, "caption": normalize_ws(fig.get("caption") or "Source figure"), "size": _image_size(fig_path)}
        slide_xml, swarn = _shape_plan_slide(sp, idx, len(slides), sw, sh, style, boxes, image_info, template_used, spec)
        warnings.extend(swarn)
        notes_xml = _notes_xml(base_notes, sp.get("notes") or "")
        parts[f"ppt/slides/slide{idx}.xml"] = slide_xml
        parts[f"ppt/notesSlides/notesSlide{idx}.xml"] = notes_xml
        # Build rels.
        layout_target = "../slideLayouts/" + Path(layout_path).name if layout_path else "../slideLayouts/slideLayout7.xml"
        slide_rels = [("rId1", REL_LAYOUT, layout_target), ("rId2", REL_NOTES_SLIDE, f"../notesSlides/notesSlide{idx}.xml")]
        pic_xml_insert = ""
        if image_info:
            # Add media relationship and picture XML before closing spTree.
            rid = _next_rid(slide_rels)
            slide_rels.append((rid, REL_IMAGE, "../media/" + Path(image_info["media_part"]).name))
            # Determine picture rect using the same body split as _shape_plan_slide.
            body = boxes.get("body") or (int(0.75 * 914400), int(1.55 * 914400), sw - int(1.5 * 914400), int(5.05 * 914400))
            body = (max(0, body[0]), max(int(0.95 * 914400), body[1]), max(int(2.0 * 914400), body[2]), max(int(1.0 * 914400), body[3]))
            text_w = int(body[2] * 0.49)
            img_left = body[0] + text_w + int(0.22 * 914400)
            box = (img_left, body[1], max(int(1.8 * 914400), body[0] + body[2] - img_left), max(int(1.2 * 914400), int(body[3] * 0.78)))
            if image_info.get("size"):
                box = _fit_rect(image_info["size"][0], image_info["size"][1], box)
            pic = _pic_xml(900, "Source figure", rid, box, image_info["caption"][:100])
            # Insert before evidence/caption? Appending after spTree shapes is fine.
            s = slide_xml.decode("utf-8")
            s = s.replace("</p:spTree>", pic + "</p:spTree>")
            parts[f"ppt/slides/slide{idx}.xml"] = s.encode("utf-8")
        parts[f"ppt/slides/_rels/slide{idx}.xml.rels"] = _rels_xml(slide_rels)
        parts[f"ppt/notesSlides/_rels/notesSlide{idx}.xml.rels"] = _rels_xml([
            ("rId1", REL_NOTES_MASTER, "../notesMasters/" + Path(notes_master).name),
            ("rId2", REL_SLIDE, f"../slides/slide{idx}.xml"),
        ])
        rid = _append_presentation_rel(parts, REL_SLIDE, f"slides/slide{idx}.xml")
        _register_slide(parts, idx, rid, idx)
        slide_infos.append({"index": idx, "role": sp.get("role"), "layout": profile.get("name"), "warnings": swarn, "figure_inserted": bool(image_info)})
    after_hashes = {}
    template_diff = {"changed": [], "added": [], "removed": [], "added_master_or_layout_parts": [], "added_theme_or_notes_parts": [], "unchanged": True, "not_applicable": True}
    if template_used:
        # Compare template parts before/after by reading the saved package later; use in-memory hashes.
        after_hashes = {n: sha256_bytes(parts[n]) for n in before_hashes if n in parts}
        template_diff = _diff_hashes(before_hashes, after_hashes)
    return parts, {
        "mode": "generate", "template_path": template_path if template_used else None, "template_used": template_used,
        "template_integrity": template_diff, "template_master_unchanged": bool(template_diff.get("unchanged", True)) if template_used else None,
        "slide_count": len(slides), "slides": slide_infos, "layout_usage": layout_usage, "warnings": warnings,
        "plan_slide_count": len(slides), "fallback_used": True,
    }


def build_generate_fallback(spec: dict[str, Any], plan: dict[str, Any], source_index: dict[str, Any], out_path: str | os.PathLike[str], work_dir: str | os.PathLike[str]) -> dict[str, Any]:
    spec = dict(spec)
    spec["_work_dir"] = str(work_dir)
    parts, info = _build_generation_parts(spec.get("template_path"), spec, plan, source_index)
    _write_pkg(out_path, parts)
    info["output_path"] = str(out_path)
    # Recompute template integrity against the actual saved file.
    if info.get("template_used") and spec.get("template_path"):
        td = _diff_hashes(_part_map(spec["template_path"]), _part_map(out_path))
        info["template_integrity"] = td
        info["template_master_unchanged"] = bool(td.get("unchanged"))
    return info


# ---------------------------------------------------------------------------
# XML snapshot / structural checks
# ---------------------------------------------------------------------------

def _slide_parts_ordered(parts: dict[str, bytes]) -> list[tuple[int, str, str]]:
    pres = _parse(parts["ppt/presentation.xml"])
    rels = {rid: target for rid, _, target in _parse_rels(parts["ppt/_rels/presentation.xml.rels"])}
    out = []
    lst = pres.find("./p:sldIdLst", NS)
    if lst is None:
        return out
    for i, el in enumerate(lst, start=1):
        rid = el.get(_q(NS_R, "id"))
        target = rels.get(rid or "", "")
        path = "ppt/" + target.lstrip("/")
        if path in parts:
            out.append((i, rid or "", path))
    return out


def _slide_rels(parts: dict[str, bytes], slide_path: str) -> list[tuple[str, str, str]]:
    rel_path = slide_path.replace("slides/", "slides/_rels/") + ".rels"
    if rel_path not in parts:
        return []
    return _parse_rels(parts[rel_path])


def _slide_texts(slide_bytes: bytes) -> tuple[str, str]:
    root = _parse(slide_bytes)
    title = ""
    texts: list[str] = []
    for sp in root.findall(".//p:sp", NS):
        ts = [t.text or "" for t in sp.findall(".//a:t", NS)]
        text = normalize_ws("".join(ts))
        if text:
            texts.append(text)
        if not title:
            ph = sp.find("./p:nvSpPr/p:nvPr/p:ph", NS)
            if ph is not None and (ph.get("type") in ("title", "ctrTitle")):
                title = text
    return title, "\n".join(texts)


def snapshot_deck_xml(path: str | os.PathLike[str]) -> dict[str, Any]:
    parts = _read_pkg(path)
    slides = []
    for idx, rid, slide_path in _slide_parts_ordered(parts):
        data = parts[slide_path]
        title, text = _slide_texts(data)
        notes = ""
        image_hashes = []
        for _, typ, target in _slide_rels(parts, slide_path):
            if typ == REL_NOTES_SLIDE:
                npath = str((Path(slide_path).parent / target).resolve()).replace("\\", "/")
                # Normalize without resolving beyond package root.
                npath = os.path.normpath(os.path.join(str(Path(slide_path).parent), target)).replace("\\", "/")
                if npath in parts:
                    nroot = _parse(parts[npath])
                    for sp in nroot.findall(".//p:sp", NS):
                        ph = sp.find("./p:nvSpPr/p:nvPr/p:ph", NS)
                        if ph is not None and ph.get("type") == "body":
                            notes = normalize_ws("".join(t.text or "" for t in sp.findall(".//a:t", NS)))
                            break
            elif typ == REL_IMAGE:
                ipath = os.path.normpath(os.path.join(str(Path(slide_path).parent), target)).replace("\\", "/")
                if ipath in parts:
                    image_hashes.append(sha256_bytes(parts[ipath]))
        j = text
        sig = sha256_text("\n".join([title, j, notes, ",".join(image_hashes)]))
        slides.append({
            "index": idx, "layout": "", "title": title, "text": j, "notes": notes, "texts": [j] if j else [],
            "images": image_hashes, "image_count": len(image_hashes), "shape_count": 0,
            "char_count": len(j), "xml_hash": sha256_bytes(data), "signature": sig,
        })
    return {"slides": slides, "slide_count": len(slides)}


def diff_snapshots_xml(before: dict[str, Any], after: dict[str, Any], op_results: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    before_slides = before.get("slides", [])
    after_slides = after.get("slides", [])
    used_before: set[int] = set()
    matches: list[tuple[int | None, str]] = [(None, "added") for _ in after_slides]

    # Pass 1: identical XML parts.
    for ai, a in enumerate(after_slides):
        for bi, b in enumerate(before_slides, start=1):
            if bi not in used_before and a["xml_hash"] == b["xml_hash"]:
                matches[ai] = (bi, "unchanged" if bi == ai + 1 else "moved")
                used_before.add(bi)
                break
    # Pass 2: identical content signature (text/notes/images).
    for ai, a in enumerate(after_slides):
        if matches[ai][0] is not None:
            continue
        for bi, b in enumerate(before_slides, start=1):
            if bi not in used_before and a["signature"] == b["signature"]:
                matches[ai] = (bi, "unchanged" if bi == ai + 1 else "moved")
                used_before.add(bi)
                break
    # Pass 3: same non-empty title.
    for ai, a in enumerate(after_slides):
        if matches[ai][0] is not None:
            continue
        for bi, b in enumerate(before_slides, start=1):
            if bi not in used_before and a["title"] and a["title"].lower() == b["title"].lower():
                matches[ai] = (bi, "modified")
                used_before.add(bi)
                break
    # Pass 4: same position after a title-only or body-only edit.
    for ai, a in enumerate(after_slides):
        if matches[ai][0] is not None:
            continue
        bi = ai + 1
        if bi <= len(before_slides) and bi not in used_before:
            matches[ai] = (bi, "modified")
            used_before.add(bi)

    per = []
    for ai, a in enumerate(after_slides, start=1):
        match_idx, status = matches[ai - 1]
        if match_idx is not None:
            b = before_slides[match_idx - 1]
            if status == "unchanged" and a["signature"] != b["signature"]:
                status = "modified"
            fields = []
            for fld in ("title", "text", "notes", "images"):
                if a.get(fld) != b.get(fld):
                    fields.append(fld)
            per.append({
                "slide": ai, "matched_before_slide": match_idx, "status": status, "changed_fields": fields,
                "before": {"title": b.get("title"), "text": b.get("text"), "notes": b.get("notes"), "image_count": b.get("image_count")},
                "after": {"title": a.get("title"), "text": a.get("text"), "notes": a.get("notes"), "image_count": a.get("image_count")},
            })
        else:
            per.append({
                "slide": ai, "matched_before_slide": None, "status": "added", "changed_fields": ["new_slide"], "before": None,
                "after": {"title": a.get("title"), "text": a.get("text"), "notes": a.get("notes"), "image_count": a.get("image_count")},
            })
    removed = [bi for bi in range(1, len(before_slides) + 1) if bi not in used_before]
    return {
        "before_slide_count": len(before_slides), "after_slide_count": len(after_slides), "per_slide": per,
        "removed_slides": removed, "ops": op_results or [],
        "summary": {
            "unchanged": sum(1 for x in per if x["status"] == "unchanged"),
            "modified": sum(1 for x in per if x["status"] == "modified"),
            "moved": sum(1 for x in per if x["status"] == "moved"),
            "added": sum(1 for x in per if x["status"] == "added"),
            "removed": len(removed),
        },
    }


def structural_checks_xml(path: str | os.PathLike[str], spec: dict[str, Any], build_info: dict[str, Any], workorder: dict[str, Any]) -> dict[str, Any]:
    snap = snapshot_deck_xml(path)
    issues = []
    slides = snap["slides"]
    n = len(slides)
    target = spec.get("slide_count")
    if spec.get("mode") == "generate" and spec.get("slide_count_exact") and target and n != int(target):
        issues.append({"type": "slide_count_mismatch", "expected": int(target), "actual": n, "severity": "error"})
    reports = []
    for s in slides:
        sl_issues = []
        if not s.get("title"):
            sl_issues.append("missing_title")
        if not s.get("notes"):
            sl_issues.append("missing_speaker_notes")
            issues.append({"type": "missing_speaker_notes", "slide": s["index"], "severity": "warning"})
        if re.search(r"(click to add|单击此处添加|lorem ipsum|\bTODO\b|\bTBD\b)", s.get("text", ""), re.I):
            sl_issues.append("unresolved_placeholder_text")
        reports.append({
            "slide": s["index"], "title": s.get("title"), "char_count": s.get("char_count"),
            "notes_chars": len(s.get("notes") or ""), "shape_count": 0, "issues": sl_issues,
        })
    if build_info.get("template_master_unchanged") is False:
        issues.append({"type": "template_master_or_layout_changed", "detail": build_info.get("template_integrity"), "severity": "error"})
    return {
        "slide_count": n, "slide_count_target": target, "slide_count_exact": bool(spec.get("slide_count_exact")),
        "slides": reports, "template_master_unchanged": build_info.get("template_master_unchanged"),
        "template_integrity": build_info.get("template_integrity"), "issue_count": len(issues), "issues": issues,
        "passed": not any(i.get("severity") == "error" for i in issues),
        "check_mode": "standard_library_xml_fallback",
    }


# ---------------------------------------------------------------------------
# Edit operations
# ---------------------------------------------------------------------------

def _set_sp_text(sp: ET.Element, text: str) -> None:
    tx = sp.find("./p:txBody", NS)
    if tx is None:
        return
    paragraphs = tx.findall("./a:p", NS)
    first_p = paragraphs[0] if paragraphs else ET.SubElement(tx, _q(NS_A, "p"))
    # Capture first paragraph properties and first run properties.
    ppr = first_p.find("./a:pPr", NS)
    first_r = first_p.find("./a:r", NS)
    rpr = first_r.find("./a:rPr", NS) if first_r is not None else None
    ppr_copy = copy.deepcopy(ppr) if ppr is not None else None
    rpr_copy = copy.deepcopy(rpr) if rpr is not None else ET.Element(_q(NS_A, "rPr"))
    for p in paragraphs[1:]:
        tx.remove(p)
    for ch in list(first_p):
        first_p.remove(ch)
    if ppr_copy is not None:
        first_p.append(ppr_copy)
    elif len(text) > 0:
        ppr_new = ET.SubElement(first_p, _q(NS_A, "pPr"))
        ppr_new.set("algn", "l")
    r = ET.SubElement(first_p, _q(NS_A, "r"))
    r.append(rpr_copy)
    t = ET.SubElement(r, _q(NS_A, "t"))
    t.text = text
    if text.startswith(" ") or text.endswith(" "):
        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")


def _find_title_sp(slide_root: ET.Element) -> ET.Element | None:
    for sp in slide_root.findall(".//p:sp", NS):
        ph = sp.find("./p:nvSpPr/p:nvPr/p:ph", NS)
        if ph is not None and ph.get("type") in ("title", "ctrTitle"):
            return sp
    for sp in slide_root.findall(".//p:sp", NS):
        nv = sp.find("./p:nvSpPr/p:cNvSpPr", NS)
        if nv is not None and nv.get("txBox") == "1":
            return sp
    return None


def _find_body_sp(slide_root: ET.Element) -> ET.Element | None:
    for sp in slide_root.findall(".//p:sp", NS):
        ph = sp.find("./p:nvSpPr/p:nvPr/p:ph", NS)
        if ph is not None and (ph.get("type") in ("body", "obj", "content") or ph.get("type") is None) and ph.get("type") not in ("title", "ctrTitle"):
            return sp
    for sp in slide_root.findall(".//p:sp", NS):
        ph = sp.find("./p:nvSpPr/p:nvPr/p:ph", NS)
        if ph is None and sp.find("./p:txBody", NS) is not None:
            return sp
    return None


def _replace_text_paragraphs(root: ET.Element, find: str, replace: str, case_insensitive: bool = False) -> int:
    count = 0
    pat = re.compile(re.escape(find), re.I) if case_insensitive else None
    for p in root.findall(".//a:p", NS):
        ts = p.findall(".//a:t", NS)
        if not ts:
            continue
        joined = "".join(t.text or "" for t in ts)
        if case_insensitive:
            if not pat.search(joined):
                continue
            new = pat.sub(replace, joined)
        else:
            if find not in joined:
                continue
            new = joined.replace(find, replace)
        ts[0].text = new
        for t in ts[1:]:
            t.text = ""
        count += 1
    return count


def _append_bullet_paragraphs(sp: ET.Element, bullets: list[str]) -> None:
    tx = sp.find("./p:txBody", NS)
    if tx is None:
        tx = ET.SubElement(sp, _q(NS_P, "txBody"))
        ET.SubElement(tx, _q(NS_A, "bodyPr"))
        ET.SubElement(tx, _q(NS_A, "lstStyle"))
    for b in bullets:
        p = ET.SubElement(tx, _q(NS_A, "p"))
        ppr = ET.SubElement(p, _q(NS_A, "pPr"))
        ppr.set("marL", "228600")
        ppr.set("indent", "-228600")
        ET.SubElement(ppr, _q(NS_A, "buChar"), {"char": "•"})
        r = ET.SubElement(p, _q(NS_A, "r"))
        rpr = ET.SubElement(r, _q(NS_A, "rPr"))
        rpr.set("lang", "en-US")
        rpr.set("sz", "1600")
        t = ET.SubElement(r, _q(NS_A, "t"))
        t.text = normalize_ws(b)


def _set_bullets_sp(sp: ET.Element, bullets: list[str], append: bool = False) -> None:
    if append:
        _append_bullet_paragraphs(sp, bullets)
        return
    tx = sp.find("./p:txBody", NS)
    if tx is None:
        _append_bullet_paragraphs(sp, bullets)
        return
    for p in list(tx.findall("./a:p", NS)):
        tx.remove(p)
    _append_bullet_paragraphs(sp, bullets)


def _notes_part_for_slide(parts: dict[str, bytes], slide_path: str) -> str | None:
    for _, typ, target in _slide_rels(parts, slide_path):
        if typ == REL_NOTES_SLIDE:
            npath = os.path.normpath(os.path.join(str(Path(slide_path).parent), target)).replace("\\", "/")
            if npath in parts:
                return npath
    return None


def _set_notes_in_part(parts: dict[str, bytes], notes_path: str, text: str, append: bool = False) -> None:
    root = _parse(parts[notes_path])
    body_sp = None
    for sp in root.findall(".//p:sp", NS):
        ph = sp.find("./p:nvSpPr/p:nvPr/p:ph", NS)
        if ph is not None and ph.get("type") == "body":
            body_sp = sp
            break
    if body_sp is None:
        return
    if append:
        old_root = _parse(parts[notes_path])
        old = ""
        for sp in old_root.findall(".//p:sp", NS):
            ph = sp.find("./p:nvSpPr/p:nvPr/p:ph", NS)
            if ph is not None and ph.get("type") == "body":
                old = normalize_ws("".join(t.text or "" for t in sp.findall(".//a:t", NS)))
                break
        text = (old.rstrip() + "\n\n" + text.strip()) if old.strip() else text.strip()
    _set_sp_text(body_sp, normalize_ws(text))
    parts[notes_path] = _xml_bytes(root)


def _create_notes_for_slide(parts: dict[str, bytes], slide_path: str, slide_no: int, notes_text: str) -> str:
    existing = sorted(n for n in parts if re.fullmatch(r"ppt/notesSlides/notesSlide\d+\.xml", n))
    used = [int(m.group(1)) for n in existing if (m := re.search(r"notesSlide(\d+)\.xml$", n))]
    notes_no = max(used, default=0) + 1
    base = _load_base()
    base_notes = base["ppt/notesSlides/notesSlide1.xml"].decode("utf-8")
    notes_path = f"ppt/notesSlides/notesSlide{notes_no}.xml"
    parts[notes_path] = _notes_xml(base_notes, notes_text)
    notes_master, _ = _ensure_notes_master(parts)
    parts[f"ppt/notesSlides/_rels/notesSlide{notes_no}.xml.rels"] = _rels_xml([
        ("rId1", REL_NOTES_MASTER, "../notesMasters/" + Path(notes_master).name),
        ("rId2", REL_SLIDE, f"../slides/{Path(slide_path).name}"),
    ])
    _add_content_override(parts, notes_path, CT_NOTES_SLIDE)
    # Add rel to slide.
    rels = _slide_rels(parts, slide_path)
    rid = _next_rid(rels)
    rels.append((rid, REL_NOTES_SLIDE, f"../notesSlides/notesSlide{notes_no}.xml"))
    parts[slide_path.replace("slides/", "slides/_rels/") + ".rels"] = _rels_xml(rels)
    return notes_path


def _new_slide_from_plan(parts: dict[str, bytes], plan: dict[str, Any], slide_no: int, total: int, spec: dict[str, Any], template_used: bool) -> str:
    sw, sh = _slide_size(parts)
    style = _theme_style(parts)
    hint = plan.get("layout_hint") or plan.get("role") or "content"
    profile = _choose_layout(parts, hint)
    boxes = _layout_boxes(parts, profile.get("path"), sw, sh)
    image_info = None
    fig_obj = plan.get("figure") if isinstance(plan.get("figure"), dict) else None
    fp = Path(fig_obj.get("path") or "") if fig_obj else None
    if fig_obj and fp is not None and not is_path_within_roots(str(fp), allowed_media_roots(spec, spec.get("_work_dir"))):
        fp = None
    if fig_obj and fig_obj.get("path") and fp is not None and fp.is_file():
        ext = fp.suffix.lower().lstrip(".") or "png"
        if ext == "jpg":
            ext = "jpeg"
        media = f"ppt/media/image{max([0] + [int(m.group(1)) for n in parts if (m := re.search(r'image(\d+)\.', n))]) + 1}.{ext}"
        parts[media] = fp.read_bytes()
        _ensure_content_default(parts, ext, f"image/{'jpeg' if ext in ('jpg', 'jpeg') else ext}")
        image_info = {"media_part": media, "caption": normalize_ws(plan["figure"].get("caption") or "Source figure"), "size": _image_size(fp)}
    slide_xml, _ = _shape_plan_slide(plan, slide_no, total, sw, sh, style, boxes, image_info, template_used, spec)
    slide_path = f"ppt/slides/slide{slide_no}.xml"
    parts[slide_path] = slide_xml
    note_path = _create_notes_for_slide(parts, slide_path, slide_no, plan.get("notes") or "No speaker notes supplied.")
    layout_target = "../slideLayouts/" + Path(profile["path"]).name if profile.get("path") else "../slideLayouts/slideLayout7.xml"
    slide_rels = [("rId1", REL_LAYOUT, layout_target), ("rId2", REL_NOTES_SLIDE, f"../notesSlides/{Path(note_path).name}")]
    if image_info:
        rid = _next_rid(slide_rels)
        slide_rels.append((rid, REL_IMAGE, "../media/" + Path(image_info["media_part"]).name))
        # Insert picture into slide XML.
        body = boxes.get("body") or (int(0.75 * 914400), int(1.55 * 914400), sw - int(1.5 * 914400), int(5.05 * 914400))
        body = (max(0, body[0]), max(int(0.95 * 914400), body[1]), max(int(2.0 * 914400), body[2]), max(int(1.0 * 914400), body[3]))
        text_w = int(body[2] * 0.49)
        img_left = body[0] + text_w + int(0.22 * 914400)
        box = (img_left, body[1], max(int(1.8 * 914400), body[0] + body[2] - img_left), max(int(1.2 * 914400), int(body[3] * 0.78)))
        if image_info.get("size"):
            box = _fit_rect(image_info["size"][0], image_info["size"][1], box)
        pic = _pic_xml(900, "Source figure", rid, box, image_info["caption"][:100])
        s = parts[slide_path].decode("utf-8").replace("</p:spTree>", pic + "</p:spTree>")
        parts[slide_path] = s.encode("utf-8")
    parts[slide_path.replace("slides/", "slides/_rels/") + ".rels"] = _rels_xml(slide_rels)
    _add_content_override(parts, slide_path, CT_SLIDE)
    rid = _append_presentation_rel(parts, REL_SLIDE, f"slides/slide{slide_no}.xml")
    # Register at end first, then caller can reorder.
    pres = _parse(parts["ppt/presentation.xml"])
    lst = pres.find("./p:sldIdLst", NS)
    if lst is None:
        lst = ET.SubElement(pres, _q(NS_P, "sldIdLst"))
    el = ET.SubElement(lst, _q(NS_P, "sldId"))
    el.set("id", str(256 + slide_no))
    el.set(_q(NS_R, "id"), rid)
    parts["ppt/presentation.xml"] = _xml_bytes(pres)
    return slide_path


def _move_sld_id(parts: dict[str, bytes], from_idx: int, to_idx: int) -> bool:
    pres = _parse(parts["ppt/presentation.xml"])
    lst = pres.find("./p:sldIdLst", NS)
    if lst is None:
        return False
    items = list(lst)
    if not (1 <= from_idx <= len(items) and 1 <= to_idx <= len(items)):
        return False
    el = items[from_idx - 1]
    lst.remove(el)
    cur = list(lst)
    pos = max(0, min(len(cur), to_idx - 1))
    lst.insert(pos, el)
    parts["ppt/presentation.xml"] = _xml_bytes(pres)
    return True


def _delete_slide_fallback(parts: dict[str, bytes], idx: int) -> bool:
    pres = _parse(parts["ppt/presentation.xml"])
    lst = pres.find("./p:sldIdLst", NS)
    if lst is None:
        return False
    items = list(lst)
    if not (1 <= idx <= len(items)):
        return False
    el = items[idx - 1]
    rid = el.get(_q(NS_R, "id"))
    lst.remove(el)
    parts["ppt/presentation.xml"] = _xml_bytes(pres)
    # Remove presentation rel.
    prels = _parse_rels(parts["ppt/_rels/presentation.xml.rels"])
    target = ""
    new_prels = []
    for r_id, typ, tgt in prels:
        if r_id == rid:
            target = tgt
        else:
            new_prels.append((r_id, typ, tgt))
    parts["ppt/_rels/presentation.xml.rels"] = _rels_xml(new_prels)
    if target:
        spath = "ppt/" + target.lstrip("/")
        npath = _notes_part_for_slide(parts, spath)
        parts.pop(spath, None)
        parts.pop(spath.replace("slides/", "slides/_rels/") + ".rels", None)
        if npath:
            parts.pop(npath, None)
            parts.pop(npath.replace("notesSlides/", "notesSlides/_rels/") + ".rels", None)
    return True


def _highest_slide_no(parts: dict[str, bytes]) -> int:
    return max([0] + [int(m.group(1)) for n in parts if (m := re.fullmatch(r"ppt/slides/slide(\d+)\.xml", n))])


def _duplicate_slide_fallback(parts: dict[str, bytes], idx: int, to: int | None, spec: dict[str, Any]) -> tuple[bool, str]:
    ordered = _slide_parts_ordered(parts)
    if not (1 <= idx <= len(ordered)):
        return False, "slide_not_found"
    src_path = ordered[idx - 1][2]
    old_str = parts[src_path].decode("utf-8")
    new_no = _highest_slide_no(parts) + 1
    new_path = f"ppt/slides/slide{new_no}.xml"
    parts[new_path] = old_str.encode("utf-8")
    # Copy rels, creating a new notes slide and keeping image targets.
    src_rels = _slide_rels(parts, src_path)
    notes_path = _notes_part_for_slide(parts, src_path)
    new_rels = []
    new_notes_path = None
    for rid, typ, target in src_rels:
        if typ == REL_NOTES_SLIDE and notes_path and notes_path in parts:
            # New notes number.
            existing = [int(m.group(1)) for n in parts if (m := re.fullmatch(r"ppt/notesSlides/notesSlide(\d+)\.xml", n))]
            nno = max(existing, default=0) + 1
            new_notes_path = f"ppt/notesSlides/notesSlide{nno}.xml"
            parts[new_notes_path] = parts[notes_path]
            parts[new_notes_path.replace("notesSlides/", "notesSlides/_rels/") + ".rels"] = _rels_xml([
                ("rId1", REL_NOTES_MASTER, "../notesMasters/" + Path(_ensure_notes_master(parts)[0]).name),
                ("rId2", REL_SLIDE, f"../slides/slide{new_no}.xml"),
            ])
            _add_content_override(parts, new_notes_path, CT_NOTES_SLIDE)
            new_rels.append((rid, typ, f"../notesSlides/notesSlide{nno}.xml"))
        else:
            new_rels.append((rid, typ, target))
    parts[new_path.replace("slides/", "slides/_rels/") + ".rels"] = _rels_xml(new_rels)
    _add_content_override(parts, new_path, CT_SLIDE)
    rid = _append_presentation_rel(parts, REL_SLIDE, f"slides/slide{new_no}.xml")
    pres = _parse(parts["ppt/presentation.xml"])
    lst = pres.find("./p:sldIdLst", NS)
    if lst is None:
        lst = ET.SubElement(pres, _q(NS_P, "sldIdLst"))
    el = ET.SubElement(lst, _q(NS_P, "sldId"))
    el.set("id", str(256 + new_no))
    el.set(_q(NS_R, "id"), rid)
    parts["ppt/presentation.xml"] = _xml_bytes(pres)
    new_idx = len(ordered) + 1
    target = to if isinstance(to, int) and 1 <= to <= new_idx else idx + 1
    if target != new_idx:
        _move_sld_id(parts, new_idx, target)
    return True, "duplicated_at_xml_part_level"


def _replace_image_fallback(parts: dict[str, bytes], slide_path: str, image_path: str) -> tuple[bool, str]:
    fp = Path(image_path)
    if not fp.exists():
        return False, "image_path_missing"
    ext = fp.suffix.lower().lstrip(".") or "png"
    if ext == "jpg":
        ext = "jpeg"
    media_no = max([0] + [int(m.group(1)) for n in parts if (m := re.search(r"image(\d+)\.", n))]) + 1
    media = f"ppt/media/image{media_no}.{ext}"
    parts[media] = fp.read_bytes()
    _ensure_content_default(parts, ext, f"image/{'jpeg' if ext in ('jpg', 'jpeg') else ext}")
    root = _parse(parts[slide_path])
    pic = root.find(".//p:pic", NS)
    if pic is None:
        return False, "no_picture_on_slide"
    rels = _slide_rels(parts, slide_path)
    rid = _next_rid(rels)
    rels.append((rid, REL_IMAGE, "../media/" + Path(media).name))
    parts[slide_path.replace("slides/", "slides/_rels/") + ".rels"] = _rels_xml(rels)
    blip = pic.find(".//a:blip", NS)
    if blip is None:
        return False, "blip_not_found"
    blip.set(_q(NS_R, "embed"), rid)
    # Aspect-fit to existing frame if dimensions are readable.
    size = _image_size(fp)
    xfrm = pic.find("./p:spPr/a:xfrm", NS)
    if size and xfrm is not None:
        off, ext_el = xfrm.find("./a:off", NS), xfrm.find("./a:ext", NS)
        if off is not None and ext_el is not None:
            box = (int(off.get("x", "0")), int(off.get("y", "0")), int(ext_el.get("cx", "0")), int(ext_el.get("cy", "0")))
            fit = _fit_rect(size[0], size[1], box)
            off.set("x", str(fit[0])); off.set("y", str(fit[1]))
            ext_el.set("cx", str(fit[2])); ext_el.set("cy", str(fit[3]))
    parts[slide_path] = _xml_bytes(root)
    return True, "image_replaced_at_xml_level"


def _first_para_is_claim(paras: list[ET.Element]) -> bool:
    if len(paras) <= 1:
        return False
    first = paras[0]
    for rpr in first.findall(".//a:rPr", NS):
        if rpr.get("b") in ("1", "true"):
            return True
    return False


def _set_claim_sp(sp: ET.Element, text: str) -> bool:
    tx = sp.find("./p:txBody", NS)
    if tx is None:
        return False
    paras = tx.findall("./a:p", NS)
    if not paras:
        return False
    first = paras[0]
    ts = first.findall(".//a:t", NS)
    if ts:
        ts[0].text = text
        for t in ts[1:]:
            t.text = ""
    else:
        r = ET.SubElement(first, _q(NS_A, "r"))
        t = ET.SubElement(r, _q(NS_A, "t"))
        t.text = text
    return True


def _delete_bullet_sp(sp: ET.Element, index: int | None = None, text: str | None = None) -> tuple[bool, str, int]:
    tx = sp.find("./p:txBody", NS)
    if tx is None:
        return False, "body_not_found", 0
    paras = tx.findall("./a:p", NS)
    if len(paras) <= 1:
        return False, "no_bullets_to_delete", 0
    offset = 1 if _first_para_is_claim(paras) else 0
    target = None
    if index is not None:
        pos = offset + index - 1
        if 0 <= pos < len(paras):
            target = paras[pos]
    elif text:
        nt = normalize_match(text)
        for p in paras[offset:]:
            pt = "".join(t.text or "" for t in p.findall(".//a:t", NS))
            if nt and nt in normalize_match(pt):
                target = p
                break
    if target is None:
        return False, "bullet_not_found", 0
    tx.remove(target)
    return True, "bullet_deleted", len(tx.findall("./a:p", NS)) - offset


def _compress_sp(sp: ET.Element, max_bullets: int = 2, max_chars: int | None = None) -> tuple[int, bool, int]:
    tx = sp.find("./p:txBody", NS)
    if tx is None:
        return 0, False, 0
    paras = tx.findall("./a:p", NS)
    if not paras:
        return 0, False, 0
    offset = 1 if _first_para_is_claim(paras) else 0
    removed = 0
    for p in paras[offset + max(0, max_bullets):]:
        pt = "".join(t.text or "" for t in p.findall(".//a:t", NS))
        if pt.strip():
            removed += 1
        tx.remove(p)
    truncated = False
    if max_chars and offset == 1:
        first = tx.findall("./a:p", NS)[0]
        full = "".join(t.text or "" for t in first.findall(".//a:t", NS))
        if len(full) > max_chars:
            new, _ = truncate_text(full, max_chars)
            _set_claim_sp(sp, new)
            truncated = True
    remaining = len([p for p in tx.findall("./a:p", NS)[offset:] if "".join(t.text or "" for t in p.findall(".//a:t", NS)).strip()])
    return removed, truncated, remaining


def build_edit_fallback(spec: dict[str, Any], plan: dict[str, Any], source_index: dict[str, Any], out_path: str | os.PathLike[str], work_dir: str | os.PathLike[str]) -> dict[str, Any]:
    spec = dict(spec)
    spec["_work_dir"] = str(work_dir)
    starting = spec.get("starting_deck_path")
    if not starting or not Path(starting).exists():
        raise FileNotFoundError("starting_deck_missing")
    shutil.copyfile(starting, out_path)
    before_hashes = _part_map(out_path)
    before_snap = snapshot_deck_xml(out_path)
    parts = _read_pkg(out_path)
    sw, sh = _slide_size(parts)
    style = _theme_style(parts)
    warnings = ["using_standard_library_fallback"]
    results = []
    for oi, op in enumerate(plan.get("ops") or [], start=1):
        name = str(op.get("op") or "").lower()
        res = {"index": oi, "op": name, "slide": op.get("slide"), "status": "failed", "detail": ""}
        ordered = _slide_parts_ordered(parts)
        if name in ("delete_slide", "move_slide", "duplicate_slide"):
            idx = op.get("slide")
            if not isinstance(idx, int):
                res["detail"] = "invalid_slide_number"; results.append(res); continue
            if name == "delete_slide":
                ok = _delete_slide_fallback(parts, idx)
                res["status"], res["detail"] = ("completed", "deleted") if ok else ("failed", "slide_not_found")
            elif name == "move_slide":
                to = op.get("to")
                ok = isinstance(to, int) and _move_sld_id(parts, idx, to)
                res["status"], res["detail"] = ("completed", f"moved_to_{to}") if ok else ("failed", "invalid_move")
            else:
                ok, detail = _duplicate_slide_fallback(parts, idx, op.get("to"), spec)
                res["status"], res["detail"] = ("completed", detail) if ok else ("failed", detail)
            results.append(res); continue
        if name == "insert_slide":
            plan_obj = op.get("plan") if isinstance(op.get("plan"), dict) else {
                "role": op.get("role", "content"), "title": op.get("title", "New slide"), "claim": op.get("claim", ""),
                "bullets": op.get("bullets", []), "evidence": op.get("evidence", []), "figure": op.get("figure"),
                "notes": op.get("notes", ""), "layout_hint": op.get("layout_hint", "content"),
            }
            new_no = _highest_slide_no(parts) + 1
            _new_slide_from_plan(parts, plan_obj, new_no, len(ordered) + 1, spec, template_used=True)
            after = op.get("to") or op.get("after") or op.get("slide")
            new_idx = len(ordered) + 1
            if isinstance(after, int) and 1 <= after <= new_idx:
                if op.get("after") is not None:
                    _move_sld_id(parts, new_idx, after + 1); new_idx = after + 1
                else:
                    _move_sld_id(parts, new_idx, after); new_idx = after
            res.update({"status": "completed", "detail": "inserted", "new_slide_index": new_idx})
            results.append(res); continue
        if op.get("scope") == "all" and name == "replace_text":
            find = op.get("find") or op.get("old") or op.get("text") or ""
            repl = op.get("replace") if "replace" in op else op.get("new", op.get("replacement", ""))
            total = 0
            if find:
                for _, _, spath in _slide_parts_ordered(parts):
                    r = _parse(parts[spath])
                    cnt = _replace_text_paragraphs(r, find, str(repl), bool(op.get("case_insensitive")))
                    if cnt:
                        parts[spath] = _xml_bytes(r)
                        total += cnt
            res["status"] = "completed" if total else "failed"
            res["detail"] = f"replaced_{total}_occurrences_all_slides"
            results.append(res); continue
        ordered = _slide_parts_ordered(parts)
        idx = op.get("slide")
        if not isinstance(idx, int) or not (1 <= idx <= len(ordered)):
            res["detail"] = "slide_not_found"; results.append(res); continue
        slide_path = ordered[idx - 1][2]
        root = _parse(parts[slide_path])
        before_text = "".join(t.text or "" for t in root.findall(".//a:t", NS))
        before_notes_root = None
        npath = _notes_part_for_slide(parts, slide_path)
        if npath and npath in parts:
            before_notes_root = _parse(parts[npath])
        before_notes = "".join(t.text or "" for t in before_notes_root.findall(".//a:t", NS)) if before_notes_root is not None else ""
        try:
            if name == "set_claim":
                text = op.get("text") or op.get("claim") or op.get("value") or ""
                sp = _find_body_sp(root)
                if not text or sp is None:
                    res["detail"] = "empty_claim_or_body_not_found"
                elif _set_claim_sp(sp, normalize_ws(str(text))):
                    parts[slide_path] = _xml_bytes(root)
                    res["status"], res["detail"] = "completed", "claim_updated"
                else:
                    res["detail"] = "claim_not_updated"
            elif name == "delete_bullet":
                sp = _find_body_sp(root)
                idx_val = op.get("index", op.get("bullet_index", op.get("number")))
                try:
                    idx_val = int(idx_val) if idx_val is not None else None
                except Exception:
                    idx_val = None
                if sp is None:
                    res["detail"] = "body_not_found"
                else:
                    ok, detail, rem = _delete_bullet_sp(sp, idx_val, op.get("text") or op.get("match"))
                    if ok:
                        parts[slide_path] = _xml_bytes(root)
                    res["status"], res["detail"] = ("completed", detail) if ok else ("failed", detail)
                    res["remaining_bullets"] = rem
            elif name == "compress_slide":
                sp = _find_body_sp(root)
                try:
                    max_b = int(op.get("max_bullets", op.get("max_items", 2)))
                except Exception:
                    max_b = 2
                try:
                    max_c = int(op.get("max_chars")) if op.get("max_chars") else None
                except Exception:
                    max_c = None
                if sp is None:
                    res["detail"] = "body_not_found"
                else:
                    removed, truncated, rem = _compress_sp(sp, max_b, max_c)
                    parts[slide_path] = _xml_bytes(root)
                    res["status"] = "completed"
                    res["detail"] = f"removed_{removed}_bullets_remaining_{rem}" + ("_claim_truncated" if truncated else "")
                    res["removed_bullets"] = removed
                    res["remaining_bullets"] = rem
                    res["claim_truncated"] = truncated
            elif name == "set_title":
                text = op.get("text") or op.get("value") or op.get("title") or ""
                sp = _find_title_sp(root)
                if not text or sp is None:
                    res["detail"] = "empty_title_or_title_shape_not_found"
                else:
                    _set_sp_text(sp, normalize_ws(text))
                    parts[slide_path] = _xml_bytes(root)
                    res["status"], res["detail"] = "completed", "title_updated"
            elif name == "set_subtitle":
                text = op.get("text") or op.get("value") or ""
                sub = None
                for sp in root.findall(".//p:sp", NS):
                    ph = sp.find("./p:nvSpPr/p:nvPr/p:ph", NS)
                    if ph is not None and ph.get("type") in ("subTitle", "subtitle"):
                        sub = sp; break
                if sub is not None:
                    _set_sp_text(sub, normalize_ws(text))
                    parts[slide_path] = _xml_bytes(root)
                    res["status"], res["detail"] = "completed", "subtitle_updated"
                else:
                    res["detail"] = "subtitle_shape_not_found"
            elif name == "replace_text":
                find = op.get("find") or op.get("old") or op.get("text") or ""
                repl = op.get("replace") if "replace" in op else op.get("new", op.get("replacement", ""))
                if not find:
                    res["detail"] = "empty_find_text"
                else:
                    cnt = _replace_text_paragraphs(root, find, str(repl), bool(op.get("case_insensitive")))
                    if cnt == 0:
                        cnt = _replace_text_paragraphs(root, find, str(repl), True)
                    if cnt:
                        parts[slide_path] = _xml_bytes(root)
                    res["status"], res["detail"] = ("completed", f"replaced_{cnt}_occurrences") if cnt else ("failed", "replaced_0_occurrences")
            elif name in ("set_bullets", "append_bullets"):
                bullets = op.get("bullets")
                if bullets is None and op.get("text"):
                    bullets = [op["text"]]
                if isinstance(bullets, str):
                    bullets = [bullets]
                bullets = [str(b) for b in (bullets or [])]
                sp = _find_body_sp(root)
                if not bullets or sp is None:
                    res["detail"] = "empty_bullets_or_body_not_found"
                else:
                    _set_bullets_sp(sp, bullets, append=(name == "append_bullets"))
                    parts[slide_path] = _xml_bytes(root)
                    res["status"], res["detail"] = "completed", f"{name}_count_{len(bullets)}"
            elif name in ("set_notes", "add_notes"):
                text = op.get("text") or op.get("notes") or op.get("value") or ""
                if not text:
                    res["detail"] = "empty_notes_text"
                else:
                    if npath is None:
                        npath = _create_notes_for_slide(parts, slide_path, idx, str(text))
                        res["status"], res["detail"] = "completed", f"{name}_created_notes"
                    else:
                        _set_notes_in_part(parts, npath, str(text), append=(name == "add_notes"))
                        res["status"], res["detail"] = "completed", name
            elif name == "replace_image":
                image_path = op.get("path") or op.get("image") or ""
                if image_path and not is_path_within_roots(image_path, allowed_media_roots(spec, spec.get("_work_dir"))):
                    res["status"], res["detail"] = "failed", "image_path_outside_allowed_roots"
                else:
                    ok, detail = _replace_image_fallback(parts, slide_path, image_path)
                    res["status"], res["detail"] = ("completed", detail) if ok else ("failed", detail)
            else:
                res["detail"] = "unsupported_op"
            if res["status"] != "completed":
                warnings.append(f"op_{oi}_{name}_failed:{res['detail']}")
        except Exception as exc:
            res["status"], res["detail"] = "failed", f"exception:{exc}"
            warnings.append(f"op_{oi}_{name}_failed:{exc}")
        results.append(res)
    _write_pkg(out_path, parts)
    after_hashes = _part_map(out_path)
    td = _diff_hashes(before_hashes, after_hashes)
    after_snap = snapshot_deck_xml(out_path)
    return {
        "mode": "edit", "output_path": str(out_path), "starting_deck_path": starting,
        "template_used": True, "template_integrity": td, "template_master_unchanged": bool(td.get("unchanged")),
        "slide_count": after_snap.get("slide_count"), "ops": results, "before_snapshot": before_snap,
        "after_snapshot": after_snap, "warnings": warnings if not any(r["status"] != "completed" for r in results) else warnings,
        "fallback_used": True,
    }
