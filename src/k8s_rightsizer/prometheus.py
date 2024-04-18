"""Minimal client for the Prometheus instant-query HTTP API."""

from __future__ import annotations

import math

import httpx

Sample = tuple[dict[str, str], float]


class PrometheusError(Exception):
    """Prometheus could not be queried or returned an unusable response."""


class Prometheus:
    def __init__(
        self,
        url: str,
        token: str | None = None,
        verify: bool = True,
        timeout: float = 120.0,  # matches Prometheus' default --query.timeout
    ) -> None:
        self.url = url.rstrip("/")
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._client = httpx.Client(
            base_url=self.url, headers=headers, verify=verify, timeout=timeout
        )

    def query(self, promql: str, at: float) -> list[Sample]:
        """Run an instant query evaluated at unix time `at` and return (labels, value) pairs.

        POST is used so long label matchers never hit URL length limits.
        Non-finite values (NaN, +Inf) are dropped.
        """
        try:
            resp = self._client.post("api/v1/query", data={"query": promql, "time": f"{at:.3f}"})
        except httpx.TransportError as exc:
            raise PrometheusError(f"cannot reach Prometheus at {self.url}: {exc}") from exc

        if resp.status_code in (401, 403):
            raise PrometheusError(
                f"Prometheus at {self.url} rejected the request (HTTP {resp.status_code}); "
                "check the PROMETHEUS_TOKEN environment variable"
            )
        try:
            body = resp.json()
        except ValueError:
            raise PrometheusError(
                f"unexpected non-JSON response (HTTP {resp.status_code}) from {self.url}; "
                "is --prometheus-url pointing at the Prometheus API?"
            ) from None

