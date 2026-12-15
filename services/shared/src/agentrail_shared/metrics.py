"""Tiny Prometheus text-format registry (counters, gauges, histograms). No global state: one registry per
service."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final

Labels = Mapping[str, str]
DEFAULT_BUCKETS: Final = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30)


def _key(labels: Labels | None) -> tuple[tuple[str, str], ...]:
    return tuple(sorted((labels or {}).items()))


def _fmt(key: tuple[tuple[str, str], ...], extra: tuple[tuple[str, str], ...] = ()) -> str:
    items = key + extra
    if not items:
        return ""
    esc = (v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") for _, v in items)
    return "{" + ",".join(f'{k}="{v}"' for (k, _), v in zip(items, esc, strict=True)) + "}"


def _num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else repr(v)


class Counter:
    def __init__(self, name: str, help_: str) -> None:
        self.name, self.help = name, help_
        self._values: dict[tuple[tuple[str, str], ...], float] = {}

    def inc(self, labels: Labels | None = None, amount: float = 1) -> None:
        k = _key(labels)
        self._values[k] = self._values.get(k, 0) + amount

    def get(self, labels: Labels | None = None) -> float:
        return self._values.get(_key(labels), 0)

    def render(self) -> list[str]:
        out = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} counter"]
        out += [f"{self.name}{_fmt(k)} {_num(v)}" for k, v in sorted(self._values.items())]
        return out


class Gauge(Counter):
    def set(self, value: float, labels: Labels | None = None) -> None:
        self._values[_key(labels)] = value

    def render(self) -> list[str]:
        return [
            line.replace(" counter", " gauge", 1) if line.startswith("# TYPE") else line
            for line in super().render()
        ]


class Histogram:
    def __init__(self, name: str, help_: str, buckets: Sequence[float] = DEFAULT_BUCKETS) -> None:
        self.name, self.help, self.buckets = name, help_, tuple(sorted(buckets))
        self._series: dict[tuple[tuple[str, str], ...], tuple[list[int], float, int]] = {}

    def observe(self, value: float, labels: Labels | None = None) -> None:
        k = _key(labels)
        counts, total, n = self._series.get(k, ([0] * len(self.buckets), 0.0, 0))
        for i, b in enumerate(self.buckets):
            if value <= b:
                counts[i] += 1
        self._series[k] = (counts, total + value, n + 1)

    def render(self) -> list[str]:
        out = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} histogram"]
        for k, (counts, total, n) in sorted(self._series.items()):
            for b, c in zip(self.buckets, counts, strict=True):
                out.append(f"{self.name}_bucket{_fmt(k, (('le', _num(b)),))} {c}")
            out.append(f"{self.name}_bucket{_fmt(k, (('le', '+Inf'),))} {n}")
            out.append(f"{self.name}_sum{_fmt(k)} {_num(total)}")
            out.append(f"{self.name}_count{_fmt(k)} {n}")
        return out


class Registry:
    def __init__(self) -> None:
        self._metrics: list[Counter | Histogram] = []

    def counter(self, name: str, help_: str) -> Counter:
        c = Counter(name, help_)
        self._metrics.append(c)
        return c

    def gauge(self, name: str, help_: str) -> Gauge:
        g = Gauge(name, help_)
        self._metrics.append(g)
        return g

    def histogram(self, name: str, help_: str, buckets: Sequence[float] = DEFAULT_BUCKETS) -> Histogram:
        h = Histogram(name, help_, buckets)
        self._metrics.append(h)
        return h

    def render(self) -> str:
        return "\n".join(line for m in self._metrics for line in m.render()) + "\n"
