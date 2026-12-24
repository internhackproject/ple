"""Draw Fig 3, what the verifier can and cannot catch (owner: P8).

    python ple-team-a/writeup/make_fig3.py      # writes fig3_failure_analysis.png next to this file

Left: the per-task baseline scores, read from experiments/ablations.md.
Right: a fault-injection test, run each time. The same valid and deliberately
broken files go through the verifier used in the baseline (read from git) and
the current one. No model is called. Needs ple-core/requirements-dev.txt.
"""

import asyncio
import importlib.util
import io
import pathlib
import re
import subprocess
import sys
import tempfile
import zipfile

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "ple-core"))
from ple_core import verify as current  # noqa: E402
from ple_core import writers  # noqa: E402
from ple_core.bridge import LocalBridge  # noqa: E402

BASELINE_COMMIT = "15e14c1"  # "Record Team A's first 3-task baseline"
INK, MUTED, LINE = "#1f2933", "#52606d", "#7b8794"
OLD, NEW, BASE = "#c3cad1", "#3b7dc4", "#7b8794"


def baseline_scores():
  """Reads (task, score, seconds) from the per-task table in ablations.md."""
  text = (HERE.parent / "experiments/ablations.md").read_text(encoding="utf-8")
  table = text.split("first baseline, per task", 1)[1].split("\n###", 1)[0]
  rows = re.findall(r"(?m)^\| ([\w-]+) \| \w+ \| [\w-]+ \| ([\d.]+) \| (\d+) s \|", table)
  return [(task, float(score), int(sec)) for task, score, sec in rows]


def baseline_verifier():
  source = subprocess.run(["git", "show", f"{BASELINE_COMMIT}:ple-core/ple_core/verify/__init__.py"],
                          cwd=ROOT, capture_output=True, check=True).stdout
  path = pathlib.Path(tempfile.mkdtemp()) / "baseline_verify.py"
  path.write_bytes(source)
  spec = importlib.util.spec_from_file_location("baseline_verify", path)
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


def make_zip(files):
  buf = io.BytesIO()
  with zipfile.ZipFile(buf, "w") as z:
    for name, data in files.items():
      z.writestr(name, data)
  return buf.getvalue()


def valid_files(moment):
  """One small valid deliverable per format, all stating the same design moment."""
  report = f"# Beam check\n\nDesign moment\n\n| Item | Value |\n|---|---|\n| M (kNm) | {moment} |\n"
  files = {f"result.{ext}": writers.render(f"result.{ext}", report) for ext in ("docx", "xlsx", "pdf")}
  files["result.csv"] = f"item,value\nM_kNm,{moment}\n".encode()
  files["result.json"] = f'{{"M_kNm": {moment}}}'.encode()
  files["result.py"] = f"def design_moment():\n  return {moment}  # kNm\n".encode()
  files["result.zip"] = make_zip({"report.docx": files["result.docx"], "result.csv": files["result.csv"]})
  return files


def blank_files():
  import docx
  import openpyxl
  from reportlab.pdfgen import canvas
  d, x, p = io.BytesIO(), io.BytesIO(), io.BytesIO()
  docx.Document().save(d)
  openpyxl.Workbook().save(x)
  c = canvas.Canvas(p)
  c.showPage()
  c.save()
  return {"result.docx": d.getvalue(), "result.xlsx": x.getvalue(), "result.pdf": p.getvalue(),
          "result.zip": make_zip({"report.docx": d.getvalue()})}


def fault_sets():
  good = valid_files(56)
  return {
      "Missing file": dict.fromkeys(good),
      "Zero-byte file": dict.fromkeys(good, b""),
      "Cut in half": {name: data[:len(data) // 2] for name, data in good.items()},
      "Opens but blank": blank_files(),
      "Wrong number": valid_files(560),  # ten times the correct 56 kNm
      "Valid file (control)": good,
  }


def flagged(verifier, name, data):
  """True when the verifier reports any issue; the summary names the file, so that is never the reason."""
  async def go():
    bridge = LocalBridge(tempfile.mkdtemp(), "", verbose=False)
    if data is not None:
      await bridge.write_file(f"output/{name}", data)
    checklist = verifier.extract_checklist(f"Save the result as output/{name}.")
    return await verifier.verify(bridge, checklist, f"Wrote output/{name}.")
  return bool(asyncio.run(go()))


def main():
  tasks, old = baseline_scores(), baseline_verifier()
  results = []
  for label, files in fault_sets().items():
    hits = [[name.split(".")[1] for name, data in files.items() if flagged(v, name, data)] for v in (old, current)]
    results.append((label, len(files), len(hits[0]), len(hits[1])))
    print(f"{label:22} n={len(files)}  baseline={len(hits[0])} {hits[0]}  current={len(hits[1])} {hits[1]}")

  plt.rcParams.update({"text.color": INK, "axes.edgecolor": LINE, "axes.labelcolor": INK, "xtick.color": MUTED,
                       "ytick.color": INK, "font.size": 11})
  fig, (a, b) = plt.subplots(1, 2, figsize=(14, 5.4), gridspec_kw={"width_ratios": [1, 1.35], "wspace": 0.42})

  a.barh([t for t, _, _ in tasks], [s for _, s, _ in tasks], color=BASE, height=0.5)
  for n, (_, score, sec) in enumerate(tasks):
    a.text(score + 0.02, n, f"{score:.3f}   ({sec} s)", va="center", size=11)
  a.set_xlim(0, 1)
  a.invert_yaxis()
  a.set_xlabel("Task score (maximum 1)")
  a.set_title("a  Baseline run: every file delivered, low scores", loc="left", size=12.5, weight="bold", pad=34)

  for n, (_, total, before, now) in enumerate(results):
    for dy, hits, color in ((-0.19, before, OLD), (0.19, now, NEW)):
      b.barh(n + dy, 100 * hits / total, height=0.34, color=color)
      b.text(100 * hits / total + 1.5, n + dy, f"{hits}/{total}", va="center", size=10.5)
  b.set_yticks(range(len(results)), [r[0] for r in results])
  b.axhline(len(results) - 1.5, color=LINE, lw=0.9, ls=(0, (4, 3)))
  b.set_xlim(0, 112)
  b.set_xticks(range(0, 101, 25))
  b.invert_yaxis()
  b.set_xlabel("Files flagged by the verifier (%)")
  b.set_title("b  Fault injection: same files, two verifiers", loc="left", size=12.5, weight="bold", pad=34)
  handles = [plt.Rectangle((0, 0), 1, 1, color=c) for c in (OLD, NEW)]
  b.legend(handles, ["baseline verifier (15 Dec)", "current verifier"], loc="lower left", bbox_to_anchor=(-0.01, 1.0),
           ncols=2, frameon=False, fontsize=10.5)
  for ax in (a, b):
    ax.spines[["top", "right"]].set_visible(False)
    ax.tick_params(length=0)

  out = HERE / "fig3_failure_analysis.png"
  fig.savefig(out, dpi=170, bbox_inches="tight", facecolor="white")
  print(f"wrote {out}")


if __name__ == "__main__":
  main()
