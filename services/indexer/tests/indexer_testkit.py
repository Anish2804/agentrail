"""A scriptable chain with real block hashes, parent links, blooms and ABI-encoded logs. It can reorganize."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from agentrail_indexer.abi import EventAbi, canonical_type, load_events
from agentrail_indexer.chain import Header, Log, LogQuery
from agentrail_indexer.sources import Sources
from agentrail_shared.evm import abi_encode, checksum, hex_to_bytes, keccak, to_hex


def addr(n: int) -> str:
    return checksum("0x" + f"{n:040x}")


FACTORY, PASSKEY, SESSIONS, GUARD, PAYMASTER, MARKET, TOKEN, ENTRY = (addr(0xC0DE00 + i) for i in range(8))
ALICE, BOB, PROVIDER, SIGNER, STRANGER = (addr(0xACC000 + i) for i in range(5))
MODEL, INPUT, OUTPUT, OTHER = ("0x" + c * 64 for c in "abcd")
START = 3
T0 = 1_760_000_000

SOURCES = Sources(
    start_block=START,
    factory=(FACTORY,),
    passkey_validator=(PASSKEY,),
    session_validator=(SESSIONS,),
    spend_guard=(GUARD,),
    paymaster=(PAYMASTER,),
    marketplace=(MARKET,),
    token=(TOKEN,),
    entry_point=(ENTRY,),
)


@dataclass(frozen=True)
class Emit:
    """An event to be mined. `tx` groups events into one transaction."""

    address: str
    contract: str
    name: str
    args: tuple[Any, ...]
    tx: str | None = None


def _bytes(t: str, v: Any) -> Any:
    return hex_to_bytes(v) if t.startswith("bytes") and isinstance(v, str) else v


def _encode(e: Emit) -> tuple[tuple[str, ...], bytes]:
    abi: EventAbi = next(a for a in load_events()[e.contract].values() if a.name == e.name)
    pairs = list(zip(abi.inputs, e.args, strict=True))
    topics = [to_hex(abi_encode([i["type"]], [_bytes(i["type"], v)])) for i, v in pairs if i["indexed"]]
    plain = [(canonical_type(i), _bytes(i["type"], v)) for i, v in pairs if not i["indexed"]]
    return (abi.topic0, *topics), abi_encode([t for t, _ in plain], [v for _, v in plain])


def _bloom(logs: list[Log]) -> int:
    out = 0
    for x in logs:
        for item in (x.address, *x.topics):
            h = keccak(hex_to_bytes(item))
            for i in (0, 2, 4):
                out |= 1 << (int.from_bytes(h[i : i + 2]) % 2048)
    return out


@dataclass
class FakeChain:
    salt: int = 0
    headers: list[Header] = field(default_factory=list)
    logs: dict[str, list[Log]] = field(default_factory=dict)
    visible: int | None = None  # a lagging node: blocks above this do not exist for it
    calls: list[str] = field(default_factory=list)
    on_logs: Callable[[], None] | None = None  # runs before a log query is answered (races)

    def __post_init__(self) -> None:
        if not self.headers:
            self.mine()

    @property
    def head(self) -> int:
        return len(self.headers) - 1

    def mine(self, *emits: Emit) -> int:
        n = len(self.headers)
        parent = self.headers[-1].hash if self.headers else "0x" + "00" * 32
        block_hash = to_hex(keccak(f"{parent}|{n}|{self.salt}|{emits}".encode()))
        logs = []
        for i, e in enumerate(emits):
            topics, data = _encode(e)
            tx = to_hex(keccak((e.tx or f"{block_hash}|{i}").encode()))
            logs.append(Log(e.address.lower(), topics, data, n, block_hash, tx, i))
        self.headers.append(Header(n, block_hash, parent, T0 + n, _bloom(logs)))
        self.logs[block_hash] = logs
        return n

    def mine_many(self, n: int) -> None:
        for _ in range(n):
            self.mine()

    def reorg(self, depth: int) -> None:
        """Drop the last `depth` blocks; blocks mined from here on have other hashes."""
        del self.headers[len(self.headers) - depth :]
        self.salt += 1

    async def header(self, number: int | None) -> Header | None:
        top = self.head if self.visible is None else min(self.visible, self.head)
        n = top if number is None else number
        return self.headers[n] if 0 <= n <= top else None

    def _match(self, x: Log, q: LogQuery) -> bool:
        if x.address not in {a.lower() for a in q.addresses} or len(x.topics) < len(q.topics):
            return False
        return all(alts is None or t in alts for t, alts in zip(x.topics, q.topics, strict=False))

    async def logs_at(self, block_hash: str, q: LogQuery) -> list[Log]:
        self.calls.append("at")
        if self.on_logs:
            self.on_logs()
        return [x for x in self.logs[block_hash] if self._match(x, q)]

    async def logs_in(self, first: int, last: int, q: LogQuery) -> list[Log]:
        self.calls.append("in")
        if self.on_logs:
            self.on_logs()
        return [x for h in self.headers[first : last + 1] for x in self.logs[h.hash] if self._match(x, q)]


# ---------------------------------------------------------------------------------- events


def market(name: str, *args: Any, tx: str | None = None) -> Emit:
    return Emit(MARKET, "ComputeMarketplace", name, args, tx)


def created(job: int, price: int = 250_000, buyer: str = ALICE) -> Emit:
    return market("JobCreated", job, buyer, PROVIDER, MODEL, INPUT, price, price * 3 // 2, T0 + 900)


def submitted(job: int) -> Emit:
    return market("ReceiptSubmitted", job, OUTPUT, T0 + 500)


def finalized(job: int) -> Emit:
    return market("JobFinalized", job, 247_500, 2_500)


def challenged(job: int) -> Emit:
    return market("Challenged", job, STRANGER, 250_000, T0 + 800)


def slashed(job: int) -> tuple[Emit, ...]:
    """In the contract's order: deactivated, slashed, resolved."""
    return (
        market("ActiveSet", PROVIDER, False),
        market("ProviderSlashed", job, PROVIDER, 375_000, 187_500, 187_500),
        market("ChallengeResolved", job, False, OTHER),
    )


def account(who: str, tx: str | None = None) -> Emit:
    return Emit(FACTORY, "AgentAccountFactory", "AccountCreated", (who, "0x" + "11" * 32, 7), tx)


def paused(who: str, on: bool) -> Emit:
    return Emit(who, "AgentAccount", "PausedSet", (on,))


def uninstalled(who: str, module: str, kind: int = 1) -> Emit:
    return Emit(who, "AgentAccount", "ModuleUninstalled", (kind, module))


def transfer(a: str, b: str, amount: int, tx: str | None = None) -> Emit:
    return Emit(TOKEN, "Token", "Transfer", (a, b, amount), tx)


def session(who: str, *, until: int = T0 + 10_000, sid: str = "0x" + "22" * 32) -> Emit:
    cfg = (T0, until, TOKEN, 5_000_000, 50_000_000, 20, True)
    return Emit(SESSIONS, "SessionKeyValidator", "SessionEnabled", (who, SIGNER, sid, cfg))


def revoked(who: str) -> Emit:
    return Emit(SESSIONS, "SessionKeyValidator", "SessionRevoked", (who, SIGNER, "0x" + "22" * 32))


def cap(who: str, amount: int) -> Emit:
    return Emit(GUARD, "SpendGuardHook", "CapSet", (who, TOKEN, amount))


def without(sources: Sources, **over: Any) -> Sources:
    return Sources.model_validate(sources.model_dump() | over)
