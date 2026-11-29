# How the confidence score is calculated

The demo calculates confidence from evidence that the code can check, not from the
model's own rating. In an earlier evaluation Gemma rated wrong answers at 75–95% confidence,
so a model's self-reported confidence cannot be trusted. Code: `scoring.py`.

## Three steps

1. **The model names its evidence.** It lists the ids it relied on: learned knowledge items
   (`r…`), past orders and notes (`h…`) and installed equipment (`L…`), plus
   `missing_specs` and other possible readings. It gives no percentage.
2. **The code checks the evidence, and looks for evidence itself.** Cited ids must exist in the
   data; made-up ids are ignored. A knowledge item also counts when its quoted customer wording
   (for example 'the bakery line') is in the message, even if the model forgot to cite it. A past
   order also counts when the code finds one for this drive on this machine.
3. **A fixed formula adds up the points.** The result is shown between 10% and 100%.

Only knowledge that was in the prompt is scored, so the "without knowledge" reading never gets
points from knowledge the model did not see.

## Points

| Evidence | Points | Checked in code |
|---|---|---|
| Learned knowledge, confirmed | +40 | Approved, confirmed within the last 365 days, and relevant (below) |
| Learned knowledge, draft | +20 | Added by a covering colleague, not yet confirmed by the account manager |
| A contact's general habit | +20 at most | Knowledge items of type "habit", e.g. how Teemu writes |
| Learned knowledge, fading | +20 | Last confirmed more than 365 days ago |
| Learned knowledge, flagged | 0 | Waits for its owner's review |
| Past order backs the drive | +30 | A cited history entry, or one the code finds for this drive and machine |
| Nothing needed is missing | +20 | The model listed no missing specs |
| Each missing spec | −15 | At most 2 counted |
| Each other possible reading from the model | −15 | At most 2 counted. An accepted substitute for the chosen part (PD-FC-045 for PD-FC-040, from the catalogue) is the same reading and does not count |
| Knowledge points to a different line | −15 | The item names e.g. Line 4, the reading is about Line 1 |
| Nothing in the message points to the machine | −15 | The message names neither the machine nor its line, refers to none of its orders, and no knowledge item links the wording to it |

**Relevance.** A knowledge item with quoted customer wording counts only when that wording is in
the message. Items without quoted wording count when the model cites them. Only the strongest
knowledge item counts, so citing several does not add up.

**Doubt about the machine.** When nothing in the message points to the machine, the app also says
so under "Not sure about" and lists the other machines as possible readings. These code-added
readings are shown but not counted again in the score.

    score = min(100, max(10, K + H + C − 15 × (missing + other readings + conflicts + no link)))

K = knowledge points (40, 20 or 0), H = 30 if a past order backs the drive, C = 20 if nothing is missing.

## Bands

| Score | Band | What the specialist does |
|---|---|---|
| 80–100 | Proceed (green) | Act on the reading |
| 50–79 | Check with customer (orange) | Confirm by phone first |
| 10–49 | Questionable (red) | Do not act; clarify the request |

Without confirmed knowledge the score can reach at most 70 (a draft or habit, 20 + 30 + 20), and
without any learned knowledge at most 50. So a reading that the account manager has not confirmed
is never marked Proceed.

## Worked example: request 7

"The bakery line drive is acting up again, we need a spare."

| | Without Anna's knowledge | With Anna's knowledge |
|---|---|---|
| Reading | Line 1, PD-FC-110 (wrong) | Line 4, PD-FC-040 (right) |
| Learned knowledge | 0 | +40 (r005, its wording is in the message) |
| Past order | +30 (h4, the mixer order) | +30 (h10, the Line 4 order) |
| Nothing missing | +20 | +20 |
| Nothing in the message points to the machine | −15 (Line 1, mixer) | — |
| **Score** | **35% Questionable** | **90% Proceed** |

The score can be lower if the model lists missing specs or other readings of its own.

## Evaluation (29 Nov 2026)

Gemma (`google/gemma-4-e4b`), 7 fictional requests, 3 runs each, knowledge items r001–r007.
The right part was found for 4 of 7 requests without customer knowledge and 6 of 7 with it,
identically in all three runs. Every wrong answer scored 10–20% (Questionable).
File: `results/eval_20261129_142536.md`.

## Limitations

- The weights are hand-set starting values, not calibrated. Change them at the top of `scoring.py`.
- Relevance is checked with simple text rules (quoted wording, line numbers, part numbers), not by
  understanding the message.
- Next step: compare the scores with experienced specialists' judgements.
