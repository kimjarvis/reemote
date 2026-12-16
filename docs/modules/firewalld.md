# firewalld module

The `firewalld` module drives the running firewalld daemon through its
`firewall-cmd` CLI — reading status, zones, services, ipsets and policies, and
reconciling zones, ports, service assignments, ipsets and rich rules at runtime
or permanently. Custom service definitions are permanent-only, and policies are
read-only; the module does not install `firewalld` or manage its service, so
compose [`systemd`](systemd.md) for the daemon.

::: reemote.modules.firewalld.firewalld
    options:
      show_root_heading: false
      members:
        - FirewalldDefaultZone
        - FirewalldIpSet
        - FirewalldIpSets
        - FirewalldPolicies
        - FirewalldPolicy
        - FirewalldService
        - FirewalldServices
        - FirewalldStatus
        - FirewalldStatusInfo
        - FirewalldZone
        - FirewalldZones
        - default_zone
        - forward
        - forward_port
        - icmp_block
        - icmp_block_inversion
        - interface
        - ipset
        - lockdown
        - masquerade
        - panic
        - port
        - protocol
        - reload
        - rich_rule
        - service
        - source
        - zone
        - zone_service



<!---

`reemote.modules.firewalld.firewalld` gives complete control over and
visibility of the firewalld daemon — the default firewall on RHEL, RedHat,
Fedora, openSUSE and friends — through the `firewall-cmd` CLI. The baseline
ships **no firewalld module at all**, so every fact and operation here is a
reemote original: six facts (`FirewalldStatus`, `FirewalldDefaultZone`,
`FirewalldZones`, `FirewalldServices`, `FirewalldIpSets`,
`FirewalldPolicies`), five entry records and eighteen operations (`zone`,
`zone_service`, `port`, `interface`, `source`, `rich_rule`, `protocol`,
`icmp_block`, `icmp_block_inversion`, `forward`, `forward_port`, `masquerade`,
`service`, `ipset`, `default_zone`, `lockdown`, `panic`, `reload`). The transport is the CLI,
not D-Bus: no `dbus-python` dependency on the target, and every read is a
single shell round-trip (the multi-object facts loop `--info-service` /
`--info-ipset` / `--info-policy` behind echo markers inside one `sh -c`).

The daemon keeps TWO configurations — runtime (what the kernel enforces
now) and permanent (what the next reload or reboot applies) — and the
module makes that split explicit instead of hiding it. The `FirewalldZones`,
`FirewalldIpSets` and `FirewalldPolicies` facts take a `permanent` argument
(default `False`, the runtime scope); the operations default to
`permanent=True` and **dual-apply**: the permanent command is yielded
first and the runtime one second, so a change both survives a reboot and
takes effect immediately without a reload, and a failed runtime command
still leaves the change persisted. `permanent=False` is runtime-only.
Existence is the exception firewalld itself dictates: zones, service
definitions and ipsets are created permanent-only (`--new-zone`,
`--new-service`, `--new-ipset` have no runtime form) and appear at runtime
after `firewalld.reload` — which is still shipped as the explicit bridge
(`reload`, `complete_reload`, `runtime_to_permanent`), deliberately
stateless because a reload is an event, not a state. A zone's
`target`/`short`/`description` properties are permanent-only for the same
reason: firewall-cmd rejects a runtime `--set-target`/`--set-short`/
`--set-description`, so `zone` manages them in the permanent scope alone
(`permanent=False` skips them with a reason) and the runtime copy
inherits them on the next reload. `default_zone` writes
both scopes in one command; `lockdown` and `panic` are runtime-only daemon
switches with no permanent form.

