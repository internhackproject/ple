"""P8: the verifier on good, missing, malformed and unreadable deliverables."""

import asyncio
import io
import json
import socket
import sys
import time
import zipfile

import pytest

from ple_core import readers, taskbridge, verify, writers
from ple_core.bridge import LocalBridge
from ple_core.types import Checklist, Doc, Issue, Reply


def check(tmp_path, files, deliverables=None, final=None, bridge_cls=LocalBridge):
  """Writes `files`, verifies `deliverables` (default: all of them) -> (issues, logs)."""
  async def go():
    b = bridge_cls(tmp_path, "task", verbose=False)
    for path, data in files.items():
      await b.write_file(path, data)
    paths = list(files) if deliverables is None else deliverables
    message = " ".join(paths) if final is None else final
    return await verify.verify(b, Checklist(paths, [], "general"), message or "done"), b.logs
  return asyncio.run(go())


# --- Never crash, never claim "missing" without knowing it ---


def test_missing_empty_and_folder(tmp_path):
  (tmp_path / "app/output/dir.docx").mkdir(parents=True)
  issues, _ = check(tmp_path, {"output/empty.md": ""},
                    ["output/none.md", "output/empty.md", "output/dir.docx", "output/"])
  assert [(i.severity, i.where) for i in issues if i.where != "final_message"] == [
      ("error", "output/none.md"), ("error", "output/empty.md"), ("error", "output/dir.docx")]
  assert "does not exist" in issues[0].message  # P5's classifier looks for these words
  assert "is empty" in issues[1].message
  assert "folder" in issues[2].message


def test_file_over_the_read_limit_is_logged_not_reported(tmp_path, monkeypatch):
  monkeypatch.setattr(verify, "MAX_READ_BYTES", 10)
  issues, logs = check(tmp_path, {"output/big.pdf": b"x" * 11, "output/bad.pdf": b"junk"})
  assert [i.where for i in issues] == ["output/bad.pdf"]  # the next file is still checked
  assert any("could not check output/big.pdf" in line for line in logs)


def test_read_error_is_logged_and_other_files_are_checked(tmp_path):
  class Flaky(LocalBridge):
    async def read_file(self, path):
      if "a.docx" in path:
        raise taskbridge.TaskError("the container is not answering")
      return await super().read_file(path)

  issues, logs = check(tmp_path, {"output/a.docx": b"x", "output/b.docx": b"junk"}, bridge_cls=Flaky)
  assert [i.where for i in issues] == ["output/b.docx"]
  assert any("not answering" in line for line in logs)


def test_failed_size_check_is_not_reported_as_missing(tmp_path):
  class TimedOut(LocalBridge):
    async def exec(self, command, timeout_sec=120):
      return {"exit_code": 124, "output": "", "truncated": False, "timed_out": True}

  issues, logs = check(tmp_path, {"output/a.md": "x"}, bridge_cls=TimedOut)
  assert issues == []
  assert any("size check failed" in line for line in logs)


def test_slow_check_times_out(tmp_path, monkeypatch):
  monkeypatch.setattr(verify, "CHECK_TIMEOUT_SEC", 0.05)
  monkeypatch.setattr(verify, "_content_problems", lambda path, data: time.sleep(0.3))
  issues, logs = check(tmp_path, {"output/a.md": "x"})
  assert issues == [] and any("TimeoutError" in line for line in logs)


def test_library_missing_in_the_harness_is_not_the_agents_fault(tmp_path, monkeypatch):
  note = "could not parse as .docx: ModuleNotFoundError: No module named 'docx'"
  monkeypatch.setattr(readers, "parse_bytes", lambda name, data: Doc(name, "binary", note=note))
  issues, logs = check(tmp_path, {"output/a.docx": b"x"})
  assert issues == [] and logs


def test_cancel_is_passed_on(tmp_path):
  class Stopped(LocalBridge):
    async def exec(self, command, timeout_sec=120):
      raise taskbridge.Cancelled()

  with pytest.raises(taskbridge.Cancelled):
    check(tmp_path, {"output/a.md": "x"}, bridge_cls=Stopped)


# --- Zip deliverables ---


def make_zip(files):
  buf = io.BytesIO()
  with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
    for name, data in files.items():
      z.writestr(name, data)
  return buf.getvalue()


