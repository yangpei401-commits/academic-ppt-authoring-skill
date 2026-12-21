# Agent authoring playbook

Use this playbook when the deterministic baseline is too mechanical, or when the task asks for a specific audience, language, compression level or narrative emphasis. The Skill is still responsible for provenance: you author **slide wording**, while `evidence.quote` stays a verbatim source sentence.

## 1. Prepare a compact packet

```bash
python scripts/prepare_authoring_packet.py \
  --input /input --work /app/work
```

Read `/app/work/authoring_packet.json` and check `packet_stats` / `packet_truncated`: for long papers the packet command caps total chunk characters (default 30000) and lists `omitted_sections`; use `source_index.json` for evidence in omitted sections instead of inventing text.

- `task`: slide count, audience, language, constraints, output contract keys;
- `documents`: extracted source files and title candidates;
- `chunks`: source chunks with `source_id`, `locator`, `section`, `text`;
- `tables` and `figures`: only these real objects may appear on slides; a chart must be copied from a table's numeric columns;
- `instructions.hard_rules` and `workorder_skeleton`.

## 2. Author `slide-workorder.json`

Keep the schema in `references/workorder-schema.md`. For every content slide:

1. Choose one defensible `claim`; make the slide title a short claim-like noun phrase (about 10 English words or 18 Chinese characters at most), not a generic "Key finding" label or a full paragraph.
2. Attach at least one evidence item. `evidence.quote` must be copied exactly from a packet chunk (or an existing `source_index.json` chunk); keep its `source_id` and `locator`.
3. You may shorten, paraphrase, translate or adapt the claim/bullets to the audience, but:
   - do not change numbers, units or rounding;
   - do not flip increase/decrease or comparison direction;
   - do not add or drop negation/limitation relative to the quote;
   - do not introduce new entities, citations or conclusions.
4. Keep 2–3 short support bullets where the source supports them (one clear claim and a real figure/table beat a wall of text); do not pad with unrelated sentences just to reach a count.
5. Use `role` values adapted to the paper type: `background`, `landscape`, `theme`, `methods`, `result`, `limitation`, `conclusion`; `title` and `sources` may set `evidence_optional: true`.
6. Figures must reference a packet figure `path`; tables must copy `rows` from a packet table. A native chart must use `table_id`, `categories` and `series` from a packet table with numeric columns (column, bar or line). Never draw or invent a figure/table/chart.
7. Use `references/page-skeletons.md` to check page role, evidence density and the page-by-page delivery checklist before finalizing.

## 3. Validate before building

```bash
python scripts/validate_workorder.py \
  --workorder /app/work/slide-workorder.json \
  --source-index /app/work/source_index.json \
  --spec /app/work/case_contract.json
```

The validator reports exact quote mismatches, numeric/direction/negation fidelity errors, per-slide numeric errors, fabricated table cells/chart values and missing figure paths. Fix errors before building; warnings are advisory.

## 4. Build and review

```bash
python scripts/run_pipeline.py \
  --input /input --workorder /app/work/slide-workorder.json \
  --output /app/output --work /app/work

python scripts/review_report.py --output /app/output
```

Inspect `review_report.md`, `checks.json`, `page_gold_standard.md` and `content_map.json`. The runtime page gold sheet is generated from this run's workorder, evidence, checks and deck snapshot; if the report flags long/dense claims or unused figures/tables, revise the workorder and rerun. Never silently relax verification to clear a flag. Use `examples/page_gold_standard.md` as an illustrative checklist, distinct from the runtime `page_gold_standard.json`/`.md` (neither is an official score).

## Targeted semantic edits

For edit mode, prefer explicit ops over guessing:

- `set_claim` with `text` and optional `evidence` metadata (`source_id`, `locator`, `quote`) for one slide's main claim;
- `set_bullets` / `delete_bullet` / `compress_slide` for density;
- `set_title` / `set_subtitle` / `set_notes` / `replace_text` for framing.

Whole-deck audience/language rewriting is best done by authoring a fresh generate workorder from the same source packet when the task allows regenerating, or by per-slide `set_claim`/`set_bullets`/`set_notes` ops when the starting deck structure must be preserved. Record the evidence quote for each changed claim so the fidelity check has something to verify.

For edit-mode semantic rewrites, prefer an `edited_claims` list in the workorder: each entry names the target `slide`, new `claim`/`bullets`/`notes`, and verbatim `evidence`. The pipeline generates and executes the corresponding ops, then checks evidence, claim fidelity, numeric audit and actual-deck consistency against the final PPTX. `validate_workorder.py` checks the same entries before building.

## Example: paraphrase that passes

- Source quote: `The structured condition improved the primary endpoint by 18.5%, whereas the control condition improved by 7.2%.`
- Passing claim: `Structured condition: +18.5% on the primary endpoint vs +7.2% in control.`
- Failing claim: `Structured condition: +19.5% on the primary endpoint vs +7.2% in control.` (number changed)
- Failing claim: `Structured condition reduced the primary endpoint by 18.5% vs 7.2% in control.` (direction flipped)

## Translation note

Translation into another language is allowed when numbers and direction/negation are preserved. Keep the evidence quote in the source language; do not translate the quote itself unless the packet contains a verbatim translated chunk.
