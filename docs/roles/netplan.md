# netplan — network configuration role

Writes, validates and applies netplan YAML, with the upstream role's
connectivity-recovery block: back up the cloud-init file, roll back to it when
an apply fails, clean up when one succeeds.

Adapted from Ansible role: [`mrlesmithjr/ansible-netplan`](https://github.com/mrlesmithjr/ansible-netplan)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | recovery (default): 6 fresh / 4 converged; no-recovery: 2 fresh / 1 converged |
| Outputs | none — the deploy returns `None`, including on the family guard's early return |
| Extra deps | **`reemote[templates]`** (pyyaml dumps the merged document through the `_render` seam) |
| Offline test | [`tests/roles/test_netplan.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_netplan.py) |

`netplan` installs and configures netplan on Ubuntu and RHEL-family hosts: the
`netplan.io` deb (or, on RedHat, `epel-release` and then the `netplan` RPM with
`update=True`, the `provision_netplan` ordering), the optional
NetworkManager package when the renderer asks for it,
`/etc/netplan/ansible-config.yaml` rendered from a typed mapping, the tunnel
`net.ipv4.ip_forward` sysctl, and the `netplan generate` → `netplan apply`
handler chain — wrapped by default in the recovery block's
backup/rollback/wait/cleanup.

This is the corpus's **recovery role**: it is where `block:`/`rescue:` meets the
barrier model. A *request* whose command fails raises `CommandError` out of
`run_waves` and the body cannot catch it, but an `act` barrier's non-zero exit
is data — so the recovery-mode handler chain is two `act(Shell)` barriers, the
rollback is the failure branch, and the config write drops its inline
validation to feed generate through the barrier instead. Without recovery there
is nothing to catch, and the role collapses to the plain apache idiom:
`netplan.config(validate=True)` + `checkpoint` + a gated `netplan.apply`
request.

```python
if hv.check_install:
    yield from install(hv, host.family)(host)          # wave 0
cloud_init = yield fact(FileExists, path=CLOUD_INIT_FILE)   # the backup gate
if cloud_init:
    yield op(files.copy, name=BACKUP_NAME, …)          # wave 1
yield from configure(hv, content, validate=not recovery)(host)
notified = host.name in changed_hosts(yield checkpoint("configure done"), …)
if notified and recovery:                              # wave 2+ …
    generate = yield act(Shell, command="netplan generate", sudo=True)
    ...
```

## 1. What it is, and where it came from

Status vocabulary: **covered** (a direct operation), **barrier** (a read the
body parks on), **recipe** (a documented shape change), **deviation** (a
deliberate porting choice).

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `apt: name={{ netplan_packages }}` | `apt.packages(packages=("netplan.io",), sudo=True)` | covered |
| `apt/dnf: name={{ netplan_networkmanager_pkt }}` (`when: renderer == NetworkManager`) | the family's package op, `("network-manager",)` / `("NetworkManager",)` | covered |
| RedHat install (via `provision_netplan`, not the role) | `dnf.packages(("epel-release",))` then `dnf.packages(("netplan",), update=True)` | deviation (D2) |
| `assert: netplan_configuration.keys() == ['network']` | `field_validator` on `NetplanVars.configuration` | deviation (D5) |
| `copy: content={{ netplan_configuration \| combine(...) \| to_nice_yaml }}` + `notify: netplan generate config` | `netplan.config(content=render_configuration(hv), validate=…)` named `Configure netplan` | recipe (D7) |
| `copy: backup: true` | dropped — recovery keeps its own explicit cloud-init backup | deviation (D6) |
| `ansible.posix.sysctl: net.ipv4.ip_forward=1` (`when: tunnels is defined`) | `sysctl.setting(key="net.ipv4.ip_forward", value=1, sudo=True)` | covered |
| `block:` … `rescue:` (backup → flush_handlers → failure restore) | `fact(FileExists)` gate, `act(Shell)` handler barriers, the `rollback` deploy as the failure branch | deviation (D2, D3) |
| handlers `netplan generate config` → `netplan apply` | `checkpoint("configure done")` → `changed_hosts` → two `act(Shell, sudo=True)` barriers (recovery) or inline generate + a gated `netplan.apply` request | deviation (D2) |
| handler `when: netplan_apply` | the apply barrier/request is gated on `NetplanVars.apply`; generate always runs | covered |
| `wait_for_connection: timeout=60` / `120`, `ignore_errors: true` | `act(WaitForConnection, timeout=…)`; an expiry raises `ConnectionTimeoutError` | deviation (D4) |
| `fail: msg="Network configuration failed. Rollback successful…"` | the body's `ValueError`, upstream's text | covered |
| `debug` report tasks, `register`/`until` retries | the wave tree; fail-fast | deviation (D6) |
| `include_tasks: existing.yml` (`remove_existing`/`backup_existing`) | inert variables, documented | deviation (D8) |
| `include_tasks: watchdog.yml` (`blacklist_e1000e`/`enable_nic_watchdog`, update-initramfs handler) | inert variables, documented | deviation (D8) |

No library gap blocks this migration: `netplan.config` is content- *and*
mode-idempotent and owns the `0600` write, `netplan.absent` the removal,
`files.copy` the backup/restore pair, and the `act` barrier runs the two
handler commands with their exit statuses as data. The first role to need
`act(WaitForConnection)` in a body; offline, its test monkeypatches
`SimulatedHost.connect`.

## 2. Install

```bash
pip install "reemote[templates]"     # or: uv add "reemote[templates]"
```

`pyyaml` is the only extra — the merged document is dumped through
`reemote/roles/_render.py`, imported *inside* `render_configuration`, so
`import reemote.roles` stays clean without it. SSH access with passwordless
sudo (or a `privilege` section): every request carries `sudo=True`, because
`/etc/netplan` is root-owned and reemote has no play-level `become`.

## 3. Variables

`NetplanVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry
bare names; the role name passed to `resolve_vars` binds the entry's `netplan`
role mapping. The upstream `assert` and the `netplan.config` `.yaml`
requirement are `field_validator`s, so a bad mapping or path fails at
`resolve_vars` time, before any host is contacted.
--->

::: reemote.roles.netplan
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - netplan

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `enabled` | `bool` | `true` | `netplan_enabled` |
| `check_install` | `bool` | `true` | `netplan_check_install` |
| `apply` | `bool` | `true` | `netplan_apply` |
| `enable_recovery` | `bool` | `true` | `netplan_enable_recovery` |
| `renderer` | `str \| None` | `null` — `"NetworkManager"` also installs the NM package | `netplan_renderer` |
| `config_file` | `str` | `/etc/netplan/ansible-config.yaml` — must end `.yaml` | `netplan_config_file` |
| `config_file_mode` | `str` | `0600` | `netplan_config_file_mode` |
| `packages` | `tuple[str, …] \| None` | `null` → per family: `(netplan.io,)` / `(netplan,)` | `netplan_packages` |
| `configuration` | `dict` | `{}` — non-empty requires a `network` root key; `{}` writes nothing | `netplan_configuration` |
| `remove_existing` | `bool` | `false` — **inert** (D8) | `netplan_remove_existing` |
| `backup_existing` | `bool` | `false` — **inert** (D8) | `netplan_backup_existing` |
| `blacklist_e1000e` | `bool` | `false` — **inert** (D8) | `netplan_blacklist_e1000e` |
| `enable_nic_watchdog` | `bool` | `false` — **inert** (D8) | `netplan_enable_nic_watchdog` |
| `pri_domain` | `str` | `example.org` — **inert** | `netplan_pri_domain` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`. Sequences
are `tuple`, never `list`: the model is frozen and hashable. `configuration` is
the one `dict` field — it is merged and dumped control-side and never reaches
`op()` as an argument (the rendered *string* does). The inert knobs are carried
so an existing inventory still binds; a test pins that they change no request.

### 3.1 The configuration mapping

`configuration` is the free-form netplan mapping upstream's
`netplan_configuration` was. It is deep-merged over the frozen default document
(`network.version: 2`, plus `network.renderer` when `renderer` is set) —
`combine(recursive=True)` semantics: mappings merge, scalars and lists replace —
and dumped with `to_nice_yaml`'s defaults. An empty mapping writes no file and
notifies nobody, exactly like the role's two `network is defined` gates.

## 5. Run it

The role is library code; `examples/roles/netplan.py` is the runnable artifact —
a standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json`, resolves the role's variables (defaults, the entry's
`netplan` mapping, then the call-site overrides), drives the deploy with
`run_waves` — a `dry=True` one-wave preview, then the real apply — and finishes
with a teardown pass that removes the managed drop-in, from a `finally`:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import NetplanVars, netplan

NETPLAN_OVERRIDES = {"configuration": {"network": {"version": 2}}}

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(NetplanVars, "netplan", inventory, overrides=NETPLAN_OVERRIDES)
    deploy = netplan(vars_set)
    report, _hosts = await run_waves(inventory, deploy, dry=True)   # one-wave preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/netplan.py
```

**This role writes and applies live network configuration.** The demo overrides
manage a document that names no interface — `network: {version: 2}` — so the
handler chain re-renders what the distro's own `50-cloud-init.yaml` already
provides and connectivity cannot change, while the whole recovery block
(backup, generate/apply barriers, wait, cleanup) still executes for real. Put a
complete configuration in the inventory's `netplan` mapping to actually manage
addressing — on a machine you can reach out-of-band. The `dry=True` pass plans
the install requests and parks on the `FileExists` barrier
(`barrier: FileExists → unknown until run`).

Convergence is host-dependent and mode-dependent. Re-apply the **no-recovery**
deploy against a converged host and it reports no change at all: the
content-idempotent `netplan.config` request no-ops, the checkpoint selects
nobody, and the apply request never runs. The **recovery** rerun is narrower —
the cloud-init backup and its cleanup are per-pass transients, changed on every
run exactly as upstream's `block` reported them, and the connectivity wait runs
unconditionally on success. No netplan command runs again on either rerun. The
offline suite pins both claims, both families, and the rollback branch.

> **Console access.** Upstream defaulted `netplan_enable_recovery` on for
> machines whose new configuration might not come back; so does this role. The
> recovery path is not a guarantee — it restores the *cloud-init snapshot*, not
> the state from before every past run — and if the host never returns, the
> 120-second rollback wait raises `ConnectionTimeoutError`. Out-of-band access
> is still the real safety net.

## 6. What it does

Recovery mode (the default). Each barrier closes its own wave, and a wave with
no records is not appended — so the wave count is host-dependent:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `install`: `apt.packages` on Ubuntu, `dnf.packages(epel-release)` + `dnf.packages(netplan, update=True)` on RedHat (skipped when `check_install` is false) — closed by the `fact(FileExists, path=50-cloud-init.yaml)` barrier | the gate both ends the install wave (the handler commands below can only run once netplan exists) and decides whether there is a backup to make |
| 1 | the backup `files.copy` (only when cloud-init exists), the `netplan.config` write (`validate=False` here — generate is the barrier below), the tunnel `sysctl.setting` — closed by `checkpoint("configure done")` | the checkpoint **is** the `flush_handlers`: it names the hosts whose `Configure netplan` request changed |
| 2 | `act(Shell, "netplan generate", sudo=True)` — only on a notified host | the first handler half; a non-zero exit is data (D2) |
| 3 | `act(Shell, "netplan apply", sudo=True)` — notified, generate ok, `apply` true | the second half; its exit is data too |
| 4 | `act(WaitForConnection, timeout=60)` | unconditional on a host that survived — the upstream post-block wait |
| 5 | `files.file(present=False)` on the backup | the cleanup, only when a backup was made |

A notified host whose generate or apply barrier exits non-zero yields waves
2–4 differently: the `rollback` deploy instead — restore the backup (when
there was one), `netplan.absent` the failed file, `act(Shell, "netplan apply")`,
`act(WaitForConnection, timeout=120)` — then the body raises `ValueError` with
the upstream `fail` task's text.

Without recovery the shape is the plain handler idiom: wave 0 holds install and
the `validate=True` config write (its inline generate runs after the packages,
in the same wave), the checkpoint closes it, and wave 1 is the gated
`netplan.apply` request.

Three ordering rules are load-bearing:

* **The fact gate follows the install requests.** Upstream ran its backup copy
  under `failed_when: false` before installing nothing; here the barrier both
  replaces that swallow and closes the wave, so a fresh host's handler commands
  only ever run against an installed netplan.
* **The checkpoint immediately follows the config write.** A barrier between
  configure's requests and its checkpoint would split the wave and silently
  drop the earlier notifications.
* **The generate/apply barriers are per-host data.** `netplan apply` can drop
  the SSH connection it runs on; that is what the wait after them is for, and
  why a *request*-shaped apply (the no-recovery mode) would have no rollback:
  its `CommandError` escapes `run_waves` uncatchably.

A host whose `host.family` is neither `"Ubuntu"` nor `"RedHat"` — or with
`enabled: false` — returns before its first `yield`, so it emits no requests,
no barriers and no report lines at all.

## 7. Transcript

From the offline suite, simulated Ubuntu with a seeded cloud-init file and the
dhcp4 configuration, recovery mode (the default):

```text
(root)
  wave 0
    ubuntu: Install netplan          [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get … install netplan.io
    barrier: FileExists → True
  wave 1
    ubuntu: Backup existing cloud-init netplan config [changed: will copy /etc/netplan/50-cloud-init.yaml to /etc/netplan/50-cloud-init.yaml.backup]
        $ sudo cp -r -f /etc/netplan/50-cloud-init.yaml /etc/netplan/50-cloud-init.yaml.backup
        $ sudo chmod 600 /etc/netplan/50-cloud-init.yaml.backup
    ubuntu: Configure netplan        [changed: netplan config /etc/netplan/ansible-config.yaml is absent, will install]
        $ scp <netplan conf> -> /tmp/reemote-netplan-…/config.yaml
        $ sudo sh -c 'mkdir -p /etc/netplan && cp … /etc/netplan/ansible-config.yaml && chmod 600 … && rm -rf …'
    barrier: configure done → 1 host notified
  wave 2
    barrier: Generating Netplan Configuration (handler) → {'exit_status': 0, 'stdout': '', 'stderr': ''}
  wave 3
    barrier: Applying Netplan Configuration (handler) → {'exit_status': 0, 'stdout': '', 'stderr': ''}
  wave 4
    barrier: Wait for SSH availability after netplan apply → None
  wave 5
    ubuntu: Clean up backup file after successful apply [changed: /etc/netplan/50-cloud-init.yaml.backup present, will remove]
        $ sudo rm -f /etc/netplan/50-cloud-init.yaml.backup
```

The rerun converges to four waves: the install no-ops, the backup still copies
(the transient), the config reports `no change: netplan config already up to
date`, and the checkpoint's notified set selects nobody — no generate, no
apply, just the unconditional wait and the cleanup. The no-recovery mode is two
waves fresh (the `sudo netplan generate` rides inside the config request's
command block, then `Applying Netplan Configuration (handler)` in wave 1) and
**one empty wave** converged: `changed_entries(second) == []`.

The rollback branch seeds `netplan apply` to exit non-zero: the failed config
is gone afterwards (`netplan.absent` ran), the cloud-init original is intact,
the backup is left on disk (the cleanup never ran), and `run_waves` raises
`ValueError: <host>: Network configuration failed. Rollback successful but
configuration needs review.`

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The family guard and `netplan_enabled` are the body's opening `if` | an off-target or disabled host emits no requests, no barriers and no log lines at all, not a wall of `[skipped: when guard …]` |
| D2 | `block`/`rescue` becomes **`act` barriers whose exit is data** | a request's `CommandError` escapes `run_waves` uncatchably, so recovery mode writes with `validate=False` and branches on the generate/apply barriers' `exit_status`; the rollback is the branch. No-recovery mode keeps the plain idiom (inline generate, gated apply request) because there is nothing to catch |
| D3 | `failed_when: false` tasks become gated requests | the backup runs only when `fact(FileExists)` says cloud-init exists — the same thing a swallowed "source missing" failure meant. A hard *request* failure still aborts before the handler wave; only command failures roll back, as upstream |
| D4 | `wait_for_connection`'s `ignore_errors: true` has no analogue | the wait is an `act(WaitForConnection)` barrier; expiry raises `ConnectionTimeoutError` naming the host — the "console access required" outcome as the driver's error instead of a swallowed task |
| D5 | The `assert` task is pydantic validation | a `configuration` without a `network` root key (same message) or a non-`.yaml` `config_file` fails at `resolve_vars`, before any host is contacted |
| D6 | `register`/`until` retries, the copy's `backup: true` and the `debug` tasks are dropped | fail-fast aborts instead of retrying a package loop; recovery keeps its own explicit cloud-init snapshot; the wave tree is the report |
| D7 | `combine(recursive=True) \| to_nice_yaml` is a pure helper | `deep_merge` + `yaml.safe_dump` with Ansible's `to_nice_yaml` defaults, through the `reemote[templates]` seam — reemote ships no template engine |
| D8 | The opt-in branches are **inert** | `remove_existing`/`backup_existing` (`tasks/existing.yml`) and `blacklist_e1000e`/`enable_nic_watchdog` (`tasks/watchdog.yml`, with its update-initramfs handler) bind and do nothing, by scope agreement; `pri_domain` only fed the role's commented-out example |

## 9. Scoped out

* **Non-target families.** Debian/`apt` outside Ubuntu, and SUSE, are not
  migrated; the role's `ansible_os_family` dispatch collapses to the two frozen
  package tables behind the family guard.
* **Interface-level safety.** The role reproduces upstream's recovery block and
  nothing more: it does not keep a console session open, and a configuration
  that drops connectivity permanently is the operator's problem — the same
  `wait_for_connection` deadline upstream gave it.
* **`tasks/existing.yml` and `tasks/watchdog.yml`.** See D8: the pre-18.04
  removal dance and the e1000e/NIC-watchdog tuning are carried as inert vars.
* **DHCP/RA runtime state.** reemote has no fact for lease state or daemon
  status beyond the netplan files themselves (`NetplanFile` reads any file
  back); the role never read those either.
* **Per-host privilege.** netplan needs root and the inventory says how a host
  elevates; there is no play-level `become` to reproduce.
--->
