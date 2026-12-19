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
the [`iptables` module page](../../modules/iptables.md). They read the
inventory file named by `--inventory` (for example `--inventory inventory.json`,
validated up front with `validate_inventory`), but they gather on the
**guarded** hosts only: every script applies the `is_iptables_host`
predicate (`host.family in ("Ubuntu", "RedHat")`) to the materialized host
list before the `gather_fact` fan-out — `gather_fact` takes no `when`
parameter of its own, so filtering the list is the direct equivalent of
the driver skipping a guarded request — and names the hosts it left out on
a `== Skipped (when guard is_iptables_host): ... ==` line.
`iptables_ip_sets.py` guards one step further: it probes the hosts the family
predicate kept (one elevated, read-only `ipset list -n`) and filters the
gather with `supports_ipsets`, so its skip line names the Alpine host *and*
any host whose kernel refuses `ipset`. The iptables
module drives netfilter and the `Alpine` family ships none, so no Alpine
host is connected, probed or printed by any of them. The root-reading facts
are two-tier (the module's privilege note): a
login-user command, a passwordless `sudo -n` retry, then — when the probe
is *denied*, recognised by an error signature and never by empty output (an
empty ruleset is real state) — an elevated re-read through the inventory's
configured privilege, which elevates with `sudo` on both families. The
plain fact scripts run key-based and stop at the `sudo -n` rung;
`iptables_iptables_rules_password_sudo.py` narrows the suite further — it
stays `is_redhat`-filtered, because its attached `sudo_user`/`sudo_password`
`privilege` section models a password-sudo RedHat host, which leaves the
Ubuntu and Alpine hosts on its skip line. A refusal the elevation cannot
satisfy raises `PrivilegeError`; a missing `iptables-save` raises
`CommandNotFoundError`. The netfilter dependency is exactly what the guard
encodes: on a host whose running kernel ships no `nf_tables`/`ip_tables`
modules — the Alpine demo host, booted into a netfilter-less `-virt` kernel
— the command-backed facts (`IptablesChains`/`IptablesRules`/`IpSets`/
`IptablesPersistence` and the `-L` listing) fail with `Failed to initialize
nft: Protocol not supported`, so the suite declines that family instead of
probing it, while the Ubuntu and RedHat demo kernels do ship netfilter.
The Enterprise Linux 10 demo kernel ships netfilter but installs no `xt_*`
match module — they arrive with `kernel-modules-extra`, present there only
for its other kernel — so its `iptables` (nf_tables backend) translates what
it can express natively and fails with exit 4 on every match that needs the
compat path: rules EL 9 accepted. The scripts below answer that in one of two
ways: they either restrict themselves to a rule shape every version accepts
(a protocol/port/source match, `limit`, which needs no module) or they probe
the host control-side and skip an unsupported one cleanly. Name your own
netfilter-capable machines in the inventory file passed with `--inventory`
(e.g. `inventory.json`) before executing.

The provisioning helper (`provision_iptables.py`) is not rendered here — it is
the standalone prerequisite and teardown program, not a per-fact
demonstration. It is run separately from the examples with a required inventory
file (`--inventory`, `-i`, help "inventory file", no default) and a boolean
desired state (`--present`, `-p`): `--present True` (also `-p=True`) provisions
iptables and ipset on the Ubuntu and RedHat hosts through the family's own
manager (`apt` on Ubuntu, `dnf` on RedHat) under `sudo`, idempotently; it
contacts no Alpine host (netfilter is absent there and the helper has no Alpine
provisioner). `--present False` (also `-p=False`) removes `ipset` on both
families and deliberately keeps `iptables`. The base-image rule it follows is
per image, not per family — the question is whether the package was there
before the directory ran — and every demo image ships the `iptables` deb or RPM
(a freshly initialised Ubuntu host answers `/usr/sbin/iptables` present and
`ipset` absent, exactly the gap the provisioner records), so the `iptables`
half of provisioning is a fact-gated no-op on a converged host and purging it
would leave the host *below* its pre-sweep state. It would also break other
directories that never install it: podman's netavark selects the iptables
firewall driver — 1.4.0, Ubuntu 24.04's packaged version, does — and a
container then fails network setup with `netavark: No such file or directory`,
while the firewalld examples and `examples/roles/firewall.py` shell the client
out directly. The scripts below assume iptables and ipset are already present
on their hosts and do not provision them themselves; they only import utility
functions such as `inventory_parser()` from the helper. Most examples remove
the host changes they make in a cleanup pass — a created chain or rule, a
written snapshot file, a created ipset — while `iptables_zero.py` resets
counters that cannot be restored.

The nine operation scripts below open directly with their operation: like the
fact scripts they assume the tools are present on both families (run
`provision_iptables.py --inventory inventory.json --present True` first), so
the exit-masked iptables facts read cleanly in the prepare phase. Every
request carries `when=is_iptables_host`, the same
module-level predicate the fact scripts filter on: it reads only the static
`host.family`, passes on the `Ubuntu` and `RedHat` hosts and fails on the
netfilter-less `Alpine` one, whose slot the driver reports as
`[skipped: when guard is_iptables_host]` and never materializes — no fact
is read there and no command is sent. Both families elevate with `sudo`
(CAP_NET_ADMIN). Every operation script also takes `--check` (`-c`), which
prints the dry prepare-phase plan and stops without making any host change,
and otherwise runs a cleanup pass in a `finally` that undoes its own host
changes (restoring a backup where the change was destructive). A cleanup
failure is printed on its own and never masks the deploy's error. The two
version-fact scripts (`iptables_iptables_version.py`,
`iptables_ip6tables_version.py`) read an *unmasked* `--version` banner, so
they too assume a provisioned `iptables` (the package provides both family
binaries).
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
`sudo`-elevated (CAP_NET_ADMIN) and carries `when=is_iptables_host`. The
cleanup pass deletes the `LOG_DROP` chain again (`present=False`), and
`--check` stops after the dry plan.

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
`sudo`-elevated and carries `when=is_iptables_host`. The cleanup pass
restores the `FORWARD` policy to `ACCEPT` (the script assumes the host's
prior policy was `ACCEPT`), and `--check` stops after the dry plan.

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
idempotence works unchanged. The states inside `ctstate` are compared as a
set too, because conntrack reprints them in its own order
(`ESTABLISHED,RELATED` reads back as `RELATED,ESTABLISHED`) while the
rendered command keeps the caller's. The script accepts a rate-limited
SSH stream — `-m limit --limit 5/min --limit-burst 10` — twice, the
second a guaranteed no-op in apply. `limit` is the matcher the demo
rule uses because the Enterprise Linux 10 demo kernel installs no `xt_*`
match module at all (they arrive with `kernel-modules-extra`, present there
only for its other kernel): its iptables rejects `ctstate`, `comment` and
multiport rules — the exact rules EL 9 accepted — with exit 4, while
`-m limit` needs no module and translates to a native nft limit expression
that lands on every target release. The limit passes as `5/min`, the
abbreviated form `iptables-save` echoes on both, because the round trip
compares literally. Tuple arguments keep every request hashable. Adding an
ACCEPT rule only widens what is allowed, so the script is safe to run
live. Every request is `sudo`-elevated and carries
`when=is_iptables_host`. The cleanup pass removes the rate-limited SSH rule
again (`present=False`), and `--check` stops after the dry plan.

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
guaranteed no-op in apply. This matcher class has no version-common rule
to fall back to: the Enterprise Linux 10 demo kernel installs no `xt_icmp`
module and rejects `--icmp-type`/`--icmpv6-type` matches with exit 4, while
a bare `-p icmp` rule neither demonstrates the round trip nor converges
(`iptables-save` omits the `-m` token its definition carries). Whether the
module is there is a property of the running kernel, not of the
distribution name, so `main` probes it rather than assume it: it reads each
RedHat host's `/etc/os-release` control-side — one read-only `gather_action`
+ `Shell` — and admits only hosts whose distribution major is below 10
(plus every Ubuntu host). Adding ACCEPT
rules only widens what is allowed, so the script is safe to run live. Every
request is `sudo`-elevated and carries `when=supports_icmp_matchers`: a host
the probe declined — like the Alpine host, which has no netfilter — renders
every step as a clean skip and exits 0. The cleanup pass removes the IPv4
echo-request rule and the six IPv6 rules again (`present=False`), and
`--check` stops after the dry plan.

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
The seed deliberately carries no `comment`/`ctstate` matcher: those two ask
the kernel for `xt_comment`/`xt_conntrack`, which the Enterprise Linux 10
demo kernel does not install, so a seeded rule has to stay inside the shape
every target version accepts.
**Compile-checked by the test suite, not executed against the shared demo
hosts**: even a chain-scoped flush is a firewall mutation an operator
should opt into. Every request is `sudo`-elevated and carries
`when=is_iptables_host`. The cleanup pass deletes the `REEMOTE_DEMO` chain
again (`present=False`), and `--check` stops after the dry plan.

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
`sudo`-elevated and carries `when=is_iptables_host`. Zeroing counters is
genuinely irreversible — the prior packet/byte totals are not snapshotted
and cannot be put back — so the script deliberately has no cleanup pass;
`--check` still stops after the dry plan.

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
`/etc/iptables/rules.v4` on Ubuntu — and precedes each save
with an idempotent `files.directory` op that creates the snapshot
directory where the family does not already carry it (`iptables.save`
redirects into the file but does not create a missing parent). The
descriptor wraps the redirect in `sh -c` so the elevated `sudo` covers the
write itself; every request — the snapshot directory op included — carries
`when=is_iptables_host`. Run the save
*after* the rule operations that should survive the reboot. Reloading at
boot is the distro service's job, not this operation's. The cleanup pass
removes the persisted snapshot file again (`files.file present=False`),
leaving the snapshot's parent directory in place, and `--check` stops after
the dry plan.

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
`/tmp`), then restores it twice — `sudo`-elevated and
idempotent on the same
[`IptablesPersistence`][reemote.modules.iptables.iptables.IptablesPersistence]
fact. In prepare the file does not exist yet, so both restores plan as
changes; in apply the first loads it and the second reports no change.
**Compile-checked by the test suite, not executed against the shared demo
hosts**: a default `noflush=False` restore replaces the entire live rule
set (the snapshot keeps INPUT permissive and SSH explicitly allowed, but
replacing a production firewall is always an operator decision). The upload
and both restores carry `when=is_iptables_host`, so an Alpine host receives
no snapshot file and no rule change either. Because the restore replaces the
whole live ruleset, `main` first snapshots the live rules to
`/tmp/reemote-rules-backup.v4` with `iptables.save`, and the cleanup pass
reloads that backup with `iptables.restore` and removes both `/tmp` files.
`--check` prints the dry plan and stops without backing up or restoring.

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
script is safe to run live. An IP set is the one thing here a kernel can
simply not have: the Enterprise Linux 10 demo kernel installs no ipset
module, so every `ipset` call there — including the `IpSets` read above —
exits 1 with `Kernel error received: Invalid argument`. `main` therefore
probes each Ubuntu and RedHat host with one read-only elevated
`gather_action` + `Shell` running `ipset list -n` and keeps the ones that
answered. Every request is `sudo`-elevated and carries
`when=supports_ipsets`, so a host whose kernel refused the probe — like the
Alpine host, which is never contacted at all — skips every step and exits 0.
The cleanup pass destroys the `blacklist` set again (`present=False` with no
entries), and `--check` stops after the dry plan.

::: iptables_ipset
    options:
      members: []