def test_zip_path_is_a_deliverable():
  c = verify.extract_checklist("Package everything in /data/job/output/submission.zip.")
  assert c.deliverables == ["/data/job/output/submission.zip"]
  assert "zip" in c.formats


def test_missing_zip(tmp_path):
  issues, _ = check(tmp_path, {}, ["output/submission.zip"])
  assert [i.severity for i in issues] == ["error"] and "does not exist" in issues[0].message


def test_good_zip(tmp_path):
  good = make_zip({"docs/": b"", "__MACOSX/._a.json": b"\x00\x05", "docs/memo.docx": writers.render("memo.docx", "# Memo\nOK"), "inner.zip": b"any"})
  assert check(tmp_path, {"output/s.zip": good}) == ([], [])


@pytest.mark.parametrize("data, words", [
    (b"not a zip", "not a valid zip"),
    (make_zip({}), "empty"),
    (make_zip({"only_a_folder/": b""}), "empty"),
    (make_zip({"docs/memo.docx": b"junk"}), "docs/memo.docx in the archive: the file does not open"),
])
def test_bad_zip(tmp_path, data, words):
  issues, _ = check(tmp_path, {"output/s.zip": data})
  assert [(i.severity, i.where) for i in issues] == [("error", "output/s.zip")]
  assert words in issues[0].message


def test_damaged_and_password_protected_zip(tmp_path):
  damaged = bytearray(make_zip({"a.md": b"some text " * 50}))
  damaged[40] ^= 0xFF  # inside the compressed data
  locked = bytearray(make_zip({"a.md": b"text"}))
  locked[6] |= 1  # the "encrypted" flag, in the local header and the directory
  locked[locked.index(b"PK\x01\x02") + 8] |= 1
  issues, _ = check(tmp_path, {"output/d.zip": bytes(damaged), "output/l.zip": bytes(locked)})
  assert "damaged" in issues[0].message and "password" in issues[1].message


def test_zip_limits_are_logged(tmp_path, monkeypatch):
  monkeypatch.setattr(verify, "MAX_ZIP_FILES", 2)
  monkeypatch.setattr(verify, "MAX_ZIP_BYTES", 10)
  issues, logs = check(tmp_path, {"output/s.zip": make_zip({"big.docx": b"x" * 11, "b.docx": b"junk", "c.docx": b"junk"})})
  assert len(issues) == 1 and "b.docx" in issues[0].message
  assert any("big.docx was not checked" in line for line in logs)
  assert any("first 2 of 3" in line for line in logs)


# --- Which files does the task ask for? ---


@pytest.mark.parametrize("text, expected", [
    # outputs
    ("Write output/report.docx", ["output/report.docx"]),
    ("Write the memo to memo.docx and a table to results.csv.", ["memo.docx", "results.csv"]),
    ("Save `output/a.docx` and \"output/b.xlsx\"", ["output/a.docx", "output/b.xlsx"]),
    ("The report goes in output/report.pdf", ["output/report.pdf"]),
    ("Deliver a design check, report.docx, with the results", ["report.docx"]),
    ("Create a report from the data as report.docx", ["report.docx"]),
    ("Save the drawing as plan.svg and the page as index.html", ["plan.svg", "index.html"]),
    ("Save the corrected model back to input/model.ifc", ["input/model.ifc"]),
    # inputs named next to outputs
    ("Use input/loads.csv to produce output/report.docx.", ["output/report.docx"]),
    ("Using the file loads.csv, write report.docx", ["report.docx"]),
    ("Read a.csv, b.csv and c.pdf and write d.docx", ["d.docx"]),
    ("Create results.xlsx from survey.csv", ["results.xlsx"]),
    ("Produce the schedule based on the attached spec.pdf", []),
    ("Read input/spec.pdf.", []),
    # names with spaces
    ("Write output/Design Memo.docx", ["output/Design Memo.docx"]),
    ("Save it as `Design Memo.docx`", ["Design Memo.docx"]),
    ("Run `python make.py report.docx` to create it", ["make.py", "report.docx"]),
    ("Put logs in output/run and create memo.docx", ["memo.docx"]),
    # told not to
    ("Do not create draft.docx", []),
    ("Do not modify output/baseline.xlsx.", []),
    ("Do not create draft.docx; write final.docx", ["final.docx"]),
    ("Do not create any file other than output/a.docx", ["output/a.docx"]),
    ("Do not forget to write report.docx", ["report.docx"]),
    # lists
    ("Deliverables:\n- report.docx: the memo\n- calc.xlsx and plan.pdf", ["report.docx", "calc.xlsx", "plan.pdf"]),
    ("## Deliverables\n\n1. report.docx\n2. calc.xlsx\n\nThe site is described in site.pdf.",
     ["report.docx", "calc.xlsx"]),
    ("Save these to /data/output/:\n- report.docx\n- /data/output/calc.xlsx",
     ["/data/output/report.docx", "/data/output/calc.xlsx"]),
    ("Save to ./output/:\n- report.docx", ["./output/report.docx"]),
    ("Input files:\n- loads.csv\n- spec.pdf", []),
    ("Create the memo using these inputs:\n- loads.csv", []),
])
def test_which_files_are_deliverables(text, expected):
  assert verify.extract_checklist(text).deliverables == expected


