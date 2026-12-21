---
name: weekly-skill
description: Generate or edit evidence-traceable academic presentations from real papers, notes, data tables, templates, or an existing starting deck. Use when the task asks for academic slides, paper-to-deck summaries, template-based PPTX output, per-slide evidence mapping, speaker notes, versioned edits, or slide-level diffs. Supports controlled paraphrase/translation with verbatim evidence quotes and numeric/polarity checks. Produces an editable PPTX, honest PDF/PNG exports when a renderer exists, and a structured result.json.
---

# Academic PPT Authoring

Version 0.6.0.

## What this Skill is for

Use this Skill for university-lab, seminar, conference, thesis, or grant-related slide work when every slide must stay grounded in the supplied materials and remain editable in PowerPoint/WPS.

Typical triggers:

- Turn a paper/PDF/Markdown/CSV packet into an academic deck.
- Build a deck that inherits a provided `.pptx` template's master, layouts and theme.
- Edit a starting deck: title, claim, text, bullets, notes, images, compress/delete bullets, delete/move/duplicate/insert/reorder slides, explicit translate/audience rewrites, multi-slide ranges and global replacement.
- Produce per-slide evidence locators, numeric audit, speaker notes, a slide diff, version history and `result.json`.
- Bind a real source table to a native editable PowerPoint table or chart; chart values are audited against that table.
- Reuse extraction when the input fingerprint is unchanged, then rebuild cheaply after editing only the workorder.
- Run in a constrained agent sandbox with only `/input`, `/app/work`, `/app/output`.

Do not use this Skill to invent results, redraw data without a source, or fabricate paper citations.

## When not to use

- The task has no real source material and expects invented findings, numbers, citations or placeholder data.
- The task is only general visual design, animation, or a from-scratch illustration with no source grounding.
- The task requires exact values from a raster figure/scan but no OCR or source table is available; report the boundary instead of guessing.
- The task asks for a native chart whose underlying numbers exist only as unreadable pixels; cite the original figure or table, do not redraw invented data.
- The runtime forbids writing under `/app/work` or `/app/output`, or requires a non-PPTX deliverable only.

Boundary details and baseline comparison live in `references/innovation-boundaries.md`.

## Hard rules

1. Read `/input` first. Treat `case.json`, `task.md`, the actual papers/materials, the template and any starting deck as source of truth.
2. Never invent a quote, number, figure, citation or benchmark score. `evidence.quote` is always a verbatim source sentence; the on-slide `claim`/bullets may be shortened, paraphrased, translated or audience-adapted only if numbers, units, named entities, direction and negation stay faithful to that quote. Figure files come from real embedded/input images, DOCX media, or clearly labelled real PDF page crops (PyMuPDF or Poppler fallback). Native charts are built only from numeric columns of a real extracted source table; each chart value is audited back to that table.
3. Preserve the template master/layouts/theme in generate mode, and preserve the starting deck structure in edit mode except for requested edits.
4. Output an editable `.pptx`. Do not ship slide screenshots as the editable source.
5. If no Office renderer is available, never claim a real PDF render. Report `render_status=proxy_only` or `render_unavailable`; proxy images and the watermarked proxy PDF (`preview_kind=layout_proxy_pdf`) are explicitly labelled and the run stays `partial`.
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
| `*.png`, `*.jpg`, `*.tiff`, `*.svg` | real figure candidates; embedded/input images, DOCX media and real PDF page crops are insertable |
| `*.pptx` | target template (generate) or starting deck (edit), classified by filename/fields/task |

Edit mode may supply a natural-language request in `task.md` and/or structured `ops` in `case.json`.

## Quality-first workflow (recommended)

The highest-quality path spends a small number of model turns on content judgment, then leaves extraction, building, verification, versioning and rendering to deterministic scripts. Do not stop at the first mechanically extracted draft when budget allows.

