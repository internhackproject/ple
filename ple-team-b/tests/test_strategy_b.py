"""Unit and integration tests for Team B Strategy B (owner: P2)."""

from __future__ import annotations

import asyncio
import io
import json
import os
import pathlib
import shutil
import socket
import sys
import time
import zipfile

TEAM_B = pathlib.Path(__file__).resolve().parent.parent
CORE = TEAM_B.parent / "ple-core"
for p in (str(TEAM_B), str(CORE), str(CORE / "examples")):
  if p not in sys.path:
    sys.path.insert(0, p)

import harness  # noqa: E402
from fake_evaluator import run_task  # noqa: E402
from ple_core import taskbridge  # noqa: E402
from ple_core.bridge import LocalBridge  # noqa: E402
from ple_core.context import Budget, Context  # noqa: E402
from ple_core.tools import Toolbox  # noqa: E402
from ple_core.types import Checklist, Issue, Reply  # noqa: E402


def _text_reply(text: str) -> Reply:
  return Reply(
      message={"role": "assistant", "content": text},
      text=text,
      tool_calls=[],
      finish_reason="stop",
  )


def _tool_reply(call_id: str, name: str, args: dict) -> Reply:
  call = {
      "id": call_id,
      "type": "function",
      "function": {"name": name, "arguments": json.dumps(args)},
  }
  return Reply(
      message={"role": "assistant", "content": None, "tool_calls": [call]},
      text="",
      tool_calls=[call],
      finish_reason="tool_calls",
  )


def _free_port() -> int:
  with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    return s.getsockname()[1]


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
  buf = io.BytesIO()
  with zipfile.ZipFile(buf, "w") as zf:
    for name, data in entries.items():
      zf.writestr(name, data)
  return buf.getvalue()


def test_readonly_toolbox_filters_and_blocks_writes(tmp_path):
  async def go():
    bridge = LocalBridge(tmp_path, "task", verbose=False)
    base = Toolbox(bridge)
    ro = harness._ReadOnlyToolbox(base)
    names = {s["function"]["name"] for s in ro.specs}
    assert "write_file" not in names
    assert "write_document" not in names
    assert {"bash", "read_file", "read_document", "convert_units"} <= names

    out, canon = await ro.call("write_file", '{"path": "a.txt", "content": "hi"}')
    assert out.startswith("error: write tools are disabled")
    assert json.loads(canon) == {"path": "a.txt", "content": "hi"}
    assert not (tmp_path / "app" / "a.txt").exists()

    out, _ = await ro.call("write_document", '{"path": "a.docx", "markdown": "# hi"}')
    assert out.startswith("error: write tools are disabled")
    assert base.written == []

    out, _ = await ro.call("convert_units", '{"value": 1, "from_unit": "m", "to_unit": "cm"}')
    assert "100" in out

  asyncio.run(go())


def test_phase_bridge_final_message_isolation(tmp_path):
  session = LocalBridge(tmp_path, "task", verbose=False)
  session.final_message = "executor summary"

  ro_bridge = harness._PhaseBridge(session, update_final_message=False)
  ro_bridge.final_message = "reviewer noise"
  assert ro_bridge.final_message == "reviewer noise"
  assert session.final_message == "executor summary"

  rw_bridge = harness._PhaseBridge(session, update_final_message=True)
  rw_bridge.final_message = "updated summary"
  assert session.final_message == "updated summary"


def test_phase_budget_limits(tmp_path):
  bridge = LocalBridge(tmp_path, "task", timeout_sec=3600, verbose=False)
  deadline = time.monotonic() + 300
  b = harness._PhaseBudget(
      bridge,
      phase_deadline=deadline,
      wrap_up_sec=240,
      max_turns=2,
      phase_wrap_up_sec=60,
  )
  assert b.left() is not None and 290 <= b.left() <= 301
  assert not b.wrap_up()
  assert 230 <= b.call_timeout() <= 241
  assert "minutes left" in b.note()

  b.turn()
  b.turn()
  assert b.wrap_up()

  # Expired phase deadline triggers wrap_up even with plenty of global time.
  b_expired = harness._PhaseBudget(
      bridge,
      phase_deadline=time.monotonic() + 10,
      wrap_up_sec=240,
      max_turns=50,
      phase_wrap_up_sec=60,
  )
  assert b_expired.wrap_up()


