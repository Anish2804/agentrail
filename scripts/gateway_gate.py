"""Phase 10c gate: the real gateway container (infra/gateway) in front of a stand-in for the services that
reports what reached it. Needs only Docker. Uses its own network and containers and removes them.
"""
# ruff: noqa: PLR2004 (HTTP status codes and sizes)

from __future__ import annotations

import json
import secrets
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
NGINX = "nginx:1.30.9-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce"
PYTHON = "python:3.13.18-slim-bookworm"
NAME = "agentrail-gwtest"
UPSTREAMS = {"api": 18000, "bundler": 3000, "sponsor": 14338, "facilitator": 18402, "indexer": 18050}
STUB = """
import json, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def answer(self):
        n = len(self.rfile.read(int(self.headers.get("content-length") or 0)))
        if self.path.startswith("/v1/stream"):
            self.send_response(200); self.send_header("content-type", "text/event-stream")
            self.send_header("connection", "close"); self.end_headers()
            self.wfile.write(b"data: first\\n\\n"); self.wfile.flush(); time.sleep(3)
            self.wfile.write(b"data: second\\n\\n"); self.close_connection = True; return
        body = json.dumps({"port": self.server.server_port, "path": self.path, "bytes": n,
                           "headers": {k.lower(): v for k, v in self.headers.items()}}).encode()
        self.send_response(200); self.send_header("content-length", str(len(body))); self.end_headers()
        self.wfile.write(body)
    do_GET = do_POST = do_DELETE = answer
    def log_message(self, *a): pass
for p in sys.argv[1:]:
    threading.Thread(target=ThreadingHTTPServer(("0.0.0.0", int(p)), H).serve_forever).start()
"""
failed = 0


def docker(*args: str, check: bool = True) -> str:
    r = subprocess.run(["docker", *args], capture_output=True, text=True, check=False)  # noqa: S603, S607
    if check and r.returncode:
        raise RuntimeError(f"docker {args[0]}: {r.stderr.strip()}")
    return (r.stdout + r.stderr).strip()


def check(name: str, ok: bool, detail: object = "") -> None:
    global failed  # noqa: PLW0603
    failed += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {name}" + (f"  ({detail})" if str(detail) else ""), flush=True)


def gateway_args(key: str) -> list[str]:
    conf = ROOT / "infra/gateway"
    return [
        *("-e", f"GATEWAY_KEY={key}", "-e", "NGINX_ENVSUBST_FILTER=^GATEWAY_KEY$", "--memory", "64m"),
        *("-v", f"{conf}/default.conf.template:/etc/nginx/templates/default.conf.template:ro"),
        *("-v", f"{conf}/05-require-key.sh:/docker-entrypoint.d/05-require-key.sh:ro"),
    ]


def cleanup() -> None:
    docker("rm", "-f", f"{NAME}-gw", f"{NAME}-up", f"{NAME}-nokey", check=False)
    docker("network", "rm", NAME, check=False)


