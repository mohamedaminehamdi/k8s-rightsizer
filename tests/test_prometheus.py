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

