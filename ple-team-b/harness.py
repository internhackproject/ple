"""Team B agent strategy (owner: P2 - Sumit).

Architecture: Auto-Recon -> Planner -> Executor -> Dual Verification -> Targeted Fix Loop.

0. Fast Deterministic Recon (0 LLM calls, toggled by `PLE_ENABLE_RECON`):
   Runs one cheap workspace file listing and shares it with Planner and Executor
   (pinned in P6 memory when `Context.set_pinned` is available).
1. Planner (read-only tools, capped time share):
   Inventories project files and MCP tools, extracts constraints and required
   deliverable paths/formats, and produces a structured Engineering Execution
   Plan without modifying any files.
2. Executor (full Toolbox, fresh context seeded with recon + plan):
   Follows the discipline playbook and plan, computes with Python code and
   explicit units, writes deliverables to the exact requested locations, and
   returns an engineering summary. Time is reserved at the end of the task so
   verification and fixes can run.
3. Dual Verification (Deterministic P8 + `.zip` Integrity + Independent Reviewer):
   Runs `ple_core.verify.verify` and checks any `.zip` deliverables for corrupt
   archives, empty archives, or empty members. Then launches an Independent
   Reviewer in a fresh read-only context (zero Executor reasoning chain) that
   re-opens deliverables and replies `VERDICT: PASS` or `VERDICT: FAIL` with
   concrete issues. `_PhaseBridge` protects `session.final_message` from being
   overwritten during review or cancel.
4. Targeted Fix Loop (up to `PLE_VERIFY_ROUNDS` rounds):
   Combines deterministic, `.zip`, and Reviewer findings and sends them back to
   the Executor for minimal, traceable corrections.

Forward-compatible with upgraded P6 `Context.set_pinned` and `Budget.sub_budget`
via duck-typing while working seamlessly on the current starter `ple_core`.

All phases respect `ple_core.loop.run_loop` and `async def solve(session) -> str`.
Phases can be toggled via env vars for clean ablations:
  PLE_ENABLE_RECON     (default "1")
  PLE_ENABLE_PLANNER   (default "1")
  PLE_ENABLE_REVIEWER  (default "1")
  PLE_VERIFY_ROUNDS    (default "2")
  PLE_PLAN_SHARE       (default "0.12")
  PLE_CHECK_SHARE      (default "0.25")
  PLE_PLAN_MAX_TURNS   (default "35")
  PLE_EXEC_MAX_TURNS   (default "300")
  PLE_REVIEW_MAX_TURNS (default "30")
  PLE_MIN_STEP_SEC     (default "120")
  PLE_WRAP_UP_SEC      (default "240")
"""

from __future__ import annotations

import io
import json
import os
import pathlib
import re
import time
import zipfile
from typing import Any

from ple_core import playbooks, taskbridge, verify, writers
from ple_core.context import Budget, Context
from ple_core.loop import run_loop
from ple_core.model_client import make_model
from ple_core.tools import Toolbox
from ple_core.types import Checklist, Issue

# Defaults (also read dynamically inside solve() so tests/ablations using
# monkeypatch.setenv take effect without reloading the module).
VERIFY_ROUNDS = int(os.environ.get("PLE_VERIFY_ROUNDS", "2"))
READ_ONLY_BLOCKED_TOOLS = frozenset({"write_file", "write_document"})
RECON_CMD = "find . -maxdepth 4 -not -path '*/.*' 2>/dev/null | sort | head -n 150"
RECON_MAX_CHARS = 4_000

_VERDICT_PASS_RE = re.compile(r"^\s*(?:verdict\s*:\s*)?pass\s*$", re.I)
_VERDICT_FAIL_RE = re.compile(r"^\s*verdict\s*:\s*fail\b", re.I)
_TAGGED_ISSUE_RE = re.compile(
    r"^\s*(?:[-*•]|\d+[.)])?\s*\[(error|warning)\]\s*(.+?)\s*$", re.I
)
_NUMBERED_ITEM_RE = re.compile(r"^\s*\d+[.)]\s+(.+?)\s*$")
_WHERE_MSG_RE = re.compile(r"^([^:]{1,120}):\s+(.+)$")
_ZIP_PATH_RE = re.compile(r"(?<![\w/.-])((?:/|\./)?(?:[\w.-]+/)*[\w.-]+\.zip)\b", re.I)
_ZIP_OUTPUT_WORDS_RE = re.compile(
    r"\b(write|save|produce|deliver|deliverable|output|submit|create|generate|prepare|export|place|put|package|zip)\b",
    re.I,
)
_ZIP_OUTPUT_DIRS_RE = re.compile(r"(^|/)(output|outputs|submission|deliverables?|results?)/", re.I)


