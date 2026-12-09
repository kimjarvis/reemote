# Module examples: step_ca

Scripts under `examples/modules/step_ca/` — one per fact or operation of the
[`step_ca`](../../modules/step_ca.md) module. They read `inventory.json`, close
connections in `finally`, and print a dry-run plan before applying operations.
They connect for real: review the [Examples overview](../../examples.md) before
running them.

The operation examples use sudo on ordinary hosts and passwordless doas on
Alpine. Because the module never installs its binaries, every script except
the installation demo itself first awaits the shared `provision_step_ca.py`,
which installs the pinned Smallstep release assets — the `step` CLI and the
`step-ca` binary — through the module's own `install_binaries` operation; the
installation demo installs them as its subject. That operation downloads with
`curl -fsSL`, which the stock Alpine image does not ship, so on the Alpine
branch the helper prepends one idempotent `apk.packages(("curl",), doas=True)`
request rather than guarding those hosts away. The service account, the CA
directories and an initialized PKI are deliberately not provisioned — each is
another example's subject — and the examples install no systemd packages. The one
exception for scoping is `step_ca_configure_service.py`, whose unit and state
checks are systemd-only: its requests carry `when=is_systemd_host`
(`host.family` in `Ubuntu` or `RedHat`), so an OpenRC Alpine host is skipped
instead of failing with `systemctl: not found`. Initialization creates
real CA key material; run it only on dedicated, disposable hosts. Provision the
CA password file through your secret manager first — no example generates or
prints a password.

## Installed versions

`step_ca_version.py` gathers `StepCaVersion`; `step_cli_version.py` gathers
`StepCliVersion`. Missing binaries return `None`.

::: step_ca_version
    options:
      members: []

::: step_cli_version
    options:
      members: []

## Initialization and configuration

`step_ca_initialized.py` checks only `ca.json` existence. `step_ca_config.py`
reads and prints parsed configuration, which may contain sensitive operational
metadata. `step_ca_cert_info.py` inspects the local root certificate through the
Smallstep CLI.

::: step_ca_initialized
    options:
      members: []

::: step_ca_config
    options:
      members: []

::: step_ca_cert_info
    options:
      members: []

## Service account and pinned binaries

`step_ca_ensure_user.py` requests the dedicated account twice to demonstrate
apply-phase idempotence. `step_ca_install_binaries.py` downloads separate CLI
and CA archives and verifies both digests. Its defaults pin the Linux amd64
v0.28.2 assets to their published SHA-256 digests so the install verifies and
runs as-is; override the `REEMOTE_STEP_*` environment variables documented in
that script for another architecture or release.

::: step_ca_ensure_user
    options:
      members: []

::: step_ca_install_binaries
    options:
      members: []

## Directories, initialization and service

`step_ca_ensure_directories.py` reconciles `0750` directories and an existing
`0400` password file. `step_ca_initialize_ca.py` initializes only when `ca.json`
is absent. `step_ca_configure_service.py` installs a hardened systemd unit and
uses `CAP_NET_BIND_SERVICE` for a privileged listen port. The unit is a systemd
artifact, so both of the script's requests guard on `is_systemd_host` and the
Alpine hosts plan a skip.

::: step_ca_ensure_directories
    options:
      members: []

::: step_ca_initialize_ca
    options:
      members: []

::: step_ca_configure_service
    options:
      members: []

## Provisioners

`step_ca_ensure_provisioner.py` adds an ACME provisioner only when its name is
absent. Existing names are never overwritten, and OIDC client secrets are not
accepted as arguments.

::: step_ca_ensure_provisioner
    options:
      members: []
