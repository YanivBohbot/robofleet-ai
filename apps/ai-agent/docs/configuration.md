# Configuration

The variables and their defaults are in the [README](../README.md#configure-it). This note says why some values are refused.

The service reads its settings once, at the start (`config/settings.py`). A wrong value stops it with code 2 and names the variable, never its value. The passwords of the two setup commands are in another file, `config/setup_settings.py`, which the service never loads.

## Why an address is refused

`config/connection_urls.py` reads each address the way the library will. Reading it in our own way would leave a gap between what is checked and what is used.

| Refused | Why |
|---|---|
| `localhost` | Windows may try IPv6 first, where nothing listens |
| `http://` to another machine, MongoDB without TLS to another machine | the user's token, or a password, would cross the network in clear |
| MongoDB options that turn off the TLS checks | the encryption would no longer prove anything |
| PostgreSQL: `?user=`, `?password=`, `?host=` | they win over what stands before the `@`, so the check of the account would look at the wrong one |
| PostgreSQL: `service`, `passfile`, `options` | they fetch settings from another place |
| PostgreSQL: `#` | Python and PostgreSQL disagree on what follows it; write `%23` in a password |
| `mongodb+srv://` | the machines and options would come from the DNS |
| a character outside ASCII | some of them become an ASCII letter in lower case, and a false name would pass |

The backend client also ignores the proxies and passwords of the environment (`trust_env=False`): the user's token goes to the backend and nowhere else.

## In Kubernetes

`FLEET_AGENT_IN_CLUSTER=true` is set by the Helm chart only, and refused outside a pod. It changes two things:

- the service listens on `0.0.0.0`, because the Gateway is another pod;
- `http://`, and MongoDB without TLS, are also accepted towards a Service with its full name, `<service>.<namespace>.svc.cluster.local.`, final dot included. The dot means "this name and no other": without it, the DNS would try several endings.

The tokens and the MongoDB password then cross the network of the cluster in clear. The rules that would limit who can listen or call exist, but are not applied on the local cluster: [Helm README](../../../infrastructure/helm/README.md), [ADR-0021](../../../docs/architecture/adr/0021-local-kubernetes-deployment.md).

## Nothing is sent to a tracing service

Strands describes each run for tools such as LangSmith or OpenTelemetry. Those descriptions would hold the questions and the answers. Three things keep them here: no package that can send them is installed; `main.py` sets `OTEL_SDK_DISABLED=true`; and the service refuses to start when a variable that asks for it is set (`config/tracing_guard.py`), such as `LANGSMITH_TRACING` or `OTEL_EXPORTER_OTLP_ENDPOINT`.
