# 15. The Helm chart, folder by folder

The files of `infrastructure/helm/robofleet` and what each one creates. `values.yaml` holds the defaults, `values-kind.yaml` the overrides for the kind cluster; Helm fills the `templates/` with them.

![Helm chart structure](./15-helm-chart.svg)

Interactive viewer (download the HTML and open it in a browser; GitHub shows it as source): [15-helm-chart.html](./15-helm-chart.html)

```mermaid
flowchart LR
  C["robofleet chart 0.7.0"] --> V["values.yaml"]
  C --> VK["values-kind.yaml"]
  C --> T["templates/"]
  T --> H["_helpers.tpl"]
  T --> ST["stores: postgres/ redis/ mongo/ kafka/"]
  T --> J["jobs/ (4 hook Jobs)"]
  T --> AP["apps: backend/ telemetry-worker/ simulator/ frontend/ fleet-agent/"]
  T --> G["gateway/ (Gateway + 3 HTTPRoutes)"]
  T --> NP["networkpolicies/ (15 policies)"]
  T --> N["NOTES.txt"]
```

## Status

| Element | Status |
|---|---|
| Every folder shown | Implemented (chart 0.7.0, steps K0 to K6) |

## Source of truth

- [infrastructure/helm/robofleet/](../../infrastructure/helm/robofleet/)
- [infrastructure/helm/README.md](../../infrastructure/helm/README.md), section "How the files fit"