def _env_int(name: str, default: int) -> int:
  val = os.environ.get(name)
  return default if val is None or val == "" else int(val)


def _env_float(name: str, default: float) -> float:
  val = os.environ.get(name)
  return default if val is None or val == "" else float(val)


def _env_bool(name: str, default: bool) -> bool:
  val = os.environ.get(name)
  if val is None or val == "":
    return default
  return val.strip().lower() not in ("0", "false", "no", "off")


def _has_time(session: Any, reserve_sec: float, min_step_sec: float) -> bool:
  """Returns True when there is enough clock left to run another phase."""
  left = session.time_left()
  return left is None or left > reserve_sec + min_step_sec


def _pin_context(ctx: Any, key: str, text: str) -> bool:
  """Pins `text` into P6 `Context.set_pinned` if available; returns True if pinned."""
  if not text.strip():
    return False
  setter = getattr(ctx, "set_pinned", None)
  if callable(setter):
    setter(key, text)
    return True
  return False


def _pin_note(ctx: Any, text: str) -> bool:
  """Appends a note to P6 `Context.pin_note` if available; returns True if pinned."""
  cleaned = (text or "").strip()
  if not cleaned:
    return False
  adder = getattr(ctx, "pin_note", None)
  if callable(adder):
    adder(cleaned)
    return True
  return False


def _usage_summary(budget: Any) -> str:
  """Formats cumulative P6 token usage from `budget` when tracked."""
  calls = getattr(budget, "calls", 0)
  if calls > 0 and hasattr(budget, "input_tokens"):
    return (
        f"tokens(in={budget.input_tokens}, out={budget.output_tokens}, "
        f"cached={getattr(budget, 'cached_tokens', 0)}, calls={calls})"
    )
  return ""


def _make_phase_budget(
    base_budget: Budget,
    session: Any,
    *,
    phase_deadline: float | None = None,
    wrap_up_sec: float = 240.0,
    max_turns: int = 300,
    phase_wrap_up_sec: float | None = None,
) -> Budget:
  """Uses P6 `Budget.sub_budget` when present, otherwise falls back to `_PhaseBudget`."""
  sub = getattr(base_budget, "sub_budget", None)
  if callable(sub):
    return sub(
        phase_deadline=phase_deadline,
        max_turns=max_turns,
        phase_wrap_up_sec=phase_wrap_up_sec,
    )
  return _PhaseBudget(
      session,
      phase_deadline=phase_deadline,
      wrap_up_sec=wrap_up_sec,
      max_turns=max_turns,
      phase_wrap_up_sec=phase_wrap_up_sec,
  )


async def _run_recon(session: Any) -> str:
  """Runs one cheap deterministic workspace listing before the first LLM call."""
  try:
    result = await session.exec(RECON_CMD, timeout_sec=15)
  except Exception:
    return ""
  if not isinstance(result, dict) or result.get("exit_code") != 0:
    return ""
  output = (result.get("output") or "").strip()
  if not output:
    return ""
  if len(output) > RECON_MAX_CHARS:
    output = output[:RECON_MAX_CHARS] + "\n[... recon listing truncated ...]"
  return output


def _extract_zip_deliverables(instruction: str) -> list[str]:
  """Finds `.zip` deliverable paths (starter P8 `verify.FORMATS` omits `.zip`)."""
  found: list[str] = []
  for sentence in re.split(r"(?<=[.!?])\s+|\n", instruction):
    for m in _ZIP_PATH_RE.finditer(sentence):
      path = m.group(1).rstrip(".")
      if (_ZIP_OUTPUT_DIRS_RE.search(path) or _ZIP_OUTPUT_WORDS_RE.search(sentence)) and path not in found:
        found.append(path)
  return found


