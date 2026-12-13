"""Convert base/webauthn-sol's assertions_fixture.json into a forge-friendly, hex-only form.

Source: https://github.com/base/webauthn-sol (MIT) test/fixtures/assertions_fixture.json
Usage:  python -m scripts.vectors.convert_webauthn_fixture <source.json> <out.json>

Hex-encoding the challenge and clientDataJSON avoids JSON escaping issues in forge's parser; the
values themselves are unchanged (lossless; see scripts/tests/test_vectors.py).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def _hex32(v: int) -> str:
    return "0x" + v.to_bytes(32, "big").hex()


def convert(src: dict[str, Any]) -> dict[str, Any]:
    cases = src["cases"]
    if not isinstance(cases, list):
        raise TypeError("fixture 'cases' must be a list")
    out = []
    for c in cases:
        cdj = c["client_data_json"]
        challenge = c["challenge"].encode()
        client_data = cdj["json"].encode()
        out.append(
            {
                "authenticatorData": c["authenticator_data"],
                "challenge": "0x" + challenge.hex(),
                "challengeIndex": cdj["challenge_index"],
                "clientDataJSON": "0x" + client_data.hex(),
                "r": _hex32(c["r"]),
                "s": _hex32(c["s"]),
                "typeIndex": cdj["type_index"],
                "uv": c["uv"],
                "x": _hex32(c["x"]),
                "y": _hex32(c["y"]),
            }
        )
    return {"count": len(out), "cases": out}


def main(argv: list[str]) -> int:
    src = json.loads(Path(argv[1]).read_text())
    Path(argv[2]).write_text(json.dumps(convert(src), indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
