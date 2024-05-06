import json

import httpx
import pytest
import respx
import yaml
from click.testing import CliRunner
from conftest import NOW, PROM_URL

from k8s_rightsizer import cli


@pytest.fixture
def run(monkeypatch):
    monkeypatch.setattr(cli.time, "time", lambda: NOW)
    runner = CliRunner(mix_stderr=False)

    def invoke(*args, **env):
        return runner.invoke(
            cli.main, list(args), env={"PROMETHEUS_URL": PROM_URL, "COLUMNS": "200", **env}
        )

    return invoke


def test_help(run):
    result = run("--help")
    assert result.exit_code == 0
    for flag in ("--prometheus-url", "--namespace", "--selector", "--min-savings", "--output"):
        assert flag in result.output


def test_table_output(run, prometheus):
    result = run("-n", "shop")
    assert result.exit_code == 0, result.output
    assert "shop/deploy/web" in result.output
    assert "500m → 115m" in result.output
    assert "Skipped 2 container(s)" in result.output
    assert "no running pods (deleted or scaled to zero?)" in result.output


def test_json_output_and_token(run, prometheus):
    result = run("--output", "json", PROMETHEUS_TOKEN="t0ken")
    assert result.exit_code == 0, result.stderr
    doc = json.loads(result.output)
    assert {w["name"] for w in doc["workloads"]} == {"web", "db"}
    assert {s["name"] for s in doc["skipped"]} == {"debug", "old"}
    assert prometheus.calls.last.request.headers["Authorization"] == "Bearer t0ken"


def test_patch_output(run, prometheus):
    result = run("-o", "patch", "--min-savings", "0")
    assert result.exit_code == 0, result.stderr
    (doc,) = yaml.safe_load_all(result.output)  # db costs more, so it is filtered out
    names = [c["name"] for c in doc["spec"]["template"]["spec"]["containers"]]
    assert names == ["app", "proxy"]
    assert "skipped 2 container(s)" in result.stderr


def test_policy_flags_reach_recommendations(run, prometheus):
    result = run("-o", "json", "--cpu-headroom", "2", "--cpu-limit-ratio", "1.5",
                 "--memory-min", "1Gi", "--min-hours", "1")  # fmt: skip
    doc = json.loads(result.output)
    web = next(w for w in doc["workloads"] if w["name"] == "web")
    app = web["containers"][0]["recommended"]
    assert app["cpu_request_millicores"] == 200
    assert app["cpu_limit_millicores"] == 300
    assert app["memory_request_bytes"] == 1024**3
    assert {s["name"] for s in doc["skipped"]} == {"old"}  # debug now has enough data


def test_unreachable_prometheus(run):
    with respx.mock:
        respx.post(f"{PROM_URL}/api/v1/query").mock(side_effect=httpx.ConnectError("refused"))
        result = run()
    assert result.exit_code == 1
    assert f"Error: cannot reach Prometheus at {PROM_URL}" in result.stderr


def test_missing_metrics(run, prometheus, cluster):
    cluster["pod_owners"] = []
    result = run()
    assert result.exit_code == 1
    assert "kube-state-metrics is required" in result.stderr


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--window", "1h30m"], "invalid duration"),
        (["--window", "12h"], "longer than the 12h window"),
        (["-n", "Bad_NS"], "invalid namespace"),
        (["-l", "app in (a,b)"], "unsupported selector"),
        (["--memory-min", "lots"], "invalid quantity"),
        (["--cpu-limit-ratio", "0.5"], "must be 0 (no limit) or >= 1"),
        (["--cpu-headroom", "0.8"], "0.8 is not in the range x>=1"),
    ],
)
def test_bad_arguments(run, args, message):
    result = run(*args)
    assert result.exit_code == 2
    assert message in result.stderr