def test_p6_duck_typed_pinning_and_sub_budget(tmp_path):
  # Starter Context has no set_pinned -> returns False
  starter_ctx = Context("sys", "user")
  assert harness._pin_context(starter_ctx, "workspace_files", "a.csv") is False

  # Mock P6 Context with set_pinned -> returns True and stores value
  class MockP6Context(Context):
    def __init__(self, system: str, user: str):
      super().__init__(system, user)
      self.pinned: dict[str, str] = {}

    def set_pinned(self, key: str, text: str) -> None:
      self.pinned[key] = text

  p6_ctx = MockP6Context("sys", "user")
  assert harness._pin_context(p6_ctx, "workspace_files", "a.csv") is True
  assert p6_ctx.pinned["workspace_files"] == "a.csv"
  assert harness._pin_context(p6_ctx, "empty", "   ") is False

  bridge = LocalBridge(tmp_path, "task", timeout_sec=3600, verbose=False)
  starter_budget = Budget(bridge, wrap_up_sec=240, max_turns=100)
  fallback = harness._make_phase_budget(
      starter_budget, bridge, phase_deadline=None, wrap_up_sec=240, max_turns=10
  )
  assert isinstance(fallback, harness._PhaseBudget)
  assert fallback.max_turns == 10

  called_args: dict = {}

  class MockP6Budget(Budget):
    def sub_budget(self, *, phase_deadline=None, max_turns=None, phase_wrap_up_sec=None):
      called_args.update(
          phase_deadline=phase_deadline,
          max_turns=max_turns,
          phase_wrap_up_sec=phase_wrap_up_sec,
      )
      return "child-budget"

  p6_budget = MockP6Budget(bridge, wrap_up_sec=240, max_turns=100)
  child = harness._make_phase_budget(
      p6_budget, bridge, phase_deadline=123.0, wrap_up_sec=240, max_turns=15, phase_wrap_up_sec=30.0
  )
  assert child == "child-budget"
  assert called_args == {"phase_deadline": 123.0, "max_turns": 15, "phase_wrap_up_sec": 30.0}


