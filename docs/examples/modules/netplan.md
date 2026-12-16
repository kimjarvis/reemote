# Module examples: netplan

Scripts under `examples/modules/netplan/` — one per fact or operation of the
[`netplan`](../../modules/netplan.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The module is supported on host OS families **Ubuntu only**: the provisioning
helper carries `SUPPORTED_FAMILIES = ("Ubuntu",)` and every script takes its
guard from it. netplan is Ubuntu's own network configuration generator; Reemote
previously ran it on RedHat through EPEL, but that support was dropped. Alpine
has no netplan package at all — the `apk` indexes answer `No matching packages
found` for `netplan`.

The provisioning helper (`provision_netplan.py`) is not rendered here — it is
the standalone prerequisite and teardown program, not a per-fact demonstration.
It is run separately from the examples with a required inventory file
(`--inventory`, `-i`, help "inventory file", no default) and a boolean desired
state (`--present`, `-p`): `--present True` (also `-p=True`) ensures the
supporting software, and `--present False` (also `-p=False`) requests its
teardown. `--present True` is an idempotent `apt.packages` request for the
`netplan.io` deb — already shipped by every stock Ubuntu host, so it plans no
change there and installs it on a minimal image that lacks it — while
`--present False` is an explicit no-op with a clear message because removing the
base-image package would strip distribution tooling rather than restore the
pre-sweep state (`REMOVE_BASE_PACKAGE = False`). The scripts below assume
netplan is already present on their Ubuntu hosts and do not provision it
themselves; they only import utility functions such as `inventory_parser()` and
`SUPPORTED_FAMILIES` from the helper.

Every example reads the inventory file named by `--inventory` (for example
`--inventory inventory.json`), validates it up front with `validate_inventory`,
and applies the Ubuntu-only support from the helper: the read-only fact scripts
filter their host list with `is_netplan_host(host) -> host.family in
SUPPORTED_FAMILIES`, while the operation scripts carry `when=is_netplan_host`.
Non-Ubuntu hosts are printed as skipped with a visible reason and never
contacted. The three config-reading facts elevate *themselves* — a `0600`
root-owned file is invisible to the login user, so the fact probes `sudo -n` and
falls back to the inventory-selected escalation tool — which is why the gather
examples pass no `sudo` argument, while the operation requests are flagged
`sudo=True` for their install, remove and apply steps. The spool transfer itself
stays unprivileged regardless.

Every operation example is self-restoring: it removes the drop-in it staged in a
`finally` cleanup deploy, and supports `--check` (`-c`) to stop after the dry-run
plan without making any host change. `netplan_apply.py`'s deliberately stateless
apply relies instead on the `netplan try` rollback window, plus a `finally`
resolver self-check that compares a pre-apply baseline against the post-apply
probe, repairs a host that lost name service during the apply with `netplan
generate && networkctl reload`, and exits non-zero if the regression persists; a
host already nameless before the apply is left untouched and only warned about.
Review the plan before applying; the offline pytest suite never connects to
these hosts.

The netplan facts are read-only and self-explanatory, so each of the four gathers
is rendered below rather than only summarized: `netplan_netplan_config.py` reads
the merged document whole, once at the dotted key path `network.version` and once
at `network.no-such-key` to show the `None` answer; `netplan_netplan_renderer.py`
reads the single scalar worth knowing before touching a host;
`netplan_netplan_files.py` lists the drop-ins in merge order in `/etc/netplan`
and probes a second directory (`/run/netplan`); and `netplan_netplan_file.py`
picks the highest-numbered file per host and reads its raw text, plus probes a
missing path to show the `None` answer.

## Writing a netplan drop-in

The config operation: `netplan_config.py` stages
`/etc/netplan/99-reemote-example.yaml` from a module-level `CONTENT` string (the
complete desired text, since `content` is `str`, not a dict), yields the *same*
request twice to show idempotence across the two phases, and removes the file
again in a `finally` cleanup deploy so the shared hosts keep the configuration
they had. Both writes pass `validate=False`: the default `netplan generate` would
render the drop-in into `/run`, which a later removal does not undo. `--check`
stops after the dry plan and never runs the cleanup.

::: netplan_config
    options:
      members: []

## Removing a netplan drop-in

The absent operation: `netplan_absent.py` stages a throwaway drop-in, deletes it
and asks for the deletion again, so the change and the no-op both appear in the
log, then removes the staged drop-in in a `finally` cleanup deploy. The gate is
the same `NetplanFile` read `config` writes against, so a `0600` file the login
user cannot open is still seen — and removed. `--check` stops after the dry plan.

::: netplan_absent
    options:
      members: []

## Applying the configuration

The apply operation: `netplan_apply.py` first gathers
[`NetplanRenderer`][reemote.modules.netplan.netplan.NetplanRenderer] (a `networkd`
box and a `NetworkManager` box behave very differently once a configuration is
applied), then yields one [`netplan.apply`][reemote.modules.netplan.netplan.apply]
request. The operation is deliberately stateless — it always reports a change and
leaves no persistent change to undo — and the example asks for the rollback window
(`use_try=True`), so netplan reverts the configuration unless the change is
confirmed within `timeout` seconds. After the apply (or a failure partway through
it), a `finally` resolver self-check probes `getent hosts pypi.org` on each Ubuntu
host against the pre-apply baseline. A host that regressed gets one `netplan
generate && networkctl reload` (only where `systemd-networkd` runs) before a
re-probe — repairing the known `netplan try` revert fault that can leave the
generated `.network` file owned `root:root` instead of `root:systemd-network`, so
networkd cannot re-read it and the resolver loses its DNS scope. A host still
nameless after that repair exits the script non-zero when the apply itself
succeeded; a host that was already nameless before the apply is left untouched
and only warned about. **Applying network changes over SSH can sever
the session carrying the deploy**: review the plan first and prefer a throwaway
machine with console access for the first real run. `--check` stops after the dry
plan and never runs the self-check.

::: netplan_apply
    options:
      members: []

## Reading the merged configuration

The config fact: `netplan_netplan_config.py` gathers
[`NetplanConfig`][reemote.modules.netplan.netplan.NetplanConfig] whole and at the
dotted key paths `network.version` and `network.no-such-key`. The answer is the
merged YAML text `netplan get` prints — upstream has no `--json` — or `None` for a
host with no readable configuration or an unset key path.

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
and for `/run/netplan` (netplan's root-owned runtime directory, which is
unreadable to the login user and so answers `[]`; rendered backend units live
under `/run/systemd/network` or `/run/NetworkManager`). The sorted list is also
the merge order, which is why a managed drop-in is conventionally numbered
above the vendor's.

::: netplan_netplan_files
    options:
      members: []

## Reading one file's raw text

The file fact: `netplan_netplan_file.py` gathers
[`NetplanFile`][reemote.modules.netplan.netplan.NetplanFile] for the last-listed
drop-in on each host, and probes a missing path to show the `None` answer. Its
marker-then-`cat` shape distinguishes a missing file, an empty file and a file
only root can open, and re-reads the last case elevated — the read that lets
`netplan.config` compare its desired text against a `0600` file it cannot
otherwise see.

::: netplan_netplan_file
    options:
      members: []
