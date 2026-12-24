"""Draw Fig 1, Team A's architecture diagram (owner: P1).

    python ple-team-a/writeup/make_fig1.py      # writes fig1_architecture.png next to this file

Needs matplotlib (ple-core/requirements-dev.txt). Edit the boxes here and re-run
when the design changes, so the figure never drifts from the harness.
"""

import pathlib

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

INK, MUTED, LINE = "#1f2933", "#52606d", "#7b8794"
CODE, MODEL, OUTSIDE = "#e3eefb", "#fdebd0", "#eef0f2"  # our code | model calls | not ours


def box(ax, x, y, w, h, title, body="", color=CODE, title_size=12.5):
  ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=0.9",
                              fc=color, ec=LINE, lw=1.1))
  if body:
    ax.text(x + w / 2, y + h - 1.5, title, ha="center", va="top", size=title_size, weight="bold", color=INK)
    ax.text(x + w / 2, y + (h - 3.6) / 2, body, ha="center", va="center", size=10.5, color=INK, linespacing=1.45)
  else:
    ax.text(x + w / 2, y + h / 2, title, ha="center", va="center", size=title_size, weight="bold", color=INK)


def arrow(ax, a, b, text="", at=None, style="-|>", ha="center"):
  ax.add_patch(FancyArrowPatch(a, b, arrowstyle=style, mutation_scale=15, lw=1.5, color=INK,
                               shrinkA=2, shrinkB=2))
  if text:
    ax.text(*at, text, ha=ha, va="center", size=10, color=MUTED, linespacing=1.3)


def main():
  fig, ax = plt.subplots(figsize=(14, 7.6))
  ax.set_xlim(0, 140)
  ax.set_ylim(0, 80)
  ax.axis("off")

  # The harness container
  ax.add_patch(FancyBboxPatch((35, 3), 77, 71, boxstyle="round,pad=0,rounding_size=1.2",
                              fc="white", ec=INK, lw=1.4, ls=(0, (5, 3))))
  ax.text(37, 27, "Team A harness\n(serve container)", size=11.5, color=MUTED, va="bottom", linespacing=1.4)

  # Outside
  box(ax, 2, 45, 21, 18, "Evaluator", "sends the task,\ngrades the files\nand the summary", OUTSIDE)
  box(ax, 2, 9, 21, 22, "Task container", "project files,\nPython, MCP apps\n(no internet)", OUTSIDE)
  box(ax, 122, 33, 16, 18, "Model", "one sponsored\nmodel, through\nthe proxy", MODEL)

  # Inside: control flow
  box(ax, 37, 47, 21, 16, "1  Set up", "deliverable checklist\ndiscipline playbook\nplanning prompt")
  box(ax, 64, 30, 45, 13, "2  Agent loop", "plan → call a tool → read the result → repeat", MODEL)
  box(ax, 84, 47, 25, 16, "3  Verify and fix", "files exist and open?\nsummary names them?\nup to 2 fix rounds")

  # Inside: services
  box(ax, 37, 6, 47, 18, "Toolbox",
      "read: PDF, Office, CAD/BIM, images (OCR)\ncompute: bash, Python, units, IFC queries\n"
      "write: .docx  .xlsx  .pdf  .ifc")
  box(ax, 87, 6, 22, 18, "Context, time", "trims old results\nflags low time\nkeeps 4 min to finish")

  # Flow
  arrow(ax, (23, 55), (37, 55), "task", (29, 57))
  arrow(ax, (58, 52), (71, 43), "prompt", (68.8, 49.2))
  arrow(ax, (92, 43), (92, 47), "draft", (88.6, 45))
  arrow(ax, (101, 47), (101, 43), "issues", (104.8, 45))
  ax.plot([96.5, 96.5, 12.5], [63, 68.5, 68.5], color=INK, lw=1.5, solid_joinstyle="round")
  arrow(ax, (12.5, 68.7), (12.5, 63))
  ax.text(66, 70.4, "done + summary", ha="center", va="center", size=10, color=MUTED)
  arrow(ax, (109, 38), (122, 40), style="<|-|>")
  ax.text(130, 29.6, "429 / 5xx errors\nare retried", ha="center", va="center", size=10, color=MUTED, linespacing=1.3)
  arrow(ax, (72, 30), (66, 24), style="<|-|>")
  arrow(ax, (98, 24), (98, 30), style="<|-|>")
  arrow(ax, (37, 17), (23, 19), style="<|-|>")
  ax.text(29, 22, "commands,\nfiles", ha="center", va="center", size=10, color=MUTED, linespacing=1.3)

  for x, c, t in ((36, MODEL, "model decides"), (57, CODE, "fixed code, no model"), (85, OUTSIDE, "outside our harness")):
    ax.add_patch(FancyBboxPatch((x, 76), 2.6, 2.2, boxstyle="round,pad=0,rounding_size=0.4", fc=c, ec=LINE, lw=0.9))
    ax.text(x + 3.8, 77.1, t, va="center", size=10.5, color=INK)

  out = pathlib.Path(__file__).with_name("fig1_architecture.png")
  fig.savefig(out, dpi=170, bbox_inches="tight", facecolor="white")
  print(f"wrote {out}")


if __name__ == "__main__":
  main()
