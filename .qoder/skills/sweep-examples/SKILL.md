---
name: sweep-examples
description: Run the full live example sweep against the demo hosts directory by directory, after a per-host preflight that verifies connectivity, package-lock state, and outbound egress for every entry in inventory.json, and running each directory's deprovisioning scripts when leaving it if it has any, a 60-second default per-script timeout and a 300-second budget for known-slow scripts and deprovisioners. Requires an open GitHub issue ticket for the sweep; new problems are recorded to the ticket as they are observed, event-driven -- an update is posted only when the sweep has found something new to report, never on a fixed schedule. Use when asked to sweep, re-sweep, or re-run all examples on a host or branch, to clean sweep residue off the demo host, or to refresh the docs/matrix.md test matrix after a sweep. A full sweep runs every *.py under examples/ across all five trees (actions, articles, demonstrations, modules, roles); never calls deprovision_* scripts except at the directory boundary.
---

# Sweeping the examples with per-directory teardown

The corpus is every `*.py` under `examples/` -- a **full sweep** means all five
top-level trees (`actions`, `articles`, `demonstrations`, `modules`, `roles`) with
no tree treated as optional; the only files not run are non-program assets staged
into a container (e.g. an application runtime), never an example script.
Scripts run as real subprocesses
against the hosts in `inventory.json` (re-read it fresh every session -- the
addresses drift). Each directory finishes with a **deprovisioning boundary**:
**when leaving a directory, run its `deprovision_*.py` scripts, if such scripts
exist** -- every one of them, in name order, after its last example. A directory
with no such script has no boundary teardown; it is then the examples themselves
that have to satisfy the port-80 invariant below. Deprovision scripts are
**never** imported or awaited by examples -- this sweep is their only caller.

## The sweep issue ticket

A sweep **requires a GitHub issue ticket** and must not launch without one.

