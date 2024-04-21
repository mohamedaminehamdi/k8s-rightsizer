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


def parse_quantity(value: str) -> float:
    """Parse a Kubernetes quantity ("250m", "0.5", "512Mi", "1G") into cores or bytes."""
    m = _QUANTITY.match(value.strip())
    if not m:
        raise ValueError(f"invalid quantity {value!r}")
    return float(m[1]) * _SUFFIX[m[2]]


def ceil_to(value: float, step: int) -> int:
    """Round up to a multiple of `step`.

    Rounding to 6 places first ignores float noise: 0.05 * 1.1 * 1000 is 55.00000000000001,
    which must become 55m, not 60m.
    """
    return math.ceil(round(value / step, 6)) * step


