"""P1: the scripts that spend money or touch the submission repo."""

import json
import os
import pathlib
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import CORE

sys.path.insert(0, str(CORE / "scripts"))
import publish_entry  # noqa: E402

VM = "/subscriptions/s/resourceGroups/g/providers/Microsoft.Compute/virtualMachines/ple-runner"


@pytest.fixture
def azure():
  """A stand-in for Azure's metadata and management endpoints."""
  state = {"actions": ["Microsoft.Compute/virtualMachines/*"], "deallocated": [], "fail": 0}

  class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
      pass

    def send(self, code, body):
      self.send_response(code)
      self.end_headers()
      self.wfile.write(body.encode())

    def do_GET(self):
      if "/identity/oauth2/token" in self.path and self.headers.get("Metadata") == "true":
        return self.send(200, json.dumps({"access_token": "tok"}))
      if "/compute/resourceId" in self.path:
        return self.send(200, VM)
      if "/permissions?" in self.path and self.headers.get("Authorization") == "Bearer tok":
        return self.send(200, json.dumps({"value": [{"actions": state["actions"], "notActions": []}]}))
      self.send(404, "{}")

    def do_POST(self):
      if state["fail"] > 0:
        state["fail"] -= 1
        return self.send(500, "{}")
      state["deallocated"].append((self.path.split("?")[0], time.monotonic()))
      self.send(202, "")

  srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
  threading.Thread(target=srv.serve_forever, daemon=True).start()
  state["url"] = f"http://127.0.0.1:{srv.server_address[1]}"
  yield state
  srv.shutdown()


def vm_run(azure, *args):
  env = dict(os.environ, PLE_IMDS_URL=azure["url"], PLE_ARM_URL=azure["url"], PLE_RETRY_SEC="0")
  return subprocess.run([sys.executable, str(CORE / "scripts/vm_run.py"), *args], env=env,
                        capture_output=True, text=True, timeout=60)


def test_vm_is_deallocated_after_success_and_failure(azure):
  assert vm_run(azure, "--", "true").returncode == 0
  assert vm_run(azure, "--", "sh", "-c", "exit 3").returncode == 3
  assert [p for p, _ in azure["deallocated"]] == [VM + "/deallocate"] * 2


def test_vm_deallocate_is_retried(azure):
  azure["fail"] = 2
  assert vm_run(azure, "--", "true").returncode == 0
  assert len(azure["deallocated"]) == 1


def test_vm_time_limit_lets_the_command_clean_up_first(azure, tmp_path):
  done = tmp_path / "cleaned"
  code = ("import time,pathlib\ntry:\n  time.sleep(60)\nexcept KeyboardInterrupt:\n"
          f"  time.sleep(0.5); pathlib.Path({str(done)!r}).write_text(str(time.monotonic()))\n")
  # A background job started over ssh inherits an ignored Ctrl-C, like `trap '' INT`.
  env = dict(os.environ, PLE_IMDS_URL=azure["url"], PLE_ARM_URL=azure["url"])
  r = subprocess.run(["sh", "-c", "trap '' INT; exec \"$@\"", "sh", sys.executable, str(CORE / "scripts/vm_run.py"),
                      "--max-hours", "0.0004", "--", sys.executable, "-c", code],
                     env=env, capture_output=True, text=True, timeout=60)
  assert r.returncode == 124, r.stdout + r.stderr
  assert done.exists() and len(azure["deallocated"]) == 1


def test_vm_without_permission_starts_nothing(azure, tmp_path):
  azure["actions"] = ["Microsoft.Compute/virtualMachines/read"]
  marker = tmp_path / "ran"
  r = vm_run(azure, "--", "touch", str(marker))
  assert r.returncode != 0 and "Nothing was started" in r.stderr
  assert not marker.exists() and not azure["deallocated"]


def git(path, *args):
  subprocess.run(["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                 capture_output=True)


@pytest.fixture
def entry_and_dest(tmp_path):
  import shutil
  entry, dest = tmp_path / "core-repo" / "ple-team-x", tmp_path / "submission"
  shutil.copytree(CORE.parent / "ple-team-a", entry, ignore=shutil.ignore_patterns("__pycache__"))
  dest.mkdir()
  git(dest, "init", "-q")
  return entry, dest


def test_publish_copies_the_entry_and_keeps_artifacts(entry_and_dest, capsys):
  entry, dest = entry_and_dest
  (dest / "artifacts" / "task").mkdir(parents=True)
  (dest / "artifacts" / "manifest.json").write_text("{}")
  (dest / "old_file.py").write_text("x")
  git(dest, "add", "-A")
  git(dest, "commit", "-qm", "first")
  publish_entry.publish(entry, dest)
  assert (dest / "submission.yaml").is_file() and (dest / "ple_core" / "verify").is_dir()
  assert (dest / "artifacts" / "manifest.json").read_text() == "{}"
  assert not (dest / "old_file.py").exists()
  assert not (dest / "writeup").exists() and not (dest / "experiments").exists()


def test_publish_refuses_to_lose_work_or_ship_a_stale_core(entry_and_dest):
  entry, dest = entry_and_dest
  (dest / "notes.md").write_text("uncommitted")
  with pytest.raises(SystemExit, match="uncommitted"):
    publish_entry.publish(entry, dest)
  assert (dest / "notes.md").exists()
  (dest / "notes.md").unlink()
  (entry / "ple_core" / "loop.py").write_text("# edited here")
  with pytest.raises(SystemExit, match="sync_core"):
    publish_entry.publish(entry, dest)
  with pytest.raises(SystemExit, match="separate folder"):
    publish_entry.publish(entry, entry / "sub")
