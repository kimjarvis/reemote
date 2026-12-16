# ufw module

The `ufw` module manages the Uncomplicated Firewall — reading status, the
numbered ruleset and installed application profiles, and reconciling rules,
application profile rules, default policies, logging, reset and enable/disable.
It does not install `ufw` or manipulate the underlying `iptables`/`nftables`
directly; compose those namespaces for rules beyond ufw's model.

::: reemote.modules.ufw.ufw
    options:
      show_root_heading: false
      members:
        - UfwApplications
        - UfwRule
        - UfwRules
        - UfwStatus
        - UfwStatusInfo
        - default_policy
        - logging
        - reset
        - rule
        - state



<!---

`reemote.modules.ufw.ufw` gives complete control over and visibility of
UFW (Uncomplicated Firewall) — the default firewall frontend on Ubuntu
and Debian-family hosts — through the `ufw` CLI. The baseline ships **no ufw
module at all**, so every fact and operation here is a reemote original:
three facts (`UfwStatus`, `UfwRules`, `UfwApplications`), two entry
records (`UfwStatusInfo`, `UfwRule`) and five operations (`state`,
`default_policy`, `logging`, `rule`, `reset`). The transport is the CLI:
every read is a single shell round-trip and every mutation one `ufw`
invocation, so no Python dependency is needed on the target.

