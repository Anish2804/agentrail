"""Model manifest (ADR-045): what the worker can run, pinned by sha256 and named by its on-chain model id."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from agentrail_shared.compute import model_id
from agentrail_shared.evm import to_hex

DEFAULT_DIR: Final = Path(__file__).resolve().parents[2] / "models"


class ModelError(Exception):
    pass


@dataclass(frozen=True)
class Model:
    name: str
    path: Path
    sha256: str
    max_input_bytes: int

    @property
    def model_id(self) -> bytes:
        return model_id(self.name)

    @property
    def model_id_hex(self) -> str:
        return to_hex(self.model_id)


def load_manifest(directory: Path = DEFAULT_DIR) -> dict[str, Model]:
    """Models by name; refuses a file whose sha256 differs from the manifest."""
    raw = json.loads((directory / "manifest.json").read_text())
    out: dict[str, Model] = {}
    for m in raw["models"]:
        path = (directory / m["file"]).resolve()
        if path.parent != directory.resolve():
            raise ModelError(f"model file outside the model directory: {m['file']}")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != m["sha256"]:
            raise ModelError(f"{m['name']}: sha256 {digest} != manifest {m['sha256']}")
        out[m["name"]] = Model(m["name"], path, m["sha256"], int(m["maxInputBytes"]))
    return out
