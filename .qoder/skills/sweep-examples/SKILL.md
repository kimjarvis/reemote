---
name: sweep-examples
description: Run the live example sweep against the demo hosts directory by directory -- either a full sweep of every *.py under examples/, or a partial sweep restricted to an operator-supplied list of directories. Runs after a per-host preflight that verifies connectivity, package-lock state, and outbound egress for every entry in inventory.json, and rebuilds all the hosts via scripts/reinitilize_hosts.py --apply when leaving a directory (a destructive whole-fleet VM wipe budgeted at 30 minutes) followed by a bounded WaitForConnection readiness gate before the next directory starts, a 60-second default per-script timeout and a 300-second budget for known-slow scripts. Requires an open GitHub issue ticket for the sweep; new problems are recorded to the ticket as they are observed, event-driven -- an update is posted only when the sweep has found something new to report, never on a fixed schedule. Use when asked to sweep, re-sweep, or re-run examples (all of them, or a named set of directories) on a host or branch, to clean sweep residue off the demo host, or to refresh the docs/matrix.md test matrix after a sweep (handled by the update-test-matrix skill). A full sweep runs every *.py under examples/ across all four trees (articles, core, modules, roles); never runs the directories' deprovision_* scripts. In examples/modules/uv every inventory-taking script runs with --inventory inventory.json, provision_uv.py --inventory inventory.json --present True runs first, and provision_uv.py --inventory inventory.json --present False is the directory's teardown. The same sequence applies to examples/modules/flatpak with provision_flatpak.py and examples/modules/snap with provision_snap.py. The same sequence applies to examples/core/waves with provision_waves.py, whose both directions are read-only: --present True preflights connectivity and family resolution per host and fails on surviving demo artifact residue, --present False verifies after the sweep that nothing survived. The same sequence applies to examples/core/privilege with provision_privilege.py, whose --present True installs the escalation tooling (sudo plus a root sudoers drop-in on Alpine, doas and its grant on Ubuntu) and the REEMOTE_SU_PASSWORD-carrying reemote_su_demo account, and --present False removes them again.
---

# Sweeping the examples with per-directory teardown

The sweep runs in one of two modes. A **full sweep** is the default: the corpus is
every `*.py` under `examples/` -- all four
top-level trees (`articles`, `core`, `modules`, `roles`) with
no tree treated as optional; the only files not run are non-program assets staged
into a container (e.g. an application runtime), never an example script. A
**partial sweep** runs exactly the directories the operator supplies -- verification
after a fix ("sweep these directories") is the normal trigger. A partial sweep
keeps every other contract unchanged (preflight of the whole roster, the
per-directory boundary reset and readiness gate, budgets, heartbeat, ticket
reporting); it only narrows the walk. Its results fold into the matching
`docs/matrix.md` sections and must never be published as the full matrix.
Scripts run as real subprocesses
against the hosts in `inventory.json` (re-read it fresh every session -- the
addresses drift). Each directory finishes with a **destructive re-initialization
boundary**: **when leaving a directory, run the boundary reset**
`scripts/reinitilize_hosts.py --apply`, which wipes and rebuilds **all** the
hosts in `inventory.json` from their templates -- after its last example has reported.
This is a whole-fleet VM teardown, not a package reversal: the destroy phase clears
each guest's pinned VMID (111-117) and the run re-clones every one from its template,
erasing all in-guest state on all seven hosts -- including any concurrent session's
work -- and must only run with explicit operator approval. The directories' own `deprovision_*.py`
scripts are **not** run at the boundary (see **Deprovisioning semantics** below); they
are neither imported nor awaited by examples, and this sweep never calls them. Rebuilding
the whole roster is what re-establishes the port-80 invariant below. Because the reset
returns as soon as it has issued `qm start`, **not** when the guests are usable, every
boundary is then followed by a **readiness gate** -- `WaitForConnection` across every
inventory host -- before the next directory's first script runs (see **Directory walk**).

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
3. Children run `[.venv/bin/python, "-u", script, ...args]` with `cwd=ROOT` so a
   killed child leaves a non-empty log. Pass each script's required flags: every
   inventory-taking script under `examples/modules/uv`,
   `examples/modules/flatpak`, `examples/modules/snap`,
   `examples/core/waves` and `examples/core/privilege` requires
   `--inventory inventory.json`, and each directory's provisioner additionally
   requires `-p`/`--present` (`True` to provision, `False` to tear down). The
   privilege directory also needs `REEMOTE_SU_PASSWORD` exported in the runner
   environment: the provisioner reads it to set the su demo account's password,
   and `privilege_su.py` / `privilege_combined.py` exit non-zero naming the
   variable when it is unset.

