"""Event decoding from `events.json`, which is generated from the compiled contracts (`make abis`)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, Final

from agentrail_shared.evm import abi_decode, checksum, hex_to_bytes, keccak, to_hex

EVENTS_FILE: Final = Path(__file__).with_name("events.json")


def canonical_type(p: Mapping[str, Any]) -> str:
    """`tuple[]` with components -> `(uint256,address)[]`."""
    t = str(p["type"])
    if not t.startswith("tuple"):
        return t
    return "(" + ",".join(canonical_type(c) for c in p["components"]) + ")" + t[len("tuple") :]


def _json_value(p: Mapping[str, Any], v: Any) -> Any:
    """JSON-safe: integers as decimal strings (no precision loss), bytes as hex, checksum addresses."""
    t = str(p["type"])
    if t.endswith("]"):
        inner = {**p, "type": t[: t.rindex("[")]}
        return [_json_value(inner, x) for x in v]
    if t == "tuple":
        return {c["name"]: _json_value(c, x) for c, x in zip(p["components"], v, strict=True)}
    if t == "address":
        return checksum(v)
    if t.startswith(("uint", "int")):
        return str(v)
    if t.startswith("bytes"):
        return to_hex(v)
    return v


def _hashed(t: str) -> bool:
    """An indexed value of this type is stored as its keccak hash only."""
    return t in ("string", "bytes") or t.startswith("tuple") or t.endswith("]")


@dataclass(frozen=True)
class EventAbi:
    contract: str
    name: str
    inputs: tuple[Mapping[str, Any], ...]

    @property
    def topic0(self) -> str:
        return to_hex(keccak(f"{self.name}({','.join(canonical_type(i) for i in self.inputs)})".encode()))

    def decode(self, topics: Sequence[str], data: bytes) -> dict[str, Any]:
        indexed = [i for i in self.inputs if i["indexed"]]
        plain = [i for i in self.inputs if not i["indexed"]]
        if len(topics) != len(indexed) + 1:
            raise ValueError(f"{self.name}: {len(topics)} topics, expected {len(indexed) + 1}")
        values = {
            i["name"]: abi_decode([i["type"]], hex_to_bytes(t))[0]
            for i, t in zip(indexed, topics[1:], strict=True)
        }
        decoded = abi_decode([canonical_type(i) for i in plain], data)
        values |= {i["name"]: v for i, v in zip(plain, decoded, strict=True)}
        return {i["name"]: _json_value(i, values[i["name"]]) for i in self.inputs}

    def parties(self, args: Mapping[str, Any]) -> list[str]:
        """Indexed addresses: whom the event is about."""
        found = [args[i["name"]] for i in self.inputs if i["indexed"] and i["type"] == "address"]
        return list(dict.fromkeys(found))


@cache
def load_events() -> dict[str, dict[str, EventAbi]]:
    """contract kind -> topic0 -> event."""
    out: dict[str, dict[str, EventAbi]] = {}
    for contract, events in json.loads(EVENTS_FILE.read_text()).items():
        table = {}
        for e in events:
            ev = EventAbi(contract, e["name"], tuple(e["inputs"]))
            if any(i["indexed"] and _hashed(str(i["type"])) for i in e["inputs"]):
                raise ValueError(
                    f"{contract}.{ev.name}: indexed dynamic values are only hashes, not decodable"
                )
            table[ev.topic0] = ev
        out[contract] = table
    return out


def topic(contract: str, name: str) -> str:
    return next(t for t, e in load_events()[contract].items() if e.name == name)
