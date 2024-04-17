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

