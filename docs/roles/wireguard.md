# wireguard — WireGuard VPN interface role

Installs and configures a `wg-quick` WireGuard interface with typed peer variables.

Adapted from Ansible role: [`githubixx.wireguard`](https://github.com/githubixx/ansible-role-wireguard)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | 4 fresh / 3 converged (Ubuntu); RedHat 4 fresh / 4 converged — the dnf metadata refresh is stateless |
| Outputs | `WireguardOutputs(interface, public_key)` — read by a composing role |
| Extra deps | none (`reemote[templates]` is not needed; the config renders in plain Python) |
| Offline test | [`tests/roles/test_wireguard.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_wireguard.py) |

`wireguard` brings up one `wg-quick` interface per host: the family's package
install (apt `wireguard` plus the obsolete `wireguard-dkms` removal, or dnf
`wireguard-tools`) and the optional `wireguard` kernel module, the interface
keypair generated **on the target**, the root-owned `/etc/wireguard/<iface>.conf`
rendered from typed peer data through the module's secret-free spool-and-insert
path, the `wg-quick@<iface>` unit's running/enabled state, and the role's single
`reconfigure wireguard` handler with its two arms — `wg syncconf` where the tool
supports it, a full interface restart where it does not.

The migration rides the already-shipped
[`wireguard` module](../modules/wireguard.md): `ensure_keypair`,
`configure_interface`, `sync_peers` and `manage_service` do the state work, and
the role is the orchestration Ansible's task list was — including the two reads
the play took *between* tasks, which are barriers inside the body:

```python
plan = configure_plan(hv, family)              # the address gate raises here
yield from install(hv, family)(host)           # wave 0
probe = yield act(Shell, command="wg --help")  # the syncconf availability read
yield from keys(hv)(host)                      # wave 1
public_key = yield fact(WireguardPublicKey, hv.interface, hv.key_dir)
yield from configure(plan)(host)               # wave 2
notified = changed_hosts(yield checkpoint("configure done"), notifying_names(plan))
yield from handler(plan, notified, restart=plan.interface_restart or not syncconf)(host)
```

## 1. What it is, and where it came from

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `include_tasks: setup-<OS>.yml` dispatch | the family switch inside `install(...)`, frozen tables | deviation (D1) |
| `apt: name=wireguard update_cache cache_valid_time=3600` | `apt.update(cache_valid_time=3600)` + `apt.packages(packages=("wireguard",))` | covered |
| `apt: name=wireguard-dkms state=absent` | `apt.packages(packages=("wireguard-dkms",), present=False)` | covered |
| `dnf: name=wireguard-tools ...` | `dnf.packages(packages=("wireguard-tools",), update_cache=…)` | covered |
| `community.general.modprobe` + `retries: 10` | `server.modprobe(module="wireguard")`, once | deviation (D5) |
| `command: wg --help` + `register` + `syncconf_avail` | `yield act(Shell, command="wg --help")` + `has_syncconf` | barrier |
| `stat`/`wg genkey`/`slurp`/`authorized_key` key dance | `wireguard.ensure_keypair` + the `WireguardPublicKey` fact barrier | recipe (D3) |
| `template: wg.conf.j2` + `notify: reconfigure wireguard` | `wireguard.configure_interface` — secret-free spool, on-target key insert | covered |
| per-peer `hostvars` loop over `ansible_play_hosts` | `WireguardVars.peers` + `WireguardOutputs.public_key` | deviation (D2) |
| the template's `ListenPort` / allowed-ips fallback logic | `listen_port_for`, `peer_configs` | covered (D8) |
| `file: .reload-module-on-update state=absent` | `files.file(path=…, present=False)` | covered |
| `service: name=wg-quick@… state=… enabled=…` | `wireguard.manage_service(running=…, enabled=…, restarted=…)` | covered |
| `handlers/main.yml` two-arm `reconfigure wireguard` bash | `checkpoint("configure done")` → `changed_hosts` → `handler` | deviation (D7) |
| `wireguard_private_key`, `preshared_key` | not variables — keys are born and stay on the target | deviation (D3) |
| Interface keys `DNS`/`FwMark`/`Table`/`PreUp`…/`SaveConfig` | — shipped without | GAP ([#136](https://github.com/kimjarvis/reemote/issues/136)) |
| netplan variant, Darwin path, EL8 `kmod-wireguard`/COPR | — | scoped out |

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

Nothing else. The configuration text is assembled by
`wireguard.configure_interface` with plain string joins — no Jinja2, no
`reemote[templates]`. SSH access to each Ubuntu or RedHat host with the key
named in its `connection`, and passwordless sudo (or a `privilege` section in
the inventory): every request carries `sudo=True`, because reemote has no
play-level `become`. The `wg --help` probe runs on the host too — it is an
action barrier, not a controller-side call.

## 3. Variables

`WireguardVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry
bare names; the role name passed to `resolve_vars` binds the entry's
`wireguard` role mapping.

--->

::: reemote.roles.wireguard
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - wireguard

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `interface` | `str` | `wg0` | `wireguard_interface` |
| `address` | `str \| None` | `null` | `wireguard_address` (deprecated singular) |
| `addresses` | `tuple[str, …]` | `()` | `wireguard_addresses` — one of the two is required |
| `port` | `int` | `51820` | `wireguard_port` |
| `endpoint` | `str \| None` | `null` | `wireguard_endpoint` — its presence is the `ListenPort` gate (D8) |
| `mtu` | `int \| None` | `null` | `wireguard_mtu` |
| `key_dir` | `str` | `/etc/wireguard` | `wireguard_remote_directory` (D6) |
| `peers` | `tuple[Peer, …]` | `()` | **new** — the D2 replacement for the `hostvars` mesh |
| `update_cache` | `bool` | `true` | `wireguard_update_cache` (and its deprecated Ubuntu alias) |
| `install_kernel_module` | `bool` | `true` | `wireguard_install_kernel_module` |
| `service_state` | `Literal["started","stopped","restarted"]` | `started` | `wireguard_service_state` |
| `service_enabled` | `bool` | `true` | `wireguard_service_enabled` |
| `interface_restart` | `bool` | `false` | `wireguard_interface_restart` |
| `packages` | `tuple[str, …] \| None` | `null` → per family: `(wireguard,)` / `(wireguard-tools,)` | — (house override) |

<!---
Precedence is `model defaults < inventory role mapping < overrides`. Sequences
are `tuple`, never `list`: the model is frozen and hashable, and a value that
reaches `op()` must hash. Inert-by-design upstream knobs are dropped rather
than carried — see D6 for the list and why each one has no reemote meaning.

### 3.1 Peer mapping fields

`peers` items are `Peer` models (`extra="allow"`, frozen):

| Field | Notes |
| --- | --- |
| `public_key` | **required**, non-empty — what the template derived per peer from `hostvars` (D2) |
| `endpoint` | `host:port`; empty means "no endpoint", never a hostname fallback (D8) |
| `allowed_ips` | optional; when absent, derived from `address` as a `/32`/`/128` host route (D8) |
| `address` | only consulted for that fallback — it is not rendered into the block |
| `persistent_keepalive` | optional seconds |

Preshared keys are not a field: `wg show dump` redacts them, so the module
refuses to manage what it cannot verify (D2).

## 5. Run it

The role is library code; `examples/roles/wireguard.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It
loads and validates `inventory.json` from the current working directory,
resolves the role's variables (the defaults overlaid with the entry's
`wireguard` role mapping, then the call-site `overrides`), builds the deploy
from the `wireguard` factory and drives it with `run_waves` — a `dry=True`
one-wave preview, then the real apply — printing the wave tree each time. It
finishes with a teardown pass in a `finally` that re-runs the role with
`service_state="stopped"` and `service_enabled=False`, so an interrupted demo
still leaves the tunnel down:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import WireguardVars, wireguard

WIREGUARD_OVERRIDES = {
    "interface": "wg0",
    "address": "10.112.0.1/24",
    "port": 51820,
    "peers": ({"public_key": "AAAA…=", "allowed_ips": ("10.112.0.2/32",)},),
}
TEARDOWN_OVERRIDES = {**WIREGUARD_OVERRIDES, "service_state": "stopped", "service_enabled": False}

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(WireguardVars, "wireguard", inventory, overrides=WIREGUARD_OVERRIDES)
    deploy = wireguard(vars_set)
    report, _hosts = await run_waves(inventory, deploy, dry=True)   # one-wave preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
    stop = wireguard(resolve_vars(WireguardVars, "wireguard", inventory, overrides=TEARDOWN_OVERRIDES))
    report, _hosts = await run_waves(inventory, stop)               # the teardown
```

From the repository root:

```bash
uv run python examples/roles/wireguard.py
```

The `dry=True` pass is a one-wave preview: it plans the install requests, parks
on the `wg --help` barrier (`barrier: wg --help → unknown until run`), gathers
state over SSH but applies nothing. Note that the shipped `inventory.json` is
live-demo data: its Ubuntu and RedHat entries get a real `wg0` tunnel, and the
teardown hands each unit back down and off boot. The configuration and the
private key stay on-target by design — the role never rotates or exfiltrates
them.

**Run the program twice.** The demo apply against an already-configured host
reports no change and queues no handler — except on RedHat, where the dnf
metadata refresh reports changed every run, exactly as Ansible's `dnf` module
does. That is the migration's idempotence claim, and the offline suite asserts
it for both families.

## 6. What it does

One deploy, four waves on a fresh host — the handler wave disappears once
converged:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `install(...)`: `apt.update`/`apt.packages` (or `dnf.packages`) + `server.modprobe`, then the `wg --help` act barrier | the probe reads the tools the same wave installed; its answer selects the handler arm |
| 1 | `keys(...)`: the `0700` `/etc/wireguard` directory + `wireguard.ensure_keypair`, then the `WireguardPublicKey` fact barrier | the fact only reads a key once generation applied; the secret itself never leaves the target (D3) |
| 2 | `configure(...)`: `wireguard.configure_interface` (the one notifying request), the legacy marker removal, `wireguard.manage_service`, then `checkpoint("configure done")` | the checkpoint must immediately follow the stage it reports on |
| 3 | `handler(...)`: `wireguard.sync_peers` or `wireguard.manage_service(restarted=True)`, only on notified hosts | the role's `reconfigure wireguard`, per host |

The order is load-bearing: the probe barrier is why install and keys cannot
share a wave, and the checkpoint's position is why the handler reads
configure's outcome, never its own. A host outside `("Ubuntu", "RedHat")`
returns before its first `yield` (D1).

## 7. Transcript

From the offline suite's default inventory (one Ubuntu host), first pass —
long elevated command bodies elided:

```text
(root)
  wave 0
    ubuntu: Update apt cache         [changed: apt update]
        $ sudo apt-get update
    ubuntu: Ensure WireGuard is installed on Debian [changed: 1 package(s) to install]
        $ sudo … apt-get … install wireguard
    ubuntu: Remove the obsolete WireGuard DKMS package [no change: no packages to remove]
    ubuntu: Add wireguard module     [changed: module wireguard not loaded, will load]
        $ sudo modprobe -a wireguard
    barrier: wg --help → {'exit_status': 0, 'stdout': 'Usage: wg …  syncconf: …', 'stderr': ''}
  wave 1
    ubuntu: Ensure the WireGuard configuration directory [changed: /etc/wireguard missing, will create]
        $ sudo mkdir -p /etc/wireguard
        $ sudo chmod 700 /etc/wireguard
        $ sudo chown root:root /etc/wireguard
    ubuntu: Ensure the WireGuard keypair [changed: /etc/wireguard/wg0.key absent, will generate]
        $ sudo sh -c 'mkdir -p … wg genkey > "$tmp" … ln -- "$tmp" /etc/wireguard/wg0.key …'
    barrier: read WireGuard public key → 178398bd3f24…
  wave 2
    ubuntu: Create WireGuard configuration file (wg0) [changed: /etc/wireguard/wg0.conf absent or differs, will install]
        $ scp <wireguard config> -> /tmp/reemote-wireguard-5e5182fa7c84b374/interface.conf
        $ sudo sh -c '… key=$(cat -- /etc/wireguard/wg0.key) … PrivateKey insert … mv -f -- "$tmp" /etc/wireguard/wg0.conf …'
    ubuntu: Ensure legacy reload-module-on-update is absent [no change: file … does not exist]
    ubuntu: Ensure wg-quick@wg0 has selected state and enabled on boot [changed: wg0 inactive, will start; wg0 boot state differs, will enable]
        $ sudo systemctl start wg-quick@wg0.service
        $ sudo systemctl enable wg-quick@wg0.service
    barrier: configure done → 1 host notified
  wave 3
    ubuntu: Sync wg-quick@wg0 peers (handler) [no change: wg0 peers already up to date]
```

The spooled template carries the literal `PrivateKey = @REEMOTE_PRIVATE_KEY@`
placeholder — the key is read and inserted on the target, which is why no plan
or log line ever shows one. The rerun converges: every line reports no change,
the checkpoint reads `0 hosts notified`, and wave 3 is gone.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | A host outside `"Ubuntu"`/`"RedHat"` emits **nothing at all** | the family guard is the body's opening `if`, not a `when=` on each request; the role's `include_tasks` OS dispatch collapses to two frozen package tables |
| D2 | Peers are typed inventory data (`peers=`), not a `hostvars` mesh | reemote has no cross-host channel inside one deploy; the role instead publishes each host's `WireguardOutputs.public_key` for a composing program to collect. Preshared keys are unsupported either way — `wg show dump` redacts them |
| D3 | `wireguard_private_key` is not a variable; nothing slurps key material to the controller | keys are generated once on the target (`<key_dir>/<iface>.key`) and preserved there; the config is spooled key-free and the private key is inserted on-target. Ansible's `no_log` wish, made structural |
| D4 | The optional Interface keys — `DNS`, `FwMark`, `Table`, the four hooks, `SaveConfig` — ship without matching variables | `configure_interface` has no parameters for them yet; tracked by [issue #136](https://github.com/kimjarvis/reemote/issues/136) |
| D5 | `modprobe` runs once, not `retries: 10, delay: 10` | reemote is fail-fast: a failure is the deploy's error, the outcome the role's ten exhausted retries produced |
| D6 | Inert/dropped variables: `wireguard_remote_directory` (beyond `key_dir`), `wireguard_conf_owner`/`_group`/`_mode`, `_backup`, `wireguard_flush_handlers`, the deprecated Ubuntu cache alias, the netplan and EL8-installation-method flags | the module enforces `root:root 0600`; the in-stream checkpoint always runs the handler at end of stage; the rest are scoped-out branches |
| D7 | The handler arms are narrower than the role's bash | the syncconf arm's `systemctl is-active … \|\| systemctl start …` preamble forced a stopped interface up; here a stopped interface stays stopped — `sync_peers` no-ops while inactive and the restart arm sends nothing |
| D8 | Template quirks *kept*: `ListenPort` only when `endpoint` is set (empty string counts as unset), a peer with no `allowed_ips` falls back to its `address` as a `/32`/`/128` host route, an empty peer endpoint means no endpoint | faithful rendering, done with `ipaddress` instead of Jinja filters |

## 9. Scoped out

* **The optional Interface keys** — `DNS`, `FwMark`, `Table`,
  `PreUp`/`PostUp`/`PreDown`/`PostDown`, `SaveConfig` — have no
  `configure_interface` parameters yet; shipped without, tracked by
  [issue #136](https://github.com/kimjarvis/reemote/issues/136).
* **The netplan variant** (`wireguard_ubuntu_use_netplan`) and the Darwin
  layout: opt-in branches with their own templates, out of the default path.
* **EL8 `kmod-wireguard`/COPR installation** and Debian-vanilla pre-bullseye
  branches: the two target families ship WireGuard in their base repositories.
* **`wireguard_dc` / hub-spoke auto-meshing**: the D2 `hostvars` loop. A
  composing program collects the published public keys and builds each host's
  `peers` tuple; the role itself stays independently rerunnable per host.
* **Interface deletion.** The role manages one interface toward `present`;
  `configure_interface(present=False)` + `manage_service(running=False,
  enabled=False)` are ordinary requests in the caller's own program.

--->
