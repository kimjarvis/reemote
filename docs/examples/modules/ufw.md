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
Installing ufw does **not** activate it, so the install step is safe; the
firewall mutations themselves stay compile-checked by the test suite, not
executed against the shared demo hosts (which already run a firewall —
enabling a second one, or resetting it, is an operator decision).

## Enabling the firewall

The state operation: `ufw.state` ensures the firewall is active (and on
at boot), idempotent on the
[`UfwStatus`][reemote.modules.ufw.ufw.UfwStatus] fact — `ufw --force
enable` only when inactive (the `--force` skips the interactive SSH
disruption prompt), `ufw disable` only when active. The script yields
the same enable request twice (the second a guaranteed no-op in the
apply phase through the fresh per-step fact cache). **Compile-checked by
the test suite, not executed against the shared demo hosts**: activating
a live firewall is an operator decision — allow SSH first or the deploy
locks itself out. The requests are flagged `sudo=True`.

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
Guarded `when=is_ubuntu`, with `ufw` ensured through `apt.packages`.
**Compile-checked by the test suite, not executed against the shared
demo hosts.** The requests are flagged `sudo=True`.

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
`ufw` ensured through `apt.packages`. **Compile-checked by the test
suite, not executed against the shared demo hosts.** The requests are
flagged `sudo=True`.

::: ufw_logging
    options:
      members: []

## Resetting to installation defaults (stateless)

The reset operation: `ufw.reset` is deliberately **stateless** — a reset
does not map to a persistent desired state, so it reads no fact and
always yields `ufw --force reset`. Destructive: the real command backs up
the rules, deletes every user rule and disables the firewall. Unlike the
idempotent operations there is no "already in state" second pass, so the
script yields it exactly once and documents the rebuild-with-`rule` /
`default_policy` / `state` follow-up. **Compile-checked by the test
suite, not executed against the shared demo hosts**: a reset wipes a
live ruleset. The request is flagged `sudo=True`.

::: ufw_reset
    options:
      members: []

## Managing rules (ports, multiports, subnets)

The rule operation: `ufw.rule` adds or removes one rule, idempotent on
the [`UfwRules`][reemote.modules.ufw.ufw.UfwRules] fact — ufw accepts
duplicates, so the comparison is what keeps a ruleset clean. The script
allows SSH first (the lockout guard, yielded twice) then opens HTTP/HTTPS
from a trusted subnet with one multiport rule (`port=(80, 443)` — a
tuple, because request arguments must stay hashable). One add covers
both address families (ufw maintains the `(v6)` twin); `present=False`
deletes by specification, never by shifting rule number. **Compile-checked
by the test suite, not executed against the shared demo hosts**: adding
rules to a live firewall is an operator decision. The requests are
flagged `sudo=True`.

::: ufw_rule
    options:
      members: []