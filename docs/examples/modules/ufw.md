# Module examples: ufw

Scripts under `examples/modules/ufw/` — one per fact or operation of the
[`ufw`](../../modules/ufw.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The read-only fact-gathering examples (`ufw_ufw_status.py` reading
`UfwStatus`, `ufw_ufw_rules.py` reading `UfwRules`,
`ufw_ufw_applications.py` reading `UfwApplications`, and
`ufw_ufw_status_password_sudo.py` reading `UfwStatus` through an attached
`privilege` section, all over
`gather_fact`) are not rendered here — they read a single fact, and the
facts themselves are documented on the
[`ufw` module page](../../modules/ufw.md). Like the dnf examples they
read the shared project-root `inventory.json` and guard on the `"RedHat"`
family: `is_redhat` filters the host list before the `gather_fact`
fan-out. Every operation script below carries its own family guard on
every request — `when=is_redhat` or `when=is_ubuntu`, per the two routes
below — so a host outside the guarded family skips the step rather than
running blind. The reads are two-tier (the module's privilege note): a
login-user command, a passwordless `sudo -n` retry, then — when the probe
is *denied*, recognised by an error signature and never by empty output —
an elevated re-read through the inventory's configured privilege. The
plain fact scripts run key-based and stop at the `sudo -n` rung, reading
the empty record on an unprivileged login (or a host without ufw) rather
than failing; the
password-sudo script attaches a `sudo_user`/`sudo_password` `privilege`
section so the elevated rung carries a credential and a password-sudo host
reads the true `active` flag instead of the inactive-shaped empty record
that once made `ufw.state` skip a needed disable. A refusal the elevation
cannot satisfy raises `PrivilegeError`; a missing `ufw` raises
`CommandNotFoundError` — name your own machines in `inventory.json` in your
working directory before executing.

ufw is a Debian-family frontend, and the operation scripts take the two
routes its packaging offers. The `state`, `reset` and `rule` scripts show
the RHEL-family route: ufw arrives there only through EPEL, so each opens
its deploy by installing `epel-release` and then `ufw` with
`dnf.packages`, guarded `when=is_redhat`. The `default_policy` and
`logging` scripts show the Ubuntu route, where ufw sits in the main
archive: each opens its deploy by ensuring `ufw` with `apt.packages`,
guarded `when=is_ubuntu` — without the guard the same requests would die
on a host that has no `ufw` binary at all (`command not found`). Both
installs are idempotent and the ufw facts are exit-masked, so the prepare
phase tolerates ufw being absent until the apply phase installs it.
Installing ufw does **not** activate it, so the install step is safe. Each
operation script is also **self-undoing**: it snapshots the state it is
about to change (the ruleset via `UfwRules`, the active flag via
`UfwStatus`, and the `/etc/default/ufw` policy words and `/etc/ufw/ufw.conf`
`LOGLEVEL` that read empty while the firewall is down), then runs a
`finally`-driven restore pass that hands the host back exactly what it
found. The mutations stay compile-checked by the test suite — never
executed against the shared demo hosts, which already run a firewall —
but the capture-and-restore means a run that *is* aimed at real hosts
leaves no permanent change, so the scripts can sit alongside the others.

## Enabling the firewall

The state operation: `ufw.state` ensures the firewall is active (and on
at boot), idempotent on the
[`UfwStatus`][reemote.modules.ufw.ufw.UfwStatus] fact — `ufw --force
enable` only when inactive (the `--force` skips the interactive SSH
disruption prompt), `ufw disable` only when active. The script opens an
SSH allow rule (the lockout guard) before enabling and yields the same
enable request twice (the second a guaranteed no-op in the apply phase
through the fresh per-step fact cache). It then hands the host back its
original state: a `UfwStatus`/`UfwRules` capture feeds a restore pass that
re-disables a firewall the host was not already running and deletes the
guard rule the demo added. **Compile-checked by the test suite, not
executed against the shared demo hosts**; it is self-undoing, so a real
run returns the firewall to the captured active flag. The requests are
flagged `sudo=True`.

Two things keep that hand-back honest, because *enabling* is the one ufw
mutation a host can fail half-way. ufw restores its ruleset chain by chain,
and its rule files are legacy x_tables: on a booted kernel that cannot load
the `xt_conntrack` match, `iptables-restore` answers
`RULE_APPEND failed (No such file or directory)` — which reads like a missing
chain and is really an unloadable match — *after* ufw has already created its
chains, and `ufw disable` cannot flush chains from a restore that never
finished. Nor does a completed enable clean up after itself: `ufw disable`
deactivates the unit, flushes the rules and reports `inactive`, and leaves all
eighteen `ufw-*` user chains loaded. So `ufw_state.py` leads with a read-only
`modprobe -n xt_conntrack` probe (it resolves the module and loads nothing) and
prints `== Skipped (host): reason ==` for every host whose kernel answers no,
dropping it from the install, the capture, the demo and the restore alike — the
same recipe the [classic LXC examples](lxc.md) use, and just as necessary: on
this rig one Enterprise Linux host's trimmed kernel fails the probe while its
sibling passes it, so no family guard can express it. And after the restore pass
it deletes the chains the demo made, then counts them back
(`iptables -S | grep -c '^-N ufw'`), so a run that still finds `ufw-*` chains
prints an `ERROR:` naming each host and its count and exits non-zero rather than
reporting a clean hand-back. The deletion is the sweep
`deprovision_ufw.py` owns, imported rather than duplicated — see below.

::: ufw_state
    options:
      members: []

## Clearing the residue: the boundary teardown

`deprovision_ufw.py` is the directory's boundary teardown — the scripts here
install their own tool and are each self-undoing, so this directory has no
provisioner, and until now no teardown either. Its sweep is the one
`ufw_state.py` imports into its own undo pass; running the file by itself is how
chains left by an aborted or interrupted run get cleared, and it is what a
full-directory sweep calls on the way out. The script makes one guarded elevated
`Shell` action disable an active firewall, then walk `iptables` and `ip6tables`
across the `filter`, `nat`, `mangle` and `raw` tables deleting the rules that jump
into a `ufw`-prefixed chain before flushing and removing the chains themselves
(the order x_tables requires), and print a line for any table that still holds one
so it exits non-zero instead of claiming the host is clean. Nothing else is
touched —
the built-in chains, their `ACCEPT` policies and the `DOCKER`/`KUBE`/netavark
chains other directories own are never flushed, so no run of this teardown can
lock the sweep out of a host, and a host with no `ufw-*` chains (the normal case,
and every re-run) walks the same command and changes nothing. The packages
*deliberately stay*: a disabled ufw carries no rules, chains or service state,
and no other firewall directory's teardown erases the package it installed
either — compare the [`iptables` examples](iptables.md), whose teardown removes
only the `ipset` the provisioner really adds and keeps the image-owned
`iptables`. `dnf`/`apt` removals are the class of change worth making only when
the transaction is scoped and proven, and erasing an RPM a later directory may
assume is present is the risk this one refuses.

## Setting a default policy

The default policy operation: `ufw.default_policy` sets one direction's
fallback verdict (incoming/outgoing/routed × allow/deny/reject),
idempotent on the same
[`UfwStatus`][reemote.modules.ufw.ufw.UfwStatus] fact's
`default_<direction>` field. The script targets `routed` deny — the
forwarded-traffic default a non-router host can safely deny, leaving
`incoming` alone so SSH stays reachable — and yields the request twice.
Guarded `when=is_ubuntu`, with `ufw` ensured through `apt.packages`. A
read of `DEFAULT_FORWARD_POLICY` from `/etc/default/ufw` feeds a restore
pass that returns the routed default when the demo moved it. **Compile-checked
by the test suite, not executed against the shared demo hosts**; it is
self-undoing, so a real run leaves the captured default in place. The
requests are flagged `sudo=True`.

::: ufw_default_policy
    options:
      members: []

## Setting the logging level

The logging operation: `ufw.logging` sets the audit level
(off/on/low/medium/high/full), idempotent on the
[`UfwStatus`][reemote.modules.ufw.ufw.UfwStatus] fact's `logging` word.
`on` mirrors ufw's own semantics — it keeps the current level when
already logging — so the script targets the concrete `low` level (ufw's
installation default) and yields it twice. Guarded `when=is_ubuntu`, with
`ufw` ensured through `apt.packages`. A read of `LOGLEVEL` from
`/etc/ufw/ufw.conf` feeds a restore pass that returns the level when the
demo moved it. **Compile-checked by the test suite, not executed against
the shared demo hosts**; it is self-undoing, so a real run leaves the
captured level in place. The requests are flagged `sudo=True`.

::: ufw_logging
    options:
      members: []

## Resetting to installation defaults (stateless)

The reset operation: `ufw.reset` is deliberately **stateless** — a reset
does not map to a persistent desired state, so it reads no fact and
always yields `ufw --force reset`. Destructive: the real command backs up
the rules, deletes every user rule and disables the firewall. Unlike the
idempotent operations there is no "already in state" second pass, so the
script yields it exactly once and rebuilds the baseline from a full
pre-reset snapshot — the captured `UfwRules` rules, the `/etc/default/ufw`
policy words, the `/etc/ufw/ufw.conf` `LOGLEVEL` and the active flag — in
its restore pass. **Compile-checked by the test suite, not executed
against the shared demo hosts**; it is self-undoing, so even a reset aimed
at a real host hands the captured ruleset back. The request is flagged
`sudo=True`.

::: ufw_reset
    options:
      members: []

## Managing rules (ports, source ports, subnets, routes)

The rule operation: `ufw.rule` adds or removes one rule, idempotent on
the [`UfwRules`][reemote.modules.ufw.ufw.UfwRules] fact — ufw accepts
duplicates, so the comparison is what keeps a ruleset clean. The script
allows SSH first (the lockout guard, yielded twice), opens HTTP/HTTPS from
a trusted subnet with one multiport rule (`port=(80, 443)` — a tuple,
because request arguments must stay hashable), restricts DNS replies with
`from_port=1024`, and forwards HTTP with `route=True` plus explicit
`interface_in`/`interface_out` bindings. The loopback pair keeps that routed
demo runnable on hosts without a second Ethernet interface. One add covers
both address families (ufw maintains the `(v6)` twin); `present=False`
deletes by specification (`ufw delete <action> <spec>`, never the shifting
rule number), including the source-port and routed-interface fields. A
`UfwRules` snapshot feeds a restore pass that deletes each demo rule the
host did not already carry. **Compile-checked by the test suite, not
executed against the shared demo hosts**; it is self-undoing, so a real run
hands the original ruleset back. The requests are flagged `sudo=True`.

::: ufw_rule
    options:
      members: []