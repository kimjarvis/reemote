# Module examples: systemd_networkd

Scripts under `examples/modules/systemd_networkd/` demonstrate the four facts and
four operations of the
[`systemd_networkd`](../../modules/systemd_networkd.md) module. They read and
validate `inventory.json`, connect for real, and guard the hosts they act on: the
read-only scripts filter out the OpenRC `alpine` host with an `is_systemd`
predicate, while the four that change links or write unit files carry
`when=runs_networkd`. Review the inventory and the dry-run plan before applying;
the offline pytest suite never connects to these hosts.

The two guards differ because `networkctl` is packaged differently across the
fleet. On Enterprise Linux the client is a separate `systemd-networkd` RPM rather
than part of `systemd`, and an EL9 host's own repositories do not carry it, so
`systemd_networkd_networkd_links.py` awaits the
sibling `provision_systemd_networkd.py` helper — two ordered idempotent
`dnf.packages` requests, RedHat only: an `epel-release` lead, then the client —
before it gathers. The read then completes instead of
erroring, and prints an empty table: `networkctl` declines to emit JSON while
its daemon is stopped, and those images keep NetworkManager as the renderer, so
networkd owns no links. That helper deliberately never enables or starts the
daemon: starting `systemd-networkd.service` beside NetworkManager would hand the
same interfaces to a second network manager, over the interface carrying the
session, so `runs_networkd` keeps the four mutating examples off them instead.

The read-only scripts `systemd_networkd_networkd_units.py`,
`systemd_networkd_networkd_unit_file.py`, `systemd_networkd_networkd_links.py` and
`systemd_networkd_networkd_config.py` gather one fact per host and print it — JSON for
the three mapping facts, the raw file text for the unit-file read.

## Managing a unit file

`systemd_networkd.network_unit` writes one `.network`/`.netdev`/`.link` file under
`/etc/systemd/network`, comparing the whole text byte for byte. The example requests
the same unit twice to demonstrate apply-phase idempotence: the write and its chained
`networkctl reload` happen on the first step, the second is a no-op.

::: systemd_networkd_network_unit
    options:
      members: []

## Converging link state

`systemd_networkd.link_state` reconciles the kernel `IFF_UP` flag with `networkctl
up`/`down`, and refuses an interface `networkctl list` does not know. Taking down the
carrying interface drops the session, so the example targets a spare NIC — and derives
the name rather than assuming one: `eth1` where the daemon knows it, otherwise the
first link with no `.network` file, with a second `when` guard so a host that has
nothing spare plans nothing.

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
accepts.

::: systemd_networkd_reconfigure_links
    options:
      members: []

## Staging units, then reloading once

`systemd_networkd.reload` re-reads the unit files and reconfigures matching links. The
example writes two units with `reload=False`, ensures the daemon is enabled and running
with `systemd.service`, then reloads a single time — the shape that avoids applying a
half-written configuration. Both of those last steps need a networkd that owns the
links, which is why the script's fleet is `NETWORKD_FAMILIES`.

::: systemd_networkd_reload
    options:
      members: []
