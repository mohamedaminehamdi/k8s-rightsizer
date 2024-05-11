from urllib.parse import parse_qs

import pytest
from conftest import DAY, NOW, MiB

from k8s_rightsizer.collect import (
    MissingMetricsError,
    build_queries,
    collect,
    parse_duration,
    selector_matchers,
    validate_namespace,
)


def sent_queries(router) -> list[str]:
    return [parse_qs(call.request.content.decode())["query"][0] for call in router.calls]


def by_key(usages):
    return {(u.kind, u.workload, u.container): u for u in usages}


def test_build_queries_uses_window_and_step():
    q = build_queries("3d")
    assert q["cpu_p95"] == (
        "quantile_over_time(0.95, max by (namespace, pod, container) "
        '(rate(container_cpu_usage_seconds_total{container!="", container!="POD"}[5m]))[3d:5m])'
    )
    assert q["memory_max"] == (
        "max by (namespace, pod, container) (max_over_time("
        'container_memory_working_set_bytes{container!="", container!="POD"}[3d]))'
    )
    assert 'kube_pod_container_resource_requests{resource=~"cpu|memory"}' in q["requests"]
    assert 'kube_pod_owner{owner_is_controller="true"}[3d]' in q["pod_owners"]
    assert "pod_labels" not in q


def test_build_queries_scopes_every_query_to_namespaces():
    q = build_queries("7d", namespaces=["shop", "payments"], selector=['label_app="web"'])
    assert set(q) >= {"pod_labels", "cpu_p95", "replicaset_owners"}
    for promql in q.values():
        assert 'namespace=~"shop|payments"' in promql
    assert '{label_app="web", namespace=~"shop|payments"}' in q["pod_labels"]


def test_selector_matchers():
    assert selector_matchers("app.kubernetes.io/name=web, tier!=cache,env==prod") == [
        'label_app_kubernetes_io_name="web"',
        'label_tier!="cache"',
        'label_env="prod"',
    ]
    for bad in ("app in (a,b)", "app", 'app="web"'):
        with pytest.raises(ValueError, match="unsupported selector"):
            selector_matchers(bad)


def test_validate_namespace_rejects_promql_injection():
    assert validate_namespace("kube-system") == "kube-system"
    for bad in ("Shop", 'a"}', "a|b", "-x", "x" * 64):
        with pytest.raises(ValueError):
            validate_namespace(bad)


def test_parse_duration():
    assert parse_duration("90m") == 5400
    assert parse_duration("7d") == 7 * DAY
    assert parse_duration("2w") == 14 * DAY
    with pytest.raises(ValueError):
        parse_duration("1h30m")


def test_collect_aggregates_pods_into_workloads(prom, prometheus):
    usages = by_key(collect(prom, "7d", NOW))

    web = usages[("Deployment", "web", "app")]  # resolved via ReplicaSet web-7d9c4
    assert web.namespace == "shop"
    assert web.cpu_p95 == 0.10  # max of the per-pod p95s
    assert web.memory_max == 200 * MiB
    assert web.first_seen == NOW - 7 * DAY  # oldest pod
    assert web.replicas == 2
    assert (web.cpu_request, web.memory_request) == (0.5, 512 * MiB)
    assert (web.cpu_limit, web.memory_limit) == (1.0, 1024 * MiB)

    proxy = usages[("Deployment", "web", "proxy")]
    assert proxy.cpu_request is None and proxy.memory_limit is None

    assert usages[("StatefulSet", "db", "postgres")].replicas == 1
    assert usages[("Pod", "debug", "shell")].replicas == 1  # no owner -> bare pod
    assert usages[("Deployment", "old", "app")].replicas == 0  # no current samples
    assert len(usages) == 5

    queries = sent_queries(prometheus)
    assert len(queries) == 8
    assert all(
        float(parse_qs(c.request.content.decode())["time"][0]) == NOW for c in prometheus.calls
    )


def test_collect_filters_by_selector(prom, prometheus):
    usages = collect(prom, "7d", NOW, selector=['label_app="web"'])
    assert {(u.workload, u.container) for u in usages} == {("web", "app"), ("web", "proxy")}
    assert any("kube_pod_labels{label_app=" in q for q in sent_queries(prometheus))


def test_collect_reports_selector_without_matches(prom, cluster):
    cluster["pod_labels"] = []
    with pytest.raises(MissingMetricsError, match="metric-labels-allowlist"):
        collect(prom, "7d", NOW, selector=['label_app="nope"'])


def test_collect_reports_missing_cadvisor_metrics(prom, cluster):
    cluster["cpu_p95"] = cluster["memory_max"] = []
    with pytest.raises(
        MissingMetricsError, match=r"no container usage metrics .* namespace\(s\) shop"
    ):
        collect(prom, "7d", NOW, namespaces=["shop"])


def test_collect_reports_missing_kube_state_metrics(prom, cluster):
    cluster["pod_owners"] = []
    with pytest.raises(MissingMetricsError, match="kube-state-metrics is required"):
        collect(prom, "7d", NOW)