## Directory walk

For a **full sweep**, order the top-level trees so the sweep reaches the whole corpus: `examples/modules/*`
(alphabetical, but `firewalld` and `selinux` deferred to the end of the modules
phase), then `examples/core/*`, `examples/articles/*`,
`examples/roles` **last**, with `examples/roles/firewall.py` the absolute
final script (historical SSH lock-out; probe egress right after it). This ordering
enumerates every tree under `examples/` exactly once -- a run that stops before
`examples/roles`, or that skips any directory, is a partial sweep and must not be
recorded as the full matrix.

For a **partial sweep**, walk only the supplied directories, in the full sweep's
canonical order (modules alphabetical with `firewalld`/`selinux` deferred, then
core, then articles, then roles), skipping nothing inside a listed directory and adding
nothing outside it. When a listed directory is article-script-heavy and its scripts
are apply-gated, launch each script with the flags that make it exercise the hosts
(`--apply`, plus a dedicated `--inventory` file where the article needs a tagged
fleet) -- a preview-only run ends in the "Preview only; pass --apply" banner,
proves nothing about the operation under test, and must not be published as a green
cell. The boundary reset and readiness gate still follow every directory, including
the last one, so the fleet ends clean.

**Obtaining the narrative order for article directories.** An `examples/articles/<name>/`
directory is one article's pipeline, not a bag of independent scripts: a name-sorted
walk can drive a later step against state an earlier step never created (enroll agents
before `provision`, ban before `install`+`configure`, tear down in the middle) and
manufacture failures that say nothing about the code. Derive the intended order from
the article itself before building the plan:

- Read the matching `docs/articles/<name>.md` and take the scripts out in the sequence
  its command blocks show them -- a tutorial runs `install` before `configure` before
  the enforcement step, and repeats an undo script around a risky one (the pam_u2f
  quickstart brackets `restart_sshd --apply` between two `rollback --apply` passes).
- Read each script's module docstring: it names its own preconditions ("Run the
  configure example first", "Finish a live test with the unban command") and carries
  the canonical `Run it with` invocation.
- Take the flags from the argument surfaces in the same pass: apply-gated scripts need
  `--apply`; a reversal may need an extra flag a single alphabetical pass would miss
  (`crowdsec_decisions.py --remove`); a safety acknowledgement is required for apply
  (`crowdsec_bouncers.py --apply --ack-firewall`); a required input may live outside
  the repo (`crowdsec_provision.py --repo-key <armored key>`); a shared-tagged inventory
  may be mandatory where the root `inventory.json` has no tags (`--inventory
  inventory1.json` -- else the loader prints NO_FLEET and every "pass" is vacuous);
  and a step the article only ever previews (a real-key 2FA enrolment that would lock
  the operator out of SSH) must stay preview-only.
- Run a directory's own narrative cleanup (`*_cleanup.py`, and in
  `examples/modules/uv` / `examples/modules/flatpak` / `examples/modules/snap` /
  `examples/core/waves` / `examples/core/privilege` the merged provisioners'
  `provision_uv.py --inventory
  inventory.json --present False` / `provision_flatpak.py --inventory
  inventory.json --present False` / `provision_snap.py --inventory
  inventory.json --present False` / `provision_waves.py --inventory
  inventory.json --present False` / `provision_privilege.py --inventory
  inventory.json --present False`) last inside
  its directory, not in alphabetical position. `*_deprovision.py` scripts stay
  skipped (see step 2 below).
- If neither the article page nor the docstrings state an order, fall back to sorting
  by name. Record the derived order (script, flags) in the run's `plan.txt` so a
  later reader can tell a narrative pass from an alphabetical one.

Within one directory, in order:

