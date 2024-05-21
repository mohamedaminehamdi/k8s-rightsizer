import pytest
from conftest import HOUR, NOW, GiB, MiB, usage

from k8s_rightsizer.recommend import (
    HOURS_PER_MONTH,
    Policy,
    Pricing,
    Resources,
    build_report,
    ceil_to,
    parse_quantity,
    recommend,
)

PRICING = Pricing(cpu_hour=0.04, memory_hour=0.005)


def test_ceil_to_ignores_float_noise():
    assert 0.05 * 1.1 * 1000 > 55  # the trap: 55.00000000000001 would round up to 60
    assert ceil_to(0.05 * 1.1 * 1000, 5) == 55
    assert ceil_to(0.1 * 1.15 * 1000, 5) == 115
    assert ceil_to(116, 5) == 120
    assert ceil_to(200 * MiB * 1.2, MiB) == 240 * MiB
    assert ceil_to(3 * GiB * 1.2, MiB) == 3687 * MiB  # 3686.4Mi rounds up


@pytest.mark.parametrize(
    ("text", "value"),
    [("250m", 0.25), ("2", 2.0), ("1.5", 1.5), (".5", 0.5), ("64Mi", 64 * MiB), ("1Gi", GiB),
     ("500M", 500e6), ("2k", 2000.0)],
)  # fmt: skip
def test_parse_quantity(text, value):
    assert parse_quantity(text) == pytest.approx(value)


@pytest.mark.parametrize("bad", ["", "abc", "1.2.3", "-1", "10mi", "5 Gi"])
def test_parse_quantity_rejects_garbage(bad):
    with pytest.raises(ValueError):
        parse_quantity(bad)


def test_default_policy_rounding():
    rec = recommend(usage(cpu_p95=0.1, memory_max=200 * MiB), Policy(), PRICING, NOW).recommended
    assert rec == Resources(
        cpu_request=115, cpu_limit=None, memory_request=240 * MiB, memory_limit=240 * MiB
    )

