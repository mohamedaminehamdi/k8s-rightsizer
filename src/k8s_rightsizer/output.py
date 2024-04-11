"""Render a Report as a rich table, JSON, or kubectl strategic-merge patches."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime

import yaml
from rich import box
from rich.console import Console
from rich.table import Table

from .recommend import HOURS_PER_MONTH, Report, Resources, fmt_cpu, fmt_memory

KIND_SHORT = {
    "Deployment": "deploy",
    "StatefulSet": "sts",
    "DaemonSet": "ds",
    "ReplicaSet": "rs",
    "Job": "job",
    "Pod": "pod",
}
PATCHABLE = ("Deployment", "StatefulSet", "DaemonSet")


def workload_ref(namespace: str, kind: str, name: str) -> str:
    return f"{namespace}/{KIND_SHORT.get(kind, kind.lower())}/{name}"


def money(usd: float) -> str:
    return f"{'-' if usd < 0 else ''}${abs(usd):,.2f}"


def _change(fmt, current: float | None, recommended: float | None) -> str:
    return f"{fmt(current)} → {fmt(recommended)}"


def render_table(report: Report, console: Console) -> None:
    p = report.policy
    table = Table(
        title=(
            f"Rightsizing over {report.window}: CPU p95 × {p.cpu_headroom:g}, "
            f"memory max × {p.memory_headroom:g}"
        ),
        box=box.SIMPLE_HEAD,
        show_footer=True,
    )
    table.add_column("Workload", footer="Total", no_wrap=True)
    table.add_column("Container")
    table.add_column("Pods", justify="right")
    table.add_column("CPU p95", justify="right")
    table.add_column("CPU request")
    table.add_column("Mem max", justify="right")
    table.add_column("Mem request")
    table.add_column("Mem limit")
    table.add_column("Savings/mo", justify="right", footer=_styled(report.monthly_savings))