1. Every `*.py` except `deprovision_*` (and `__pycache__`), sorted by name -- except
   in `examples/articles/*` directories, where the scripts run in the narrative order
   derived above, and in `examples/modules/uv`, `examples/modules/flatpak`,
   `examples/modules/snap`, `examples/core/waves` and `examples/core/privilege`,
   which run their provisioners with required flags (below). `provision_*.py`
   helpers stay in this set where examples still await them; the uv, flatpak,
   snap, waves and privilege examples no longer await provisioning inline.
   **`examples/modules/uv` sequence.** Run
   `provision_uv.py --inventory inventory.json --present True` first to install the
   supporting `uv` tool on the bare hosts. Then run every other example `*.py` in the
   directory (excluding `provision_uv.py` and `__pycache__`) sorted by name --
   each with `--inventory inventory.json`. Run
   `provision_uv.py --inventory inventory.json --present False` last inside the
   directory as its teardown, uninstalling uv and reversing the installer and PATH
   links the provisioner added. Do not omit the flags: a bare uv script exits 2, and
   a sweep must never run the provisioner without `--inventory`/`--present`.
   **`examples/modules/flatpak` sequence.** Run
   `provision_flatpak.py --inventory inventory.json --present True` first to install
   the supporting `flatpak` package and `flathub` remote on the Ubuntu and RedHat
   hosts. Then run every other example `*.py` in the directory (excluding
   `provision_flatpak.py` and `__pycache__`) sorted by name -- each with
   `--inventory inventory.json`. Run
   `provision_flatpak.py --inventory inventory.json --present False` last inside
   the directory as its teardown, removing the `flathub` remote and uninstalling
   flatpak. Do not omit the flags: a bare flatpak script exits 2, and a sweep must
   never run the provisioner without `--inventory`/`--present`.
   **`examples/modules/snap` sequence.** Run
   `provision_snap.py --inventory inventory.json --present True` first to install
   and enable snapd on the RedHat hosts (EPEL `epel-release` then `snapd`,
   `snapd`/`snapd.socket` enabled and the `/snap` symlink created); the Ubuntu
   hosts already ship snapd and the Alpine hosts are skipped as unsupported. Then
   run every other example `*.py` in the directory (excluding
   `provision_snap.py` and `__pycache__`) sorted by name -- each with
   `--inventory inventory.json`. Run
   `provision_snap.py --inventory inventory.json --present False` last inside
   the directory as its teardown, stopping and disabling the units, removing
   `snapd` and `epel-release` and removing the `/snap` symlink. Do not omit the
   flags: a bare snap script exits 2, and a sweep must never run the provisioner
   without `--inventory`/`--present`.
   **`examples/core/waves` sequence.** Run
   `provision_waves.py --inventory inventory.json --present True` first: the
   wave examples install their own demo packages (`nginx`, `jq`) and undo them
   in their own cleanup deploys, so the provisioner installs nothing -- it
   preflights connectivity and family resolution per host and fails on demo
   artifact residue from an earlier run. Then run every other example `*.py`
   in the directory (excluding `provision_waves.py` and `__pycache__`) sorted
   by name -- each with `--inventory inventory.json`. Run
   `provision_waves.py --inventory inventory.json --present False` last inside
   the directory as its teardown, failing if any demo artifact survived. Do
   not omit the flags: a bare waves script exits 2, and a sweep must never run
   the provisioner without `--inventory`/`--present`.
   **`examples/core/privilege` sequence.** Export `REEMOTE_SU_PASSWORD`
   first: the provisioner's `--present True` sets that password on the
   `reemote_su_demo` account it creates, and `privilege_su.py` /
   `privilege_combined.py` exit non-zero naming the variable when it is unset.
   Run `provision_privilege.py --inventory inventory.json --present True` first
   to install the supporting escalation tooling: `sudo` on the two Alpine hosts
   (whose image ships none) together with the `/etc/sudoers.d/reemote-root`
   drop-in restoring root's stock sudoers grant (cloud-init replaces Alpine's
   `/etc/sudoers` without it, which breaks the doas-then-sudo chain),
   `doas` and its `/etc/doas.conf` `permit nopass` grant on the Ubuntu hosts,
   and the `reemote_su_demo` account on every family. Then run every other
   example `*.py` in the directory (excluding `provision_privilege.py` and
   `__pycache__`) sorted by name -- `privilege_combined.py`,
   `privilege_doas.py`, `privilege_su.py`, `privilege_sudo_pw.py` -- each with
   `--inventory inventory.json`. Run
   `provision_privilege.py --inventory inventory.json --present False` last
   inside the directory as its teardown, removing the account, the Alpine
   sudoers drop-in and sudo, and Ubuntu's doas grant, package and `opendoas`
   orphan. Do not omit the flags: a bare privilege script exits 2, and a sweep
   must never run the provisioner without `--inventory`/`--present`. Each
   example installs its own vehicle (`nano` plus `/etc/reemote-privilege-demo`,
   or markers in the account's home) and undoes it in its own `finally`
   cleanup, so the directory leaves no example residue.
2. Then the boundary teardown: `scripts/reinitilize_hosts.py --apply` once,
   which destroys each guest at its pinned VMID and rebuilds every host in
   `inventory.json` from its template. This is a destructive whole-fleet VM reset on a
   30-minute budget and needs operator approval. The directory's own `deprovision_*.py`
   scripts are skipped -- they are never run; for uv, flatpak, snap, waves and
   privilege, the `--present False` teardown above is a separate script run
   before this boundary, not a `deprovision_*.py`.
3. Then the **readiness gate**, before the next directory's first script. The reset only
   guarantees `qm start` was issued, so wait for the fleet to answer SSH again with
   `await gather_action(hosts, WaitForConnection, timeout=300, retry=5)` over
   `hosts = [Host.from_inventory(entry) for entry in <fresh inventory.json>]` (no `tags=`,
   so every host is selected). Run it **in the runner process**, never inside a deploy --
   `gather_action` raises `ActionInDeployError` there. The await is the barrier: it returns
   only once every host has completed a full `Host.connect` handshake, each polled
   concurrently on its own budget, and success carries no value (the mapping key is the
   signal). Measured 11 Dec: **0 of 7** guests answer at the boundary's exit, the EL and
   Ubuntu ones come back ~10-20s later and the **two Alpine guests last at ~80s** --
   full-fleet readiness is **~2 minutes**. Log it as its own results line named
   `wait_for_connection` so a slow boundary is attributable.

   Do **not** substitute a fixed sleep, and do not let the next directory discover the
   problem: without the gate every row of that directory falsely fails with
   `SSH connectivity error on N hosts`, because one example drives the whole roster and
   `run()` aborts at the first host that will not connect (11 Dec: all six `crontab` rows
   failed this way, then passed 6/6 unchanged once the fleet settled -- and the failing
   host set *shrank* across consecutive rows, which is the race's signature). Rows that
   failed only on that connectivity string while the fleet was still booting are
   **UNCLASSIFIED, not failures** -- re-run them once the gate passes and fold only that
   pass's verdicts, exactly as the timeout-killed rule below does; never publish them as ❌.
   A `ConnectionTimeoutError` after 300s means a guest never came back: **halt the sweep**
   rather than running against a partial roster (the hard-abort rule for preflight (a)
   applies unchanged), and recover the single guest with
   `scripts/reinitilize_hosts.py --apply --guest <name>`.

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
rule below) -- except while the boundary reset or the readiness gate is running, both of
which legitimately exceed two minutes (measured 11 Dec: 190.5s and ~120s). The heartbeat
also covers the preflight batch in **Before launching** and the **readiness gate** in
step 3 above, so a slow SSH or a hanging egress probe on one of the seven inventory hosts
is visible as a stalled heartbeat rather than silence.

## Timeout policy

- **Default 60s** per script.
- **30m (1800s)** for the boundary `scripts/reinitilize_hosts.py --apply` -- it wipes
  and re-clones every guest, which runs many minutes and cannot fit the example budget;
  a timeout-kill here strands the fleet half-rebuilt. A genuine boundary measures
  ~190-200s; a ~12s pass did nothing (it was the dry preview).
- **300s for the post-boundary readiness gate**, as `WaitForConnection`'s own per-host
  `timeout=` (it runs in-process, so it is not a subprocess budget). That is ~2.5x the
  measured ~2-minute recovery, and it is deliberately not wider: a gate that expires names
  a guest that never came back, which is a host fault to halt on and file, not a slow
  script to re-tally.
- **300s** for the known-slow set (measured: last full sweep's timeouts and
  its passes above 40s) -- plus:
  `modules/cargo/cargo_packages.py`, `modules/cargo/cargo_cache_clean.py` (91.4s on a
  freshly rebuilt roster against 4.1s on a warm host, measured 11 Dec -- the example awaits
  its own `provision_cargo` inline, so the first directory after a boundary reset pays the
  real install inside its own budget), `modules/lxd/lxd_container.py`,
  `modules/snap/snap_package.py`, `modules/firewalld/firewalld_service.py`,
  `modules/zfs/provision_zfs.py`, `modules/dnf/dnf_group.py`,
  `modules/fail2ban/ensure_ip_banned.py`, `modules/uv/uv_packages_venv.py`,
  `modules/firewalld/firewalld_firewalld_zones.py`, `roles/clamav.py`,
  `roles/elasticsearch.py`, `roles/rustup.py`,
  `roles/ssh_chroot_jail.py`, the five `roles/` installs measured above 40s on
  7 Dec (`roles/kubernetes.py` 206.8s, `roles/kibana.py` 120.8s, `roles/docker.py`
  84.2s, `roles/security.py` 68.8s, `roles/datadog.py` 52.1s), and the first-run
  provisioning helpers that
  pull large packages (`modules/mysql/provision_mysql.py`,
  `modules/crowdsec/provision_crowdsec.py`, `modules/incus/provision_incus.py`,
  `modules/uv/provision_uv.py`, `modules/flatpak/provision_flatpak.py`,
  `core/privilege/provision_privilege.py` (cold Ubuntu `opendoas` +
  `core/privilege`'s Alpine `sudo` apk install and account setup) and
  `modules/snap/provision_snap.py` when run with `--inventory inventory.json
  --present True` -- the flatpak cold EL9 `dnf install flatpak` alters 74
  packages, and on 8 Dec the old in-example provisioning pass was killed at
  60.0s; the snap helper's cold RedHat `epel-release` + `snapd` install plus
  unit bring-up belongs in the same budget with `modules/snap/snap_package.py`).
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
    300s budget -- every first-run `provision_*.py` (for uv, flatpak, snap and
    privilege, the explicit `provision_uv.py` / `provision_flatpak.py` /
    `provision_snap.py` / `provision_privilege.py --inventory inventory.json
    --present True` rows) and every
    example that drives a large package install (`incus`, `docker`,
    `docker_compose_v2`, `go`, `kubernetes`, `elasticsearch`, `solr`, `rustup`,
    `podman`, `quadlet`, `npm`, `pnpm`) belongs in the known-slow set, since a
    budget that kills mid-install is what manufactures the cascade.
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
  `docker`, `elasticsearch`, `git` and `kibana` -- all five
  passed solo.)
- Extend the table from evidence whenever a sweep shows a pass above ~40s or a
  fresh timeout; record the measured seconds in the report. Readings taken on a **warm**
  host are optimistic once the boundary really resets the fleet: a row that installed
  nothing because a previous sweep left the package behind can be 20x slower as the first
  row after a rebuild, so re-measure the directories that follow a boundary rather than
  inheriting the old figures.

## Deprovisioning semantics

The directory-boundary teardown is **not** the directories' own `deprovision_*.py`
scripts, nor (in `examples/modules/uv`, `examples/modules/flatpak`,
`examples/modules/snap`, `examples/core/waves` and `examples/core/privilege`)
the merged provisioners'
`provision_uv.py --inventory inventory.json --present False` /
`provision_flatpak.py --inventory inventory.json --present False` /
`provision_snap.py --inventory inventory.json --present False` /
`provision_waves.py --inventory inventory.json --present False` /
`provision_privilege.py --inventory inventory.json --present False` teardown, which
runs last inside that directory before the
boundary. When leaving a directory -- after
its last example has reported -- run `scripts/reinitilize_hosts.py --apply`, which
rebuilds the whole demo fleet on the Proxmox node: the destroy phase clears each
guest's pinned VMID, then the run re-clones every one from its template, grows
each boot disk to 32G and starts it,
returning all seven hosts to a clean baseline before the next directory runs:

- **This is a destructive whole-fleet wipe, run once per directory.** It tears down the
  running demo guests and rebuilds them from scratch, so *every* in-guest change is
  erased on *all* seven hosts at *every* boundary -- package installs, services, files,
  other-family residue, and any concurrent session's host state. It is far heavier than
  a package-level `deprovision_*.py` and must never run without explicit operator
  approval.
- Invoke it as a subprocess like any other sweep script
  (`[.venv/bin/python, "-u", "scripts/reinitilize_hosts.py", "--apply"]` with
  `cwd=ROOT`), on the boundary's dedicated **30m (1800s)** budget (see **Timeout
  policy**), and write one results line for it (name `reinitilize_hosts`) so the ticket
  can attribute a failed rebuild to the directory being left. Give each boundary's **log
  file a distinct name** (`reinitilize_hosts_boundary_<n>`): two runs writing one path
  opened `"w"` means the later boundary erases the earlier one's destroy/clone evidence
  (measured 11 Dec).
