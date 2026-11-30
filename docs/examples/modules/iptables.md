# Module examples: iptables

Scripts under `examples/modules/iptables/` — one per fact or operation of the
[`iptables`](../../modules/iptables.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The read-only fact-gathering examples (`iptables_iptables_chains.py` reading
`IptablesChains`, `iptables_ip6tables_chains.py` reading `Ip6tablesChains`,
`iptables_iptables_rules.py` reading `IptablesRules`,
`iptables_ip6tables_rules.py` reading `Ip6tablesRules`,
`iptables_iptables_rules_ordered.py` reading `IptablesRulesOrdered`,
`iptables_ip6tables_rules_ordered.py` reading `Ip6tablesRulesOrdered`,
`iptables_iptables_tables.py` reading `IptablesTables`,
`iptables_ip6tables_tables.py` reading `Ip6tablesTables`,
`iptables_iptables_version.py` reading `IptablesVersion`,
`iptables_ip6tables_version.py` reading `Ip6tablesVersion`,
`iptables_iptables_modules.py` reading `IptablesModules`,
`iptables_ip_sets.py` reading `IpSets`, `iptables_iptables_persistence.py`
reading `IptablesPersistence` and `iptables_ip6tables_persistence.py`
reading `Ip6tablesPersistence`, and `iptables_iptables_rules_password_sudo.py`
reading `IptablesRules` through an attached `privilege` section, all over
`gather_fact`) are not rendered
here — they read a single fact, and the facts themselves are documented on
the [`iptables` module page](../../modules/iptables.md). Like the dnf
examples they read the shared project-root `inventory.json` and gather on
**every** host — there is no `when` guard and no family filter, so each of
the three families (Alpine, Ubuntu, RedHat) contributes a result line.
Because the `iptables`/`ipset` binaries are not installed on every demo
host, each script first awaits the sibling `provision_iptables.py` helper,
which installs the two packages through the family's own manager
(`apt`/`dnf`/`apk`) and escalator idempotently before any fact is read. The
root-reading facts are two-tier (the
module's privilege note): a login-user command, a passwordless `sudo -n`
retry, then — when the probe is *denied*, recognised by an error signature
and never by empty output (an empty ruleset is real state) — an elevated
re-read through the inventory's configured privilege, which picks the
host's own escalation tool (`sudo` on Ubuntu/RedHat, `doas` on the
sudo-less Alpine host). The plain fact scripts
run key-based and stop at the `sudo -n` rung; `iptables_iptables_rules_password_sudo.py`
is the one deliberate exception — it stays `is_redhat`-filtered, because its
attached `sudo_user`/`sudo_password` `privilege` section models a
password-sudo RedHat host. A refusal the elevation
cannot satisfy raises `PrivilegeError`; a missing `iptables-save` raises
`CommandNotFoundError`. Note that iptables needs kernel netfilter: on a
host whose running kernel ships no `nf_tables`/`ip_tables` modules (the
Alpine demo host, booted into a netfilter-less `-virt` kernel), the
command-backed facts (`IptablesChains`/`IptablesRules`/`IpSets`/
`IptablesPersistence` and the `-L` listing) fail with `Failed to initialize
nft: Protocol not supported`, while the kernel-free
`IptablesVersion`/`IptablesTables`/`IptablesModules` facts still read — run
these scripts on hosts with netfilter support (name your own machines in
`inventory.json` in your working directory before executing).

The nine operation scripts below no longer open with an inline
`dnf.packages` install: like the fact scripts they await the sibling
`provision_iptables.py` helper (installing `iptables`, plus `ipset` where
the script manages sets) before the deploy runs, so the tools are present
on every family and the exit-masked iptables facts read cleanly in the
prepare phase. No request carries a `when` guard, so the deploy runs on all
three families; each request is elevated with the family's own tool —
`sudo` on Ubuntu/RedHat, `doas` on the sudo-less Alpine host — chosen in
the deploy body from the host's static `family`. The two version-fact scripts
(`iptables_iptables_version.py`, `iptables_ip6tables_version.py`) read an
*unmasked* `--version` banner, so they too provision first
(the `iptables` package provides both family binaries).
Note that on the RedHat demo hosts SELinux confines sudo to `staff_t`,
which blocks the kernel netlink socket (`/run/xtables.lock`) and `/etc`
writes: the operation scripts are correct but need an unconfined sudo
domain (or permissive SELinux) to apply, while the version facts only read
`--version` and pass as-is.

## Creating a custom chain

The chain operation: `iptables.chain` mirrors the baseline's operation, creating
a missing user chain with `-N` (or deleting an unwanted one with `-X`),
idempotent on the
[`IptablesChains`][reemote.modules.iptables.iptables.IptablesChains] fact.
The script creates `LOG_DROP` — the classic custom chain a later rule fills
with a rate-limited LOG and a DROP — and yields the same request twice (the
second a guaranteed no-op in the apply phase, because the first `-N` is
visible to it through the fresh per-step fact cache; in the prepare phase,
where nothing is sent, both plan as changes). An unreferenced user chain
changes no packet flow, so the script is safe to run live. Every request is
elevated with the family's own tool (`sudo` on Ubuntu/RedHat, `doas` on
Alpine; CAP_NET_ADMIN).

