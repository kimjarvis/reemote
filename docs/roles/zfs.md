# zfs — OpenZFS on Ubuntu and RedHat

Installs, configures and manages OpenZFS: packages, kernel module, config files, pools, datasets, systemd units and timers.

Adapted from Ansible role: [`aisbergg.zfs`](https://github.com/aisbergg/ansible-role-zfs)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | 7+ (per family: distro, install, configure+checkpoint, pool reads, pools, volumes, filesystems, services+checkpoint) |
| Outputs | `ZfsOutputs` — `pools` (the managed pool names) and `module_loaded` |
| Extra deps | none (`reemote[templates]` is not needed) |
| Offline test | [`tests/roles/test_zfs.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_zfs.py) |

`zfs` manages OpenZFS end to end on Debian and RedHat family hosts: install the
repo and packages, load the kernel module and pin it in `modules-load.d`, write
`/etc/modprobe.d/zfs.conf`, `/etc/default/zfs` and the IO-scheduler udev rules,
create/import/property-manage declared pools, ensure declared volumes and
filesystems, manage the eight ZFS systemd units, the journald drop-in and the
per-pool scrub/trim timers, and fire the two shell handlers (`update-initramfs`
on Debian, `udevadm control --reload`).

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with
`yield from scoped("zfs", zfs(v))(host)` and captures its `ZfsOutputs`. The
Ansible role's whole task list — `install_debian`/`install_redhat`,
`configure_zfs`, `manage_pools`, `manage_volume`, `manage_filesystem`,
`manage_services` and `handlers/main.yml` — is that single deploy, and its
`defaults/main.yml` is `ZfsVars`.

## 1. What it is, and where it came from

The role's tasks map onto reemote operations and barriers; the two columns that
matter are the target and whether the mapping is direct:

| Ansible task | reemote request / barrier | Status |
| --- | --- | --- |
| `include_tasks: install_{{ ansible_os_family }}.yml` | the body's `family` switch in `install(...)` | recipe |
| `apt: update_cache` / `dnf: name=zfs` | `apt.update(cache_valid_time=…)`, `apt.packages`, `dnf.packages` | covered |
| `template: etc/yum.repos.d/zfs.repo.j2` (two sections) | `files.install(content=render_zfs_repo(…))` | deviation (D4) |
| `rpm_key` / `copy: RPM-GPG-KEY-zfsonlinux` | `files.install` + `dnf.key(keyid="F14AB620")` | covered |
| `modprobe` + `copy: modules-load.d/zfs.conf` | `server.modprobe`, `files.install` | covered |
| `command: udevadm info -q property` + `register` | `yield act(Shell, command="udevadm info …")` | barrier |
| `template: modprobe.d / default / udev rules` → `notify` | `files.install` + `checkpoint("configure done")` | recipe |
| `debug: prepare_zfs_properties` + `zpool set` | `changed_zfs_properties` over the `ZfsPools` read → `act(Shell)` | deviation (D6) |
| `zfs: name=… state=present properties=…` | `zfs.volume` / `zfs.filesystem` / `zfs.dataset` (self-diffing) | covered |
| `systemd: name=zfs-… enabled=` | `systemd.service(service=…, running=…, enabled=…)` | covered |
| `systemd_service: daemon_reload` (gated) | `checkpoint("unit files written")` → `systemd.daemon_reload` | recipe |
| `service_facts` → disable undefined timers | `yield fact(SystemdUnitFiles)` → `systemd.service(… False)` | deviation (D10) |
| `template: zpool-scrub@/trim@ .service/.timer` | `files.install(content=render_*(…))` | deviation (D4) |
| `handlers: update-initramfs / udevadm reload` | a custom `handler(...)` deploy of `act(Shell)`, checkpoint-gated | deviation (D11) |
--->

::: reemote.roles.zfs
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - zfs

**Variables:**

| Field | Type | Default | Ansible name |
| --- | --- | --- | --- |
| `manage_repository` | `bool` | `true` | `zfs_manage_repositories` |
| `redhat_style` | `"kmod" \| "dkms"` | `"kmod"` | `zfs_redhat_style` |
| `redhat_repo_dkms_url` | `str` | the zfsonlinux dkms URL | `zfs_redhat_repo_dkms_url` |
| `redhat_repo_kmod_url` | `str` | the zfsonlinux kmod URL | `zfs_redhat_repo_kmod_url` |
| `redhat_repo_proxy` | `str` | `""` | `zfs_redhat_repo_proxy` |
| `debian_repo` | `str \| None` | `null` → `<codename>-backports` | `zfs_debian_repo` |
| `service_import_cache_enabled` | `bool` | `true` | `zfs_service_import_cache_enabled` |
| `service_import_scan_enabled` | `bool` | `false` | `zfs_service_import_scan_enabled` |
| `service_mount_enabled` | `bool` | `true` | `zfs_service_mount_enabled` |
| `service_share_enabled` | `bool` | `false` | `zfs_service_share_enabled` |
| `service_volume_wait_enabled` | `bool` | `true` | `zfs_service_volume_wait_enabled` |
| `service_zed_enabled` | `bool` | `false` | `zfs_service_zed_enabled` |
| `kernel_module_parameters` | `dict` | `{}` | `zfs_kernel_module_parameters` |
| `scrub_schedule` | `str` | `"monthly"` | `zfs_scrub_schedule` |
| `trim_schedule` | `str` | `"weekly"` | `zfs_trim_schedule` |
| `config_none_ioscheduler` | `tuple[str, …]` | `()` | `zfs_config_none_ioscheduler` |
| `pools` | `tuple[ZfsPool, …]` | `()` | `zfs_pools` |
| `pools_defaults` | `dict` | `{}` | `zfs_pools_defaults` |
| `volumes` | `tuple[ZfsVolume, …]` | `()` | `zfs_volumes` |
| `volumes_properties_defaults` | `dict` | the ZFS volume defaults | `zfs_volumes_properties_defaults` |
| `filesystems` | `tuple[ZfsFilesystem, …]` | `()` | `zfs_filesystems` |
| `filesystems_properties_defaults` | `dict` | the ZFS filesystem defaults | `zfs_filesystems_properties_defaults` |
| `use_zfs_mount_generator` | `bool` | `false` (**scoped out**, D2) | `zfs_use_zfs_mount_generator` |
| `zrepl_enabled` | `bool` | `false` (**scoped out**, D2) | `zfs_zrepl_enabled` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`. A `null`
`debian_repo` derives `<codename>-backports` from the gathered Ubuntu release;
`""` omits the pin; any other string pins to it. Validation is fail-fast:
`extra="forbid"` plus `resolve_vars`' binding report a key that names no field,
and a truthy `use_zfs_mount_generator` / `zrepl_enabled` raises `RoleVarsError`
rather than being silently ignored — those branches are out of scope (D2). A
sequence override (`config_none_ioscheduler`) may be given as a list; a
validator normalises it to a tuple so the model stays hashable.

Each `pools` entry is a `ZfsPool` (`name`, `vdev`, `scrub`, `trim`,
`dont_enable_features`, `properties`, `filesystem_properties`,
`extra_import_options`, `extra_create_options`), merged shallowly under
`pools_defaults`. `volumes` and `filesystems` are `ZfsVolume`/`ZfsFilesystem`
(`name`, `state`, `properties`), each `properties` merged under the
corresponding `*_properties_defaults`.

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

Nothing else. No `reemote[templates]` — the role renders every config file with
plain f-strings and Python joins (D4). SSH access to each host with the key
named in its `connection`, and passwordless sudo (or a `privilege` section in
the inventory): every mutating request carries `sudo=True`, because reemote has
no play-level `become`. On the Ubuntu path the machine needs apt access to the
`-backports` suite for the ZFS packages; on the RedHat path it needs access to
`download.zfsonlinux.org` when `manage_repository` is on.

## 5. Run it

The role is library code; `examples/roles/zfs.py` is the runnable artifact — a
standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json` from the current working directory, resolves the
role's variables (the defaults overlaid with the entry's `zfs` role mapping),
builds the deploy from the `zfs` factory and drives it with `run_waves` — a
`dry=True` one-wave preview, then the real apply — printing the wave tree each
time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import ZfsVars, zfs

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(ZfsVars, "zfs", inventory)
    deploy = zfs(vars_set)
    report, _hosts = await run_waves(inventory, deploy, dry=True)   # one-wave preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/zfs.py
```

**Run the program twice.** The second run must report no change: the packages
are installed, the modprobe/default/udev files carry the rendered bytes, the
pool already exists (so its properties are `set`, not re-created), every
declared volume/filesystem has its properties, and the units, drop-in and
scrub/trim timers are all in state. That is the migration's idempotence claim,
and the offline suite asserts it for both families.

## 6. What it does

One deploy, several waves — one per barrier, then waves holding the requests.
Everything between the request waves is a barrier the driver runs for all hosts
at once:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `fact(LinuxDistribution)` | the Ubuntu codename (backports pin) and the RedHat version (repo URL), and the only proof the declared family matches the machine |
| 1+ | `install(...)`: `apt.update` / `files.install` repo + key / `dnf.packages`, the `AptPackages` fact, the headers `apt-get` barrier, `server.modprobe`, `files.install` modules-load | the per-family package tail |
| | `configure(...)`: the `udevadm info` barriers, the three `files.install` writes, `checkpoint("configure done")`, then the two checkpoint-gated shell handlers | the config files and their handlers (D11) |
| | `fact(ZfsPools)`, the `zpool import` `act` barrier | the pool reads that drive the three-way pool path (D6/D8) |
| | `pools(...)`: `zpool set`/`import`/`create` barriers, the root dataset via `zfs.dataset` | create, import or property-manage each pool |
| | `volumes(...)`, `filesystems(...)` | the declared datasets through the self-diffing ZFS operations (D7) |
| | `services(...)`: the eight core units, the journald drop-in, the four scrub/trim unit files, `checkpoint("unit files written")` → `systemd.daemon_reload`, the per-pool timers, `fact(SystemdUnitFiles)` → disable undefined | the units and timers (D10/D12) |

Barrier counts differ per family and per pool/volume/filesystem list, so the
wave count is host-dependent. A host whose `host.family` is neither `"Ubuntu"`
nor `"RedHat"` returns before its first `yield`, so it emits no requests and no
report lines at all.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | A host outside the `"Ubuntu"`/`"RedHat"` families emits **nothing at all** | the family guard is the body's opening `if`, not a `when=` on each request |
| D2 | `use_zfs_mount_generator` and `zrepl_enabled` are carried but **inert** — a truthy value raises | the whole `configure_snapshots.yml`, ZED-symlink/list-cache block and every zrepl task are scoped out of this migration |
| D3 | The Bionic `zfs-volume-wait` exclusion is dropped | Bionic is EOL and its gate hung off the branch D2 removes, so `service_volume_wait_enabled` applies on every Ubuntu host |
| D4 | Every `templates/*.j2` is a plain f-string / Python join | reemote ships no Jinja2 for the role, so it needs no `reemote[templates]` extra; `ansible_managed \| comment` becomes the fixed `MANAGED_HEADER` |
| D5 | `/etc/default/zfs` is inlined verbatim | it was a fully static file in the role (only the header was templated) |
| D6 | `zpool create`/`import`/`set` are `act(Shell)` barriers with the property delta computed control-side (`changed_zfs_properties`) | reemote has no pool-level operation, only the dataset/volume/filesystem ones |
| D7 | Volumes/filesystems/root-dataset properties ride the self-diffing `reemote.zfs` operations | the operations diff against `ZfsDatasets` themselves, so no separate prepare pass; immutable drift follows Ansible's `fail` policy |
| D8 | The "available pools" probe is answered by the `ZfsPools` fact, not a `zpool list` shell | its keys are exactly the imported pool names; only the `zpool import` "importable" probe stays a shell barrier |
| D9 | The Debian per-kernel headers loop becomes one `apt-get install -y … \|\| true` barrier | the `\|\| true` reproduces `ignore_errors: true` for kernels whose headers are unavailable |
| D10 | The "disable undefined timer" loop reads `fact(SystemdUnitFiles)` | replacing the role's `service_facts` gather; its keys carry the instantiated `zpool-scrub@<name>.service` units |
| D11 | The two shell handlers become a custom checkpoint-gated `act(Shell)` deploy | `service_handler` cannot emit shell; the modprobe file drives `update-initramfs` (Debian-only), the udev file drives `udevadm control --reload` |
| D12 | The journald drop-in is written through `systemd.dropin` as `after-zfs-mount.conf` | the canonical `.conf` extension rather than the role's `.service` name |
| D13 | The Debian cache refresh carries `cache_valid_time` | a raw `apt.update` with no window would report a change every run; this gives convergence a window, as the shipped `apache` role |

## 9. Scoped out

`configure_snapshots.yml` (the snapshot/rollback tasks), the ZED symlink and
`zfs-list-cache` block, and every `zrepl` install/config/service task are not
part of this role (D2). The Arch Linux install path is out of scope: the role
targets the `"Ubuntu"` and `"RedHat"` families only.

--->