- **Only `--apply` is required, and it is destructive.** Without `--apply` the script is
  a dry `qm` preview that prints "Preview only; pass --apply..." and changes nothing --
  a restricted 11 Dec cargo→crontab sweep proved a bare invocation leaves every host
  byte-identical. With `--apply` the destroy phase clears every selected guest's pinned
  VMID (111-117) with `qm destroy --purge` before the clone phase re-clones it, so a
  plain `--apply` is a genuine rebuild; there is no separate `--reset` flag any more.
- **The script drives the node, not `inventory.json` directly.** Its own inventory is the
  hard-coded Proxmox node entry; `inventory.json` only describes the guests it builds. A
  failure on the node aborts the boundary for the whole fleet, not one host.
- **Verify the rebuild actually ran.** The destroy phase emits one
  `Destroy VM <vmid> (<name>)` request per guest ahead of the clone phase. An `--apply`
  pass that still reports zero changes means the destroy did not land and the next
  directory runs on un-reset hosts -- read the rebuild's own log for the destroy,
  clone, grow and start lines rather than trusting the exit code, and confirm it from the
  guests too: new `boot_id`s, a reset `/proc/uptime`, and the directory's installed packages
  gone (11 Dec: `cargo`/`rustup` were `MISSING` again afterwards).
- **A reset's exit 0 means the control plane accepted the commands, not that the fleet is
  usable.** `qm start` returns while the guests are still booting, so full-fleet SSH
  readiness comes ~2 minutes later, the two Alpine guests last. That is exactly what the
  **readiness gate** (step 3 of **Directory walk**) waits for; no directory may start on
  the reset's exit code alone.
