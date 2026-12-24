"""Verifier (owner: P8).

Contract:
    extract_checklist(instruction) -> Checklist
    await verify(bridge, checklist, final_message) -> list[Issue]
    issues_prompt(issues) -> str     a message asking the agent to fix them

Checks (deterministic: no model calls, and the agent's code is never run):
  * every deliverable the task names exists, is not empty or blank, and opens
    (Office, PDF, CSV, JSON, Python, IFC, DXF; also the files inside a .zip);
  * no Excel errors (#REF!) or leftover placeholders (TODO);
  * the final message is not empty and names each deliverable.
An Issue is something the agent can fix. A file the verifier itself cannot judge
(too large, a failed read) goes to `bridge.log`, because issues cost a fix round.
`verify` only raises when the task is cancelled. eval_tools/classifier.py looks
for "does not exist", "is empty" and "does not open" in the messages.
Ideas for P8: re-run the agent's calculation scripts and compare numbers,
unit checks with pint, a model-based reviewer against the playbook, checking
that every numbered requirement in the task is answered.
"""

from __future__ import annotations

import ast
import asyncio
import io
import json
import pathlib
import re
import shlex
import zipfile
import zlib
from typing import Any

from ple_core import playbooks, readers, taskbridge
from ple_core.types import Checklist, Doc, Issue

FORMATS = ("docx", "xlsx", "pdf", "csv", "md", "txt", "json", "ifc", "dxf", "py", "pptx", "yaml", "zip",
           "xlsm", "html", "xml", "yml", "png", "svg")
# A path-like token with a file extension.
PATH_RE = re.compile(r"(?<![\w/.-])((?:/|\./)?(?:[\w.-]+/)*[\w.-]+\.(?:%s))\b" % "|".join(FORMATS), re.I)
OUTPUT_WORDS = re.compile(
    r"\b(write|save|produce|deliver|deliverable|output|submit|create|generate|prepare|export|place|put)\b",
    re.I,
)
_EXT = r"\.(?:%s)" % "|".join(FORMATS)
# Names with spaces: quoted, or a folder path followed by capitalised words (output/Design Memo.docx).
QUOTED_RE = re.compile(r"[`\"\u201c]([\w./-]+(?: [\w.()&+-]+){1,5}%s)[`\"\u201d]" % _EXT, re.I)
SPACED_RE = re.compile(
    r"(?<![\w/.-])((?:/|\./)?(?:[\w.-]+/)+[\w-]+(?: [A-Z0-9][\w-]*){1,5}(?i:%s))\b" % _EXT)
COMMANDS = re.compile(r"(python3?|bash|sh|cat|zip|unzip|cp|mv|ls|open)\b", re.I)
# "do not create x.docx", but not "do not create anything except x.docx".
NEGATED = re.compile(
    r"\b(?:do not|don't|don\u2019t|must not|should not|never|avoid|without)\s+(?:write|writing|save|saving|"
    r"produce|producing|deliver|submit|submitting|create|creating|generate|generating|export|overwrite|"
    r"overwriting|modify|modifying|change|changing|edit|editing)\b"
    r"(?!.*\b(?:except|other than|besides|unless|but|instead|write|save|produce|deliver|submit|create|generate|"
    r"export)\b)", re.I)
# "using the file x.csv": an input word at most three plain words before the path.
# "load" and "use" are also nouns ("the wind load report.docx"), so they must start a clause.
INPUT_BEFORE = re.compile(
    r"(?:(?:^|[,;:(]|\b(?:and|then|to|please|first|must|should|can|you))\s*\b(?:read|use|open|load|see)|"
    r"\b(?:using|from|based on|given|refer to|according to))\s+"
    r"(?:(?!(?:in|to|as|into|and|then|or|write|save|produce|deliver|deliverable|output|submit|create|generate|"
    r"prepare|export|place|put)\b)[\w-]+\s+){0,3}[`\"'(\u201c]*$", re.I)
SAVED_TO = re.compile(r"\b(?:write|save|export|place|put)\b[^,;]*\b(?:to|into|as|at)\s+[`\"'\u201c]*$", re.I)
JOINER = re.compile(r"[`\"'\u201c\u201d\s]*(?:,|and|or|&|\+|, and|, or)[`\"'\u201c\u201d\s]*(?:the\s+)?[`\"'\u201c]*", re.I)
INPUT_DIRS = re.compile(r"(^|/)(inputs?|references?)/", re.I)
# A heading or "...:" line that announces a list of deliverables.
LIST_HEADING = re.compile(r"^\s*(?:#+\s.*|.*:[*_\s]*)$")
DELIVERABLE_WORDS = re.compile(
    r"\b(deliverables?|outputs?|submit|submission|write|save|produce|deliver|create|generate|prepare|export)\b", re.I)
