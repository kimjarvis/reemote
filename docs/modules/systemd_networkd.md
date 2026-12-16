# systemd_networkd module

The `systemd_networkd` module manages systemd-networkd's unit files under
`/etc/systemd/network`, reconciles `networkctl` link state, and reads the manager's
effective configuration. It does not install the daemon or manage its service unit;
compose package-manager and [`systemd`](systemd.md) operations for those tasks first.

## Facts

::: reemote.modules.systemd_networkd.systemd_networkd
    options:
      show_root_heading: false
      members:
        - NetworkdUnits
        - NetworkdUnitInfo
        - NetworkdUnitFile
        - NetworkdLinks
        - NetworkdLinkInfo
        - NetworkdConfig

## Operations

::: reemote.modules.systemd_networkd.systemd_networkd
    options:
      show_root_heading: false
      members:
        - network_unit
        - link_state
        - reconfigure_links
        - reload

<!---

`NetworkdUnits` inventories the admin-owned unit files with one shell that globs the
three groups in `systemd.network`'s order and prints a marker row per file with
`stat -c %a`, returning filename -> `NetworkdUnitInfo` (`kind`, `path`, `mode`). It
reads only `/etc/systemd/network`: vendor units under `/usr/lib/systemd/network` and
the volatile `/run/systemd/network` copies a generator such as netplan writes are out
of scope, which is why a stock Ubuntu host reads `{}` here even though its links are
configured. `NetworkdUnitFile` is the companion whole-file read — one path in, raw
text or `None` out, with the trailing newline intact. Because no line splitting
happens on that path, it is what `network_unit` compares its desired content against
byte for byte; the listing walk cannot serve that purpose, since a multi-file `cat`
loses each file's final newline. `NetworkdLinks` runs `networkctl list --json=short`, appends each interface's
`/sys/class/net/<name>/flags` in the same round-trip (the fallback for a release
such as systemd 249 that omits `Flags`/`FlagsString`), and returns
`NetworkdLinkInfo` per interface: the daemon's `administrative_state`, the
carrier-level `operational_state`, the kernel `up` flag, `mac`, every `addresses`
entry in CIDR form and the matched `network_file`. systemd encodes hardware and
protocol addresses as octet arrays, so the fact renders them with the standard library.
`NetworkdConfig` merges `/etc/systemd/networkd.conf` with the sorted
`/etc/systemd/networkd.conf.d/*.conf` drop-ins into one flat `Section.Key` mapping —
the effective settings, not a per-file breakdown. Ubuntu's stock file comments out
every row, so an unconfigured host reads `{}`.

Every fact here is a plain class rather than a base-class subclass, and none declares
a required command: a host without `networkctl` exits 127, which the transport turns
into `CommandNotFoundError`. Reads need no elevation (both directories are
world-readable and the walks only run `test`, `stat`, `cat` and `printf`).

`network_unit` manages exactly one file, named by `filename` — `name` is a reserved
`op` meta-parameter. The suffix selects the unit kind and must be `.network`,
`.netdev` or `.link`; a directory component is rejected, so the write always lands in
the managed directory. `content` is the whole file text, and `present=False` removes
the file. The write follows the spool-and-install pattern: an unprivileged scp
transfer spools the text into a dest-derived `/tmp` directory, then one elevated
`sh -c` creates the directory, installs the file, `chmod 0644`s it and clears the
spool. When the file actually changed and the kind is `.network` or `.netdev`, the
operation chains `networkctl reload`; a `.link` write never does, because
systemd-udevd applies those, and an unchanged file never does either. `reload=False`
stages a file without touching the running configuration, so a deploy can write
several units and reload once.

`link_state` reconciles the kernel `IFF_UP` flag with `networkctl up`/`down` rather
than networkd's `AdministrativeState`, which describes what the daemon thinks it owns
— an unmanaged link can still be up, as every bridge is. Upstream, those two commands
are an `RTM_SETLINK` of that one flag, so the flag is both what changes and what is
worth comparing. An interface absent from `NetworkdLinks` raises `OperationError`
instead of assuming the requested state is already in place.
`reconfigure_links` names its interfaces as a tuple (`OperationRequest` values must be
hashable) and runs one `networkctl reconfigure`, or `networkctl renew` with
`renew=True`. Both it and `reload` are deliberately stateless, like `firewalld.reload`:
no fact records "these links already have this configuration", so every request yields
a command and reports a change. Convergence belongs to `network_unit`, whose chained
reload fires only on a real write. Note the upstream distinction between the three
actions: `reload` re-reads the unit files, `reconfigure` re-applies the units the
daemon already has to the named links without re-reading them, and a `.link` file is
applied by neither.

The proposal's `reload` also chained `systemctl daemon-reload` and carried a `force`
flag; neither survived. `daemon-reload` refreshes systemd's *service* unit files, and a
`.network` file is not one, so chaining it would touch the manager for no effect —
compose `systemd.dropin` (which chains it itself) or `systemd.service` with
`daemon_reload=True` when a `systemd-networkd.service` override changed. Forcing is the
only mode of a stateless reload, so `force` has nothing to opt out of. The proposed
`service` wrapper is likewise absent: `systemd.service` already reconciles
`enabled`/`running` for any unit, including `systemd-networkd.service` and
`systemd-networkd-wait-online.service`, and wrapping it would only hide that.

Writing and reloading all need root: flag the request `sudo=True` (the transfer stays
unprivileged regardless, since scp rides the connection as the login user).

**Changing the address or default route of the interface carrying the session drops
the connection.** Stage unit files with `reload=False` and reload once over an
out-of-band console, review the `dry=True` plan first, and keep `link_state(up=False)`
and `reconfigure_links` off the management interface.

## Examples

The scripts under
[`examples/modules/systemd_networkd/`](../examples/modules/systemd_networkd.md) cover
all four facts and all four operations and are supported on the host OS family
`Ubuntu` only (`SUPPORTED_FAMILIES = ("Ubuntu",)` in the standalone provisioning
helper). `networkctl` ships in Ubuntu's `systemd` package, so
`provision_systemd_networkd.py --inventory inventory.json --present True` is an
explicit no-op that contacts no host; the examples assume the software is present,
read the inventory file named by `--inventory` (for example `inventory.json`,
validated with `validate_inventory`), undo their own changes and stop after the dry
plan with `--check`. Non-Ubuntu hosts are skipped with a visible reason. The
`network_unit` example writes and removes both a `.network` and a `.link` file (the
latter never chaining a reload), and the `link_state` example creates a temporary
dummy link to exercise both `up=True` and `up=False` before removing it. They
connect for real and are never run by the offline pytest suite.

-->
