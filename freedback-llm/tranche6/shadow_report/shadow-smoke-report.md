# Shadow-mode comparison report

Source log: `/home/hatch/workspace/freedback-integration/shadow-smoke.jsonl`

The served answer always came from the current production path; the Freedback model ran in shadow and was never served. Schema validity is shown next to the placeholder content-quality score because a schema-valid output can still be gibberish.

## Summary

- Records: 1
- Served by: current path (shadow mode) for all records
- Model status ok: 1
- Schema valid: 1 of 1 (100%)
- Failure kinds: none
- Mean model latency: 96,292.2 ms
- Mean placeholder quality (records with output): 0.497 of 1.0

## Calls

### Call 1: 2026-12-20T05:20:39.443076+00:00

- Input: 'The export button silently fails for large projects and support has no workaround.' (82 chars, sha256 3e5951936517...)
- Source: e2e-shadow-smoke
- Served by: current_path (the current path's answer was served; the model output below was not)
- Model status: ok
- Schema valid: yes
- Latency: 96292.2 ms
- Placeholder quality: 0.497 (low_quality)

Model output (shadow only, never served):

```json
{
  "summary": "Fixes the delete the fers rends upder page, traildifferencess to every ne acces; Expil back gift ble-s.",
  "intent": "bug_report",
  "confidence": 0.77,
  "tasks": [
    {
      "title": "Expon-les",
      "description": "Require night mates, readmindrived time that shows hists, and add for version-s, and preview pies are explyment on the visible, and confirm completion warning ged scriblockable.",
      "type": "frontend",
      "priority": "high",
      "acceptance_criteria": [
        "Preview used"
      ],
      "clarifying_questions": []
    }
  ],
  "missing_information": [],
  "suggested_client_reply": "Thanks for flagging that. We will investigate and fix it, then confirm back to you."
}
```
