# Module examples: systemd_networkd

Scripts under `examples/modules/systemd_networkd/` demonstrate the four facts and
four operations of the
[`systemd_networkd`](../../modules/systemd_networkd.md) module. They read and
validate `inventory.json`, connect for real, and skip the OpenRC `alpine` host with a
`when=is_systemd` guard (or an equivalent host-list filter). Review the inventory and
the dry-run plan before applying; the offline pytest suite never connects to these
hosts.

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
carrying interface drops the session, so the example targets a spare NIC.

::: systemd_networkd_link_state
    options:
      members: []

## Reconfiguring live links

`systemd_networkd.reconfigure_links` runs one `networkctl reconfigure` for a tuple of
interfaces, or `networkctl renew` with `renew=True`. It is deliberately stateless, so
the example shows two different actions rather than a repeated request.

::: systemd_networkd_reconfigure_links
    options:
      members: []

## Staging units, then reloading once

`systemd_networkd.reload` re-reads the unit files and reconfigures matching links. The
example writes two units with `reload=False`, ensures the daemon is enabled and running
with `systemd.service`, then reloads a single time — the shape that avoids applying a
half-written configuration.

::: systemd_networkd_reload
    options:
      members: []