The privilege contract is uniform: every fact read is a two-tier root
read. The cheap tier runs `cmd || sudo -n cmd` (for the composite
`firewall-cmd` listings, the whole shell loop, not its inner commands) — a
root login or a NOPASSWD sudoers rule reads the full state, any other login
retries through passwordless sudoers. A nonzero attempt is classified from
its error signature, never from emptiness: a stopped daemon (`--state`
exit 1) and a negative `--query-*` are real state the wrappers gate to a
zero exit, while a refusal (`permission denied`, `must be root`, `a
password is required`, `not authorized`, `authorization failed` — polkit's
own wording, which is what a non-privileged `firewall-cmd` listing prints
on a RedHat-family host) re-reads the command elevated —
through the inventory's configured run-as user and password, with the tool
itself chosen per host rather than hard-coded — and the elevated answer is
what parses. A login the elevation still cannot satisfy
fails loud with [`PrivilegeError`][reemote.hosts.PrivilegeError] rather
than silently reading the empty default, and a host without firewalld
surfaces a missing binary as
[`CommandNotFoundError`][reemote.hosts.CommandNotFoundError]. A host with
*nothing* to elevate with is neither: the state is unobservable rather than
refused, so the facts read as unconfigured (`{}`, a stopped daemon) instead
of aborting the run — see
[The host-chosen elevated read](../hosts.md#the-host-chosen-elevated-read).
Every mutating operation needs root: flag the request `sudo=True`.

Version handling is a read, not a raise: `FirewalldStatus` keeps the
daemon `version` beside `running` (the capability probe), and
`FirewalldPolicies` reads `{}` on a daemon older than 0.9 — the guard
masks the unknown `--get-policies` option and the marker loop never runs —
so the same deploy is safe against older daemons and can branch on the
version field in its own logic.

Deliberately shaped, with the resolution recorded: the Discussion
proposal's `firewalld.config` umbrella (default zone + lockdown) is split
into the single-purpose `default_zone` and `lockdown` operations; its
`rich_rules` fact is folded into `FirewalldZones` (each zone record keeps
its `rich_rules` verbatim, beside `forward_ports` and `icmp_blocks`), so
one fact answers everything the membership operations compare against.
The `service` name collision between the two proposals is resolved by
shipping BOTH: `service` manages the permanent-only definition (a named
port/protocol bundle) and `zone_service` attaches a service by name to a
zone. An `immediate` flag is not needed — the dual-apply default already
covers permanent + runtime, and `permanent=False` is the runtime-only
half. Rich rules are never parsed or rewritten: `rich_rule` ensures the
exact string is present or absent, because a reordered spelling is a
different rule to firewalld. Membership lists are additive on `service`
and `ipset` entries (unlisted members are never removed, so an intrusion
responder's runtime additions survive); a type mismatch on an existing
ipset raises `ValueError` rather than silently rebuilding it. Static
validation guards the plan: port shape and the 65535 bound, zone targets,
`forward_port`'s at-least-one-of `to_port`/`to_addr`, reload modes and a
non-empty default zone all raise `ValueError` before any command is
planned. A zone missing from a scope is skipped with an explicit reason
(`zone X not found in permanent configuration`), never a guaranteed-fail
command — create it with `zone` first. Policy *management* operations are
out of scope for now (the fact provides the visibility; policy objects are
authored between zone pairs and change rarely); direct rules
(`--direct`) are deliberately absent — they bypass the zone model the
module manages. The iptables module remains the surface for raw netfilter
rules and the `ipset` kernel tool itself; `firewalld.ipset` manages the
daemon's own ipset objects that zone sources reference as `ipset:name`.

## Facts

A fact is an asynchronous, queryable resource — never yielded by a
generator — implemented as a `process` coroutine returning the raw value
(over asyncssh in the real implementation). Read facts through
[`FactCache.get`][reemote.core.FactCache.get], which is itself a
coroutine, so results are awaited and cached within a phase step.

`FirewalldStatus` answers `--state` and `--version` behind echo markers in
one shell: `running` plus the `version` string. `FirewalldDefaultZone`
answers `--get-default-zone` (a plain string, `""` only when the daemon
truly reports no default).
`FirewalldZones` parses `--list-all-zones` into a name → `FirewalldZone`
mapping with all sixteen fields — the `(active)` marker, target, interfaces,
sources, services, ports, protocols, forward, masquerade, forward-ports,
source-ports, icmp-block-inversion, icmp-blocks and the rich rules verbatim
(real daemons print rule lines TAB-indented; the parser accepts both
indents). The `short`/`description` display text does not come from the
listing — `firewall-cmd` never prints it (issue #116) — so the same
composite shell also loops `--get-zones` and greps each zone's definition
XML (`/etc/firewalld/zones` shadowing `/usr/lib/firewalld/zones`) as
`ztext:` blocks the parser overlays. `FirewalldServices`,
`FirewalldIpSets` and `FirewalldPolicies` enumerate their objects and run
one `--info-*` per name behind markers, parsing each block into a
`FirewalldService` / `FirewalldIpSet` / `FirewalldPolicy` record; the
service fact appends each definition's XML `short`/`description` (its
`--info-service` prints neither, issue #116), unescaping the entities
firewalld stored, and the service `destination` tokens split on the FIRST
colon so an IPv6 address survives.

## Operations

Operations live in the namespace module so a deploy reads `firewalld.port`,
mirroring the baseline's API shape. Every operation is an async generator with
the same fixed signature:

```python
async def operation(ctx: OpContext, *args, **kwargs) -> AsyncGenerator[Command, None]:
```

It awaits facts via `ctx.facts`, sets `ctx.changed` and `ctx.reason` where
it decides a change is needed, and yields one descriptor per command that
would mutate the host. Every operation here writes daemon state, so flag
the request `sudo=True`.

`zone` manages existence and the target/short/description properties,
both permanent-only (firewall-cmd has no runtime form for either). The eight membership operations — `zone_service`,
`port`, `interface`, `source`, `rich_rule`, `protocol`, `icmp_block`,
`forward_port` — share one comparison helper over the zone record's
member lists, per scope, permanent first. `interface` renders
`--change-interface` for the present direction (an interface lives in
exactly one zone, so binding moves it); `forward_port` builds the
canonical `port=…:proto=…:toport=…:toaddr=…` spelling from its typed
arguments and compares it exactly against the fact's listing. The three
zone-boolean operations —
`forward`, `icmp_block_inversion` and `masquerade` — compare their respective
`FirewalldZones` fields per scope. `forward` controls intra-zone routing
between interfaces, not port redirection; `icmp_block_inversion` turns the
ICMP block list into an allow list, while `icmp_block` manages its entries.
`service` and `ipset` manage the permanent-only definitions plus their
additive members; `service` reads its one definition through a targeted
`--info-service` probe rather than the `FirewalldServices` table, whose
loop costs one CLI round-trip per shipped definition (issue #115) — and
that probe greps the definition XML for the `short`/`description` the
`--info-service` output never prints, so the operation converges instead
of re-issuing `--set-short` on every apply (issue #116);
`default_zone`, `lockdown` and `panic` are the
single-setting daemon switches; `reload` is the stateless bridge between
the scopes.

## Example

The read-only fact-gathering scripts under
[`examples/modules/firewalld/`](../examples/modules/firewalld.md) gather
one fact each over `gather_fact` on the RedHat hosts from the inventory
file named by `--inventory` (e.g. `inventory.json`), validated with
`validate_inventory`, filtered by the `is_redhat` guard before the fan-out:
`firewalld_firewalld_status.py`, `firewalld_firewalld_default_zone.py`,
`firewalld_firewalld_zones.py` (both scopes side by side),
`firewalld_firewalld_services.py`, `firewalld_firewalld_ipsets.py`
(permanent) and `firewalld_firewalld_policies.py` (permanent).

The operation scripts beside them assume the daemon was provisioned with
`provision_firewalld.py --inventory inventory.json --present True`, accept
`--inventory` and a `--check` dry run, and stateful ones restore their own
artifacts (lockdown and panic ensure the safe off state without reverting
it, and reload is stateless). They demonstrate `firewalld.zone`
(`firewalld_zone.py`, the webapp zone twice then a reload),
`firewalld.zone_service` (`firewalld_zone_service.py`, http in public),
`firewalld.port` (`firewalld_port.py`, 8080/tcp and a 5000-5100/udp
range), `firewalld.interface`
(`firewalld_interface.py`, the eth1 rebind), `firewalld.source`
(`firewalld_source.py`, the management subnet to trusted),
`firewalld.rich_rule` (`firewalld_rich_rule.py`, the exact-string SSH
rule), `firewalld.protocol` (`firewalld_protocol.py`, gre),
`firewalld.icmp_block` (`firewalld_icmp_block.py`, echo-request),
`firewalld.icmp_block_inversion`
(`firewalld_icmp_block_inversion.py`, inversion on the unbound drop zone),
`firewalld.forward` (`firewalld_forward.py`, intra-zone forwarding),
`firewalld.forward_port` (`firewalld_forward_port.py`, 80 to 8080 and
5432 to 10.0.0.5:5432), `firewalld.masquerade`
(`firewalld_masquerade.py`), `firewalld.service`
(`firewalld_service.py`, the webapp bundle with destination ports, a
source-port range, a protocol and a helper module), `firewalld.ipset`
(`firewalld_ipset.py`, the blocked set with the `family=inet` option),
`firewalld.default_zone`
(`firewalld_default_zone.py`, ensuring the public baseline),
`firewalld.lockdown` (`firewalld_lockdown.py`, ensuring off),
`firewalld.panic` (`firewalld_panic.py`, ensuring off — panic-on would
drop the deploy's own SSH session) and `firewalld.reload`
(`firewalld_reload.py`, the stateless contract). All are rendered on the
[firewalld examples page](../examples/modules/firewalld.md).

--->
