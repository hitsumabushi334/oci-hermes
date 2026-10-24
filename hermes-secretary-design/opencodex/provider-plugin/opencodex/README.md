# OpenCodex Hermes model-provider plugin

This Hermes 0.22.4 plugin registers the `opencodex` provider at the local
OpenCodex gateway (`http://127.0.0.1:10100/v1`). Install the directory at:

```text
$HERMES_HOME/plugins/model-providers/opencodex/
```

`HERMES_OPENCODEX_KEY` is a Hermes-only local placeholder that satisfies
Hermes `api_key` runtime for the loopback gateway. It is **not** a vendor
credential and **not** an OpenCodex upstream or API auth token. OpenCodex owns
upstream authentication separately.

For file-only deployments, set `HERMES_OPENCODEX_KEY_FILE` to a secret file
path. At plugin load, the plugin reads that file and synthesizes
`HERMES_OPENCODEX_KEY` when the inline variable is unset.

The gateway is intended to run as the system-level
`deployment/systemd/opencodex.service` unit, bound only to `127.0.0.1:10100`.
The unit runs directly as the `hermes` service user, so a `/usr/sbin/nologin`
shell for that user is compatible with service startup and does not require a
user systemd session.