def test_missing_file_found_elsewhere(tmp_path):
  (tmp_path / "app").mkdir()
  (tmp_path / "app/out").mkdir()
  (tmp_path / "app/out/report.md").write_text("x")
  issues, _ = check(tmp_path, {}, ["report.md", "output/report.md"])
  assert [(i.severity, i.where) for i in issues] == [("error", "output/report.md"), ("warning", "report.md")]
  assert all("./out/report.md" in i.message for i in issues)
  assert "does not exist" in issues[0].message


def test_misplaced_file_is_still_opened(tmp_path):
  issues, _ = check(tmp_path, {"out/report.docx": b"junk"}, ["report.docx"])
  assert [(i.severity, i.where) for i in issues] == [("error", "./out/report.docx"), ("warning", "report.docx")]


def test_input_with_the_same_name_does_not_hide_a_missing_file(tmp_path):
  issues, _ = check(tmp_path, {"input/results.csv": "a,b"}, ["results.csv"])
  assert [i.severity for i in issues] == ["error"] and "does not exist" in issues[0].message


def test_missing_file_is_reported_even_if_the_search_fails(tmp_path):
  class NoFind(LocalBridge):
    async def exec(self, command, timeout_sec=120):
      if command.startswith("find"):
        raise taskbridge.TaskError("no processes left")
      return await super().exec(command, timeout_sec)

  issues, _ = check(tmp_path, {}, ["report.md"], bridge_cls=NoFind)
  assert [i.severity for i in issues] == ["error"]


# --- Blank and invalid files ---


def make_pdf(draw=None, password=None):
  from reportlab.pdfgen import canvas
  buf = io.BytesIO()
  c = canvas.Canvas(buf, encrypt=password)
  if draw:
    draw(c)
  c.showPage()
  c.save()
  return buf.getvalue()


def make_xlsx(cells=None, chart=False):
  import openpyxl
  from openpyxl.chart import BarChart
  wb = openpyxl.Workbook()
  for ref, value in (cells or {}).items():
    wb.active[ref] = value
  if chart:
    wb.active.add_chart(BarChart(), "A1")
  buf = io.BytesIO()
  wb.save(buf)
  return buf.getvalue()


def make_docx(image=False):
  import docx
  from PIL import Image
  d = docx.Document()
  if image:
    png = io.BytesIO()
    Image.new("RGB", (20, 20), "red").save(png, format="PNG")
    d.add_picture(io.BytesIO(png.getvalue()))
  buf = io.BytesIO()
  d.save(buf)
  return buf.getvalue()


def make_dxf():
  import ezdxf
  text = io.StringIO()
  doc = ezdxf.new()
  doc.modelspace().add_line((0, 0), (1, 1))
  doc.write(text)
  return text.getvalue()


