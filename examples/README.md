# Minimal illustrative example

All files here are synthetic and clearly labelled **NOT real research**. They exist only to show the input/workorder shape; they are not an official benchmark case, not a prepared answer, and contain no real data.

Try it by copying the text inputs into a temporary input directory and running the pipeline:

```bash
mkdir -p /tmp/ppt-example/input /tmp/ppt-example/out /tmp/ppt-example/work
cp minimal_case.json /tmp/ppt-example/input/case.json
cp minimal_task.md /tmp/ppt-example/input/task.md
cp minimal_source.md /tmp/ppt-example/input/minimal_source.md
cp minimal_workorder.json /tmp/ppt-example/input/slide-workorder.json

python /skills/weekly-skill/scripts/run_pipeline.py \
  --input /tmp/ppt-example/input \
  --output /tmp/ppt-example/out \
  --work /tmp/ppt-example/work
```

Expected honest outcome with no template and no Office renderer: a valid 3-slide bare 16:9 deck, verified evidence, `status=partial` because previews are layout proxies (the task does not request a template, so absence of one is not treated as a missing requirement). With a real renderer and all checks passing, the same template-free recipe can complete.

The locators in `minimal_workorder.json` are illustrative; the verifier will match quotes against the extracted chunks and flag/correct locator mismatches in `content_map.json`.

`edit_ops_example.json` is an illustrative edit-mode op list (not tied to a real starting deck): it shows `set_claim`, `delete_bullet`, `compress_slide`, multi-slide/whole-deck replacement and notes updates. `edited_claims_example.json` shows the edit-mode semantic rewrite form: new claim/bullets/notes plus verbatim evidence, converted to ops and re-verified after build. For semantic audience/language rewrites, follow `references/authoring-playbook.md` and validate the authored workorder with `scripts/validate_workorder.py` before building.
