# Module examples: pam-u2f

Scripts under `examples/modules/pam_u2f/` cover every public fact and operation.
See the [pam-u2f module reference](../../modules/pam_u2f.md) for the API and the
[Examples overview](../../examples.md) for the shared "connects for real" warning
and error-reporting contract. Edit `inventory.json` before running any script.

Keep a root or console recovery session open before applying PAM changes. The
credential synchronization example contains placeholders, not enrolled keys.

## Gathering facts

These four scripts are read-only. They inspect module availability, global
settings, centralized mappings and the sudo service rule. Protected-file facts
use elevation and return safe empty values when files are absent or unreadable.

::: pam_u2f_installed
    options:
      members: []

::: pam_u2f_config
    options:
      members: []

::: pam_u2f_mappings
    options:
      members: []

::: pam_u2f_service_rule
    options:
      members: []

## Installing pam-u2f

`pam_u2f.install_pam_u2f` selects apt-get, dnf or apk on the target. The script
prints a dry plan followed by the apply log.

::: pam_u2f_install
    options:
      members: []

## Managing the global configuration

`pam_u2f.configure_pam_u2f` renders the complete configuration from hashable
pairs and reconciles `root:root`/`0644` metadata without rewriting matching text.

::: pam_u2f_configure
    options:
      members: []

## Installing enrolled credentials

Enroll with `pamu2fcfg` manually and replace the placeholder credential before
running `pam_u2f.sync_u2f_mappings`. The operation replaces the complete central
authfile and keeps credential contents out of plans and logs.

::: pam_u2f_sync_mappings
    options:
      members: []

## Protecting a PAM service

`pam_u2f.enable_pam_u2f_service` appends a rule only when no active pam-u2f auth
rule exists. It never rewrites existing controls or options. Two pieces of host state have
to be there first, so the script probes both with read-only gathers before the deploy and
gates the request on the snapshots with `when=can_protect`: the service file must exist
(the operation refuses to invent a PAM stack, and reports a missing one as `OperationError`
naming the host), and `pam_u2f.so` must be installed, because PAM treats a module it
cannot load as a failure and an `auth required` line naming an absent module denies sudo
to everyone. Measured on the demo fleet, `/etc/pam.d/sudo` is absent on both Alpine hosts
— a stock image ships no `sudo` package at all — and `pam_u2f.so` is absent on ubuntu26,
so those three columns plan a skip instead of aborting the fan-out or locking a host out.
The appended rule carries `nouserok` for the same reason: without it, a user with no entry
in the authfile fails the required line. The `main` handler prints the typed error as the
documented `ERROR:` line rather than a traceback.

::: pam_u2f_enable_service
    options:
      members: []
