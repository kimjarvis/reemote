# Module examples: crontab

Scripts under `examples/modules/crontab/` — one per fact and one per operation of
the [`crontab`](../../modules/crontab.md) module, whose five facts (`Crontab`,
`CrontabEntries`, `CronFile`, `CronFileEntries`, `CronFiles`) and two operations
(`crontab`, `cron_file`) manage per-user cron tables and system files under
`/etc/cron.d`. See the [Examples overview](../../examples.md) for the shared
"connects for real" warning and the error-reporting contract every script
follows.

The provisioning helper (`provision_crontab.py`) is not rendered here — it is the
standalone prerequisite and teardown program, not a per-fact demonstration. It
is run separately from the examples with a required inventory file
(`--inventory`, `-i`, help "inventory file", no default) and a boolean desired
state (`--present`, `-p`): `--present True` (also `-p=True`) installs and starts
the cron daemon on the supported families, and `--present False` (also
`-p=False`) stops and disables the daemon and removes the package. The scripts
below assume cron is already present on their hosts and do not provision it
themselves; they only import utility functions such as `inventory_parser()` and
`privilege_kwargs()` from the helper.

When provisioning, the helper first installs the family's cron package with the
family's own package manager and escalation tool, and in a separate deploy
enables and starts the daemon — separate because a deploy's prepare phase
gathers every fact before any command runs, so the unit or init script does not
exist until the package install has applied:

- **Ubuntu** installs `cron` with `apt.packages` (`sudo=True`) and enables and
  starts the systemd `cron` unit with `systemd.service` (`sudo=True`), the
  equivalent of `apt install cron` and `systemctl enable --now cron`.
- **RedHat** (RHEL, Rocky, Alma, CentOS) installs `cronie` with `dnf.packages`
  (`sudo=True`) and enables and starts the systemd `crond` unit with
  `systemd.service` (`sudo=True`), the equivalent of `dnf install cronie` and
  `systemctl enable --now crond`.
- **Alpine** installs `busybox-suid` with `apk.packages` (`doas=True`) — the
  base image already carries BusyBox `crond` and its OpenRC init script, while
  `busybox-suid` supplies the setuid `crontab` applet the login user needs —
  and enables and starts the OpenRC `crond` service with `openrc.service`
  (`doas=True`), the equivalent of `apk add busybox-suid`,
  `rc-service crond start` and `rc-update add crond default`. Alpine's
  alternative `dcron`/`cronie` daemons are deliberately not installed.

Every request is fact-gated and idempotent, so a host already carrying the
package and a running, enabled daemon plans no change. Elevation follows the
family: Ubuntu and RedHat use `sudo`, stock Alpine uses passwordless `doas`.
When deprovisioning (`--present False`), the helper stops and disables the
service first and then removes the package with `present=False`, idempotently.
The helper is responsible only for the supporting software, not for undoing
changes made by the examples. Each example assumes cron is present, reads the
inventory file named by `--inventory` (e.g. `inventory.json`, validated up front
with `validate_inventory`), and undoes its own host changes; the two operation
examples also carry `--check` (`Check, dry run`) to stop after the plan without
mutating anything, while the read-only fact scripts have no such switch.

## Reading the raw crontab

The raw fact example: `crontab_crontab_raw.py` gathers
[`Crontab`][reemote.modules.crontab.crontab.Crontab] for the login user on every
inventory host with `gather_fact` and prints each host's whole table verbatim as
a JSON string. `Crontab` runs `crontab -l 2>/dev/null || true` and returns `""`
when the login user has no crontab or the host has no `crontab` binary, so the
read is unguarded and unprivileged on all hosts; every environment assignment,
comment and unrelated entry survives because the operation parses this text in
Python rather than reformatting it through shell edits.

::: crontab_crontab_raw
    options:
      members: []

## Reading the parsed crontab

The structured user-table fact example: `crontab_crontab_entries.py` reads each
host's whole table through
[`CrontabEntries`][reemote.modules.crontab.crontab.CrontabEntries] — the
structured mirror of pyinfra's [`crontab.Crontab`](https://docs.pyinfra.com/en/3.x/facts/crontab.html)
fact — with `gather_fact` over the real SSH transport, and prints one list of
[`CrontabEntry`][reemote.modules.crontab.crontab.CrontabEntry] dicts per
host: every schedule line with its five fields (digits int-normalized),
`@nickname` lines under `special_time`, `NAME=value` lines under `env`, and
the comment lines immediately preceding an entry in `comments`. The read is
unprivileged and needs no `crontab` success — a user with no table, or a
host without the binary, simply reads as `[]`.

::: crontab_crontab_entries
    options:
      members: []

## Managing the login user's crontab entries

