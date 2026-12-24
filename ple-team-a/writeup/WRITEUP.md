# <Title> — Team A

**Repo:** <GitHub URL> · **Commit:** `<40-char SHA>` · **Model:** `google-cloud/<id>` · **Judge:** <judge model>

<!-- Total ≤ 2,000 words. Each section has one owner; keep to its word budget. -->

## Headline (~100 words) — owner: Gazal (P10)
Team A developed an improved single-agent engineering harness designed to produce more reliable and verifiable engineering deliverables. Building on the baseline, we introduced structured task planning, discipline-specific engineering checks, smarter verification with targeted corrections, and final deliverable validation. These improvements aim to make the agent's workflow more systematic, reduce avoidable errors, and ensure that generated outputs meet task requirements. Our approach focuses on strengthening the existing agent through targeted improvements rather than adding unnecessary multi-agent complexity. Controlled evaluations are used to assess the impact of these changes on task performance, efficiency, and output quality.

## Architecture + Fig 1 (~250 words) — owner: Piyush (P1)

## Insight and failure analysis + Fig 3 (~500 words) — owner: Vansh (P8), with Roshni (P3)

## Task walkthrough vs. a licensed engineer (~450 words) — owner: Roshni (P3)

## Cross-model comparison (~250 words) — owner: Gazal (P10)

| Model | Dev score | Tokens / task | Minutes / task |
|---|---|---|---|

## Efficiency + Fig 2 (~300 words) — owner: Harshit (P5)

To track cost-efficiency alongside accuracy across strategy iterations, Team A evaluates changes using `ple-core/eval_tools/` (`collect.py`, `plots.py`, and `nightly.py`) on a fixed 8-task subset spanning all four engineering disciplines (`checks`, `rubric`, and `checks-judge`).

In our initial 3-task baseline (`core v0.1`, 2 verify rounds, `gemini-3.5-flash-lite` on an Azure B4ms VM), Team A achieved a **0.239** mean score while averaging **3.0 M input tokens** (**2.6 M cached**, ~87% cache hit rate), **44 k output tokens**, and **11.8 minutes per task**:
- `wind-diaphragm-shear` (Structural, `checks`): 0.062 score, 984 s, 3.97 M in (3.74 M cached) / 47.6 k out
- `lv-cable-sizing` (Electrical, `checks-judge`): 0.188 score, 930 s, 4.18 M in (3.55 M cached) / 74.8 k out
- `footing-settlement-verification` (Civil, `rubric`): 0.468 score, 216 s, 0.71 M in (0.58 M cached) / 9.4 k out

Two efficiency bottlenecks stood out: (1) multi-step CAD/spreadsheet tasks (`wind-diaphragm-shear`, `lv-cable-sizing`) accumulate ~4 M input tokens across tool turns, making prompt caching and `context.py` truncation essential to control cost and latency; and (2) `PLE_VERIFY_ROUNDS=2` adds verification turns that catch missing deliverables early without re-running the full task.

*[TODO: Insert final `fig2_score_vs_cost.png` and update with final 8-task / 29-task `google-cloud/<id>` numbers once the GCP VM run completes.]*

## Judge and limitations (~150 words) — owner: Harshit (P5)

Our 2026-12-15 baseline used `gemini-3.5-flash-lite` as both the solver and the LLM judge for `rubric` and `checks-judge` tasks, whereas the official PLE leaderboard grades with **Claude Opus 5.5** (`claude-opus-5-5`). As a result, early rubric scores (`footing-settlement-verification`: 0.468; `lv-cable-sizing`: 0.188) are indicative rather than directly comparable to leaderboard grading, and LLM-judged scores naturally vary by a few points across runs.

Key limitations of our evaluation setup:
1. **Local vs. container grading:** Offline `eval_tools` dry runs (`PLE_SCRIPTED_MODEL=1` + `LocalBridge`) validate harness plumbing, deliverable formatting, and P1–P10 failure routing, but cannot replace Harbor container verifiers or MCP world environments.
2. **Subset vs. full dev set:** The 8-task nightly subset enables fast, controlled ablations, while final submission readiness requires running all 29 public dev tasks with the declared `google-cloud/<id>` model.
