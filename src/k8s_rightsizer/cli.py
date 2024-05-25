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

    return callback


def _window(value: str) -> str:
    parse_duration(value)  # raises ValueError if malformed
    return value


def _limit_ratio(value: float) -> float:
    if 0 < value < 1:
        raise ValueError("must be 0 (no limit) or >= 1 (a limit below the request is invalid)")
    return value


@click.command(context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 100})
@click.version_option(package_name="k8s-rightsizer")
@click.option(
    "--prometheus-url",
    envvar="PROMETHEUS_URL",
    default="http://localhost:9090",
    show_default=True,
    help="Prometheus base URL (env: PROMETHEUS_URL). A bearer token is read from PROMETHEUS_TOKEN.",
)
@click.option(
    "--tls-verify/--no-tls-verify",
    default=True,
    show_default=True,
    help="Verify the Prometheus TLS certificate.",
)
@click.option(
    "-n",
    "--namespace",
    "namespaces",
    multiple=True,
    callback=_check(lambda names: tuple(validate_namespace(n) for n in names)),
    help="Only analyse this namespace (repeatable).",
)
@click.option(
    "-l",
    "--selector",
    callback=_check(lambda s: selector_matchers(s) if s else []),
    help="Pod label selector, e.g. 'app=web,tier!=cache' (matched via kube_pod_labels).",
)
@click.option(
    "--window",
    default="7d",
    show_default=True,
    callback=_check(_window),
    help="Lookback window (Prometheus duration).",
)
@click.option(
    "--min-hours",
    type=click.FloatRange(min=0),
    default=_DEFAULT_POLICY.min_hours,
    show_default=True,
    help="Skip containers with less usage history than this.",
)
@click.option(
    "--min-savings",
    type=float,
    help="Only show workloads saving at least this many USD per month.",
)
@click.option(
    "--cpu-headroom",
    type=click.FloatRange(min=1),
    default=_DEFAULT_POLICY.cpu_headroom,
    show_default=True,
    help="CPU request = p95 usage x this.",
)
@click.option(
    "--memory-headroom",
    type=click.FloatRange(min=1),
    default=_DEFAULT_POLICY.memory_headroom,
    show_default=True,
    help="Memory request = max working set x this.",
)
@click.option(
    "--cpu-min",
    default="10m",
    show_default=True,
    callback=_check(parse_quantity),
    help="Floor for CPU requests.",
)
@click.option(
    "--memory-min",
    default="32Mi",
    show_default=True,
    callback=_check(parse_quantity),
    help="Floor for memory requests.",
)
@click.option(
    "--cpu-limit-ratio",
    type=float,
    default=_DEFAULT_POLICY.cpu_limit_ratio,
    show_default=True,
    callback=_check(_limit_ratio),
    help="CPU limit = request x this; 0 sets no CPU limit.",
)
@click.option(
    "--memory-limit-ratio",
    type=float,
    default=_DEFAULT_POLICY.memory_limit_ratio,
    show_default=True,
    callback=_check(_limit_ratio),
    help="Memory limit = request x this; 0 sets no memory limit.",
)
@click.option(
    "--cpu-price",
    type=click.FloatRange(min=0),
    default=_DEFAULT_PRICING.cpu_hour,
    show_default=True,
    help="USD per vCPU-hour.",
)
@click.option(
    "--memory-price",
    type=click.FloatRange(min=0),
    default=_DEFAULT_PRICING.memory_hour,
    show_default=True,
    help="USD per GiB-hour.",
)
@click.option(
    "-o",
    "--output",
    type=click.Choice(["table", "json", "patch"]),
    default="table",
    show_default=True,
    help="Output format.",
)
def main(
    prometheus_url: str,
    tls_verify: bool,
    namespaces: tuple[str, ...],
    selector: list[str],
    window: str,
    min_hours: float,
    min_savings: float | None,
    cpu_headroom: float,
    memory_headroom: float,
    cpu_min: float,
    memory_min: float,
    cpu_limit_ratio: float,
    memory_limit_ratio: float,
    cpu_price: float,
    memory_price: float,
    output: str,
) -> None:
    """Recommend Kubernetes CPU/memory requests and limits from Prometheus usage data."""
    if min_hours * 3600 > parse_duration(window):
        raise click.BadParameter(
            f"{min_hours:g}h is longer than the {window} window", param_hint="--min-hours"
        )

    policy = Policy(
        cpu_headroom=cpu_headroom,
        memory_headroom=memory_headroom,
        cpu_min=cpu_min,
        memory_min=memory_min,
        cpu_limit_ratio=cpu_limit_ratio,
        memory_limit_ratio=memory_limit_ratio,
        min_hours=min_hours,
    )
    now = time.time()
    prom = Prometheus(prometheus_url, token=os.environ.get("PROMETHEUS_TOKEN"), verify=tls_verify)
    try:
        usages = collect(prom, window, now, namespaces, selector)
    except PrometheusError as exc:
        raise click.ClickException(str(exc)) from None
    finally:
        prom.close()

    report = build_report(
        usages,
        window=window,
        now=now,
        policy=policy,
        pricing=Pricing(cpu_hour=cpu_price, memory_hour=memory_price),
        min_savings=min_savings,
    )
    if output == "json":
        click.echo(to_json(report))
    elif output == "patch":
        click.echo(to_patches(report), nl=False)
        if report.skipped:
            click.echo(f"# skipped {len(report.skipped)} container(s); see -o table", err=True)
    else:
        render_table(report, Console())
