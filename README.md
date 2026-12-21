# Academic PPT Authoring Skill

**Version 0.6.0.** A reusable, deterministic Skill for evidence-traceable academic slide generation and part-level editing. It reads the actual paper/materials, template or starting deck, produces an editable `.pptx`, and writes a verifiable evidence map, page-level gold standard, numeric audit, claim-fidelity check, speaker notes, slide diff, version history, advisory review report, artifact manifest and `result.json`.

## Install

Copy this directory to `/skills/weekly-skill`:

```bash
mkdir -p /skills
cp -r submission /skills/weekly-skill
```

The primary engine needs `python-pptx`, `lxml` and Pillow:

```bash
pip install -r /skills/weekly-skill/requirements.txt
```

If `python-pptx` is unavailable, the Skill still ships a standard-library OOXML fallback (`scripts/fallback_pptx.py` + `assets/bare_pptx_parts.json`) and records `engine=fallback_ooxml` in `build_report.json`.

A real PDF export needs LibreOffice (`soffice`/`libreoffice`) or an `office-renderer` command, or one of:

```bash
export OFFICE_RENDERER_BIN=/path/to/office-renderer
export OFFICE_RENDERER_CMD="office-renderer --input {input} --outdir {outdir}"
```

Without a renderer, the output has clearly labelled Pillow layout-proxy previews and a watermarked proxy PDF (`layout_proxy_pdf`), with `render_status=proxy_only`, `export_artifact` pointing to that honestly labelled PDF, and `status=partial`; it is never claimed as a real Office render. `office-render`-style commands that return page images are accepted; when Pillow is available the Skill assembles `presentation.pdf` from those real rendered page images and records `pdf_assembled_from_real_office_rendered_images`. Real PDFs get optional `pdfinfo`/`pdffonts`/`pdftotext` post-render checks. An unreadable template falls back to a clean 16:9 deck and records `template_fallback` instead of failing the whole run.

Runtime budgets can be capped with `PPT_OCR_BUDGET_SEC` (default 180) and `PPT_RENDER_BUDGET_SEC` (default 300), keeping the pipeline inside a 900-second harness budget even if a tool stalls. If `environment/resources.yaml` is present, its renderer hints are recorded in `resources_detected.json` and used before PATH discovery. Authored figure paths must resolve under the input/work/source roots; set `PPT_ALLOW_EXTERNAL_FIGURES=1` only when a trusted caller intentionally supplies an external path.

## Quick start

For best slide quality, use the authoring workflow (one or two model turns for content judgment, deterministic build/verify):

```bash
python /skills/weekly-skill/scripts/prepare_authoring_packet.py --input /input --work /app/work --max-total-chars 30000
# Agent reads /app/work/authoring_packet.json and writes /app/work/slide-workorder.json
python /skills/weekly-skill/scripts/validate_workorder.py --workorder /app/work/slide-workorder.json --source-index /app/work/source_index.json --spec /app/work/case_contract.json
python /skills/weekly-skill/scripts/run_pipeline.py --input /input --workorder /app/work/slide-workorder.json --output /app/output --work /app/work
python /skills/weekly-skill/scripts/review_report.py --output /app/output
```

Fast deterministic baseline (good for small edits or tight budgets):

```bash
python /skills/weekly-skill/scripts/check_env.py

python /skills/weekly-skill/scripts/run_pipeline.py \
  --input /input \
  --output /app/output \
  --work /app/work
```

Common overrides:

```bash
--case /input/case.json
--task /input/task.md
--template /input/target-template.pptx
--deck /input/starting-deck.pptx
--mode auto|generate|edit
--workorder /app/work/slide-workorder.json
--slide-count 8
--language auto|en|zh
```

The evidence quote must remain verbatim; authored claims may be concise paraphrases/translations if numbers, direction and negation stay faithful. A workorder can also carry `edited_claims` entries (new claim/bullets/notes + verbatim evidence) for edit-mode semantic rewrites; they are converted to ops and rechecked after build. Use `--max-total-chars` (default 30000) on the packet command to keep long PDFs within the model context budget; truncation is reported in `packet_truncated` / `omitted_sections`.

## Directory layout