INPUT_WORDS = re.compile(r"\b(inputs?|using|from|read|references?|provided|given)\b", re.I)
BULLET = re.compile(r"^\s*(?:\d+[.)]|[-*\u2022])\s+")
OUTPUT_DIRS = re.compile(r"(^|/)(output|outputs|submission|deliverables?|results?)/", re.I)
MAX_READ_BYTES = 10_000_000  # the most one bridge read returns
CHECK_TIMEOUT_SEC = 120  # for opening one deliverable
MAX_ZIP_FILES = 200  # files opened inside one archive
MAX_ZIP_BYTES = 50_000_000  # unpacked bytes read from one archive
MAX_FILE_ISSUES = 10  # problems reported for one deliverable, so one zip cannot hide the rest
MAX_ISSUES = 20  # issues listed in one message to the agent
MAX_PDF_TEXT_PAGES = 30  # pages searched for leftover placeholders
# Excel errors that are never a result. #N/A is left out: some tables use it on purpose.
CELL_ERROR = re.compile(r"^#(?:DIV/0!|NAME\?|VALUE!)|#REF!")
PLACEHOLDER = re.compile(r"\bTODO\b|(?i:\blorem ipsum\b|\[insert\b[^\]]{0,80}\])")


def _find_paths(sentence: str) -> list[tuple[int, int, str]]:
  """Finds the file paths in a sentence -> [(start, end, path)], in order."""
  found: list[tuple[int, int, str]] = []
  for pattern in (QUOTED_RE, SPACED_RE, PATH_RE):
    for m in pattern.finditer(sentence):
      start, end = m.span(1)
      path = m.group(1).rstrip(".")
      if pattern is QUOTED_RE and (  # a quoted command or phrase, not a file name
          COMMANDS.match(path) or OUTPUT_WORDS.match(path) or len(PATH_RE.findall(path)) > 1):
        continue
      if all(end <= a or start >= b for a, b, _ in found):
        found.append((start, end, path))
  return sorted(found)


def _is_negated(before: str) -> bool:
  """True when "do not create/change ..." in the same clause covers the path that follows."""
  clause = before.rsplit(";", 1)[-1]
  m = NEGATED.search(clause)
  # "Submit these and do not change the names: a.docx" still asks for a.docx.
  return bool(m) and not (":" in clause[m.end():] and OUTPUT_WORDS.search(clause[:m.start()]))


def _wanted_paths(sentence: str, listed: bool = False) -> list[str]:
  """Returns the paths a sentence asks for as outputs.

  `listed`: the sentence starts a bullet under a "Deliverables:" heading, so its
  first path is one. Unclear cases count as outputs when the sentence has an
  output word.
  """
  wanted: list[str] = []
  asks = bool(OUTPUT_WORDS.search(sentence))
  previous_end, previous = 0, None
  for start, end, path in _find_paths(sentence):
    before = sentence[:start]
    if previous is not None and JOINER.fullmatch(sentence[previous_end:start]) and not OUTPUT_DIRS.search(path):
      keep = previous  # "read a.csv, b.csv and c.csv": the same as the one before
    elif _is_negated(before):
      keep = False
    elif OUTPUT_DIRS.search(path):
      keep = True
    elif INPUT_BEFORE.search(before):
      keep = False
    elif INPUT_DIRS.search(path):
      keep = bool(SAVED_TO.search(before))
    else:
      keep = asks or (listed and previous is None)
    if keep:
      wanted.append(path)
    previous_end, previous = end, keep
  return wanted


def _heading_folder(line: str) -> str:
  """Returns the one output folder a list heading names ("Save to output/:"), or ""."""
  folders = {w.lstrip("`\"'*_(").rstrip("`\"'*_:,.)").rstrip("/") for w in line.split() if "/" in w}
  folders = {f for f in folders if OUTPUT_DIRS.search(f + "/")}
  return folders.pop() if len(folders) == 1 else ""


