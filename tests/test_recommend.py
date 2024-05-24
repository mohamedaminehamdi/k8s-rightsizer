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


def test_floors_apply_to_tiny_usage():
    rec = recommend(usage(cpu_p95=0.002, memory_max=10 * MiB), Policy(), PRICING, NOW).recommended
    assert (rec.cpu_request, rec.memory_request) == (10, 32 * MiB)

    custom = Policy(cpu_min=0.0501, memory_min=100e6)  # floors are rounded up too
    rec = recommend(usage(cpu_p95=0.0, memory_max=0.0), custom, PRICING, NOW).recommended
    assert (rec.cpu_request, rec.memory_request) == (55, 96 * MiB)


def test_limit_ratios():
    policy = Policy(cpu_limit_ratio=2.0, memory_limit_ratio=0)
    rec = recommend(usage(cpu_p95=0.1), policy, PRICING, NOW).recommended
    assert (rec.cpu_limit, rec.memory_limit) == (230, None)

    policy = Policy(cpu_limit_ratio=1.5, memory_limit_ratio=1.5)
    rec = recommend(usage(cpu_p95=0.1, memory_max=200 * MiB), policy, PRICING, NOW).recommended
    assert (rec.cpu_limit, rec.memory_limit) == (175, 360 * MiB)  # 172.5m -> 175m


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"cpu_p95": None}, "no CPU usage samples"),
        ({"memory_max": None}, "no memory usage samples"),
        ({"replicas": 0}, "no running pods"),
        ({"first_seen": NOW - 2 * HOUR}, "only 2.0h of usage data (need 24h)"),
    ],
)
def test_skip_reasons(kw, reason):
    rec = recommend(usage(**kw), Policy(), PRICING, NOW)
    assert rec.recommended is None
    assert reason in rec.skip_reason


def test_min_hours_is_configurable():
    u = usage(first_seen=NOW - 2 * HOUR)
    assert recommend(u, Policy(min_hours=1), PRICING, NOW).recommended is not None


def test_pricing_monthly():
    r = Resources(cpu_request=500, memory_request=2 * GiB)
    assert PRICING.monthly(r) == pytest.approx((0.5 * 0.04 + 2 * 0.005) * HOURS_PER_MONTH)
    assert PRICING.monthly(Resources()) == 0


def test_savings_scale_with_replicas():
    u = usage(cpu_p95=0.1, memory_max=200 * MiB, replicas=3, cpu_request=0.5,
              memory_request=512 * MiB)  # fmt: skip
    rec = recommend(u, Policy(), PRICING, NOW)
    per_pod = ((500 - 115) / 1000 * 0.04 + (512 - 240) / 1024 * 0.005) * HOURS_PER_MONTH
    assert rec.monthly_savings == pytest.approx(3 * per_pod)


def test_missing_requests_cost_money():
    rec = recommend(usage(cpu_p95=0.1, memory_max=200 * MiB), Policy(), PRICING, NOW)
    assert rec.monthly_savings == pytest.approx(-PRICING.monthly(rec.recommended))


def test_build_report_groups_sorts_and_filters():
    usages = [
        usage("app", "web", replicas=2, cpu_request=1.0, memory_request=GiB),
        usage("proxy", "web", replicas=2),  # costs a little more
        usage("api", "small", cpu_request=0.15, memory_request=256 * MiB),
        usage("shell", "debug", first_seen=NOW - HOUR),  # skipped
    ]
    report = build_report(usages, window="7d", now=NOW, policy=Policy(), pricing=PRICING)
    assert [w.name for w in report.workloads] == ["web", "small"]
    web = report.workloads[0]
    assert [c.usage.container for c in web.containers] == ["app", "proxy"]
    assert web.monthly_savings == pytest.approx(sum(c.monthly_savings for c in web.containers))
    assert report.monthly_savings == pytest.approx(sum(w.monthly_savings for w in report.workloads))
    assert [r.usage.workload for r in report.skipped] == ["debug"]

    filtered = build_report(
        usages, window="7d", now=NOW, policy=Policy(), pricing=PRICING, min_savings=5
    )
    assert [w.name for w in filtered.workloads] == ["web"]
    assert len(filtered.skipped) == 1  # skipped containers are always reported