async def _verify_zip_deliverables(
    session: Any,
    checklist: Checklist,
    written: list[str],
    extra_zip_paths: list[str] | None = None,
) -> tuple[list[Issue], dict[str, list[str]]]:
  """Checks integrity of `.zip` deliverables and returns `(issues, zip_contents)`."""
  candidates: list[str] = []
  for p in list(checklist.deliverables) + list(extra_zip_paths or []) + list(written):
    if pathlib.PurePosixPath(p).suffix.lower() == ".zip" and p not in candidates:
      candidates.append(p)

  issues: list[Issue] = []
  contents: dict[str, list[str]] = {}
  for path in candidates:
    try:
      data = await session.read_file(path)
    except (taskbridge.TaskError, OSError):
      continue
    try:
      with zipfile.ZipFile(io.BytesIO(data)) as zf:
        infos = [info for info in zf.infolist() if not info.is_dir()]
        if not infos:
          issues.append(Issue("error", path, "zip archive contains no files"))
          contents[path] = []
          continue
        empty = [info.filename for info in infos if info.file_size == 0]
        if empty:
          issues.append(
              Issue(
                  "warning",
                  path,
                  f"zip archive contains empty file(s): {', '.join(empty[:5])}",
              )
          )
        contents[path] = [info.filename for info in infos]
    except zipfile.BadZipFile:
      issues.append(
          Issue("error", path, "zip archive is corrupt and cannot be opened")
      )
  return issues, contents


class _PhaseBridge:
  """Proxies a task session while optionally protecting `session.final_message`.

  During the Reviewer phase we set `update_final_message=False` so a timeout or
  cancel mid-review never overwrites the Executor's real engineering summary.
  """

  def __init__(self, session: Any, *, update_final_message: bool = True):
    self._session = session
    self._update_final_message = update_final_message
    self._local_final_message = ""

  @property
  def final_message(self) -> str:
    if self._update_final_message:
      return self._session.final_message
    return self._local_final_message

  @final_message.setter
  def final_message(self, value: str) -> None:
    if self._update_final_message:
      self._session.final_message = value
    else:
      self._local_final_message = value

  def __getattr__(self, name: str) -> Any:
    return getattr(self._session, name)


class _ReadOnlyToolbox:
  """Wraps `Toolbox` and disables file-writing tools for Planner and Reviewer."""

  def __init__(self, toolbox: Toolbox):
    self._toolbox = toolbox
    self.specs = [
        s
        for s in toolbox.specs
        if s.get("function", {}).get("name") not in READ_ONLY_BLOCKED_TOOLS
    ]

  @property
  def written(self) -> list[str]:
    return self._toolbox.written

  def prompt_section(self) -> str:
    return self._toolbox.prompt_section()

  async def call(self, name: str, arguments: str | None) -> tuple[str, str]:
    try:
      args = json.loads(arguments or "{}")
      canonical = json.dumps(args, allow_nan=False) if isinstance(args, dict) else "{}"
    except (TypeError, ValueError):
      canonical = "{}"
    if name in READ_ONLY_BLOCKED_TOOLS:
      return "error: write tools are disabled during this read-only phase", canonical
    return await self._toolbox.call(name, arguments)


class _TrackedModel:
  """Forwards `reply.usage` to P6 `Budget.record_usage` when available."""

  def __init__(self, model: Any, budget: Any):
    self._model = model
    self._budget = budget

  def __getattr__(self, name: str) -> Any:
    return getattr(self._model, name)

  async def chat(
      self,
      bridge: Any,
      messages: list[dict[str, Any]],
      tools: list[dict[str, Any]] | None = None,
      tool_choice: str = "auto",
      timeout_sec: float | None = None,
  ) -> Any:
    reply = await self._model.chat(
        bridge,
        messages,
        tools=tools,
        tool_choice=tool_choice,
        timeout_sec=timeout_sec,
    )
    recorder = getattr(self._budget, "record_usage", None)
    if getattr(reply, "usage", None) and callable(recorder):
      recorder(reply.usage)
    return reply


class _TrackedToolbox:
  """Forwards tool calls to P6 `Budget.record_call` and appends stall nudges."""

  def __init__(self, toolbox: Any, budget: Any):
    self._toolbox = toolbox
    self._budget = budget

  @property
  def specs(self) -> list[dict[str, Any]]:
    return self._toolbox.specs

  @property
  def written(self) -> list[str]:
    return self._toolbox.written

  def prompt_section(self) -> str:
    return self._toolbox.prompt_section()

  async def call(self, name: str, arguments: str | None) -> tuple[str, str]:
    content, canonical = await self._toolbox.call(name, arguments)
    recorder = getattr(self._budget, "record_call", None)
    if callable(recorder):
      nudge = recorder(name, canonical, content)
      if nudge:
        content += nudge
    return content, canonical


