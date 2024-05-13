import io
import json

import pytest
import yaml
from conftest import HOUR, NOW, GiB, MiB, usage
from rich.console import Console

from k8s_rightsizer.output import money, render_table, to_json, to_patches
from k8s_rightsizer.recommend import Policy, Pricing, build_report


@pytest.fixture
def report():
    usages = [
        usage("app", "web", replicas=2, cpu_request=0.5, cpu_limit=1.0, memory_request=512 * MiB,
              memory_limit=GiB),
        usage("proxy", "web", replicas=2, cpu_p95=0.002, memory_max=10 * MiB),
        usage("postgres", "db", kind="StatefulSet", cpu_p95=0.9, memory_max=3 * GiB,
              cpu_request=0.25, memory_request=2 * GiB),
        usage("shell", "debug", kind="Pod", cpu_request=1.0, memory_request=GiB),
        usage("app", "batch", first_seen=NOW - 2 * HOUR),
    ]  # fmt: skip
    return build_report(usages, window="7d", now=NOW, policy=Policy(), pricing=Pricing())


def test_money():
    assert money(1234.5) == "$1,234.50"
    assert money(-3.2) == "-$3.20"


def test_table(report):
    buf = io.StringIO()
    render_table(report, Console(file=buf, width=200))
    out = buf.getvalue()
    assert "shop/deploy/web" in out and "shop/sts/db" in out and "shop/pod/debug" in out
    assert "500m → 115m" in out
    assert "512Mi → 240Mi" in out
    assert "1024Mi → 240Mi" in out  # memory limit
    assert "- → 10m" in out and "- → 32Mi" in out  # proxy had nothing set: floors
    assert "Total" in out and money(report.monthly_savings) in out
    assert money(report.workloads[0].monthly_savings) in out
    assert "Skipped 1 container(s)" in out
    assert "shop/deploy/batch (app): only 2.0h of usage data (need 24h)" in out


def test_table_without_results():
    empty = build_report([], window="7d", now=NOW, policy=Policy(), pricing=Pricing())
    buf = io.StringIO()
    render_table(empty, Console(file=buf, width=120))
    assert "No recommendations" in buf.getvalue()

