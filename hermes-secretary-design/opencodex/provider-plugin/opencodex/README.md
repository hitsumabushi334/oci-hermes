# OpenCodex Hermes model-provider plugin

This Hermes 0.19.0 plugin registers the `opencodex` provider at the local
OpenCodex gateway (`http://127.0.0.1:10100/v1`). Install the directory at:

```text
$HERMES_HOME/plugins/model-providers/opencodex/
```

Hermes uses `HERMES_OPENCODEX_KEY` when the gateway requires an API key. The
plugin does not read or manage vendor credentials; OpenCodex owns upstream
authentication.

The gateway is intended to run as the system-level
`deployment/systemd/opencodex.service` unit, bound only to `127.0.0.1:10100`.
The unit runs directly as the `hermes` service user, so a `/usr/sbin/nologin`
shell for that user is compatible with service startup and does not require a
user systemd session.
