"""A read-only load test for the SaaS app: N workers for T seconds over a set of paths, then the latency
percentiles and the error rate. It never writes anything (GET only), so it is safe against production.

    python scripts/load_test.py --url https://doomscroller-app.pages.dev --seconds 20 --workers 10
    python scripts/load_test.py --selftest          # its own check, against a tiny local server

Exit code 1 when the error rate passes --max-errors (default 1%) or p95 passes --p95-ms (default 2000).
"""
from __future__ import annotations

import argparse
import http.server
import json
import random
import threading
import time
import urllib.error
import urllib.request

USER_AGENT = "doomscroller-load-test/1.0"


def _get(url: str, timeout: float) -> tuple[int, float]:
    """(status, seconds) of one GET; a refused or timed-out request is status 0."""
    began = time.perf_counter()
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read(2048)
            status = r.status
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            exc.read(2048)
        except Exception:
            pass
    except Exception:
        status = 0
    return status, time.perf_counter() - began


def run(base: str, paths: list[str], *, seconds: float = 20.0, workers: int = 10, timeout: float = 20.0) -> dict:
    """Hammer base+paths from workers threads for seconds; -> {"total", "rps", "errors", "p50", "p95", "p99", "by_status"}."""
    urls = [base.rstrip("/") + p for p in paths]
    stop = time.time() + seconds
    latencies: list[float] = []
    by_status: dict[int, int] = {}
    lock = threading.Lock()

    def worker(seed: int) -> None:
        rng = random.Random(seed)
        mine: list[float] = []
        counts: dict[int, int] = {}
        while time.time() < stop:
            status, took = _get(rng.choice(urls), timeout)
            mine.append(took)
            counts[status] = counts.get(status, 0) + 1
        with lock:
            latencies.extend(mine)
            for k, v in counts.items():
                by_status[k] = by_status.get(k, 0) + v

    threads = [threading.Thread(target=worker, args=(n,), daemon=True) for n in range(workers)]
    started = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    spent = max(time.time() - started, 0.001)
    latencies.sort()
    n = len(latencies)

    def pct(q: float) -> float:
        return latencies[min(n - 1, int(q * n))] * 1000 if n else 0.0

    errors = sum(v for k, v in by_status.items() if k == 0 or k >= 500)
    return {"total": n, "rps": round(n / spent, 1), "errors": errors, "p50": round(pct(0.5), 1),
            "p95": round(pct(0.95), 1), "p99": round(pct(0.99), 1), "by_status": by_status}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="https://doomscroller-app.pages.dev", help="the app's origin")
    ap.add_argument("--paths", default="/api/me", help="comma-separated GET paths (read-only)")
    ap.add_argument("--seconds", type=float, default=20.0)
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--timeout", type=float, default=20.0)
    ap.add_argument("--max-errors", type=float, default=0.01, help="allowed fraction of failed requests")
    ap.add_argument("--p95-ms", type=float, default=2000.0)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    report = run(a.url, [p for p in a.paths.split(",") if p.strip()], seconds=a.seconds, workers=a.workers,
                 timeout=a.timeout)
    print(json.dumps(report, indent=1))
    rate = report["errors"] / report["total"] if report["total"] else 1.0
    if rate > a.max_errors:
        print(f"FAIL: {rate:.1%} of requests failed (allowed {a.max_errors:.1%})")
        return 1
    if report["p95"] > a.p95_ms:
        print(f"FAIL: p95 {report['p95']} ms (allowed {a.p95_ms} ms)")
        return 1
    print("OK")
    return 0


def selftest() -> int:
    class Quiet(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - the stdlib's name
            body = b"ok"
            self.send_response(200 if self.path != "/missing" else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        report = run(base, ["/", "/missing"], seconds=1.0, workers=4)
        assert report["total"] > 0 and report["errors"] == 0, report  # a 404 answers, so it is not an error
        assert set(report["by_status"]) <= {200, 404} and 200 in report["by_status"], report
        dead = run("http://127.0.0.1:9", ["/"], seconds=1.0, workers=2, timeout=1.0)  # nothing listens there
        assert dead["errors"] == dead["total"] > 0, dead
    finally:
        server.shutdown()
    print("selftest ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