def test_tracked_model_and_toolbox_p6_hooks(tmp_path):
  # Starter Context & Budget: clean no-op / pass-through
  starter_ctx = Context("sys", "user")
  assert harness._pin_note(starter_ctx, "note") is False

  class MockP6Ctx(Context):
    def __init__(self, system: str, user: str):
      super().__init__(system, user)
      self.notes: list[str] = []

    def pin_note(self, text: str) -> None:
      self.notes.append(text)

  p6_ctx = MockP6Ctx("sys", "user")
  assert harness._pin_note(p6_ctx, "  check D/C  ") is True
  assert harness._pin_note(p6_ctx, "   ") is False
  assert p6_ctx.notes == ["check D/C"]

  class MockP6Budget:
    def __init__(self):
      self.calls = 0
      self.input_tokens = 0
      self.output_tokens = 0
      self.cached_tokens = 0
      self.recorded_calls: list[tuple[str, str, str]] = []

    def record_usage(self, usage: dict[str, int]) -> None:
      self.calls += 1
      self.input_tokens += usage.get("input", 0)
      self.output_tokens += usage.get("output", 0)
      self.cached_tokens += usage.get("cache_read", 0)

    def record_call(self, name: str, args: str, result: str) -> str:
      self.recorded_calls.append((name, args, result))
      return "\n[stall warning]" if len(self.recorded_calls) >= 2 else ""

  class UsageModel:
    async def chat(self, bridge, messages, tools=None, tool_choice="auto", timeout_sec=None):
      return Reply(
          message={"role": "assistant", "content": "ok"},
          text="ok",
          tool_calls=[],
          finish_reason="stop",
          usage={"input": 120, "output": 30, "cache_read": 50},
      )

  async def go():
    bridge = LocalBridge(tmp_path, "task", verbose=False)
    starter_budget = Budget(bridge, wrap_up_sec=240, max_turns=10)
    assert harness._usage_summary(starter_budget) == ""

    base_box = Toolbox(bridge)
    tracked_starter_box = harness._TrackedToolbox(base_box, starter_budget)
    out, _ = await tracked_starter_box.call("convert_units", '{"value": 1, "from_unit": "m", "to_unit": "cm"}')
    assert "100" in out and "stall" not in out

    tracked_starter_model = harness._TrackedModel(UsageModel(), starter_budget)
    r0 = await tracked_starter_model.chat(bridge, [])
    assert r0.text == "ok"

    p6_budget = MockP6Budget()
    tracked_model = harness._TrackedModel(UsageModel(), p6_budget)
    await tracked_model.chat(bridge, [])
    assert harness._usage_summary(p6_budget) == "tokens(in=120, out=30, cached=50, calls=1)"

    tracked_box = harness._TrackedToolbox(base_box, p6_budget)
    out1, _ = await tracked_box.call("convert_units", '{"value": 1, "from_unit": "m", "to_unit": "cm"}')
    out2, _ = await tracked_box.call("convert_units", '{"value": 1, "from_unit": "m", "to_unit": "cm"}')
    assert "[stall warning]" not in out1
    assert out2.endswith("\n[stall warning]")
    assert len(p6_budget.recorded_calls) == 2

  asyncio.run(go())


