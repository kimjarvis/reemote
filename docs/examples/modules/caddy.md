# Caddy examples

The fact examples read `inventory.json`, gather read-only state over SSH and
close every connection. The operation examples print a dry-run plan before the
apply log; the `config`, `validate`, `packages` and `config_validation` examples
first await `provision_caddy` from the sibling `provision_caddy.py` -- it
installs the Caddy binary per family (`caddy.packages` on Ubuntu and RedHat,
leading with the EPEL `epel-release` package on Enterprise Linux where the base
repositories carry no Caddy, and the `caddy` apk through `apk.packages` on
Alpine, which `caddy.packages` does not support). Ubuntu is split by release:
24.04 (noble) and newer carry `caddy` in the archive, but jammy's archives do
not, so older releases first get Caddy's official Cloudsmith repository through
the `apt.key` + `apt.repo` pair -- so `caddy validate` runs against a real
binary instead of exiting 127 and the package always resolves. The complete
`deploy_caddy.py` script in the same example directory shows the repository,
package, validated configuration and service flow on Debian/Ubuntu, sharing the
same key and repository constants.

The three `service` scripts are systemd-bound: `caddy.service` reconciles a
systemd unit, and `CaddyServiceState`/`CaddyServiceEnabled` run `systemctl show`
to read it. Each therefore guards on `is_systemd_host` (`host.family` in `Ubuntu`
or `RedHat`) — the Alpine hosts boot OpenRC, where `systemctl` is absent, so they
are skipped with a visible reason instead of raising `CommandNotFoundError:
command not found ... systemctl`.

## Caddy version

::: caddy_version
    options:
      members: []

## Caddyfile contents and validated installation

::: caddy_config
    options:
      members: []

## Configuration validation

::: caddy_config_validation
    options:
      members: []

## Package installation

::: caddy_packages
    options:
      members: []

## Service state

::: caddy_service_state
    options:
      members: []

## Service enabledment

::: caddy_service_enabled
    options:
      members: []

## Service reconciliation

::: caddy_service
    options:
      members: []

## Explicit validation

::: caddy_validate
    options:
      members: []
