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


def test_json(report):
    doc = json.loads(to_json(report))
    assert doc["window"] == "7d"
    assert doc["evaluated_at"] == "2024-12-24T00:26:40+00:00"
    assert doc["pricing"]["usd_per_vcpu_hour"] == 0.031611
    assert doc["policy"]["cpu_headroom"] == 1.15
    assert doc["total_monthly_savings_usd"] == round(report.monthly_savings, 2)
    assert [w["name"] for w in doc["workloads"]] == ["debug", "web", "db"]

    web = next(w for w in doc["workloads"] if w["name"] == "web")
    app = web["containers"][0]
    assert app["replicas"] == 2
    assert app["usage"] == {"cpu_p95_cores": 0.1, "memory_max_bytes": 200 * MiB}
    assert app["current"]["cpu_limit_millicores"] == 1000
    assert app["recommended"] == {
        "cpu_request_millicores": 115,
        "cpu_limit_millicores": None,
        "memory_request_bytes": 240 * MiB,
        "memory_limit_bytes": 240 * MiB,
    }
    assert web["monthly_savings_usd"] == pytest.approx(
        sum(c["monthly_savings_usd"] for c in web["containers"]), abs=0.011
    )
    assert doc["skipped"] == [
        {
            "namespace": "shop",
            "kind": "Deployment",
            "name": "batch",
            "container": "app",
            "reason": "only 2.0h of usage data (need 24h)",
        }
    ]


def test_patches(report):
    text = to_patches(report)
    assert text.startswith("# not patchable (Pod): shop/debug\n")
    assert "# kubectl -n shop patch deployment web --type=strategic" in text
    assert "# kubectl -n shop patch statefulset db --type=strategic" in text

    docs = list(yaml.safe_load_all(text))
    assert len(docs) == 2
    containers = {
        c["name"]: c["resources"] for d in docs for c in d["spec"]["template"]["spec"]["containers"]
    }
    # Existing CPU limit is removed (null) because the default policy sets none.
    assert containers["app"] == {
        "requests": {"cpu": "115m", "memory": "240Mi"},
        "limits": {"cpu": None, "memory": "240Mi"},
    }
    assert containers["proxy"] == {
        "requests": {"cpu": "10m", "memory": "32Mi"},
        "limits": {"memory": "32Mi"},
    }
    assert containers["postgres"]["requests"] == {"cpu": "1035m", "memory": "3687Mi"}


def test_patches_with_cpu_limit_and_no_memory_limit():
    usages = [usage("app", "web", memory_limit=GiB)]
    policy = Policy(cpu_limit_ratio=2, memory_limit_ratio=0)
    custom = build_report(usages, window="7d", now=NOW, policy=policy, pricing=Pricing())
    (doc,) = yaml.safe_load_all(to_patches(custom))
    resources = doc["spec"]["template"]["spec"]["containers"][0]["resources"]
    assert resources["limits"] == {"cpu": "230m", "memory": None}


def test_patches_when_nothing_is_patchable():
    only_pod = [usage("shell", "debug", kind="Pod")]
    r = build_report(only_pod, window="7d", now=NOW, policy=Policy(), pricing=Pricing())
    assert to_patches(r) == ("# not patchable (Pod): shop/debug\n# no patchable recommendations\n")
