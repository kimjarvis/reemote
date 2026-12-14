# Module examples: crontab

Scripts under `examples/modules/crontab/` — one per operation of the
[`crontab`](../../modules/crontab.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The read-only fact-gathering case for the raw-text `Crontab` fact (reading
the invoking user's whole table over `gather_fact`) is not rendered here — it
reads a single fact, and the fact itself is documented on the
[`crontab` module page](../../modules/crontab.md). The structured
`CrontabEntries` read is rendered below, since its example shows how the
parsed entries (schedule fields, `@nickname` special times, environment lines
and attached comments) come back per host.

The operation example reads the shared project-root `inventory.json`.
`crontab` writes the invoking user's *own* table, so the request needs no
`sudo` to manage the login user's schedule — flag it only to manage another
user's crontab through the inventory `privilege`. The command runs
unprivileged against the connected user's crontab database, so there is no
root-owned `/etc` write and no confined-sudo host-policy prerequisite: the
spool lands in world-writable `/tmp` and the install runs `crontab <spool>` as
that user.

The four `/etc/cron.d` scripts below read and write root-owned files, so each
escalates with the inventory family's own tool — `sudo` on Ubuntu and RedHat,
`doas` on Alpine, which ships no `sudo` binary — selected per family from a
`BECOME_METHODS` table rather than a `when` guard, the spelling
`files_download_url.py` establishes.

## Reading the parsed crontab

The crontab fact-gathering example: `crontab_crontab_entries.py` reads each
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

## Ensuring one scheduled entry

The crontab operation: `crontab.crontab` migrates pyinfra's
[`crontab.crontab`](https://docs.pyinfra.com/en/3.x/operations/crontab.html),
adding, updating or removing one entry keyed by a `cron_name` marker comment
or by its command. The script uses the documented weekly `/etc` backup —
`cron_name="backup_etc"` with `minute=0, hour=1, day_of_week=0` — and yields
the *same* request twice to show idempotence across the two phases: prepare
plans both as changes when the entry is absent, while apply installs on the
first and reports the second as a no-op, because the fresh per-step fact cache
now reads the entry back through [`Crontab`][reemote.modules.crontab.crontab.Crontab].
The whole table is edited control-side and reinstalled through the spool-and-
install pattern (an unprivileged scp to `/tmp`, then an elevated `crontab`
install), so unrelated entries, comments and environment lines are preserved;
`present=False` removes the entry and `special_time` replaces the five schedule
fields with a cron nickname.

::: crontab_crontab
    options:
      members: []

## Reading one raw system cron file

`crontab_cron_file_raw.py` gathers [`CronFile`][reemote.modules.crontab.crontab.CronFile]
for `/etc/cron.d/backup`. The result is the complete file text, or `None` when
the path is absent; an existing empty file reads as `""`.

::: crontab_cron_file_raw
    options:
      members: []

## Reading structured system cron entries

`crontab_cron_file_entries.py` gathers
[`CronFileEntries`][reemote.modules.crontab.crontab.CronFileEntries] for one
file. Every schedule entry includes the required `user` column, including
`@special` entries, alongside environment assignments and attached comments.

::: crontab_cron_file_entries
    options:
      members: []

## Reading all /etc/cron.d files

`crontab_cron_files.py` gathers
[`CronFiles`][reemote.modules.crontab.crontab.CronFiles], returning a mapping
from each non-hidden regular file directly under `/etc/cron.d` to its structured
entries.

::: crontab_cron_files
    options:
      members: []

## Ensuring one system cron entry

`crontab_cron_file.py` runs [`cron_file`][reemote.modules.crontab.crontab.cron_file]
with `path="backup"`, `user="root"`, and a daily 02:00 schedule. The request is
yielded twice to show convergence across prepare and apply. The operation
preserves unrelated file content and installs through an unprivileged spool
followed by an elevated `0644` file install.

::: crontab_cron_file
    options:
      members: []
