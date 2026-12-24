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

## Task walkthrough vs. a licensed engineer (~450 words) — owner: Roshni (P3)

## Cross-model comparison (~250 words) — owner: Gazal (P10)

| Model | Dev score | Tokens / task | Minutes / task |
|---|---|---|---|

## Efficiency + Fig 2 (~300 words) — owner: Harshit (P5)

## Judge and limitations (~150 words) — owner: Harshit (P5)
