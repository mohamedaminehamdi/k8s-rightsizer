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

