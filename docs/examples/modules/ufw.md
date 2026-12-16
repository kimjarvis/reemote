# Module examples: ufw

Scripts under `examples/modules/ufw/` — one per fact or operation of the
[`ufw`](../../modules/ufw.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The provisioning helper (`provision_ufw.py`) is not rendered here — it is the
standalone prerequisite and teardown program, not a per-fact demonstration. It
is run separately from the examples with a required inventory file
(`--inventory`, `-i`, help "inventory file", no default) and a boolean desired
state (`--present`, `-p`): `--present True` (also `-p=True`) provisions ufw, and
`--present False` (also `-p=False`) uninstalls it. The scripts below assume ufw
is already present on their hosts and do not provision it themselves; they only
import utility functions such as `inventory_parser()` from the helper.

When provisioning, the helper installs only the supporting software: on Ubuntu
it installs the `ufw` deb through `apt.packages` under `sudo=True`; on the
Alpine family it installs the `ufw` apk through `apk.packages` under
passwordless `doas=True` (a stock Alpine image ships no `sudo`). Both are
idempotent on their installed-packages facts, so a second run plans no change,
and hosts of any other family (including the RedHat demo hosts, where ufw is
unsupported and not recommended) are left alone entirely. Installing ufw does
not activate the firewall. When deprovisioning (`--present False`), the helper
reverses the same package: it removes `ufw` on Ubuntu and Alpine through each
family's package manager. It is responsible only for the supporting software,
not for undoing changes made by the examples: each operation example snapshots
and restores its own ufw state (rules, defaults, logging and active flag), and
`ufw_state.py` owns the `ufw-*` chain sweep that clears chains a failed or
interrupted restore leaves behind.

The read-only fact-gathering examples (`ufw_ufw_status.py` reading
`UfwStatus`, `ufw_ufw_rules.py` reading `UfwRules`,
`ufw_ufw_applications.py` reading `UfwApplications`, and
`ufw_ufw_status_password_sudo.py` reading `UfwStatus` through an attached
`privilege` section, all over
`gather_fact`) are not rendered here — they read a single fact, and the
facts themselves are documented on the
[`ufw` module page](../../modules/ufw.md). Like the other module examples they
read the inventory file named by `--inventory` (for example
`--inventory inventory.json`, validated up front with `validate_inventory`)
and guard on the supported OS families: `is_supported`
(`host.family in ("Ubuntu", "Alpine")`) filters the host list before the
`gather_fact` fan-out, skipping hosts outside those families (including
RedHat, where ufw is unsupported and not recommended). Every operation script
below carries the same static predicate on every request — `when=is_supported`
— so a host outside the guarded families skips the step rather than running
blind. The reads are two-tier (the module's privilege note): a login-user
command, a passwordless `sudo -n` retry, then — when the probe is *denied*,
recognised by an error signature and never by empty output — an elevated
re-read through `run_shell_privileged_auto`, which uses the inventory's
`privilege.method` when named or probes sudo, then doas, then su. The plain
fact scripts attach no privilege section, so the ladder probes the host's own
tools (reaching the `doas -n` rung on stock Alpine, which ships no `sudo`);
the password-sudo script attaches a per-family `privilege` section — a
`sudo_user`/`sudo_password` credential on Ubuntu, a passwordless `doas_user`
target on Alpine — so the elevated rung carries the right escalator and reads
the true `active` flag instead of the inactive-shaped empty record that once
made `ufw.state` skip a needed disable. A refusal the elevation cannot satisfy
raises `PrivilegeError`; a missing `ufw` raises `CommandNotFoundError` — name
your own machines in the inventory file named by `--inventory` before
executing.

ufw is packaged in both the Ubuntu and Alpine archives, and the operation
scripts target exactly those two supported families. Every request carries
`when=is_supported` — without the guard the requests would die on a host that
has no `ufw` binary at all (`command not found`), and RedHat is unsupported
and not recommended. Every request also elevates with its family's tool via
`**privilege_kwargs(host.family)`: `sudo=True` on Ubuntu and passwordless
`doas=True` on Alpine. The scripts assume ufw is already provisioned with
`provision_ufw.py --inventory inventory.json --present True` and do not
install it; `provision_ufw.py` is the only place the packages are managed.
Each operation script is also **self-undoing**: it snapshots the state it is
about to change (the ruleset via `UfwRules`, the active flag via
`UfwStatus`, and the `/etc/default/ufw` policy words and `/etc/ufw/ufw.conf`
`LOGLEVEL` that read empty while the firewall is down), then runs a
`finally`-driven restore pass that hands the host back exactly what it
found. Each script reads its inventory from the file named by `--inventory`
(for example `--inventory inventory.json`, validated up front with
`validate_inventory`), and the dry-then-apply scripts accept `--check`
(`-c`), which stops after the prepare-phase plan and makes no host changes.
The mutations stay compile-checked by the test suite — never executed
against the shared demo hosts, which already run a firewall — but the
capture-and-restore means a run that *is* aimed at real hosts leaves no
permanent change, so the scripts can sit alongside the others.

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
run returns the firewall to the captured active flag. Every request carries
`when=is_supported` and elevates with the family's tool (`sudo` on Ubuntu,
passwordless `doas` on Alpine).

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
dropping it from the capture, the demo and the restore alike — the
same recipe the [classic LXC examples](lxc.md) use, and just as necessary: on
this rig a demo host's trimmed kernel fails the probe while its sibling
passes it, so no family guard can express it. And after the restore pass
it deletes the chains the demo made with its own `sweep_chains` teardown — an
elevated `Shell` action (escalated per family, `sudo` on Ubuntu and `doas` on
Alpine) that disables an active firewall, walks `iptables` and
`ip6tables` across the `filter`, `nat`, `mangle` and `raw` tables deleting the
rules that jump into a `ufw`-prefixed chain before flushing and removing the
chains themselves, and prints a line for any table that still holds one — then
counts them back
(`iptables -S | grep -c '^-N ufw'`), so a run that still finds `ufw-*` chains
prints an `ERROR:` naming each host and its count and exits non-zero rather than
reporting a clean hand-back. The sweep touches nothing else — the built-in
chains, their `ACCEPT` policies and the `DOCKER`/`KUBE`/netavark chains other
directories own are never flushed — and a host with no `ufw-*` chains walks
the same command and changes nothing. `--check` stops after the plan, so no
restore or sweep runs in check mode.

::: ufw_state
    options:
      members: []

## Setting a default policy

The default policy operation: `ufw.default_policy` sets one direction's
fallback verdict (incoming/outgoing/routed × allow/deny/reject),
idempotent on the same
[`UfwStatus`][reemote.modules.ufw.ufw.UfwStatus] fact's
`default_<direction>` field. The script targets `routed` deny — the
forwarded-traffic default a non-router host can safely deny, leaving
`incoming` alone so SSH stays reachable — and yields the request twice.
Guarded `when=is_supported`, with ufw assumed already provisioned and each
request elevating with the family's tool (`sudo` on Ubuntu, passwordless
`doas` on Alpine). A read of `DEFAULT_FORWARD_POLICY` from `/etc/default/ufw`
(including a `doas -n` fallback on Alpine) feeds a restore
pass that returns the routed default when the demo moved it. **Compile-checked
by the test suite, not executed against the shared demo hosts**; it is
self-undoing, so a real run leaves the captured default in place.

