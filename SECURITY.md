# Security policy

## Reporting a vulnerability

Please do not open a public issue for security problems. Use GitHub's
*Report a vulnerability* button (private security advisory) on this
repository, or contact the coordinator of the DynReAct project. We aim to
acknowledge reports within five working days.

## How the platform handles security

**Secrets and credentials**

* No credentials are stored in source code, configuration files under version
  control, or container images. Every change is checked by a blocking secret
  scan (`detect-secrets`, workflow *Security*); known test fixtures are listed
  in `.secrets.baseline`.
* In the Jenkins pipelines, registry addresses, Kafka endpoints, REST URLs and
  file paths are Jenkins *Secret text* credentials injected at run time
  (`withCredentials`), with one credential per deployment profile (e.g.
  `OSS_REST_URL`, `RAS_REST_URL`), so a missing credential fails explicitly
  instead of falling back to another site.
* At run time, services read secrets from environment variables or files
  provided by the deployment (Docker secrets or the site's secret store),
  e.g. `LDAP_QUERY_PW` for the LDAP query account.

**Authentication and authorization**

* The service supports `AUTH_METHOD=ldap` (query account, user search,
  bind as the user, optional LDAPS via `LDAP_SSL`), `ldap_simple` and a
  development-only `dummy` method. With `ldap`, permissions are mapped from
  LDAP groups (`LDAP_PERMISSIONS`). User names are length-limited and LDAP
  filter characters are rejected before any query.
* `/health` is unauthenticated by design and exposes no plant data; all
  other endpoints, including `/metrics`, follow the configured method.

**Software supply chain**

* Dependencies are declared per package with bounded version ranges; the
  versions actually installed are resolved, audited (`pip-audit`) and
  recorded in a CycloneDX SBOM on every change and weekly (workflow
  *Security*), and again for the exact environment inside each container
  image built by Jenkins (stage *Supply-chain Audit (SBOM)*), where the SBOM
  is archived together with a provenance record (image, build tag, source
  revision, Jenkins build).
* Dependabot proposes updates for Python packages, base images and CI
  actions. Only GitHub-maintained actions are used in workflows; scanning
  tools are installed at pinned versions.
* Static security analysis (`bandit`) runs on every change; high-severity,
  high-confidence findings block the merge.
* Images are tagged immutably per build and per source revision.
