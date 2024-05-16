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

