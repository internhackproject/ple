"""Run a long command on our Azure VM, then switch the VM off (owner: P1).

    nohup python3 ple-core/scripts/vm_run.py --max-hours 8 -- \\
      python3 ple-core/scripts/check_entry.py ple-team-a --env-file ~/ple-local.env --eval all \\
      > ~/run.log 2>&1 &

Azure bills a VM until it is *deallocated*, and `sudo shutdown` does not do
that. This script asks Azure to deallocate the VM when the command finishes,
fails, or passes --max-hours. The disk is kept, so results are still there
after `az vm start`.

The VM needs permission to stop itself (once, see docs/AZURE_VM.md). That is
checked before the command starts, so a missing permission shows up at once
and not after a night of billing. If you interrupt the script (Ctrl-C, or a
plain `kill`), the VM stays on.

Standard library only: it runs on a fresh VM without installing anything.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

IMDS = os.environ.get("PLE_IMDS_URL", "http://169.254.169.254")  # overridden in tests
ARM = os.environ.get("PLE_ARM_URL", "https://management.azure.com")
API = "api-version=2024-07-01"
STOP_GRACE_SEC = 120  # eval/run.py needs up to this long to remove its containers


def _request(url: str, headers: dict[str, str], method: str = "GET") -> bytes:
  data = b"" if method == "POST" else None
  req = urllib.request.Request(url, data=data, headers=headers, method=method)
  with urllib.request.urlopen(req, timeout=30) as r:
    return r.read()


def _token() -> str:
  url = (f"{IMDS}/metadata/identity/oauth2/token?api-version=2018-02-01"
         "&resource=https%3A%2F%2Fmanagement.azure.com%2F")
  return json.loads(_request(url, {"Metadata": "true"}))["access_token"]


def _vm_id() -> str:
  url = f"{IMDS}/metadata/instance/compute/resourceId?api-version=2021-02-01&format=text"
  return _request(url, {"Metadata": "true"}).decode().strip()


def check_permission() -> str:
  """Returns this VM's resource id, or exits if the VM may not stop itself."""
  try:
    vm = _vm_id()
    url = f"{ARM}{vm}/providers/Microsoft.Authorization/permissions?api-version=2022-04-01"
    granted = json.loads(_request(url, {"Authorization": f"Bearer {_token()}"}))["value"]
  except (urllib.error.URLError, OSError, KeyError, ValueError) as exc:
    sys.exit(f"This VM cannot stop itself yet ({exc}).\n"
             "Do the 'Let the VM stop itself' step in ple-core/docs/AZURE_VM.md, wait 5 minutes, "
             "and try again. Nothing was started.")
  wanted = "microsoft.compute/virtualmachines/deallocate/action"
  allowed = {"*", "microsoft.compute/*", "microsoft.compute/virtualmachines/*", wanted}
  if not any(a.lower() in allowed for p in granted for a in p.get("actions", [])):
    sys.exit("This VM's identity may not deallocate it. Give it the 'Virtual Machine Contributor' "
             "role (ple-core/docs/AZURE_VM.md). Nothing was started.")
  return vm


def deallocate(vm: str) -> bool:
  for attempt in range(5):
    try:
      _request(f"{ARM}{vm}/deallocate?{API}", {"Authorization": f"Bearer {_token()}"}, "POST")
      print("vm_run: Azure is deallocating this VM", flush=True)
      return True
    except (urllib.error.URLError, OSError, KeyError, ValueError) as exc:
      print(f"vm_run: deallocate failed ({exc}), attempt {attempt + 1} of 5", flush=True)
      time.sleep(float(os.environ.get("PLE_RETRY_SEC", "30")))
  print("vm_run: THE VM IS STILL ON AND BILLING. Run `az vm deallocate` in Cloud Shell.", flush=True)
  return False


def _signal_group(proc: subprocess.Popen, sig: int) -> bool:
  """Signals the command and everything it started; False when none is left."""
  try:
    os.killpg(proc.pid, sig)
    return True
  except (ProcessLookupError, PermissionError):  # macOS reports finished groups as EPERM
    return False


def _stop(proc: subprocess.Popen) -> None:
  """Asks the whole group to stop like Ctrl-C does, then forces it after the grace time."""
  _signal_group(proc, signal.SIGINT)
  deadline = time.monotonic() + STOP_GRACE_SEC
  while time.monotonic() < deadline:
    proc.poll()  # reap it, so that a finished command no longer counts
    if not _signal_group(proc, 0):
      return
    time.sleep(0.2)
  _signal_group(proc, signal.SIGKILL)
  proc.wait()


def main() -> int:
  ap = argparse.ArgumentParser(description="Run a command, then deallocate this Azure VM.")
  ap.add_argument("--max-hours", type=float, default=10, help="stop the command after this long (default 10)")
  ap.add_argument("command", nargs=argparse.REMAINDER, help="-- followed by the command to run")
  a = ap.parse_args()
  command = a.command[1:] if a.command[:1] == ["--"] else a.command
  if not command:
    ap.error("give the command to run after --")

  vm = check_permission()
  print(f"vm_run: starting, limit {a.max_hours} h: {' '.join(command)}", flush=True)
  try:
    # A background shell job ignores SIGINT and would pass that on to the command.
    proc = subprocess.Popen(command, start_new_session=True,
                            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
  except OSError as exc:
    sys.exit(f"vm_run: could not start the command ({exc}); the VM stays on")
  try:
    code = proc.wait(a.max_hours * 3600)
    print(f"vm_run: command finished with exit code {code}", flush=True)
  except subprocess.TimeoutExpired:
    print("vm_run: time limit reached, stopping the command", flush=True)
    _stop(proc)  # eval/run.py keeps the tasks it finished
    code = 124
  except KeyboardInterrupt:
    _stop(proc)
    print("vm_run: interrupted, the VM stays on", flush=True)
    return 130
  subprocess.run(["sync"], check=False)  # results reach the disk before the power goes
  return code if deallocate(vm) else (code or 1)


if __name__ == "__main__":
  sys.exit(main())
