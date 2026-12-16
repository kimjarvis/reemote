# crontab module

The `crontab` module manages scheduled cron entries — per-user crontab tables and
system files such as those under `/etc/cron.d` — reconciling each entry against
the current table or file. It does not install or manage the cron daemon itself:
the standalone example helper `provision_crontab.py --inventory inventory.json
--present True` (or `--present False` to reverse it) installs and starts the
daemon per family — `cron` through `apt.packages` plus the systemd `cron` unit
on Ubuntu, `cronie` through `dnf.packages` plus the systemd `crond` unit on
RedHat, and `busybox-suid` through `apk.packages` plus the OpenRC `crond`
service on Alpine — and the examples assume it has been run; compose
package-manager and [`systemd`](systemd.md) (or [`openrc`](openrc.md)) operations
for other setups. The examples read the inventory named by `--inventory` (for
example `inventory.json`), only import utility functions from the helper, and
undo their own changes; the two operation examples carry `--check` to stop after
the dry plan, while the fact examples are read-only.

<!---

The `crontab` namespace is the canonical home for scheduled cron entries —
user crontab tables and system cron files such as those under `/etc/cron.d`.
It migrates pyinfra's `crontab.crontab` operation and its `crontab.Crontab` fact
(the structured read, as `CrontabEntries`), and adds system-file facts and
management with Ansible's required user column.

The `Crontab` fact dumps the invoking identity's whole table (`crontab -l
2>/dev/null || true`, or the same command behind the request's `sudo`/`su`/`doas`
prefix when it elevates; the empty string when there is none) as raw text,
mirroring `sysctl.SysctlFile`'s raw-content model: the operation
parses the text itself, so environment lines, comments and unrelated entries
round-trip untouched and an unpreservable reformat is impossible. The
`CrontabEntries` companion answers pyinfra's structured question instead —
one `CrontabEntry` per table line, the shape of pyinfra's `CrontabFile
.to_json()` — reading through the same command and seam via the raw-text
fact, so it issues no second shell of its own and a simulated install reads
back structured immediately. The `SimulatedHost` seam is two stores —
`crontab_text` for the login user's table, `elevated_crontab_text` for the one
an elevated request manages — and the fact picks by the flags it is read with,
so a simulation can show a table being edited as the identity that owns it.

The single `crontab` operation adds, updates or removes **one** scheduled
entry, keyed either by its command or by a `cron_name` marker comment
(`# reemote-name=<name>`, reemote's own marker, not pyinfra's
`# pyinfra-name=`). Identity follows pyinfra's rule: without a `cron_name`
the command names the entry (so commands must be unique within a table); with
one, later changes to `command` overwrite the same named entry and two
identical commands can coexist under different names. The five schedule
fields (`minute`/`hour`/`day_of_month`/`month`/`day_of_week`) default to `*`,
accept an int, a cron string or a list (comma-joined), and are overridden
wholesale by `special_time` (`@reboot`, `@daily`, ...). `present=False`
removes the entry and its marker comment.

Unlike pyinfra — which dumps the table to a temp file and edits it in place
with `sed` (delete/replace) or `echo >>`, then reinstalls with `crontab` —
reemote follows the `sysctl` **spool-and-install** model: the operation
computes the new whole-table text control-side (a pure keyed edit that
preserves every unrelated line), spools it with an **unprivileged** scp into a
deterministic entry-derived `/tmp` directory, then reinstalls it with an
elevated `crontab <spool> && rm -rf <spool-dir>`. The idempotence gate is the
whole table read back through the fact, so an entry already in the desired
state yields nothing.

For user crontabs, pyinfra's `interpolate_variables` and `user` options are
deliberately dropped. `interpolate_variables` controls a second shell pass over
the command that reemote never makes, since the table is computed in Python
rather than rendered into `sed`/`echo` scripts. Which table to edit follows the
request's privilege — the inventory run-as user or `sudo`, never an operation
parameter: `crontab` acts on the invoking identity, so the operation carries no
`user`. `crontab` writes the invoking user's own table, so `sudo` is only needed
to manage another user's crontab; the spool transfer itself is always
unprivileged.

System cron files are different: their schedule lines require a user column.
`CronFile` reads one file as raw text (`str | None`, distinguishing absent from
empty), `CronFileEntries` parses one file into `CronFileEntry` records with a
`user` field, and `CronFiles` gathers every non-hidden regular file directly
under `/etc/cron.d` into a path-keyed mapping. Its NUL-delimited transport
framing preserves files without trailing newlines and cannot be confused by
marker-like comments. Both normal schedules and `@special` entries parse the
user correctly; environment lines and attached comments are preserved in the
structured view.

The `cron_file` operation manages one entry in such a file. A relative `path`
is resolved under `/etc/cron.d`; an absolute path may name another system cron
file. `user` is required and is rendered between the schedule and command.
Without `cron_name`, identity is the `(user, command)` pair, so the same command
for two users remains two entries. With a marker comment, later changes to the
user, command, or schedule update the same named entry. Writes use the same
spool-and-install pattern, install as `root:root` with mode `0644`, and remove
the file when its last active entry is removed.

The **read follows the write** ([issue #86](https://github.com/kimjarvis/reemote/issues/86)):
the driver hands the request's resolved privilege to the operation, which fetches
the `Crontab` fact with it, so an elevated request compares against and rewrites
root's table while an unprivileged one stays in the connecting user's. Before
that fix the read was always unprivileged, so an elevated request judged the
desired state against the wrong table — never converging, and reinstalling the
login user's entries into the elevated one. Because the fact's command guards
itself with `|| true`, a rejected credential is swallowed by the *read* (the
table simply looks empty) and surfaces on the install command, which is not
guarded: `PrivilegeError`.

--->

::: reemote.modules.crontab.crontab
    options:
      show_root_heading: false
      members:
        - Crontab
        - CrontabEntries
        - CrontabEntry
        - CronFile
        - CronFileEntries
        - CronFiles
        - CronFileEntry
        - crontab
        - cron_file