```bash
# 1) Extract sources and write a compact authoring packet (no model call).
python /skills/weekly-skill/scripts/prepare_authoring_packet.py \
  --input /input --work /app/work --max-total-chars 30000

# 2) Read /app/work/authoring_packet.json and /app/work/source_index.json.
#    Author /app/work/slide-workorder.json with the same schema shown below.
#    Keep every evidence.quote verbatim; paraphrase only claim/bullets/notes.

# 3) Validate evidence, numeric/direction/negation, table and figure paths before building.
python /skills/weekly-skill/scripts/validate_workorder.py \
  --workorder /app/work/slide-workorder.json \
  --source-index /app/work/source_index.json \
  --spec /app/work/case_contract.json

# 4) Build, verify, render and write the full result.
python /skills/weekly-skill/scripts/run_pipeline.py \
  --input /input --workorder /app/work/slide-workorder.json \
  --output /app/output --work /app/work
```

Authoring recipe for a good academic deck:

- Match the requested `slide_count` exactly and preserve the requested language, audience and tone.
- One claim per content slide: a complete, specific sentence of at most about 24 English words or 45 Chinese characters. Lead with the result or takeaway, not "This slide shows...".
- Title = the shortest claim-like noun phrase (at most about 10 English words or 18 Chinese characters). Prefer a concrete result title over "Key finding 1" or a bare section number.
- Two or three short support bullets per content slide, each at most about 12 English words or 22 Chinese characters. Bullets add a comparison, mechanism, boundary or implication; they must not repeat the claim or drift into another section.
- Attach the exact source sentence as `evidence.quote` for every numeric or substantive claim, with `source_id`, `locator` and `role: "claim"`. Preserve all numbers, units, direction and negation.
- Put transitions, interpretation, limitations and likely questions in `notes`, not in crowded bullets.
- Use a title slide without evidence; keep a short sources/thanks slide when the role sequence allows it. Page-role skeletons and per-page checks are in `references/page-skeletons.md`.
- For edit tasks, change only the requested slides/objects; use `edited_claims` when rewriting a slide's claim and bullets so verification runs against the final deck.
- If a real source table has numeric columns and the task asks for a chart, bind `chart` with `table_id`, categories and series; do not draw a chart from prose or pixels alone.

If the task is a small local edit or the remaining time/request budget is tight, use the deterministic baseline below; it is complete, evidence-checked and fast, but its prose is extractive rather than editorially polished.

## Fast deterministic baseline (one command)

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

# Re-run after editing /app/work/slide-workorder.json (resume mode also auto-discovers it)
python scripts/run_pipeline.py --input /input --output /app/output --work /app/work

# Force mode/template/deck overrides
python scripts/run_pipeline.py --input /input --mode edit --deck /input/starting-deck.pptx --output /app/output --work /app/work

# Ignore the extraction fingerprint cache and re-read sources
python scripts/run_pipeline.py --input /input --no-reuse-extraction --output /app/output --work /app/work

# Post-run advisory review
python scripts/review_report.py --output /app/output

# Compare a baseline and a Skill output directory on machine metrics
python scripts/benchmark_ab.py --baseline-dir <baseline_out> --skill-dir <skill_out> --output /app/output/ab_report.json