- **A timeout-kill mid-`--apply` strands the node half-rebuilt** (guests destroyed
  but not yet re-cloned). The **timeout-killed-orphan** rules apply to the node too: prefer
  the local process group, then re-run `--apply` to completion rather than
  continuing the sweep against a missing roster.
- **Do not run the `deprovision_*.py` scripts found in the directories.** They are skipped
  in the walk (not executed at the boundary, not imported or awaited by examples); the
  re-initialization rebuild is the only teardown the sweep performs at a boundary. The
  `examples/modules/uv`, `examples/modules/flatpak`, `examples/modules/snap` and
  `examples/core/privilege` provisioners' `--present False` direction is each
  directory's own narrative teardown, run last inside the directory before the
  boundary (see **Directory walk**), not a `deprovision_*.py` script.
- **The gate re-checks preflight (a) only.** A fresh boot cannot hold an orphan
  `dnf`/`apt` lock, so check (b) is moot after a boundary, and the gate does not re-probe
  egress (c) -- if a download-based row fails immediately after a boundary, re-probe egress
  before attributing it to the example. Because every guest was rebuilt, examples that
  install their own prerequisites (the `provision_*.py` helpers that examples still await
  inline, and the uv, flatpak, snap and privilege directories' explicit
  `provision_uv.py --inventory inventory.json --present True`,
  `provision_flatpak.py --inventory inventory.json --present True`,
  `provision_snap.py --inventory inventory.json --present True` and
  `provision_privilege.py --inventory inventory.json --present True` first rows) run
  against a genuinely bare box; that is expected, and a first-row failure there is
  real, not residue.
