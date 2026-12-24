"""Copy a team folder into the team's own submission repo (owner: P1).

    python ple-core/scripts/publish_entry.py ple-team-a ../ple-team-a

Kaggle needs submission.yaml at the root of a repo, so each team submits from
its own repo while everyone keeps working in this one. Run this again after
every change here; it makes DEST match the team folder and prints what to do
next. It never commits or pushes.

What it leaves alone in DEST: .git and artifacts/ (only the kit's eval/run.py
may write artifacts/). What it does not copy: writeup/ and experiments/. Those
change until the last day, and the kit records a digest of the entry's files
with the artifacts, so editing them would make the artifacts look outdated.
"""

from __future__ import annotations

import argparse
import filecmp
import pathlib
import shutil
import subprocess
import sys

CORE = pathlib.Path(__file__).resolve().parent.parent
KEEP = {".git", "artifacts"}
SKIP = {"writeup", "experiments", "artifacts", ".git", ".venv", "runs", "__pycache__", ".pytest_cache", ".DS_Store"}
NEEDED = ("submission.yaml", "serve.py", "harness.py", "LICENSE", "requirements.txt", "ple_core")


def core_differences(entry: pathlib.Path) -> list[str]:
  """Files where the entry's ple_core/ is not the shared core."""

  def files(root: pathlib.Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and p.name not in ("CORE_VERSION", ".DS_Store")}

  ours, theirs = CORE / "ple_core", entry / "ple_core"
  a, b = files(ours), files(theirs)
  return sorted((a ^ b) | {f for f in a & b if not filecmp.cmp(ours / f, theirs / f, shallow=False)})


def _git(dest: pathlib.Path, *args: str) -> str:
  return subprocess.run(["git", "-C", str(dest), *args], capture_output=True, text=True, check=True).stdout


def publish(entry: pathlib.Path, dest: pathlib.Path) -> None:
  entry, dest = entry.resolve(), dest.resolve()
  missing = [n for n in NEEDED if not (entry / n).exists()]
  if missing:
    sys.exit(f"{entry} is not a complete entry, missing: {', '.join(missing)}")
  if entry == dest or entry in dest.parents or dest in entry.parents:
    sys.exit("DEST must be a separate folder, outside the team folder and this repo")
  if diff := core_differences(entry):
    sys.exit(f"{entry.name}/ple_core differs from the shared core ({len(diff)} file(s), e.g. {diff[0]}).\n"
             f"Run: python ple-core/scripts/sync_core.py {entry.name}")
  if not (dest / ".git").is_dir():
    sys.exit(f"{dest} is not a git repository: clone the team's submission repo there first")
  dirty = [ln for ln in _git(dest, "status", "--porcelain").splitlines() if not ln[3:].startswith("artifacts/")]
  if dirty:
    sys.exit(f"{dest} has uncommitted changes ({dirty[0].strip()}); commit or discard them first")

  for old in dest.iterdir():
    if old.name in KEEP:
      continue
    shutil.rmtree(old) if old.is_dir() and not old.is_symlink() else old.unlink()
  for new in entry.iterdir():
    if new.name in SKIP:
      continue
    if new.is_dir():
      shutil.copytree(new, dest / new.name, ignore=shutil.ignore_patterns(*SKIP - {"artifacts", "writeup", "experiments"}, "*.pyc"))
    else:
      shutil.copy2(new, dest / new.name)

  changed = _git(dest, "status", "--short").strip()
  print(f"{dest} now matches {entry.name}.\n" + (changed or "Nothing changed."))
  if not (dest / "artifacts" / "manifest.json").is_file():
    print("\nNo artifacts/ yet: see ple-core/docs/FINAL_RUN.md")


def main() -> None:
  ap = argparse.ArgumentParser(description="Copy a team folder into the team's submission repo.")
  ap.add_argument("entry", type=pathlib.Path, help="team folder, e.g. ple-team-a")
  ap.add_argument("dest", type=pathlib.Path, help="clone of the team's submission repo")
  a = ap.parse_args()
  publish(a.entry, a.dest)


if __name__ == "__main__":
  main()
