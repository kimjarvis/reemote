# Caddy module

The `caddy` namespace manages Caddy on Ubuntu, RedHat and Alpine hosts. It
provides read-only facts for the installed version, Caddyfile contents and
validation, and systemd service state, plus fact-gated package, configuration
and service operations. `caddy.packages` supports Ubuntu and RedHat (Alpine
installs Caddy through `apk.packages`), and the service fact and operation
require a systemd host.

`caddy.packages` dispatches on the distribution family: apt on Debian/Ubuntu,
dnf on RedHat. Configure Caddy's official signing key and repository with
[`apt.key`](apt.md)/[`apt.repo`](apt.md) or [`dnf.key`](dnf.md)/[`dnf.repo`](dnf.md)
before `caddy.packages` when the distribution package is too old. The package
operation manages only the `caddy` package; `update=True` is intentionally
non-idempotent.

`caddy.config` compares both content and metadata. It transfers the requested
text to a deterministic `/tmp` spool, validates those exact staged bytes, then
atomically replaces the file from a same-directory temporary file with its
requested owner, group and octal mode. A failed validation aborts before the live
Caddyfile is replaced, and staged files are cleaned up after success or failure.
`reload=True` reloads or restarts the service only after a real file change. Install
and removal requests need `sudo=True` (or another supported escalation flag).

`caddy.validate` is an explicit stateless check: it always runs the validator and
a non-zero exit fails the apply phase. `caddy.service` reconciles active and boot
state through the shared systemd facts; `restarted` and `reloaded` are explicit
actions gated on the service already running and on `running=True`, so they cannot
undo a requested stop.

Automatic HTTPS requires public DNS `A`/`AAAA` records and reachable TCP ports
80 and 443 plus UDP 443 for HTTP/3. Official packages contain standard modules;
custom DNS plugins generally require an `xcaddy` build managed separately.

::: reemote.modules.caddy.caddy
    options:
      show_root_heading: false
      members:
        - CaddyVersion
        - CaddyConfig
        - CaddyConfigValidation
        - CaddyServiceState
        - CaddyServiceEnabled
        - packages
        - config
        - validate
        - service