::: ufw_default_policy
    options:
      members: []

## Setting the logging level

The logging operation: `ufw.logging` sets the audit level
(off/on/low/medium/high/full), idempotent on the
[`UfwStatus`][reemote.modules.ufw.ufw.UfwStatus] fact's `logging` word.
`on` mirrors ufw's own semantics — it keeps the current level when
already logging — so the script targets the concrete `low` level (ufw's
installation default) and yields it twice. Guarded `when=is_supported`, with
ufw assumed already provisioned and each request elevating with the family's
tool (`sudo` on Ubuntu, passwordless `doas` on Alpine). A read of `LOGLEVEL`
from `/etc/ufw/ufw.conf` (including a `doas -n` fallback on Alpine) feeds a
restore pass that returns the level when the demo moved it. **Compile-checked
by the test suite, not executed against the shared demo hosts**; it is
self-undoing, so a real run leaves the captured level in place.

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
at a real host hands the captured ruleset back. The request carries
`when=is_supported` and elevates with the family's tool (`sudo` on Ubuntu,
passwordless `doas` on Alpine).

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
demo runnable on hosts without a second Ethernet interface. The same
deploy then covers the rest of the operation surface: an application
profile (`app="OpenSSH"` on Ubuntu, from the `openssh-server` package,
and `app="SSH"` on Alpine, from the `ufw` package), a rate-limited and
logged rule
(`action="limit"`, `log=True`), an inserted TCP port range
(`port="8000:8010"`, `insert=1`), an outbound rule with an explicit
destination (`direction="out"`, `to_ip=...`), an IPv6-source rule
(`from_ip="2001:db8::/32"`), and explicit `deny` and `reject` verdicts.
One add covers both address families (ufw maintains the `(v6)` twin);
`present=False` deletes by specification (`ufw delete <action> <spec>`,
never the shifting rule number), including the action, source-port,
destination-address, profile, logging and routed-interface fields. A
`UfwRules` snapshot feeds a restore pass that deletes each demo rule the
host did not already carry. The snapshot keys omit the comment (matching
ufw's comment-less delete) while adds match on it, so a host that already
carried the same specification under a different comment can keep a demo
duplicate the restore leaves in place; the demo hosts start clean.
**Compile-checked by the test suite, not
executed against the shared demo hosts**; it is self-undoing, so a real run
hands the original ruleset back. Every request carries `when=is_supported`
and elevates with the family's tool (`sudo` on Ubuntu, passwordless `doas`
on Alpine).

::: ufw_rule
    options:
      members: []