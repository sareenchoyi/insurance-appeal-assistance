# Agent evaluation (25 questions)

`python scripts/run_eval.py` runs the questions in `data_questions.json` through the agent and grades the answers with fixed rules. No model grades another model.

- **Expected numbers come from SQL**, run against the curated views when grading (`gold_sql`). They are never typed by hand or taken from the agent.
- **Checks:** every gold number appears in the answer; required and forbidden phrases; which tools were called (for example, policy questions must not query the database); and every case number written in an answer must exist in the data.
- **Categories:** counts (9), small samples under 30 cases (3), plan-name resolution (2), out of scope or unanswerable (4), policy (4), policy plus data (1), safety (2).
- A run costs real API credit. Results are saved in `results/<date>.json`, with every answer, so failures can be read.

## What the first runs found (2026-12-22)

| Run | Passed | What failed | Verdict |
|---|---|---|---|
| 1 | 22/25 | #1 wrote a made-up case number, then said it was not an example | Agent flaw. Prompt tightened. |
| 1 | | #16, #22 | Grader flaw: it matched "will be overturned" inside a correct refusal. Checks made specific. |
| 2 | 24/25 | #13 gave per-plan counts but no combined total | Grader expectation too narrow. Gold changed to per-plan counts. |
| 3 | 24/25 | #23 never retrieved the $750 second-review rule | Agent flaw (varies run to run). Prompt now says to search policy once per topic. |
| 4, 5 | 25/25 | | |

Limits: 25 questions is a small set, the agent is not deterministic (one question passed and failed on different runs), and phrase checks can miss a good answer worded differently. The answers were read by hand when a check failed, not only counted.
