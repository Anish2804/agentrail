"""What a job can do in its container (ADR-060), with real Docker: hostile code instead of the model.

Needs the image (`make sandbox-image`). Skipped without it, unless AGENTRAIL_REQUIRE_SANDBOX=1.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time

import pytest

from agentrail_worker.container import (
    DEFAULT_IMAGE,
    ContainerSandbox,
    SandboxSettings,
    SandboxUnavailable,
    docker,
    open_sandbox,
)
from agentrail_worker.models import DEFAULT_DIR, load_manifest
from agentrail_worker.sandbox import SandboxError
from agentrail_worker.service import OUTAGE

pytestmark = pytest.mark.anyio
MODEL = load_manifest()["agentrail/reference-mlp@1"]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def box() -> ContainerSandbox:
    try:
        code, image = await docker("image", "inspect", "--format={{.Id}}", DEFAULT_IMAGE)
    except SandboxUnavailable:
        code, image = 1, ""
    if code != 0:
        if os.environ.get("AGENTRAIL_REQUIRE_SANDBOX") == "1":
            pytest.fail(f"no image {DEFAULT_IMAGE}")
        pytest.skip("no sandbox image")
    return ContainerSandbox(image)


async def attack(box: ContainerSandbox, code: str, *, wall_seconds: float = 20) -> bytes:
    return await box.run(("python", "-c", code), b"", MODEL.path, wall_seconds=wall_seconds)


async def containers() -> str:
    return (await docker("ps", "--all", "--quiet", "--filter", "name=agentrail-job-"))[1]


async def test_same_answer_as_the_process_sandbox(box: ContainerSandbox) -> None:
    infer = await open_sandbox(SandboxSettings(), [MODEL])
    assert isinstance(infer, ContainerSandbox)
    assert json.loads(await infer(MODEL, b"some input"))["model"] == MODEL.name
    assert await containers() == ""


LOOK = r"""
import json, os, socket
def can(f):
    try: f(); return True
    except OSError: return False
status = dict(l.split(":\t") for l in open("/proc/self/status").read().splitlines() if ":\t" in l)
print(json.dumps({
    "net": os.listdir("/sys/class/net"),
    "connect": can(lambda: socket.create_connection(("%s", %d), 2)),
    "write": [d for d in ("/", "/tmp", "/dev/shm", "/app", "/var/tmp")
              if can(lambda: open(d + "/x", "w").write("x"))],
    "model": can(lambda: open("/model.onnx", "r+b")),
    "env": sorted(os.environ),
    "pids": sum(p.isdigit() for p in os.listdir("/proc")),
    "uid": os.getuid(), "caps": status["CapEff"], "bounding": status["CapBnd"], "nnp": status["NoNewPrivs"],
    "host": os.path.exists("%s"), "docker": os.path.exists("/var/run/docker.sock"),
}))
"""


async def test_a_job_sees_nothing_of_the_host(box: ContainerSandbox, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WORKER_SIGNER_KEY", "a secret of the worker")
    gateway = (await docker("network", "inspect", "bridge", "--format={{(index .IPAM.Config 0).Gateway}}"))[1]
    server = await asyncio.start_server(lambda _r, w: w.close(), "0.0.0.0", 0)  # noqa: S104 (test listener)
    port = server.sockets[0].getsockname()[1]
    look = LOOK % (gateway, port, DEFAULT_DIR)
    async with server:
        # without the limits the same code gets out: the checks below mean something
        _, raw = await docker("run", "--rm", box._image, "python", "-c", look)
        assert json.loads(raw)["connect"]
        got = json.loads(await attack(box, look))
    env = got.pop("env")
    assert "WORKER_MODEL_DIR" in env  # from the image
    assert not [x for x in env if "KEY" in x and x != "GPG_KEY"]
    assert got.pop("pids") <= 3
    assert got == {
        "net": ["lo"],
        "connect": False,
        "write": [],
        "model": False,
        "uid": 65534,
        "caps": "0000000000000000",
        "bounding": "0000000000000000",
        "nnp": "1",
        "host": False,
        "docker": False,
    }


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("x = bytearray(3 << 30)", "failed"),
        ("import os\nwhile True: os.fork()", "failed"),
        ("while True: print('x' * 10_000)", "output too large"),
        ("import time\ntime.sleep(60)", "failed|timed out"),
        ("raise SystemExit(3)", "exit 3"),
    ],
    ids=["memory", "fork_bomb", "endless_output", "sleeps", "exits"],
)
async def test_a_job_cannot_exhaust_the_worker(box: ContainerSandbox, code: str, message: str) -> None:
    start = time.monotonic()
    with pytest.raises(SandboxError, match=message) as e:
        await attack(box, code, wall_seconds=3)
    assert not isinstance(e.value, OUTAGE)
    assert time.monotonic() - start < 15
    assert await containers() == ""


async def test_a_cancelled_job_leaves_no_container(box: ContainerSandbox) -> None:
    task = asyncio.create_task(attack(box, "import time\ntime.sleep(60)"))
    while await containers() == "":
        await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await containers() == ""


async def test_a_container_ends_without_its_worker(box: ContainerSandbox) -> None:
    code = (
        "import asyncio; from pathlib import Path;"
        "from agentrail_worker.container import ContainerSandbox as C;"
        f"asyncio.run(C({box._image!r}).run(('sleep', '60'), b'', Path({str(MODEL.path)!r}), wall_seconds=3))"
    )
    worker = subprocess.Popen([sys.executable, "-c", code])  # noqa: S603
    while await containers() == "":
        await asyncio.sleep(0.1)
    worker.kill()
    worker.wait()
    await asyncio.sleep(4)
    assert await containers() == ""


async def test_docker_trouble_is_an_outage(box: ContainerSandbox, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(OUTAGE):
        await ContainerSandbox(box._image, "no-such-runtime")(MODEL, b"x")
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:1")
    with pytest.raises(OUTAGE):
        await box(MODEL, b"x")
    with pytest.raises(SandboxUnavailable, match="make sandbox-image"):
        await open_sandbox(SandboxSettings(), [MODEL])


async def test_an_image_with_another_answer_is_refused(
    box: ContainerSandbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def other(_box: ContainerSandbox, _m: object, _d: bytes) -> bytes:
        return b"{}"

    monkeypatch.setattr(ContainerSandbox, "__call__", other)
    with pytest.raises(SandboxError, match="answers differently"):
        await open_sandbox(SandboxSettings(), [MODEL])
