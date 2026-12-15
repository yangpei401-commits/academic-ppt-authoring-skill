---
name: academic-ppt-authoring
description: Generate or edit evidence-traceable academic presentations from real papers, notes, data tables, templates, or an existing starting deck. Use when the task asks for academic slides, paper-to-deck summaries, template-based PPTX output, per-slide evidence mapping, speaker notes, versioned edits, or slide-level diffs. Produces an editable PPTX, honest PDF/PNG exports when a renderer exists, and a structured result.json.
---

# Academic PPT Authoring

## What this Skill is for

Use this Skill for university-lab, seminar, conference, thesis, or grant-related slide work when every slide must stay grounded in the supplied materials and remain editable in PowerPoint/WPS.

Typical triggers:

- Turn a paper/PDF/Markdown/CSV packet into an academic deck.
- Build a deck that inherits a provided `.pptx` template's master, layouts and theme.
- Edit a starting deck: title, text, bullets, notes, images, delete/move/duplicate/insert slides.
- Produce per-slide evidence locators, numeric audit, speaker notes, a slide diff, version history and `result.json`.
- Run in a constrained agent sandbox with only `/input`, `/app/work`, `/app/output`.

Do not use this Skill to invent results, redraw data without a source, or fabricate paper citations.

## Hard rules

1. Read `/input` first. Treat `case.json`, `task.md`, the actual papers/materials, the template and any starting deck as source of truth.
2. Never invent a quote, number, figure, citation or benchmark score. Extracted claims and bullets are verbatim source sentences; figure files come from real embedded/input images.
3. Preserve the template master/layouts/theme in generate mode, and preserve the starting deck structure in edit mode except for requested edits.
4. Output an editable `.pptx`. Do not ship slide screenshots as the editable source.
5. If no Office renderer is available, never claim a real PDF render. Report `render_status=proxy_only` or `render_unavailable` and label proxy images.
6. Every organizer-requested `output_contract` key must be present in `result.json`; unknown or unobtainable values are `null` with a reason, not silently omitted.
7. Report partial success honestly. `status` is `complete`, `partial`, `failed` or `running`; `outcome` is `success` only when complete.
8. The submission package itself contains text files only. Runtime PPTX/PDF/PNG artifacts belong in `/app/output`, never in the Skill package.

## Runtime inputs

The pipeline auto-discovers these under `/input` (and accepts overrides):

| Input | Meaning |
|---|---|
| `case.json` | case id, task, constraints, `output_contract`, template/deck paths, optional structured ops |
| `task.md` | natural-language instructions, slide count, audience, language, edit requests |
| `*.pdf`, `*.docx`, `*.md`, `*.txt`, `*.csv`, `*.xlsx`, `*.json` | real scientific materials |
| `*.png`, `*.jpg`, `*.tiff`, `*.svg` | real figure candidates; only embedded/input images are insertable |
| `*.pptx` | target template (generate) or starting deck (edit), classified by filename/fields/task |

Edit mode may supply a natural-language request in `task.md` and/or structured `ops` in `case.json`.

## One-command workflow

Assume the Skill is installed at `/skills/weekly-skill`:

```bash
python /skills/weekly-skill/scripts/run_pipeline.py \
  --input /input \
  --output /app/output \
  --work /app/work
```

Useful options:

```bash
# Explicit workorder authored by the agent
python scripts/run_pipeline.py --input /input --workorder /app/work/slide-workorder.json --output /app/output --work /app/work

# Force mode/template/deck overrides
python scripts/run_pipeline.py --input /input --mode edit --deck /input/starting-deck.pptx --output /app/output --work /app/work

# Diagnose optional dependencies
python scripts/check_env.py
```

The pipeline is deterministic and uses no model calls, so it stays within a strict request/time budget.

## Pipeline stages

