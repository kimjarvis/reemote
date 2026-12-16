# Module examples: Tailscale

Scripts under `examples/modules/tailscale/` demonstrate the four facts and four
operations of the [`tailscale`](../../modules/tailscale.md) module, one per
fact and one per operation. See the [Examples overview](../../examples.md) for
the shared "connects for real" warning and the error-reporting contract every
script follows.

The provisioning helper (`provision_tailscale.py`) is not rendered here — it is
the standalone prerequisite and teardown program, not a per-fact demonstration.
It is run separately from the examples with a required inventory file
(`--inventory`, `-i`, help "inventory file", no default) and a boolean desired
state (`--present`, `-p`): `--present True` (also `-p=True`) provisions
Tailscale, and `--present False` (also `-p=False`) uninstalls the packages and
repository files, stops and disables the daemon, and removes the daemon's local
state and the staged installer. The scripts below assume Tailscale is already
present on their hosts and do not provision it themselves; they only import
utility functions such as `inventory_parser()` and `privilege_kwargs()` from the
helper.

When provisioning, Tailscale supports all three demo families. On Ubuntu and
RedHat the helper follows Tailscale's official Linux install procedure — `curl
-fsSL https://tailscale.com/install.sh | sh` — split across reemote's two
halves the way `provision_uv.py` stages Astral's installer: a `files.download`
request stages the official script on the target at
`/tmp/reemote-tailscale-install.sh` (the target fetches it itself with `curl` or
`wget`, idempotently on the `File` fact, with no control-side fetch and no
elevation), then an elevated `Shell` action runs it under `sh` only where the
`tailscale` and `tailscaled` commands are still missing (because elevated
`sudo` executes its command directly, the guarded body is wrapped in `sh -c`).
A second deploy over the same hosts enables and starts the systemd `tailscaled`
unit via `systemd.service`, because a deploy's facts are read before any of its
commands run and the unit does not exist until the installer lands it. Alpine
uses `apk` and OpenRC rather than systemd: `apk.packages` installs `tailscale`
and `tailscale-openrc` (flagged `doas=True`; stock Alpine ships no `sudo`, only
a passwordless `doas`), and `openrc.service` enables and starts the package's
OpenRC service `tailscale` — the service name there is `tailscale`, not
`tailscaled`. Both package steps are fact-gated and therefore idempotent; the
helper deliberately omits the stateless `apk.update`, which would always report
a change and break a second provisioning run's no-op. Because the module drops
pyinfra's `requires_command` gating, a host without the Tailscale CLI raises
`CommandNotFoundError` from the gather (the unprivileged read exits 127; behind
`sudo`/`doas` the lookup failure exits 1 and the module recognises it).
Authentication is deliberately not provisioned: it needs a
`TAILSCALE_AUTH_KEY` secret that has no place in an inventory-driven helper, and
stays the `tailscale_ensure_authenticated.py` example's own job.

When deprovisioning (`--present False`), the helper stops and disables the
daemon (`systemd.service` on Ubuntu and RedHat, `openrc.service` on Alpine),
removes the packages (`apt.packages(present=False, purge=True)` for `tailscale`
and `tailscale-archive-keyring` on Ubuntu, `dnf.packages(present=False)` on
RedHat, `apk.packages(present=False)` for both Alpine packages), removes the
repository files Tailscale's install script wrote
(`files.file` with `present=False` for the apt source list and keyring and the
dnf repository), and runs one guarded elevated shell per family that removes
the daemon's state trees (`/var/lib/tailscale`, `/var/run/tailscale`), the
Alpine log file and the staged installer. Every package and file step is
fact-gated, so a converged host plans no change and a second provisioning or
deprovisioning run is idempotent. The helper is responsible only for the
supporting software, not for undoing every change made by the examples. Each
operation example undoes its own changes: `tailscale_configure_node.py` snapshots
all six preferences it touches and restores them in a `finally`,
`tailscale_ensure_connection_state.py` restores each host to its original
connected or disconnected state, and `tailscale_configure_ip_forwarding.py`
restores the runtime sysctls and the dedicated drop-in it changed. Enrollment
in `tailscale_ensure_authenticated.py` is irreversible — the example documents
that rather than faking a restore.

## Reading the node status

