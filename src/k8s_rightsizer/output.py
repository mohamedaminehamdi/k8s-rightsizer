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

    for w in report.workloads:
        for i, r in enumerate(w.containers):
            first, cur, rec = i == 0, r.current, r.recommended
            table.add_row(
                workload_ref(w.namespace, w.kind, w.name) if first else "",
                r.usage.container,
                str(r.usage.replicas),
                fmt_cpu(r.usage.cpu_p95 * 1000),
                _change(fmt_cpu, cur.cpu_request, rec.cpu_request),
                fmt_memory(r.usage.memory_max),
                _change(fmt_memory, cur.memory_request, rec.memory_request),
                _change(fmt_memory, cur.memory_limit, rec.memory_limit),
                _styled(w.monthly_savings) if first else "",
                end_section=i == len(w.containers) - 1,
            )

    if report.workloads:
        console.print(table)
    else:
        console.print("No recommendations matched the filters.")
    if report.skipped:
        console.print(f"\nSkipped {len(report.skipped)} container(s):", style="yellow")
        for r in report.skipped:
            u = r.usage
            ref = workload_ref(u.namespace, u.kind, u.workload)
            console.print(f"  {ref} ({u.container}): {r.skip_reason}", markup=False)


def _styled(usd: float) -> str:
    return f"[{'green' if usd >= 0 else 'red'}]{money(usd)}[/]"


def _resources(r: Resources | None) -> dict | None:
    if r is None:
        return None
    return {
        "cpu_request_millicores": r.cpu_request,
        "cpu_limit_millicores": r.cpu_limit,
        "memory_request_bytes": r.memory_request,
        "memory_limit_bytes": r.memory_limit,
    }


def to_json(report: Report) -> str:
    doc = {
        "evaluated_at": datetime.fromtimestamp(report.evaluated_at, UTC).isoformat(),
        "window": report.window,
        "policy": asdict(report.policy),
        "pricing": {
            "usd_per_vcpu_hour": report.pricing.cpu_hour,
            "usd_per_gib_hour": report.pricing.memory_hour,
            "hours_per_month": HOURS_PER_MONTH,
        },
        "total_monthly_savings_usd": round(report.monthly_savings, 2),
        "workloads": [
            {
                "namespace": w.namespace,
                "kind": w.kind,
                "name": w.name,
                "monthly_savings_usd": round(w.monthly_savings, 2),
                "containers": [
                    {
                        "name": r.usage.container,
                        "replicas": r.usage.replicas,
                        "usage": {
                            "cpu_p95_cores": r.usage.cpu_p95,
                            "memory_max_bytes": r.usage.memory_max,
                        },
                        "current": _resources(r.current),
                        "recommended": _resources(r.recommended),
                        "monthly_savings_usd": round(r.monthly_savings, 2),
                    }
                    for r in w.containers
                ],
            }
            for w in report.workloads
        ],
        "skipped": [
            {
                "namespace": r.usage.namespace,
                "kind": r.usage.kind,
                "name": r.usage.workload,
                "container": r.usage.container,
                "reason": r.skip_reason,
            }
            for r in report.skipped
        ],
    }
    return json.dumps(doc, indent=2)


def to_patches(report: Report) -> str:
    """One YAML document per workload, ready for `kubectl patch --type=strategic`.

    Containers are merged by name. A limit the policy drops (e.g. an existing CPU
    limit) is emitted as `null`, which deletes it under strategic-merge semantics.
    """
    docs, notes = [], []
    for w in report.workloads:
        if w.kind not in PATCHABLE:
            notes.append(f"# not patchable ({w.kind}): {w.namespace}/{w.name}")
            continue
        containers = []
        for r in w.containers:
            cur, rec = r.current, r.recommended
            limits = {}
            for res, fmt, new, old in (
                ("cpu", fmt_cpu, rec.cpu_limit, cur.cpu_limit),
                ("memory", fmt_memory, rec.memory_limit, cur.memory_limit),
            ):
                if new is not None:
                    limits[res] = fmt(new)
                elif old is not None:
                    limits[res] = None
            resources = {
                "requests": {
                    "cpu": fmt_cpu(rec.cpu_request),
                    "memory": fmt_memory(rec.memory_request),
                }
            }
            if limits:
                resources["limits"] = limits
            containers.append({"name": r.usage.container, "resources": resources})

        patch = {"spec": {"template": {"spec": {"containers": containers}}}}
        header = (
            f"# {w.namespace}/{w.name}: {money(w.monthly_savings)}/month\n"
            f"# kubectl -n {w.namespace} patch {w.kind.lower()} {w.name} "
            "--type=strategic --patch-file=<this document>\n"
        )
        docs.append(header + yaml.safe_dump(patch, sort_keys=False))
    if not docs:
        notes.append("# no patchable recommendations")
    return "\n".join(notes) + ("\n" if notes else "") + "---\n".join(docs)
