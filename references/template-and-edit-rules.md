# Template, edit, diff and version rules

## Generate mode

1. Open the provided `.pptx` template with `python-pptx` (or the standard-library fallback).
2. Record hashes of `ppt/slideMasters/`, `ppt/slideLayouts/` and `ppt/theme/` XML parts.
3. Delete only the template's example slides and their relationships. Do not delete or rewrite masters, layouts or themes.
4. Add slides using the template's layouts chosen by role (`title`, `content`, `figure`, `table`).
5. Populate title/body placeholders where available, including name-based slots (`Title`, `Subtitle`, `Content`, `Body`) when a template uses nonstandard placeholder types; explicit text boxes only when the layout lacks them.
6. Add real figures, real tables or native charts, evidence markers, slide numbers, optional footer and speaker notes.
7. Recompute package hashes and compare. A notes-master theme added by `python-pptx` (for example `ppt/theme/theme2.xml`) is allowed; changed/removed original parts or added master/layout parts mark template integrity as changed.

If no template is supplied and the task/case does not request one, a bare 16:9 deck is valid; `template_missing_using_bare_16x9_deck` may be logged as build provenance but is not treated as a missing requirement. If a template is requested but absent, the same warning is recorded and `partial_reasons` includes `template_missing` / `template_missing_fallback`; template inheritance is reported as unverified.

## Edit mode

- Copy the starting deck to `output/presentation.pptx`; never overwrite the input.
- Normalize structured ops (`case.json` `ops`/`edit_ops`/`operations`/`edits`) and conservatively parse numbered natural-language clauses from `task.md`.
- Execute only recognized operations. Keep unparsed clauses in `ops_unparsed` and report them in `result.json` and `changes.md`.
- Preserve unrelated shapes, text, layout, notes and images.
- After edits, snapshot the deck and compare with the pre-edit snapshot.

Supported operations:

| op | Fields | Effect |
|---|---|---|
| `set_title` | `slide`, `text` | Replace title text, keeping the title shape |
| `set_subtitle` | `slide`, `text` | Replace subtitle placeholder text |
| `set_claim` | `slide`, `text`, optional `evidence` | Replace the main claim (first body paragraph) while keeping its formatting; authored claims may paraphrase only with verifiable evidence |
| `replace_text` | `slide` or `scope:"all"`, `find`, `replace`, optional `case_insensitive` | Replace within existing paragraphs, preserving first-run formatting |
| `set_bullets` | `slide`, `bullets` | Replace body paragraph list with bullets (with claim preserved if present) |
| `append_bullets` | `slide`, `bullets` | Append bullet paragraphs to the body shape |
| `delete_bullet` | `slide`, `index` or `text` | Delete one bullet paragraph without touching other content |
| `compress_slide` | `slide`, optional `max_bullets` (default 2), optional `max_chars` | Deterministically drop excess bullets and optionally truncate the claim; records removed/truncated counts |
| `set_notes` | `slide`, `text` | Replace speaker notes |
| `add_notes` | `slide`, `text` | Append to existing speaker notes |
| `delete_slide` | `slide` | Remove slide from presentation, drop its relationship/parts |
| `move_slide` | `slide`, `to` | Move a slide to a new 1-based position |
| `duplicate_slide` | `slide`, optional `to` | Duplicate slide and its notes; insert after source by default |
| `insert_slide` | `after`/`to`/`slide`, `title`, `claim`, `bullets`, `notes`, optional `figure` | Insert a new slide |
| `replace_image` | `slide`, `path` | Replace the first picture on the slide and aspect-fit the frame |

- Supported operations:

A `slide` value may be a list like `[2,3]` (or a natural-language range like "slides 2-4") for range-safe content ops; structural ops (`delete_slide`, `move_slide`, `duplicate_slide`) require a single slide. `replace_text` with `"scope": "all"` applies across the whole deck.

Natural-language semantic requests (compress/expand, audience change, translation) cannot be safely invented by regex. Use the authoring workflow: `prepare_authoring_packet.py` -> Agent writes concise claims/bullets with verbatim evidence quotes -> `validate_workorder.py` -> `run_pipeline.py`; or use `set_claim` with explicit evidence metadata for targeted edits. For multiple edit-mode rewrites, an `edited_claims` list is converted to `set_bullets`/`set_claim`/`set_title`/`set_notes` and verified against the final deck.

## Diff

`snapshot_deck()` records per-slide `title`, joined text, notes, image hashes, XML hash and content signature. Matching order:

1. identical XML hash,
2. identical content signature,
3. same non-empty title,
4. same position (title/body-only modification).

`deck_diff.json` reports per-current-slide status `unchanged|modified|moved|added`, matched before-slide number, changed fields, before/after summaries, plus `removed_slides` and a summary count.

## Versions and rollback

- Generate mode writes `v001_final.pptx`.
- Edit mode writes `v001_start.pptx` (starting deck) and `v002_final.pptx`.
- `version_history.json` stores each version's id, path, parent, reason, slide count, SHA-256 and creation time.
- `rollback.py` copies the selected version to `--target`, verifies the SHA-256 and appends a line to `run_log.md` when available.
- If the edit build raises while applying ops, the output is restored from the starting deck and the build warning `edit_aborted_restored_starting_deck:<error>` is recorded instead of shipping a half-edited file.

```bash
python scripts/rollback.py \
  --version-history /app/output/version_history.json \
  --version v001_start \
  --target /app/output/restored.pptx
```