def test_solve_triggers_p6_usage_rollup_stall_and_pin_note(tmp_path, monkeypatch):
  monkeypatch.setenv("PLE_ENABLE_RECON", "1")
  monkeypatch.setenv("PLE_ENABLE_PLANNER", "1")
  monkeypatch.setenv("PLE_ENABLE_REVIEWER", "1")
  monkeypatch.setenv("PLE_VERIFY_ROUNDS", "1")

  pinned_all: list[dict[str, str]] = []
  notes_all: list[list[str]] = []
  budgets_all: list = []

  class FakeP6Context(Context):
    def __init__(self, system: str, user: str):
      super().__init__(system, user)
      self.pinned: dict[str, str] = {}
      self.notes: list[str] = []
      pinned_all.append(self.pinned)
      notes_all.append(self.notes)

    def set_pinned(self, key: str, text: str) -> None:
      self.pinned[key] = text

    def pin_note(self, text: str) -> None:
      self.notes.append(text)

  class FakeP6Budget(Budget):
    def __init__(self, bridge, wrap_up_sec=240, max_turns=100, parent=None):
      super().__init__(bridge, wrap_up_sec=wrap_up_sec, max_turns=max_turns)
      self._parent = parent
      self.calls = 0
      self.input_tokens = 0
      self.output_tokens = 0
      self.cached_tokens = 0
      self.fail_count = 0
      budgets_all.append(self)

    def sub_budget(self, *, phase_deadline=None, max_turns=None, phase_wrap_up_sec=None):
      return FakeP6Budget(self.bridge, self.wrap_up_sec, max_turns or self.max_turns, parent=self)

    def record_usage(self, usage: dict[str, int]) -> None:
      self.calls += 1
      self.input_tokens += usage.get("input", 0)
      self.output_tokens += usage.get("output", 0)
      self.cached_tokens += usage.get("cache_read", 0)
      if self._parent is not None:
        self._parent.record_usage(usage)

    def record_call(self, name: str, args: str, result: str) -> str:
      if result.startswith("error:"):
        self.fail_count += 1
        if self.fail_count >= 2:
          return "\n[stall warning: repeated failure]"
      return ""

  seen_stall_nudge = False

  class FakeModel:
    async def chat(self, bridge, messages, tools=None, tool_choice="auto", timeout_sec=None):
      nonlocal seen_stall_nudge
      sys_msg = messages[0]["content"]
      u = {"input": 100, "output": 20, "cache_read": 10}
      if "planning a task" in sys_msg:
        return Reply({"role": "assistant", "content": "PLAN: do task"}, "PLAN: do task", [], "stop", u)
      if "peer reviewer" in sys_msg:
        return Reply(
            {"role": "assistant", "content": "VERDICT: FAIL\n1. [error] output/a.md: add units"},
            "VERDICT: FAIL\n1. [error] output/a.md: add units",
            [],
            "stop",
            u,
        )
      tool_results = [m for m in messages if m["role"] == "tool"]
      if len(tool_results) < 2:
        r = _tool_reply(f"c{len(tool_results)}", "nope", {})
        r.usage = u
        return r
      if any("[stall warning: repeated failure]" in m["content"] for m in tool_results):
        seen_stall_nudge = True
      return Reply({"role": "assistant", "content": "Done output/a.md"}, "Done output/a.md", [], "stop", u)

  async def fake_recon(session):
    return "./input/a.csv"

  async def fake_verify(b, checklist, final_message):
    return []

  monkeypatch.setattr(harness, "Context", FakeP6Context)
  monkeypatch.setattr(harness, "Budget", FakeP6Budget)
  monkeypatch.setattr(harness, "make_model", FakeModel)
  monkeypatch.setattr(harness, "_run_recon", fake_recon)
  monkeypatch.setattr(harness.verify, "verify", fake_verify)

  bridge = LocalBridge(tmp_path, "Write output/a.md", timeout_sec=3600, verbose=False)
  asyncio.run(harness.solve(bridge))

  assert seen_stall_nudge is True
  # Planner pinned workspace_files; Executor pinned workspace_files + deliverables + execution_plan.
  assert pinned_all[0]["workspace_files"] == "./input/a.csv"
  assert pinned_all[1]["deliverables"] == "- output/a.md"
  assert "PLAN: do task" in pinned_all[1]["execution_plan"]
  # Fix round pinned verification findings note into Executor context.
  assert any("Round 1 verification findings" in n for n in notes_all[1])
  # Parent base_budget rolled up all 6 model calls (1 plan + 3 exec + 1 review + 1 fix).
  root = budgets_all[0]
  assert root.calls == 6
  assert root.input_tokens == 600
  assert any("total tokens(in=600, out=120, cached=60, calls=6)" in line for line in bridge.logs)


def test_dynamic_p7_engineering_tool_hints(tmp_path):
  bridge = LocalBridge(tmp_path, "Inspect model.ifc and check beam.", verbose=False)
  checklist = Checklist(deliverables=["output/report.md"], formats=["md"], discipline="structural")

  # Starter Toolbox lacks run_python and ifc_query -> zero extra noise.
  starter_box = Toolbox(bridge)
  assert harness._format_engineering_tools(starter_box, "planner") == ""
  assert harness._format_engineering_tools(starter_box, "executor") == ""
  assert harness._format_engineering_tools(starter_box, "reviewer") == ""
  assert "run_python" not in harness.planner_system_prompt(bridge, checklist, starter_box)
  assert "ifc_query" not in harness.executor_system_prompt(bridge, checklist, starter_box)
  assert "run_python" not in harness.reviewer_system_prompt(bridge, checklist, starter_box)

  # Simulated P7 Toolbox with run_python and ifc_query (also wrapped by _ReadOnlyToolbox).
  p7_box = Toolbox(bridge)
  p7_box.specs = p7_box.specs + [
      {"type": "function", "function": {"name": "run_python"}},
      {"type": "function", "function": {"name": "ifc_query"}},
  ]
  ro_p7_box = harness._ReadOnlyToolbox(p7_box)

  plan_prompt = harness.planner_system_prompt(bridge, checklist, ro_p7_box)
  exec_prompt = harness.executor_system_prompt(bridge, checklist, p7_box)
  rev_prompt = harness.reviewer_system_prompt(bridge, checklist, ro_p7_box)

  assert "`run_python`: use only for read-only data inspection" in plan_prompt
  assert "`ifc_query`" in plan_prompt
  assert "`run_python`: use for reproducible engineering calculations" in exec_prompt
  assert "`ifc_query`" in exec_prompt
  assert "`run_python`: use to independently recompute" in rev_prompt
  assert "`ifc_query`" in rev_prompt