class _PhaseBudget(Budget):
  """Tracks both the task's global clock and an individual phase deadline."""

  def __init__(
      self,
      bridge: Any,
      phase_deadline: float | None = None,
      wrap_up_sec: float = 240.0,
      max_turns: int = 300,
      phase_wrap_up_sec: float | None = None,
  ):
    super().__init__(bridge, wrap_up_sec=wrap_up_sec, max_turns=max_turns)
    self.phase_deadline = phase_deadline
    self.phase_wrap_up_sec = (
        wrap_up_sec if phase_wrap_up_sec is None else phase_wrap_up_sec
    )

  def _phase_left(self) -> float | None:
    if self.phase_deadline is None:
      return None
    return self.phase_deadline - time.monotonic()

  def left(self) -> float | None:
    global_left = self.bridge.time_left()
    phase_left = self._phase_left()
    if global_left is None:
      return phase_left
    if phase_left is None:
      return global_left
    return min(global_left, phase_left)

  def wrap_up(self) -> bool:
    if self.turns >= self.max_turns:
      return True
    global_left = self.bridge.time_left()
    if global_left is not None and global_left < self.wrap_up_sec:
      return True
    phase_left = self._phase_left()
    if phase_left is not None and phase_left < self.phase_wrap_up_sec:
      return True
    return False

  def call_timeout(self) -> float | None:
    limits: list[float] = []
    global_left = self.bridge.time_left()
    if global_left is not None:
      limits.append(global_left - self.wrap_up_sec)
    phase_left = self._phase_left()
    if phase_left is not None:
      limits.append(phase_left - self.phase_wrap_up_sec)
    if not limits:
      return None
    return max(1.0, min(limits))

  def note(self) -> str:
    global_left = self.bridge.time_left()
    return "" if global_left is None else f"\n[{int(global_left // 60)} minutes left]"


PLANNER_SYSTEM = """You are a senior licensed {discipline} lead engineer planning a task \
in a Linux container with no internet access. Your tools are READ-ONLY (bash starts in {workdir}); \
do NOT create, edit, or delete any file in the container.

Inspect the workspace files, any MCP tools/apps, and the key input documents thoroughly. Then \
reply (without calling a tool) with a concise, concrete Engineering Execution Plan containing \
these five sections:

1. **Deliverables & Exact Paths/Formats**: Every required file path, format (.docx, .pdf, .xlsx, \
.csv, .ifc, .py, .zip, etc.), archive contents, or MCP app update the task asks for.
2. **Hard Constraints & Acceptance Criteria**: Every non-negotiable safety, code, feasibility, \
or formatting constraint (clearly distinguish hard pass/fail constraints from optimization targets).
3. **Input Data & Parameters**: Key values extracted from the input files with units and source \
paths. Flag any missing or ambiguous data without inventing values.
4. **Engineering Method, Governing Codes & Calculation Sequence**: Applicable codes/standards, \
governing equations, Python calculation scripts to build, and optimization objectives (if any).
5. **Independent Verification Criteria**: Specific sanity bounds, equilibrium/conservation \
checks, unit conversions, and deliverable-integrity checks the reviewer should run afterwards.
{extra_tools}{deliverables}{mcp}"""

EXECUTOR_SYSTEM = """You are an experienced, licensed {discipline} engineer executing a task \
in a Linux container with no internet access. Your tools act inside it; bash starts in {workdir}. \
Follow the Engineering Execution Plan from the Planner when provided, and verify or correct it \
whenever the actual input files show something different.

Execution standards:
- Read every relevant input file and note all requirements before committing to design choices.
- Compute ALL numbers with Python scripts (never by hand) and keep units explicit (`convert_units` \
or `pint`).
- Programmatically check every hard constraint (safety and feasibility limits are non-negotiable).
- Write each deliverable at the exact path and format requested (use `write_document` for .docx, \
.pdf, .xlsx, .csv, and .ifc deliverables; use scripts/`write_file` for .py, .zip, or other formats).
- Re-open every generated deliverable to confirm it is readable, non-empty, and internally consistent.
- Never invent missing project values, standards, or acceptance limits; document assumptions clearly.

When done, reply without calling a tool: a concise engineering summary naming every deliverable, \
its exact path, key results with units, hard-constraint status, and any limitations.

{playbook}
{extra_tools}{deliverables}{mcp}"""