- Idempotence is *not* the goal here: unlike the old package-level deprovisioners, each
  `--apply` deliberately rebuilds the fleet again at every directory exit.

## The port-80 invariant

Between two directories, nothing may be listening on port `80`. Issue #107's
class A residue was exactly that: the website article starts nginx and the
systemd directory restarts Apache, and every later script that binds or waits
on `:80` (`modules/server/server_op_wait.py`, `server_wait_host.py`,
`server_wait_url.py`, anything that starts a second server) then dies on
`could not bind to address [::]:80`.

The boundary re-initialization owns this: `scripts/reinitilize_hosts.py --apply`
rebuilds every host from its template as the sweep leaves a directory, so nothing the
previous directory put on `:80` survives the boundary -- provided the rebuild really ran
(see the **verify** note in **Deprovisioning semantics**). The web-serving state each
directory leaves behind -- and which the re-initialization must therefore clear -- is:

- `examples/articles/website/` installs nginx, which the re-initialization removes.
- `examples/modules/systemd/` only starts the Apache unit (stop+disable, plus the
  drop-in the directory wrote; no package transaction).
- `examples/modules/caddy/` and `examples/modules/server/` start servers whose
  `:80` state the re-initialization reverts.
- `examples/core/actions/` installs nginx through `deploy_action_deploy.py`; the
  re-initialization stops+disables the unit, deletes the staged `/tmp` payload and
  hands the install set back.
