# Module examples: systemd_networkd

Scripts under `examples/modules/systemd_networkd/` — one per fact or operation of
the [`systemd_networkd`](../../modules/systemd_networkd.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The module is supported on host OS families **Ubuntu only**: the provisioning
helper carries `SUPPORTED_FAMILIES = ("Ubuntu",)` and every script takes its
guard from it. Ubuntu ships `networkctl` in its `systemd` package and owns its
links with networkd. Alpine runs OpenRC and has no `networkctl` at all.
Enterprise Linux splits `networkctl` into a separate `systemd-networkd` RPM
while rendering networking with NetworkManager, so the daemon ships stopped and
starting it would hand the interface carrying the session to a second network
manager.

The provisioning helper (`provision_systemd_networkd.py`) is not rendered here —
it is the standalone prerequisite and teardown program, not a per-fact
demonstration. It is run separately from the examples with a required inventory
file (`--inventory`, `-i`, help "inventory file", no default) and a boolean
desired state (`--present`, `-p`): `--present True` (also `-p=True`) provisions
the supporting software, and `--present False` (also `-p=False`) uninstalls it
and restores the hosts. Because Ubuntu's `systemd` package already ships
`networkctl`, there is no supporting software to install or uninstall, so both
directions are explicit no-ops with a clear message and contact no host. The
scripts below assume `networkctl` is already present on their Ubuntu hosts and
do not provision it themselves; they only import utility functions such as
`inventory_parser()` and `SUPPORTED_FAMILIES` from the helper.

Every example reads the inventory file named by `--inventory` (for example
`--inventory inventory.json`), validates it up front with `validate_inventory`,
and applies the Ubuntu-only support from the helper: the read-only fact scripts
filter their host list with `is_supported(host) -> host.family in
SUPPORTED_FAMILIES`, while the operation scripts carry `when=runs_networkd`
(over `NETWORKD_FAMILIES = SUPPORTED_FAMILIES`). Non-Ubuntu hosts are printed as
skipped with a visible reason and never contacted. The fact scripts
`systemd_networkd_networkd_units.py`, `systemd_networkd_networkd_unit_file.py`,
`systemd_networkd_networkd_links.py` and `systemd_networkd_networkd_config.py`
gather one fact per host and print it — JSON for the three mapping facts, the
raw file text for the unit-file read.

Every operation example is self-restoring: it undoes the host changes it made in
a cleanup deploy (or, where the operation is a deliberately stateless runtime
action, states that it has no persistent change to undo), and supports `--check`
(`-c`) to stop after the dry-run plan without making any host change. Review
the plan before applying; the offline pytest suite never connects to these
hosts.

## Managing a unit file

`systemd_networkd.network_unit` writes one `.network`/`.netdev`/`.link` file under
`/etc/systemd/network`, comparing the whole text byte for byte. The example covers
two unit kinds: it requests `20-eth0-dhcp.network` twice to demonstrate
apply-phase idempotence — the write and its chained `networkctl reload` happen on
the first step, the second is a no-op — and installs `90-eth1.link`, a device
file systemd-udevd applies rather than networkd, so its write chains no reload.
The write follows the spool-and-install pattern — an unprivileged scp transfer
into a `/tmp` directory, then one elevated `sh -c` to install it (`sudo=True`) —
and `reload=False` stages a file without touching the running configuration.
After the apply phase, or a failure partway through it, a cleanup deploy removes
both `20-eth0-dhcp.network` and `90-eth1.link` again with `present=False`, so the
shared host is left as found (the `.link` removal chains no reload either);
`--check` stops after the plan and never runs that cleanup. Every request carries
`when=runs_networkd`, keeping it on supported Ubuntu hosts.

::: systemd_networkd_network_unit
    options:
      members: []

## Converging link state

`systemd_networkd.link_state` reconciles the kernel `IFF_UP` flag with `networkctl
up`/`down`, and refuses an interface `networkctl list` does not know. Taking down the
carrying interface drops the session, and the Ubuntu demo hosts carry only `lo` and the
netplan-managed `eth0`, so the example manufactures its own isolated target: before
either phase it probes for a dedicated dummy link (`rndummy0`) with the unprivileged
`ip link show dev` and, where absent, creates it with `ip link add rndummy0 type dummy`
through the elevated `Shell` action (`sudo=True`). The link must exist before the dry
plan, because the prepare phase reads `NetworkdLinks` and the operation raises for an
interface the daemon has not seen. The deploy exercises both directions: two `up=True`
requests (idempotence, since the freshly created dummy starts down) followed by an
`up=False` request that takes it down. A cleanup step in a `finally`, after an
unprivileged existence probe, removes the dummy again with `ip link del` (a no-op when
it is already absent); the `rndummy0` name is reserved for this demo, so a leftover
from an interrupted run is reused and removed too, and a cleanup failure never masks
the apply error. `--check` is
read-only: it probes for the dummy and reports the hosts where the setup is absent
instead of creating or deleting anything, or prints the dry plan when the link exists.
Every deploy request needs root (`sudo=True`) and carries `when=runs_networkd`. On
systemd 249 (Ubuntu 22.04) `networkctl list --json=short` omits `Flags`/`FlagsString`,
so `NetworkdLinks` reads the same `IFF_UP` bit from `/sys/class/net/<name>/flags`
markers appended in the same round-trip; all three Ubuntu releases therefore report
`up` consistently and exercise both commands.

::: systemd_networkd_link_state
    options:
      members: []

## Reconfiguring live links

`systemd_networkd.reconfigure_links` runs one `networkctl reconfigure` for a tuple of
interfaces, or `networkctl renew` with `renew=True`. It is deliberately stateless, so
the example shows two different actions rather than a repeated request. Both names are
derived from the same read: the fallback for `reconfigure` is a bridge or container port
that networkd lists but does not configure, while `renew` needs the opposite — the one
link with a `.network` file, which is the only kind of interface `networkctl renew`
accepts. Both actions reconfigure a live interface, so the renew request names the
managed link carrying the session and the reconfigure targets are chosen to avoid it;
review the plan first. Because the actions apply the running daemon's existing
configuration and write no persistent state, the example has no persistent change to
undo and no cleanup pass; `--check` stops after the dry plan. Requests need root
(`sudo=True`) and carry `when=(runs_networkd, ...)`.

::: systemd_networkd_reconfigure_links
    options:
      members: []

## Staging units, then reloading once

`systemd_networkd.reload` re-reads the unit files and reconfigures matching links. The
example writes two units with `reload=False`, ensures the daemon is enabled and running
with `systemd.service`, then reloads a single time — the shape that avoids applying a
half-written configuration. Both of those last steps need a networkd that owns the
links, so the requests carry `when=runs_networkd` over the Ubuntu-only support. `main`
snapshots each guarded host's `SystemdServiceState` and `SystemdServiceEnabled` before
either phase; after the apply phase (or a failure partway through it), a cleanup deploy
removes both staged units again (`present=False, reload=False`), reloads once, and
puts the daemon back to its original running/enabled state whenever the deploy changed
it. `--check` stops after the dry plan and never runs that cleanup. Reloading
reconfigures every matching link, including the one carrying the session, so review the
plan and prefer an out-of-band console for the first run.

::: systemd_networkd_reload
    options:
      members: []
