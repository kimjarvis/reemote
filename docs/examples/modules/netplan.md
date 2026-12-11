# Module examples: netplan

Scripts under `examples/modules/netplan/` — one per fact or operation of the
[`netplan`](../../modules/netplan.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

Every script guards on `is_netplan_host` — the `Ubuntu` and `RedHat` families only
— and awaits the sibling `provision_netplan.py` helper before its own work. netplan
is Ubuntu's own network configuration generator and Enterprise Linux carries it as an
EPEL RPM, so the helper installs the `netplan.io` deb on Ubuntu (idempotent, since the
host already ships it) and leads with `epel-release` before the `netplan` RPM on the
RedHat hosts; `Alpine` is excluded on capability, not convenience — the `apk` indexes
answer `No matching packages found` for `netplan`, and the vendor ships no Alpine build
— so an Alpine host has nothing to report, is skipped by the guard with a visible
reason, and is never contacted by the provisioner. The directory's `deprovision_netplan.py`
takes the RedHat `netplan` RPM back off (the Ubuntu deb is base-image-owned and kept)
and, before that removal, probes name service on every netplan host with
`getent hosts pypi.org`: a host that no longer resolves — `netplan try` re-takes the
lease on the interface carrying its own SSH session, and on some hosts the re-take
never hands the DNS scope back to `resolved` — gets one `networkctl reload` (only
where `systemd-networkd` runs) and a re-probe, with any host still nameless reported
as a warning rather than raised. That self-check is what keeps an apply-induced
resolver fault inside this directory instead of leaking it to the ones that run next.
The three config-reading facts elevate *themselves* — a `0600` root-owned
file is invisible to the login user, so the fact probes `sudo -n` and falls back
to the inventory-selected escalation tool — which is why the gather examples pass
no `sudo` argument, while the operation requests are flagged `sudo=True` for
their install, remove and apply steps. The spool transfer itself stays
unprivileged regardless. The two helper scripts are described here but rendered
neither below nor on any docs page, because they are provisioning steps rather than
per-fact or per-operation examples.

The netplan facts are read-only and self-explanatory, so each of the four gathers
is rendered below rather than only summarized: `netplan_netplan_config.py` reads
the merged document twice, once whole and once at the dotted key path
`network.version`; `netplan_netplan_renderer.py` reads the single scalar worth
knowing before touching a host; `netplan_netplan_files.py` lists the drop-ins in
merge order, in `/etc/netplan` and in `/run/netplan`; and
`netplan_netplan_file.py` picks the highest-numbered file per host and reads its
raw text — the read that makes `netplan.config` idempotent against a file the
login user cannot open.

## Writing a netplan drop-in

The config operation: `netplan_config.py` stages
`/etc/netplan/99-reemote-example.yaml` from a module-level `CONTENT` string (the
complete desired text, since `content` is `str`, not a dict), yields the *same*
request twice to show idempotence across the two phases, and removes the file
again so the shared hosts keep the configuration they had. Both writes pass
`validate=False`: the default `netplan generate` would render the drop-in into
`/run`, which a later removal does not undo.

::: netplan_config
    options:
      members: []

## Removing a netplan drop-in

The absent operation: `netplan_absent.py` stages a throwaway drop-in, deletes it
and asks for the deletion again, so the change and the no-op both appear in the
log. The gate is the same `NetplanFile` read `config` writes against, so a `0600`
file the login user cannot open is still seen — and removed.

::: netplan_absent
    options:
      members: []

## Applying the configuration

The apply operation: `netplan_apply.py` first gathers
[`NetplanRenderer`][reemote.modules.netplan.netplan.NetplanRenderer] (a `networkd`
box and a `NetworkManager` box behave very differently once a configuration is
applied), then yields one [`netplan.apply`][reemote.modules.netplan.netplan.apply]
request. The operation is deliberately stateless — it always reports a change —
and the example asks for the rollback window (`use_try=True`), so netplan reverts
the configuration unless the change is confirmed within `timeout` seconds.
**Applying network changes over SSH can sever the session carrying the deploy**:
this script is compile-checked and exercised offline rather than run against the
shared hosts, and needs a throwaway machine with console access to execute for
real.

::: netplan_apply
    options:
      members: []

## Reading the merged configuration

The config fact: `netplan_netplan_config.py` gathers
[`NetplanConfig`][reemote.modules.netplan.netplan.NetplanConfig] whole and once at
a dotted key path. The answer is the merged YAML text `netplan get` prints —
upstream has no `--json` — or `None` for a host with no readable configuration.

::: netplan_netplan_config
    options:
      members: []

## Reading the active renderer

The renderer fact: `netplan_netplan_renderer.py` gathers
[`NetplanRenderer`][reemote.modules.netplan.netplan.NetplanRenderer], which
reduces netplan's own rendering of `network.renderer` (bare, list-dashed or
quoted) to the one string a deploy needs before it applies anything.

::: netplan_netplan_renderer
    options:
      members: []

## Listing the configuration files

The files fact: `netplan_netplan_files.py` gathers
[`NetplanFiles`][reemote.modules.netplan.netplan.NetplanFiles] for `/etc/netplan`
and for `/run/netplan`. The sorted list is also the merge order, which is why a
managed drop-in is conventionally numbered above the vendor's.

::: netplan_netplan_files
    options:
      members: []

## Reading one file's raw text

The file fact: `netplan_netplan_file.py` gathers
[`NetplanFile`][reemote.modules.netplan.netplan.NetplanFile] for the last-listed
drop-in on each host. Its marker-then-`cat` shape distinguishes a missing file, an
empty file and a file only root can open, and re-reads the last case elevated —
the read that lets `netplan.config` compare its desired text against a `0600`
file it cannot otherwise see.

::: netplan_netplan_file
    options:
      members: []
