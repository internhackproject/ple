# ple-team-b

Team B's entry for **Physical-Engineering's Last Exam**. Members (Kaggle team): **Sumit (P2, strategy lead), Sania (P4), Ishika (P6), Ashmitha (P7), Aalikhya (P9)**.

Strategy: **Auto-Recon → Planner → Executor → Dual Verification → Targeted Fix Loop**.
- **Stage 0 — Fast Auto-Recon** (0 LLM calls) runs one deterministic workspace listing and shares it with Planner and Executor.
- **Stage 1 — Planner** (read-only tools, capped time share) inspects project files/MCP tools and writes a structured Engineering Execution Plan.
- **Stage 2 — Executor** (full `Toolbox`, fresh context seeded with recon + plan) computes with Python code and explicit units, writes deliverables, and reserves time for checking.
- **Stage 3 — Dual Verification** combines deterministic `ple_core.verify` checks, `.zip` archive integrity checks (readable, non-empty, member list), and an **Independent Reviewer** (read-only tools, fresh context without the Executor's reasoning chain) returning `VERDICT: PASS` or `VERDICT: FAIL`.
- **Stage 4 — Targeted Fix Loop** (up to `PLE_VERIFY_ROUNDS` rounds) sends combined issues back to the Executor for minimal corrections.

Forward-compatible with P6 upgrades (`Context.set_pinned`, `Context.pin_note`, `Budget.sub_budget`, `Budget.record_usage`, and `Budget.record_call`) via duck-typing while running cleanly on starter `ple_core`.

Ablation flags in `submission.yaml` / env:
- `PLE_ENABLE_RECON=0|1` (default `1`)
- `PLE_ENABLE_PLANNER=0|1` (default `1`)
- `PLE_ENABLE_REVIEWER=0|1` (default `1`)
- `PLE_VERIFY_ROUNDS=0|1|2|...` (default `2`)
- `PLE_PLAN_SHARE` (default `0.12`), `PLE_CHECK_SHARE` (default `0.25`)

| File | Owner | What it is |
|---|---|---|
| `harness.py` | P2 Sumit | Team B's strategy: `solve(session)` |
| `serve.py`, `submission.yaml` | Team B (P1 Piyush helps) | Entry point and kit settings |
| `ple_core/` | copied from ple-core | Shared core. **Don't edit here**: change it in ple-core, then `python ../ple-core/scripts/sync_core.py .` |
| `experiments/ablations.md` | P6 Ishika | Every controlled change and its score |
| `writeup/WRITEUP.md` | section owners | The Kaggle writeup (≤ 2,000 words) |
| `artifacts/` | generated | Written by the kit's `eval/run.py`. Never edit by hand |

Test locally (no Docker, no key):

```bash
python ../ple-core/examples/dry_run.py --repo .
```

Run dev tasks on the shared Azure VM (scores only):

```bash
python3 ple-core/scripts/check_entry.py ple-team-b --model-api gemini/gemini-3.5-flash-lite --env-file ~/ple-local.env --eval wind-diaphragm-shear
```

For the Kaggle submission this folder becomes its own repo (`submission.yaml` must be at the repo root). Before submitting, go through `SUBMISSION_CHECKLIST.md`.
