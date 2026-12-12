# qm module

The `qm` module manages Proxmox VE virtual machines through the node's own
command-line tools: `qm` (from the `qemu-server` package) for guests and `pvesh`
for the cluster REST API. It reconciles a guest's existence, its clone from a
template, its power state, its configuration keys, one of its drives, its
snapshots, the snapshot position it occupies and its conversion into a template,
it regenerates a guest's cloud-init seed, and it lists what the node holds.

The module runs **on the Proxmox node itself** — it does not install Proxmox,
does not manage storage, SDN or pools, and does not speak HTTPS to the API
endpoint (`ProxmoxAPI`-style token auth is a connector, not a namespace module).
`qm` and `pvesh` both reach the local PGD socket as the invoking user, so a
non-root login needs `sudo=True` (or the inventory's `su`/`doas` equivalent) on
every fact read and operation here.

::: reemote.modules.qm.qm
    options:
      show_root_heading: false
      members:
        - QemuVm
        - QemuVms
        - QemuVmStatus
        - QemuVmConfig
        - QemuVmSnapshots
        - QemuNextVmId
        - QemuCommand
        - vm
        - clone
        - state
        - config
        - disk
        - snapshot
        - rollback
        - template
        - cloudinit



<!---

## Facts

`QemuVms` is the node inventory — one `QemuVm` record per VMID, read from the
six padded columns of `qm list` (`%10s %-20s %-10s %-10s %12s %-10s`). The row is
matched from both ends rather than split, because `NAME` is padded to twenty
columns and Proxmox's own default name for an unnamed guest, `VM <vmid>`,
carries an interior space. `mem_mib` and `bootdisk_gib` are the columns verbatim
(a stopped guest reports `0` memory and `0` for the PID, which the fact normalizes
to `None`), and an empty table is `{}` — `qm list` exits before printing the
header when the node holds no guest.

`QemuVmStatus` reads the single `status: <qmpstatus>` line of `qm status <vmid>`,
which is the runtime truth the power reconciliation needs and is a finer
vocabulary than the inventory column (`prelaunch`, `migrating`, `paused` and
`stoprequest` all still mean "has a QEMU process"). `QemuVmConfig` reads
`qm config <vmid>` into the property strings exactly as printed — sorted keys, no
`digest`, and `description` percent-encoded — so a caller can compare the value
the node renders. Absence is `None` for both, which is how the operations tell
"no such guest" from "guest with nothing set". `QemuVmSnapshots` parses the
`print_snapshot_tree` rows of `qm listsnapshot <vmid>` in tree order, dropping the
pseudo `current` leaf. `QemuNextVmId` asks `pvesh get /cluster/nextid`, which is
the only cluster-wide allocation `qm` cannot answer locally.

## Operations

`qm.vm` creates an absent guest with `qm create` and destroys it with
`qm destroy --purge`, stopping a running guest first because `qm destroy` refuses
one. It never starts a guest: power state belongs to `qm.state`. An existing
guest is reconciled key by key against `QemuVmConfig`, so an option spelled
differently than the node renders it re-applies on every run — which is why drive
sizing is `qm.disk`'s job. `qm.clone` issues one `qm clone` only when the target
VMID is unclaimed, resolving the source by VMID or unique name, and refuses a
duplicate `--name` and a self-clone up front.

`qm.state` maps the reported status to `start`, `resume`, `shutdown`, `stop` or
`reboot`: a `suspended` guest is resumed (`qm start` refuses one with saved RAM)
and only a plain `running` guest is asked to shut down, since `qm shutdown` drives
the guest agent or the QMP `system_powerdown` event and cannot reach a paused or
migrating one; `force=True` picks `qm stop`. `qm.config` folds the drifted keys and
the deleted ones into a single `qm set <vmid> --key value --delete key,...`.
`qm.disk` attaches a volume with `qm set`, grows a drive by the *difference*
between the requested absolute total and the stored `size=` (`qm disk resize
<vmid> <drive> +16G`), and unlinks with `qm disk unlink --idlist`; shrinking
raises, because `qm resize` cannot express it. `qm.snapshot` and `qm.rollback`
converge on `QemuVmSnapshots` and on the read-only `parent` key `qm config`
prints, so a repeat rollback is a no-op instead of a second teardown.

`qm.template` converts a stopped guest with `qm template`, the API endpoint that
also turns the guest's volumes into base images — the step that lets a linked
clone share them and the one `qm set --template 1` skips. It converges on the
`template` key `qm config` prints and refuses a running guest, whose power state
is `qm.state`'s job. `qm.cloudinit` issues `qm cloudinit update`, which rewrites
the attached seed from the guest's current configuration. That one is a
*request* rather than a reconciliation, deliberately: Proxmox records the values
the seed was generated from in a `[special:cloudinit]` section of the guest's
config file, and `qm config` does not print that section, so no fact can say
whether the seed is stale. A create-only argument such as `pool=reemote` is
honoured by `qm.vm` on creation and ignored by its reconcile, because no
configuration key records pool membership and `qm set` does not accept it.

## Reads, previews and the two-phase run

`run()` materializes the whole deploy against the facts as they were *before* it
runs, so a request that manages a guest created earlier in the same deploy cannot
see it. A create-then-configure flow therefore spans two runs — each of which
re-reads the facts the previous one changed. Only a `dry=True` preview trades the
`ValueError` for a plan line naming the input it could not see (issue #73), so a
single preview can still show the entire intent.

## Deliberate deviations from the proposal

The proposal's `name` argument is `vm_name` on `qm.clone` because reemote
reserves `name` for the operation request label. VMIDs are `int` (validated
against `pve-vmid`, `100..999999999`) rather than names, matching the tool's own
identity for a guest. Per-property keywords are a `key=value` tuple list so a
request stays hashable and the module need not track PVE's releases; mutable
defaults are tuples throughout. The proposal's `ensure_vm_present`/
`ensure_vm_state` pair becomes `qm.vm` plus `qm.state`, and its
`ensure_vm_from_template` becomes `qm.clone`. Live migration and backup
scheduling are not implemented: `qm migrate` moves a running guest between nodes
and `vzdump` is a separate tool, neither of which is a `qm` guest property
reconciliation.

--->
