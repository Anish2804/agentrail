"""One container per job (ADR-060): the child of `sandbox.py`, but with no network, no files of the host, no
capabilities and its own processes, thrown away after one answer.

The worker talks to Docker through its command line, so it runs on the host and needs access to Docker. That
access is as good as root on the host: it belongs to the worker process only, and nothing of it reaches the
container.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Final, Literal

from pydantic import Field
from pydantic_settings import BaseSettings

from agentrail_worker.models import Model
from agentrail_worker.sandbox import (
    CPU_SECONDS,
    MEMORY_BYTES,
    WALL_SECONDS,
    Request,
    SandboxError,
    exchange,
    request_bytes,
    run_sandboxed,
)

log = logging.getLogger("agentrail.worker")

DEFAULT_IMAGE: Final = "agentrail-python:local"
MODEL_IN_CONTAINER: Final = "/model.onnx"
START_SECONDS: Final = 5.0
"""Added to the time limit for Docker itself; together below the 40 s for which others wait on a verifier."""
CHILD: Final = ("python", "-I", "-m", "agentrail_worker.sandbox")
LIMITS: Final = (
    "--network=none",
    "--read-only",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--user=65534:65534",
    "--ipc=none",
    "--pids-limit=32",
    f"--memory={MEMORY_BYTES}",
    f"--memory-swap={MEMORY_BYTES}",  # equal to --memory: no swap
    "--cpus=1",
    f"--ulimit=cpu={CPU_SECONDS}",
    "--ulimit=nofile=64",
    "--ulimit=fsize=0",
    "--ulimit=core=0",
    "--log-driver=none",
    "--pull=never",
)
DOCKER_FAILED: Final = 125
DOCKER_ENV: Final = (
    "PATH",
    "HOME",
    "XDG_RUNTIME_DIR",
    *tuple(f"DOCKER_{x}" for x in ("HOST", "CONTEXT", "CONFIG", "CERT_PATH", "TLS_VERIFY")),
)

Infer = Callable[[Model, bytes], Awaitable[bytes]]


class SandboxUnavailable(SandboxError, OSError):  # noqa: N818
    """Docker did not run the container. As an OSError it counts as an outage, not as the job's failure
    (ADR-056)."""


class SandboxSettings(BaseSettings):
    """Part of the settings of every service that runs models."""

    sandbox: Literal["container", "process"] = "container"
    sandbox_image: str = Field(default=DEFAULT_IMAGE, pattern=r"^[a-z0-9][\w./:@-]*$")
    sandbox_runtime: str = Field(default="", pattern=r"^[\w.-]*$", description='for example "runsc" (gVisor)')


async def docker(*args: str) -> tuple[int, str]:
    """Exit code and output of a Docker command."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker",
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=_env(),
        )
    except FileNotFoundError:
        raise SandboxUnavailable("the docker command is not installed") from None
    out, _ = await proc.communicate()
    return proc.returncode or 0, out.decode(errors="replace").strip()


def _env() -> dict[str, str]:
    """What the docker command needs; the worker's keys are in its own environment and stay there."""
    return {k: os.environ[k] for k in DOCKER_ENV if k in os.environ}


class ContainerSandbox:
    def __init__(self, image_id: str, runtime: str = "") -> None:
        self._image = image_id
        self._runtime = (f"--runtime={runtime}",) if runtime else ()

    async def __call__(self, model: Model, data: bytes) -> bytes:
        return await self.run(CHILD, request_bytes(model.name, MODEL_IN_CONTAINER, data), model.path)

    async def run(
        self, command: Sequence[str], stdin: bytes, model: Path, *, wall_seconds: float = WALL_SECONDS
    ) -> bytes:
        name = f"agentrail-job-{secrets.token_hex(8)}"
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "run",
            "--rm",
            "--interactive",
            f"--name={name}",
            *LIMITS,
            *self._runtime,
            f"--mount=type=bind,src={model},dst={MODEL_IN_CONTAINER},readonly",
            self._image,
            # ends the container by itself if the worker dies meanwhile
            "timeout",
            "--signal=KILL",
            str(wall_seconds),
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_env(),
        )
        try:
            out, err = await exchange(proc, stdin, wall_seconds + START_SECONDS)
        except BaseException:
            # killing the docker command leaves the container running
            await asyncio.shield(docker("rm", "--force", name))
            raise
        if proc.returncode != 0:
            # without a daemon the docker command exits with 1, like a failing job
            if proc.returncode == DOCKER_FAILED or (await docker("version"))[0] != 0:
                raise SandboxUnavailable(f"docker: {err}")
            raise SandboxError(f"inference failed (exit {proc.returncode}): {err}")
        return out


async def process_sandbox(model: Model, data: bytes) -> bytes:
    return await run_sandboxed(Request(model.name, model.path, data))


async def open_sandbox(s: SandboxSettings, models: Sequence[Model]) -> Infer:
    """The configured sandbox, after it has answered. Raises SandboxError: a service must not start without
    it.

    The image is taken by its id, so a tag that moves later changes nothing. Its code must give the same
    answer as ours for every model: an old image would mean wrong receipts, and those are slashed.
    """
    if s.sandbox == "process":
        log.warning("sandbox: child process, jobs share this machine's network and files (development only)")
        return process_sandbox
    code, image_id = await docker("image", "inspect", "--format={{.Id}}", s.sandbox_image)
    if code != 0:
        raise SandboxUnavailable(f"no image {s.sandbox_image} (make sandbox-image): {image_id}")
    box = ContainerSandbox(image_id, s.sandbox_runtime)
    for m in models:
        probe = b"agentrail sandbox probe"
        if await box(m, probe) != await process_sandbox(m, probe):
            raise SandboxError(
                f"{s.sandbox_image} answers differently for {m.name}: rebuild it (make sandbox-image)"
            )
    log.warning("sandbox: a container per job, image %s", image_id[7:19])
    return box