1. Load `case.json` + `task.md`; discover template/starting deck and output contract.
2. Extract page/chunk-level text from PDF/DOCX/TXT/MD/CSV/XLSX/JSON and real figure candidates.
3. Build or accept `slide-workorder.json`: slide roles, titles, verbatim claims, support bullets, evidence quotes/locators, figures, optional table, notes.
4. Build editable PPTX with `python-pptx` (primary) or standard-library OOXML fallback (only if `python-pptx` is unavailable).
5. Verify evidence quotes against the actual extracted chunks; audit numeric tokens; run structural checks.
6. Write a provisional `result.json` immediately after the deck exists, then render/export, diff, versions and final checks.
7. Write final `result.json`, `content_map.json`, `checks.json`, `deck_diff.json`, `changes.md`, `version_history.json`, `speaker_notes.*`, `plan.json`, `source_index.json` and `run_log.md` under `/app/output`.

## Output artifacts (in `/app/output`)

| File | Purpose |
|---|---|
| `presentation.pptx` | editable source deck (template-aware or edited starting deck) |
| `presentation.pdf` / `preview-XX.png` | real Office/PDF render when a renderer exists |
| `layout_proxy_XX.png` / previews | clearly labelled Pillow layout proxies when no renderer exists |
| `content_map.json` | per-slide claim, evidence quote, source locator, verification flags |
| `checks.json` | evidence, numeric audit, structural checks, render and template integrity |
| `result.json` | contract-facing result, status, paths, exceptions, uncertainty, change records |
| `deck_diff.json` | per-slide before/after mapping and changed fields |
| `speaker_notes.json` / `speaker_notes.md` | notes read back from the actual deck |
| `version_history.json` + `versions/` | versioned deck snapshots with hashes and rollback command |
| `changes.md` / `change_log.json` | human- and machine-readable change records |
| `plan.json` / `slide-workorder.json` | planning artifact that drives the build |
| `source_index.json` / `figure_index.json` | traceable source chunks and real image candidates |
| `run_log.md` | timestamped stage log and timings |

## Workorder format (optional, for authored or resumed runs)

`slide-workorder.json` is a deterministic recipe. Minimal shape:

```json
{
  "schema_version": "slide-workorder/v1",
  "case_id": "case-001",
  "mode": "generate",
  "language": "en",
  "title": "Paper title",
  "slide_count": 5,
  "slide_count_exact": true,
  "slides": [
    {
      "id": "S1",
      "role": "title",
      "title": "Paper title",
      "subtitle": "Lab meeting",
      "claim": "",
      "bullets": [],
      "evidence": [],
      "figure": null,
      "notes": "Opening note.",
      "layout_hint": "title"
    },
    {
      "id": "S2",
      "role": "result",
      "title": "Key finding 1",
      "claim": "Verbatim source sentence with 14.2%.",
      "bullets": [],
      "evidence": [
        {
          "source_id": "paper-p1-01",
          "locator": "p.1 ¶1",
          "quote": "Verbatim source sentence with 14.2%.",
          "role": "claim"
        }
      ],
      "figure": null,
      "notes": "Explain the claim and locator.",
      "layout_hint": "content"
    }
  ],
  "ops": []
}
```

Edit mode adds `ops`:

```json
{
  "mode": "edit",
  "ops": [
    {"op": "set_title", "slide": 2, "text": "New title"},
    {"op": "replace_text", "slide": 3, "find": "14.2%", "replace": "15.0%"},
    {"op": "add_notes", "slide": 4, "text": "Presenter reminder."},
    {"op": "delete_slide", "slide": 6}
  ]
}
```

Supported ops: `set_title`, `set_subtitle`, `replace_text`, `set_bullets`, `append_bullets`, `set_notes`, `add_notes`, `delete_slide`, `move_slide`, `duplicate_slide`, `replace_image`, `insert_slide`.

Optional figure object on a slide:

