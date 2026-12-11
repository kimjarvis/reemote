# systemd_networkd — systemd-networkd unit role

Writes `.network`, `.netdev` and `.link` unit files (and optional `systemd-resolved`
configuration) under `/etc/systemd/network`, driving the role's handlers.

Adapted from Ansible role: [`openstack/ansible-role-systemd_networkd`](https://github.com/openstack/ansible-role-systemd_networkd)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | 2 (configure, then the handlers) **+ 1** more when a `.link` changed and `update-initramfs` is due |
| Outputs | none — the deploy returns `None` |
| Extra deps | none (`reemote[templates]` is not needed — units are rendered as plain Python) |
| Offline test | [`tests/roles/test_systemd_networkd.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_systemd_networkd.py) |

`systemd_networkd` writes systemd-networkd unit files on both target families: the
family's distro packages (apt on Ubuntu, dnf on RedHat), the `/etc/systemd/network`
directory, an optional `/etc/systemd/resolved.conf`, and every `.netdev`, `.link`
and `.network` unit the `netdevs`/`networks` variables describe. Its four handlers —
`Ensure required services are running`, the opt-in `Restart systemd-networkd` /
`Restart systemd-udev` pair, `Restart systemd-resolved` and the container-gated
`Update initramfs` — run off a single `configure done` checkpoint.

The unit text is rendered **control-side as plain Python** — no Jinja2, so no
`reemote[templates]` extra — mirroring the `systemd_networkd` article example and the
`php`/`nfs` roles; the template's address/CIDR logic is reproduced with `ipaddress`.
The writes themselves are the corpus's `systemd_networkd` module's job: each is one
`network_unit(filename, content, …)` request that compares the whole file byte for
byte and installs it through the spool-and-install family.

## 1. What it is, and where it came from

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `apt: update_cache=yes cache_valid_time=600` + `apt: name=…` | `apt.update(cache_valid_time=600)` + `apt.packages(packages=…)` | covered |
| `yum/dnf: name=…` (RedHat) | `dnf.packages(packages=…)` | covered |
| `file: path=/etc/systemd/network state=directory mode=0755` | `files.directory(path=…, mode="0755")` | covered |
| `template: src=systemd-netdev.j2 … notify` | control-side `render_netdev` → `network_unit(filename, content)` | covered (D5) |
| `config_template: systemd-network.j2` / `systemd-link.j2` | control-side `render_network`/`render_link` → `network_unit` | covered (D5) |
| `template: src=resolved.conf.j2 … notify: Restart systemd-resolved` | `files.install(content=…, dest=/etc/systemd/resolved.conf)` | deviation (D6) |
| `meta: flush_handlers` + the four `notify:` lines | `checkpoint("configure done")` → `changed_hosts` → the handler deploys | deviation (D7) |
| `service: … masked=false` (handler) | `systemd.service(running=True, enabled=True)` + `systemd.mask(masked=False)` | covered |
| `command: …update-initramfs…` gated on `virtualization_type not container` | `act(Shell, "systemd-detect-virt --container")` barrier → `act(Shell, command, sudo=True)` | barrier (D2) |
| `include_vars: vars/ubuntu.yml`, `vars/redhat-*.yml`, `first_found` | the two frozen constant tables, one `host.family` switch | deviation (D1) |
| `sysctl` ip_forward, the `.network.d` drop-in tree, NetworkManager mask, EPEL repo/key | — (out of scope) | scoped out (D1) |

The migration surfaced **one** new gap — reemote ships no virtualization fact for the
initramfs gate — resolved without a library change by running `systemd-detect-virt
--container` as an `act` barrier (D2), so no GitHub issue was filed.

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

Nothing else. The role imports neither `jinja2` nor `pyyaml`: every unit is rendered
by a plain-Python function from the model's fields, so `import reemote.roles` stays
clean without any extra.

SSH access to each host with the key named in its `connection`, and passwordless
sudo (or a `privilege` section in the inventory): every write carries `sudo=True`,
because reemote has no play-level `become`. The initramfs container probe runs on
the host too — it is an action barrier, not a controller-side call.

## 3. Variables

`SystemdNetworkdVars` is a frozen pydantic model (`extra="forbid"`) whose fields
carry bare names; the role name passed to `resolve_vars` binds the entry's
`systemd_networkd` role mapping, so an inventory written for the role needs no key
gymnastics.

--->

::: reemote.roles.systemd_networkd
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - systemd_networkd

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `prefix` | `str` | `general` | `systemd_networkd_prefix` |
| `run_networkd` | `bool` | `false` | `systemd_run_networkd` |
| `netdevs` | `tuple[NetdevSpec, …]` | `()` | `systemd_netdevs` |
| `networks` | `tuple[NetworkSpec, …]` | `()` | `systemd_networks` |
| `resolved` | `tuple[(key, value), …]` | `()` | `systemd_resolved` |
| `link` | `tuple[(key, value), …]` | `(("MACAddressPolicy", "persistent"),)` | `systemd_networkd_link` |
| `packages` | `tuple[str, …] \| None` | `null` → per family: Ubuntu `(dbus, systemd-resolved, udev)` / RedHat `(dbus, systemd-networkd, systemd-udev)` | `systemd_networkd_distro_packages` |
| `resolved_available` | `bool \| None` | `null` → per family: Ubuntu `true`, RedHat `false` | `_systemd_resolved_available` |
| `update_initramfs` | `str \| None` | `null` → per family: `update-initramfs -u` / `dracut -f` | `systemd_networkd_update_initramfs` |
| `interface_cleanup` | `bool` | `false` — **inert** (D1) | `systemd_interface_cleanup` |
| `disable_network_manager` | `bool` | `false` — **inert** (D1) | `systemd_networkd_disable_network_manager` |
| `repos` / `package_repos_keys` | `tuple[dict, …]` | `()` — **inert** (D1, EPEL branch) | `systemd_networkd_repos` / `…_package_repos_keys` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`. Sequences are
`tuple`, never `list`, and each `netdevs`/`networks` item is validated into a frozen
`NetdevSpec`/`NetworkSpec`. The inert knobs are carried rather than dropped so an
existing inventory still binds; the offline suite pins that they change no request.

A `NetdevSpec` is an open bag of `[Section]` key/values — the `systemd-netdev.j2`
template iterates the entry's own keys (skipping `filename`) and emits each as a
section, so the model captures every non-`filename` key in order. A `NetworkSpec`
declares the keys the network/link templates read (`address`, `netmask`, `gateway`,
`bridge`, `bond`, `vlan`, `macvlan`, `vxlan`, `mtu`, `dns`, `ipforward`, `usedns`);
`extra="ignore"` drops the scoped-out drop-in keys.

Filenames follow the role's `vars/main.yml`: an entry that names a `filename` keeps
it, otherwise the file is `<index>-<prefix>-<Name>` (netdev, from the `[NetDev]`
`Name`) or `<index>-<prefix>-<interface>` (network/link), the index running over the
entries that name none.

## 5. Run it

The role is library code; `examples/roles/systemd_networkd.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json` from the current working directory, resolves the role's
variables (the defaults overlaid with the entry's `systemd_networkd` role mapping,
then the call-site `NETWORKD_OVERRIDES`), builds the deploy from the `systemd_networkd`
factory and drives it with `run_waves` — a `dry=True` one-wave preview, then the real
apply — printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import SystemdNetworkdVars, systemd_networkd

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(SystemdNetworkdVars, "systemd_networkd", inventory)
    deploy = systemd_networkd(vars_set)
    report, _hosts = await run_waves(inventory, deploy, dry=True)   # one-wave preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/systemd_networkd.py
```

**Run the program twice.** The second run must report no change: the packages are
installed, the directory exists, every unit file is byte-identical, so the
`configure done` checkpoint notifies nobody and the whole handler wave holds nothing.
That is the migration's idempotence claim, and the offline suite asserts it.

## 6. What it does

The configure wave runs first (packages, directory, resolved, every unit), closed by
`checkpoint("configure done")`. The report is sliced four ways with `changed_hosts` —
`networkd_notified`, `udev_notified`, `initramfs_notified`, `resolved_notified` — and
each handler deploy is gated on its own set, in the order `handlers/main.yml` declares:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `install` + `files.directory` + `files.install` (resolved) + one `network_unit` per netdev/link/network | the role's whole `tasks/main.yml` default path |
| — | `checkpoint("configure done")` | where the four `notify:` lines and `meta: flush_handlers` land |
| 1 | `Ensure required services are running` (dbus + two udev units, started/enabled/unmasked), the `run_networkd`-gated `Restart systemd-networkd` / `Restart systemd-udev`, `Restart systemd-resolved` | the handlers, gated on the checkpoint |
| 2 (optional) | `act(Shell, "systemd-detect-virt --container")` → `update-initramfs` | the container-gated initramfs step, which opens its own wave because its barrier must resolve before the command is built (D2) |

A host whose `host.family` is not `"Ubuntu"`/`"RedHat"` returns before its first
`yield`, so it emits no requests and no report lines at all.

## 7. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | Four opt-in branches are out of scope at the agreed default path: `systemd_interface_cleanup`, `systemd_networkd_disable_network_manager`, the `network_overrides_only`/`static_routes`/`routing_rules` `.network.d` drop-in tree, and the RedHat EPEL repo/key install. Their variables are carried but inert | agreed with the operator at Phase 0; the drop-ins fall outside what `network_unit` manages |
| D2 | The initramfs handler's `ansible_facts['virtualization_type']` not-container gate becomes an `act(Shell, "systemd-detect-virt --container")` barrier | reemote ships no virtualization fact; the probe reports `none` for both a bare host and a VM (exactly the role's non-container set) and the container type otherwise |
| D3 | The `Restart systemd-networkd` handler's `async: 45 / poll: 0` runs synchronously | reemote has no async task, and a `systemctl restart` already waits for the job |
| D4 | The `(RE)Gather facts post setup` handler is dropped | reemote facts are read on demand by each barrier, and nothing after `flush_handlers` consumes the refreshed network facts |
| D5 | Idempotence for every write is content-only (byte compare) | the install family's contract; a unit whose content matches but whose owner/mode drifted reports no change, matching the shipped `systemd`/`nginx` roles |
| D6 | The resolved configuration is written with `files.install` at `/etc/systemd/resolved.conf`, not `network_unit` | it lives outside `/etc/systemd/network` (which is all `network_unit` accepts) and has no reload chain of its own |
| D7 | `network_unit` is always requested with `reload=False` | the upstream role applies changes only through its (default-off) restart handler and never issues an implicit `networkctl reload` |
| D8 | The frozen `REDHAT_PACKAGES` uses the EL9/EL10 set (`dbus`, `systemd-networkd`, `systemd-udev`) | `vars/redhat-8.yml` ships only `systemd-networkd`; `packages` overrides it |

## 8. Scoped out

* **Interface cleanup, NetworkManager disable, drop-in overrides, EPEL repo.** See D1.
* **Link renaming policy.** The role writes `.link` files; it never reconciles the
  runtime `networkctl` link state — that is `systemd_networkd.link_state` in the caller's
  own program.
* **Non-systemd families.** An Alpine host is skipped rather than mapped to OpenRC —
  that is a different role.

--->
