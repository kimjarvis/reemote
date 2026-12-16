# Module examples: firewalld

Scripts under `examples/modules/firewalld/` — one per fact or operation of the
[`firewalld`](../../modules/firewalld.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The read-only fact-gathering examples (`firewalld_firewalld_status.py`
reading `FirewalldStatus`, `firewalld_firewalld_default_zone.py` reading
`FirewalldDefaultZone`, `firewalld_firewalld_zones.py` reading
`FirewalldZones` in **both** configuration scopes side by side,
`firewalld_firewalld_services.py` reading `FirewalldServices`,
`firewalld_firewalld_ipsets.py` reading `FirewalldIpSets`,
`firewalld_firewalld_policies.py` reading `FirewalldPolicies`, both in the
permanent scope, and `firewalld_firewalld_status_password_sudo.py` reading
`FirewalldStatus` through an attached
`privilege` section, all over `gather_fact`) are not rendered here — they read
a single fact, and the facts themselves are documented on the
[`firewalld` module page](../../modules/firewalld.md). Each reads the
inventory file named by `--inventory` (for example
`--inventory inventory.json`, validated up front with
`validate_inventory`) and guards on the `"RedHat"` family: `is_redhat`
filters the host list before the `gather_fact` fan-out, and the operation
scripts below carry `when=is_redhat` on every request. The reads are
two-tier (the module's privilege note): a login-user command, a
passwordless `sudo -n` retry, then — when the probe is *denied*,
recognised by an error signature and never by empty output — an elevated
re-read through the inventory's configured privilege. The plain fact
scripts run key-based and stop at the `sudo -n` rung, reading the empty
value on an unprivileged login rather than failing; the password-sudo
script attaches a `sudo_user`/`sudo_password` `privilege` section so the
elevated rung carries a credential and a refusal no longer masquerades as
`running=False`. A stopped daemon or a host without firewalld still reads
the empty value on either tier — that nonzero answer is real state the
wrapper gates to zero, not a refusal — so those gathers stay safe on any
Linux target. A refusal the elevation cannot satisfy raises `PrivilegeError`;
a missing `firewall-cmd` raises `CommandNotFoundError` — name your own
machines in the inventory file passed with `--inventory` (e.g.
`inventory.json`) before executing.

The provisioning helper (`provision_firewalld.py`) is not rendered here — it
is the standalone prerequisite and teardown program, not a per-fact
demonstration. It is run separately from the examples with a required
inventory file (`--inventory`, `-i`, help "inventory file", no default) and
a boolean desired state (`--present`, `-p`): `--present True` (also
`-p=True`) installs the `firewalld` RPM and starts/enables the `firewalld`
systemd unit on the supported `"RedHat"` hosts, and `--present False` (also
`-p=False`) stops/disables the unit, unloads `xt_set` when loaded on a host
that still has firewalld installed (the EL `ipset` `%preun` scriptlet exits 1
after its own successful unload and would otherwise leave the auto-installed
`ipset` package behind), and removes the package again, on the supported hosts
only. A host already left with an orphaned `ipset` package by such an aborted
earlier transaction is not repaired automatically: firewalld is already gone,
so `--present False` skips the unload and the removal is a no-op there; clear
that residue once with `dnf remove ipset`. The operation scripts below assume
firewalld is already present and running on their hosts and do not provision it
themselves; they only import utility functions such as `inventory_parser()`
and `SUPPORTED_FAMILIES` from the helper. Every operation script takes a
`-c`/`--check` switch that prints the dry plan and makes no host changes;
stateful operation scripts restore the state they changed in a `finally`
pass (lockdown and panic ensure the safe off state without reverting it,
and reload is stateless); the firewalld package installed by the
provisioner stays installed. firewalld's daemon
performs the privileged kernel work, so `firewall-cmd` mutations succeed
even when sudo lands in a confined SELinux domain — unlike the raw
`iptables` examples, whose netlink calls the confined domain blocks.

## Creating a custom zone (then reloading it into runtime)

The zone operation: `firewalld.zone` manages a zone's existence and
properties, idempotent on the
[`FirewalldZones`][reemote.modules.firewalld.firewalld.FirewalldZones]
fact. Existence is permanent-only — `--new-zone` has no runtime form —
and so are the target/short/description properties: firewall-cmd rejects
a runtime `--set-target`/`--set-short`/`--set-description` ("Option can be
used only with --permanent"), so they are set in the permanent scope and
the runtime copy inherits them on the reload below. The fact reads the
`short`/`description` from each zone's definition XML rather than the
`--list-all-zones` text — firewall-cmd never prints the display lines
(issue #116) — so a matching text converges as a no-op instead of
re-issuing `--set-short` on every apply. The
script ensures a `webapp` zone with an ACCEPT target twice (the second a
guaranteed no-op in the apply phase through the fresh per-step fact
cache) and then yields [`firewalld.reload`][reemote.modules.firewalld.firewalld.reload]
— the stateless bridge that copies the new permanent zone into the
runtime configuration so later membership operations find it in both
scopes. An unbound zone changes no packet flow, so the composition is
safe to run live. The requests are flagged `sudo=True`.

::: firewalld_zone
    options:
      members: []

## Enabling a service in a zone

The zone membership operation: `firewalld.zone_service` attaches a service
by name — here the built-in `http` bundle to `public` — idempotent on the
[`FirewalldZones`][reemote.modules.firewalld.firewalld.FirewalldZones]
fact per scope, dual-applying permanent first so the opening both
survives a reboot and takes effect immediately, without a reload. The
script yields the same request twice and unbinds the service again in its
restore pass when the zone did not originally list it; a zone missing
from a scope is skipped with an explicit reason rather than a
guaranteed-fail command. The requests are flagged `sudo=True`.

::: firewalld_zone_service
    options:
      members: []

## Opening a raw port

The port operation: `firewalld.port` opens a single `port/protocol` or a
range in a zone — here both `8080/tcp` and the range `5000-5100/udp` in
`public` — idempotent on the same
[`FirewalldZones`][reemote.modules.firewalld.firewalld.FirewalldZones]
fact, with the shape and the 65535 upper bound validated statically
(`ValueError` before any command is planned). Prefer `zone_service` when
a named bundle exists; raw ports are the one-off opening. The script
yields each opening twice and closes the absent ones again in its restore
pass. The requests are flagged `sudo=True`.

::: firewalld_port
    options:
      members: []

## Binding an interface (the rebind special case)

The interface operation: `firewalld.interface` binds an interface to a
zone — here `eth1` to `internal`, the classic two-NIC split. The present
direction renders `--change-interface`, not `--add-interface`: an
interface lives in exactly one zone, so binding it *moves* it out of
whatever zone holds it. Idempotent on the
[`FirewalldZones`][reemote.modules.firewalld.firewalld.FirewalldZones]
fact per scope; NetworkManager may re-assert its connection-profile zone
on the next interface restart. The script captures the interface's
original zone and rebinds or unbinds it in its restore pass; rebinding
the interface a deploy is connected through can drop the SSH session, so
target a second NIC. The requests are flagged `sudo=True`.

::: firewalld_interface
    options:
      members: []

## Binding a source subnet

The source operation: `firewalld.source` binds an IP, CIDR, MAC or
`ipset:name` reference to a zone, so traffic *from* that source is
filtered by the zone's rules regardless of the arriving interface — here
the management subnet to `trusted` (source bindings take precedence over
interface bindings). Idempotent on the
[`FirewalldZones`][reemote.modules.firewalld.firewalld.FirewalldZones]
fact per scope. The script unbinds the subnet again in its restore pass
when the zone did not originally list it. The requests are flagged
`sudo=True`.

::: firewalld_source
    options:
      members: []

## Managing a rich rule (exact-string membership)

The rich rule operation: `firewalld.rich_rule` manages firewalld's rich
language without ever parsing or rewriting it — the *exact string* is
ensured present or absent in the zone's verbatim rule list, so a
reordered spelling is a different rule; keep it in one module-level
constant, as the script does. The descriptor quotes the rule with
`shlex` so the embedded double quotes survive the shell. Idempotent on
the [`FirewalldZones`][reemote.modules.firewalld.firewalld.FirewalldZones]
fact per scope. The script removes the rule again in its restore pass when
the zone did not originally list it. The example rule narrows SSH to the
management subnet, so review it before applying on a live host. The
requests are flagged `sudo=True`.

::: firewalld_rich_rule
    options:
      members: []

## Allowing a portless protocol

The protocol operation: `firewalld.protocol` allows an IP protocol by
name — here `gre`, which has no port number at all, so neither a port
rule nor a service bundle's port list can express it (`esp`/`ah` for
IPsec are the other common cases). Idempotent on the
[`FirewalldZones`][reemote.modules.firewalld.firewalld.FirewalldZones]
fact per scope. The script removes the protocol again in its restore pass
when the zone did not originally list it. The requests are flagged
`sudo=True`.

::: firewalld_protocol
    options:
      members: []

## Blocking an ICMP type

The ICMP block operation: `firewalld.icmp_block` blocks an ICMP type by
name — here `echo-request` in `public`, stopping ping answers. A zone
with `icmp-block-inversion` enabled treats the block list as an *allow*
list instead; [`firewalld.icmp_block_inversion`][reemote.modules.firewalld.firewalld.icmp_block_inversion]
manages that interpretation, while this operation manages the list only.
The
[`FirewalldZones`][reemote.modules.firewalld.firewalld.FirewalldZones]
fact's `icmp_block_inversion` field shows which interpretation is in
force. The script removes the block again in its restore pass when the
zone did not originally list it. The requests are flagged `sudo=True`.

::: firewalld_icmp_block
    options:
      members: []

## Inverting the ICMP block list

The inversion operation:
[`firewalld.icmp_block_inversion`][reemote.modules.firewalld.firewalld.icmp_block_inversion]
turns the zone's ICMP block list into an **allow list** — every unlisted type
is blocked. The script enables inversion on the built-in `drop` zone, which
is normally unbound, twice to demonstrate change-then-no-op through the fresh
apply-phase fact cache. It compares the `icmp_block_inversion` boolean in
[`FirewalldZones`][reemote.modules.firewalld.firewalld.FirewalldZones] per
scope; `enabled=False` renders the `--remove-icmp-block-inversion` pair.
The restore pass captures and restores both scopes, not just permanent state.
Binding traffic you need to a zone with inversion enabled and no
allow-list entries blocks its ICMP, so review the zone before applying.
The requests are flagged `sudo=True`.

::: firewalld_icmp_block_inversion
    options:
      members: []

## Enabling intra-zone forwarding

The forwarding switch:
[`firewalld.forward`][reemote.modules.firewalld.firewalld.forward] permits
traffic to route between interfaces bound to the same zone. It is distinct
from `forward_port`: no individual destination or port rule is changed. The
script enables the `public` zone's `forward` boolean twice and compares the
[`FirewalldZones`][reemote.modules.firewalld.firewalld.FirewalldZones] fact
per scope; `enabled=False` renders `--remove-forward`. Its restore pass
captures and restores both runtime and permanent state. Review the zone's
interfaces before enabling routing on a live host. The requests are
flagged `sudo=True`.

::: firewalld_forward
    options:
      members: []

## Forwarding a port

The forward operation: `firewalld.forward_port` redirects
`port`/`protocol` to `to_port` and/or `to_addr` — here two rules:
80/tcp to 8080 on the same host (the unprivileged-app-behind-the-well-known-port
setup) and 5432/tcp to 10.0.0.5:5432 on another machine. At least one
destination is required (`ValueError` otherwise); a `to_addr` redirect to
another machine additionally needs `firewalld.masquerade` for the return
path. The same-host rule passes an explicit empty `to_addr=""` so the
value the operation builds matches firewall-cmd's canonical
`port=80:proto=tcp:toport=8080:toaddr=` listing spelling and repeated
runs converge; the operation compares this value exactly against the
[`FirewalldZones`][reemote.modules.firewalld.firewalld.FirewalldZones]
fact's `forward_ports`. The script yields each rule twice and removes each
again in its restore pass when the zone did not originally list it. The
requests are flagged `sudo=True`.

::: firewalld_forward_port
    options:
      members: []

## Toggling masquerading

The masquerade operation: `firewalld.masquerade` toggles source NAT on a
zone — the prerequisite for cross-machine `forward_port` rules and for a
gateway host sharing its uplink. Idempotent on the
[`FirewalldZones`][reemote.modules.firewalld.firewalld.FirewalldZones]
fact's `masquerade` boolean per scope; `enabled=False` renders the
`--remove-masquerade` pair. The restore pass captures and restores both
scopes, not just permanent state. The requests are flagged `sudo=True`.

::: firewalld_masquerade
    options:
      members: []

## Defining a custom service bundle

The service operation: `firewalld.service` manages the *definition* — a
named port/protocol bundle, here `webapp` with destination ports
8080/tcp and 8443/tcp, the source-port range 6000-6010/tcp, protocol
`gre` and helper module `nf_conntrack_ftp` — that zones attach by name
with `zone_service`. Definitions are permanent-only (no runtime store),
so there is no `permanent` argument; the runtime picks the definition up
on the next reload. Members are additive and the tuples keep every
request hashable. Idempotent on a single `--info-service` probe of the one
definition, not on the
[`FirewalldServices`][reemote.modules.firewalld.firewalld.FirewalldServices]
table (one CLI round-trip per shipped definition, ~50s a read — issue
#115). The probe greps the definition XML for the `short`/`description`
display text, which `--info-service` never prints (issue #116), so a
matching text converges instead of re-issuing `--set-short` on every
apply. The restore pass deletes the definition and reloads when the
permanent table did not originally list it. The requests are flagged
`sudo=True`.

::: firewalld_service
    options:
      members: []

## Managing an ipset block list

The ipset operation: `firewalld.ipset` manages a named set — here
`blocked`, a `hash:ip` set created with the `family=inet` option and two
RFC 5737 documentation members that a zone source can reference as
`ipset:blocked`. Existence is permanent-only; creation options are
applied by `--new-ipset` alone, entries dual-apply and are additive (an
intrusion responder's runtime additions survive), and a type mismatch on
an existing set raises `ValueError` rather than silently rebuilding it.
Idempotent on the
[`FirewalldIpSets`][reemote.modules.firewalld.firewalld.FirewalldIpSets]
fact. The restore pass deletes the set and reloads when the permanent
table did not originally list it, or removes the entries the demo added
to a pre-existing set. The requests are flagged `sudo=True`.

::: firewalld_ipset
    options:
      members: []

## Ensuring the default zone

The default zone operation: `firewalld.default_zone` sets the zone that
unbound connections and interfaces land in — here `public`, the firewalld
baseline, so the script *ensures* rather than drifts (a custom default
must exist first: create it with `zone`). `--set-default-zone` writes
both configurations at once, so there is no `permanent` argument.
Idempotent on the
[`FirewalldDefaultZone`][reemote.modules.firewalld.firewalld.FirewalldDefaultZone]
fact; on a stock host both requests are no-ops in both phases, which
makes the script safe to run live. The requests are flagged `sudo=True`.

::: firewalld_default_zone
    options:
      members: []

## Managing lockdown mode

The lockdown operation: `firewalld.lockdown` restricts which local
applications may change the firewall through D-Bus. Turning it on
without a whitelist can lock out NetworkManager and unprivileged
`firewall-cmd` callers, so the script ensures the *normal* state,
`enabled=False` — safe to run live. Runtime-only (no `permanent`
argument), idempotent on the daemon's `--query-lockdown` answer. The
requests are flagged `sudo=True`.

::: firewalld_lockdown
    options:
      members: []

## Managing panic mode (the recovery direction)

The panic operation: `firewalld.panic` is the emergency kill switch —
`--panic-on` drops *all* packets including the deploy's own SSH session,
which is why the script ensures `enabled=False`, the recovery direction
that turns panic off on a host someone panicked. Never enable it in a
remote deploy without out-of-band access. Runtime-only (no `permanent`
argument), idempotent on the daemon's `--query-panic` answer; ensuring
off is safe to run live. The requests are flagged `sudo=True`.

::: firewalld_panic
    options:
      members: []

## Reloading the firewall (the stateless contract)

The reload operation: `firewalld.reload` bridges firewalld's two
configurations — `reload` (permanent to runtime, keeping connection
state), `complete_reload` (the same, dropping connection state) and
`runtime_to_permanent` (the reverse); an unknown mode raises
`ValueError`. Unlike every other firewalld operation it is **stateless**:
a reload is an event, not a state, so it always yields and always reports
changed, in both phases — which is why the script yields it *once*
rather than the twice-for-idempotence pattern. It belongs after
permanent-only changes (see the zone example above); the dual-apply
membership operations do not need it. The script keeps to the neutral
`reload` mode — `complete_reload` drops connection state and
`runtime_to_permanent` writes the runtime out to disk, so neither can be
undone here — and `--check` stops after the plan. The request is flagged
`sudo=True`.

::: firewalld_reload
    options:
      members: []