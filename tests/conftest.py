"""A fake Prometheus (via respx) serving canned results for a small `shop` namespace.

Workloads in the fixture:
  shop/deploy/web  2 pods via ReplicaSet web-7d9c4, containers `app` (over-provisioned)
                   and `proxy` (no requests set, tiny usage -> floors)
  shop/sts/db      1 pod, under-provisioned (recommendation costs more)
  shop/pod/debug   bare pod, only 2h of data -> skipped
  shop/deploy/old  no running pods -> skipped
"""

from __future__ import annotations

from urllib.parse import parse_qs

import httpx
import pytest
import respx

from k8s_rightsizer.collect import ContainerUsage
from k8s_rightsizer.prometheus import Prometheus

PROM_URL = "http://prometheus.example.com"
NOW = 1_735_000_000.0
HOUR, DAY = 3600, 86400
MiB, GiB = 1024**2, 1024**3