```json
{
  "path": "/input/figure-1.png",
  "caption": "Source figure 1",
  "locator": "p.4 Fig.1",
  "source_id": "paper-p4-02",
  "figure_id": "fig-1",
  "confidence": "high"
}
```

Optional table object (rows are copied from the real source table):

```json
{
  "table_id": "data-table1",
  "source_id": "data",
  "locator": "rows 1-4",
  "caption": "metrics — rows 1-4",
  "rows": [["Method", "Accuracy (%)"], ["Baseline", "78.4"]],
  "truncated": false
}
```

The builder only inserts figures/tables supplied by real materials. Unmatched figure labels are reported rather than guessed.

## Editing behavior

- Natural-language edit parsing covers common numbered instructions such as "slide 2 title to ...", "replace A with B on slide 3", "delete slide 6", "move slide 4 to 2", "add notes to slide 5".
- Ambiguous or non-matching clauses are returned in `ops_unparsed` and reported; they are not silently guessed.
- Edit mode copies the starting deck first, changes only the requested shapes/slides, writes a before/after diff and version history, and never overwrites the input.
- Rollback is available via:

```bash
python scripts/rollback.py --version-history /app/output/version_history.json --version v001_start --target /app/output/restored.pptx
```

## Verification and honest status

The pipeline checks:

- Evidence quote verbatim match against extracted chunks (normalized substring, ellipsis segments, alnum-normalized fallback; locator corrections are logged).
- Numeric tokens on slides against source chunks/evidence/metadata; unsupported numbers are errors.
- Structural checks: slide count, titles, notes, placeholder text, text fit estimate, image aspect, template master/layout integrity.
- Render status: `rendered`, `rendered_with_warnings`, `pdf_rendered_preview_missing`, `proxy_only`, or `render_unavailable`.
- `office-render`-style commands that return page PNG/JPG images are accepted as real Office render evidence; if Pillow is available, a PDF is assembled from those real page images and `pdf_assembled_from_real_office_rendered_images` is recorded. This is labelled as image-assembled, not a native vector PDF.

If an essential input or requirement is missing, the pipeline still writes a valid deck/result where possible and sets `status=partial` or `failed` with explicit `exceptions` and `uncertainty`. Never upgrade `partial` to `complete` without the required evidence.

## Dependency fallback

Primary path: `python-pptx` + `lxml` + Pillow. If `python-pptx` cannot be imported, `fallback_pptx.py` builds/edits real OOXML slides from a text-only base package in `assets/bare_pptx_parts.json`; it preserves template master/layout/theme parts, writes notes, images and common edit operations. The fallback is a degradation, marked in `build_report.json` (`engine=fallback_ooxml`), and does not fabricate a render.

## Failure handling

Check `result.json` first: `status`, `exceptions`, `uncertainty`, `compliance_checks.partial_reasons`, `content_map.summary`. Then inspect `run_log.md`, `checks.json`, `build_report.json` and `deck_diff.json`.

Common messages:

- `template_missing_using_bare_16x9_deck`: no template found; deck is still valid but template inheritance is unverified.
- `edit_instruction_unparsed`: clause not executed; `changes.md` lists it.
- `evidence_quote_not_found`: claim quote not in extracted source; fix the workorder or source extraction.
- `numeric_token_not_in_source`: fabricated/incorrect number.
- `render_status:proxy_only`: no Office renderer; previews are layout proxies.
- `office_renderer_not_found`: install LibreOffice or set `OFFICE_RENDERER_BIN`/`OFFICE_RENDERER_CMD`.

## Scope limits

- OCR quality depends on Tesseract and scan quality; low-confidence OCR must be treated as uncertain.
- PDF two-column/table extraction can be imperfect; verify page locators and table cells against the original.
- The deterministic planner produces a conservative extractive baseline; an agent may author a better `slide-workorder.json` and rerun the same builder/verifier.
- This Skill does not calculate new statistics or create new plots from raw data. It presents supplied results and real figures only.
