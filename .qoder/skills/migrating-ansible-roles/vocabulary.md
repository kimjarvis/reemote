# Ansible → reemote vocabulary

The destination vocabulary for the coverage table. **Verify every mapping's
signature** in `docs/modules/<mod>.md` (or `src/reemote/modules/<mod>/<mod>.py`)
before using it — parameter names, defaults and idempotence rules are reemote's,
not Ansible's, and the library evolves. `GAP` = no faithful mapping *found yet*;
follow [gap-analysis.md](gap-analysis.md) (prove absence, classify, resolve) —
never silently drop the task, and never trust a `GAP` here without re-proving it
against the current source.

Convention: operations are lower-case functions (`apt.packages`); facts are
classes (`apt.AptPackages`); actions (`Shell`, `Script`, `WaitForConnection`) are
reached in a role through an **`act` barrier** (`result = yield act(Shell,
command=…)`), and facts through a **`fact` barrier** (`v = yield
fact(AptPackages)`). The `gather_fact`/`gather_action` fan-outs are the
barrier-free form for a standalone `run()` program, not for a role body.

## Packages

| Ansible | reemote | Notes |
| --- | --- | --- |
| `package` / `apt` / `yum` / `dnf` | `apt.packages` / `dnf.packages` / `apk.packages` | pick per target OS; `packages=("name",)` tuple; `pkg=version` pins supported |
| `apt state=latest` | `apt.packages(latest=True)` | **fact-gated**: upgrades only installed unpinned names with a pending `AptUpgradable` entry, read in-operation — pass it directly, a converged host is a no-op |
| `yum state=latest` | `dnf.packages(latest=…)` | **upgrades unconditionally** (no upgradable fact ships) — gate the flag on a `dnf check-update` probe (`act` barrier), recipe 11 |
| `apt update_cache=yes` | `apt.packages(update=True)` or `apt.update` (standalone, stateless) | `cache_valid_time=N` is supported on both (the `AptUpdateStamp` fact gates it); the kwarg is `update` on apt, `update_cache` on dnf |
| `yum enablerepo/disablerepo` | `dnf.packages(enable_repos=…, disable_repos=…)` | the **additive** per-id flags — each id joins the enabled set, every other repo untouched. `repos=` is different: exclusive scoping (`--disablerepo='*' --enablerepo=<id>`) that disables all repos it does not name |
| `yum exclude` | `dnf.packages(exclude=…)` | rides installs/upgrades, not removes |
| `dnf allow_downgrade` | `dnf.packages(allow_downgrade=True)` | version-aware presence |
| `apt default_release` | `apt.packages(default_release=…)` | renders apt's `-t <release>` |
| `apt install_recommends=no` | `apt.packages(no_recommends=True)` | verified in module source |
| `apt_key` | `apt.key` | key **content** as a control-side IO stream; URL `src` rejected; **stateless** (always changed) — for a converging shared keyring use `gpg.import_key(dest=…, keyid=…)`, recipe 12 |
| `rpm_key` | `dnf.key` | same stream contract; pin `keyid=` for idempotence — the import checks the `RpmGpgKeys` rpm keyring and no-ops when the key is present; without `keyid` it stays stateless |
| `apt_repository` | `apt.repo` (one-line), `apt.sources_file` (deb822), `apt.ppa` | all take `update_cache=True`; `apt.repo(present=False)` with no `filename` removes the line from **every** line-based sources file that holds it (recipe 12b semantics); a `filename` scopes to one file; a deb822-only match needs `apt.sources_file(present=False)` |
| `deb822_repository` | `apt.sources_file` | deb822 `.sources` parity; `signed_by` takes an existing keyring **path** or an **http(s) key URL** — the URL form fetches the ASCII-armored key control-side and installs `/etc/apt/keyrings/<filename>.asc` (`0644`) itself, rewriting `Signed-By:`; armored-only (a binary body raises `ValueError`); `present=False` removes the sources + keyrings without fetching |
| `yum_repository` | `dnf.repo` | single `[section]`; multi-section `.repo` → `files.download_url`/`files.install` the whole file. No cache-refresh parameter — follow a change with a scoped `dnf.makecache(repos=…)` |
| `apk` repositories | `apk.repository` | path-aware presence |
| `apt deb=…` / local `.deb` | `apt.deb` | URL `src` rejected — fetch control-side |
| `yum name=….rpm` | `dnf.rpm` | URL `src` rejected — install an `.rpm` already staged on the host (repo_epel stages it with `files.download_url` first) |
| `apt_mark` / `dpkg_selections` (hold) | `apt.mark` | hold/unhold |
| `apk hold` / world | `apk.hold`, `apk.virtual` | |
| `yum autoremove` / `apt autoremove` | `dnf` (verify) / `apt.auto_remove`, `apk.autoremove` | |
| `apt upgrade` / `dist-upgrade` | `apt.upgrade`, `apt.dist_upgrade` | |
| `yum update` / makecache / clean | `dnf.update`, `dnf.makecache`, `dnf.clean` | `repos=` scoping |
| `dnf module` | `dnf.module` | enable/disable streams |
| `package_facts` | `AptPackages` / `DnfPackages` / `ApkInstalledPackages` facts | via a `fact` barrier |
| `snap` | `snap.package` | |
| `flatpak` | `flatpak.packages` | |
| `pip` | `pip.packages`, `pip.venv`, `pip.virtualenv` | `name=`/`version=` → `packages=("pkg==1.2.3",)` (PEP 503-normalized; `>=`/`~=` degrade to name-only presence); `virtualenv=<path>` → `pip=<path>/bin/pip` on `pip.packages` + a `pip.venv`/`pip.virtualenv` request to create it (`present=False` removes); `executable=` → `pip=`; `extra_args=` → `extra_install_args=`; `state=present/absent` → `present=`; `state=latest` → `latest=True` (unconditional, non-idempotent like dnf — recipe 11's shape); `state=forcereinstall` not native; requirements file → `requirements=<host path>` (stateless) |
| `pacman` / `zypper` / `pkgng` / `openbsd_pkg` | **GAP** | no modules (Arch/SUSE/BSD) — a Phase 0 out-of-scope decision |
| `npm` / `yarn` / `gem` / `composer` | **GAP (module parity only)** | the language-package-manager *modules* are unshipped; a role that drives the CLI through `command:`/`shell:` is **fully covered** by an `act(Shell, …)` barrier — not a gap, no ticket. Only a task using the Ansible module itself needs an extension |

## Files

| Ansible | reemote | Notes |
| --- | --- | --- |
| `copy content=…` | `files.install(content=…, dest=…)` | spool-and-install; `content: str \| bytes`; `sudo=True` for root-owned |
| `copy src=<file>` | read control-side → `files.install(content=text or bytes)` | no controller paths in requests; a binary body is sha1-idempotent and needs a login-readable mode |
| `copy remote_src=yes` | `files.copy` | full parity: existing-dir `dest` → copy inside, else **rename** (parent validated); `mode`/`user`/`group` in the same request; sha1-gated — equal content no-ops, drift needs `overwrite=True` (Ansible `force: yes`). `files.move` takes the same forms but is **stateless** |
| `template` | render control-side in the body + `files.install` | recipe 4; jinja2 **or PyYAML** through `reemote.roles._render` (needs `reemote[templates]`) |
| `copy/template validate:` | `files.install(validate="cmd {spool}")` | recipe 5; atomic |
| `lineinfile` / `replace` / `blockinfile` | `files.transform` (+ a `block_transform` factory) | recipe 6; pure fixpoint transform |
| edits to login-writable files | `files.edit` | unprivileged write-back |
| `ini_file` (one option) | `files.ini_option` | one option in one section, preserving the rest; `create=False` mirrors `create: no`; pair with `files.file(mode=…)` for a mode-only drift |
| `file state=touch/absent` + mode/owner | `files.file` | metadata convergence. **`state=absent` needs `force=True`**: the `File` fact reads a symlink as "exists and is not a file" and the default `force=False` raises `ValueError`; `force=True` is Ansible's type-agnostic removal |
| `file state=directory` | `files.directory` | |
| `file state=link/hard` | `files.link` | owns no `mode` — a Linux symlink's own mode is always `0777` and meaningless (apache D4) |
| `file attributes=…` (chattr) | `files.flags` | immutable etc. |
| `get_url` (text) | `files.download_url` | recipe 7; control-side fetch, checksum-pin |
| `get_url` (binary) | `files.download_url` | a non-UTF-8 body installs the raw bytes via `files.install(content=<bytes>)`, sha1-idempotent (a launcher `.phar` at `0755`); a `.rpm`/`.deb` **to install** → `dnf.rpm`/`apt.deb`; a tarball **to extract** → `files.unarchive(src=<url>)` |
| `fetch` | `files.get(src=…, dest=<per-host IO sink>)` | remote→control |
| `stat` | `files.File`, `FileExists`, `FileLink`, `Md5File`/`Sha256File`/`Sha384File` | via a `fact` barrier; a **privileged** path needs an `act(Shell, "test -e", sudo=True)` probe (recipe 10) |
| `slurp` | `files.FileContents` (a `fact` barrier) or `files.get` | |
| `find` (name/size/type) | `FindFiles`, `FindDirectories`, `FindLinks` | |
| `find contains=…` | `FindInFiles` (recursive grep), `FindInFile` (one file) | exists — do not report as a gap |
| `assemble` | workaround: concatenate control-side → `files.install` | |
| `unarchive` | `files.unarchive(src, dest, creates=…, checksum=…, user=…, group=…)` | http(s) `src` fetched control-side as binary, spooled + extracted in-operation; `creates` gates before any fetch (converged → no change, zero commands); without `creates` stateless |
| `archive` (compression) | **GAP** | create the archive control-side, or an `act(Shell, "tar …")` barrier |
| `synchronize` (rsync) | **GAP** | no rsync operation; per-file `files.put` or an `act(Shell, "rsync …")` barrier |
| `patch` | **GAP** | an `act(Shell, …)` barrier or a transform |
| `acl` (setfacl) | **GAP** | no ACL operation |
| `xattr` (setfattr) | **GAP** | `files.flags` is chattr, not xattr |
| `tempfile` | workaround: a fixed `/tmp` path or an `act(Shell, …)` barrier | |

## Services and init

| Ansible | reemote | Notes |
| --- | --- | --- |
| `service` / `systemd` | `systemd.service` | `running`/`enabled` idempotent; `restarted`/`reloaded`/`daemon_reload` stateless; `sleep=N` splits a restart into stop / `sleep N` / start |
| `systemd scope=user` | `systemd.service(user_mode=True)` | |
| `service state=reloaded` | `reloaded=True` (+ `soft_reload=True` for reload-or-try-restart) | reloads only a *running* unit; the default `running=True` starts a stopped one |
| unit file drop-ins | `systemd.dropin` | preferred over editing packaged units |
| `systemd mask/unmask` | `systemd.mask` | |
| tmpfiles / sysusers / preset | `systemd.tmpfiles`, `systemd.sysusers`, `systemd.preset` | |
| `service_facts` | `SystemdStatus`, `SystemdUnitFiles`, `SystemdServiceState` facts | via a `fact` barrier |
| sysvinit / OpenRC (Alpine) | `openrc.service`, `openrc.runlevel`, `openrc.config` | |
| init-system detection (`ansible_facts.service_mgr`) | `server.InitSystem` fact | `systemd`/`openrc`/`upstart`/`sysvinit`/`runit`/`dinit`/`unknown`; read via a `fact` barrier and branch in the body |
| `cron` | `crontab.crontab(command, present=…, cron_name=…, …schedule…)` | one entry keyed by command or a `# reemote-name=` marker, spool-and-install; `Crontab`/`CrontabEntries` facts read the table |
| `at` (one-shot) | **GAP** | no `at` primitive — an `act(Shell, "at …")` barrier |
| `reboot` | `act(Shell, command="reboot")` + `act(WaitForConnection)` barriers | recipe: general map |

## System configuration

| Ansible | reemote | Notes |
| --- | --- | --- |
| `user` | `server.user` | `groups=… append=True` for docker-style membership |
| `group` | `server.group` | |
| `authorized_key` | `server.user_authorized_keys` | |
| `hostname` | `server.hostname` | |
| `mount` | `server.mount` | **never writes `/etc/fstab`**; the `Mounts` fact reads `/proc/self/mountinfo`. Ansible `mount:` fstab-entry management (`name: none`, `state: present/absent`) and swap areas have no faithful mapping — re-prove before treating as covered |
| `sysctl` | `sysctl.setting`, `sysctl.conf` | drop-in files |
| `modprobe` | `server.modprobe` | |
| `timezone` | `server.timezone` | systemd-only prerequisite |
| `locale_gen` | `server.locale` | |
| `pam_limits` | `server.security_limit` | |
| `hosts` (/etc/hosts) | `server.etc_hosts` | dedicated operation |
| `known_hosts` | **GAP** | stopgap: `files.transform` the file, or an `act(Shell, "ssh-keyscan …")` barrier |
| `alternatives` | **GAP** | an `act(Shell, "update-alternatives …")` barrier |
| `debconf` | **GAP** | an `act(Shell, "debconf-set-selections …")` barrier |
| `seboolean` | `selinux.boolean` | `persistent=True` → `-P` |
| `selinux` (mode/policy) | `selinux.mode`, `selinux.config` | config change needs a reboot note |
| `seport` / `sefcontext` / `selogin` | `selinux.port`, `selinux.file_context(_mapping)`, `selinux.login` | |
| `selinux_permissive` | `selinux.permissive_domain` | |
| `restorecon` / autorelabel | `selinux.restorecon`, `selinux.autorelabel` | |
| `selinux module` | `selinux.module` | |
| ansible `setup` facts | `server.LinuxDistribution` (name/**family**/major/minor), `Arch`, `KernelVersion`, `Hostname`, `Env`/`Which`/`Port`/`Processes`/`Mounts`/`Uptime`/`PythonVersion`/`InitSystem`/`FipsEnabled`, `hardware.*` (Cpus, CpuInfo, DmiInfo — firmware identity, BlockDevices, LsBlk, DiskStats, NetworkDevices, Ipv4Addrs, Ipv6Addrs) | read via a `fact` barrier. **No memory/swap-state fact** — `DmiInfo` is firmware identity, not `ansible_facts.memory_mb`; re-prove before treating memory as covered |

## Firewalls

| Ansible | reemote |
| --- | --- |
| `firewalld` port/service/rich_rule/zone/masquerade/forward_port/icmp_block/interface/source/protocol/ipset | `firewalld.port`, `.zone_service`, `.rich_rule`, `.zone`, `.masquerade`, `.forward_port`, `.icmp_block`, `.interface`, `.source`, `.protocol`, `.ipset` (+ `default_zone`, `lockdown`, `panic`, `reload`, `service`) |
| `iptables` | `iptables.rule`, `.chain`, `.policy`, `.save`, `.restore`, `.flush`, `.zero`, `.ipset` |
| `ufw` | `ufw.rule`, `.state`, `.logging`, `.default_policy`, `.reset` |

## Network / waits / commands

| Ansible | reemote | Notes |
| --- | --- | --- |
| `command` / `shell` / `raw` | `act(Shell, command=…)` barrier | the `Result` is data — interpret `exit_status`/`stdout` yourself |
| `script` | stage (`files.put`/`install`) then `act(Script, path=…)` | no transfer in the action |
| `wait_for port=` | `server.wait(port=…, protocol=…, timeout=…)` | an in-deploy wait request |
| `wait_for` service active | `server.wait_service(service=…)` | |
| `wait_for_connection` | `act(WaitForConnection, …)` barrier | fatal `ConnectionTimeoutError` on exhaustion |
| `wait_for path=/timeout=` (other) | workaround: poll a fact in the body, or a `server.wait` request | only port/service waits are first-class |
| `uri` (GET, `return_content`) | `files.fetch_url(url, checksum=…)` | a control-side GET **helper**, not an operation — reach it with a `control(files.fetch_url, url)` barrier (per-host input) or `await` it in an `async def` factory (inventory-wide); text-only (binary → `files.download_url`/`files.install`); on-target HTTP → an `act(Shell, …)` barrier. The op-level POST/headers surface stays deliberately unimplemented |
| `expect` | **GAP** | no interactive-command primitive |

## Version control, databases, containers, keys

| Ansible | reemote | Notes |
| --- | --- | --- |
| `git` | `git.repo` (clone/pull/branch), `git.config`, `git.worktree` | |
| `mysql_db` / `mysql_user` / `mysql_variables` / `mysql_query` / `mysql_replication` | `mysql.database`, `.user`, `.variable`, `.sql`, `.replica` (+ tables, indexes, privileges, roles, plugins, dump/load) | |
| `postgresql_db` / `_user` / `_privs` / `_ext` / `_schema` / `_query` / `_set` | `postgresql.database`, `.role`, `.privilege`, `.extension`, `.schema`, `.sql`, `.setting` (+ membership, publications/subscriptions, tablespaces, dump/load) | **trap**: `postgresql.privilege(privileges=…)` takes ONE privilege name, the bare string `"ALL"`, or a **tuple of names** — never Ansible `postgresql_privs`' comma-joined string (`"SELECT,INSERT"` raises `ValueError`); split it control-side. `postgresql.role` reconciles **all six** bool attribute flags — partial `role_attr_flags` reconciliation needs recipe 13's fact-and-fill |
| `lxd_container` / `lxd_profile` | `lxd.instance`/`.container`, `.profile` (+ images, networks, storage, snapshots, projects) | |
| `docker_container` / `docker_image` / `docker_*` | **GAP** | no Docker management module (the docker *connector* drives a container as a host — a different thing) |
| GPG keyring tasks | `gpg.key`, `.import_key`, `.export_key`, `.delete_key`, `.dearmor`, `.gen_key`, `.trust`, `.refresh_keys` | `import_key(dest=…, keyid=…)` imports **additively** into a named keyring, idempotent per fingerprint (recipe 12); without `dest` it imports into the login user's GNUPGHOME; `gpg.key` installs a keyring file wholesale |

## Meta constructs

Handlers, vars, loops, tags, serial, check mode, become, register/when,
include/import, block/rescue, environment, vault → see the general construct map
in [construct-recipes.md](construct-recipes.md) (barrier form).
