# backup — Rsync backup scheme role

| | |
| --- | --- |
| Role | [`geerlingguy.backup`](https://github.com/geerlingguy/ansible-role-backup) |
| Module | [`reemote.roles.backup`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/backup.py) |
| Runner | [`examples/roles/backup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/backup.py) |
| Target | **Ubuntu and RedHat** — hosts in the `"Ubuntu"` or `"RedHat"` OS family |
| Variables | the entry's `backup` role mapping → `BackupVars` |

<!---
| Waves | **exactly `1`**, on every host, fresh or converged — both families, no barrier of any kind |
| Outputs | none — the deploy returns `None`; no other role reads backup's results |
| Extra deps | none (`reemote[templates]` is not needed — both templates render with an f-string) |
| Offline test | [`tests/roles/test_backup.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_backup.py) |
| Factory | plain (non-`async`) — the runner calls `backup(v)` |

`backup` lays down the Rsync-and-Cron backup scheme on Ubuntu and RHEL-family
hosts: the backup directory, the rendered `backup.sh` script and its
`backup-exclude.txt`, the cron entry that runs the script, and — when both
host-key halves are supplied — the backup server's key in the system-wide
`/etc/ssh/ssh_known_hosts`. The role installs **no packages**; its README lists
`rsync` and `cron` as external requirements.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with `yield from scoped("backup", backup(v))(host)`
and a run is one `run_waves` pass. The Ansible role's whole task list is that
single deploy, and its `defaults/main.yml` is `BackupVars`.

This is the corpus's plainest stream, and that is the point: the role ships no
`handlers/main.yml`, no `vars/<OS>.yml`, no `setup-<Family>.yml` and no task that
reads anything between its steps, so there is no `fact`, `act`, `control` or
`checkpoint` barrier left to place. The body is:

```python
plan = backup_plan(hv, host)      # the derived defaults, the cron privilege
yield from ensure(plan)(host)     # directory, script + companion, excludes + companion
yield from schedule(plan)(host)   # the cron entry
yield from trust(plan)(host)      # the known-hosts edit, or nothing
```

Because nothing parks, **the whole role is one wave** on every host and both
families emit a byte-identical stream apart from the host name and the paths
their login users interpolate. The load-bearing claim the offline test pins is
that the six (or seven) requests land in wave `0` and nowhere else — and that the
`dry` pass therefore previews the *entire* wave rather than stopping at a barrier.

## 1. What it is, and where it came from

Status vocabulary: **covered** (a direct operation), **barrier** (a read the body
parks on), **recipe** (a documented shape change), **deviation** (a deliberate
porting choice).

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| `file: path={{ backup_path }} state=directory owner/group mode=0775` | `files.directory(path, user, group, mode="0775", sudo=True)`, named `Ensure backup folder exists.` | covered |
| `template: backup.sh.j2 dest={{ backup_path }}/backup.sh mode=0744` | control-side f-string render → `files.install(content=…, dest=…, mode="0744", sudo=True)` | covered (D3) |
| (implicit in Ansible's `template`) owner/group/mode enforcement | an added `files.file` companion request, `Set backup.sh attributes.` | recipe (D4) |
| `template: backup-exclude.txt.j2 dest=…/backup-exclude.txt mode=0644` | the same render-plus-install pair, `Copy excludes file to server.` | covered (D3) |
| (same) | its own `files.file` companion, `Set backup-exclude.txt attributes.` | recipe (D4) |
| `cron: name="Backup cron job" job=… minute hour user={{ backup_user }} state={{ backup_cron_job_state }}` | `crontab.crontab(command=…, cron_name="Backup cron job", minute, hour, present=…, sudo=…)` | covered (D5/D6) |
| `known_hosts: path=/etc/ssh/ssh_known_hosts name=… key=…` (two `when:` gates) | `files.transform(path=KNOWN_HOSTS_PATH, transform=known_hosts_transform(name, key), mode="0644", sudo=True)` | deviation (D8) |
| `include_tasks: databases.yml` (`when: backup_mysql`) | **rejected** at variable resolution | scoped out (D7) |
| `defaults/main.yml`'s `{{ backup_user }}` interpolation chain | `backup_plan()`'s derived defaults, from `hv.user or login_user(host)` | covered (D2/D9) |
| the play's `become: true` | `sudo=True` on each of the six requests (the cron one only for `root`) | deviation (D1) |
| `handlers` / `notify` | none exist upstream — no checkpoint in the stream | covered |

The migration surfaced **no new library gaps**: the file half rides
`files.directory`/`files.install`/`files.file`, the schedule rides the `crontab`
module shipped for issue #46 (Ansible `cron` parity, including the
`# reemote-name=` marker), and the one construct with no primitive —
`known_hosts` — is a documented deviation rather than a blocker (D8), exactly the
boundary `git.repo` already records.

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

No `reemote[templates]` — `backup.sh.j2` is a header block, two variable
assignments and one `rsync` line per directory, so a plain f-string is the whole
renderer (the `php`/`certbot` shape). There is no Jinja2 and no PyYAML.

SSH access to each Ubuntu or RedHat host with passwordless sudo (or a
`privilege` section in the inventory): every file request carries `sudo=True`,
because reemote has no play-level `become` (D1), and the writes are
spool-and-install, so the transfer itself never elevates.

Two things the target must already have, both named in upstream's README:
**`rsync`** (the rendered script calls `/usr/bin/rsync` by absolute path) and a
**cron daemon** for the table `crontab.crontab` edits. The role installs neither.
And the scheme only works if `backup_remote_connection`'s `user@host` is real —
the default (`user@backup.example.com`) is upstream's placeholder, kept verbatim,
so an unedited run writes a script that cannot connect. The account named by
`backup_user` must exist on the host before the run; the role creates no user.

## 3. Variables

`BackupVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry bare
names; the role name passed to `resolve_vars` binds the entry's `backup` role
mapping, so `backup_hour` there sets `hour`. Every default below is upstream's
`defaults/main.yml` verbatim (the `backup_` prefix dropped).

--->

::: reemote.roles.backup
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - backup

**Variables:**

| Field | Type | Default | Ansible name |
| --- | --- | --- | --- |
| `cron_job_state` | `str` | `present` | `backup_cron_job_state` |
| `hour` | `str` | `3` | `backup_hour` |
| `minute` | `str` | `00` | `backup_minute` |
| `user` | `str` | `""` — the inventory login user | `backup_user` |
| `path` | `str` | `""` — `/home/<user>/backups` | `backup_path` |
| `directories` | `tuple[str, …]` | `()` — `/home/<user>/domains`, `/home/<user>/repositories` | `backup_directories` |
| `exclude_items` | `tuple[str, …]` | `(".DS_Store", "cache", "tmp")` | `backup_exclude_items` |
| `identifier` | `str` | `id_here` | `backup_identifier` |
| `remote_connection` | `str` | `user@backup.example.com` | `backup_remote_connection` |
| `remote_base_path` | `str` | `~/backups` | `backup_remote_base_path` |
| `remote_connection_ssh_options` | `str` | `""` | `backup_remote_connection_ssh_options` |
| `remote_host_name` | `str` | `""` — the host-key task's first gate | `backup_remote_host_name` |
| `remote_host_key` | `str` | `""` — the second gate | `backup_remote_host_key` |
| `mysql` | `bool` | `false` — `true` raises | `backup_mysql` |

<!---
Precedence is `model defaults < inventory role mapping < overrides`, and
`extra="forbid"` plus `resolve_vars`' binding report a key that names no field, so
a typo (`backup_dirs`) fails before any host is contacted. Sequences are `tuple`,
never `list`: the model is frozen and hashable, and a value that reaches `op()`
must hash — a YAML list is accepted and frozen by a `mode="before"` validator.

The three empty-string defaults are the derived ones (D9). Upstream wrote them as
Jinja interpolation over `backup_user`, so overriding one variable moved the
others; `backup_plan()` recomputes them from the *resolved* user the same way:
an empty `path` means `/home/<user>/backups`, an empty `directories` the pair
`/home/<user>/domains` and `/home/<user>/repositories`. That fidelity has one
comic consequence the tests pin rather than smooth over: with
`backup_user: root` the role creates **`/home/root/backups`**, because upstream's
template has no special case for root either. An explicit `path` also does not
move `directories` — again exactly upstream's behaviour, since the two are
separate variables.

Two values raise at resolution, before any host is contacted: a `cron_job_state`
outside `present`/`absent` (the same set Ansible's `cron` module accepts, D6) and
`mysql: true` (D7). `backup_mysql_user`, `backup_mysql_password` and
`backup_mysql_credential_file` are not modelled at all, so setting one is a
binding error rather than a silently ignored key.

## 5. Run it

The role is library code; `examples/roles/backup.py` is the runnable artifact — a
standalone program with its own `main()`, no shared runner. It loads and validates
`inventory.json` from the current working directory, resolves the role's variables
(the defaults overlaid with the entry's `backup` role mapping), builds the deploy
from the `backup` factory and drives it with `run_waves` — a `dry=True` preview,
then the real apply — printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import BackupVars, backup

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(BackupVars, "backup", inventory)   # no overrides
    deploy = backup(vars_set)                                   # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)         # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/backup.py
```

**The apply phase writes to real hosts** — and, unlike most of the corpus, its
variables are pointed at a machine that has to exist: the script it installs runs
`rsync` to `backup_remote_connection`, so a default-inventory apply produces a
scheduled job that fails. Point the inventory at hosts you own and set
`identifier`, `remote_connection` and (ideally) the host-key pair first.

The `dry=True` pass is the whole wave, not a one-wave prefix: with no barrier to
park on, the preview plans all six requests and applies none. **Run the program
twice** — the second pass must report no change anywhere. That is the migration's
idempotence claim, and the offline suite asserts it for both families.

## 6. What it does

One wave, six requests, or seven with the host-key pair configured:

| Position | Item | Why |
| --- | --- | --- |
| 1 | `files.directory` — `Ensure backup folder exists.` | `backup_path`, owned `backup_user:backup_user`, mode `0775` |
| 2 | `files.install` — `Copy backup script to server.` | the rendered script, mode `0744` (content is what converges) |
| 3 | `files.file` — `Set backup.sh attributes.` | the companion that enforces owner/group/mode on every run (D4) |
| 4 | `files.install` — `Copy excludes file to server.` | the rendered `backup-exclude.txt`, mode `0644` |
| 5 | `files.file` — `Set backup-exclude.txt attributes.` | its companion |
| 6 | `crontab.crontab` — `Configure backup cron job.` | the named entry, in the table D5 selects |
| 7 | `files.transform` — `Add backup remote host key to server.` | only when `remote_host_name` **and** `remote_host_key` are both set (D8) |

No barrier closes any of it, so the wave number is `0` on every host and the
count is host-independent — the only per-host variation in the whole stream is
which paths the login user interpolates and which crontab the privilege mapping
targets. A host outside `"Ubuntu"`/`"RedHat"` (Alpine in the offline inventory)
returns before its first `yield` and appears in no wave at all.

The script the role installs is header, two variables, then one `rsync` line per
directory:

```bash
#!/bin/bash
#
# Managed by reemote (migrated from geerlingguy.backup)
#
# Backup for simple servers - shell script.
#
# @author Jeff Geerling, 2014, 2017

# Common variables.
REMOTE="user@backup.example.com"
RSYNC=/usr/bin/rsync

# Backup individual directories.
$RSYNC -aqz -e 'ssh ' --delete --exclude-from '/home/supervisor/backups/backup-exclude.txt' /home/supervisor/domains $REMOTE:~/backups/id_here
$RSYNC -aqz -e 'ssh ' --delete --exclude-from '/home/supervisor/backups/backup-exclude.txt' /home/supervisor/repositories $REMOTE:~/backups/id_here
```

(The trailing space inside `-e 'ssh '` is Jinja's, from an empty
`backup_remote_connection_ssh_options` — kept verbatim, and pinned by
`test_ssh_options_keep_the_templates_spacing`.) The cron entry it schedules is
identified by the marker comment `crontab.crontab` writes:

```text
# reemote-name=Backup cron job
00 3 * * * /home/supervisor/backups/backup.sh
```

## 7. Transcript

From `tests/roles/test_backup.py`, against the simulated Ubuntu host (`ubuntu`,
login user `supervisor`). Fresh host, first pass:

```text
(root)
  wave 0
    ubuntu: Ensure backup folder exists. [changed: /home/supervisor/backups missing, will create]
        $ sudo mkdir -p /home/supervisor/backups
        $ sudo chmod 775 /home/supervisor/backups
        $ sudo chown supervisor:supervisor /home/supervisor/backups
    ubuntu: Copy backup script to server. [changed: content /home/supervisor/backups/backup.sh is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-1a5bf4cbdcc4df28/content
        $ sudo sh -c 'mkdir -p /home/supervisor/backups && cp /tmp/reemote-install-1a5bf4cbdcc4df28/content /home/supervisor/backups/backup.sh && chown supervisor:supervisor /home/supervisor/backups/backup.sh && chmod 744 /home/supervisor/backups/backup.sh && rm -rf /tmp/reemote-install-1a5bf4cbdcc4df28'
    ubuntu: Set backup.sh attributes. [no change: file /home/supervisor/backups/backup.sh already exists]
    ubuntu: Copy excludes file to server. [changed: content /home/supervisor/backups/backup-exclude.txt is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-eaeda1acf46e6f39/content
        $ sudo sh -c 'mkdir -p /home/supervisor/backups && cp /tmp/reemote-install-eaeda1acf46e6f39/content /home/supervisor/backups/backup-exclude.txt && chown supervisor:supervisor /home/supervisor/backups/backup-exclude.txt && chmod 644 /home/supervisor/backups/backup-exclude.txt && rm -rf /tmp/reemote-install-eaeda1acf46e6f39'
    ubuntu: Set backup-exclude.txt attributes. [no change: file /home/supervisor/backups/backup-exclude.txt already exists]
    ubuntu: Configure backup cron job. [changed: crontab entry /home/supervisor/backups/backup.sh absent, will add]
        $ scp <crontab> -> /tmp/reemote-crontab-c0327c0df1d0bb98/crontab
        $ sh -c 'crontab /tmp/reemote-crontab-c0327c0df1d0bb98/crontab && rm -rf /tmp/reemote-crontab-c0327c0df1d0bb98'
```

The rerun — same single wave, every line quiet:

```text
(root)
  wave 0
    ubuntu: Ensure backup folder exists. [no change: directory /home/supervisor/backups already exists]
    ubuntu: Copy backup script to server. [no change: content already up to date (/home/supervisor/backups/backup.sh)]
    ubuntu: Set backup.sh attributes. [no change: file /home/supervisor/backups/backup.sh already exists]
    ubuntu: Copy excludes file to server. [no change: content already up to date (/home/supervisor/backups/backup-exclude.txt)]
    ubuntu: Set backup-exclude.txt attributes. [no change: file /home/supervisor/backups/backup-exclude.txt already exists]
    ubuntu: Configure backup cron job. [no change: crontab entry /home/supervisor/backups/backup.sh already up to date]
```

The `dry` preview of the same fresh host is the whole wave with no `$` command
lines, because nothing was applied — the tree prints the *planned* reasons
(`test_tree_snapshot_dry_preview` also asserts `report.merged().log == []` and
that the host's file store, directory store and both crontabs are untouched):

```text
(root)
  wave 0
    ubuntu: Ensure backup folder exists. [changed: /home/supervisor/backups missing, will create]
    ubuntu: Copy backup script to server. [changed: content /home/supervisor/backups/backup.sh is absent, will install]
    ubuntu: Set backup.sh attributes. [changed: /home/supervisor/backups/backup.sh missing, will create; parent /home/supervisor/backups missing, will create]
    ubuntu: Copy excludes file to server. [changed: content /home/supervisor/backups/backup-exclude.txt is absent, will install]
    ubuntu: Set backup-exclude.txt attributes. [changed: /home/supervisor/backups/backup-exclude.txt missing, will create; parent /home/supervisor/backups missing, will create]
    ubuntu: Configure backup cron job. [changed: crontab entry /home/supervisor/backups/backup.sh absent, will add]
```

The Rocky host (`rocky`, login user `admin`) runs the identical stream — the same
six names in the same wave, with its own paths — which is the whole content of
the family claim (`test_redhat_first_pass_runs_the_identical_stream` compares the
two request-name lists elementwise):

```text
(root)
  wave 0
    rocky: Ensure backup folder exists. [changed: /home/admin/backups missing, will create]
    rocky: Copy backup script to server. [changed: content /home/admin/backups/backup.sh is absent, will install]
    rocky: Set backup.sh attributes. [no change: file /home/admin/backups/backup.sh already exists]
    rocky: Copy excludes file to server. [changed: content /home/admin/backups/backup-exclude.txt is absent, will install]
    rocky: Set backup-exclude.txt attributes. [no change: file /home/admin/backups/backup-exclude.txt already exists]
    rocky: Configure backup cron job. [changed: crontab entry /home/admin/backups/backup.sh absent, will add]
```

With both host-key halves set, wave `0` gains the seventh line — a content-driven
edit of the system-wide file, whose parent directory the elevated `sh -c` creates:

```text
    ubuntu: Add backup remote host key to server. [changed: content /etc/ssh/ssh_known_hosts is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-25411d48901064e2/content
        $ sudo sh -c 'mkdir -p /etc/ssh && cp /tmp/reemote-install-25411d48901064e2/content /etc/ssh/ssh_known_hosts && chmod 644 /etc/ssh/ssh_known_hosts && rm -rf /tmp/reemote-install-25411d48901064e2'
```

`backup_user: root` changes exactly one line — the cron entry's command shell
gains its `sudo`, because root's table is only reachable elevated — while the
derived defaults faithfully move to `/home/root/backups` (D9):

```text
    ubuntu: Configure backup cron job. [changed: crontab entry /home/root/backups/backup.sh absent, will add]
        $ scp <crontab> -> /tmp/reemote-crontab-bc08498b9aafaeb7/crontab
        $ sudo sh -c 'crontab /tmp/reemote-crontab-bc08498b9aafaeb7/crontab && rm -rf /tmp/reemote-crontab-bc08498b9aafaeb7'
```

The Alpine host appears in no tree: no record, no request line, and its host
object is never even consulted (`make_hosts` deliberately leaves it unseeded, so a
read against it would raise in the test rather than pass silently).

### Live verification

Run for real against the demo Ubuntu host — `ubuntua`, Ubuntu 24.04.5 LTS — with a
**single-entry inventory**, so the inventory's two RedHat demo hosts were never
contacted, and with upstream's default variables (no overrides in the runner, so
the host-key task stayed behind its gate and the wave carried six requests).
Twice `examples/roles/backup.py`, then torn down.

The pre-state: 1447 installed packages (digest `fd1d54d2…`), no
`/home/supervisor/backups`, no `/etc/ssh/ssh_known_hosts`, and a 70-byte
`supervisor` crontab holding one unrelated entry (`# reemote-name=backup_etc` /
`0 1 * * 0 /bin/tar cf /tmp/etc_bup.tar /etc`). `rsync` and the cron daemon were
already there — the README's external requirements, and the role's own answer to
them is to install nothing.

The first invocation planned the whole wave, then applied it:

```text
== Wave tree (dry preview, the whole wave) ==
(root)
  wave 0
    ubuntu: Ensure backup folder exists. [changed: /home/supervisor/backups missing, will create]
    ubuntu: Copy backup script to server. [changed: content /home/supervisor/backups/backup.sh is absent, will install]
    ubuntu: Set backup.sh attributes. [changed: /home/supervisor/backups/backup.sh missing, will create; parent /home/supervisor/backups missing, will create]
    ubuntu: Copy excludes file to server. [changed: content /home/supervisor/backups/backup-exclude.txt is absent, will install]
    ubuntu: Set backup-exclude.txt attributes. [changed: /home/supervisor/backups/backup-exclude.txt missing, will create; parent /home/supervisor/backups missing, will create]
    ubuntu: Configure backup cron job. [changed: crontab entry /home/supervisor/backups/backup.sh absent, will add]

== Wave tree (apply phase) ==
(root)
  wave 0
    ubuntu: Ensure backup folder exists. [changed: /home/supervisor/backups missing, will create]
        $ sudo mkdir -p /home/supervisor/backups
        $ sudo chmod 775 /home/supervisor/backups
        $ sudo chown supervisor:supervisor /home/supervisor/backups
    ubuntu: Copy backup script to server. [changed: content /home/supervisor/backups/backup.sh is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-1a5bf4cbdcc4df28/content
        $ sudo sh -c 'mkdir -p /home/supervisor/backups && cp /tmp/reemote-install-1a5bf4cbdcc4df28/content /home/supervisor/backups/backup.sh && chown supervisor:supervisor /home/supervisor/backups/backup.sh && chmod 744 /home/supervisor/backups/backup.sh && rm -rf /tmp/reemote-install-1a5bf4cbdcc4df28'
    ubuntu: Set backup.sh attributes. [no change: file /home/supervisor/backups/backup.sh already exists]
    ubuntu: Copy excludes file to server. [changed: content /home/supervisor/backups/backup-exclude.txt is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-eaeda1acf46e6f39/content
        $ sudo sh -c 'mkdir -p /home/supervisor/backups && cp /tmp/reemote-install-eaeda1acf46e6f39/content /home/supervisor/backups/backup-exclude.txt && chown supervisor:supervisor /home/supervisor/backups/backup-exclude.txt && chmod 644 /home/supervisor/backups/backup-exclude.txt && rm -rf /tmp/reemote-install-eaeda1acf46e6f39'
    ubuntu: Set backup-exclude.txt attributes. [no change: file /home/supervisor/backups/backup-exclude.txt already exists]
    ubuntu: Configure backup cron job. [changed: crontab entry /home/supervisor/backups/backup.sh absent, will add]
        $ scp <crontab> -> /tmp/reemote-crontab-c0327c0df1d0bb98/crontab
        $ sh -c 'crontab /tmp/reemote-crontab-c0327c0df1d0bb98/crontab && rm -rf /tmp/reemote-crontab-c0327c0df1d0bb98'
```

**The apply reproduced the simulated tree verbatim, spool names included** —
`1a5bf4cbdcc4df28`, `eaeda1acf46e6f39` and `c0327c0df1d0bb98` are digests of the
rendered content, so their identity on a real machine is a byte-level statement:
the host's files are what `tests/roles/test_backup.py` computes.

The second pass is the pinned converged shape — **one wave, six quiet lines, on
the preview and the apply alike**, because with no barrier there is nothing for a
dry pass to stop at even once the host matches:

```text
== Wave tree (apply phase) ==
(root)
  wave 0
    ubuntu: Ensure backup folder exists. [no change: directory /home/supervisor/backups already exists]
    ubuntu: Copy backup script to server. [no change: content already up to date (/home/supervisor/backups/backup.sh)]
    ubuntu: Set backup.sh attributes. [no change: file /home/supervisor/backups/backup.sh already exists]
    ubuntu: Copy excludes file to server. [no change: content already up to date (/home/supervisor/backups/backup-exclude.txt)]
    ubuntu: Set backup-exclude.txt attributes. [no change: file /home/supervisor/backups/backup-exclude.txt already exists]
    ubuntu: Configure backup cron job. [no change: crontab entry /home/supervisor/backups/backup.sh already up to date]
```

Unlike every package-installing role in the corpus, this run had **no live delta
against the simulation at all** — and the reason is structural: the role owns no
package task, so no postinst script ran to start a service, drop a conffile or
open a port behind the role's back. The effects were still checked on the host
rather than only in the report: `/home/supervisor/backups` `drwxrwxr-x
supervisor:supervisor` (0775), `backup.sh` 555 bytes `-rwxr--r--` (0744) with
digest `cf4f0147688cf704…` equal to the test's own `script_text()`,
`backup-exclude.txt` 76 bytes `-rw-r--r--` (0644) equal to `excludes_text()`
(`d423cf8d7dd8e482…`), and the crontab grown by exactly `EXPECTED_CRON`:

```text
# reemote-name=backup_etc
0 1 * * 0 /bin/tar cf /tmp/etc_bup.tar /etc

# reemote-name=Backup cron job
00 3 * * * /home/supervisor/backups/backup.sh
```

The pre-existing weekly entry survived: `crontab.crontab` merges one named block
into the table rather than rewriting it, which is what makes the role safe to run
beside a hand-edited crontab.

Teardown was the reverse — the table restored from a hash-matched copy taken
before the run, and the directory removed — and the host verified back to its
pre-state: crontab 70 bytes with digest `71b11197561c565a…`, identical to the
snapshot (also kept on the controller, deliberately **not** under the
`/tmp/reemote-*` prefix the spools use), `/home/supervisor/backups` gone, 1447
packages with the digest `fd1d54d2848f4ce5…` unchanged from the pre-run snapshot,
and no `/tmp/reemote-*` spool directory left by either pass.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The play-level `become` becomes an explicit `sudo=True` on every file request; the cron request elevates only when `backup_user` is `root` | reemote has no play-level become. The role owns no package task, so nothing is installed beyond the six file/cron changes upstream makes |
| D2 | `backup_user`'s `{{ ansible_env.SUDO_USER \| default(ansible_env.USER, true) \| default(ansible_user_id, true) }}` chain collapses onto the inventory's `connection.username` (or its `user` alias); an explicit `backup_user` still wins, and an entry with neither raises | reemote gathers no `ansible_env`. `SUDO_USER` names whoever invoked sudo — the connecting user — and `ansible_user_id` is the same person in an unprivileged play, so all three answers are one inventory field |
| D3 | Both templates render control-side as plain f-strings; `{{ ansible_managed }}` becomes a header line stating the real provenance | every byte matches Ansible's render of the same variables (verified by a Jinja2 parity probe) except that line, and shipping no Jinja2 means no `reemote[templates]` extra |
| D4 | Each `files.install` is paired with a `files.file` attribute companion | `files.install` is idempotent on content alone, so an owner/group/mode drift would never converge; Ansible's `template` enforces all four and reports `changed` — and the companion is where that enforcement actually lives (the elasticsearch-curator precedent) |
| D5 | The cron task's `user=` becomes a privilege mapping (`cron_privilege`): the login user → the unprivileged request, `root` → `sudo=True`, any third user raises | `crontab.crontab` deliberately has no `user` parameter (issue #46) — which table to edit follows the request's privilege, never an operation argument. The account must already exist; the role creates none |
| D6 | `state: "{{ backup_cron_job_state }}"` becomes `present=`, and a value outside `present`/`absent` raises at resolution | exactly where Ansible's `cron` module rejects it, moved earlier so it fails before a host is contacted |
| D7 | The MySQL branch — `include_tasks: databases.yml` and the template's dump block — is rejected at resolution, and its three knobs are absent from the model | the Phase 0 scope covers the default path (`backup_mysql: false`), and the branch has no faithful mapping anyway: `mysql.user` deliberately drops Ansible's `password` option, and the role's `mysql_user` task is built around one |
| D8 | `known_hosts` maps onto a pure line edit of `/etc/ssh/ssh_known_hosts`: the name's line is replaced in place, appended when absent, and a verbatim match is the fixpoint | reemote ships no `known_hosts` primitive (the boundary `git.repo` documents). The cost is explicit: no `hash_address` support (a hashed entry is not matched, so it is added beside it), no merging several keys onto one line, no removal, and a created file is `0644` root-owned while an existing file's ownership is left alone — upstream enforces no attributes on this path either |
| D9 | The derived defaults are computed at plan time from the resolved user, including the literal `/home/root/backups` for `backup_user: root` | upstream's `{{ backup_user }}` interpolation has no special case for root, and an empty field is what preserves "override one variable, the others move" |

## 9. Scoped out

* **The MySQL database branch.** `databases.yml` (a `mysql_db` dump, a
  `mysql_user` grant and a credentials file) plus the template's dump block are
  rejected at resolution (D7); `mysql: true` raises rather than doing nothing.
* **Non-Ubuntu/RedHat families.** Upstream ships no `vars/` dispatch, no setup
  include and no per-family task, so there is nothing to map for another family;
  an off-target host emits nothing at all.
* **Installing `rsync` and `cron`.** Upstream's README lists them as external
  requirements and its task list installs no package, so neither does this role —
  a host without `rsync` gets a working script and a failing job, as Ansible did.
* **The backup *server*.** This role configures the pushing side only. Nothing
  provisions `backup_remote_connection`'s host, creates its `~/backups/<identifier>`
  directory or accepts its key in return.
* **`hash_address`, key removal and multiple keys per host** in
  `/etc/ssh/ssh_known_hosts` — see D8. Removing an entry is the caller's own
  `files.transform` with its own function.
* **Rotating or pruning old backups.** The rendered script's `--delete` mirrors
  each directory as it stands; there is no retention scheme upstream to migrate.
* **Check mode.** `ansible_check_mode` has no analogue beyond the `dry` preview —
  which for this role is the entire wave, since there is no barrier to stop at.
--->