```text
submission/
├── SKILL.md                      # Skill instructions and hard rules
├── README.md                     # This file
├── SUBMISSION.md                 # Challenge narrative (好任务/好作品/好效果)
├── GITHUB_URL.txt                # Public repository URL (first line)
├── requirements.txt
├── assets/
│   └── bare_pptx_parts.json      # text-only base OOXML package (fallback)
├── LICENSE
├── CHANGELOG.md
├── scripts/
│   ├── run_pipeline.py           # one-command orchestrator
│   ├── case_io.py                # input/constraint/contract discovery
│   ├── source_extract.py         # PDF/DOCX/CSV/XLSX/MD/images + PDF page crops
│   ├── planner.py                # extractive planner, doc-type roles + edit parser
│   ├── pptx_kit.py               # python-pptx generate/edit/diff helpers
│   ├── fallback_pptx.py          # stdlib OOXML fallback
│   ├── verify_export.py          # evidence, claim fidelity, numeric/table, deck consistency, render
│   ├── result_io.py              # result.json + output_contract mirroring
│   ├── page_gold.py              # runtime page-level gold standard JSON/Markdown
│   ├── resource_probe.py         # environment/resources.yaml discovery
│   ├── prepare_authoring_packet.py
│   ├── validate_workorder.py
│   ├── review_report.py
│   ├── rollback.py               # restore a version snapshot
│   ├── check_env.py              # dependency report
│   ├── self_test.py              # shipped self-contained regression checks
│   ├── smoke_test.py             # synthetic local end-to-end test
│   └── benchmark_ab.py           # baseline-vs-Skill machine metric comparator
├── references/
│   ├── evidence-and-verification.md
│   ├── template-and-edit-rules.md
│   ├── workorder-schema.md
│   ├── authoring-playbook.md
│   ├── innovation-boundaries.md
│   ├── gain-measurement.md
│   ├── page-skeletons.md
│   └── failure-catalog.md
└── examples/
    ├── README.md
    ├── minimal_case.json
    ├── minimal_task.md
    ├── minimal_source.md
    ├── minimal_workorder.json
    ├── edit_ops_example.json
    ├── edited_claims_example.json
    └── page_gold_standard.md
```

## What it reads

- `case.json`: case id, task, constraints, `output_contract`, template/deck paths, optional ops.
- `task.md`: language, audience, slide count, edit requests, prohibitions.
- `*.pdf`, `*.docx`, `*.md`, `*.txt`, `*.csv`, `*.tsv`, `*.xlsx`, `*.json`: real materials.
- `*.png`, `*.jpg`, `*.tiff`, `*.svg`: real figure candidates; SVG is not inserted directly.
- `*.pptx`/`*.potx`: template (generate) or starting deck (edit), classified by case fields, filenames and task wording.

## What it produces (in `/app/output`)

- `presentation.pptx`: editable deck.
- `presentation.pdf` + `preview-XX.png`: real render when a renderer exists; otherwise a watermarked `layout_proxy_pdf` plus explicitly labelled Pillow previews. `render_status` and `preview_kind` always distinguish the two.
- `content_map.json`: per-slide claims, quotes, locators, verification flags.
- `page_gold_standard.json` / `page_gold_standard.md`: runtime page-level review sheet derived from this run's workorder, evidence, checks, render and final deck; includes per-slide expected claim/bullets/numbers/visuals/notes, evidence anchors, preview path and pass/warn/fail flags.
- `artifact_manifest.json`: checksums and sizes of real output files, plus `path_self_check` confirming every referenced path exists.
- `checks.json`: evidence, claim fidelity, per-slide numeric/table/chart audit, deck consistency, structural, render, template integrity and page-gold summary.
- `deck_consistency.json`: planned text vs actual PPTX snapshot.
- `review_report.json` / `review_report.md`: advisory quality flags and next actions.
- `result.json`: contract-facing result; mirrors every requested `output_contract` key, with `null_reasons` where no value exists; also exposes top-level `version_history`, `deck_diff`, `speaker_notes`, `ops`, `limitations`, `page_gold_standard`, `artifact_manifest`, `stage_timings`, `tool_versions`, `cache` and `warnings_summary`.
- `deck_diff.json`, `changes.md`, `change_log.json`, `version_history.json`, `versions/`.
- `speaker_notes.json`, `speaker_notes.md`, `plan.json`, `source_index.json`, `figure_index.json`, `build_report.json`, `run_log.md`.

## Design choices