@pytest.mark.parametrize("name, data, words", [
    ("a.pdf", b"junk", "does not open"),
    ("a.pdf", make_pdf(), "blank"),
    ("a.pdf", make_pdf(lambda c: c.drawString(50, 700, "   ")), "blank"),
    ("a.pdf", make_pdf(lambda c: c.drawString(50, 700, "secret"), "pw"), "password"),
    ("a.xlsx", b"junk", "does not open"),
    ("a.xlsx", make_xlsx(), "blank"),
    ("a.xlsx", make_xlsx({"A1": "load", "B2": "#REF!"}), "sheet 1 B2"),
    ("a.xlsx", make_xlsx({"A1": "=#REF!*2"}), "sheet 1 A1"),
    ("a.docx", b"# Markdown saved as Word", "does not open"),
    ("a.docx", make_docx(), "no text"),
    ("a.json", b'{"a": 1,\n bad', "line 2"),
    ("a.py", b"x = 1\ndef (:\n", "line 2"),
    ("a.ifc", b"junk", "does not open"),
    ("a.dxf", b"junk", "does not open"),
    ("a.csv", b"\x00\x01", "does not open"),
    ("a.csv", b" \n \n", "no text"),
    ("a.md", b"  \n", "no text"),
])
def test_blank_or_invalid_file_is_an_error(tmp_path, name, data, words):
  issues, _ = check(tmp_path, {f"output/{name}": data})
  assert [(i.severity, i.where) for i in issues] == [("error", f"output/{name}")]
  assert words in issues[0].message


@pytest.mark.parametrize("name, data", [
    ("text.pdf", make_pdf(lambda c: c.drawString(50, 700, "M = 56 kNm"))),
    ("drawing.pdf", make_pdf(lambda c: c.line(0, 0, 100, 100))),
    ("chart.xlsx", make_xlsx(chart=True)),
    ("na.xlsx", make_xlsx({"A1": "#N/A", "A2": 0})),
    ("image.docx", make_docx(image=True)),
    ("bom.json", b'\xef\xbb\xbf{"a": 1}'),
    ("solution.py", b"import does_not_exist\nraise SystemExit(1)\n"),  # parsed, never run
    ("ragged.csv", b"Title\n\na,b,c\n1,2,3\n"),
    ("plan.dxf", make_dxf()),
    ("model.ifc", writers.render("model.ifc", "# Frame")),
    ("notes.md", b"All items are done; the TODOs list is closed."),
])
def test_unusual_but_valid_file_passes(tmp_path, name, data):
  assert check(tmp_path, {f"output/{name}": data}) == ([], [])


@pytest.mark.parametrize("name", ["a.docx", "a.pdf", "a.md"])
def test_placeholder_is_a_warning(tmp_path, name):
  data = writers.render(name, "# Report\n\nTODO check loads. [insert table here]")
  issues, _ = check(tmp_path, {f"output/{name}": data})
  assert [i.severity for i in issues] == ["warning"]
  assert "TODO" in issues[0].message and "[insert table here]" in issues[0].message


def test_formulas_without_saved_values_are_only_logged(tmp_path):
  issues, logs = check(tmp_path, {"output/a.xlsx": make_xlsx({"A1": 1, "A2": "=A1*2"})})
  assert issues == [] and any("no saved value" in line for line in logs)


def test_files_inside_a_zip_get_the_same_checks(tmp_path):
  data = make_zip({"calc.json": b"{bad", "solution.py": b"def (", "ok.csv": b"a,b\n1,2\n"})
  issues, _ = check(tmp_path, {"output/s.zip": data})
  assert [i.severity for i in issues] == ["error", "error"]
  assert "calc.json in the archive" in issues[0].message and "solution.py in the archive" in issues[1].message


# --- Feedback to the agent ---


@pytest.mark.parametrize("text, found", [
    ("Wrote output/r.md.", True), ("See `r.md`, done", True), ("(r.md)", True),
    ("Wrote other.md", False), ("Wrote for-r.md", False), ("Wrote r.md.bak", False), ("Done", False),
])
def test_summary_must_name_the_exact_file(tmp_path, text, found):
  issues, _ = check(tmp_path, {"output/r.md": "x"}, final=text)
  assert [i.where for i in issues] == ([] if found else ["final_message"])


def test_empty_summary_is_an_error(tmp_path):
  b = LocalBridge(tmp_path, "task", verbose=False)
  issues = asyncio.run(verify.verify(b, Checklist([], [], "general"), "  "))
  assert [(i.severity, i.where) for i in issues] == [("error", "final_message")]


def test_errors_come_first_without_duplicates(tmp_path):
  issues, _ = check(tmp_path, {"output/a.md": "TODO"}, ["output/a.md", "output/b.md", "output/b.md"])
  assert [(i.severity, i.where) for i in issues] == [("error", "output/b.md"), ("warning", "output/a.md")]