def extract_checklist(instruction: str) -> Checklist:
  """Finds the deliverable paths and formats the task asks for."""
  deliverables: list[str] = []
  in_list, folder = False, ""
  for line in instruction.splitlines():
    bullet = bool(BULLET.match(line))
    if LIST_HEADING.match(line) and not _find_paths(line):
      in_list = bool(DELIVERABLE_WORDS.search(line)) and not INPUT_WORDS.search(line)
      folder = _heading_folder(line) if in_list else ""
    elif line.strip() and not bullet:
      in_list = False
    for n, sentence in enumerate(re.split(r"(?<=[.!?])\s+", BULLET.sub("", line))):
      for path in _wanted_paths(sentence, listed=in_list and bullet and n == 0):
        if in_list and bullet and folder and "/" not in path:
          path = f"{folder}/{path}"
        if path not in deliverables:
          deliverables.append(path)
  # "/data/job/output/s.zip" and later "output/s.zip" are one file. The agent may start in
  # another folder, where the short path would look missing, so the full path wins.
  full = [p for p in deliverables if p.startswith("/")]
  deliverables = [p for p in deliverables
                  if p in full or not any(f.endswith("/" + p.removeprefix("./")) for f in full)]
  text = instruction.lower()
  formats = [f for f in FORMATS if re.search(r"\b\.?%s\b" % f, text)]
  reqs = [m.group(0).strip() for m in re.finditer(r"(?m)^\s*(?:\d+[.)]|[-*•])\s+.+$", instruction)]
  return Checklist(deliverables, formats, playbooks.detect_discipline(instruction), reqs[:40])


class _CannotCheck(Exception):
  """The verifier could not judge a file. Logged, never sent to the agent."""


async def _stat(bridge: Any, path: str) -> tuple[str, int]:
  """Returns ("file", size), ("folder", 0) or ("missing", 0)."""
  p = shlex.quote(path)
  r = await bridge.exec(
      f"if test -f {p}; then wc -c < {p}; elif test -d {p}; then echo folder; else echo missing; fi", 30)
  out = str(r.get("output") or "").split()
  if r.get("exit_code") == 0 and out:
    if out[-1] in ("folder", "missing"):
      return out[-1], 0
    if out[-1].isdigit():
      return "file", int(out[-1])
  raise _CannotCheck(f"size check failed: {' '.join(out)[:200] or 'no output'}")


async def _read(bridge: Any, path: str, size: int) -> bytes:
  """Reads a deliverable, or raises _CannotCheck when it is too large to open here."""
  if size <= MAX_READ_BYTES:
    return await bridge.read_file(path)
  if path.lower().endswith(".ifc"):
    from ple_core.readers.large_ifc import read_ifc_bytes

    return await read_ifc_bytes(bridge, path)
  raise _CannotCheck(f"{size} bytes is over the {MAX_READ_BYTES} a read returns; contents not checked")


def _parse(path: str, data: bytes) -> Doc:
  """Opens a file with the P3 readers; a library missing here is not the agent's fault."""
  doc = readers.parse_bytes(path, data)
  if "ModuleNotFoundError" in doc.note or "ImportError" in doc.note:
    raise _CannotCheck(doc.note)
  return doc


def _content_problems(path: str, data: bytes) -> list[tuple[str, str]]:
  """Checks what is inside one file -> [(severity, message)].

  Severity "note" is for the log: something the agent cannot fix. Pure and
  synchronous, so `verify` can run it in a thread.
  """
  ext = pathlib.PurePosixPath(path).suffix.lower()
  if ext == ".zip":
    return _zip_problems(data)
  if ext == ".pdf":
    return _pdf_problems(data)
  if ext == ".json":
    try:
      json.loads(data)
    except ValueError as exc:
      return [("error", f"the file does not open: not valid JSON ({exc}); correct it")]
  if ext == ".py":  # parsed, never run
    try:
      ast.parse(data)
    except (SyntaxError, ValueError) as exc:
      return [("error", f"the file does not open: not valid Python ({exc}); correct it and run it")]
  if ext not in (".docx", ".xlsx", ".xlsm", ".csv", ".md", ".txt", ".ifc", ".dxf"):
    return []

  doc = _parse(path, data)
  if ext in (".ifc", ".dxf") and doc.kind != ext[1:]:
    if "exceeds parser byte limit" in doc.note:
      return [("note", f"contents not checked: {doc.note}")]
    return [("error", f"the file does not open: {doc.note}")]
  if doc.kind == "binary":
    return [("error", f"the file does not open: {doc.note}")]
  if ext in (".xlsx", ".xlsm"):
    return _workbook_problems(doc, data)
  if not doc.text.strip():
    if ext == ".docx" and _has_parts(data, "word/media/", "word/charts/", "word/embeddings/"):
      return []
    return [("error", "the file opens but holds no text; write its content")]
  return _placeholders(doc.text) if ext in (".docx", ".md", ".txt") else []