def test_verify_zip_deliverables(tmp_path):
  async def go():
    bridge = LocalBridge(tmp_path, "task", verbose=False)
    await bridge.write_file("output/good.zip", _make_zip_bytes({"calc.py": b"print(1)", "memo.md": b"# Hi"}))
    await bridge.write_file("output/corrupt.zip", b"not a zip file")
    await bridge.write_file("output/empty.zip", _make_zip_bytes({}))
    await bridge.write_file("output/empty_member.zip", _make_zip_bytes({"ok.txt": b"x", "blank.txt": b""}))

    checklist = Checklist(
        deliverables=["output/good.zip", "output/corrupt.zip", "output/empty.zip", "output/missing.zip"],
        formats=["zip"],
        discipline="structural",
    )
    issues, contents = await harness._verify_zip_deliverables(
        bridge, checklist, ["output/empty_member.zip"]
    )
    assert contents["output/good.zip"] == ["calc.py", "memo.md"]
    assert contents["output/empty.zip"] == []
    assert set(contents["output/empty_member.zip"]) == {"ok.txt", "blank.txt"}

    by_where = {(i.severity, i.where): i.message for i in issues}
    assert ("error", "output/corrupt.zip") in by_where
    assert ("error", "output/empty.zip") in by_where
    assert ("warning", "output/empty_member.zip") in by_where
    # missing.zip is skipped here because verify.verify already handles missing files.
    assert not any(i.where == "output/missing.zip" for i in issues)

  asyncio.run(go())


def test_parse_review_variants():
  assert harness.parse_review("") == (True, [])
  assert harness.parse_review("PASS") == (True, [])
  assert harness.parse_review("VERDICT: PASS") == (True, [])
  assert harness.parse_review("Looks good overall.\nVERDICT: PASS") == (True, [])

  passed, issues = harness.parse_review(
      "VERDICT: FAIL\n"
      "1. [error] output/report.docx: wrong moment calculation\n"
      "2. [warning] final_message: units omitted"
  )
  assert not passed
  assert len(issues) == 2
  assert issues[0] == Issue("error", "output/report.docx", "wrong moment calculation")
  assert issues[1] == Issue("warning", "final_message", "units omitted")

  passed, issues = harness.parse_review(
      "VERDICT: FAIL\n"
      "1. Missing governing code citation\n"
      "2. Incorrect shear check"
  )
  assert not passed
  assert [i.severity for i in issues] == ["error", "error"]
  assert "Missing governing code citation" in issues[0].message

  passed, issues = harness.parse_review("The table formatting looks inconsistent.")
  assert not passed
  assert len(issues) == 1 and issues[0].severity == "warning"

  # Even if PASS appears, explicit [error] overrides it.
  passed, issues = harness.parse_review("VERDICT: PASS\n1. [error] a.md: missing")
  assert not passed
  assert len(issues) == 1 and issues[0].severity == "error"