::: iptables_chain
    options:
      members: []

## Setting a built-in chain's policy

The policy operation: `iptables.policy` is the standalone policy surface
(the baseline couples policy setting to `chain`), validating the word against
ACCEPT/DROP/QUEUE/RETURN and yielding `-P` only when the
[`IptablesChains`][reemote.modules.iptables.iptables.IptablesChains] fact
shows a different policy. The script targets FORWARD — the routed-traffic
chain a non-router host can safely default to DROP — twice; INPUT is
deliberately left alone, because dropping INPUT without first allowing SSH
would lock the deploy out of its own hosts. **Compile-checked by the test
suite, not executed against the shared demo hosts**: changing a live
firewall's default policy is an operator decision. Every request is
elevated with the family's own tool (`sudo`/`doas`).

::: iptables_policy
    options:
      members: []

## Ensuring a rule with typed match extensions

The rule operation: `iptables.rule` mirrors the baseline's definition comparison
(named matches plus the sorted `extras` pair list against
[`IptablesRules`][reemote.modules.iptables.iptables.IptablesRules]) and
extends it with first-class matchers — `ctstate` (conntrack),
`destination_ports`/`source_ports` (multiport), `limit`/`limit_burst`,
`match_set` (ipset), `log_level` and `comment` — each folded into the same
order-independent comparison, so no raw `extras` string is needed and
idempotence works unchanged. The script accepts established/related SSH
traffic with a `comment` marker (the reliable idempotency/auditing flag)
twice — the second a guaranteed no-op in apply. Tuple arguments keep every
request hashable. Adding an ACCEPT rule only widens what is allowed, so the
script is safe to run live. Every request is elevated with the family's own
tool (`sudo`/`doas`).

::: iptables_rule
    options:
      members: []

## Allowing ICMP and ICMPv6 with typed matchers

