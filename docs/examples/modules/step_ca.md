# Module examples: step_ca

Scripts under `examples/modules/step_ca/` — one per fact and one per operation
of the [`step_ca`](../../modules/step_ca.md) module. All three reemote families
are supported — `Ubuntu`, `RedHat` and `Alpine` — and every operation script
picks its escalation tool from the host's static family: `sudo` on Ubuntu and
RedHat and passwordless `doas` on the sudo-less Alpine demo image. Connect for
real: review the [Examples overview](../../examples.md) before running them.

The module drives the `step` CLI and the `step-ca` binary and deliberately does
not install distribution packages, so the examples share one standalone
provisioning and teardown program.

## Provisioning helper

`provision_step_ca.py` is the prerequisite and teardown program; it is not
rendered as an example. It takes a required `--inventory` / `-i` path (help
`inventory file`, no default) and a required `--present` / `-p` boolean (`True`
provisions, `False` uninstalls and restores):

```bash
uv run python examples/modules/step_ca/provision_step_ca.py --inventory inventory.json --present True
uv run python examples/modules/step_ca/provision_step_ca.py --inventory inventory.json --present False
```

`--present True` installs `curl` where the base image lacks it — `apt.packages`
on Ubuntu and `apk.packages` on Alpine, while RedHat already ships `curl`
because `rpm` depends on it — and then installs the pinned Linux amd64 v0.28.2
`step` and `step-ca` release archives into `/usr/local/bin` through the
module's own `step_ca.install_binaries` operation, verifying both published
SHA-256 digests. The archives are family-independent, so one deploy serves all
three families; a host already carrying the pinned version plans no binary
change. `REEMOTE_STEP_VERSION`, `REEMOTE_STEP_CLI_URL`,
`REEMOTE_STEP_CLI_SHA256`, `REEMOTE_STEP_CA_URL` and `REEMOTE_STEP_CA_SHA256`
override the assets for another architecture or release.

`--present False` unlinks exactly `/usr/local/bin/step` and
`/usr/local/bin/step-ca` with a guarded elevated shell action per family, then
removes `curl` with `apt.packages(present=False)` on Ubuntu and
`apk.packages(present=False)` on Alpine; RedHat keeps its base-provided `curl`.
It owns only supporting software, never example residue: the service account,
directories, PKI, systemd unit and provisioners each example creates are undone
by that example itself.

The example scripts below assume the binaries are already present and do not
provision them; they only import utility functions such as `inventory_parser()`
from the helper. Every script reads the inventory file named by `--inventory`
(for example `inventory.json`), validates it up front with
`validate_inventory`, and closes its connections in `finally`. Fact examples
make no host changes. Operation examples print a dry-run plan before applying,
take `--check` to stop after the plan with no host changes or cleanup, and —
except `step_ca_install_binaries.py`, whose subject is the supporting binaries
themselves — restore their own host changes in a `finally` pass after a real
apply. A cleanup failure does not mask an apply error; when the apply
succeeded, a cleanup failure still exits non-zero.

## Installed versions

[`StepCaVersion`][reemote.modules.step_ca.step_ca.StepCaVersion] reports the
installed `step-ca` version, and
[`StepCliVersion`][reemote.modules.step_ca.step_ca.StepCliVersion] the installed
`step` version; a missing binary returns `None`.

::: step_ca_version
    options:
      members: []

::: step_cli_version
    options:
      members: []

## Initialization and configuration

[`StepCaInitialized`][reemote.modules.step_ca.step_ca.StepCaInitialized] checks
only whether `ca.json` exists without reading it.
[`StepCaConfig`][reemote.modules.step_ca.step_ca.StepCaConfig] reads and prints
the parsed configuration (which may contain sensitive operational metadata),
retrying a permission-denied read through the elevated two-tier path, and
returns `None` when the CA is not initialized.
[`StepCaCertInfo`][reemote.modules.step_ca.step_ca.StepCaCertInfo] inspects the
local root certificate through `step certificate inspect`.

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

[`step_ca.ensure_user`][reemote.modules.step_ca.step_ca.ensure_user] creates the
system group and user, reconciles an existing account's login shell, and is a
no-op once both exist with the requested shell. The example requests the
default `step` account creation and its no-op repeat, reconciles the shell to
`/bin/sh`, repeats that as a no-op and restores the default nologin shell, then
creates a custom `reemote-step-ca` user and group and repeats that as a no-op.
Its restore pass deletes both accounts.

[`step_ca.install_binaries`][reemote.modules.step_ca.step_ca.install_binaries]
validates the semantic version and both SHA-256 digests, expands `{version}` in
the two archive URLs and installs `step` and `step-ca` into `bin_dir` with a
single elevated download-verify-extract command. The example passes all
arguments explicitly (including `bin_dir`) and repeats the request: against a
host provisioned by the helper both versions already match, so the plan and
apply report no change. Its defaults pin the Linux amd64 v0.28.2 assets to
their published digests; override the `REEMOTE_STEP_*` environment variables
documented in the script for another architecture or release.

::: step_ca_ensure_user
    options:
      members: []

::: step_ca_install_binaries
    options:
      members: []

## Directories, initialization and service

[`step_ca.ensure_directories`][reemote.modules.step_ca.step_ca.ensure_directories]
reconciles configuration and secrets directories to `0750` and the database to
`0700` for the service account, and tightens an existing password file to
`0400` without ever creating or printing a password. The example stages two
throwaway demo password files (`0644`, root-owned) with `files.install` so the
tightening branch fires, reconciles the default tree twice, then repeats the
whole cycle on a custom `reemote-step-ca` account and custom paths under
`/etc/step-ca-example` passing every `user`, `group`, `config_dir`,
`secrets_dir`, `data_dir` and `password_file` option.

