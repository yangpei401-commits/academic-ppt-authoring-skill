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
| `planning` | object | planner metadata/warnings |

## Slide fields

| Field | Type | Meaning |
|---|---|---|
| `id` | string | `S1`, `S2`, ... |
| `role` | string | `title`, `background`, `question`, `aim`, `methods`, `result`, `evidence`, `limitation`, `conclusion`, `sources` |
| `title` | string | slide title |
| `subtitle` | string | title-slide subtitle |
| `claim` | string | one-sentence takeaway, normally a verbatim source sentence |
| `bullets` | list[string] | support bullets, verbatim source sentences |
| `evidence` | list[object] | quote/locator items; see below |
| `figure` | object/null | real figure metadata |
| `table` | object/null | real source table metadata |
| `notes` | string | speaker notes |
| `layout_hint` | string | `title`, `content`, `figure`, `table` |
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

`role` is `claim` or `support`. Quotes should be copied exactly from extracted text; truncation should use `…` only at sentence-level boundaries and the full quote should stay in the evidence map where possible.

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

Only real files are inserted. `confidence` and overlap matching are recorded by the planner; low-confidence candidates are not forced onto slides.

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

Tables are copied from the extracted source table. Auto-planning binds one only when the source is tabular or the task mentions a table, and limits it to 2-6 columns and 10 rows.

## Edit op object

Every op has `op` (or alias `operation`/`action`/`type`) and `slide` (1-based). See `template-and-edit-rules.md` for the field table and semantics.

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

`contract_fields` records how each key was mapped and its type; null values have a reason in `null_reasons`.
