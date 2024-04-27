"""Recommendation policy, cost model and Kubernetes quantity helpers."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .collect import ContainerUsage

MiB = 1024**2
GiB = 1024**3
HOURS_PER_MONTH = 730  # 365 * 24 / 12
CPU_STEP = 5  # millicores

_QUANTITY = re.compile(r"^(\d+(?:\.\d+)?|\.\d+)(m|k|M|G|T|Ki|Mi|Gi|Ti)?$")
_SUFFIX = {
    None: 1,
    "m": 1e-3,
    "k": 1e3,
    "M": 1e6,
    "G": 1e9,
    "T": 1e12,
    "Ki": 1024,
    "Mi": MiB,
    "Gi": GiB,
    "Ti": 1024**4,
}


def parse_quantity(value: str) -> float:
    """Parse a Kubernetes quantity ("250m", "0.5", "512Mi", "1G") into cores or bytes."""
    m = _QUANTITY.match(value.strip())
    if not m:
        raise ValueError(f"invalid quantity {value!r}")
    return float(m[1]) * _SUFFIX[m[2]]


def ceil_to(value: float, step: int) -> int:
    """Round up to a multiple of `step`.

    Rounding to 6 places first ignores float noise: 0.05 * 1.1 * 1000 is 55.00000000000001,
    which must become 55m, not 60m.
    """
    return math.ceil(round(value / step, 6)) * step


def fmt_cpu(millicores: float | None) -> str:
    return "-" if millicores is None else f"{millicores:.0f}m"


def fmt_memory(num_bytes: float | None) -> str:
    return "-" if num_bytes is None else f"{num_bytes / MiB:.0f}Mi"


@dataclass(frozen=True)
class Policy:
    cpu_headroom: float = 1.15  # request = p95 * headroom
    memory_headroom: float = 1.2  # request = max * headroom
    cpu_min: float = 0.010  # cores
    memory_min: float = 32 * MiB  # bytes
    cpu_limit_ratio: float = 0.0  # limit = request * ratio; 0 means no limit
    memory_limit_ratio: float = 1.0
    min_hours: float = 24.0  # skip containers with less history than this


@dataclass(frozen=True)
class Pricing:
    # Defaults approximate the per-vCPU / per-GiB split of AWS m5 on-demand
    # pricing in us-east-1. Override them with your own blended rates.
    cpu_hour: float = 0.031611  # USD per vCPU-hour
    memory_hour: float = 0.004237  # USD per GiB-hour

    def monthly(self, r: Resources) -> float:
        """Monthly cost of the *requests* of one container instance (unset counts as zero)."""
        cpu = (r.cpu_request or 0) / 1000 * self.cpu_hour
        memory = (r.memory_request or 0) / GiB * self.memory_hour
        return (cpu + memory) * HOURS_PER_MONTH


@dataclass(frozen=True)
class Resources:
    cpu_request: int | None = None  # millicores
    cpu_limit: int | None = None
    memory_request: int | None = None  # bytes
    memory_limit: int | None = None

    @classmethod
    def current(cls, u: ContainerUsage) -> Resources:
        def m(cores: float | None) -> int | None:
            return None if cores is None else round(cores * 1000)

        def b(num_bytes: float | None) -> int | None:
            return None if num_bytes is None else round(num_bytes)

        return cls(m(u.cpu_request), m(u.cpu_limit), b(u.memory_request), b(u.memory_limit))


@dataclass(frozen=True)
class Recommendation:
    usage: ContainerUsage
    current: Resources
    recommended: Resources | None = None  # None when skipped
    monthly_savings: float = 0.0  # USD across all replicas; negative = costs more
    skip_reason: str | None = None


def skip_reason(u: ContainerUsage, policy: Policy, now: float) -> str | None:
    if u.cpu_p95 is None:
        return "no CPU usage samples in the window"
    if u.memory_max is None or u.first_seen is None:
        return "no memory usage samples in the window"
    if not u.replicas:
        return "no running pods (deleted or scaled to zero?)"
    hours = (now - u.first_seen) / 3600
    if hours < policy.min_hours:
        return f"only {hours:.1f}h of usage data (need {policy.min_hours:g}h)"
    return None


def _limit(request: int, ratio: float, step: int) -> int | None:
    return ceil_to(request * ratio, step) if ratio else None


def recommend(u: ContainerUsage, policy: Policy, pricing: Pricing, now: float) -> Recommendation:
    current = Resources.current(u)
    if reason := skip_reason(u, policy, now):
        return Recommendation(u, current, skip_reason=reason)

    cpu = ceil_to(max(u.cpu_p95 * policy.cpu_headroom, policy.cpu_min) * 1000, CPU_STEP)
    memory = ceil_to(max(u.memory_max * policy.memory_headroom, policy.memory_min), MiB)
    rec = Resources(
        cpu_request=cpu,
        cpu_limit=_limit(cpu, policy.cpu_limit_ratio, CPU_STEP),
        memory_request=memory,
        memory_limit=_limit(memory, policy.memory_limit_ratio, MiB),
    )
    savings = (pricing.monthly(current) - pricing.monthly(rec)) * u.replicas
    return Recommendation(u, current, rec, savings)


@dataclass(frozen=True)
class WorkloadReport:
    namespace: str
    kind: str
    name: str
    containers: list[Recommendation]

    @property
    def monthly_savings(self) -> float:
        return sum(c.monthly_savings for c in self.containers)


@dataclass(frozen=True)
class Report:
    window: str
    evaluated_at: float
    policy: Policy
    pricing: Pricing
    workloads: list[WorkloadReport]  # sorted by savings, largest first
    skipped: list[Recommendation]

    @property
    def monthly_savings(self) -> float:
        return sum(w.monthly_savings for w in self.workloads)


def build_report(
    usages: list[ContainerUsage],
    *,
    window: str,
    now: float,
    policy: Policy,
    pricing: Pricing,
    min_savings: float | None = None,
) -> Report:
    recs = [recommend(u, policy, pricing, now) for u in usages]
    groups: dict[tuple[str, str, str], list[Recommendation]] = {}
    for r in recs:
        if r.recommended:
            key = (r.usage.namespace, r.usage.kind, r.usage.workload)
            groups.setdefault(key, []).append(r)
    workloads = [WorkloadReport(*key, containers) for key, containers in groups.items()]
    if min_savings is not None:
        workloads = [w for w in workloads if w.monthly_savings >= min_savings]
    workloads.sort(key=lambda w: w.monthly_savings, reverse=True)
    skipped = [r for r in recs if r.skip_reason]
    return Report(window, now, policy, pricing, workloads, skipped)