The operation example for [`crontab.crontab`][reemote.modules.crontab.crontab.crontab]:
it migrates pyinfra's
[`crontab.crontab`](https://docs.pyinfra.com/en/3.x/operations/crontab.html),
adding, updating or removing one entry keyed by a `cron_name` marker comment or
by its command. The deploy yields a branch-free sequence exercising every
operation branch: it adds a named weekly backup entry with explicit schedule
fields and yields the same request again to show convergence; adds a named daily
report entry with `special_time="@daily"` and updates that marker-named entry to
a new command and normal schedule; adds an unnamed entry whose five schedule
fields are all tuples (comma-joined) and updates it by its command; adds a
temporary entry, removes it and repeats the removal as a no-op; and removes the
report by its `cron_name` while passing the older command, showing the marker
identifies the entry regardless of its stored command. Prepare plans each
request against the pre-deployment table while apply re-reads the fresh table
per step, so the first install lands and repeats report `[no change]`. The
whole table is edited control-side and reinstalled through the spool-and-
install pattern (an unprivileged scp to `/tmp`, then an elevated `crontab`
install), so unrelated entries, comments and environment lines are preserved.

The requests are unprivileged and manage the login user's own table, so the
script runs on all three families. A `cleanup` deploy in `finally` removes every
entry the example can have created — by `cron_name` for the named entries and
by command for the unnamed ones — even after a failed apply; removing the last
entry installs an empty table rather than deleting the table spool file, so a
host that started with no crontab ends with an empty one. `--check` stops after
the dry plan and never runs the cleanup.

::: crontab_crontab
    options:
      members: []

## Reading one raw system cron file

`crontab_cron_file_raw.py` gathers [`CronFile`][reemote.modules.crontab.crontab.CronFile]
for `/etc/cron.d/backup` with an elevated fact request, gathered family by family
so Ubuntu and RedHat escalate with `sudo` and Alpine with `doas` (stock Alpine
ships no `sudo`). The result is the complete file text, or `None` when
the path is absent; an existing empty file reads as `""`. There are no host
changes, so the script is read-only and has no `--check` switch.

::: crontab_cron_file_raw
    options:
      members: []

## Reading structured system cron entries

`crontab_cron_file_entries.py` gathers
[`CronFileEntries`][reemote.modules.crontab.crontab.CronFileEntries] for one
file with the same per-family escalation. Every schedule entry includes the
required `user` column, including `@special` entries, alongside environment
assignments and attached comments. The script is read-only.

::: crontab_cron_file_entries
    options:
      members: []

## Reading all /etc/cron.d files

`crontab_cron_files.py` gathers
[`CronFiles`][reemote.modules.crontab.crontab.CronFiles], returning a mapping
from each non-hidden regular file directly under `/etc/cron.d` to its structured
entries, again gathered family by family with the family's escalation tool. The
script is read-only.

::: crontab_cron_files
    options:
      members: []

## Managing one system cron entry

The operation example for [`cron_file`][reemote.modules.crontab.crontab.cron_file]
reads and writes root-owned system cron files, so every request escalates with
`privilege_kwargs(host.family)` — `sudo` on Ubuntu and RedHat, `doas` on Alpine.
The deploy yields a branch-free sequence exercising every operation branch: it
adds a root backup entry under the relative path `reemote-example-backup` and
repeats the request as a no-op; adds the same command for `nobody` in the same
file to show the `(user, command)` identity and the blank separator; adds a
marker-named `@weekly` maintenance entry and updates it to a new command, a
different user and a normal schedule; adds an entry under the absolute path
`/etc/cron.d/reemote-example-absolute` with all five schedule fields as tuples
(comma-joined) and updates its schedule; removes the marker-named maintenance
entry by its `cron_name` while passing the older command and user; and adds a
temporary entry in its own file, removes it so the file's last active line
disappears and the operation emits its file-removal command, then repeats the
removal as a no-op. The operation preserves unrelated file content and installs
through an unprivileged spool followed by an elevated `0644` `root:root` file
install.

Before deploying, a read-only `Directory` fact probe records which hosts had no
`/etc/cron.d` directory at all. A `cleanup` deploy in `finally` removes every
entry the example can have created along with any file that becomes empty, even
after a failed apply. On hosts that started without `/etc/cron.d` (stock
Alpine), where the example's elevated install created the directory, a fresh
elevated `CronFiles` read after that cleanup must confirm no non-hidden regular
cron files remain; only then does a second cleanup deploy invoke
`files.directory`, which removes recursively (`rm -rf`), so hidden entries,
subdirectories, or files created between the check and removal are not
protected. A host with a remaining visible cron file keeps its directory. The
pre-existing `Ubuntu` and `RedHat` directories are never targeted, and
unrelated contents are left untouched. `--check` stops after the dry plan and
never runs the cleanup.

::: crontab_cron_file
    options:
      members: []