# Diagnose optional dependencies
python scripts/check_env.py
```

The deterministic baseline uses no model calls, so it stays within a strict request/time budget. The quality-first path uses model calls only to write and repair the workorder; all checks and exports remain deterministic.

## Pipeline stages

1. Load `case.json` + `task.md`; discover template/starting deck, output contract and optional `environment/resources.yaml` renderer hints.
2. Extract page/chunk-level text from PDF/DOCX/TXT/MD/CSV/XLSX/JSON and real figure candidates (embedded/input images, DOCX media, PyMuPDF or Poppler PDF page crops for vector/multi-panel figures); apply OCR/render time budgets. Structured tables come from CSV/XLSX, DOCX tables (including the stdlib XML fallback), and optional pdfplumber or a conservative Poppler `-layout` fallback for PDFs; extraction is cached by input fingerprint.
3. Build or accept `slide-workorder.json`: slide roles adapted to empirical/review/theory documents, claim-informed titles, claims, support bullets, evidence quotes/locators, figures, optional table or native chart, notes.
4. Build editable PPTX with `python-pptx` (primary) or standard-library OOXML fallback (only if `python-pptx` is unavailable; the fallback keeps tables and downgrades a chart to a labelled native data table). Native charts, tables and images are editable PowerPoint objects.
5. Verify evidence quotes against actual chunks; verify claim numeric/direction/negation fidelity (including explicit edit-mode `edited_claims`); audit numbers per slide, table cells and chart values; check actual PPTX text/notes against the plan; run structural checks.
6. Write a provisional `result.json` immediately after the deck exists, then render/export, diff, versions, review report and final checks.
7. Write final `result.json`, `content_map.json`, `checks.json`, `page_gold_standard.json`/`.md`, `artifact_manifest.json`, `deck_diff.json`, `deck_consistency.json`, `review_report.*`, `changes.md`, `version_history.json`, `speaker_notes.*`, `plan.json`, `source_index.json` and `run_log.md` under `/app/output`. The page gold standard is derived from the actual run, not prewritten.

## Output artifacts (in `/app/output`)

| File | Purpose |
|---|---|
| `presentation.pptx` | editable source deck (template-aware or edited starting deck) |
| `presentation.pdf` / `preview-XX.png` | real Office/PDF render when a renderer exists; real PDFs also get optional `pdfinfo`/`pdffonts`/`pdftotext` checks |
| `layout_proxy_XX.png` / `layout_proxy_pdf` | clearly labelled Pillow proxies and watermarked proxy PDF when no renderer exists; never claimed as an Office render |
| `content_map.json` | per-slide claim, evidence quote, source locator, verification flags |
| `page_gold_standard.json` / `.md` | runtime page-level gold standard: expected claim/bullets/numbers/visual/notes, evidence anchors, preview link, pass/warn/fail flags |
| `artifact_manifest.json` | SHA-256, bytes and role of real output files plus `path_self_check` |
| `checks.json` | evidence, claim fidelity, numeric/table/chart audit, deck consistency, contract validation, structural, render, template/theme/slots and page-gold summary |
| `deck_consistency.json` | planned title/claim/bullets/notes vs actual built deck text |
| `review_report.json` / `review_report.md` | advisory quality flags and next actions (not an official score) |
| `result.json` | contract-facing result, status, paths, exceptions, limitations, version/diff/notes/ops |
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
      "title": "Structured condition improved the primary endpoint",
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

The baseline `claim`/bullets are verbatim sentences, but an authored workorder may use a concise paraphrase or translation. Keep `evidence.quote` verbatim and preserve numbers, direction and negation; run `validate_workorder.py` before building.

Edit mode adds `ops`:

```json
{
  "mode": "edit",
  "ops": [
    {"op": "set_title", "slide": 2, "text": "New title"},
    {"op": "set_claim", "slide": 2, "text": "Concise claim preserving numbers/direction."},
    {"op": "replace_text", "slide": 3, "find": "old label", "replace": "new label"},
    {"op": "delete_bullet", "slide": 3, "index": 2},
    {"op": "compress_slide", "slide": 4, "max_bullets": 1},
    {"op": "add_notes", "slide": 4, "text": "Presenter reminder."},
    {"op": "replace_text", "scope": "all", "find": "Preliminary", "replace": "Final"},
    {"op": "delete_slide", "slide": 6}
  ]
}
```

Supported ops: `set_title`, `set_subtitle`, `set_claim`, `replace_text`, `set_bullets`, `append_bullets`, `delete_bullet`, `compress_slide`, `set_notes`, `add_notes`, `delete_slide`, `move_slide`, `duplicate_slide`, `replace_image`, `insert_slide`.

`slide` may be a range/list for content ops (for example `"slide": [2,3]` or `"slides": "2-4"` in natural language). `replace_text` accepts `"scope": "all"` for the whole deck. For semantic rewriting (compress/expand, audience change, translation), let the Agent author concise `claim`/`bullets` in `slide-workorder.json` while keeping `evidence.quote` verbatim; then run `validate_workorder.py` before building.

Edit mode can also carry `edited_claims` (new claim/bullets/notes + verbatim evidence for specific slides). The pipeline converts them to `set_bullets`/`set_claim`/`set_title`/`set_notes` ops and verifies the result with the same evidence, claim-fidelity, numeric and deck-consistency checks:

```json
{
  "mode": "edit",
  "edited_claims": [
    {"slide": 4, "claim": "Structured condition: +18.5% vs +7.2% control.",
     "evidence": [{"source_id": "source_note", "locator": "¶4 §Results", "quote": "exact source sentence", "role": "claim"}],
     "notes": "Edited claim verified against the quote."}
  ]
}
```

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

Optional chart object (native editable chart; values come from a real source table, never from prose):

```json
{
  "chart_id": "data-table1-chart",
  "table_id": "data-table1",
  "source_id": "data",
  "locator": "rows 1-4",
  "caption": "data — rows 1-4",
  "title": "Control",
  "kind": "column",
  "categories": ["2020", "2021", "2022"],
  "series": [
    {"name": "Control", "values": [10.0, 12.5, 15.0], "values_raw": ["10.0", "12.5", "15.0"]},
    {"name": "Intervention", "values": [12.0, 15.0, 18.5], "values_raw": ["12.0", "15.0", "18.5"]}
  ],
  "truncated": false,
  "data_binding": {"source_table_id": "data-table1", "category_column": "Year", "value_columns": ["Control", "Intervention"]}
}
```

The deterministic planner adds `chart` only when a real table has numeric columns and the task mentions a chart/plot; `kind` is `column`, `bar` or `line`. Every category and value is checked against the cited source table (`chart_value_not_in_source_table` on mismatch).

## Editing behavior

- Natural-language edit parsing covers common numbered instructions such as "slide 2 title to ...", "replace A with B on slide 3", "replace A with B on all slides", "delete slide 6", "move slide 4 to 2", "compress slide 2 to 2 bullets", "delete bullet 2 on slide 3", "set the claim on slide 4 to ...", "add notes to slide 5".
- Use `set_claim` + evidence metadata or an Agent-authored workorder when the request changes audience, language or framing; the verifier checks numbers, direction and negation against the verbatim quote. For edit-mode rewrites across slides, prefer `edited_claims` so validation runs on the final deck. Figure paths in authored workorders are restricted to input/work/source roots (`PPT_ALLOW_EXTERNAL_FIGURES=1` overrides only for trusted callers).
- Ambiguous or non-matching clauses are returned in `ops_unparsed` and reported; they are not silently guessed.
- Edit mode copies the starting deck first, changes only the requested shapes/slides, writes a before/after diff and version history, and never overwrites the input.
- Rollback is available via:

```bash
python scripts/rollback.py --version-history /app/output/version_history.json --version v001_start --target /app/output/restored.pptx
```

## Verification and honest status

The pipeline checks:

- Evidence quote verbatim match against extracted chunks (normalized substring, ellipsis segments, alnum-normalized fallback; locator corrections are logged).
- Claim fidelity for authored paraphrases/translations: numbers, increase/decrease direction and negation must match the claim's evidence quote; low lexical overlap is a warning, never a silent pass.
- Numeric tokens on slides are checked against that slide's evidence quotes/locators and metadata only (not a global source bag); table cells and chart values are checked against the cited real source table. Auto-generated slide labels are tracked separately from free text.
- Actual deck consistency: planned title/claim/bullets/notes must appear in the built PPTX snapshot; edit-mode content map is matched back to source chunks where exact text exists.
- Figure locator check against cited page label/caption; renderer manifest missing-font warnings and blank preview detection are recorded when available.
- Structural checks: slide count, titles, notes, placeholder text, text fit estimate, image aspect, template master/layout integrity.
- Render status: `rendered`, `rendered_with_warnings`, `pdf_rendered_preview_missing`, `proxy_only`, or `render_unavailable`.
- `office-render`-style commands that return page PNG/JPG images are accepted as real Office render evidence; if Pillow is available, a PDF is assembled from those real page images and `pdf_assembled_from_real_office_rendered_images` is recorded. This is labelled as image-assembled, not a native vector PDF.

If an essential input or requirement is missing, the pipeline still writes a valid deck/result where possible and sets `status=partial` or `failed` with explicit `exceptions` and `uncertainty`. Never upgrade `partial` to `complete` without the required evidence.

## Dependency fallback

Primary path: `python-pptx` + `lxml` + Pillow. If `python-pptx` cannot be imported, `fallback_pptx.py` builds/edits real OOXML slides from a text-only base package in `assets/bare_pptx_parts.json`; it preserves template master/layout/theme parts, writes notes, images, native tables and common edit operations. In the fallback only, a bound chart is emitted as a native data table plus an explicit `chart_downgraded_to_table_in_fallback` warning; the fallback is a degradation, marked in `build_report.json` (`engine=fallback_ooxml`), and does not fabricate a render.

## Failure handling

Check `result.json` first: `status`, `exceptions`, `uncertainty`, `compliance_checks.partial_reasons`, `content_map.summary`. Then inspect `run_log.md`, `checks.json`, `build_report.json` and `deck_diff.json`.

Common messages:

- `template_missing_using_bare_16x9_deck`: no template found; deck is still valid. When the task/case requested a template, `partial_reasons` also records `template_missing` and template inheritance is reported as unverified.
- `edit_instruction_unparsed`: clause not executed; `changes.md` lists it.
- `evidence_quote_not_found`: claim quote not in extracted source; fix the workorder or source extraction.
- `numeric_token_not_in_source`: fabricated/incorrect number.
- `render_status:proxy_only`: no Office renderer; previews are layout proxies.
- `office_renderer_not_found`: install LibreOffice or set `OFFICE_RENDERER_BIN`/`OFFICE_RENDERER_CMD`.

## Scope limits

- OCR quality depends on Tesseract and scan quality; OCR has a total time budget and may stop early (`ocr_budget_exhausted`); low-confidence OCR must be treated as uncertain.
- PDF two-column/table extraction can be imperfect; page-crop figures are labelled real crops (PyMuPDF or Poppler fallback), not redrawn visuals; verify page locators and table cells against the original. The `pdftotext -layout` table fallback is conservative and heuristic; prefer pdfplumber rows or a human check when tables are central. DOCX images depend on standard `word/media` parts; legacy EMF/WMF images are not inserted.
- XLSX values come from cached cell values; formulas without cached values, legacy `.xls`, exotic merged layouts or charts may need manual verification. XLSX fallback reports `xlsx_xml_fallback`/`xlsx_multiple_sheets`.
- The deterministic planner is a conservative baseline; titles/notes are heuristic. For a better narrative, audience or translation, author `slide-workorder.json` from `authoring_packet.json` and validate it.
- This Skill does not calculate new statistics or invent plots from raw data. It can turn numeric columns of a *real supplied/extracted table* into a native chart, and presents supplied figures/images; when only pixels exist, cite the figure rather than invent values.
- The review report is advisory and cannot predict the official score; `contract_validation` checks basic nested schema/type conformance, not arbitrary JSON Schema keywords. No local run substitutes for the platform evaluation.
- `python scripts/self_test.py` (fast) and `--full` (also runs the synthetic smoke test) are the shipped local regression entry points.
