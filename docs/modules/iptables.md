# iptables module

The `iptables` module reads iptables and ip6tables chains, rules, tables and
ipsets, and manages chains, policies, rules, ipsets and save/restore persistence.
It does not install the netfilter tools or run a firewall backend service, and
does not manage the `nftables`, `firewalld` or `ufw` layers; compose
[`nftables`](nftables.md) or [`firewalld`](firewalld.md) where those own the ruleset.

::: reemote.modules.iptables.iptables
    options:
      show_root_heading: false
      members:
        - Ip6tablesChains
        - Ip6tablesPersistence
        - Ip6tablesRules
        - Ip6tablesRulesOrdered
        - Ip6tablesTables
        - Ip6tablesVersion
        - IpSet
        - IpSets
        - IptablesChains
        - IptablesModules
        - IptablesOrderedRule
        - IptablesPersistence
        - IptablesRule
        - IptablesRules
        - IptablesRulesOrdered
        - IptablesTables
        - IptablesVersion
        - IptablesVersionInfo
        - chain
        - flush
        - ipset
        - policy
        - restore
        - rule
        - save
        - zero



<!---

`reemote.modules.iptables.iptables` combines the netfilter facts and the
firewall operations in a single source, covering the `iptables`/`ip6tables`
toolchain — `iptables-save` rule parsing, numbered/countered listings,
`-N/-X/-P/-A/-I/-D/-F/-Z` mutations, `iptables-save`/`iptables-restore`
atomic snapshots and the `ipset` companion — for complete control over and
visibility of Linux packet filtering. Four facts port the baseline's baseline
(`IptablesChains`, `IptablesRules` and their `Ip6tables*` siblings) and ten
are reemote originals filling the gaps the baseline leaves
(`IptablesRulesOrdered`/`Ip6tablesRulesOrdered`,
`IptablesTables`/`Ip6tablesTables`, `IptablesVersion`/`Ip6tablesVersion`,
`IptablesModules`, `IpSets`, `IptablesPersistence`/`Ip6tablesPersistence`);
two operations port the baseline's baseline (`chain`, `rule` — the latter
enhanced with typed match extensions) and six are originals (`policy`,
`flush`, `zero`, `save`, `restore`, `ipset`). Every operation takes
`version=4|6` (except `ipset`, which is family-agnostic at the container
level), so IPv6 parity is one argument, not a parallel module.