REVIEWER_SYSTEM = """You are an independent senior licensed {discipline} peer reviewer checking \
another engineer's completed work in a Linux container with no internet access. Your tools are \
READ-ONLY (bash starts in {workdir}); do NOT create, modify, or delete any file.

You have intentionally NOT been shown the engineer's internal reasoning chain so you can review \
the deliverables objectively without confirmation bias. Open every deliverable using your tools \
(`read_document`, `read_file`, or read-only `bash` inspection/recomputation) and check:
1. Every required deliverable exists at the exact requested path and format (including archive \
contents or MCP state if applicable).
2. Files are readable, non-empty, well-formatted, and contain all required sections/tables/figures.
3. Key calculations, governing equations, units, and hard safety/feasibility constraints hold \
when independently checked or recomputed.
4. Numbers and conclusions are consistent across all deliverables and the final summary.

Reply format (no tool calls):
- If every requirement, deliverable, and critical calculation passes, reply with exactly:
  VERDICT: PASS
- Otherwise, reply starting with `VERDICT: FAIL` followed by a numbered list of concrete, \
actionable issues prefixed with `[error]` (must fix) or `[warning]` (should check), naming the \
exact file path, section, and discrepancy, e.g.:
  VERDICT: FAIL
  1. [error] output/report.docx: D/C ratio reported as 0.72, recomputed value is 0.91.
  2. [warning] final_message: missing summary of unit basis.
{extra_tools}{deliverables}{mcp}"""


def _format_deliverables(checklist: Checklist) -> str:
  if not checklist.deliverables:
    return ""
  return (
      "\nDeliverables the task names:\n"
      + "\n".join(f"- {p}" for p in checklist.deliverables)
      + "\n"
  )


def _format_engineering_tools(toolbox: Any, role: str) -> str:
  """Adds concise guidance for P7 engineering tools when present in `toolbox.specs`."""
  names = {s.get("function", {}).get("name") for s in getattr(toolbox, "specs", [])}
  hints: list[str] = []
  if "run_python" in names:
    if role == "planner":
      hints.append(
          "- `run_python`: use only for read-only data inspection (do not create or modify files)."
      )
    elif role == "reviewer":
      hints.append(
          "- `run_python`: use to independently recompute key engineering numbers, unit checks, "
          "and hard constraints (do not create or modify files)."
      )
    else:
      hints.append(
          "- `run_python`: use for reproducible engineering calculations and programmatic "
          "constraint checks."
      )
  if "ifc_query" in names:
    hints.append(
        "- `ifc_query`: use to inspect `.ifc` BIM models (`summary`, `count`, `list`, `search`, `get`)."
    )
  if not hints:
    return ""
  return "\nAdditional engineering tools available:\n" + "\n".join(hints) + "\n"


def planner_system_prompt(session: Any, checklist: Checklist, toolbox: Any) -> str:
  return PLANNER_SYSTEM.format(
      discipline=checklist.discipline if checklist.discipline != "general" else "professional",
      workdir=session.workdir,
      extra_tools=_format_engineering_tools(toolbox, "planner"),
      deliverables=_format_deliverables(checklist),
      mcp=toolbox.prompt_section(),
  )


def executor_system_prompt(session: Any, checklist: Checklist, toolbox: Any) -> str:
  return EXECUTOR_SYSTEM.format(
      discipline=checklist.discipline if checklist.discipline != "general" else "professional",
      workdir=session.workdir,
      playbook=playbooks.playbook(checklist.discipline),
      extra_tools=_format_engineering_tools(toolbox, "executor"),
      deliverables=_format_deliverables(checklist),
      mcp=toolbox.prompt_section(),
  )


def reviewer_system_prompt(session: Any, checklist: Checklist, toolbox: Any) -> str:
  return REVIEWER_SYSTEM.format(
      discipline=checklist.discipline if checklist.discipline != "general" else "professional",
      workdir=session.workdir,
      extra_tools=_format_engineering_tools(toolbox, "reviewer"),
      deliverables=_format_deliverables(checklist),
      mcp=toolbox.prompt_section(),
  )


def system_prompt(session: Any, checklist: Checklist, toolbox: Any) -> str:
  """Alias for the Executor system prompt (keeps compatibility with template helpers)."""
  return executor_system_prompt(session, checklist, toolbox)


