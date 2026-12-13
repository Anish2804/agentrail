from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.vectors.convert_webauthn_fixture import convert, main

CASE = {
    "uv": True,
    "x": 1,
    "y": 2,
    "challenge": 'a"b\\c',
    "r": 3,
    "s": 4,
    "authenticator_data": "0x05",
    "client_data_json": {"json": '{"type":"webauthn.get"}', "type_index": 1, "challenge_index": 23},
}


def test_convert_is_lossless() -> None:
    out = convert({"count": 1, "cases": [CASE]})
    c = out["cases"][0]
    assert out["count"] == 1
    assert bytes.fromhex(c["challenge"][2:]).decode() == CASE["challenge"]
    assert bytes.fromhex(c["clientDataJSON"][2:]).decode() == '{"type":"webauthn.get"}'
    assert int(c["r"], 16) == 3
    assert len(c["x"]) == 66
    assert (c["challengeIndex"], c["typeIndex"], c["uv"]) == (23, 1, True)


def test_convert_rejects_bad_shape() -> None:
    with pytest.raises(TypeError):
        convert({"cases": "nope"})


def test_main_writes_file(tmp_path: Path) -> None:
    src, dst = tmp_path / "in.json", tmp_path / "out.json"
    src.write_text(json.dumps({"count": 1, "cases": [CASE]}))
    assert main(["x", str(src), str(dst)]) == 0
    assert json.loads(dst.read_text())["count"] == 1
