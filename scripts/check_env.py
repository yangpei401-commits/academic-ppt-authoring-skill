"""Report optional runtime dependencies without failing the host environment."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def _has(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _find_renderer() -> tuple[str | None, str | None]:
    explicit = os.environ.get("OFFICE_RENDERER_BIN")
    if explicit and (Path(explicit).exists() or shutil.which(explicit)):
        return explicit, "env:OFFICE_RENDERER_BIN"
    if os.environ.get("OFFICE_RENDERER_CMD"):
        return os.environ.get("OFFICE_RENDERER_CMD"), "env:OFFICE_RENDERER_CMD"
    for name in ("soffice", "libreoffice", "office-renderer", "office_renderer", "office-renderer-cli", "pptx-renderer"):
        p = shutil.which(name)
        if p:
            return p, f"PATH:{name}"
    return None, None


def main() -> int:
    renderer, renderer_source = _find_renderer()
    info = {
        "python": sys.version.split()[0],
        "primary_engine_available": _has("pptx") and _has("lxml"),
        "fallback_available": (SCRIPT_DIR.parent / "assets" / "bare_pptx_parts.json").exists(),
        "packages": {
            "pptx": _has("pptx"),
            "lxml": _has("lxml"),
            "PIL": _has("PIL"),
            "pypdf": _has("pypdf"),
            "fitz": _has("fitz"),
            "docx": _has("docx"),
            "openpyxl": _has("openpyxl"),
            "matplotlib": _has("matplotlib"),
        },
        "renderer": renderer,
        "renderer_source": renderer_source,
        "pdf_to_png": bool(_has("fitz") or shutil.which("pdftoppm")),
        "pdf_text": bool(_has("fitz") or _has("pypdf") or shutil.which("pdftotext")),
        "ocr": bool(shutil.which("tesseract") and shutil.which("pdftoppm")),
    }
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0 if (info["primary_engine_available"] or info["fallback_available"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
