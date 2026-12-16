# step_ca module

The `step_ca` module manages Smallstep `step-ca` and the `step` CLI through the
public API. It separates read-only inspection from idempotent reconciliation:
installed versions, initialization, parsed configuration and certificate
metadata are facts; account creation, pinned binary installation, directories,
one-time initialization, systemd service state and provisioners are operations.

The host must already have the system tools used by the selected operation
(`getent`, `stat`, `curl`, `tar`, `sha256sum`, `install` and `systemctl`). The
module does not install distribution packages or manage a reverse proxy. Use
`sudo=True` (or the inventory's `su`/`doas` equivalent) for privileged changes.

## Recommended installation

For production deployments prefer each family's packaged installation, installing
both `step-ca` and the `step` CLI (`step-cli`) so the CA can be initialized,
configured and managed: Ubuntu uses Smallstep's official APT repository (or
`.deb` release packages) for `step-ca` and `step-cli`; RedHat installs the
official Smallstep RPMs (`step-cli_amd64.rpm` and `step-ca_amd64.rpm`) with
`dnf` or generic tarballs into `/usr/local/bin`; Alpine uses the
community-maintained `apk` packages `step-cli` and `step-certificates` (or
tarballs), noting Alpine's `musl` libc and OpenRC rather than `glibc` and
systemd — verify hardware KMS/YubiKey integration or service management and
test thoroughly before relying on the community packages in production. Run
`step version` and `step-ca version` to verify both binaries (on Alpine,
`apk info -e step-cli step-certificates` also reports package state). The
[module examples page](../examples/modules/step_ca.md) carries the full
commands and the digest-pinned demo provisioning helper.

## Safety and idempotence

CA initialization runs only when `ca.json` is absent and never replaces an
initialized CA. It sets `STEPPATH` from the configuration path, rechecks the
guard in the privileged shell, and gives generated files to the service account.
Password values are not accepted as arguments and password files are not created
by these operations; provision them through a secret manager (the examples
stage a throwaway demo password file with `files.install` and remove it with
their disposable CA tree). JWK creation
requires an existing password file to prevent interactive prompting. Inline SCEP
challenge secrets are rejected because they would appear in plans and logs.
Binary installation requires SHA-256 digests for both upstream archives. The
generated systemd unit runs as the dedicated unprivileged account and can use
`CAP_NET_BIND_SERVICE` for port 443 instead of running `step-ca` as root.

::: reemote.modules.step_ca.step_ca
    options:
      show_root_heading: false
      members:
        - StepCaVersion
        - StepCliVersion
        - StepCaInitialized
        - StepCaConfig
        - StepCaCertInfo
        - StepCaCertMetadata
        - ensure_user
        - install_binaries
        - ensure_directories
        - initialize_ca
        - configure_service
        - ensure_provisioner

<!---

## Facts

`StepCaVersion` and `StepCliVersion` return the installed version string or
`None`. Missing binaries are guarded and do not fail the gather.
`StepCaInitialized` checks only whether `ca.json` exists, without reading it or
requiring permission to its contents. `StepCaConfig` parses that file into a
dictionary and retries a permission-denied read with the configured privilege
method. `StepCaCertInfo` parses Smallstep's certificate JSON into subject,
issuer and `not_after`; expiry comes from `validity.end`.

## Operations

`ensure_user` creates the system group and user, or reconciles an existing
account's login shell. `install_binaries` requires an explicit version and two
SHA-256 digests because the CLI and CA are separate upstream release archives.
It downloads, verifies and extracts both archives before installing either
binary; both installed versions must exactly match for a no-op.

`ensure_directories` reconciles configuration, secrets and data directories to
`step:step`; configuration/secrets use mode `0750` and the database uses `0700`,
matching Smallstep's generated layout. An existing password file is reconciled
to the same ownership and mode `0400`; no password file is created, and no
password is accepted as an argument.

`initialize_ca` runs non-interactively only when `ca.json` is absent. It derives
`STEPPATH` from `<step_path>/config/ca.json`, rechecks that guard inside the
privileged shell, and assigns generated files to the service account. The
default database is `/etc/step-ca/db`, matching Smallstep's `STEPPATH` layout.
It never replaces an initialized CA. `configure_service` installs a generated hardened
unit, reloads systemd and restarts only when the unit changes, then reconciles
running/enabled state. The unit uses `Environment="STEPPATH=..."` derived from
the configuration path, `ProtectSystem=strict`, explicit writable
data/certificate paths and optionally `CAP_NET_BIND_SERVICE` for port 443 rather
than running the daemon as root.

`ensure_provisioner` supports ACME, JWK, OIDC, SCEP and X5C. An existing
same-name/same-type provisioner is a no-op; a same-name/different-type collision
and an unreadable `ca.json` are host-state preconditions, so both raise
`OperationError` rather than the `ValueError` used for unusable arguments. It
passes `--root=<step_path>/certs/root_ca.crt` (derived from `ca_config` unless
`root_cert` overrides it) so `step ca provisioner add` can build the admin
client without relying on `STEPPATH`. JWK
creation requires `create=True` and an existing
`password_file`. OIDC requires a client ID and configuration endpoint (the
`step` CLI fetches the discovery endpoint to validate it); X5C
requires root certificates. OIDC client secrets and inline SCEP challenge
secrets are deliberately unsupported because they would expose them in process
listings, plans and logs.

## Adaptations from the proposal

The proposal's `name` options are `ca_name` and `provisioner_name` because `name`
is the reemote operation label. Sequence options are tuples so requests remain
hashable. `StepCaCertInfo.not_after` reflects the actual Smallstep JSON field
`validity.end`. Binary installation accepts separate URLs and digests rather
than assuming a combined archive. Compound commands ride a single elevated
`sh -c`: the descriptors because they chain `&&`, and the protected `cat`/`stat`
reads because `sudo`, `doas` and `su` exec their argument directly — an unwrapped
`if`/`case` compound would elevate nothing and die on a shell syntax error instead
of answering. An elevated CLI run names `/usr/local/bin/step` by path instead of
searching `PATH`, because sudo's `secure_path` on Enterprise Linux excludes that
directory — the same rule the unit's `step_ca_bin` follows.

## Examples

The scripts under [`examples/modules/step_ca/`](../examples/modules/step_ca.md)
gather every fact and exercise every operation. They read the inventory file
named by `--inventory` (for example `inventory.json`), assume the standalone
`provision_step_ca.py --inventory inventory.json --present True` prerequisite
has provisioned the binaries, only import utility functions from that helper,
print a dry-run plan before applying, use sudo on Ubuntu and RedHat or
passwordless doas on Alpine according to the host family, and take `--check` to
stop after the plan. Operation examples restore their own host changes after a
real apply; the examples stage a throwaway demo password file through
`files.install` and remove it with the disposable CA tree, while a real
deployment provisions the CA password from a secret manager. Initialization
creates real CA key material and the binary installer requires real release
digests: target dedicated hosts only. Ubuntu and RedHat run the hardened
systemd unit; OpenRC Alpine hosts are skipped by `is_systemd_host`.

-->