def _has_parts(data: bytes, *prefixes: str) -> bool:
  """True when an Office file (a zip) holds parts such as images or charts."""
  with zipfile.ZipFile(io.BytesIO(data)) as z:
    return any(name.startswith(prefixes) for name in z.namelist())


def _placeholders(text: str) -> list[tuple[str, str]]:
  found = list(dict.fromkeys(PLACEHOLDER.findall(text)))[:3]
  return [("warning", f"unfinished text left in the file: {', '.join(found)}; replace it")] if found else []


def _workbook_problems(doc: Doc, data: bytes) -> list[tuple[str, str]]:
  from openpyxl.utils import get_column_letter

  if not any(cell.strip() for rows in doc.tables for row in rows for cell in row):
    if _has_parts(data, "xl/charts/", "xl/media/", "xl/drawings/"):
      return []
    return [("error", "the workbook opens but every cell is blank; write its content")]
  problems: list[tuple[str, str]] = []
  bad = [f"sheet {n} {get_column_letter(c)}{r}" for n, rows in enumerate(doc.tables, 1)
         for r, row in enumerate(rows, 1) for c, cell in enumerate(row, 1) if CELL_ERROR.search(cell)]
  if bad:
    more = f" and {len(bad) - 5} more" if len(bad) > 5 else ""
    problems.append(("error", f"formula errors (such as #REF! or #DIV/0!) in {', '.join(bad[:5])}{more}; "
                     "correct these cells"))
  if "no cached value" in doc.note:  # our own writer makes these, so it is not the agent's mistake
    problems.append(("note", "some formulas have no saved value; a grader that does not recalculate sees blanks"))
  return problems


def _pdf_problems(data: bytes) -> list[tuple[str, str]]:
  """Opens a PDF without OCR, which would be slow and is not needed to see that it is not blank."""
  import pdfplumber
  import pypdf

  try:
    reader = pypdf.PdfReader(io.BytesIO(data))
    locked = reader.is_encrypted and not reader.decrypt("")
    pages = 0 if locked else len(reader.pages)
  except Exception as exc:  # pypdf raises many types on a malformed file
    return [("error", f"the file does not open: {type(exc).__name__}: {exc}; create it again")]
  if locked:
    return [("error", "the file does not open: it is password-protected; save it without a password")]
  if not pages:
    return [("error", "the file opens but has no pages; create it again")]
  with pdfplumber.open(io.BytesIO(data)) as pdf:
    if not any(_page_has_content(page) for page in pdf.pages):
      return [("error", "the file opens but every page is blank; write its content")]
  return _placeholders("\n".join(page.extract_text() or "" for page in reader.pages[:MAX_PDF_TEXT_PAGES]))


def _page_has_content(page: Any) -> bool:
  """True for any drawing, image, form field or visible character."""
  try:
    return page.annots != [] or any(
        kind != "char" or any(c["text"].strip() for c in items) for kind, items in page.objects.items() if items)
  finally:
    page.close()


def _zip_problems(data: bytes) -> list[tuple[str, str]]:
  """Opens an archive in memory and checks the files in it. Archives in archives are not opened."""
  try:
    archive = zipfile.ZipFile(io.BytesIO(data))
  except (zipfile.BadZipFile, ValueError, OSError) as exc:
    return [("error", f"the file does not open: not a valid zip archive ({exc}); build it again")]
  with archive:
    members = [m for m in archive.infolist() if not m.is_dir()
               and not m.filename.startswith("__MACOSX/")]  # hidden copies macOS adds
    if not members:
      return [("error", "the archive is empty; add the files the task asks for")]
    if any(m.flag_bits & 1 for m in members):
      return [("error", "the file does not open: the archive is password-protected; build it without a password")]
    problems: list[tuple[str, str]] = []
    left = MAX_ZIP_BYTES
    if len(members) > MAX_ZIP_FILES:
      problems.append(("note", f"only the first {MAX_ZIP_FILES} of {len(members)} archived files were checked"))
    for m in members[:MAX_ZIP_FILES]:
      if m.file_size > left:
        problems.append(("note", f"{m.filename} was not checked: over the {MAX_ZIP_BYTES} unpacked bytes limit"))
        continue
      left -= m.file_size
      try:
        content = archive.read(m)
        found = [] if m.filename.lower().endswith(".zip") else _content_problems(m.filename, content)
      except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
        found = [("error", f"the file does not open: damaged inside the archive ({exc}); build the archive again")]
      except Exception as exc:  # one odd member must not hide problems in the others
        found = [("note", f"could not check: {type(exc).__name__}: {exc}")]
      problems += [(severity, f"{m.filename} in the archive: {message}") for severity, message in found]
  return problems


