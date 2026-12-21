# Slide workorder schema (`slide-workorder/v1`)

The workorder is a deterministic recipe. `run_pipeline.py` can load one from `--workorder`, `/input/artifacts/slide-workorder.json`, `/input/slide-workorder.json`, or `/app/work/slide-workorder.json`; otherwise it builds one with `planner.auto_plan()`.

## Top-level fields

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | string | `slide-workorder/v1` |
| `case_id` | string | copied from case |
| `mode` | `generate` / `edit` | build mode |
| `language` | `en` / `zh` / tag | labels and notes language |
| `title`, `audience` | string | deck metadata |
| `slide_count` | int | requested count |
| `slide_count_exact` | bool | if true, pad/trim to count |
| `slides` | list | ordered slide plans |
| `ops` | list | edit operations (edit mode) |
| `ops_unparsed` | list | natural-language clauses not executed |
| `edited_claims` | list | edit-mode semantic rewrite entries (`slide`, `claim`, `bullets`, `notes`, `evidence`); converted to ops then re-verified |
| `planning` | object | planner metadata/warnings |

## Slide fields

| Field | Type | Meaning |
|---|---|---|
| `id` | string | `S1`, `S2`, ... |
| `role` | string | `title`, `background`, `question`, `aim`, `methods`, `result`, `landscape`, `theme`, `evidence`, `limitation`, `conclusion`, `sources` |
| `title` | string | slide title |
| `subtitle` | string | title-slide subtitle |
| `claim` | string | one-sentence takeaway; may be a concise paraphrase/translation of its evidence quote if numbers, direction and negation stay faithful |
| `bullets` | list[string] | support bullets; verbatim or controlled paraphrase with the same fidelity rule |
| `evidence` | list[object] | quote/locator items; see below |
| `figure` | object/null | real figure metadata |
| `table` | object/null | real source table metadata |
| `chart` | object/null | native editable chart from a real source table; see below |
| `notes` | string | speaker notes |
| `layout_hint` | string | `title`, `content`, `figure`, `table`, `chart` |
| `evidence_optional` | bool | title/source/appendix slides may have no evidence |

## Evidence item

```json
{
  "source_id": "paper-p1-01",
  "locator": "p.1 ¶1 §Abstract",
  "quote": "Verbatim source sentence.",
  "role": "claim"
}
```

`role` is `claim` or `support`. Quotes must be copied exactly from extracted text; truncation should use `…` only at sentence-level boundaries and the full quote should stay in the evidence map where possible. The `claim` value on the slide may be shortened, paraphrased, translated or audience-adapted, but its numbers, increase/decrease direction and negation are checked against the `claim` evidence quote; `validate_workorder.py` reports failures before building.

## Figure object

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

Only real files are inserted. `kind` may be `raster` (embedded/input image), `docx_image` (extracted DOCX media), or `page_crop` (labelled real PDF page crop produced by PyMuPDF or Poppler for vector/multi-panel figures). `confidence` and overlap matching are recorded by the planner; low-confidence candidates are not forced onto slides. Figure locators are checked against label/caption text on the cited page when page chunks exist.

## Table object

```json
{
  "table_id": "metrics-table1",
  "source_id": "metrics",
  "locator": "rows 1-4",
  "caption": "metrics — rows 1-4",
  "rows": [["Method", "Accuracy (%)"], ["Baseline", "78.4"]],
  "truncated": false
}
```

Tables are copied from the extracted source table. Auto-planning binds one only when the source is tabular or the task mentions a table, and limits it to 2-6 columns and 10 rows. `numeric_audit` verifies every non-empty table cell against real source table cells (not just prose text); fabricated cells are errors.

## Chart object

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
    {"name": "Control", "values": [10.0, 12.5, 15.0], "values_raw": ["10.0", "12.5", "15.0"]}
  ],
  "truncated": false,
  "data_binding": {"source_table_id": "data-table1", "category_column": "Year", "value_columns": ["Control"]}
}
```

A chart is emitted only from numeric columns of a real extracted source table (CSV/XLSX/DOCX/PDF table); `kind` is `column`, `bar` or `line`. Auto-planning adds it only when the task mentions chart/plot and the table qualifies. `validate_workorder.py` checks the categories/series shape, and `numeric_audit` checks every plotted value against the cited source table (`chart_value_not_in_source_table`). In the stdlib fallback only, the chart is preserved as a native data table and `chart_downgraded_to_table_in_fallback` is recorded.

## Edit op object

Every op has `op` (or alias `operation`/`action`/`type`) and `slide` (1-based), except whole-deck `replace_text` with `"scope": "all"`. `slide` may be a list such as `[2,3]` for range-safe content ops. See `template-and-edit-rules.md` for the field table and semantics; new semantic ops are `set_claim`, `delete_bullet` and `compress_slide`.

## `edited_claims` (edit mode)

When rewriting existing slides semantically, supply explicit evidence per changed slide:

```json
{
  "slide": 4,
  "claim": "Structured condition: primary endpoint +18.5% vs +7.2% in control.",
  "bullets": ["Optional support bullet with a verbatim quote."],
  "notes": "Optional speaker note.",
  "evidence": [
    {"source_id": "source_note", "locator": "¶4 §Results", "quote": "Exact source sentence.", "role": "claim"}
  ]
}
```

The pipeline generates `set_bullets`/`set_claim`/`set_title`/`set_notes` ops and verifies evidence, claim numeric/direction/negation fidelity, per-slide numeric audit (only against these evidence quotes/locators) and final-deck consistency. `validate_workorder.py` runs the same checks before build.

## Figure media paths

Authored figure paths must exist and resolve under the input directory, work directory, source-file parents or template/deck parents. `validate_workorder.py` reports `figure_path_outside_allowed_roots`; set `PPT_ALLOW_EXTERNAL_FIGURES=1` only for a trusted caller deliberately using an external figure.

## Contract mapping

If `case.json` provides `output_contract` (list, dict, schema, or comma/newline string), the result writer mirrors every key with a sensible value:

- `status` -> run status,
- `editable_source` / `presentation_deck` -> path to `presentation.pptx`,
- `export_artifact` -> path to real PDF or `null`,
- `content_map` / `evidence_map` -> path or object,
- `compliance_checks` -> checks object,
- `exceptions` -> list of human-readable exceptions,
- `uncertainty` -> list of caveats,
- paths/diffs/notes/versions -> corresponding artifact.

`contract_fields` records how each key was mapped and its type; null values have a reason in `null_reasons`. `contract_validation` additionally checks top-level/nested JSON-schema `type`, `required`, `enum` and basic item types against the mirrored result; mismatches are reported in checks/exceptions and downgrade an otherwise complete run to `partial`.
