# Caddy examples

The fact examples read `inventory.json`, gather read-only state over SSH and
close every connection. The operation examples print a dry-run plan before the
apply log. The complete `deploy_caddy.py` script in the same example directory
shows the repository, package, validated configuration and service flow.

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
