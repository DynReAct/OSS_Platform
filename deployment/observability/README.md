# Monitoring and alerting for DynReAct deployments

Optional stack that adds monitoring, alerting and dashboards to an OSS or
industrial (e.g. RAS) deployment of the DynReAct platform. It only reads from
the platform and can be added or removed without touching the services.

| Signal | Source | Used for |
|---|---|---|
| Availability | `up` of the `/metrics` scrape | `DynReActServiceDown` |
| Readiness | `GET /health` (HTTP 200 / 503) via blackbox exporter | `DynReActHealthCheckFailing` |
| Restarts | `dynreact_uptime_seconds` | `DynReActServiceRestarted` |
| Messaging | Kafka exporter: brokers, topics, consumer-group lag | `KafkaBrokerUnavailable`, `AuctionConsumerLagHigh` |
| Planning performance | `dynreact_midtermplanning_*` histograms | `MidTermOptimizationSlow` |

Short-term planning agents keep writing structured logs per container and
deployment context (see `ShortTermPlanning/README.md`); the Kafka view above
complements them with the state of the auction topics.

## Start

```bash
cp observability.env.example observability.env      # set KAFKA_BOOTSTRAP
mkdir -p secrets && openssl rand -base64 24 > secrets/grafana_admin_password
# edit prometheus/prometheus.yml (targets) and alertmanager/alertmanager.yml (receivers)
docker compose --env-file observability.env up -d
```

Prometheus: http://localhost:9090 · Alertmanager: http://localhost:9093 ·
Grafana: http://localhost:3000 (dashboard *DynReAct platform overview*).

## Security notes

* Secrets (Grafana admin password, SMTP password, service account for an
  LDAP-protected `/metrics`) are read from files under `secrets/`, which must
  not be committed. `.gitignore` excludes the folder.
* `/health` is intentionally unauthenticated and returns no plant data;
  `/metrics` follows the authentication method configured for the service.