def test_issues_prompt():
  issues = [Issue("warning", f"w{n}.md", "odd") for n in range(25)] + [Issue("error", "a.zip", "does not exist")]
  lines = verify.issues_prompt(issues).splitlines()
  assert lines[0] == "A check of your work found these problems:"  # ScriptedModel and Team B rely on it
  assert lines[1] == "- [error] a.zip: does not exist"
  assert "6 more" in lines[21]


def test_p5_classifier_still_understands_the_messages(tmp_path):
  from eval_tools.classifier import classify_failure
  issues, _ = check(tmp_path, {"output/bad.docx": b"junk"}, ["output/none.md", "output/bad.docx"])
  labels = [classify_failure({"id": "t"}, {"verify_issues": [str(i)]}, 0.5).label for i in issues]
  assert labels == ["missing deliverable", "wrong format"]


# --- The whole loop: verifier -> feedback -> fix -> re-check (template harness, fake model) ---


class FakeModel:
  """Answers each turn from a script of texts and (tool, arguments) pairs."""

  def __init__(self, *turns):
    self.turns, self.seen = list(turns), []

  async def chat(self, bridge, messages, tools=None, tool_choice="auto", timeout_sec=None):
    self.seen.append(str(messages[-1]["content"]))
    turn = self.turns.pop(0)
    if isinstance(turn, str):
      return Reply({"role": "assistant", "content": turn}, turn, [], "stop")
    call = {"id": f"c{len(self.seen)}", "type": "function",
            "function": {"name": turn[0], "arguments": json.dumps(turn[1])}}
    return Reply({"role": "assistant", "content": None, "tool_calls": [call]}, "", [call], "tool_calls")


def solve(tmp_path, monkeypatch, instruction, *turns, files=None):
  import harness
  model = FakeModel(*turns)
  monkeypatch.setattr(harness, "make_model", lambda: model)
  monkeypatch.setattr(harness, "VERIFY_ROUNDS", 2)

  async def go():
    b = LocalBridge(tmp_path, instruction, verbose=False)
    for path, data in (files or {}).items():
      await b.write_file(path, data)
    return await harness.solve(b), b.logs
  final, logs = asyncio.run(go())
  assert model.turns == []  # every scripted turn was needed
  return final, logs, model.seen


def test_loop_missing_zip_is_reported_then_fixed(tmp_path, monkeypatch):
  build = "import zipfile; z = zipfile.ZipFile('output/s.zip', 'w'); z.writestr('a.md', 'M = 56 kNm'); z.close()"
  _, logs, seen = solve(
      tmp_path, monkeypatch, "Write everything to output/s.zip", "Wrote s.zip",
      ("bash", {"command": f'mkdir -p output && "{sys.executable}" -c "{build}"'}), "Fixed: s.zip")
  assert "[error] output/s.zip" in seen[1] and "does not exist" in seen[1]
  assert logs[-1] == "verify round 2: 0 issue(s)"


def test_loop_clean_work_costs_no_extra_model_call(tmp_path, monkeypatch):
  _, logs, seen = solve(tmp_path, monkeypatch, "Write output/a.md", "Wrote a.md", files={"output/a.md": "x"})
  assert len(seen) == 1 and logs[-1] == "verify round 1: 0 issue(s)"


def test_loop_survives_a_file_over_the_read_limit(tmp_path, monkeypatch):
  monkeypatch.setattr(verify, "MAX_READ_BYTES", 10)
  final, logs, _ = solve(tmp_path, monkeypatch, "Write output/a.pdf", "Wrote a.pdf",
                         files={"output/a.pdf": b"x" * 11})
  assert final == "Wrote a.pdf" and any("could not check" in line for line in logs)


def test_cancel_during_a_check_still_sends_the_summary(tmp_path, monkeypatch):
  """Over the real WebSocket protocol: time runs out while the verifier is opening a file."""
  import harness
  from fake_evaluator import run_task
  started = []
  monkeypatch.setattr(harness, "make_model", lambda: FakeModel(
      ("write_file", {"path": "output/a.md", "content": "x"}), "Wrote a.md"))
  monkeypatch.setattr(verify, "_content_problems", lambda path, data: started.append(path) or time.sleep(4) or [])
  with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]

  async def go():
    server = asyncio.create_task(taskbridge.serve_forever(harness.solve, port))
    try:
      return await run_task(f"ws://127.0.0.1:{port}", str(tmp_path), "Write output/a.md",
                            verbose=False, cancel_after=1.0)
    finally:
      server.cancel()
  out = asyncio.run(go())
  assert started == ["output/a.md"]
  assert out["ended_by"] == "done" and out["final_message"] == "Wrote a.md"