- Before anything else, look for an open sweep ticket
  (`gh issue list --state open --search "sweep in:title" --json number,title` --
  read with explicit `--json` fields, never gh's default renderer); if none
  exists, file one for this run with `gh issue create --title "Example sweep
  <date>" --body-file <file>`. Write the body to a repo-local file (the Write
  tool cannot target `/tmp`), and avoid `--label` -- labels are silently dropped
  when the token lacks the `AddLabelsToLabelable` permission. Record the ticket
  number at the top of `results.txt` and in the launching command's comment.
- **New problems are recorded in the ticket as they are observed.** Ticket
  updates are **event-driven, not scheduled**: the two-minute heartbeat poll of
  `results.txt` (see **Directory walk**) is when problems surface, and each
  newly found one is posted then -- script failures, timeouts, preflight
  anomalies (connectivity, package lock, egress), wedged or stale hosts, port-80
  or other residue -- as a `gh issue comment <N> --body-file <file>` naming the
  script, the host, and the shared upstream error string, with the repo-local
  body file deleted after posting (always `--body-file`, never an inline
  `--body`: error strings carry backticks that the shell substitutes and
  silently mangles). A poll that finds nothing new posts nothing; the ticket
  carries findings, never a running status commentary.
- Cluster before posting: the same error string across several scripts (a held
  package lock, a lost WAN egress) is **one problem** recorded once with its
  affected set, not one comment per script. Re-verify the environment class
  before attributing (firewall residue has masqueraded as an outage).
- The ticket stays open while any recorded problem is unresolved; it is the
  backlog the after-sweep fixes and any `docs/matrix.md` caveats are filed
  against (the class A–F structure of issue #107 is the model).

## Before launching

1. Re-read `inventory.json` fresh (the roster and addresses drift between
   sessions) and, for **every host in it**, not just one, run a preflight that
   answers three questions per host before any example is launched:

   a. **Connectivity.** SSH to `connection.address` as `connection.username`
      with `connection.key_path` succeeds; `hostname` and `cat /etc/os-release`
      come back. The label in the inventory can be stale relative to the box
      answering (a `.116` entry returning `alpine325`), so read the release
      from the host, not the label. Treat this as the **expected** distribution
      only -- the authority for the `## Tested operating systems` column label
      is the sweep's own `server.LinuxDistribution` fact captured during the
      run (see **Keeping `docs/matrix.md` current**). Agreement between the two
      is a green signal; a disagreement means the host was retargeted
      mid-sweep or answered as a different box, and the sweep must be halted
      and re-preflighted before the matrix is written.

   b. **Package-lock and disk.** No orphan `dnf`/`rpm`/`apt`/`dpkg`/`snap`
      process is holding the package lock; disk has room for the largest
      install in the corpus. A held lock turns every later script on that host
      into a false `E: Could not get lock /var/lib/dpkg/lock-frontend`.

   c. **Egress.** SSH working proves nothing about WAN reachability -- a demo
      host can lose all outbound internet while LAN and SSH stay healthy
      (observed on alma10), and every download-based example then fails for
      environmental reasons. Probe the layers separately, each with its own
      bounded `timeout`, in the same batch:
      - Resolver: `getent hosts <cdn-or-registry-name>` **plus a control
        hostname** the host is expected to reach. Both failing = resolver or
        egress is out; only the target failing = registry outage.
      - Transport with DNS removed: `curl -m N https://<IP-literal>/` against
        a pre-resolved address. A timeout here, after a successful SSH,
        confirms filtered egress rather than a name-service problem.
      - Package-manager route: one real fetch through the host's own manager
        (`dnf -q makecache --disablerepo='*' --enablerepo=base`, `apt-get
        update -o Acquire::Retries=0`, `apk update`), because a proxy or
        mirror configured only for that manager can rescue a host whose raw
        HTTPS is blocked, and vice versa.

      Do **not** skip a host silently. A host that fails (a) is a hard abort
      for that address -- report the failure and stop, do not sweep the rest
      against a partial roster; a host that passes (a) and (b) but fails (c)
      can only run examples whose operation is fact-gated offline (state
      already on the box), and any pass it records for a download-based
      example must be annotated as an egress skip, not a green result. Re-run
      the egress probe immediately before publishing a per-host verdict: the
      condition can clear or appear between measurements, and "registry X is
      unreachable" posted off a single failing tool run is a misattribution
      when every external name fails the same way.

2. Kill and relaunch rules for this shell: the sweep runner is the background
   terminal's **primary command** (not a `nohup`/`&` child -- those die with
   the pty); `mkdir -p` the output directory **before** the launching command
   redirects into it; foreground probes whose stdout comes back empty must
   redirect to a uniquely-named file under `.cache/` and be read back.
3. Children run `[.venv/bin/python, "-u", script]` with `cwd=ROOT` so a killed
   child leaves a non-empty log.

## Directory walk

Order the top-level trees so the sweep reaches the whole corpus: `examples/modules/*`
(alphabetical, but `firewalld` and `selinux` deferred to the end of the modules
phase), then `examples/actions`, `examples/demonstrations/*`, `examples/articles/*`,
`examples/roles` **last**, with `examples/roles/firewall.py` the absolute
final script (historical SSH lock-out; probe egress right after it). This ordering
enumerates every tree under `examples/` exactly once -- a run that stops before
`examples/roles`, or that skips any directory, is a partial sweep and must not be
recorded as the full matrix.

Within one directory, in order:

1. Every `*.py` except `deprovision_*` (and `__pycache__`), sorted by name.
   `provision_*.py` helpers stay in this set -- examples await them, and a
   standalone await is idempotent.
2. Then every `deprovision_*.py`, sorted by name.

Write one results line per script,
`[{index}/{total}] {PASS|FAIL|TIMEOUT} exit={code} {secs:6.1f}s {relpath}`,
line-buffered to `results.txt`, full child output to `logs/{relpath}.log`, and
a `summary.json` at the end. The runner emits a **status heartbeat to
`results.txt` every two minutes** -- index/total, current tree and directory,
current script, elapsed since the last event -- and the operator polls on the
same cadence, posting to the sweep issue ticket only when a poll turns up a
problem not already carried there (see **The sweep issue ticket** -- findings
are posted as observed, never on a schedule); a gap longer than two minutes
means the sweep is wedged and must be investigated (see the timeout-killed-orphan
rule below). The heartbeat
also covers the preflight batch in **Before launching**, so a slow SSH or a
hanging egress probe on one of the seven inventory hosts is visible as a
stalled heartbeat rather than silence.

## Timeout policy

- **Default 60s** per script.
- **300s** for the known-slow set (measured: last full sweep's timeouts and
  its passes above 40s) -- every `deprovision_*.py`, plus:
  `modules/cargo/cargo_packages.py`, `modules/lxd/lxd_container.py`,
  `modules/snap/snap_package.py`, `modules/firewalld/firewalld_service.py`,
  `modules/zfs/provision_zfs.py`, `modules/dnf/dnf_group.py`,
  `modules/fail2ban/ensure_ip_banned.py`, `modules/uv/uv_packages_venv.py`,
  `modules/firewalld/firewalld_zones.py`, `roles/clamav.py`,
  `roles/elasticsearch.py`, `roles/logstash.py`, `roles/rustup.py`,
  `roles/ssh_chroot_jail.py`, the five `roles/` installs measured above 40s on
  7 Dec (`roles/kubernetes.py` 206.8s, `roles/kibana.py` 120.8s, `roles/docker.py`
  84.2s, `roles/security.py` 68.8s, `roles/datadog.py` 52.1s), and the first-run
  provisioning helpers that
  pull large packages (`modules/mysql/provision_mysql.py`,
  `modules/crowdsec/provision_crowdsec.py`, `modules/incus/provision_incus.py`), plus
  `modules/flatpak/flatpak_flatpak_package.py` and
  `modules/flatpak/flatpak_packages.py` -- both await the directory's `install.py`
  provisioning step, whose cold EL9 `dnf install flatpak` alters 74 packages: on
  8 Dec `flatpak_flatpak_package.py` was killed at 60.0s inside that pass, and the
  pair's Ubuntu passes already measured 27.6-33.7s on 5 Dec, past half the default
  budget. (`modules/flatpak/install.py` stays at the default -- run standalone it is
  the idempotent no-op once its own examples have installed the closure.)
- A **timeout-killed script is UNCLASSIFIED, not a failure**: solo re-run it
  at 300s before it enters the report tally.
- **A kill leaves the remote transaction running, and a process group does NOT
  reap it.** `start_new_session=True` + `killpg(SIGKILL)` on timeout kills only
  the *local* Python child and its `ssh` client; the package transaction that
  child had already handed to the remote host keeps running **detached** (closing
  the SSH channel does not stop a backgrounded remote `apt-get`/`dnf`). That
  orphan then holds the host's `dpkg`/`rpm` lock, and every *later* serial script
  that touches the package manager on the same host falsely fails on
  `E: Could not get lock /var/lib/dpkg/lock-frontend. It is held by process NNNN`
  (9 Dec: `incus/incus_ensure_instance.py` was killed at its 60s budget while
  `apt-get install incus incus-client`, and that orphan then falsely failed the
  8 remaining `incus` rows plus `npm`, `pnpm`, `podman`, `quadlet`, `pip`,
  `pam_u2f_install`, `rustup` and `solr` -- ~35 rows total -- all of which the
  holder's package name (`install incus incus-client`) proved were my own
  orphans, not a concurrent agent). **Prefer the local process group** (it still
  reaps the child and its `ssh` so the log flushes), then take these two further
  steps that the process group cannot do for you:
  - **Reap the remote side after any install-killing timeout**: for each host the
    killed script was installing on, `ssh` in and terminate the *specific* orphan
    by exact name (`pgrep -x apt-get` / `-x apt` / `-x dpkg` / `-x dnf` /
    `-x microdnf` -- never a broad substring pattern, which self-matches the
    probe), then confirm the lock is free (`fuser /var/lib/dpkg/lock-frontend`
    empty). If you would rather not kill, gate the *next* launch on that host's
    lock table being clear (poll `fuser`/`pgrep -x`, bounded) so the orphan drains
    on its own first.
  - **Prevent the kill in the first place** by giving install-heavy scripts the
    300s budget -- every first-run `provision_*.py` and every example that drives
    a large package install (`incus`, `docker`, `docker_compose_v2`, `go`,
    `kubernetes`, `logstash`, `elasticsearch*`, `solr`, `rustup`, `podman`,
    `quadlet`, `npm`, `pnpm`) belongs in the known-slow set, since a budget that
    kills mid-install is what manufactures the cascade.
- **A row that dies on `Could not get lock … held by process NNNN` whose holder
  package matches a just-killed script's install target is UNCLASSIFIED, not a
  failure**: it is a self-inflicted orphan. Cluster the whole victim set by the
  shared lock string, run them in a **lock-gated re-run** (wait until no remote
  `apt-get`/`dnf`/`dpkg` transaction exists before the first row), and fold only
  that pass's verdicts. Never publish a ❌ for a row whose only error is the lock
  string, and never blame a concurrent session until a full-width
  `COLUMNS=250 ps -eo pid,ppid,etime,args` shows a foreign driver -- default-width
  `ps` truncates the identifying cmdlines and a bracket-pattern grep self-matches
  on path literals like `/var/lib/dpkg/lock-frontend`, so an empty probe does not
  prove the fleet is uncontended. (Earlier: the `roles/daemonize.py` and
  `roles/java.py` kills held `ubuntu26`'s lock and falsely failed `datadog`,
  `docker`, `elasticsearch`, `elasticsearch_curator`, `git` and `kibana` -- all six
  passed solo.)
- Extend the table from evidence whenever a sweep shows a pass above ~40s or a
  fresh timeout; record the measured seconds in the report.

## Deprovisioning semantics

Any directory may carry its own boundary teardown -- `examples/modules/<dir>/`
(the rule's origin: `examples/modules/caddy/deprovision_caddy.py` mirrors
`deploy_caddy.py`), and the article and script trees too
(`examples/articles/website/deprovision_website.py`,
`examples/modules/systemd/deprovision_systemd.py`):

- Imports the provisioner's package/repo/user constants from the sibling
  module so the reversal set is exactly the install set, and reverses **all**
  its action kinds: fixtures and seeded files first (they need the server),
  then plugin/unit removals, then stop+disable services, then package removals
  (`*.packages present=False`; apt may pass `purge=True`), then repository and
  keyring files, then user/group grants and shell side-effects (`/snap`
  symlink, PATH wrappers, `~/.rustup` trees, loopback pool images).
- Removes only what *its own directory* installed. A directory that started a
  daemon other examples also restart -- the systemd directory's Apache, the
  article's application tree -- stops and disables it but leaves the package
  installed, because purging a daemon another directory may still need takes
  the host below its pre-sweep state.
- Removal of a name the host never had is a fact-gated no-op, so deprovision
  needs no distro-major probe: the union of every name any branch of the
  provisioner could install goes in one tuple.
- **Tool-presence barrier first:** when the teardown drives a CLI its own
  provisioner installed, open on a `Which("<tool>")`-style read and return when it
  answers ``None`` -- after the package pass the binary is gone, so a re-run would
  otherwise report `command not found` instead of "already clean". Order the
  remaining reads the same way: a listing command that exits non-zero for an
  absent fixture (`lxc-snapshot -L` for a container that does not exist) must be
  preceded by the existence read that gates on it.
- **Fact parsers swallow empty-listing sentinels.** `lxc-snapshot -L` prints the
  literal line `No snapshots` with exit 0, so a parser that takes the first word
  invents a snapshot named `No` and turns "nothing to drop" into a doomed
  destroy. Check every fact parse against the real CLI's nothing-to-report output,
  not just the populated one.
- **Carrier order is the boundary's job.** A teardown may assume what its own
  directory provisioned is still installed (`pnpm` needs `npm`), which holds only
  because each directory is torn down at its own boundary. Running the whole
  `deprovision_*` set as one alphabetical batch breaks it (`deprovision_npm` sorts
  before `deprovision_pnpm`); such an rc=1 is a runner artifact -- restore the
  carrier with its own `provision_*.py` and re-run the teardown, which is then
  expected to converge.
- **Base-image exception:** packages every demo image ships (evidence: AlmaLinux
  install-time of the image build) -- `util-linux`, `procps`, `curl`, the
  `gnupg` pair, the core `python3` -- are documented and KEPT; removing them is
  a change the provisioner never made and would drag core dependents. Check the
  same stamp on **every name a teardown passes to `*.packages present=False`**:
  a name the provisioner installs that the image already shipped still counts as
  pre-existing. Removals cascade -- a named package that orphans its own
  dependencies takes them with it (the December `undo_samba` named
  `samba-common`, installed with the image, and lost `samba-core-libs`,
  `samba-ndr-libs`, `sssd-common`, `sssd-kcm` and `sssd-krb5-common` with it,
  which had to be reinstalled).
  Preview the real set with `dnf remove --assumeno <names>` before applying.
- **Newer state than the sweep is held, not reversed.** Compare the install-time
  of each removal candidate against the sweep's own transaction window
  (`dnf history list`): a package another session installed after the sweep
  finished -- and any service re-provisioned in that window -- is live state, so
  the teardown is judged and reported as held rather than run.
- Idempotent and safe to re-run: converged-clean hosts plan no requests, and a
  second run of a finished teardown exits 0 (see the tool-presence barrier above).

## The port-80 invariant

Between two directories, nothing may be listening on port `80`. Issue #107's
class A residue was exactly that: the website article starts nginx and the
systemd directory restarts Apache, and every later script that binds or waits
on `:80` (`modules/server/server_op_wait.py`, `server_wait_host.py`,
`server_wait_url.py`, anything that starts a second server) then dies on
`could not bind to address [::]:80`.

Whichever directory put a server on `:80` owns taking it down, at whichever
boundary is right for it:

- `examples/articles/website/` installs nginx and so purges it, at a
  `deprovision_website.py` boundary.
- `examples/modules/systemd/` only starts the Apache unit
  (`deprovision_systemd.py`: stop+disable, plus the drop-in the directory
  wrote; no package transaction).
- `examples/modules/caddy/` and `examples/modules/server/` already free the
  port through their existing deprovisioners.
- `examples/actions/` installs nginx through `deploy_action_deploy.py`, so
  `deprovision_actions.py` stops+disables the unit, deletes the staged `/tmp`
  payload and hands the install set back.
- `examples/demonstrations/composition/` *starts* nginx -- `handler_restart.py`
  has `Install demo config` in `NOTIFYING`, so its handler runs
  `systemd.service(running=True)` on a package that was only installed -- so
  `deprovision_composition.py` takes the unit down, then the drop-in, the staged
  file and the package.
- `examples/roles/` has no boundary script, so its web-serving roles take the
  unit down inside their own undo pass -- `apache.py`, `composing_roles.py`,
  `php.py`, `php_mysql.py`, `php_pgsql.py`, `php_memcached.py`, `php_redis.py`,
  `php_xdebug.py`, `php_pecl.py`, `apache_php_fpm.py` and `passenger.py` each end
  with a `systemd.service(running=False, enabled=False)` request naming the unit
  their own role resolves (`apache2`/`httpd`, `nginx` in `passenger.py`), after
  any config restore pass (the restore's own handler restart would otherwise put
  the unit back on `:80`). `php_pecl.py` is the exception that names the units in
  a literal map: its role has no webserver variable and no handler, so there the
  request is the directory-wide guarantee rather than a reversal. The package is
  never purged by these passes -- only the daemon the demo's handler started is
  stopped.

When a sweep's residue check finds `:80` occupied, attribute it to the last
directory that ran and fix the owning teardown rather than adding a global
cleanup step.

## Roles differ: self-undo, no directory deprovisioner

`examples/roles/*` has **no** `deprovision_*.py`. Each role example undoes the
role it demonstrates inside its own `main()`, either by running the role again
with restoring parameters (the exemplar: `examples/roles/apache.py` re-runs
`roles.apache` with `RESTORE_OVERRIDES = {"listen_port": 80, "vhosts": ()}`
from a `finally`, so an interrupted run still hands port 80 back) or by
yielding explicit undo requests for what the demo changed (drop created
users/databases, remove added repo files, stop+disable started units, delete
staged files). The undo pass must be armed in a `finally` after the inventory
validates, must filter to the families the demo touched, and a failed undo
exits non-zero without masking the demo result. Because a restoring role pass
ends in a handler restart, a role that owns a unit on `:80` follows the restore
with a second, plain `run` pass that stops and disables the unit -- see the
invariant above.

**Drive `undo_demo`, not just the undo deploy.** Half the examples have more than
one stage in that coroutine: a rerun of the role with inverse variables (the
`github_users` account pass, `swap`/`systemd`/`users`' restoring `run_waves`) or a
`gather_action` act for a read the library cannot gate (the SELinux
`semanage permissive -d` of `docker`, `kubernetes`, `zabbix_agent`). A reviewer
that finds the module-level `undo_*` deploy and runs only it reports success while
leaving the account, the domain or the unit behind. Two traps when wrapping a
deploy for inspection: iterate it with a plain `for`, and every
`home = yield fact(...)` receives `None` (forward the driver's sent value with
`gen.send()`); and dropping a built request needs the
`_RequestCounter.dropped` charge `compose(..., dedupe=True)` uses, or the driver
raises `DeployRequestError` for the request you meant to hold.

## After the sweep

1. Solo re-run every 124-killed script at 300s and re-tally.
2. Host residue check: `ls /etc/yum.repos.d`, new RPMs by install-time,
   listening ports -- anything left is a deprovision gap: fix or file it.
3. Report per-directory pass/fail/timeout counts, cluster failures by their
   shared upstream error string, and attribute environment classes only after
   re-probing egress (firewall residue has masqueraded as an outage).
4. Post a final verdict comment to the sweep issue ticket: totals per directory,
   the residue-check findings, and a pointer to the refreshed matrix page. Any
   observation not already carried in the ticket (posted mid-sweep as it was
   found) is added now; the ticket is closed only when every recorded problem
   has a fix or a follow-up issue.
5. Rewrite `docs/matrix.md` from this run so its tables reflect the current state
   (see **Keeping `docs/matrix.md` current** below).

## Keeping `docs/matrix.md` current

`docs/matrix.md` (published as the "Test Matrix" page) is the standing record of
the last full sweep. A sweep is **not finished until its tables are rewritten from
this run** -- the document is strictly headings and tables, no prose or per-section
captions, so update the cells and their tallies, not commentary.

Its shape, top to bottom:

- Provenance table (under the `# Example Test Matrix` title): `Examples swept`,
  `Corpus`, `Result`, `Hosts`, `Verdicts`, `Per-host detail`, `Example names`,
  `Roles re-sweep`. Refresh the counts to this sweep's totals and point
  `Verdicts`/`Per-host detail` at the current `.cache/sweep/...` paths.
- `## Legend`: the ✅ / ❌ / 🕒 / ⚠️ / (blank) cell markers. The empty cell is a
  family or state guard (`when=is_redhat`-style family clause, or the example's
  own eligibility / unsuitable-state skip), not a result. ⚠️ marks an **egress
  skip** -- the preflight found the host has no WAN egress and the example is
  download-based, so the run did not actually exercise the fetch; it is neither
  a pass nor a failure, and any host that fails preflight (c) contributes ⚠️
  cells for every download-based row rather than silent ✅s.
- `## Tested operating systems`: one row per host -- Column label, Host, Observed
  distribution, Family. Column labels come from the sweep's own
  `server.LinuxDistribution` capture, never from the (drifting) host name.
- `## Column totals`: the per-column and per-family ✅ / ❌ / 🕒 / ⚠️ / guarded counts.
- `## Matrix`: one `### examples/<dir>` section per example directory the sweep
  walked -- `actions`, each `articles/<name>`, each `demonstrations/<name>`, each
  `modules/<name>`, and `roles` -- and one row per example script, one column per
  OS tested, each cell the marker for that run. Row links point at the file on
  `main` (`https://github.com/kimjarvis/reemote/blob/main/<relpath>`).
- `### examples/roles` also carries a `Cause | Examples | Hosts` table grouping its
  failures.
- `## Where the failures point at an OS`: an `OS implicated | examples` count table
  and a per-example `Example | OS implicated in its log` table, filled only from the
  logs that name a host or distribution.
- `## Limits of this capture`: the quiet-rows `Example | Outcome | when guards`
  table.

Procedure after each full sweep:

1. Rebuild every table from THIS run's `results.txt` and `logs/` (after the solo
   300s re-runs of the timeout-killed scripts), so nothing is carried over from the
   previous capture. Regenerate the matrix rows from the actual `examples/**/*.py`
   set -- add rows for examples added since the last sweep, delete rows for removed
   ones -- keeping one row per script and one column per OS tested.
2. Mark cells honestly: ✅ passed, ❌ failed, 🕒 still running when its 300s budget
   expired, ⚠️ where the preflight flagged the host as having no WAN egress and
   the example is download-based, blank where a guard took the host out
   (`when=is_redhat`-style family guard, or the example's own eligibility /
   unsuitable-state skip).

   A ❌ / 🕒 is attributed **per OS, never to the whole row**. One script drives the
   full roster and reports a single exit status, but the run aborts at the first
   host fault, so the other columns were simply never reached. Claim the fault only
   for the host(s) whose own log line carries it -- the line the sweep log names
   (the `named` set the `Where the failures point at an OS` table is built from) --
   and leave every sibling the run never reached **blank**, not crossed out. A
   failure on one OS (e.g. the alpine325-only podman overlay error, issue #131) must
   never turn every column of that row into a ❌; when the log names no specific
   host, blank the whole row rather than spreading the row verdict across it.
3. Reconcile the derived tables against the matrix so the numbers agree: the
   provenance `Result` / `Examples swept`, the `## Column totals`, and the
   `Where the failures point at an OS` tallies must all be recomputed from the same
   cells. A mismatch means a table was left stale -- fix it before finishing.
4. If the inventory changed hosts or releases since the last capture, update
   `## Tested operating systems` and every matrix table's column header together.
   When one section is re-swept on a different roster (as `examples/roles` has
   been), give it its own column header and note the roster in the provenance
   table rather than bending it to the page-wide one.
5. Confirm no row links a script absent from `main`; a dead link means the row is
   stale.
6. Never reintroduce prose, explanation or per-section count captions -- the page
   stays headings and tables only.