def scenarios(base: str, key: str) -> None:
    trusted = {"x-agentrail-key": key}
    http = httpx.Client(base_url=base, timeout=15)

    def code(method: str, path: str, **kw: object) -> int:
        return http.request(method, path, **kw).status_code  # type: ignore[arg-type]

    r = http.get("/api/v1/chain/block", headers={"payment-signature": "s" * 9000, **trusted})
    seen = r.json()
    check("paid API is public, path without /api", r.status_code == 200 and seen["path"] == "/v1/chain/block")
    check("a payment header of 9 KB arrives", len(seen["headers"].get("payment-signature", "")) == 9000)
    check("the key is not passed on", "x-agentrail-key" not in seen["headers"])
    hidden = [
        *("/api/v1/approvals", "/api/health", "/api/metrics", "/facilitator/verify", "/facilitator/settle"),
        *(
            "/facilitator/metrics",
            "/indexer/metrics",
            "/indexer/health",
            "/bundler/metrics",
            "/sponsor/health",
        ),
        *("/", "/api/v1/../v1/approvals", "/api/v1/chain/block/../../approvals", "/indexer/v1/../metrics"),
        *(
            "/api/v1%2fapprovals",
            "//api/v1/approvals",
            "/facilitator/payments/../settle",
            "/verifier/v1/attestations",
        ),
    ]
    got = {p: subprocess_get(base + p, key) for p in hidden}
    check(
        "everything else is closed, also with the key",
        all(c == 404 for c in got.values()),
        Counter(got.values()),
    )
    routes = {
        "/bundler": ("POST", 3000, "/"),
        "/sponsor": ("POST", 14338, "/"),
        "/facilitator/payments": ("GET", 18402, "/payments"),
        "/indexer/v1/jobs": ("GET", 18050, "/v1/jobs"),
    }
    bad = [None, "", key[:-1], "0" * 64]
    for path, (method, port, upstream) in routes.items():
        no = [code(method, path, headers={} if k is None else {"x-agentrail-key": k}) for k in bad]
        r = http.request(method, path + "?limit=5", headers=trusted)
        yes = r.status_code == 200 and (r.json()["port"], r.json()["path"]) == (port, upstream + "?limit=5")
        other = code("GET" if method == "POST" else "POST", path, headers=trusted)
        check(
            f"{path}: key needed, reaches its service, one method", no == [403] * 4 and yes and other == 405
        )
    check("no key, no stream", code("GET", "/indexer/v1/stream") == 403)
    start, first = time.monotonic(), 0.0
    with http.stream("GET", "/indexer/v1/stream", headers=trusted) as s:
        for line in s.iter_lines():
            if line == "data: first":
                first = time.monotonic() - start
    check("live events are not held back", 0 < first < 2, f"first after {first:.2f} s, second after 3 s")
    big, huge = b"x" * 65_537, b"x" * 262_145

    def chunks() -> object:
        yield from (big[:40_000], big[:40_000])

    sizes = [
        code("POST", "/api/v1/hash", content=big),
        code("POST", "/api/v1/hash", content=chunks()),
        code("POST", "/bundler", content=huge, headers=trusted),
        code("POST", "/bundler", content=big, headers=trusted),
    ]
    check(
        "too large is refused, also without a length; a big operation fits",
        sizes == [413, 413, 413, 200],
        sizes,
    )
    time.sleep(5)  # let the client's allowance fill up again
    with ThreadPoolExecutor(20) as pool:
        flood = Counter(
            pool.map(lambda _: httpx.get(base + "/api/v1/catalog", timeout=15).status_code, range(120))
        )
    check("a flood is cut off", 20 <= flood[200] <= 60 and flood[429] == 120 - flood[200], dict(flood))
    flooder, neighbour = "203.0.113.7", "203.0.113.8"
    with ThreadPoolExecutor(20) as pool:
        # what the client wrote itself comes first and must not count
        codes = list(
            pool.map(
                lambda n: code(
                    "GET", "/api/v1/catalog", headers={"x-forwarded-for": f"198.51.100.{n}, {flooder}"}
                ),
                range(60),
            )
        )
    alone = code("GET", "/api/v1/catalog", headers={"x-forwarded-for": neighbour})
    check(
        "each client has its own allowance behind the TLS proxy",
        429 in codes and alone == 200,
        Counter(codes),
    )
    r = http.get("/indexer/v1/status", headers=trusted)
    check("the console is still served during it", r.status_code == 200)


def subprocess_get(url: str, key: str) -> int:
    """curl --path-as-is: httpx would resolve `..` itself."""
    cmd = [
        "curl",
        "-s",
        "-o",
        "/dev/null",
        "-w",
        "%{http_code}",
        "--path-as-is",
        "-H",
        f"X-AgentRail-Key: {key}",
        url,
    ]
    return int(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)  # noqa: S603


def main() -> int:
    key = secrets.token_hex(32)
    cleanup()
    try:
        for bad in ("", "short", "G" * 64, "~.*" + "a" * 61):
            out = docker(
                "run",
                "--rm",
                "--name",
                f"{NAME}-nokey",
                *gateway_args(bad),
                NGINX,
                "nginx",
                "-t",
                check=False,
            )
            check(
                f"does not start with the key {bad[:5]!r}",
                "GATEWAY_KEY must be" in out and "successful" not in out,
            )
        docker("network", "create", NAME)
        aliases = [a for n in UPSTREAMS for a in ("--network-alias", n)]
        ports = [str(p) for p in UPSTREAMS.values()]
        up = ["run", "-d", "--name", f"{NAME}-up", "--network", NAME, *aliases, "--memory", "128m"]
        docker(*up, PYTHON, "python", "-c", STUB, *ports)
        docker(
            "run",
            "-d",
            "--name",
            f"{NAME}-gw",
            "--network",
            NAME,
            "-p",
            "127.0.0.1::8080",
            *gateway_args(key),
            NGINX,
        )
        base = "http://" + docker("port", f"{NAME}-gw", "8080").splitlines()[0]
        for _ in range(50):
            try:
                if httpx.get(base + "/health").status_code == 200:
                    break
            except httpx.TransportError:
                pass
            time.sleep(0.2)
        scenarios(base, key)
        log = docker("logs", f"{NAME}-gw")
        check(
            "the log holds no key and no payment",
            key not in log and "ssss" not in log and "/api/v1/catalog" in log,
        )
    finally:
        if failed:
            print(docker("logs", "--tail", "20", f"{NAME}-gw", check=False), file=sys.stderr)
        cleanup()
    print(json.dumps({"gate": "gateway", "failed": failed}))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
