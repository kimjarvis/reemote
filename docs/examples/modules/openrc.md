# Module examples: openrc

Scripts under `examples/modules/openrc/` — one per fact or operation of the
[`openrc`](../../modules/openrc.md) module, plus a recipe that answers the
proposed `openrc.ensure` operation without adding library surface. See the
[Examples overview](../../examples.md) for the
shared "connects for real" warning and the error-reporting contract every
script follows.

The read-only fact-gathering examples (`openrc_openrc_status.py` reading
`OpenrcStatus`, `openrc_openrc_enabled.py` reading `OpenrcEnabled`,
`openrc_openrc_services.py` reading `OpenrcServices`,
`openrc_openrc_runlevels.py` reading `OpenrcRunlevels`,
`openrc_openrc_version.py` reading `OpenrcVersion` and
`openrc_openrc_config_file.py` reading `OpenrcConfigFile`, all over
`gather_fact`) are not rendered here — they read a single fact, and the facts
themselves are documented on the
[`openrc` module page](../../modules/openrc.md). Like the apk fact examples,
they read the inventory file named by `--inventory` (e.g. `inventory.json`),
validate it up front with `validate_inventory`, and filter the host list with
the `is_alpine` predicate *before* the fan-out, since `gather_fact` takes no
`when` parameter of its own — which also keeps the unguarded
`rc-status`/`rc-update` shells off the systemd hosts the inventory holds,
where they would fail with `CommandNotFoundError`. Each gather covers its
non-default inputs as well: `OpenrcStatus`, `OpenrcEnabled` and
`OpenrcServices` gather both `default` and the non-default `boot` runlevel,
`OpenrcRunlevels` prints the whole runlevel-to-assigned-names tree,
`OpenrcVersion` gathers both the guarded Alpine result and an unguarded
capability-probe pass across every inventory host (exercising the
`None`-on-absent `|| true` branch), and `OpenrcConfigFile` reads the real
`/etc/rc.conf` and `/etc/conf.d/crond` plus an absent path returning `None`.

The standalone `provision_openrc.py` helper keeps `SUPPORTED_FAMILIES =
("Alpine",)`: its `--present True` and `--present False` runs are explicit
no-ops because OpenRC ships with Alpine, and the examples and read-only
scripts only import its `inventory_parser` utility (never a provisioning
action). Every script takes a required `-i/--inventory` file path (e.g.
`inventory.json`), validated up front with `validate_inventory`; every
dry-then-apply example also supports `-c/--check`, which prints the plan and
stops without touching any host. The examples assume OpenRC is present, skip
every host outside the `"Alpine"` family through `when=is_alpine`, and target
every Alpine host in the inventory.

## Managing a service

