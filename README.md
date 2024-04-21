# k8s-rightsizer

A small CLI that reads real container usage from Prometheus, recommends Kubernetes
CPU/memory **requests and limits** per workload, and estimates what the change saves
(or costs) per month.

```
$ k8s-rightsizer --prometheus-url http://localhost:9090
```

## Why

Requests are what the scheduler reserves and what you pay for in node capacity, but they
are usually set once, by guesswork, and never revisited. The data to fix them already
sits in Prometheus (cAdvisor + kube-state-metrics). `k8s-rightsizer` turns that data into
concrete, reviewable numbers and `kubectl` patches, with no in-cluster controller, no
webhook and no write access to the cluster.

## How recommendations are computed

**1. Collect** (instant queries against `/api/v1/query`, evaluated at the same timestamp):

| Signal | PromQL (per `namespace, pod, container`) |
| --- | --- |
| CPU p95 | `quantile_over_time(0.95, max by (...) (rate(container_cpu_usage_seconds_total[5m]))[7d:5m])` |
| Memory peak | `max by (...) (max_over_time(container_memory_working_set_bytes[7d]))` |
| History length | `min_over_time(timestamp(container_memory_working_set_bytes)[7d:5m])` |
| Running pods | `container_memory_working_set_bytes` (instant) |
| Current settings | `kube_pod_container_resource_requests` / `_limits` (instant) |
| Ownership | `kube_pod_owner`, `kube_replicaset_owner` (over the window) |
| `--selector` | `kube_pod_labels` (over the window) |

cAdvisor series for the pause container (`container="POD"`) and pod-level cgroups
(`container=""`) are excluded.

**2. Aggregate.** Pods are mapped to their workload through owner references
(Pod → ReplicaSet → Deployment, or directly to a StatefulSet/DaemonSet/Job; pods without
a controller are reported as kind `Pod`). Per workload and container:

- CPU p95 = the highest per-pod p95 (requests are per pod, so size for the busiest one)
- memory peak = the highest per-pod max working set
- replicas = pods reporting right now
- current requests/limits = the highest value across running pods

**3. Recommend** (every knob is a flag):

| Setting | Default rule |
| --- | --- |
| CPU request | `p95 × 1.15`, rounded **up** to 5m, at least `10m` |
| Memory request | `max × 1.2`, rounded **up** to 1Mi, at least `32Mi` |
| Memory limit | `= memory request` (`--memory-limit-ratio`) |
| CPU limit | none (`--cpu-limit-ratio` to set one); an existing CPU limit is removed in the patch |

Containers are **skipped, with the reason printed**, when there are no CPU or memory
samples, when no pod is running, or when the oldest sample is younger than
`--min-hours` (default 24h).

**4. Estimate cost.** Only requests are priced, because requests are what reserve node
capacity:

```
monthly cost = (vCPU × $/vCPU-hour + GiB × $/GiB-hour) × 730 h × replicas
savings      = cost(current requests) − cost(recommended requests)
```

The defaults, `$0.031611` per vCPU-hour and `$0.004237` per GiB-hour, approximate the
per-unit split of AWS m5 on-demand pricing in us-east-1. Pass `--cpu-price` /
`--memory-price` with your own blended rates. Containers without requests count as zero
today, so giving them requests shows up as a (negative) cost.

## Quickstart

Requirements: Python 3.12+, and a Prometheus that scrapes the kubelet's cAdvisor
endpoint and kube-state-metrics v2 (the kube-prometheus-stack does both).

```bash
# Install the CLI from a checkout
uv tool install .            # or: pipx install .

# Point it at Prometheus (here via a port-forward)
kubectl -n monitoring port-forward svc/prometheus-operated 9090 &
k8s-rightsizer --namespace shop

# Machine-readable report, or patches to review and apply
k8s-rightsizer -n shop -o json > report.json
k8s-rightsizer -n shop -o patch --min-savings 5 > patches.yaml
```

Behind an authenticating proxy, export `PROMETHEUS_TOKEN`; it is sent as
`Authorization: Bearer <token>` and is deliberately not accepted as a flag, so it stays
out of shell history and process listings.

## CLI reference

| Option | Default | Description |
| --- | --- | --- |
| `--prometheus-url` | `http://localhost:9090` | Prometheus base URL; env `PROMETHEUS_URL`. Path prefixes such as `https://example.com/prometheus` work. |
| `--tls-verify / --no-tls-verify` | verify | Verify the Prometheus TLS certificate. |
| `-n, --namespace` | all | Only this namespace; repeatable. |
| `-l, --selector` | none | Pod label selector, e.g. `app=web,tier!=cache` (`=`, `==`, `!=`). |
| `--window` | `7d` | Lookback window: `<n>` followed by `s`, `m`, `h`, `d` or `w`. |
| `--min-hours` | `24` | Skip containers with less history than this. |
| `--min-savings` | none | Only show workloads saving at least this many USD/month. |
| `--cpu-headroom` | `1.15` | CPU request = p95 × this. |
| `--memory-headroom` | `1.2` | Memory request = max × this. |
| `--cpu-min` | `10m` | Floor for CPU requests (Kubernetes quantity). |
| `--memory-min` | `32Mi` | Floor for memory requests (Kubernetes quantity). |
| `--cpu-limit-ratio` | `0` | CPU limit = request × this; `0` means no CPU limit. |
| `--memory-limit-ratio` | `1.0` | Memory limit = request × this; `0` means no memory limit. |
| `--cpu-price` | `0.031611` | USD per vCPU-hour. |
| `--memory-price` | `0.004237` | USD per GiB-hour. |
| `-o, --output` | `table` | `table`, `json` or `patch`. |
| `--version`, `-h/--help` | | |