# --- Gaps found by the audit ---


@pytest.mark.parametrize("text, expected", [
    ("Submit the load calculation report.docx", ["report.docx"]),
    ("Deliver the summary as well as the load schedule loads.xlsx", ["loads.xlsx"]),
    ("Prepare the land use plan.pdf", ["plan.pdf"]),
    ("Load the file loads.csv and write calc.xlsx", ["calc.xlsx"]),
    ("Write calc.xlsx and use the file loads.csv", ["calc.xlsx"]),
    ("Do not edit the template; the output is report.docx", ["report.docx"]),
    ("Submit these files and do not change the names: a.docx, b.xlsx", ["a.docx", "b.xlsx"]),
    ("Do not create the following files: a.docx, b.xlsx", []),
    ("Write solve.py and test it with `python solve.py`", ["solve.py"]),
    ("Deliverables:\n- a.docx\n\nBackground\n- b.docx", ["a.docx"]),
])
def test_load_use_and_negation_wording(text, expected):
  assert verify.extract_checklist(text).deliverables == expected


def test_one_file_cannot_crowd_out_the_others(tmp_path):
  data = make_zip({f"f{n}.json": "{" for n in range(60)})
  issues, _ = check(tmp_path, {"o/s.zip": data}, ["o/s.zip", "o/none.md"])
  assert len(issues) == 12 and "50 more" in issues[10].message
  assert "o/none.md" in verify.issues_prompt(issues)


def test_large_ifc_uses_the_chunked_reader(tmp_path, monkeypatch):
  monkeypatch.setattr(verify, "MAX_READ_BYTES", 100)
  assert check(tmp_path, {"output/m.ifc": writers.render("m.ifc", "# Frame")}) == ([], [])


def test_ifc_over_the_parser_limit_is_only_logged(tmp_path, monkeypatch):
  note = "IFC input exceeds parser byte limit"
  monkeypatch.setattr(verify.readers, "parse_bytes", lambda path, data: Doc(path, "text", "x", note=note))
  issues, logs = check(tmp_path, {"output/m.ifc": b"x"})
  assert issues == [] and any(note in line for line in logs)


def test_one_odd_member_does_not_hide_the_others(tmp_path):
  data = make_zip({"deep.json": "[" * 200_000, "bad.json": "{"})
  issues, logs = check(tmp_path, {"output/s.zip": data})
  assert len(issues) == 1 and "bad.json" in issues[0].message
  assert any("deep.json" in line for line in logs)


def test_pdf_without_pages(tmp_path):
  import pypdf
  buf = io.BytesIO()
  pypdf.PdfWriter().write(buf)
  issues, _ = check(tmp_path, {"output/a.pdf": buf.getvalue()})
  assert [i.severity for i in issues] == ["error"]


def test_pdf_with_only_a_form_field_is_not_blank(tmp_path):
  data = make_pdf(lambda c: c.acroForm.textfield(name="load", x=50, y=700))
  assert check(tmp_path, {"output/form.pdf": data}) == ([], [])


def test_blank_xlsm_and_many_cell_errors(tmp_path):
  issues, _ = check(tmp_path, {"output/a.xlsm": make_xlsx()})
  assert "every cell is blank" in issues[0].message
  issues, _ = check(tmp_path, {"output/a.xlsx": make_xlsx({f"A{n}": "#REF!" for n in range(1, 9)})})
  assert "and 3 more" in issues[0].message and "A6" not in issues[0].message


@pytest.mark.parametrize("text, expected", [
    ("Write to `/data/job/output/s.zip`.\nWrite a first version of `output/s.zip` early.", ["/data/job/output/s.zip"]),
    ("Create `output/s.zip`. It is graded at /data/job/output/s.zip", ["/data/job/output/s.zip"]),
    ("Save /data/job/output/a.md and /data/other/output/a.md", ["/data/job/output/a.md", "/data/other/output/a.md"]),
    ("Save /data/job/output/a.md and output/b.md", ["/data/job/output/a.md", "output/b.md"]),
])
def test_short_and_full_path_of_one_file_are_one_deliverable(text, expected):
  assert verify.extract_checklist(text).deliverables == expected