The rule operation's ICMP matchers: `iptables.rule` takes `icmp_type` for
IPv4 `-p icmp` and `icmpv6_type`/`icmpv6_code` for IPv6 `-p ipv6-icmp`,
each folded into the same order-independent
[`IptablesRules`][reemote.modules.iptables.iptables.IptablesRules]
comparison as the other typed matchers. A symbolic type normalizes to the
numeric form `iptables-save` prints (`echo-request` → `8`), and the
protocol's match module is looked up rather than guessed, so `-p
ipv6-icmp` records `-m icmp6` — the extension `ip6tables-save` actually
prints — and the rule converges instead of re-appending on every deploy
(issue #49). The script allows IPv4 ping and the six ICMPv6 types SLAAC
and ping need (`echo-request`, `echo-reply`, `router-solicitation`,
`router-advertisement`, `neighbour-solicitation`,
`neighbour-advertisement`), each request yielded twice — the second a
guaranteed no-op in apply. Adding ACCEPT rules only widens what is
allowed, so the script is safe to run live. Every request is elevated with
the family's own tool (`sudo`/`doas`).

::: iptables_rule_icmp
    options:
      members: []

## Flushing a demo chain (idempotent scope)

The flush operation: `iptables.flush` empties one chain or a whole table,
idempotent on the
[`IptablesRules`][reemote.modules.iptables.iptables.IptablesRules] fact — an
empty scope is a no-op, so a flush never shows changed twice. Policies and
user chains survive a flush; only rules go. The script composes the full
lifecycle on a dedicated `REEMOTE_DEMO` chain: create it, seed one inert
rule (an RFC 5737 documentation-net source), flush the chain, then flush it
again — the second flush's fresh per-step fact cache sees the empty chain.
**Compile-checked by the test suite, not executed against the shared demo
hosts**: even a chain-scoped flush is a firewall mutation an operator
should opt into. Every request is elevated with the family's own tool
(`sudo`/`doas`).

::: iptables_flush
    options:
      members: []

## Zeroing counters (the stateless contract)

The zero operation: `iptables.zero` resets packet/byte counters and is
deliberately **stateless** — counters grow with every packet, so any fact
comparison is stale before the command runs and "already zero" is never a
stable state on a live firewall. Every request yields `-Z` and plans as
changed, in both phases, on every re-run. The script zeroes the filter
table twice to make that contract visible — unlike the fact-driven
operations, the second request is *not* a no-op. The audit workflow is:
gather `IptablesRulesOrdered` (exact `-x` counters), zero, let traffic flow,
gather again. Zeroing never touches the rule set, so the script is safe to
run live and the Persistence facts stay synced across it. Every request is
elevated with the family's own tool (`sudo`/`doas`).

::: iptables_zero
    options:
      members: []

## Persisting the live rules

The save operation: `iptables.save` snapshots the live rules to a host-side
file, idempotent on the
[`IptablesPersistence`][reemote.modules.iptables.iptables.IptablesPersistence]
fact — the live `iptables-save` output is compared against the file with
comment lines stripped (the save header's timestamp changes every run), and
the write is skipped when they match. The script picks the snapshot
`path` per family from the host's static `family` —
`/etc/sysconfig/iptables` on RedHat (whose parent ships with the distro),
`/etc/iptables/rules.v4` on Ubuntu and Alpine — and precedes each save
with an idempotent `files.directory` op that creates the snapshot
directory where the family does not already carry it (`iptables.save`
redirects into the file but does not create a missing parent). The
descriptor wraps the redirect in
`sh -c` so the per-family elevation (`sudo`/`doas`) covers the write
itself; run the save
*after* the rule operations that should survive the reboot. Reloading at
boot is the distro service's job, not this operation's.

::: iptables_save
    options:
      members: []

## Atomically restoring an uploaded snapshot (the bulk recipe)

The restore operation: `iptables.restore` is the atomic bulk-apply surface —
`iptables-restore` applies the whole file or fails without partial state,
the resolution of the `bulk_rule(rules=[...])` proposal that `op()`'s
hashability rule blocks. The path is HOST-side (reemote transfers are
IO-only), so the script first uploads a module-level `io.BytesIO` snapshot
with [`files.put`][reemote.modules.files.files.put] (unprivileged scp into
`/tmp`), then restores it twice — elevated with the family's own tool
(`sudo`/`doas`), idempotent
on the same
[`IptablesPersistence`][reemote.modules.iptables.iptables.IptablesPersistence]
fact. In prepare the file does not exist yet, so both restores plan as
changes; in apply the first loads it and the second reports no change.
**Compile-checked by the test suite, not executed against the shared demo
hosts**: a default `noflush=False` restore replaces the entire live rule
set (the snapshot keeps INPUT permissive and SSH explicitly allowed, but
replacing a production firewall is always an operator decision).

::: iptables_restore
    options:
      members: []

## Managing an ipset blacklist

The ipset operation: `iptables.ipset` manages the performance companion to
iptables rules — one `match_set` rule replaces thousands of per-address
rules — idempotent on the
[`IpSets`][reemote.modules.iptables.iptables.IpSets] fact: a missing set is
created with the requested type (`-exist` tolerates a stale read), missing
entries are added in sorted order, and a type mismatch raises `ValueError`
rather than silently recreating the set. Membership is additive;
`present=False` with entries removes just those, and with no entries
destroys the set. The script ensures a `hash:ip` blacklist with two RFC 5737
documentation members twice — the second a guaranteed no-op in apply.
Creating a set changes no packet flow until a rule references it, so the
script is safe to run live. Every request is elevated with the family's own
tool (`sudo`/`doas`).

::: iptables_ipset
    options:
      members: []