- `examples/core/composition/` *starts* nginx -- `handler_restart.py`
  has `Install demo config` in `NOTIFYING`, so its handler runs
  `systemd.service(running=True)` on a package that was only installed -- so the
  re-initialization takes the unit down, then the drop-in, the staged file and the
  package.
- `examples/roles/` additionally self-undoes inside each example's own `finally`
  pass (see **Roles differ** below), with the boundary re-initialization as the
  backstop; its web-serving roles take the unit down inside their own undo pass --
  `apache.py`, `composing_roles.py`, `php.py`, `php_mysql.py`, `php_pgsql.py`,
  `php_memcached.py`, `php_redis.py`, `php_xdebug.py`, `php_pecl.py`,
  `apache_php_fpm.py` and `passenger.py` each end with a
  `systemd.service(running=False, enabled=False)` request naming the unit their own
  role resolves (`apache2`/`httpd`, `nginx` in `passenger.py`), after any config
  restore pass (the restore's own handler restart would otherwise put the unit back
  on `:80`). `php_pecl.py` is the exception that names the units in a literal map:
  its role has no webserver variable and no handler, so there the request is the
  directory-wide guarantee rather than a reversal. The package is never purged by
  these passes -- only the daemon the demo's handler started is stopped.

When a sweep's residue check finds `:80` occupied after a boundary, attribute it to
the last directory that ran and extend the re-initialization script's coverage rather
than adding a separate per-directory teardown.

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
`semanage permissive -d` of `docker` and `kubernetes`). A reviewer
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
   listening ports -- anything left after the boundary re-initialization is a
   re-initialization gap: fix or file it.
3. Report per-directory pass/fail/timeout counts, cluster failures by their
   shared upstream error string, and attribute environment classes only after
   re-probing egress (firewall residue has masqueraded as an outage).
4. Post a final verdict comment to the sweep issue ticket: totals per directory,
   the residue-check findings, and a pointer to the refreshed matrix page. Any
   observation not already carried in the ticket (posted mid-sweep as it was
   found) is added now; the ticket is closed only when every recorded problem
   has a fix or a follow-up issue.
5. Keep `docs/matrix.md` up to date via the `update-test-matrix` skill: it owns
   the page shape, per-OS cell attribution, scoped editing and validation. Do
   not hand-edit the matrix from this skill's prose.

## Keeping `docs/matrix.md` current

Defer to the `update-test-matrix` skill. After the sweep -- once the solo 300s
re-runs of timeout-killed scripts, the lock-gated re-runs of lock-cascade
victims, and any post-boundary connectivity re-runs are complete -- use that
skill to fold this run's evidence into `docs/matrix.md`. It is the single
source of truth for the current page shape, per-OS cell attribution, scoped
markdown edits, link/census validation and the strict docs build. The page is
strictly headings and tables; do not reintroduce prose, captions or removed
derived sections, and never publish a partial sweep as the full matrix.