def parse_review(review_text: str) -> tuple[bool, list[Issue]]:
  """Parses the independent Reviewer's output into `(passed, issues)`."""
  text = (review_text or "").strip()
  if not text:
    return True, []

  lines = [line.strip() for line in text.splitlines() if line.strip()]
  has_fail_verdict = any(_VERDICT_FAIL_RE.match(line) for line in lines)
  has_pass_verdict = any(_VERDICT_PASS_RE.match(line) for line in lines)

  tagged: list[Issue] = []
  numbered: list[str] = []
  for line in lines:
    if _VERDICT_FAIL_RE.match(line) or _VERDICT_PASS_RE.match(line):
      continue
    m = _TAGGED_ISSUE_RE.match(line)
    if m:
      severity = m.group(1).lower()
      body = m.group(2).strip()
      wm = _WHERE_MSG_RE.match(body)
      if wm:
        tagged.append(Issue(severity, wm.group(1).strip(), wm.group(2).strip()))
      else:
        tagged.append(Issue(severity, "review", body))
      continue
    nm = _NUMBERED_ITEM_RE.match(line)
    if nm:
      numbered.append(nm.group(1).strip())

  has_errors = any(i.severity == "error" for i in tagged)
  if has_pass_verdict and not has_fail_verdict and not has_errors:
    return True, []

  if tagged:
    return False, tagged

  if has_fail_verdict or numbered:
    items = numbered or [
        line for line in lines if not _VERDICT_FAIL_RE.match(line)
    ]
    if not items:
      return False, [Issue("error", "review", text[:2000])]
    return False, [Issue("error", "review", item) for item in items]

  return False, [Issue("warning", "review", text[:2000])]


def _build_review_user_prompt(
    instruction: str,
    plan: str,
    checklist: Checklist,
    written: list[str],
    det_issues: list[Issue],
    final_summary: str,
    zip_contents: dict[str, list[str]] | None = None,
) -> str:
  parts = ["## Task Instruction\n" + instruction.strip()]
  if plan.strip():
    parts.append("## Planner's Execution Plan\n" + plan.strip())
  if checklist.deliverables:
    parts.append(
        "## Expected Deliverables\n"
        + "\n".join(f"- {p}" for p in checklist.deliverables)
    )
  if written:
    parts.append("## Files Written by Executor\n" + "\n".join(f"- {p}" for p in written))
  if zip_contents:
    zip_lines: list[str] = []
    for zpath, members in zip_contents.items():
      if members:
        preview = ", ".join(members[:30])
        if len(members) > 30:
          preview += f", ... (+{len(members) - 30} more)"
        zip_lines.append(f"- `{zpath}` ({len(members)} file(s)): {preview}")
      else:
        zip_lines.append(f"- `{zpath}`: (empty archive)")
    parts.append("## ZIP Archive Contents\n" + "\n".join(zip_lines))
  if det_issues:
    parts.append(
        "## Deterministic Verifier Findings\n"
        + "\n".join(f"- {i}" for i in det_issues)
    )
  parts.append(
      "## Executor's Summary\n" + (final_summary.strip() or "(empty summary)")
  )
  parts.append(
      "Independently inspect every deliverable and check calculations, units, and hard "
      "constraints. Reply `VERDICT: PASS` or `VERDICT: FAIL` with a numbered issue list."
  )
  return "\n\n".join(parts)


def combined_fix_prompt(
    det_issues: list[Issue],
    review_issues: list[Issue],
    round_num: int,
) -> str:
  """Builds the targeted-correction prompt combining P8, zip, and Reviewer findings.

  Keeps the exact opening phrase `"A check of your work found these problems:"`
  so `ple_core.testing.ScriptedModel` recognizes it in offline dry runs.
  """
  lines = ["A check of your work found these problems:"]
  if det_issues:
    lines.append(f"\nDeterministic verifier (round {round_num}):")
    lines.extend(f"- {i}" for i in det_issues)
  if review_issues:
    lines.append(f"\nIndependent peer reviewer (round {round_num}):")
    lines.extend(f"- {i}" for i in review_issues)
  lines.append(
      "\nFix every [error] and carefully evaluate each [warning]. Apply minimal, "
      "targeted corrections only to the affected calculations, scripts, or deliverables "
      "without breaking verified work. Re-run affected calculations, re-open modified "
      "deliverables to confirm they are valid and consistent, and then reply without a "
      "tool call with your complete updated final summary."
  )
  return "\n".join(lines)


