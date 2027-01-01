# Human scoring guide: Freedback LLM outputs

For Sujay. This is the scoring pass no tranche has had yet: every
quality number in BUILD_REPORT.md so far is an automated proxy, and
the reports say so. Your scores are the first human judgment on what
the model actually produces, and the cutover decision rule in
TRANCHE6-PLAN.md depends on them.

## What you are scoring

`scoring-sheet.csv` holds the fixed eval prompt set (the original 12
held-out seed examples, the same prompts every tranche is measured
on) with the raw output each checkpoint produced for each prompt.
Raw means raw: nothing was repaired, filtered, or picked over. Most
outputs from the current checkpoints are bad, and the sheet does not
hide that.

## The columns

- `schema_valid_auto`: computed, not scored by you. "yes" only means
  the output is contract-shaped JSON. Tranche 3 and 4 proved a valid
  output can still be gibberish, so this column is context, not a
  score.
- `faithfulness_0_to_10`: does the output stay true to the feedback?
  10 = every task traces to something the feedback actually said, no
  invented features, no dropped issues. 5 = the main issue is there
  but tasks drift or invent details. 0 = the output is about
  something else, or is word salad.
- `usefulness_0_to_10`: could an engineer pick up these tasks and
  start work? 10 = clear titles, concrete descriptions, sensible
  acceptance criteria. 5 = directionally right but vague. 0 = nothing
  actionable.
- `notes`: anything else, in your words. Especially: did it ask a
  clarifying question where the feedback was genuinely ambiguous?

Score what is on the page, not what the model might do someday. A 0
with a note is more useful than a generous 4.

## The tranche 5 rows

The sheet includes a `tranche5-dev-gpu` block with the same 12
prompts and empty output cells. It fills in when the GPU training run
returns and its checkpoint is scored with the same generator script.
Score the tranche 3 block now if you want a baseline; the comparison
that matters for cutover is tranche 5 against these same prompts,
with these same anchors.
