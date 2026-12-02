"""How a job worker knows its supervisor (scripts/saas_serve.py) died. It used to block reading a stdin pipe; on Windows
that froze every job while the clipper's DLLs loaded (both of the first friends' jobs timed out after 2 hours,
2026-12-01). Now workers get no stdin and wait on the supervisor's process instead."""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_wait_for_exit_returns_when_the_process_exits():
    from saas.jobs import worker

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1)"], stdin=subprocess.DEVNULL)
    result: list[bool] = []
    t = threading.Thread(target=lambda: result.append(worker.wait_for_exit(child.pid)), daemon=True)
    t.start()
    child.wait(timeout=30)  # reaps it, so POSIX sees it gone
    t.join(timeout=30)
    assert result == [True]


def test_workers_get_no_stdin_and_the_supervisors_pid(monkeypatch):
    spec = importlib.util.spec_from_file_location("saas_serve_for_test", ROOT / "scripts" / "saas_serve.py")
    serve = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(serve)
    seen: dict = {}
    monkeypatch.setattr(serve.subprocess, "Popen", lambda args, **kw: seen.update(kw) or object())
    serve.WorkerPool(1)._spawn(0)
    assert seen["stdin"] is subprocess.DEVNULL
    assert seen["env"]["SAAS_WORKER_PARENT_PID"] == str(os.getpid())
    assert "SAAS_WORKER_WATCH_STDIN" not in seen["env"]
