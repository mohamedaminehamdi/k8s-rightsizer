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

