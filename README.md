# Academic PPT Authoring Skill

A reusable, deterministic Skill for evidence-traceable academic slide generation and part-level editing. It reads the actual paper/materials, template or starting deck, produces an editable `.pptx`, and writes a verifiable evidence map, numeric audit, speaker notes, slide diff, version history and `result.json`.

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

Without a renderer, the output has clearly labelled Pillow layout-proxy previews, `render_status=proxy_only`, and `status=partial`; no PDF is claimed. `office-render`-style commands that return page images are accepted; when Pillow is available the Skill assembles `presentation.pdf` from those real rendered page images and records `pdf_assembled_from_real_office_rendered_images`.

## Quick start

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
├── scripts/
│   ├── run_pipeline.py           # one-command orchestrator
│   ├── case_io.py                # input/constraint/contract discovery
│   ├── source_extract.py         # PDF/DOCX/CSV/XLSX/MD/images extraction
│   ├── planner.py                # deterministic extractive planner + edit parser
│   ├── pptx_kit.py               # python-pptx generate/edit/diff helpers
│   ├── fallback_pptx.py          # stdlib OOXML fallback
│   ├── verify_export.py          # evidence, numeric, structural checks + render
│   ├── result_io.py              # result.json + output_contract mirroring
│   ├── rollback.py               # restore a version snapshot
│   ├── check_env.py              # dependency report
│   └── smoke_test.py             # synthetic local end-to-end test
├── references/
│   ├── evidence-and-verification.md
│   ├── template-and-edit-rules.md
│   ├── workorder-schema.md
│   └── failure-catalog.md
└── examples/
    ├── README.md
    ├── minimal_case.json
    ├── minimal_task.md
    ├── minimal_source.md
    └── minimal_workorder.json
```

## What it reads

- `case.json`: case id, task, constraints, `output_contract`, template/deck paths, optional ops.
- `task.md`: language, audience, slide count, edit requests, prohibitions.
- `*.pdf`, `*.docx`, `*.md`, `*.txt`, `*.csv`, `*.tsv`, `*.xlsx`, `*.json`: real materials.
- `*.png`, `*.jpg`, `*.tiff`, `*.svg`: real figure candidates; SVG is not inserted directly.
- `*.pptx`/`*.potx`: template (generate) or starting deck (edit), classified by case fields, filenames and task wording.

## What it produces (in `/app/output`)

- `presentation.pptx`: editable deck.
- `presentation.pdf` + `preview-XX.png`: real render when a renderer exists; otherwise `layout_proxy_XX.png` with explicit labelling.
- `content_map.json`: per-slide claims, quotes, locators, verification flags.
- `checks.json`: evidence, numeric audit, structural checks, render and template integrity.
- `result.json`: contract-facing result; mirrors every requested `output_contract` key, with `null_reasons` where no value exists.
- `deck_diff.json`, `changes.md`, `change_log.json`, `version_history.json`, `versions/`.
- `speaker_notes.json`, `speaker_notes.md`, `plan.json`, `source_index.json`, `figure_index.json`, `build_report.json`, `run_log.md`.

## Design choices

- **Extractive, not generative:** claims and bullets are verbatim source sentences; numeric tokens stay as written. Unmatched sentences are not paraphrased into new claims.
- **Layout inheritance:** generate mode opens the provided template, removes only example slides, and keeps masters/layouts/theme unchanged. Integrity is checked at the XML-part hash level.
- **Part-level editing:** edit mode copies the starting deck and changes only requested shapes/slides; a before/after snapshot produces the per-slide diff. Operations that cannot be matched are recorded rather than guessed.
- **Honest export:** Office/PDF rendering is verified; without it the result is `partial` and previews are labelled proxies. Structural, evidence and numeric checks remain available.
- **Versioned:** every run writes version snapshots and a rollback command; `rollback.py` verifies the restored file hash.
- **Optional native table:** when the source is tabular or the task mentions a table, one conservative 2-6 column table is bound to a content slide; rows come from the extracted source table, with truncation stated.

## Local tests

The included synthetic test is self-contained and does not use any official benchmark case:

```bash
python scripts/smoke_test.py --root /tmp/ppt-smoke
```

It covers template-based generation, figure insertion, edit operations, diff, rollback and bare fallback. See `SUBMISSION.md` for the local test results and limitations.

## Rollback

```bash
python scripts/rollback.py \
  --version-history /app/output/version_history.json \
  --version v001_start \
  --target /app/output/restored.pptx
```

## Limits

- OCR and PDF table/layout extraction depend on the host tools and source quality.
- The deterministic planner is a conservative baseline; authoring a better `slide-workorder.json` and rerunning is the intended way to improve narrative quality without relaxing evidence checks.
- No new statistics or plots are invented. Only supplied results and real images/tables are used.