- **Quality-first authoring, deterministic build:** the recommended path gives the Agent a compact packet and asks it to write a short one-claim-per-slide workorder; extraction, construction, evidence/numeric checks, versioning and export remain deterministic. The one-command extractive baseline is the fallback for small edits or tight budgets.
- **Evidence-first, controlled paraphrase allowed:** evidence quotes are always verbatim source sentences; slide claims/bullets may be shortened, paraphrased, translated or audience-adapted by an Agent, while numeric, direction and negation fidelity are verified. The deterministic planner remains extractive by default.
- **Content contract:** each slide's numbers are checked only against its own evidence quotes/locators and metadata; table cells and chart values are checked against the cited real source table; actual built PPTX text is compared back to the plan.
- **Layout hygiene:** claim-derived titles are trimmed at clause boundaries, and structural checks flag text overflow, overlapping text boxes, tiny non-title text, out-of-bounds shapes and distorted images without pretending to be a real Office render.
- **Doc-type adaptation:** review/survey and theory papers get different slide-role sequences from empirical papers; titles avoid journal headers and figure captions.
- **Real figures only:** embedded/input images reveal captions and locators; vector/multi-panel figures are saved as clearly labelled real PDF page crops (`kind=page_crop`) with PyMuPDF when available and a Poppler-only fallback (`pdftotext -bbox-layout` + `pdftoppm` + Pillow) otherwise; DOCX embedded images are mapped to nearby captions. Never redrawn.
- **Schema-aware contract:** `result.json` mirrors every contract key, validates nested required keys, basic types, `oneOf`/`anyOf`/`allOf`, patterns, length/number/item bounds, `const` and `additionalProperties:false` in `contract_validation`, and never silently drops unanswerable fields.
- **Runtime page gold:** every run generates `page_gold_standard.json`/`.md` from actual artifacts, not from a prewritten answer; the sheet is a review aid and is explicitly not an official score.
- **Actionable self-review:** `review_report.json` flags carry a specific `fix` string and `next_actions`, while remaining advisory rather than an official score. New checks cover generic/long titles, excessive bullets, missing notes, dense tables and missing chart axes.
- **Runtime discipline:** OCR and renderer attempts have total time budgets; `resources.yaml` hints are discovered when available; OCR/renderer gaps stay explicit. `stage_timings`, `tool_versions`, `renderer_attempts`, cache hit/miss reason and `warnings_summary` are recorded for independent reruns.
- **Semantic edit ops:** in addition to titles/bullets/notes/images/slides, edits support `set_claim`, `delete_bullet`, `compress_slide`, `insert_slide`, `replace_image`, `reorder_slides`, `translate_slide`, `adapt_audience`, multi-slide ranges and whole-deck replacement; ambiguous or unauthored translation/audience clauses remain in `ops_unparsed` as `requires_authored_rewrite`.
- **Layout inheritance:** generate mode opens the provided template, removes only example slides, and keeps masters/layouts/theme unchanged. Integrity is checked at the XML-part hash level.
- **Part-level editing:** edit mode copies the starting deck and changes only requested shapes/slides; a before/after snapshot produces the per-slide diff. Operations that cannot be matched are recorded rather than guessed.
- **Honest export:** Office/PDF rendering is verified; without it the result is `partial` and previews are labelled proxies. Structural, evidence and numeric checks remain available.
- **Versioned:** every run writes version snapshots and a rollback command; `rollback.py` verifies the restored file hash.
- **Optional native table or chart:** when the source is tabular or the task mentions a table, a conservative 2-6 column table is bound to a visual-free content slide; rows come from the extracted source table, with truncation stated. When the task asks for a chart/plot and the table has numeric columns, the planner binds a native editable column/line/pie chart with axis/unit metadata and audits every plotted value against that table.
- **Source extraction cache:** `source_index.json`/`figure_index.json` are reused when the content + extractor-version/options fingerprint matches; `--no-reuse-extraction` forces a fresh pass. Change the workorder and rebuild without re-running PDF OCR/table extraction. Cache hit/miss and extractor options are exposed in `result.json.cache`.
- **Template robustness and theme observability:** template slot inventory, theme fonts/colors/sizes and `template_fallback` are reported in build/check/result records; a corrupt template triggers a clean-deck fallback with an explicit warning.
- **Verification depth:** numeric audit canonicalizes comma/percent/parenthetical forms; claim fidelity also warns on changed units, association-to-causation strengthening and stronger modality; PDF table chunks merge across adjacent pages and drop caption/source chrome rows; source text is scanned for prompt-injection-like instructions without altering evidence.
- **Fallback parity:** the stdlib fallback preserves template parts, native tables, images, notes and edit operations; if a bound chart reaches the fallback, it is emitted as a native data table with an explicit `chart_downgraded_to_table_in_fallback` warning. Some newer edit/semantic diagnostics are python-pptx-only and are labelled by the engine field.

## Local tests

The included synthetic test is self-contained and does not use any official benchmark case:

```bash
python scripts/smoke_test.py --root /tmp/ppt-smoke
```

It covers template-based generation, figure insertion, edit operations, diff, rollback and bare fallback. The shipped `scripts/self_test.py` adds fast checks for edit-op parsing (including insert/replace-image/requires-authored branches), claim-informed titles/notes, claim numeric/direction/unit/modality fidelity, per-slide numeric audit, table-cell audit, native chart binding/value audit, `edited_claims`, packet caps, extended contract-schema validation, runtime page-gold generation, proxy PDF/watermarked preview and a fake Office renderer path; `python scripts/self_test.py --full` also runs the synthetic smoke test. `scripts/benchmark_ab.py` compares two output directories on machine metrics (including page-gold, artifact, cache, render and edit-diff fields) without inventing a quality score. See `SUBMISSION.md` for local test results and limitations.

## Rollback

```bash
python scripts/rollback.py \
  --version-history /app/output/version_history.json \
  --version v001_start \
  --target /app/output/restored.pptx
```

## Limits

- OCR and PDF table/layout extraction depend on the host tools and source quality; vector figure page crops use PyMuPDF or the Poppler fallback (`pdftotext`/`pdftoppm` + Pillow), otherwise embedded-raster extraction remains. The `pdftotext -layout` table fallback is heuristic; use pdfplumber or verify table cells when tables are central. XLSX extraction uses openpyxl when installed and a native OOXML XML fallback (shared/inline strings, multiple sheets, merged headers) otherwise.
- The deterministic planner is a conservative baseline; authoring a better `slide-workorder.json` via `authoring_packet.json` and rerunning is the intended way to improve narrative/audience/language quality without relaxing evidence checks.
- The advisory review report is heuristic and may flag false positives; official scoring happens only on the platform.
- No new statistics or plots are invented. Only supplied results and real images/tables/page crops are used.