def test_solve_recon_planner_executor_reviewer_fix_and_pass(tmp_path, monkeypatch):
  monkeypatch.setenv("PLE_ENABLE_RECON", "1")
  monkeypatch.setenv("PLE_ENABLE_PLANNER", "1")
  monkeypatch.setenv("PLE_ENABLE_REVIEWER", "1")
  monkeypatch.setenv("PLE_VERIFY_ROUNDS", "2")

  observed: dict[str, list] = {
      "planner_tools": [],
      "planner_user": [],
      "executor_user": [],
      "reviewer_contexts": [],
      "calls": [],
  }

  class MultiRoleFakeModel:
    async def chat(self, bridge, messages, tools=None, tool_choice="auto", timeout_sec=None):
      sys_msg = messages[0]["content"]
      tool_names = [t["function"]["name"] for t in (tools or [])]

      if "planning a task" in sys_msg:
        observed["calls"].append("planner")
        observed["planner_tools"].append(tool_names)
        observed["planner_user"].append(messages[1]["content"])
        return _text_reply("PLAN: write output/result.zip containing result.md with value 42 kN.")

      if "peer reviewer" in sys_msg:
        observed["calls"].append("reviewer")
        observed["reviewer_contexts"].append(messages)
        reviewer_call_num = observed["calls"].count("reviewer")
        if reviewer_call_num == 1:
          return _text_reply(
              "VERDICT: FAIL\n1. [error] output/result.md: add safety factor note"
          )
        return _text_reply("VERDICT: PASS")

      # Executor phase
      observed["calls"].append("executor")
      if not observed["executor_user"]:
        observed["executor_user"].append(messages[1]["content"])
      has_fix_prompt = any(
          m["role"] == "user" and "A check of your work found these problems:" in str(m.get("content"))
          for m in messages
      )
      exec_tool_results = [m for m in messages if m["role"] == "tool"]
      if not exec_tool_results:
        assert "PLAN: write output/result.zip" in messages[1]["content"]
        return _tool_reply(
            "c1", "write_file", {"path": "output/result.md", "content": "Value = 42 kN"}
        )
      if has_fix_prompt and len(exec_tool_results) == 1:
        return _tool_reply(
            "c2",
            "write_file",
            {"path": "output/result.md", "content": "Value = 42 kN; SF = 2.0"},
        )
      return _text_reply("Wrote output/result.md and output/result.zip with value 42 kN and SF = 2.0.")

  monkeypatch.setattr(harness, "make_model", MultiRoleFakeModel)

  async def fake_recon(session):
    return "./input/beam.csv\n./output/result.zip"

  async def fake_verify(b, checklist, final_message):
    return []

  monkeypatch.setattr(harness, "_run_recon", fake_recon)
  monkeypatch.setattr(harness.verify, "verify", fake_verify)

  async def go():
    bridge = LocalBridge(tmp_path, "Write output/result.zip and output/result.md.", timeout_sec=3600, verbose=False)
    await bridge.write_file("output/result.zip", _make_zip_bytes({"result.md": b"Value = 42 kN"}))
    final = await harness.solve(bridge)
    return final, bridge

  final, bridge = asyncio.run(go())

  assert observed["calls"] == ["planner", "executor", "executor", "reviewer", "executor", "executor", "reviewer"]
  assert "write_file" not in observed["planner_tools"][0]
  assert "write_document" not in observed["planner_tools"][0]
  # Auto-recon listing flowed to both Planner and Executor.
  assert "./input/beam.csv" in observed["planner_user"][0]
  assert "./input/beam.csv" in observed["executor_user"][0]
  # Reviewer started fresh: never saw Executor's tool-call history, and DID see zip contents.
  for rctx in observed["reviewer_contexts"]:
    assert not any(m["role"] == "tool" for m in rctx)
    assert "## ZIP Archive Contents" in rctx[1]["content"]
    assert "result.md" in rctx[1]["content"]
  # Final message must be the Executor's summary, never "VERDICT: PASS".
  assert "VERDICT" not in bridge.final_message
  assert "result.md" in final
  assert (tmp_path / "app" / "output" / "result.md").read_text() == "Value = 42 kN; SF = 2.0"


