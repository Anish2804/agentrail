from __future__ import annotations

from scripts.check_deployment import compare

ART = {
    "deployedBytecode": {
        "object": "0x60" + "00" * 4 + "61" + "00" * 4 + "62",
        "immutableReferences": {"7": [{"start": 1, "length": 4}, {"start": 6, "length": 4}]},
    }
}


def code(a: str, b: str, last: str = "62") -> bytes:
    return bytes.fromhex("60" + a + "61" + b + last)


def test_immutables_are_ignored_but_shown() -> None:
    r = compare(ART, code("0000abcd", "0000abcd"))
    assert r.ok
    assert "0xabcd" in r.detail


def test_any_other_difference_fails() -> None:
    assert not compare(ART, code("0000abcd", "0000abcd", "63")).ok
    assert not compare(ART, code("0000abcd", "0000abce")).ok  # one immutable, two values
    assert not compare(ART, code("0000abcd", "0000abcd") + b"\x00").ok
    assert not compare(ART, b"").ok