`TailscaleStatus` normalizes `tailscale status --json`; `TailscaleIPs` and
`TailscalePeerCount` project the same command, and `TailscalePrefs` reads
`tailscale debug prefs --json`. All four fact examples read the inventory file
named by `--inventory` (for example `--inventory inventory.json`, validated up
front with `validate_inventory`), assume Tailscale is already provisioned (run
`provision_tailscale.py --inventory inventory.json --present True` first), and
gather each fact twice on every inventory host: once unprivileged as the
inventory user and once elevated with the family's escalation tool (`sudo=True`
on Ubuntu and RedHat, `doas=True` on Alpine), grouping hosts by family for the
elevated pass because one `gather_fact` call applies one escalation flag to
every host in it. Both results print as JSON in inventory order. Pass `--su` to
add a third gather with `su=True`; that path needs the inventory entry's
`privilege` credentials (`su_user`, `su_password`), which the demo inventory
configures none of, so it is opt-in. A missing CLI raises `CommandNotFoundError`.

::: tailscale_tailscale_status
    options:
      members: []

::: tailscale_tailscale_ips
    options:
      members: []

::: tailscale_tailscale_prefs
    options:
      members: []

::: tailscale_tailscale_peer_count
    options:
      members: []

## Authenticating a node

`tailscale.ensure_authenticated` reads `TAILSCALE_AUTH_KEY` from the controller
environment, plus optional `TAILSCALE_HOSTNAME`, `TAILSCALE_LOGIN_SERVER`, and
comma-separated `TAILSCALE_ADVERTISE_TAGS` forwarded as initial-authentication
options. Already-running nodes no-op; on any other node an unset key raises the
operation's typed `OperationError` during the dry plan (caught and reported by
the script), while a supplied key is transferred through a private temporary
file and removed after use, so plans and logs contain only the spool path. The
example runs a dry plan and then applies it; `--check` stops after the plan and
makes no host changes. Enrollment changes the node's membership in the tailnet
and is not undone by the example.

::: tailscale_ensure_authenticated
    options:
      members: []

## Configuring preferences

`tailscale.configure_node` compares each requested flag with
`TailscalePrefs` and uses `tailscale set`, preserving unspecified preferences.
The example walks all six preferences, repeating each transition twice to
demonstrate apply-phase idempotence: subnet routes with `accept_routes` and
Tailscale SSH; exit-node mode with its implicit `0.0.0.0/0` and `::/0` default
routes; clearing the explicit route while exit-node mode stays enabled;
`accept_dns` and `shields_up`; and finally disabling exit-node mode and clearing
the default routes. Before planning it snapshots each host's preferences and its
restore pass puts back all six preferences whatever happened above, so the
example is self-restoring; `--check` stops after the plan. The node must already
be authenticated, because `tailscale set` refuses on a node that is not
`Running`, and enabling Tailscale SSH can interrupt a management connection
carried over Tailscale.

::: tailscale_configure_node
    options:
      members: []

## Ensuring connection state

`tailscale.ensure_connection_state` connects nodes that are not already running
with `present=True` and disconnects running nodes with `present=False`. The
example runs each state twice — connecting twice, then disconnecting twice — so
both branches and their apply-phase idempotence are exercised. Installing the
client and starting the daemon is the provisioning helper's job, and
authenticating a fresh node stays the `tailscale_ensure_authenticated.py`
example's own. Because `tailscale up` on a node that has never enrolled prints a
login URL and waits for a browser, the example reads `TailscaleStatus` first and
exits naming the logged-out hosts instead of sending a command nothing would
unblock. The same read records each host's starting backend state, so the
restore pass after a real apply reconnects nodes that were originally `Running`
and leaves originally non-running nodes disconnected; `--check` stops after the
plan.

::: tailscale_ensure_connection_state
    options:
      members: []

## Enabling forwarding

`tailscale.configure_ip_forwarding` reconciles runtime IPv4 and IPv6 forwarding
only when routes or exit-node mode are requested. The example first calls it
without either (a no-op that never reads `Sysctl`), then enables IPv4-only
forwarding for exit-node mode with `ipv6=False`, then IPv4 plus IPv6 forwarding
for subnet routes, repeating each active case to show idempotence. It also
composes `sysctl.setting` to persist both values in a dedicated drop-in,
snapshots the prior runtime values and drop-in content, and restores them in a
`finally` — removing a drop-in it created or restoring the prior content.
Runtime sysctls have no "unset", so the restore applies only to keys the host
originally reported; `--check` stops after the plan.

::: tailscale_configure_ip_forwarding
    options:
      members: []