def test_ablation_flags_skip_recon_planner_and_reviewer(tmp_path, monkeypatch):
  monkeypatch.setenv("PLE_ENABLE_RECON", "0")
  monkeypatch.setenv("PLE_ENABLE_PLANNER", "0")
  monkeypatch.setenv("PLE_ENABLE_REVIEWER", "0")
  monkeypatch.setenv("PLE_VERIFY_ROUNDS", "1")

  calls: list[str] = []
  recon_called = False

  async def spy_recon(session):
    nonlocal recon_called
    recon_called = True
    return "./x"

  class SimpleFakeModel:
    async def chat(self, bridge, messages, tools=None, tool_choice="auto", timeout_sec=None):
      sys_msg = messages[0]["content"]
      if "planning a task" in sys_msg:
        calls.append("planner")
      elif "peer reviewer" in sys_msg:
        calls.append("reviewer")
      else:
        calls.append("executor")
      return _text_reply("Done: output/a.md")

  monkeypatch.setattr(harness, "_run_recon", spy_recon)
  monkeypatch.setattr(harness, "make_model", SimpleFakeModel)

  async def fake_verify(b, checklist, final_message):
    return []

  monkeypatch.setattr(harness.verify, "verify", fake_verify)

  bridge = LocalBridge(tmp_path, "Write output/a.md", timeout_sec=3600, verbose=False)
  final = asyncio.run(harness.solve(bridge))
  assert recon_called is False
  assert calls == ["executor"]
  assert "Done: output/a.md" in final


def test_cancel_during_reviewer_preserves_executor_final_message(tmp_path, monkeypatch):
  monkeypatch.setenv("PLE_ENABLE_RECON", "0")
  monkeypatch.setenv("PLE_ENABLE_PLANNER", "0")
  monkeypatch.setenv("PLE_ENABLE_REVIEWER", "1")
  monkeypatch.setenv("PLE_VERIFY_ROUNDS", "1")

  class StuckReviewerModel:
    async def chat(self, bridge, messages, tools=None, tool_choice="auto", timeout_sec=None):
      sys_msg = messages[0]["content"]
      if "peer reviewer" in sys_msg:
        # Pretend reviewer emitted partial text before hanging.
        bridge.final_message = "Reviewer noise that must NOT leak"
        await asyncio.sleep(3600)
      return _text_reply("Executor summary preserved.")

  async def fake_verify(b, checklist, final_message):
    return []

  monkeypatch.setattr(harness, "make_model", StuckReviewerModel)
  monkeypatch.setattr(harness.verify, "verify", fake_verify)

  async def go():
    port = _free_port()
    server = asyncio.create_task(taskbridge.serve_forever(harness.solve, port))
    try:
      return await run_task(
          f"ws://127.0.0.1:{port}",
          str(tmp_path),
          "Write output/a.md",
          verbose=False,
          cancel_after=1.0,
      )
    finally:
      server.cancel()

  out = asyncio.run(go())
  assert out["ended_by"] == "done"
  assert out["ended_at"] - out["cancelled_at"] < 10
  assert out["final_message"] == "Executor summary preserved."


def test_solve_in_process_scripted_toy_task(tmp_path, monkeypatch):
  monkeypatch.setenv("PLE_SCRIPTED_MODEL", "1")
  monkeypatch.setenv("PLE_ENABLE_RECON", "1")
  monkeypatch.setenv("PLE_ENABLE_PLANNER", "1")
  monkeypatch.setenv("PLE_ENABLE_REVIEWER", "1")
  monkeypatch.setenv("PLE_VERIFY_ROUNDS", "1")

  if os.name == "nt":
    # On Windows, Git Bash often resolves `python3` to the Microsoft Store stub.
    shim_dir = tmp_path / "_bin"
    shim_dir.mkdir(exist_ok=True)
    exe_posix = pathlib.Path(sys.executable).as_posix()
    shim = shim_dir / "python3"
    shim.write_text(f'#!/bin/sh\nexec "{exe_posix}" "$@"\n', encoding="utf-8")
    monkeypatch.setenv("PATH", f"{shim_dir}{os.pathsep}{os.environ.get('PATH', '')}")

  shutil.copytree(CORE / "examples/toy_task/app", tmp_path / "app")
  bridge = LocalBridge(
      tmp_path,
      (CORE / "examples/toy_task/instruction.md").read_text(),
      timeout_sec=3600,
      verbose=False,
  )
  final = asyncio.run(harness.solve(bridge))
  assert "report.docx" in final
  assert (tmp_path / "app/output/report.docx").stat().st_size > 0