async def _find_elsewhere(bridge: Any, path: str) -> list[str]:
  """Looks for a missing deliverable by name in the working folder, outside the input folders."""
  name = shlex.quote(pathlib.PurePosixPath(path).name)
  try:
    r = await bridge.exec(f"find . -maxdepth 6 -type f -name {name} 2>/dev/null | head -n 5", 30)
  except taskbridge.TaskError:
    return []  # only a hint: the file is still reported as missing
  if r.get("exit_code") != 0:
    return []
  return [f for f in str(r.get("output") or "").splitlines() if f and not INPUT_DIRS.search(f)]


async def _check_file(bridge: Any, path: str) -> list[Issue]:
  kind, size = await _stat(bridge, path)
  if kind == "folder":
    if path.endswith("/"):
      return []
    return [Issue("error", path, "a folder is at this path, but the task asks for a file; "
                  "rename the folder and write the file")]
  if kind == "missing":
    others = await _find_elsewhere(bridge, path)
    if others and "/" not in path:  # the task gave only a name, so the folder may be right
      issue = Issue("warning", path, f"not in the working folder, but found at {', '.join(others)}; "
                    "check that this is the folder the task asks for")
      return [issue] + (await _check_file(bridge, others[0]) if len(others) == 1 else [])
    hint = f"; a file with this name is at {', '.join(others)}" if others else ""
    return [Issue("error", path, "the task asks for this file but it does not exist; "
                  f"create it at exactly this path{hint}")]
  if size == 0:
    return [Issue("error", path, "the file is empty; write its content")]
  data = await _read(bridge, path, size)
  problems = await asyncio.wait_for(asyncio.to_thread(_content_problems, path, data), CHECK_TIMEOUT_SEC)
  for severity, message in problems:
    if severity == "note":
      await bridge.log(f"verify: {path}: {message}")
  issues = [Issue(severity, path, message) for severity, message in problems if severity != "note"]
  if len(issues) > MAX_FILE_ISSUES:
    issues.sort(key=lambda i: i.severity != "error")
    more = Issue(issues[MAX_FILE_ISSUES].severity, path, f"{len(issues) - MAX_FILE_ISSUES} more problems in this file")
    issues = issues[:MAX_FILE_ISSUES] + [more]
  return issues


def _mentions(name: str, text: str) -> bool:
  """True when `text` holds this exact file name: "other.md" does not mention "r.md"."""
  return bool(re.search(r"(?<![\w.-])" + re.escape(name) + r"(?![\w-]|\.\w)", text))


async def verify(bridge: Any, checklist: Checklist, final_message: str) -> list[Issue]:
  issues: list[Issue] = []
  for path in checklist.deliverables:
    try:
      issues.extend(await _check_file(bridge, path))
    except taskbridge.Cancelled:
      raise
    except Exception as exc:  # a check that breaks must not end the task or skip the other files
      await bridge.log(f"verify: could not check {path}: {type(exc).__name__}: {exc}")
  if not final_message.strip():
    issues.append(Issue("error", "final_message", "the final summary is empty; "
                        "reply with each deliverable, where it is and the key results"))
  else:
    for path in checklist.deliverables:
      if not _mentions(pathlib.PurePosixPath(path).name, final_message):
        issues.append(Issue("warning", "final_message", f"the summary does not mention {path}"))
  unique = {str(i): i for i in issues}.values()
  return sorted(unique, key=lambda i: i.severity != "error")  # errors first, else in order


def issues_prompt(issues: list[Issue]) -> str:
  ordered = sorted(issues, key=lambda i: i.severity != "error")
  lines = "\n".join(f"- {i}" for i in ordered[:MAX_ISSUES])
  if len(ordered) > MAX_ISSUES:
    lines += f"\n- ... and {len(ordered) - MAX_ISSUES} more; they will be listed once these are fixed"
  return (
      "A check of your work found these problems:\n"
      f"{lines}\n\n"
      "Fix every [error], look at each [warning], re-open the deliverables to "
      "confirm, then reply with your final summary (no tool call)."
  )
