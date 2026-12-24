# <Title> — Team A

**Repo:** <GitHub URL> · **Commit:** `<40-char SHA>` · **Model:** `google-cloud/<id>` · **Judge:** <judge model>

<!-- Total ≤ 2,000 words. Each section has one owner; keep to its word budget. -->

## Headline (~100 words) — owner: Gazal (P10)
Team A developed an improved single-agent engineering harness designed to produce more reliable and verifiable engineering deliverables. Building on the baseline, we introduced structured task planning, discipline-specific engineering checks, smarter verification with targeted corrections, and final deliverable validation. These improvements aim to make the agent's workflow more systematic, reduce avoidable errors, and ensure that generated outputs meet task requirements. Our approach focuses on strengthening the existing agent through targeted improvements rather than adding unnecessary multi-agent complexity. Controlled evaluations are used to assess the impact of these changes on task performance, efficiency, and output quality.

## Architecture + Fig 1 (~250 words) — owner: Piyush (P1)

Our harness is one agent wrapped in fixed code. The model makes the engineering decisions; ordinary Python handles everything that must never fail (Fig 1).

**1. Set up.** `serve.py` receives the task over a WebSocket. Before the first model call, code extracts the deliverable paths from the instruction, detects the discipline, and adds the matching engineering checklist to the prompt.

**2. Agent loop.** The model plans, calls a tool, reads the result and repeats. Tools fall into three groups:
- **Read:** PDF, Office, CAD/BIM and image files, with OCR for scanned drawings.
- **Compute:** bash, Python, unit conversion and IFC model queries, so numbers come from code rather than mental arithmetic.
- **Write:** Word, Excel, PDF and IFC files generated from Markdown.

Files are parsed in our container, so the task container needs none of our libraries. Task-specific apps are reached through MCP.

**3. Verify and fix.** Code checks that every requested file exists, opens and is named in the summary. Problems go back to the same agent for up to two rounds.

Three rules protect a run that could last six hours. Rate limits and server errors are retried, but malformed requests are not, because they count against us. When the conversation outgrows the model's window, older tool results are shortened first. The last four minutes are reserved for a summary, so a slow task still ends with `done`; one that sends neither `done` nor `error` scores zero.

We chose one agent over several for lower cost and a single, readable trajectory. The weak point is step 3: it proves that files exist, not that they are right. In our first baseline, `wind-diaphragm-shear` delivered all five files and still scored 0.062.

![Fig 1: Team A architecture](fig1_architecture.png)
*Fig 1: One agent (orange) inside fixed code (blue). Code sets up the task, runs the tools and checks the files; only the loop calls the model.*

## Insight and failure analysis + Fig 3 (~500 words) — owner: Vansh (P8), with Roshni (P3)

Our main finding is that **delivering every file is not the same as solving the task**. The evidence is one real run, the three-task baseline of 15 December, plus a controlled test of the verifier. Our repository holds that run's scores but not its transcripts, so we cannot say which step went wrong.

**What failed.** All three tasks wrote every deliverable and ended normally, yet scored 0.062, 0.188 and 0.468 (Fig 3a). `wind-diaphragm-shear` is graded by code alone, so judge opinion cannot explain its 0.062: the files arrived, but their contents failed the checks. The six-hour clock was not the limit either: the runs ended after 216–984 seconds, under 5% of it. We did not record whether any reached our 400-turn cap.

**Why.** We see two causes in our own design:
- *Nothing tested the engineering.* The verifier looked at files, and the harness stops when it reports no issues, so a complete but wrong package passes. The weak development model probably contributed too; one run cannot separate the two.
- *The verifier had blind spots.* It did not recognise `.zip`, the format 12 of the 29 development tasks deliver, including two of our three. A missing archive would have gone unreported.

**What verification catches.** The current verifier looks inside files: it checks the members of archives, parses JSON and Python without running them, and reports blank documents. Each message names the file and the problem, and goes back to the agent to fix. Files the verifier cannot judge are only logged, so they never cost a fix round.

To measure this, we gave the baseline and current verifiers the same small files in seven formats, then broke them on purpose (Fig 3b). Of 25 missing, empty, truncated or blank files, the baseline verifier flagged 16 and the current one 24. The one miss was a CSV cut in half, which is still a readable CSV. Neither version flagged any of the seven valid files.

**What it cannot catch.** We also multiplied the design moment by ten in all seven formats. Both verifiers passed every file. Better file checks therefore close a real gap, but not the one that cost the baseline its points, since those files had all been delivered.

**Insights.**
1. "Delivered" and "correct" need separate checks, and we have automated only the first.
2. A verifier should say what it did not check; ours missed archives silently.
3. With over 95% of the time unused, there is room for a second, independent calculation.

**Limitations.** Three tasks, run once each on a development-only model, cannot support general claims. We designed the faults ourselves, so 24 of 25 describes that test, not how often real agents make such mistakes. We have not re-run the tasks with the current verifier, so **we claim no score improvement**. The next step is to re-run the agent's own calculation scripts and compare their results with the delivered numbers.

![Fig 3: Baseline scores and verifier fault injection](fig3_failure_analysis.png)
*Fig 3: (a) Each baseline task delivered every file, yet none scored above 0.47. (b) The current verifier flags more broken files than the baseline one, but neither notices a wrong number.*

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