async def solve(session: Any) -> str:
  enable_recon = _env_bool("PLE_ENABLE_RECON", True)
  enable_planner = _env_bool("PLE_ENABLE_PLANNER", True)
  enable_reviewer = _env_bool("PLE_ENABLE_REVIEWER", True)
  verify_rounds = _env_int("PLE_VERIFY_ROUNDS", VERIFY_ROUNDS)
  plan_share = _env_float("PLE_PLAN_SHARE", 0.12)
  check_share = _env_float("PLE_CHECK_SHARE", 0.25)
  plan_max_turns = _env_int("PLE_PLAN_MAX_TURNS", 35)
  exec_max_turns = _env_int("PLE_EXEC_MAX_TURNS", 300)
  review_max_turns = _env_int("PLE_REVIEW_MAX_TURNS", 30)
  min_step_sec = _env_float("PLE_MIN_STEP_SEC", 120.0)
  wrap_up_sec = _env_float("PLE_WRAP_UP_SEC", 240.0)

  model = make_model()
  toolbox = Toolbox(session)
  await toolbox.connect()
  checklist = verify.extract_checklist(session.instruction)
  total_sec = session.time_left()
  base_budget = Budget(session, wrap_up_sec=wrap_up_sec, max_turns=exec_max_turns)

  await session.log(
      f"strategy=planner-executor-reviewer discipline={checklist.discipline} "
      f"deliverables={checklist.deliverables} recon={enable_recon} "
      f"planner={enable_planner} reviewer={enable_reviewer} "
      f"verify_rounds={verify_rounds}"
  )

  # Stage 0: Fast deterministic workspace recon (0 LLM calls)
  recon = ""
  if enable_recon:
    recon = await _run_recon(session)
    await session.log(f"stage 0: recon listing {len(recon)} chars")

  # Stage 1: Read-only Planner
  plan = ""
  if enable_planner and _has_time(session, wrap_up_sec, min_step_sec):
    ro_toolbox = _ReadOnlyToolbox(toolbox)
    plan_ctx = Context(
        planner_system_prompt(session, checklist, ro_toolbox), session.instruction
    )
    if recon and not _pin_context(plan_ctx, "workspace_files", recon):
      plan_ctx.messages[1]["content"] += (
          f"\n\n## Workspace Files (Auto-Recon)\n```\n{recon}\n```"
      )
    if total_sec is not None:
      max_plan_sec = max(min_step_sec, total_sec - wrap_up_sec - min_step_sec)
      alloc_plan = min(max_plan_sec, max(min_step_sec, total_sec * plan_share))
      plan_deadline = time.monotonic() + alloc_plan
      plan_wrap = min(wrap_up_sec, max(10.0, alloc_plan * 0.2))
    else:
      plan_deadline = None
      plan_wrap = wrap_up_sec
    plan_budget = _make_phase_budget(
        base_budget,
        session,
        phase_deadline=plan_deadline,
        wrap_up_sec=wrap_up_sec,
        max_turns=plan_max_turns,
        phase_wrap_up_sec=plan_wrap,
    )
    await session.log("stage 1: planner (read-only)")
    plan = await run_loop(
        _PhaseBridge(session, update_final_message=True),
        _TrackedModel(model, plan_budget),
        plan_ctx,
        plan_budget,
        _TrackedToolbox(ro_toolbox, plan_budget),
    )
    plan_usage = _usage_summary(plan_budget)
    await session.log(
        f"planner finished: {len(plan)} chars, {plan_budget.turns} turn(s)"
        + (f", {plan_usage}" if plan_usage else "")
    )

  # Stage 2: Executor (fresh context seeded with recon + deliverables + plan)
  exec_ctx = Context(
      executor_system_prompt(session, checklist, toolbox), session.instruction
  )
  exec_extras: list[str] = []
  if recon and not _pin_context(exec_ctx, "workspace_files", recon):
    exec_extras.append(f"## Workspace Files (Auto-Recon)\n```\n{recon}\n```")
  if checklist.deliverables:
    deliv_text = "\n".join(f"- {p}" for p in checklist.deliverables)
    _pin_context(exec_ctx, "deliverables", deliv_text)
  if plan.strip():
    plan_block = (
        f"{plan.strip()}\n\n"
        "Follow this plan, and correct it wherever the actual files show something different."
    )
    if not _pin_context(exec_ctx, "execution_plan", plan_block):
      exec_extras.append(
          f"## Engineering Execution Plan (from Planner)\n\n{plan_block}"
      )
  if exec_extras:
    exec_ctx.messages[1]["content"] += "\n\n" + "\n\n".join(exec_extras)

  exec_deadline: float | None = None
  exec_wrap_sec = wrap_up_sec
  if (
      enable_reviewer
      and verify_rounds > 0
      and total_sec is not None
      and total_sec >= 600
  ):
    reserve_for_check = max(wrap_up_sec + min_step_sec, total_sec * check_share)
    remaining = session.time_left()
    if remaining is not None and remaining > reserve_for_check + min_step_sec:
      exec_deadline = time.monotonic() + (remaining - reserve_for_check)
      exec_wrap_sec = min(wrap_up_sec, max(30.0, (remaining - reserve_for_check) * 0.1))

  exec_budget = _make_phase_budget(
      base_budget,
      session,
      phase_deadline=exec_deadline,
      wrap_up_sec=wrap_up_sec,
      max_turns=exec_max_turns,
      phase_wrap_up_sec=exec_wrap_sec,
  )
  await session.log("stage 2: executor")
  final = await run_loop(
      _PhaseBridge(session, update_final_message=True),
      _TrackedModel(model, exec_budget),
      exec_ctx,
      exec_budget,
      _TrackedToolbox(toolbox, exec_budget),
  )
  exec_usage = _usage_summary(exec_budget)
  await session.log(
      f"executor finished: {exec_budget.turns} turn(s)"
      + (f", {exec_usage}" if exec_usage else "")
  )

  # Stage 3 & 4: Deterministic + ZIP Integrity + Independent Reviewer + Targeted Fix Loop
  for n in range(verify_rounds):
    if not _has_time(session, wrap_up_sec, min_step_sec):
      await session.log(f"verify round {n + 1}: skipped (insufficient time)")
      break

    det_issues = list(await verify.verify(session, checklist, final))
    zip_issues, zip_contents = await _verify_zip_deliverables(
        session, checklist, toolbox.written, _extract_zip_deliverables(session.instruction)
    )
    det_issues.extend(zip_issues)

    review_issues: list[Issue] = []
    review_passed = True

    if enable_reviewer and _has_time(session, wrap_up_sec, min_step_sec):
      ro_toolbox = _ReadOnlyToolbox(toolbox)
      review_user = _build_review_user_prompt(
          session.instruction,
          plan,
          checklist,
          toolbox.written,
          det_issues,
          final,
          zip_contents=zip_contents,
      )
      review_ctx = Context(
          reviewer_system_prompt(session, checklist, ro_toolbox), review_user
      )

      remaining = session.time_left()
      if remaining is not None:
        usable = max(min_step_sec, remaining - wrap_up_sec)
        review_alloc = usable * 0.5
        review_deadline = time.monotonic() + review_alloc
        review_wrap = min(wrap_up_sec, max(10.0, review_alloc * 0.2))
      else:
        review_deadline = None
        review_wrap = wrap_up_sec

      review_budget = _make_phase_budget(
          base_budget,
          session,
          phase_deadline=review_deadline,
          wrap_up_sec=wrap_up_sec,
          max_turns=review_max_turns,
          phase_wrap_up_sec=review_wrap,
      )
      await session.log(f"verify round {n + 1}: independent reviewer (read-only)")
      review_text = await run_loop(
          _PhaseBridge(session, update_final_message=False),
          _TrackedModel(model, review_budget),
          review_ctx,
          review_budget,
          _TrackedToolbox(ro_toolbox, review_budget),
      )
      review_usage = _usage_summary(review_budget)
      if review_usage:
        await session.log(f"verify round {n + 1}: reviewer {review_usage}")
      review_passed, review_issues = parse_review(review_text)

    det_errors = any(i.severity == "error" for i in det_issues)
    await session.log(
        f"verify round {n + 1}: det_issues={len(det_issues)} "
        f"review_passed={review_passed} review_issues={len(review_issues)}"
    )

    if not det_errors and review_passed:
      break

    all_issues = det_issues + review_issues
    if not all_issues:
      break

    if not _has_time(session, wrap_up_sec, min_step_sec):
      await session.log(f"verify round {n + 1}: fix skipped (insufficient time)")
      break

    top_issues = "; ".join(str(i) for i in all_issues[:3])
    if len(top_issues) > 300:
      top_issues = top_issues[:297] + "..."
    _pin_note(exec_ctx, f"Round {n + 1} verification findings: {top_issues}")

    exec_ctx.add_user(combined_fix_prompt(det_issues, review_issues, n + 1))
    fix_budget = _make_phase_budget(
        base_budget,
        session,
        phase_deadline=None,
        wrap_up_sec=wrap_up_sec,
        max_turns=exec_max_turns,
    )
    await session.log(f"verify round {n + 1}: targeted fix pass")
    final = await run_loop(
        _PhaseBridge(session, update_final_message=True),
        _TrackedModel(model, fix_budget),
        exec_ctx,
        fix_budget,
        _TrackedToolbox(toolbox, fix_budget),
    )
    fix_usage = _usage_summary(fix_budget)
    if fix_usage:
      await session.log(f"verify round {n + 1}: fix {fix_usage}")

  total_usage = _usage_summary(base_budget)
  if total_usage:
    await session.log(f"total {total_usage}")

  return writers.final_message(final, toolbox.written)
