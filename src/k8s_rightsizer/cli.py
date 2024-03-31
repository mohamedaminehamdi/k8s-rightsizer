"""Command-line entry point."""

from __future__ import annotations

import os
import time

import click
from rich.console import Console

from .collect import collect, parse_duration, selector_matchers, validate_namespace
from .output import render_table, to_json, to_patches
from .prometheus import Prometheus, PrometheusError
from .recommend import Policy, Pricing, build_report, parse_quantity

_DEFAULT_POLICY = Policy()
_DEFAULT_PRICING = Pricing()


def _check(fn):
    """Wrap a str -> value converter as a click callback that reports ValueError nicely."""

    def callback(ctx, param, value):
        try:
            return fn(value)
        except ValueError as exc:
            raise click.BadParameter(str(exc)) from None

