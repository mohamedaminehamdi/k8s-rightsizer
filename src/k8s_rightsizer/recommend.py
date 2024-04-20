"""Recommendation policy, cost model and Kubernetes quantity helpers."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .collect import ContainerUsage

MiB = 1024**2
GiB = 1024**3
HOURS_PER_MONTH = 730  # 365 * 24 / 12
CPU_STEP = 5  # millicores

_QUANTITY = re.compile(r"^(\d+(?:\.\d+)?|\.\d+)(m|k|M|G|T|Ki|Mi|Gi|Ti)?$")
_SUFFIX = {
    None: 1,
    "m": 1e-3,
    "k": 1e3,
    "M": 1e6,
    "G": 1e9,
    "T": 1e12,
    "Ki": 1024,
    "Mi": MiB,
    "Gi": GiB,
    "Ti": 1024**4,
}