[`step_ca.initialize_ca`][reemote.modules.step_ca.step_ca.initialize_ca]
initializes only when `ca.json` is absent and never overwrites an initialized
CA. The example stages a `0400` throwaway demo password for its custom
`reemote-step-ca` account, reconciles a custom tree under
`/etc/step-ca-example`, and initializes with non-default `ca_name`, `dns_names`,
loopback `address` (`localhost:9000`), `provisioner_name`, `password_file`,
`config_path`, `user`, `group` and an explicit `deployment_type="standalone"`,
then repeats the request to show no overwrite. Initialization creates real CA
key material; target dedicated, disposable hosts. The restore pass removes the
example tree and account.

[`step_ca.configure_service`][reemote.modules.step_ca.step_ca.configure_service]
installs a hardened systemd unit only when its text changes, then reconciles
`daemon-reload`, restart and running/enabled state. The example guards every
request on `is_systemd_host` (`Ubuntu` or `RedHat`), so the OpenRC Alpine hosts
plan a visible skip instead of failing with `systemctl: not found`. On the
systemd families it bootstraps a disposable CA (default `step` account, staged
`0400` throwaway password, default directories, initialization on
`localhost:9000`), requests `bind_capability=True` twice (install, start,
enable, then no-op), rewrites the unit with `bind_capability=False` twice
(daemon-reload and restart, then no-op), and requests `running=False` with
`enabled=False` twice (stop, disable, then no-op). Its restore pass stops and
disables the service, removes the unit with a `daemon-reload`, removes the CA
tree and deletes the account.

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

[`step_ca.ensure_provisioner`][reemote.modules.step_ca.step_ca.ensure_provisioner]
adds a named ACME, JWK, OIDC, SCEP or X5C provisioner only when the name is
absent; an existing same-name/same-type provisioner is a no-op, while a
same-name/different-type collision and an uninitialized CA raise
`OperationError`, and argument mistakes raise `ValueError`. OIDC client secrets
and inline SCEP challenge secrets are deliberately not accepted because they
would appear in plans and logs. Because the prepare-phase read needs an
initialized CA, the example bootstraps a disposable CA in a separate deploy
(staged `0400` throwaway password, default directories, initialization on
`localhost:9000` with the initial `admin` JWK provisioner), then ensures every
type and its options — default ACME, ACME with `challenge="http-01"`,
`force_cn=True` and `require_eab=True`, JWK with `create=True` and
`password_file`, OIDC with `client_id`, `configuration_endpoint` (the CLI
fetches the discovery document to validate it; the example uses a well-known
public provider), `admins`, `domains` and `groups`, SCEP without an inline
challenge, and X5C rooted at the generated `root_ca.crt` — then prints a second
read-only plan confirming every provisioner is now a no-op. Two read-only
probes confirm the `OperationError` taxonomy for the existing `admin` name
requested as ACME and for a missing configuration path.

`--check` probes the bootstrap setup with a dry plan; when the setup is absent
it reports the hosts and skips the scoped plan instead of creating anything,
and when present prints the provisioner plan without applying it. The restore
pass removes the example CA tree and deletes the `step` account.

::: step_ca_ensure_provisioner
    options:
      members: []

## Recommended production installation

The helper above installs digest-pinned tarball binaries so the demo works on
disposable hosts of all three families. For production deployments prefer each
family's packaged installation, installing both `step-ca` and the `step` CLI
(`step-cli`) so the CA can be initialized, configured and managed.

### Ubuntu

Use Smallstep's official APT repository (or download the `.deb` release package
directly):

```bash
sudo apt update
sudo apt install -y curl gpg ca-certificates
sudo mkdir -p /etc/apt/keyrings
curl -fsSL https://packages.smallstep.com/keys/apt/repo-signing-key.gpg | sudo gpg --dearmor -o /etc/apt/keyrings/smallstep.gpg
echo "deb [signed-by=/etc/apt/keyrings/smallstep.gpg] https://packages.smallstep.com/stable/debian debs main" | sudo tee /etc/apt/sources.list.d/smallstep.list
sudo apt update
sudo apt install -y step-ca step-cli
```

`systemd` is standard here, so the hardened unit the service example renders
fits the packaged installation.

### RedHat (RHEL / Fedora)

Download the official Smallstep RPMs for the host architecture (for example
`amd64`) and install them with `dnf`:

```bash
curl -LO https://dl.smallstep.com/cli/docs-ca-install/latest/step-cli_amd64.rpm
curl -LO https://dl.smallstep.com/certificates/docs-ca-install/latest/step-ca_amd64.rpm
sudo dnf install -y ./step-cli_amd64.rpm ./step-ca_amd64.rpm
```

For another architecture or a standalone archive, download the matching
`.tar.gz` Linux binaries and copy `step` and `step-ca` into `/usr/local/bin`.
`systemd` is standard on these hosts as well.

### Alpine

Enable the community repository in `/etc/apk/repositories` if needed and
install the community-maintained packages:

```bash
sudo apk update
sudo apk add step-cli step-certificates
```

Alpine uses `musl` libc and OpenRC rather than `glibc` and systemd; verify the
exact use case (for example hardware KMS/YubiKey integration or service
management) and test thoroughly before relying on the community packages in
production. Generic Linux binary tarballs are the alternative.

### Verify

Run `step version` and `step-ca version` to confirm both binaries are installed
and executable; on Alpine, `apk info -e step-cli step-certificates` also
reports the package state.