The privilege contract is uniform: reading the tables needs CAP_NET_ADMIN,
so every table-reading fact is a two-tier root read. The cheap tier runs
`cmd || sudo -n cmd` — a root login or a host whose iptables commands are
world-readable answers directly, and any other login retries through
passwordless sudoers. A nonzero first attempt is classified from its error
signature, never from emptiness (an empty ruleset is real state): a refusal
(`permission denied`, `must be root`, `a password is required`, …) re-reads
the command elevated — through the inventory's configured run-as user and
password, with the tool itself chosen per host rather than hard-coded — and
the elevated answer is what parses. A login the elevation still cannot
satisfy fails loud with
[`PrivilegeError`][reemote.hosts.PrivilegeError] rather than silently
reading the empty default, and a missing binary surfaces as
[`CommandNotFoundError`][reemote.hosts.CommandNotFoundError]. A host with
*nothing* to elevate with is neither: the table is unobservable rather than
refused, so the facts answer the unconfigured shape (`{}`, `[]`) and
`IptablesPersistence` answers "drifted", because a snapshot reemote cannot
read is not one it can trust as matching — see
[The host-chosen elevated read](../hosts.md#the-host-chosen-elevated-read).
The `IptablesTables` siblings read world-readable `/proc` files and
`IptablesModules` reads `lsmod`, so they need no elevation; the
`IptablesVersion` siblings run an unguarded `--version` (no privilege
needed). Every mutating operation needs root: flag the request `sudo=True`.

Deliberately absent, with the resolution recorded: a `bulk_rule(rules=[...])`
operation — `op()` arguments must be hashable, so a list of rule dicts
cannot be a request; the atomic bulk surface is `restore` over a host-side
snapshot file, uploaded with `files.put` when it lives on the controller
(see `examples/modules/iptables/iptables_restore.py`). Connection-tracking
*table* visibility (`conntrack -L`) — a different subsystem with its own
tooling, out of scope for the iptables surface. High-level `nat`/`log`
wrapper operations — `rule` already covers DNAT/SNAT/MASQUERADE/REDIRECT
(`to_destination`/`to_source`/`to_ports`, validated against `table="nat"`)
and LOG (`log_prefix` plus the typed `log_level`); a wrapper would duplicate
the comparison logic. An `exact` reordering flag and a `rule_at_position`
reconciler — `position` inserts a *new* rule at a line number, but moving an
existing rule is a flush-and-reapply workflow (`restore`), not an idempotent
single-rule state. `IptablesDefaultPolicies`/`IptablesNatRules` convenience
facts — `IptablesChains` already answers policies and every rule fact takes
a `table` argument. A standalone `match` helper operation — the typed
matcher parameters on `rule` (conntrack, multiport, limit, ipset, LOG
level, and the ICMP/ICMPv6 type/code matchers) are the first-class
surface, so a match extension that mutates nothing has no operation of
its own. Distro
auto-detection of the persistence path — the iptables-persistent default is
explicit and `save`/`restore` take any path. The hardware module's
`Ipv4Address` entry (of `NetworkDevices`) answers interface addressing; this
module cross-refers it rather than duplicating it.

## Facts

A fact is an asynchronous, queryable resource — never yielded by a
generator — implemented as a `process` coroutine returning the raw value
(over asyncssh in the real implementation). Read facts through
[`FactCache.get`][reemote.core.FactCache.get], which is itself a
coroutine, so results are awaited and cached within a phase step.

`IptablesChains` parses the `:NAME POLICY [pkts:bytes]` lines of
`iptables-save -t <table>` into a chain → policy mapping (baseline parity);
`IptablesRules` parses the `-A` lines into `IptablesRule` definition dicts —
named matches (`chain`, `jump`, `protocol`, `source`, `destination`, the
interfaces), their `not_` negations, the NAT target arguments and every
unmapped flag as sorted `extras` pairs. The `Ip6tables*` siblings flip only
the binary and the SimulatedHost seam field; both families take a `table`
argument (default `filter`), so nat/mangle/raw/security are one argument
away — the baseline's "filter-only emphasis" was never a parsing limitation.

`IptablesRulesOrdered` answers the rule-order *and* rule-counters proposals
with one fact: `iptables -t <table> -L [chain] -n -v -x --line-numbers`
parsed into `IptablesOrderedRule` entries — the 1-based `number` that
`-I`/`-D` address beside the exact `packets`/`bytes` counters (`-x` defeats
the K/M scaling that would make auditing lossy). `-n` keeps addresses
numeric (a fact never blocks on DNS); `chain` narrows the listing and the
`Chain NAME (...)` headers attribute each row.

`IptablesTables` reads `/proc/net/ip_tables_names` — the tables actually
instantiated in the kernel, for conditional logic before touching a table
that may not exist. `IptablesVersion` parses the `--version` banner into an
`IptablesVersionInfo` record (`version`, `backend`): `nf_tables` means the
iptables-nft translation layer, `legacy` the classic kernel tables (the
default when the banner carries no suffix) — the two behave differently for
some extensions, and the two families can differ on one host.
`IptablesModules` lists the loaded `xt_*` match/target modules from
`lsmod`, answering "is this `-m` matcher available here?".

`IpSets` parses `ipset list` into a name → `IpSet` mapping — `type`,
`revision`, `header`, `size_in_memory`, `references` (how many rules use
the set) and the current `members` — the visibility half of the ipset
companion. `IptablesPersistence` compares the live `iptables-save` output
against a snapshot file (default `/etc/iptables/rules.v4`, the
iptables-persistent location) with comment lines stripped on both sides —
the save header's timestamp changes every run, so raw equality would always
drift — and returns a synced bool; an absent file or an empty live read
reads False. `save` and `restore` both read it for idempotence.

## Operations

Operations live in namespace modules so a deploy reads `iptables.rule`,
mirroring the baseline's API. Every operation is an async generator with the
same fixed signature:

```python
async def operation(ctx: OpContext, *args, **kwargs) -> AsyncGenerator[Command, None]:
```

It awaits facts via `ctx.facts`, sets `ctx.changed` and `ctx.reason` where
it decides a change is needed, and yields one descriptor per command that
would mutate the host. Every operation here writes kernel firewall state
(or a root-owned snapshot file), so flag the request `sudo=True`.

### Waiting for the xtables lock

The `chain`, `policy`, `rule`, `flush`, `zero` and `restore` operations accept
`wait: bool | int = False`. The value maps to the native xtables option:

- `False` (the default) omits `-w`, preserving iptables' fail-fast behavior.
- `True` renders `-w`, waiting indefinitely for the xtables lock.
- A non-negative integer renders `-w <seconds>`, bounding the wait; `0`
  renders `-w 0`.

Negative integers and values that are neither booleans nor integers raise
`ValueError` before any fact is read. For example:

```python
yield op(
    iptables.rule,
    name="Allow HTTPS after other firewall managers",
    chain="INPUT",
    jump="ACCEPT",
    protocol="tcp",
    destination_port=443,
    wait=30,
    sudo=True,
)
```

`chain(..., policy=...)` applies the same wait to both its chain and policy
commands. `restore` places `-w` inside the elevated `sh -c` wrapper and
combines it with `noflush=True` when requested. Wait affects command
execution only; it is not part of firewall-state comparison and therefore
does not change idempotence. Read-only facts, `save` (which does not acquire
the mutation lock) and the separate `ipset` command family do not take this
option.

`iptables.chain` (baseline parity) creates (`-N`) or deletes (`-X`) a chain,
idempotent on `IptablesChains`, and optionally sets a built-in chain's
policy in the same request (the baseline's coupled form; the kernel rejects
`-P` on user chains). `iptables.policy` (original) is the standalone
policy surface: it validates the word against ACCEPT/DROP/QUEUE/RETURN
(`ValueError` otherwise) and yields `-P` only when the current policy
differs — a missing chain still plans, failing at apply with
`CommandError`, because an unprivileged fact read must not mask a wanted
change.

`iptables.rule` (baseline parity, enhanced) compares the rule definition —
named matches plus the sorted `extras` pair list — against `IptablesRules`
and yields `-A` (append), `-I` (insert, `append=False` or an explicit
1-based `position`) or `-D` (remove). The typed-matcher extension makes
`ctstate`, `destination_ports`/`source_ports` (multiport), `limit`/
`limit_burst`, `match_set`, `log_level` and the ICMP/ICMPv6 matchers
`icmp_type`/`icmpv6_type`/`icmpv6_code` first-class parameters folded
into the same comparison the baseline's port/comment shortcuts use, so
idempotence works unchanged — `iptables-save` prints the extensions as
ordinary flags and the pair list compares order-independently. One flag
needs more than pair sorting: `--ctstate` carries a comma-separated
*set*, and conntrack packs it into a bitmask that the save output
reprints in its own order, so a request for `ESTABLISHED,RELATED` reads
back as `RELATED,ESTABLISHED`. Both sides of the membership test are
canonicalized instead — the parts of every set-valued flag sorted — while
the rendered command keeps the caller's order, and `--dports`/`--sports`
stay outside that allowlist because multiport round-trips unchanged. The ICMP
matchers normalize a symbolic type to the numeric form the save file
prints (`echo-request` → `8`, `router-solicitation` → `133`), and the
protocol's match module is looked up in a protocol→module map rather than
guessed from the protocol name — so `-p ipv6-icmp` records `-m icmp6` (the
extension `ip6tables-save` actually prints) and the module-less protocols
(`all`, numeric) record no `-m` at all, which is what makes an ICMPv6 rule
converge instead of re-appending on every deploy (issue #49). `comment`
is the reliable idempotency/auditing marker; `extras` remains the escape
hatch for anything untyped. NAT target arguments are validated against
`table="nat"` and the jump, the baseline's guards preserved verbatim.

`iptables.flush` (original) flushes one chain or a whole table, idempotent
on `IptablesRules` — an empty scope is a no-op, so a flush never shows
changed twice; policies and user chains survive (only `-P`/`-X` touch
those). `iptables.zero` (original) is deliberately **stateless**: counters
grow with every packet, so "already zero" is never a stable state — every
request yields `-Z`, the audit-reset contract (read `IptablesRulesOrdered`,
zero, read again). Zeroing does not change the rule set, so the
Persistence facts stay synced across it.

`iptables.save` (original) snapshots the live rules to a host-side file
(`sh -c 'iptables-save > path'`, so the elevation covers the redirect),
idempotent on `IptablesPersistence`. It deliberately stays **in-place**,
outside the spool-and-install write family (`files.install`, `apt.repo`,
`apk.repository`): its payload is the redirected output of
`iptables-save`, generated on the host from live kernel state, not
controller-computed file text — there is nothing to transform or upload,
and the save header's fresh-per-run timestamp would break the
determinism guard if the snapshot were captured and spooled back (the
same reason `mysql.dump` and `postgresql.dump` stay in place).
`iptables.restore` (original) is the
atomic bulk-apply surface: `iptables-restore` applies the whole file or
fails without partial state, idempotent on the same fact (`noflush=True`
merges instead of replacing). Both take a HOST-side path — reemote
transfers are IO-only, so a controller-side snapshot rides `files.put`
first. Reloading at boot is the distro's netfilter-persistent service, not
an operation's job.

`iptables.ipset` (original — the baseline has no ipset support) manages a set
and its members, idempotent on `IpSets`: `present=True` creates a missing
set (`-exist` tolerates a stale read) and adds the missing entries in
sorted order; an existing set of a different type raises `ValueError`
rather than silently recreating it. Membership is additive;
`present=False` with entries removes just those, and with no entries
destroys the set (a referenced set fails at apply — the kernel rejects
it). Pair it with `rule`'s `match_set` to replace thousands of per-address
rules with one set match.

## Example

The read-only fact-gathering scripts under
[`examples/modules/iptables/`](../examples/modules/iptables.md) gather one
fact each over `gather_fact` on the inventory file named by `--inventory`
(e.g. `inventory.json`), on its Ubuntu and
RedHat hosts (iptables drives netfilter, which the Alpine demo host's kernel
ships none of — the `is_iptables_host` guard filters the host list
before the fan-out): `iptables_iptables_chains.py`,
`iptables_ip6tables_chains.py`, `iptables_iptables_rules.py`,
`iptables_ip6tables_rules.py`, `iptables_iptables_rules_ordered.py`,
`iptables_ip6tables_rules_ordered.py`, `iptables_iptables_tables.py`,
`iptables_ip6tables_tables.py`, `iptables_iptables_version.py`,
`iptables_ip6tables_version.py`, `iptables_iptables_modules.py`,
`iptables_ip_sets.py`, `iptables_iptables_persistence.py`,
`iptables_ip6tables_persistence.py` and
`iptables_iptables_rules_password_sudo.py`.

The operation scripts beside them demonstrate `iptables.chain`
(`iptables_chain.py`, the LOG_DROP user chain twice), `iptables.policy`
(`iptables_policy.py`, FORWARD DROP — compile-checked, not executed on
the shared hosts), `iptables.rule` (`iptables_rule.py`, the typed
`limit` matcher twice, and `iptables_rule_icmp.py`, the typed
ICMP/ICMPv6 matchers — IPv4 ping plus the IPv6 SLAAC types, each twice),
`iptables.flush`
(`iptables_flush.py`, a create → seed → flush → no-op composition on a
demo chain), `iptables.zero` (`iptables_zero.py`, the stateless contract),
`iptables.save` (`iptables_save.py`, the idempotent default-path save),
`iptables.restore` (`iptables_restore.py`, the `files.put` + restore bulk
recipe) and `iptables.ipset` (`iptables_ipset.py`, the blacklist set and
its entries twice). All are rendered on the
[iptables examples page](../examples/modules/iptables.md), and every one of
them — fact script or operation request — stays off the Alpine host. Each
script takes `--inventory`, assumes iptables and ipset are already provisioned
with `provision_iptables.py --inventory inventory.json --present True`, and
undoes its own host changes in a cleanup pass (`iptables_zero.py` excepted —
zeroed counters cannot be restored; `iptables_restore.py` snapshots the live
ruleset first and reloads it); the operation scripts also take `--check` for
a dry-plan-only run.

--->