The service operation: `openrc.service` manages one service along two
independent axes — `running` compares the
[`OpenrcServices`][reemote.modules.openrc.openrc.OpenrcServices] fact (the
raw state word, so a service whose process died but whose OpenRC marker
survives reads `crashed` and gets `restart` — the one place the operation
deviates from the baseline's `start`, which such a service no-ops through)
and starts/stops with `rc-service`, `enabled` compares the
[`OpenrcEnabled`][reemote.modules.openrc.openrc.OpenrcEnabled] fact and
assigns/unassigns the runlevel with `rc-update` — so one request can
converge runtime *and* boot state.

The script covers every branch, with repeated converge requests to show
idempotence across the two phases: ensure `crond` (which every stock Alpine
install ships) running and enabled in the `default` runlevel and repeat it (the apply phase
starts on the first and reports the second as a no-op through the fresh
per-step fact cache); reload a *different* service, `sshd`, with
`running=None, reloaded=True`; restart `crond` with `running=None,
restarted=True`; stop and disable `crond` in one request and repeat it; start
`crond` again with `running=True, enabled=None`, re-enable it in `default` and
repeat that; and enable it in the non-default `boot` runlevel then disable it
there again — exercising the `runlevel` argument on both branches. The reload
names `sshd` rather than `crond` because `reload` only exists where the init
script implements it: busybox's `/etc/init.d/crond` defines `depend()` and
nothing else, and OpenRC changed what asking for the missing verb costs —
Alpine 3.22 answers `crond: unknown function 'reload'` and exits 1, 3.25
accepts the call and does nothing. sshd defines `reload()` on both releases (a
`SIGHUP`, which re-reads `/etc/sshd_config` without dropping the session the
transport rides on) and is running on both, so the reload demonstrates the
verb the operation supports. Both `reloaded=True` and `restarted=True` are
gated on the service actually running: reloading or restarting a stopped
service is meaningless, so the flag yields nothing when the fact reads False
at materialization time. The baseline's arbitrary `command` option is
deliberately dropped (`server.shell` covers the rare custom rc-service verb).

A read-only snapshot taken before the deploy records whether `crond` was
running and which of the `default` and `boot` runlevels held it, as the
runlevel `rc-status` listings report them (a crond running outside both
runlevels is captured as stopped). The cleanup run in a `finally` restores that
captured state: it restores the running state first, while crond is still
assigned to `default` (`openrc.service` reads runtime state from the runlevel's
`rc-status` listing, so removing the membership first would make a still-running
crond read as stopped and leave the daemon behind), then converges both runlevel
memberships. A partial deploy that leaves crond running while unassigned is
likewise read as stopped by the runtime restore.
`rc-service`/`rc-update` write root-owned state, so the requests are flagged
`doas=True` and the driver
elevates the commands — `doas` rather than `sudo` because the Alpine host
ships no `sudo` (a `sudo rc-service` would fail with exit 127 before reaching
OpenRC), and `doas` is passwordless, so the host needs a `permit nopass` rule
in `/etc/doas.conf`.

The inventory is read from the file named by `--inventory` (e.g.
`inventory.json`), validated up front with `validate_inventory`, and every
request carries `when=is_alpine` — the request-level counterpart of the
host-list filter the fact scripts apply. The predicate reads only static
inventory data (`host.family`) and is a stable module-level function, so both
phases reach the same decision; the driver skips a rejected request without
materializing it, so on a non-OpenRC host neither the commands nor the facts
behind them run, and plan and log render
`[skipped: when guard is_alpine]` in the request's lockstep slot. The shared
inventory holds Alpine hosts alongside hosts in other families, so the run
manages crond and reloads sshd on the Alpine hosts and skips every other one.
`--check` stops after the dry plan without touching any host.

::: openrc_service
    options:
      members: []

## Assigning a service to a runlevel

The runlevel operation: `openrc.runlevel` is a reemote original with no
baseline counterpart — the baseline folds the boot assignment into
`openrc.service`'s `enabled` option, so managing an assignment *without*
touching the runtime state needs the whole service operation with
`running=None`. This standalone operation is the dedicated
runlevel-membership verb: idempotent on the `OpenrcEnabled` fact,
`enabled=True` yields `rc-update add` only when the service is not
assigned to the runlevel, `enabled=False` yields `rc-update del` only when
it is. The script exercises both directions on `crond` — the
boot-persistence half of what the service example does in one combined
request — in both the `default` and the non-default `boot` runlevel: it
assigns `crond` to `default` twice, removes it twice, assigns it back twice
(so the deploy ends with the default assignment present and no boot
assignment), then assigns it to `boot` twice and removes it from `boot`
twice. Each change is followed by a repeat so the second request is a
guaranteed no-op in the apply phase through the fresh per-step fact cache.
A read-only `OpenrcEnabled` snapshot of both runlevels is taken before the
deploy, and the cleanup run in a `finally` restores each captured membership,
so the hosts come back exactly as the sweep found them
even if the deploy fails partway or started in a different state. Like the
service example, the script reads the inventory file named by `--inventory`,
flags every request `doas=True` (the runlevel tree is root-owned) and
carries `when=is_alpine` on each request, so the run assigns on the Alpine
hosts and skips every other one; `--check` stops after the dry plan without
touching any host.

::: openrc_runlevel
    options:
      members: []

## Creating and stacking a custom runlevel

The custom-runlevel operation: `openrc.custom_runlevel` manages the
runlevel *directories themselves* under `/etc/runlevels`, where
`openrc.runlevel` only manages membership in an existing runlevel. A
runlevel is a directory of service symlinks — rc-update(8) ships no verb
that creates one — so `present=True` yields `mkdir -p` when the
[`OpenrcRunlevels`][reemote.modules.openrc.openrc.OpenrcRunlevels] fact
does not list it, and `stacked_to="default"` yields `rc-update -s add` so
entering `default` also enters the custom runlevel. Removal unstacks
first (one `rc-update -s del` per target whose list names the runlevel,
in sorted order) then `rm -rf`s the directory: rc-update(8) documents no
runlevel-deletion verb, and a bare directory delete would leave dangling
stack symlinks.

The script exercises every branch: create `async` stacked onto `default`,
repeat it as a no-op, then remove it; create an unstacked custom runlevel
(`stacked_to` left `None`), repeat it as a no-op, then remove it; and ask to
remove a runlevel that does not exist, which the operation reports as
`does not exist` with no command yielded (the absent-removal no-op branch). A
read-only `OpenrcRunlevels` snapshot records which of the example's runlevels
already existed on each host; a pre-existing runlevel is left untouched by the
deploy and by the cleanup, so the example never removes a runlevel it did not
create, while the cleanup run in a `finally` removes the runlevels the
example did create and leaves the hosts exactly as the sweep found them.

The two phases tell the story differently: the plan, computed against the
pre-deployment snapshot, shows the creation as a change, the identical second
request also as a change (prepare never sends, so its fact cache still sees
the original state), and the removal as "does not exist" — while the apply
log's fresh per-step fact cache *sees* the runlevels the earlier steps created
and unstacks and removes them. A plan is a prediction from one snapshot; the
apply phase decides each step from live state. Validation (an empty name,
stacking onto itself) raises `ValueError` in the prepare phase before anything
is sent. The requests are flagged `doas=True`, carry `when=is_alpine`, and
the inventory is read from the file named by `--inventory`; `--check` stops
after the dry plan without touching any host.

::: openrc_custom_runlevel
    options:
      members: []

## Managing rc.conf and service conf.d files

The config operation: `openrc.config` is a reemote original with no
baseline counterpart (the baseline's `openrc` ships only `service`), managing
one shell-variable assignment in `/etc/rc.conf` — or a service's
`/etc/conf.d/<service>` with the `service` option. It belongs to the
spool-and-install write family: the
[`OpenrcConfigFile`][reemote.modules.openrc.openrc.OpenrcConfigFile]
fact supplies the file's verbatim text, a pure transform drops every
existing assignment of the key (commented ones included) and appends the
double-quoted `key="value"` line, and when the result differs from the
current text the request sends *two* commands — an unprivileged `scp`
spooling the whole text to a deterministic `/tmp` path derived from the
managed file (transfers never elevate, which is *why* the root-owned
file cannot be written directly), then an elevated `sh -c` that copies
it into place, chmods it `0644` and removes the spool. The request's
`doas=True` covers the install half only.

The script covers every branch, with the changing requests repeated to show
idempotence across the two phases: set `rc_parallel="YES"` (OpenRC's parallel
startup switch, read when a runlevel is entered, so the edit takes effect at
the next boot) in `/etc/rc.conf` twice, then unset `rc_parallel` twice
(dropping every active and commented assignment of the key); set
`example_option="on"` in the service file `/etc/conf.d/reemote-example` twice
— creating a `conf.d` file that was absent before the run — then unset the
option twice, which leaves the file empty rather than removing it; and unset
the same option in another absent service's `/etc/conf.d` file, a no-op
because the file does not exist.
In the apply phase each repeat is a no-op through the fresh per-step fact
cache, because the transform is a fixpoint. A read-only snapshot of every
managed path captures its exact content, mode and owner (or that it was
absent) before the deploy, and the cleanup run in a `finally` restores each
pre-existing file byte for byte with `files.install` and removes any file the
example created with `files.file`, so `/etc/rc.conf` and the example's
`conf.d` file come back exactly as the sweep found them.

Validation raises `ValueError` in the prepare phase before anything is sent:
the key must be a shell identifier, the service name must be an OpenRC
service name, and a value carrying shell-active characters (quotes,
backslashes, `$`, backticks, newlines) is rejected rather than escaped. Like
the other operation examples, the script reads the inventory file named by
`--inventory`, carries `when=is_alpine` on every request — so `/etc/rc.conf`
is never even read on the systemd hosts the inventory also holds — and
supports `--check` to stop after the dry plan without touching any host.

::: openrc_config
    options:
      members: []

## Install and enable in one deploy (the openrc.ensure composition)

No combined `openrc.ensure` operation exists either: the two halves
already compose in a deploy —
[`apk.packages`][reemote.modules.apk.apk.packages] installs the package,
[`openrc.service`][reemote.modules.openrc.openrc.service] enables and
starts the service it ships — and the driver's lockstep execution gives
the composition its ordering guarantee: every host finishes the install
step before any host begins the service step, so the service request
always sees the init script the install just delivered, through its fresh
per-step fact cache. The script demonstrates the pair on `nginx` (Alpine's
package ships `/etc/init.d/nginx`), then yields the same pair again — both
repeats are guaranteed no-ops in the apply phase, each half idempotent
against its own facts with no combined state machine to maintain. A read-only
snapshot records whether `nginx` was already installed and its service state;
if it was absent, the cleanup run in a `finally` stops and disables the
service and uninstalls the package, while if it was already installed the
cleanup restores its captured running and default-runlevel state and leaves
the package in place. Every request is flagged `doas=True` and carries
`when=is_alpine`: neither apk nor OpenRC exists on the systemd hosts the
shared inventory also holds, so the guard keeps both halves off them. The
inventory is read from the file named by `--inventory`, and `--check` stops
after the dry plan without touching any host.

::: openrc_ensure
    options:
      members: []
