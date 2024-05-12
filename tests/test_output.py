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

