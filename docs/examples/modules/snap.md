# Module examples: snap

Scripts under `examples/modules/snap/` — one per fact or operation of the
[`snap`](../../modules/snap.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The read-only fact-gathering examples (`snap_snap_package.py` reading
`SnapPackage` for one package, `snap_snap_packages.py` reading `SnapPackages`
for the whole installed name list, and `snap_snap_options.py` reading per-snap
and `system` configuration, all guarded to the `Ubuntu` and `RedHat` families)
are not rendered here — they read single facts,
and the facts themselves are documented on the
[`snap` module page](../../modules/snap.md).

The provisioning helper (`provision_snap.py`) is not rendered here either — it is
the shared prerequisite step the scripts below await, not a per-fact or
per-operation demonstration: the module deliberately drops the baseline's
`requires_command` gating, so a bare `snap` fact read answers `None`/`[]` rather
than raising. The helper dispatches per family from the inventory's `family`
key, and carries only a `RedHat` entry — Ubuntu ships snapd in its base image,
so there is nothing to install there — which installs the EPEL `snapd` RPM
through `dnf.packages` and then fans one elevated `Shell` action across the
RedHat hosts that enables `snapd.service` and `snapd.socket` and creates the
`/snap` symlink Enterprise Linux leaves out. Hosts in the `Alpine` family are
neither contacted nor provisioned.

## Installing snap packages

The package operation: `snap.package` mirrors the baseline's `snap.package`,
installing, removing or re-channeling snaps by name. It reads the
[`SnapPackage`][reemote.modules.snap.snap.SnapPackage] fact once per
requested name, so `None` reads as not installed (`present=True` installs it,
`present=False` on an absent name is a no-op), while an installed snap tracked
on a different `channel` yields a `snap refresh --channel=` switch — snap has
no separate `switch` verb. An installed snap already on the requested channel
is a no-op, so re-running converges. `channel` defaults to `latest/stable` and
`classic=True` adds snap's `--classic` confinement flag to installs only.
the baseline's `requires_command` gating on `snap` is deliberately dropped, matching
the fact. Because installing a snap writes system state, the requests ride
under `sudo`, and the script yields the same install request twice — the second
is a guaranteed no-op in the apply phase, because the first install is visible
to it through the fresh per-step fact cache (in the prepare phase, where nothing
is sent, both plan as changes). Every request carries
`when=is_ubuntu_or_redhat`, because those are the two families the snap client
is available on — Ubuntu ships it and `provision_snap.py` installs it on the
RedHat hosts — so on the shared inventory's Alpine host the step renders
`[skipped: when guard is_ubuntu_or_redhat]` and neither its commands nor the fact
behind them run. As the operation mutates shared system state on the demo hosts,
this example ships verified (compile-checked and exercised end to end against
`SimulatedHost` in the pytest suite), not by being run against that shared
inventory.

## Configuring snap options

`snap.options` reads [`SnapOptions`][reemote.modules.snap.snap.SnapOptions] for
each requested namespace and emits `snap set -s` only when a value is missing or
different. String storage keeps JSON-looking values such as `true`, `false`,
and `null` unchanged. Bare `key=value` entries apply to every requested snap;
`snap:key=value` scopes an entry to one snap. The virtual `system` namespace
configures snapd itself, including its proxy settings. Configuration writes are
elevated; fact reads use `snap get -d` and retry snapd's access-denied response
with the host-selected escalation tool, so an already-configured host converges.

The script yields a snap configuration request and a system proxy request, then
repeats both. The second request in each pair is a no-op during apply because
the first write is visible through the next step's fresh fact cache. The two are
guarded differently: `system` is snapd's own namespace and needs no snap
installed, so only `is_ubuntu_or_redhat` applies, while the `lxd` request also
carries `has_lxd` — `snap set -s lxd …` on a host that has snapd but no lxd snap
answers `error: snap "lxd" not found`. `has_lxd` reads a `SnapPackage` presence
snapshot that `main()` gathers after provisioning, so configuring a snap the host
never installed is skipped exactly as removing one there is a no-op. On the demo
fleet no host currently ships the lxd snap, so that half renders
`[skipped: when guard has_lxd]` and the system half acts. Like the package
example, the script is offline-tested as well as swept.

A third request clears the proxy again, with empty values — snapd's own unset form,
rendered `snap set -s system 'proxy.http=' 'proxy.https='`. That reversal is not
cosmetic: `system` is snapd-wide, so a placeholder proxy left in place makes every
later store transaction on the host fail with `proxyconnect tcp: … no such host` —
including the directory's own next row and the `uv` and `ruff` provisioners, which
install a snap. The placeholder is therefore an RFC 2606 reserved name
(`snap-proxy.invalid`) rather than one that could be mistaken for a live proxy. The
boundary teardown `deprovision_snap.py` clears the same two keys, on both families and
ahead of the RedHat package removal: on Enterprise Linux the setting would otherwise
disappear only by accident, with the package, while on Ubuntu the base-image rule keeps
snapd installed and nothing else would reverse it. That step is gated on a
`SnapOptions('system')` snapshot, so a host with no proxy set receives no request and a
second, already-clean run of the teardown converges without writing.

::: snap_options
    options:
      members: []

::: snap_package
    options:
      members: []
