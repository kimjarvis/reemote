# solr — install and configure Apache Solr from its release tarball

| | |
| --- | --- |
| Role | [`geerlingguy.solr`](https://github.com/geerlingguy/ansible-role-solr) |
| Module | [`reemote.roles.solr`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/solr.py) |
| Example | [`examples/roles/solr.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/solr.py) |
| Target | **Ubuntu, RedHat** — hosts in either OS family |
| Variables | the entry's `solr` role mapping → `SolrVars` |

<!---
| Waves | 7 fresh / 5 converged (Ubuntu; RedHat 8 fresh, same 5 converged) |
| Outputs | `None` — no composing role in the corpus consumes an output |
| Extra deps | none — the config file is managed by line-level transforms, not Jinja2 |
| Offline test | [`tests/roles/test_solr.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_solr.py) |

`solr` installs Apache Solr from its release tarball: the `solr` group and user
(`tasks/user.yml`, gated by `solr_create_user`), the `lsof`/`acl`/`sudo`
dependencies and the family's service-wrapper packages, the tarball download and
extraction into the workspace, the upstream `install_solr_service.sh` script, the
started/enabled service, the five `lineinfile` edits of `tasks/configure.yml`
(applied as one `files.transform`), the on-target core creation of
`tasks/cores.yml` and the `tasks/trim-fat.yml` cleanup. A config change queues
the role's one handler, `restart solr` (sleep 5).

The role's whole task list and handler is one per-host generator, and the reads
the play took *between* its steps are barriers inside it: the `stat` that gates
the install, the script run whose result feeds the RHEL workaround, the `uri`
probe that gates the core loop, and the `notify: restart solr` fan-in are a
`fact`, two `act`s and a `checkpoint`:

```python
distro = yield fact(LinuxDistribution)          # the wrapper-package dispatch
installed = yield fact(FileExists, path=install_path + "/bin/solr")  # D2
if not installed:
    yield from fetch(plan)(host)                # download + unarchive (D3)
    yield from run_install_script(plan)(host)   # act, raises on non-zero (D4)
yield from configure(plan)(host)                # transform + mode companion (D7)
notified = changed_hosts(yield checkpoint("configure done"), NOTIFY_RESTART)
yield from restart_handler(notified, service_name, sleep=5)(host)   # D8
yield from create_cores(plan)(host)             # curl probe act + sudo -u chain (D9)
```

Solr itself needs a Java runtime — the Ansible README defers that to
`geerlingguy.java`, and the migrated answer is to compose the shipped
`java` role in the parent deploy, as `elasticsearch` documents. The role never
installed Java, so neither does this one: `examples/roles/solr.py` yields the
`java` stage ahead of its own.

The RedHat hosts need a second prerequisite the Ansible role never asked for
because it predates enforcing policies on those releases. The vendor's
`install_solr_service.sh` writes a SysV script at `/etc/init.d/solr`, which
systemd's sysv-generator runs as `solr.service` in the `init_t` domain — where
the stock policy denies `init_t` the `execute` of `su_exec_t`. The script's own
`su - solr -c ...` then dies with `/usr/bin/su: Permission denied` and the unit
fails at status `126`. The example installs `policycoreutils-python-utils` and
makes `init_t` permissive with `selinux.permissive_domain` before either role
stage runs; Ubuntu carries no such label and the Alpine host is out of the
target families, so neither request touches them.

## 1. What it is, and where it came from

Status vocabulary: **covered** (a direct operation), **barrier** (a fact/act read
the body needs), **recipe** (a documented shape change), **deviation** (a
deliberate porting choice).

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `meta/main.yml` RedHat+Debian support, `install.yml` `os_family` branches | `TARGET_FAMILIES = ("Ubuntu", "RedHat")` guard, `apt`/`dnf` dispatch; no Alpine branch exists upstream | deviation (D1) |
| `user.yml`: `group:` / `user:` (gated `when: solr_create_user`) | `server.group`, `server.user`, both `sudo=True`, under the same body gate | covered |
| `install.yml`: `package: name=[lsof, acl, sudo]` | `apt.packages`/`dnf.packages` of `("lsof", "acl", "sudo", "curl")` — `curl` added for the probe | deviation (D9) |
| `install.yml`: three wrapper `package:` tasks (`service_mgr == 'systemd'`, string version compares) | `apt`/`dnf.packages` picked by `wrapper_packages_for(family, LinuxDistribution major)` | recipe (D5/D6) |
| `get_url:` tarball → `dest={{ workspace }}/…tgz` | `files.download(url, dest, sudo=True)` | recipe (D3) |
| `unarchive: copy: false src=…{{ workspace }}/….tgz creates=…/install_solr_service.sh` | `files.unarchive(src=<url>, dest=workspace, creates=…)` — URL source, not the unreadable `/root` path | deviation (D3) |
| `stat: path={{ solr_install_path }}` + install `creates=` gating | one `fact(FileExists, path=install_path + "/bin/solr")` barrier gating the whole branch | deviation (D2) |
| `command: install_solr_service.sh …` + `register` | `act(Shell, sudo=True)` whose `Result` the body checks; a non-zero exit raises `CommandError` | barrier (D4) |
| RHEL ≥7 `command: service solr stop` (`failed_when: false`) + `systemd: daemon_reload=true`, both on the script's `changed` | stop `act` (tolerant) + `systemd.daemon_reload` op, inside the same not-installed branch | covered |
| `service: name=solr state={{ solr_service_state }} enabled=yes` | `systemd.service(running=state == "started", enabled=True)`, under `solr_service_manage` | covered |
| `configure.yml`: five `lineinfile` tasks, `mode: 0644`, `notify: restart solr` | one `files.transform` (whole-file fixpoint) + a `files.file` mode companion; both names notify | recipe (D7) |
| `handlers/main.yml`: `service: state=restarted sleep=5` + `when: solr_restart_handler_enabled` | `checkpoint("configure done")` → `changed_hosts` → `restart_handler(notified, service, sleep=5)` | recipe (D8) |
| `cores.yml`: `uri: return_content, check_mode: false` + `register` | `act(Shell, "curl -s …/solr/admin/cores")`, body raises on non-zero | deviation (D9) |
| `when: item not in solr_cores_current.content` loop: `file: state=directory` + `cp -r`/`bin/solr create` (`become_user: solr`) | per missing core: `files.directory(recursive=True, mode="0755")` + one `&&`-chained `act(Shell)` with embedded `sudo -u solr` | recipe (D9) |
| `trim-fat.yml`: workspace `.tgz`/tree `absent`; `docs`/`example` absent when `solr_remove_cruft` | `rm -f/-rf` `act` on the fresh-install branch; two `files.file(present=False, force=True)` ops | deviation (D10) |

No library gap blocked this migration, so none was filed: every task lands on a
shipped operation, fact or action — the `files.unarchive` URL source, the
`files.transform` spool-and-install write, and the `act(Shell)` seam are all
corpus precedents. The default `tasks/main.yml` path is fully mapped; the
version-keyed flag branches and the templated default paths are carried as
validators and derivations, not cuts.

## 2. Install

```bash
pip install reemote
```

No extra: the role renders no templates and reads no YAML. SSH access to each
host with the key named in its `connection`, and passwordless sudo (or a
`privilege` section in the inventory): every request and action carries
`sudo=True`, because reemote has no play-level `become`. The tarball is fetched
on the **controller** and spooled to the host, so the controller needs outbound
HTTPS to `archive.apache.org`; the host needs its own distro archive for the
dependency packages, and Java (see above).

-->

::: reemote.roles.solr
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - solr

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `workspace` | `str` | `/root` — where the tarball lands and the tree is extracted; its mode is why the install is barrier-gated (D2/D3) | `solr_workspace` |
| `create_user` | `bool` | `True` — whether the group/user pair runs at all | `solr_create_user` |
| `user` | `str` | `solr` — the service user the install script is handed | `solr_user` |
| `group` | `str` | `""` — takes the user's name | `solr_group` |
| `version` | `str` | `9.11.0` — dotted digits, major ≥ 5 (D5); picks the mirror path, the core configset and the script's `-n`/`-f` flags | `solr_version` |
| `mirror` | `str` | `https://archive.apache.org/dist` — no trailing slash | `solr_mirror` |
| `remove_cruft` | `bool` | `False` — the opt-in `docs`/`example` removals | `solr_remove_cruft` |
| `service_manage` | `bool` | `True` — whether the started/enabled request runs | `solr_service_manage` |
| `service_name` | `str` | `solr` — the unit name, base of the derived install path, home and config file | `solr_service_name` |
| `service_state` | `Literal` | `started` — `started` or `stopped`, mapped to `running=` | `solr_service_state` |
| `install_dir` | `str` | `/opt` — the script's `-i` | `solr_install_dir` |
| `install_path` | `str` | `""` — takes `/opt/<service_name>`; `bin/solr` under it is the D2 gate | `solr_install_path` |
| `home` | `str` | `""` — takes `/var/<service_name>`; the script's `-d` and the core data root | `solr_home` |
| `connect_host` | `str` | `localhost` — the core-probe URL's host | `solr_connect_host` |
| `port` | `int` | `8983` — the script's `-p`, the `SOLR_PORT` line, the probe URL and the create `-p` | `solr_port` |
| `xms` / `xmx` | `str` | `256M` / `512M` — the two heaps of `SOLR_JAVA_MEM` | `solr_xms` / `solr_xmx` |
| `timezone` | `str` | `UTC` — the `SOLR_TIMEZONE` line | `solr_timezone` |
| `opts` | `str` | `$SOLR_OPTS -Dlog4j2.formatMsgNoLookups=true` — verbatim, self-reference included | `solr_opts` |
| `cores` | `tuple[str, ...]` | `("collection1",)` — an empty tuple skips `tasks/cores.yml` whole (D12) | `solr_cores` |
| `default_core_path` | `str` | `""` — the version-gated configset: `example/files/conf/` below 7, `_default` from 7 | `solr_default_core_path` |
| `config_file` | `str` | `""` — takes `/etc/default/<service_name>.in.sh` | `solr_config_file` |
| `restart_handler_enabled` | `bool` | `True` — the handler's own `when:` | `solr_restart_handler_enabled` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`. The model is
frozen, sequences are tuples (a YAML list in `cores` arrives as one), and the
five templated defaults use `""` as their *sentinel* — an empty value is derived
from the service name and version in `solr_plan` (D11), an explicit value wins
exactly as a role-var override did. The validators are the reason a typo fails
before any host is contacted: `version` must be dotted digits naming major ≥ 5
(the role's own include gates make anything below a no-op install), `port` must
be `1–65535`, `mirror` loses a trailing slash, and the required strings
(`workspace`, `user`, `service_name`, `install_dir`, `connect_host`, `xms`,
`xmx`, `timezone`) must be non-empty.

## 5. Run it

The role is library code; `examples/roles/solr.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It
loads and validates `inventory.json` from the current working directory,
resolves the role's variables (the defaults overlaid with the entry's
`solr` role mapping, then the call-site `overrides`) plus the `java`
prerequisite's, and builds the deploy as one per-host generator that leads with
the two SELinux prerequisite requests and then composes both factories. It
drives that with `run_waves` — a `dry=True` preview, then the real apply —
printing the wave tree each time:

```python
from reemote import op, resolve_vars, run_waves, scoped, validate_inventory
from reemote.modules import dnf, selinux
from reemote.roles import JavaVars, SolrVars, java, solr

SOLR_OVERRIDES = {"xms": "128M", "xmx": "256M"}
SEMANAGE_PACKAGE = "policycoreutils-python-utils"
SYSV_DOMAIN = "init_t"


def is_redhat(host) -> bool:
    return host.family == "RedHat"


async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(SolrVars, "solr", inventory, overrides=SOLR_OVERRIDES)
    java_vars = resolve_vars(JavaVars, "java", inventory)

    def deploy(host):
        yield op(dnf.packages, name="Install the SELinux policy administration tool",
                 packages=(SEMANAGE_PACKAGE,), sudo=True, when=is_redhat)
        yield op(selinux.permissive_domain, name="Let the SysV solr service script run",
                 domain=SYSV_DOMAIN, sudo=True, when=is_redhat)
        yield from scoped("java", java(java_vars))(host)
        yield from scoped("solr", solr(vars_set))(host)

    report, _hosts = await run_waves(inventory, deploy, dry=True)   # preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
```

Both factories are plain (non-`async`) functions, so each is called rather than
awaited, and `scoped()` labels every line of the wave tree with the role it came
from. The two prerequisite requests are ordinary library operations, not role
stages: `dnf.packages` installs the EL8/EL9 package that ships
`/usr/sbin/semanage`, and `selinux.permissive_domain` writes the
`semanage permissive -a init_t` exemption that lets the generated
`solr.service` run its `su - solr -c ...` line. `when=is_redhat` reads only the
static inventory entry, so the plan and the apply phase take the same branch —
and the `java` role needs no guard at all, because it dispatches on the same two
families Solr does and emits nothing for the Alpine host.

From the repository root:

```bash
uv run python examples/roles/solr.py
```

The call-site overrides lower the two heap sizes, so the first apply writes a
visible config change — which is what gives the checkpoint a notified host and
the handler a demonstrable restart. `main()` prints the wave tree and maps the
role's failure modes (bad inventory, `ValueError` from a rejected variable,
`CommandError` — including the ones the role raises from its own barrier
results: a failing install script, an unreachable core probe, a failed create
chain — `HostConnectionError`, `PrivilegeError`, `OSError`, `TypeError`) to a
one-line stderr message and exit 1.

**What the dry pass shows.** It is one wave deep: the two SELinux requests are
planned on the RedHat hosts (`[changed: domain 'init_t' enforcing, will make
permissive]`) and skipped on the others (`[skipped: when guard is_redhat]`), and
then the composed `java` stage opens the `fact(LinuxDistribution)` read its
package table dispatches on — so the run parks at `barrier: LinuxDistribution →
unknown until run` before Solr's own account wave and applies nothing.

**Run the program twice.** The second run must report no change: the
`FileExists` gate reads the installer's `bin/solr` and the whole
download/extract/script/cleanup branch is never emitted, the config transforms
are byte-identical fixes, the service is running and enabled, and the
notification set is empty so the restart handler never appears. (The core probe
and create chain ride every pass — the same `when:` the Ansible loop used.)
One prerequisite line is the documented exception, on an enforcing RedHat host:
`Let the SysV solr service script run` reports a change on every pass, because
`selinux.permissive_domain`'s `PermissiveDomains` read is the unprivileged
`semanage permissive -l`, which those hosts refuse — so the exemption it already
made is invisible and `semanage permissive -a init_t` is planned again. The
command is a no-op once the domain is exempt and the request's name is not one
the checkpoint watches, so the wave is idempotent in effect. That is the
migration's idempotence claim, and the offline suite asserts it.

> **Shared demo host.** The `ubuntu` demo host also runs the other role
> examples. Besides the JDK package the composed prerequisite installs, this
> role leaves a `solr` user, `/opt/solr`, `/var/solr`,
> `/etc/default/solr.in.sh` and a running `solr.service` behind, which no other
> role reads. On the RedHat hosts the example also leaves `init_t` in
> `semanage permissive -l`'s customized list. To undo a real run:
>
> ```bash
> ssh <user>@<ubuntu-host> 'sudo systemctl disable --now solr; sudo rm -rf /opt/solr /var/solr /etc/default/solr.in.sh /root/solr-*; sudo userdel -r solr; sudo groupdel solr'
> ssh <user>@<redhat-host> 'sudo semanage permissive -d init_t'
> ```
>
> Stopping the service under the still-enforcing policy can leave the jetty
> process holding port 8983 (the SysV script's stop path is the very `su` the
> policy blocks), so a rerun that follows a manual `systemctl stop solr` may
> need the orphan killed before the start request can succeed.

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is not
appended — so the wave count is **host-dependent** on two axes, the install
branch and the RHEL workaround:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `accounts` (gated `create_user`), closed by `fact(LinuxDistribution)` | the distribution read is what the wrapper-package branch of `install.yml` dispatches on (D6); the guard already ran, so an off-target host never opens a wave here |
| 1 | dependencies + wrapper packages, closed by `fact(FileExists, path=install_path/bin/solr)` | the merged `stat`/`creates` gate (D2) — the read decides whether the whole install branch exists |
| 2 | fresh hosts only: `files.download`, `files.unarchive`, then the `act(Shell)` install script; on RedHat the script's `Result` is checked before the workaround continues | the act closes the wave so the tree is on disk before the script runs (D4) |
| 3 | RedHat only: the stop `act`, then `systemd.daemon_reload` + the service request + `configure` close the `checkpoint("configure done")` | the RHEL ≥7 workaround rides the script's success only; the checkpoint is the role's `notify: restart solr` read |
| 4 | the `restart solr` handler on notified hosts, then the core-probe `act` | D8 flushes the handler **before** the core loop, so the probe and creation address the just-configured port |
| 5 | per missing core: the conf `files.directory`, closed by the `cp -r && bin/solr create` `act` | the `when: item not in solr_cores_current.content` read is in-stream; the directory lands in the wave the act closes, so `cp` runs after the `chown` |
| 6 | trim: the workspace `rm` `act` (fresh hosts only), plus the two `remove_cruft` removals when opted in | D10: the `rm` cannot be a converged no-op through `/root`, so it rides the branch that created the files |

A converged Ubuntu host ends after wave 4's probe read and wave 5's (already
satisfied) directory — five waves, no request changed.

## 7. Transcript

From `tests/roles/test_solr.py`, against the simulated Ubuntu host. Nothing is
installed yet. Fresh host, first pass (accounts, the packages, the gated
fetch/script, the configure pair, the notified handler, the core loop, the trim):

```text
(root)
  wave 0
    ubuntu: Ensure Solr group exists [changed: group solr absent, will create]
        $ sudo groupadd solr
    ubuntu: Ensure Solr user exists  [changed: user solr absent, will create; home /home/solr missing, will create]
        $ sudo useradd -d /home/solr -g solr -M solr
        $ sudo mkdir -p /home/solr
        $ sudo chown solr:solr /home/solr
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Ensure dependencies are installed [changed: 4 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install lsof acl sudo curl
    ubuntu: Ensure service wrapper is installed [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install init-system-helpers
    barrier: FileExists → False
  wave 2
    ubuntu: Download Solr            [changed: content /root/solr-9.11.0.tgz is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-2e612c6c22afe7f8/content
        $ sudo sh -c 'mkdir -p /root && cp /tmp/reemote-install-2e612c6c22afe7f8/content /root/solr-9.11.0.tgz && chmod 644 /root/solr-9.11.0.tgz && rm -rf /tmp/reemote-install-2e612c6c22afe7f8'
    ubuntu: Expand Solr              [changed: will extract https://archive.apache.org/dist/solr/solr/9.11.0/solr-9.11.0.tgz into /root]
        $ scp <files unarchive> -> /tmp/reemote-unarchive-15ba4e7de91d0143-solr-9.11.0.tgz
        $ sudo tar -xz -f /tmp/reemote-unarchive-15ba4e7de91d0143-solr-9.11.0.tgz -C /root
        $ sudo rm -rf /tmp/reemote-unarchive-15ba4e7de91d0143-solr-9.11.0.tgz
    barrier: Run Solr installation script → {'exit_status': 0, 'stdout': 'solr installed', 'stderr': ''}
  wave 3
    ubuntu: Ensure solr is started and enabled on boot [changed: solr.service not running (None), will start; solr.service not enabled, will enable]
        $ sudo systemctl start solr.service
        $ sudo systemctl enable solr.service
    ubuntu: Apply Solr configuration changes [changed: content /etc/default/solr.in.sh differs, will install]
        $ scp <files install> -> /tmp/reemote-install-a8369ce88ff5526a/content
        $ sudo sh -c 'mkdir -p /etc/default && cp /tmp/reemote-install-a8369ce88ff5526a/content /etc/default/solr.in.sh && chmod 644 /etc/default/solr.in.sh && rm -rf /tmp/reemote-install-a8369ce88ff5526a'
    ubuntu: Set Solr configuration file attributes [no change: file /etc/default/solr.in.sh already exists]
    barrier: configure done → 1 host notified
  wave 4
    ubuntu: Restart solr (handler)   [changed: solr.service already running; solr.service will restart (stop, sleep 5s, start)]
        $ sudo systemctl stop solr.service
        $ sudo sleep 5
        $ sudo systemctl start solr.service
    barrier: Check current list of Solr cores → {'exit_status': 0, 'stdout': '{"responseHeader":{"status":0},"initArgs":{},"systems":{},"log":"NONE"}', 'stderr': ''}
  wave 5
    ubuntu: Ensure Solr conf directories exist (collection1) [changed: /var/solr/data/collection1/conf missing, will create]
        $ sudo mkdir -p /var/solr/data/collection1/conf
        $ sudo chmod -R 755 /var/solr/data/collection1/conf
        $ sudo chown -R solr:solr /var/solr/data/collection1/conf
    barrier: Create Solr core collection1 → {'exit_status': 0, 'stdout': 'Core collection1 created', 'stderr': ''}
  wave 6
    barrier: Remove the downloaded Solr archive → {'exit_status': 0, 'stdout': '', 'stderr': ''}
```

The rerun — the gate reads `True`, so **the download, extraction, script and
cleanup waves disappear entirely**; the transform reads its own fixpoint back and
the checkpoint notifies nobody:

```text
(root)
  wave 0
    ubuntu: Ensure Solr group exists [no change: group solr already present]
    ubuntu: Ensure Solr user exists  [no change: user solr already as requested; directory /home/solr already exists]
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Ensure dependencies are installed [no change: all packages present]
    ubuntu: Ensure service wrapper is installed [no change: all packages present]
    barrier: FileExists → True
  wave 2
    ubuntu: Ensure solr is started and enabled on boot [no change: solr.service already running; solr.service already enabled]
    ubuntu: Apply Solr configuration changes [no change: content already up to date (/etc/default/solr.in.sh)]
    ubuntu: Set Solr configuration file attributes [no change: file /etc/default/solr.in.sh already exists]
    barrier: configure done → 0 hosts notified
  wave 3
    barrier: Check current list of Solr cores → {'exit_status': 0, 'stdout': '{"responseHeader":{"status":0},"initArgs":{},"systems":{},"log":"NONE"}', 'stderr': ''}
  wave 4
    ubuntu: Ensure Solr conf directories exist (collection1) [no change: directory /var/solr/data/collection1/conf already exists]
    barrier: Create Solr core collection1 → {'exit_status': 0, 'stdout': 'Core collection1 created', 'stderr': ''}
```

The RedHat fresh stream is Ubuntu's with two differences visible in the tree: the
wrapper wave installs `initscripts-service chkconfig`, and a stop-act wave plus
the `Run systemd daemon_reload (RHEL workaround)` request sit between the script
and the service. Hosts outside the two target families — the shipped inventory's
`alpine` entry — appear in no tree at all.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The family guard is the body's opening `if`; `ansible_os_family == 'Debian'` maps to the `"Ubuntu"` target | a host outside `("Ubuntu", "RedHat")` returns before its first `yield` — no requests, no barriers, no log lines. Upstream `meta/main.yml` names no Alpine, so skipping it is family parity, not a scope cut |
| D2 | The `stat` gate and the script's `creates=` merge into one `fact(FileExists)` on `install_path/bin/solr` | the stricter gate is also the load-bearing one: `files.download`'s read-back runs unprivileged and cannot see inside the mode-`0700` default `/root` workspace, so a content-only gate would re-fetch on every pass. Behind the barrier a converged host emits no download, no extraction and no script |
| D3 | `get_url` + `unarchive(copy: false)` become `files.download` **plus** `files.unarchive(src=<url>)` — the tarball is fetched control-side twice | an `unarchive` remote-path source is validated with a login-user read that `/root` blocks; the URL source goes through the working spool path. Both fetches live inside the D2 branch, so a converged host performs neither |
| D4 | The install-script `command` becomes an `act(Shell)` whose `Result` the body checks; a non-zero exit raises `CommandError`, while the RHEL stop act tolerates any exit | an `act` never raises on a failing status — the check belongs to the role, mirroring the task's bare failure and its `failed_when: false` twin |
| D5 | `version` parses to an int tuple and must be dotted digits with major ≥ 5 | Ansible's string compares were lexicographic (`'10' < '9'`); the int compare is what the role always meant, and pre-5 majors are dead code behind its own include gates — rejecting them at `resolve_vars` beats a silent no-op |
| D6 | `ansible_service_mgr == 'systemd'` is assumed on both families; the RHEL workaround reads the gathered `LinuxDistribution` major | every supported Ubuntu and RHEL 7+ release ships systemd; the gathered read replaces the play's implicit fact |
| D7 | The five `lineinfile` tasks become **one** `files.transform` plus a `files.file` mode companion, both notifying | same fixpoint semantics (drop `^SOLR_HEAP`, then replace-or-append each of the four lines), one spool-and-install write; the transform's idempotence is content-only, so the companion carries the role's `mode: 0644` change |
| D8 | The restart handler is flushed right after `configure.yml`, **before** core creation | upstream's implicit end-of-play flush left the probe and creation talking to the old-configured port after a `SOLR_PORT` change; the flush placement is what an explicit `meta: flush_handlers` there would have done |
| D9 | The `uri` probe runs on the target as `act(Shell, "curl -s …")`, so `curl` joins the dependency list; `become_user: solr` on the core commands becomes embedded `sudo -u solr` inside the elevated act | reemote has no `uri` module; the substring membership test on the response body stays faithful (the role never parsed the JSON), and the embedded drop is the minio/postgresql precedent |
| D10 | `trim-fat.yml`'s workspace cleanup becomes one `rm -f`/`rm -rf` act, emitted only on the fresh-install branch | a `files.file` removal cannot see inside `/root` (its `File` fact reads `None` for the login user and reports "already absent"), and on a converged host the files are already gone; the `remove_cruft` paths under `install_path` stay declarative removals |
| D11 | The templated defaults (`group`, `install_path`, `home`, `config_file`, `default_core_path`) are `""` sentinels resolved in `solr_plan` | the typed model holds literals; a derived value exactly reproduces the interpolation, an explicit override wins |
| D12 | `when: solr_cores is defined` gates on a non-empty `cores` tuple; the string `solr_port` default is a typed `int` | the typed field always "exists", so emptiness is the faithful test; the port's bounds validate at resolve time |

## 9. Scoped out

* **Solr majors below 5.** Upstream's own include gates make them a no-op
  install; the model rejects them at `resolve_vars` (D5) rather than silently
  shipping a server nothing was configured.
* **Non-systemd service managers.** Upstream's wrapper tasks already assume
  `service_mgr == 'systemd'` on every supported release (D6); a SysV-only host is
  outside the migrated target, not mapped onto another init system.
* **The Java runtime.** The role never installed it — its README defers to
  `geerlingguy.java` — and this migration keeps that boundary: compose the
  shipped [`java`](java.md) role in the parent deploy, as `elasticsearch`
  documents.
* **`solr.log4j_config_file` and other template management.** Upstream
  `configure.yml` edits the installer's own `/etc/default` file line by line and
  ships no Jinja2 templates; there is no template surface to migrate beyond the
  managed lines (D7).

-->
