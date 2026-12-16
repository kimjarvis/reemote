# Tailscale module

The `tailscale` module inspects the local Tailscale daemon and reconciles node
connection state and runtime preferences. It does not install `tailscale` or
manage `tailscaled`; compose package-manager and `systemd.service` (or
`openrc.service` on Alpine) operations for those tasks first.

## Facts

::: reemote.modules.tailscale.tailscale
    options:
      show_root_heading: false
      members:
        - TailscaleStatus
        - TailscaleStatusInfo
        - TailscaleIPs
        - TailscalePrefs
        - TailscalePrefsInfo
        - TailscalePeerCount

## Operations

::: reemote.modules.tailscale.tailscale
    options:
      show_root_heading: false
      members:
        - ensure_authenticated
        - configure_node
        - ensure_connection_state
        - configure_ip_forwarding

<!---

`TailscaleStatus` normalizes `tailscale status --json`; `TailscaleIPs` and
`TailscalePeerCount` project the same command. The peer count is the number of
known peers, both online and offline. `TailscalePrefs` reads
`tailscale debug prefs --json` and normalizes routes and booleans. All facts
return their empty defaults for empty or malformed JSON, but a missing CLI
raises `CommandNotFoundError`. The CLI exits non-zero when tailscaled is
unreachable (older releases also exited non-zero for a node that is not
`Running`, after printing the JSON), and both transport tiers keep that output
instead of raising. Pass `sudo=True`, `su=True`, or `doas=True` to a
fact call (or the operation request) when the daemon requires elevated reads.

`ensure_authenticated` is a no-op only when `BackendState` is `Running`. Any
other state requires an auth key, otherwise it raises `OperationError` during
prepare. The key is scp'd into a private temporary directory, passed through
`--authkey=file:...`, and removed on every exit of the authenticate command,
whether authentication succeeds or fails (an apply interrupted before that
command runs leaves the private key file for manual cleanup or rotation). It
never appears in a rendered command, plan, or log. The optional hostname, login
server, and tags are initial-authentication options, not ongoing reconciliation;
use `configure_node` for preference drift.

`configure_node` compares each requested preference against `TailscalePrefs` and
yields one `tailscale set` containing only changed flags. `None` leaves a flag
alone; an empty `advertise_routes=()` clears advertised routes except the
implicit exit-node default routes kept while exit-node mode is enabled. Enabling exit-node
mode implicitly advertises `0.0.0.0/0` and `::/0`; comparisons include those effective
routes, and disabling exit-node mode removes them. Sequence values
are tuples rather than the proposal's lists because `OperationRequest` values
must be hashable. A non-running node raises `OperationError` instead of silently
attempting an interactive login.

`ensure_connection_state(present=True)` yields `tailscale up` unless already
running; `present=False` yields `tailscale down` unless already stopped. It does
not install packages or start the daemon.

`configure_ip_forwarding` is runtime-only and does nothing unless routes are
advertised or exit-node mode is requested. It reconciles `net.ipv4.ip_forward`
and, by default, `net.ipv6.conf.all.forwarding` through the sysctl fact and
descriptor; pass `ipv6=False` on hosts with IPv6 disabled, where that key does
not exist. Compose `sysctl.setting` when persistence across reboot is required.

Every mutating operation needs root; flag its request `sudo=True` (or use the
inventory-selected privilege mechanism). Enabling Tailscale SSH over a management
connection carried by Tailscale can interrupt that connection, so use a separate
management path.

## Examples

The scripts under [`examples/modules/tailscale/`](../examples/modules/tailscale.md)
cover all four facts and four operations. Each reads the inventory file named by
`--inventory` (for example `inventory.json`), validates it up front with
`validate_inventory`, connects for real, and is never run by the offline pytest
suite. They assume Tailscale is already provisioned: run the standalone
`provision_tailscale.py --inventory inventory.json --present True` prerequisite
first (and `--present False` to remove it afterwards). The examples do not
provision it themselves and only import utility functions from the helper; each
operation example undoes its own changes, except the authentication example
whose enrollment is irreversible, and the dry-then-apply examples take `--check`
to stop after the plan. The fact examples gather unprivileged and again with the
family's escalator (`sudo` on Ubuntu/RedHat, `doas` on Alpine), with an opt-in
`--su` path that needs inventory privilege credentials. The preference example
exercises all six flags including implicit exit-node routes and route clearing;
the connection-state example connects and disconnects; and the forwarding
example covers the no-op, IPv4-only exit-node and IPv4+IPv6 route cases. The
authentication example reads `TAILSCALE_AUTH_KEY` (plus optional hostname, login
server and tag variables) from the controller environment; an unset key no-ops
on already-running nodes and raises the operation's `OperationError` on
non-running nodes.

-->
