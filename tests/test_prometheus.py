import httpx
import pytest
import respx
from conftest import NOW, PROM_URL, vector

from k8s_rightsizer.prometheus import Prometheus, PrometheusError

QUERY_URL = f"{PROM_URL}/api/v1/query"


@pytest.fixture
def client():
    c = Prometheus(PROM_URL + "/", token="s3cret")
    yield c
    c.close()


@respx.mock
def test_query_returns_samples_and_drops_non_finite(client):
    route = respx.post(QUERY_URL).respond(
        json=vector([({"pod": "a"}, 1.5), ({"pod": "b"}, "NaN"), ({"pod": "c"}, "+Inf")])
    )
    assert client.query("up", NOW) == [({"pod": "a"}, 1.5)]

    request = route.calls.last.request
    assert request.headers["Authorization"] == "Bearer s3cret"
    assert request.content == b"query=up&time=1735000000.000"


@respx.mock
def test_path_prefix_is_kept():
    route = respx.post("https://example.com/prometheus/api/v1/query").respond(json=vector([]))
    Prometheus("https://example.com/prometheus").query("up", NOW)
    assert route.called


@respx.mock
def test_no_token_means_no_auth_header():
    route = respx.post(QUERY_URL).respond(json=vector([]))
    Prometheus(PROM_URL).query("up", NOW)
    assert "Authorization" not in route.calls.last.request.headers


@respx.mock
def test_unreachable(client):
    respx.post(QUERY_URL).mock(side_effect=httpx.ConnectError("connection refused"))
    with pytest.raises(PrometheusError, match=f"cannot reach Prometheus at {PROM_URL}"):
        client.query("up", NOW)


@respx.mock
@pytest.mark.parametrize("status", [401, 403])
def test_auth_failure(client, status):
    respx.post(QUERY_URL).respond(status, text="denied")
    with pytest.raises(PrometheusError, match=f"HTTP {status}.*PROMETHEUS_TOKEN"):
        client.query("up", NOW)


@respx.mock
def test_query_error_is_reported_with_the_query(client):
    respx.post(QUERY_URL).respond(
        400, json={"status": "error", "errorType": "bad_data", "error": "parse error"}
    )
    with pytest.raises(PrometheusError, match=r"bad_data: parse error\n  query: rate\(x\)"):
        client.query("rate(x)", NOW)


@respx.mock
def test_non_json_response(client):
    respx.post(QUERY_URL).respond(200, text="<html>Grafana</html>")
    with pytest.raises(PrometheusError, match="non-JSON response"):
        client.query("up", NOW)


@respx.mock
def test_unexpected_result_type(client):
    respx.post(QUERY_URL).respond(
        json={"status": "success", "data": {"resultType": "matrix", "result": []}}
    )
    with pytest.raises(PrometheusError, match="expected a vector"):
        client.query("up[5m]", NOW)