The privilege contract is uniform: reading ufw state needs root, so
every fact is a two-tier root read. The cheap tier runs
`cmd || sudo -n cmd` — a root login or a NOPASSWD sudoers rule reads the
full state, any other login retries through passwordless sudoers. A
nonzero first attempt is classified from its error signature, never from
emptiness (an inactive firewall is real state): a refusal
(`permission denied`, `must be root`, `a password is required`, …)
re-reads the command elevated — through the inventory's configured run-as
user and password, with the tool itself chosen per host rather than
hard-coded — and the elevated answer is what parses, so a login
that once read a false-inactive status now reads the truth. A login the
elevation still cannot satisfy fails loud with
[`PrivilegeError`][reemote.hosts.PrivilegeError] rather than silently
reading the inactive-shaped default, and a host without ufw surfaces a
missing binary as
[`CommandNotFoundError`][reemote.hosts.CommandNotFoundError]. A host with
*nothing* to elevate with is neither: the state is unobservable rather than
refused, so the facts answer the inactive shape (`active: False`, no rules,
no profiles) instead of aborting the run — see
[The host-chosen elevated read](../hosts.md#the-host-chosen-elevated-read).
Every mutating operation needs root: flag the request with the escalation the
host offers (`sudo=True`, `doas=True` or `su=True`).

Deliberately shaped, with the resolution recorded: the Discussion
proposal's `ufw.DefaultPolicy` fact is folded into `UfwStatus` — the
three default policies (`default_incoming`/`default_outgoing`/
`default_routed`) come from the same `ufw status verbose` read as
`active` and `logging`, so a separate fact would duplicate the command
and the cache entry. The Proposal's `ufw.state(enabled, ipv6)` drops the
`ipv6` argument: the ufw CLI has no runtime IPv6 toggle (it is the
`IPV6=yes` line of `/etc/ufw/ufw.conf`, a file edit, and ufw already
manages both families together), and no `version=4|6` argument exists
either — one `ufw allow` creates the rule for both families when
`IPV6=yes`. The Proposal's separate `ufw.application` operation is
folded into `rule`'s `app=` parameter: a profile rule is the same
identity/matching problem as a port rule, and `UfwApplications` provides
the name visibility. `ufw.enable`/`ufw.disable` are one `state(enabled=)`
operation, mirroring the firewalld/iptables house style of one switch
per concept.

## Facts

A fact is an asynchronous, queryable resource — never yielded by a
generator — implemented as a `process` coroutine returning the raw value
(over asyncssh in the real implementation). Read facts through
[`FactCache.get`][reemote.core.FactCache.get], which is itself a
coroutine, so results are awaited and cached within a phase step.

`UfwStatus` parses `ufw status verbose` into one `UfwStatusInfo` record:
`active` plus the `logging` word (`off`/`low`/`medium`/`high`/`full`) and
the three default policies. An inactive firewall prints only
`Status: inactive`, so every other field reports `""` — the operations
compare against exactly this shape. `UfwRules` parses the `[ N]` rows of
`ufw status numbered` into `UfwRule` entries: the 1-based `number`,
`action` (ALLOW/DENY/REJECT/LIMIT), `direction` (IN/OUT/FWD), the
decomposed To column (`to_addr`/`port`/`protocol`/`app`), `from_addr`,
`from_port`, the bound `interface` and routed `interface_out`, the
`(log)`/`(out)` attributes, the `(v6)` family marker and the trailing
`# comment`. The numbered form keeps application profiles collapsed to one
row per rule and carries the numbers inserts address; ufw lists v4 rows
first, then their v6 twins. `UfwApplications` keeps
the profile names `ufw app list` prints under its `Available
applications:` header — the names `rule(app=...)` references.

An inactive firewall prints no numbered rows, but its ruleset still lives
as `### tuple ###` lines in the v4 and v6 `user.rules` files —
`/etc/ufw/user.rules` and `/etc/ufw/user6.rules` on Debian/Ubuntu
packaging, `/var/lib/ufw/user.rules` and `/var/lib/ufw/user6.rules` on the
RHEL-family EPEL build (`rpm -qc ufw` answers the `/var/lib/ufw` pair
there) — exactly the state a demo builds while the
firewall is down — so `UfwRules` follows an empty listing with a read of
those files (the tuple field order is action, protocol, destination port,
destination address, source port, source address and interfaces; a routed
pair uses `in_<iface>!out_<iface>`, and a comment rides as hex-encoded
`comment=`), giving the same `UfwRule` entries the active listing would.

That second read walks all four paths in one shell and skips the files the
host does not have, so a single command answers on either packaging — and
GNU grep would exit 2 on a named-but-absent file, which the two-tier root
read would otherwise classify as a denial rather than an empty ruleset.
A profile rule is the spelling those six fields do not cover: ufw writes
the destination and source profile names between the addresses and the
interface field, `%20`-escaping the spaces of a name and `-` where the rule
has no profile. ufw's own listing prints a profile in place of the port it
stands for and drops the `/proto` suffix, so the read gives up the same
fields: a destination profile fills `app` with an empty `port`, a source
profile only empties `from_port`, and either one empties `protocol` — the
row the numbered listing yields for that rule, which is what makes the two
reads one rule rather than two.

## Operations

Operations live in the namespace module so a deploy reads `ufw.rule`,
mirroring the baseline's API shape. Every operation is an async generator with
the same fixed signature:

```python
async def operation(ctx: OpContext, *args, **kwargs) -> AsyncGenerator[Command, None]:
```

It awaits facts via `ctx.facts`, sets `ctx.changed` and `ctx.reason` where
it decides a change is needed, and yields one descriptor per command that
would mutate the host. Every operation here writes firewall state, so
flag the request with the escalation the host offers (`sudo=True`,
`doas=True` or `su=True`).

`ufw.state` reads `UfwStatus` and yields `ufw --force enable` only when
inactive (`--force` skips the interactive "may disrupt existing ssh
connections" prompt) or `ufw disable` only when active; enabling also
turns the service on at boot. `ufw.default_policy` validates the
direction (incoming/outgoing/routed) and policy word (allow/deny/reject)
and yields `ufw default <policy> <direction>` only when that direction's
current default differs. `ufw.logging` validates the level and compares
the `logging` word; `on` mirrors ufw's own semantics — it keeps the
current level when already logging and only changes anything when
logging is off.

`ufw.rule` is the workhorse: it normalizes the desired rule (a port int,
a `"8000:8010"` range or a tuple of ports for a multiport rule; protocol,
action allow/deny/reject/limit, direction in/out, `route`, source and
destination addresses, source ports through `from_port`, an `app`
profile, an ordinary `interface` binding or routed `interface_in`/
`interface_out` bindings, `log`, `comment`, an `insert` position), reads
`UfwRules` and yields the add form only when no matching rule exists — ufw
happily accepts duplicates, so the comparison is what keeps a ruleset
clean. Address family is part
of the match: an address-less or IPv4 rule matches the v4 row (ufw
maintains the `(v6)` twin itself), while any colon address — including
`::/0` — is v6-specific and matches only v6 rows. `present=False`
deletes by rule *specification* — `ufw delete <action> <spec>`, ufw's
delete grammar being the add form with the verb (a routed rule renders
`ufw route delete <action> <spec>`); the delete takes neither `--force`
nor a `comment` clause, though it keeps `log` because ufw keys logged
rules separately, so the spec matches on every other field and drops the
stored comment with the rule. It never deletes by number
(numbers shift as rules are deleted), and yields one delete per match so
duplicates are fully removed within one step; a rule stored without a
comment matches a delete that names none, mirroring ufw.
`insert` positions NEW rules only — ufw evaluates first-match-wins, so a
deny that must precede an allow is inserted, not appended; moving an
existing rule is a delete-and-re-add, not an idempotent state.

`ufw.reset` is deliberately **stateless**: a reset does not map to a
persistent desired state, so it reads no fact, always plans as a change
and always yields `ufw --force reset`. Destructive — it backs up the
rules, deletes every user rule, restores installation defaults and
disables the firewall — it runs only when a deploy explicitly yields it
(follow it with `rule`/`default_policy`/`state` requests to rebuild the
baseline).

## Example

The read-only fact-gathering scripts under
[`examples/modules/ufw/`](../examples/modules/ufw.md) gather one fact
each over `gather_fact` on the supported hosts in the inventory file named by
`--inventory` (the module-example convention — the `is_supported` guard
filters the host list before the fan-out, admitting the `"Ubuntu"` and
`"Alpine"` families and skipping others, including RedHat where ufw is
unsupported and not recommended): `ufw_ufw_status.py`, `ufw_ufw_rules.py`
and `ufw_ufw_applications.py`; `ufw_ufw_status_password_sudo.py` attaches a
per-family privilege section (Ubuntu sudo credential, Alpine passwordless
doas target). The examples assume ufw is already
provisioned on their hosts (run
`provision_ufw.py --inventory inventory.json --present True` first) and
read their inventory from the file named by `--inventory` (for example
`--inventory inventory.json`).

The operation scripts beside them demonstrate `ufw.state`
(`ufw_state.py`, the enable switch twice), `ufw.default_policy`
(`ufw_default_policy.py`, routed deny — the non-router-safe target),
`ufw.logging` (`ufw_logging.py`, the low level twice), `ufw.reset`
(`ufw_reset.py`, the stateless destructive contract, yielded once) and
`ufw.rule` (`ufw_rule.py`, the SSH lockout guard twice plus a multiport
HTTP/HTTPS tuple rule from a trusted subnet, a source-port-restricted DNS
rule, a routed rule with explicit input/output interfaces, an `app` profile
rule, a rate-limited/logged rule, an inserted port range, an outbound
`to_ip` rule, an IPv6-source rule and `deny`/`reject` rules). Every request
carries the static `when=is_supported` guard and elevates with its family's
tool (`sudo` on Ubuntu, passwordless `doas` on Alpine). Each captures
the state it is about to change (the ruleset via `UfwRules`, the active flag
via `UfwStatus`, and the file-backed defaults/`LOGLEVEL` that read empty
while the firewall is down) and drives a `finally`-run restore pass that
undoes its own mutations, so they leave the shared hosts as they found
them; each accepts `--check` to stop after the prepare-phase plan, and all
are compile-checked and rendered on the
[ufw examples page](../examples/modules/ufw.md).

--->