Exit codes: `0` success, `1` Prometheus unreachable / query failed / required metrics
missing, `2` invalid arguments.

## Example output

Run against a Prometheus holding three days of usage for five workloads:

```
                     Rightsizing over 7d: CPU p95 × 1.15, memory max × 1.2

  Workload                  Container   Pods   CPU p95   CPU request    Mem max   Mem request       Mem limit        Savings/mo
 ──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
  shop/deploy/api           api            3      403m   1000m → 465m     690Mi   2048Mi → 828Mi    2048Mi → 828Mi       $48.09

  shop/deploy/web           app            2      104m   500m → 120m      205Mi   512Mi → 246Mi     1024Mi → 246Mi       $18.49
                            proxy          2        4m   - → 10m           12Mi   - → 32Mi          - → 32Mi

  billing/deploy/invoicer   invoicer       2       48m   250m → 55m       300Mi   512Mi → 360Mi     512Mi → 360Mi         $9.92

  shop/sts/postgres         postgres       1      917m   250m → 1055m    3100Mi   2048Mi → 3720Mi   - → 3720Mi          -$23.63

  Total                                                                                                                  $52.87

Skipped 1 container(s):
  billing/deploy/exporter (exporter): only 6.0h of usage data (need 24h)
```

`postgres` is under-provisioned, so its recommendation costs money; that is the point
of showing negative savings rather than hiding them.

`-o patch` prints one strategic-merge patch per Deployment/StatefulSet/DaemonSet:

```yaml
# billing/invoicer: $9.92/month
# kubectl -n billing patch deployment invoicer --type=strategic --patch-file=<this document>
spec:
  template:
    spec:
      containers:
      - name: invoicer
        resources:
          requests:
            cpu: 55m
            memory: 360Mi
          limits:
            cpu: null
            memory: 360Mi
```

`cpu: null` deletes the existing CPU limit. Save a document to a file and apply it with
the command in its header, or preview it with
`kubectl patch --local -f deploy.yaml --type=strategic --patch-file=patch.yaml -o yaml`.

`-o json` returns the same data with raw numbers (`cpu_p95_cores`, `memory_max_bytes`,
`*_millicores`, `*_bytes`), the policy and pricing used, per-container and per-workload
`monthly_savings_usd`, and a `skipped` list with reasons.

## Running in the cluster

The `Dockerfile` builds a slim, non-root image whose default command prints the JSON
report. [`deploy/cronjob.yaml`](deploy/cronjob.yaml) runs it weekly; the pod needs no
service account token because it only talks to Prometheus.

```bash
docker build -t registry.example.com/platform/k8s-rightsizer:0.1.0 .
kubectl apply -f deploy/cronjob.yaml
```

## Development

```bash
make install   # uv sync (runtime + dev dependencies, from uv.lock)
make check     # ruff check, ruff format --check, pytest
make format    # apply ruff fixes and formatting
make image     # docker build
```

The tests use [respx](https://lundberg.github.io/respx/) to stand in for Prometheus,
covering query construction, aggregation, rounding and floors, the savings maths,
every output format and the error paths. No cluster is needed.

## Limitations

- **Point-in-time sizing.** p95 and max over a window are not a forecast. Run it over a
  window that includes your busy periods (month-end, batch nights) and re-run regularly.
- **Memory max is a single sample.** One spike sets the request; that is deliberate for
  OOM safety but can be conservative.
- **No HPA/VPA awareness.** For workloads scaled by an HPA on CPU utilisation, lowering
  requests changes the scaling target. Review those by hand.
- **Equality selectors only**, and kube-state-metrics v2 exports pod labels only when
  they are listed in its `--metric-labels-allowlist`.
- **Jobs are reported per Job**, not rolled up to their CronJob, and are not patchable.
- **Init containers and ephemeral storage** are not considered.
- `rate(...[5m])` assumes a cAdvisor scrape interval of 2.5 minutes or less.
- The cost model prices requests at flat per-unit rates. It ignores bin-packing, spot or
  committed-use discounts, and node overhead.

## Roadmap

- Roll Jobs up to their CronJob and recognise Argo Rollouts.
- Optional HPA-aware mode that keeps the utilisation target stable.
- `--output-dir` that writes one patch file per workload.
- Use a range-query fallback for Prometheus-compatible backends that limit subqueries.

## License

[MIT](LICENSE)
