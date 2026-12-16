# hardware module

The `hardware` module exposes read-only facts about the host — block devices and
disk usage, CPU and memory, network interfaces and addresses, default-route
details, `/proc` and DMI/SMBIOS identity, and swap state. It ships no operations;
compose other namespaces to act on what it reports.

::: reemote.modules.hardware.hardware
    options:
      show_root_heading: false
      members:
        - BlockDevice
        - BlockDevices
        - CpuInfo
        - Cpus
        - DefaultIpv4Address
        - DefaultIpv4AddressInfo
        - DiskStat
        - DiskStats
        - DmiInfo
        - Ipv4Address
        - Ipv4Addrs
        - Ipv6Address
        - Ipv6Addrs
        - LsBlk
        - LsBlkNode
        - Memory
        - NetworkDevice
        - NetworkDevices
        - SmbiosInfo
        - SwapEnabled



<!---

`reemote.modules.hardware.hardware` holds the hardware facts — `BlockDevices`,
the mounted block devices and their disk usage read from `df`, `CpuInfo`,
the CPU details reported by `lscpu`, `Cpus`, the number of online CPUs
reported by `getconf`, `DefaultIpv4Address`, the interface carrying the
default route and its primary IPv4 address read from the routing table,
`DiskStats`, the per-device IO counters read from
`/proc/diskstats`, `DmiInfo`, the system identity, BIOS and chassis fields
exposed under `/sys/class/dmi/id/`, `Ipv4Addrs`/`Ipv6Addrs`, the IPv4/IPv6
addresses per network interface, `LsBlk`, the complete block device tree
reported by `lsblk -J`, `Memory`, the total installed memory in MB
reported by `vmstat -s`, `NetworkDevices`, the full network device
details, the last three read from `ip addr show` or `ifconfig -a`,
`SmbiosInfo`, the full SMBIOS/DMI tables decoded by `dmidecode`, and
`SwapEnabled`, whether any swap device or file is currently active read
from `swapon --show`.
`DefaultIpv4Address`, `DiskStats`, `DmiInfo`, `LsBlk`, `SmbiosInfo` and
`SwapEnabled` are reemote originals
with no baseline counterpart: `DefaultIpv4Address` answers the question
`Ipv4Addrs` and `NetworkDevices` deliberately leave open — which of the
listed interfaces is the routable one — by reading the routing table and
pairing it with the device inventory; `DiskStats` and `LsBlk` complement
`BlockDevices`, whose `df` listing only shows mounted filesystems, while
`DmiInfo` and `SmbiosInfo` report the machine's firmware identity —
manufacturer, product name, serial number, BIOS version and chassis
type — for asset tracking and conditional execution.
`BlockDevices`, `DiskStats`, `LsBlk`, `NetworkDevices` and
`DefaultIpv4Address` type their
record dicts as the exported `BlockDevice`, `DefaultIpv4AddressInfo`,
`DiskStat`, `LsBlkNode` and
`NetworkDevice` TypedDicts (the latter with `Ipv4Address`/`Ipv6Address`
address blocks), keeping the outer device-keyed mappings unchanged.
`CpuInfo`, `DmiInfo` and `SmbiosInfo` keep plain dicts because their keys
are dynamic tool labels, and the `Ipv4Addrs`/`Ipv6Addrs` projections keep
their interface → address-string lists — the agreed exceptions to the
"facts return TypedDicts" rule.
It is a fact-only namespace so far: no operations live here yet.

## Facts

A fact is an asynchronous, queryable resource — never yielded by a generator —
implemented as a `process` coroutine returning the raw value (over asyncssh in
the real implementation). Read facts through
[`FactCache.get`][reemote.core.FactCache.get], which is itself a coroutine,
so results are awaited and cached within a phase step. `BlockDevices` takes
no arguments: it runs `df` and returns a dict of device → `BlockDevice`
entry (`{blocks, used, available, used_percent, mount}`), mirroring the baseline's
`hardware.BlockDevices`. Every value stays a raw string — the block counts
and the percentage are not converted to ints, exactly like the baseline. The
header row and any line that does not match the `df` row shape are skipped,
including rows whose device or mount point carries a character outside the
row regex's character classes (e.g. an NFS `host:/export` source), and so is
the `none` pseudo-filesystem; a repeated device keeps the last row. Empty
output (a failed read) reads as `{}`, the baseline's `default = dict`. Because
`df` only lists mounted filesystems, unmounted disks, LVM volumes and raw
devices never appear here — the `LsBlk` sibling reports the complete block
device tree and `DiskStats` the per-device IO counters.

`CpuInfo` also takes no arguments: it runs `LANG=C lscpu` and returns a dict
mapping each `Key: value` row's stripped key to its stripped value, mirroring
the baseline's `hardware.CpuInfo`. A key containing `flag` (case-insensitively,
e.g. `Flags`) has its value split on whitespace into a list of tokens; every
other value stays a raw string. As in the baseline the value is the segment after
the first colon, so a second colon in a value truncates it; lines without a
colon are skipped. Empty output (a failed read) reads as `None`, exactly like
the baseline's `invalid` fixture, and a missing `lscpu` exits 127 — reported as
[`CommandNotFoundError`][reemote.hosts.CommandNotFoundError] rather than
`None` (the baseline's `requires_command` gating is deliberately dropped). The
dict stays plain (no entry TypedDict): its keys are `lscpu`'s open-ended
labels, which vary with the tool version — the agreed dynamic-key
exception to the "facts return TypedDicts" rule.

`Cpus` also takes no arguments: it runs
`getconf NPROCESSORS_ONLN 2> /dev/null || getconf _NPROCESSORS_ONLN` (the
fallback covers platforms without the unprefixed name) and converts the
first output line with `int()`, mirroring the baseline's `hardware.Cpus`.
Anything after the first line is ignored. A first line that is not an
integer reads as `None` — the baseline's `invalid` fixture — as does empty output
(a failed read), which the baseline answers with its `default()` fallback of
`None`.

`DiskStats` also takes no arguments: it runs `cat /proc/diskstats` and maps
each device name to the kernel's IO counters as a `DiskStat` entry of ints
— a reemote original
with no baseline counterpart, reading `/proc/diskstats` directly so no
sysstat package (`iostat`) is required on the target. The eleven classic
counters (`reads_completed`, `reads_merged`, `sectors_read`, `ms_reading`,
`writes_completed`, `writes_merged`, `sectors_written`, `ms_writing`,
`ios_in_progress`, `ms_doing_io`, `weighted_ms_doing_io`) are always
present; a 4.18+ kernel adds the four `discards_*`/`ms_discarding`
counters and a 5.5+ kernel the two `flush_requests`/`ms_flushing`
counters, each group included only when the row carries it. Sectors are
512-byte units, and the counters are cumulative since boot: a single
gather is a snapshot, and a rate needs two gathers subtracted over their
elapsed time. Every row is kept — including `loop`/`ram`/`dm-*` devices —
so the caller can filter; a repeated device keeps the last row. Short
rows, rows with a non-integer counter and columns beyond the flush group
(a future kernel) are skipped or ignored. Empty output (a failed read)
reads as `{}`.

`DmiInfo` also takes no arguments: it runs
`grep -H '' /sys/class/dmi/id/* 2> /dev/null || true` and maps each DMI
identity file's name to its raw value (`sys_vendor`, `product_name`,
`product_serial`, `bios_vendor`, `bios_version`, `bios_date`,
`chassis_type`, ...) — a reemote original with no baseline counterpart.
Reading sysfs needs no `dmidecode` binary and no root for most fields,
so this is the unprivileged sibling of `SmbiosInfo`; the root-only files
(`product_serial`, `product_uuid`, `board_serial`, `chassis_serial`) are
simply absent when the login user cannot read them. Values stay raw
strings: `chassis_type` is the numeric SMBIOS chassis code (e.g. `3`
desktop, `10` notebook, `23` rack mount — `SmbiosInfo` reports the
decoded label instead). The directory's `uevent`/`modalias` entries,
empty values and lines outside the `/sys/class/dmi/id/` prefix are
skipped. A machine without DMI (most containers, many ARM boards and
VMs) has no such directory: the failed read maps to `{}`, so an empty
dict means "no DMI identity available". The dict stays plain (no entry
TypedDict): its keys are the sysfs file basenames the kernel exposes, an
open-ended set — the agreed dynamic-key exception, the same as `CpuInfo`.

`Ipv4Addrs` also takes no arguments: it runs
`ip -j addr show 2> /dev/null || ip addr show 2> /dev/null || ifconfig -a`
and maps each interface carrying IPv4 addresses to the list of those
addresses — the primary address first, then any aliases in listing order —
mirroring the baseline's `hardware.Ipv4Addrs`. Interfaces without an IPv4
address are not part of the dict, and the addresses are the raw strings
the command printed (no octet validation). The baseline implements the fact as
a `ShortFactBase` projection over `hardware.NetworkDevices`; reemote
collapses that indirection into this single class, keeping only the IPv4
address lists (the IPv6 addresses are the sibling `Ipv6Addrs` fact's
projection); the richer device dict — ether, mtu, state and each address's
mask/broadcast details — is the sibling `NetworkDevices` fact. Empty or
undecodable output reads as `{}`, the baseline's `default = dict`. The
projection keeps its plain `dict[str, list[str]]` shape (no entry
TypedDict): the values are lists of scalar address strings, not record
dicts — the agreed exception to the "facts return TypedDicts" rule.

`Ipv6Addrs` also takes no arguments: it runs the same
`ip -j addr show 2> /dev/null || ip addr show 2> /dev/null || ifconfig -a`
and maps each interface carrying IPv6 addresses to the list of those
addresses — the primary address first, then any aliases in listing order —
mirroring the baseline's `hardware.Ipv6Addrs`. Interfaces without an IPv6
address are not part of the dict, and the addresses are the raw strings
the command printed (no address validation — the baseline's documented example
even carries a doubled `::`). The baseline implements the fact as a
`ShortFactBase` projection over `hardware.NetworkDevices` (a subclass of
its `Ipv4Addrs` swapping the projected family); reemote collapses that
indirection into this single sibling class sharing `Ipv4Addrs`' command
and projection helpers, keeping only the IPv6 address lists; the richer
device dict — ether, mtu, state and each address's mask details — is the
sibling `NetworkDevices` fact. Empty or undecodable output reads as `{}`,
the baseline's `default = dict`. The projection keeps its plain
`dict[str, list[str]]` shape (no entry TypedDict), the same exception as
`Ipv4Addrs`.

`LsBlk` also takes no arguments: it runs
`lsblk -J -b -o NAME,TYPE,SIZE,MOUNTPOINT` and returns the JSON document's
`blockdevices` array as `LsBlkNode` entries — a reemote original with no
the baseline counterpart,
reporting the complete block device tree including unmounted disks,
partitions, LVM volumes and raw devices that the `df`-based
`BlockDevices` sibling never sees. Each node carries `name`, `type`
(`disk`/`part`/`lvm`/...), `size` (a byte count as an int, from `-b`) and
`mountpoint` (`None` when unmounted; the singular `MOUNTPOINT` column
reports only the last mount when a device is mounted at several paths),
with stacked devices nested under their parent's `children` list so the
tree structure is preserved verbatim. Empty or undecodable output, a
non-dict JSON document and a missing/non-list `blockdevices` key all read
as `[]`; non-dict nodes are skipped at every level and a non-list
`children` value is dropped rather than raising. A missing `lsblk` exits
127 — reported as
[`CommandNotFoundError`][reemote.hosts.CommandNotFoundError].

`Memory` also takes no arguments: it runs `LANG=C vmstat -s` and returns the
total installed memory in MB as an int, mirroring the baseline's
`hardware.Memory`. Linux reports the total directly as a `K total memory`
(the older `free -m`-style spelling) or `total memory` (util-linux
`vmstat -s`) row in kilobytes, which is converted to MB with
`round(value / 1024)`. BSD has no such row, so the total is calculated as
`pages managed * bytes per page / 1024` (kilobytes); FreeBSD 12+ dropped
`pages managed`, so its output instead sums the `pages active`, `pages
inactive`, `pages wired down`, `pages free` and `pages in the laundry
queue` categories — but only when at least one of them is non-zero. A row
whose first token is not a number (a BSD prose row such as `cache hits
(68% pos ...)`) is skipped. When neither the Linux row nor a usable BSD
page calculation is available — empty output, or a total that computes to
zero — the fact reads as `None`. Two deliberate deviations from the
baseline: its `requires_command = "vmstat"` gate is dropped, like every
other `hardware` fact — a missing `vmstat` exits 127, reported as
[`CommandNotFoundError`][reemote.hosts.CommandNotFoundError] rather than
`None`; and a row without a space (the baseline's naive `line.split(" ",
1)` would raise `ValueError` unpacking it) is skipped instead — reemote
hardens the parser.

`NetworkDevices` also takes no arguments: it runs the same
`ip -j addr show 2> /dev/null || ip addr show 2> /dev/null || ifconfig -a`
and maps each interface to its `NetworkDevice` entry — the `state`
(`UP`/`DOWN`/`UNKNOWN`), the optional `ether` MAC and `mtu`, and an
`Ipv4Address`/`Ipv6Address` block per address family carrying the primary
`address`
plus, when present, `mask_bits`, `netmask` (IPv4 only), `broadcast`
(IPv4 only, possibly `None`) and any further addresses under
`additional_ips` — mirroring the baseline's `hardware.NetworkDevices`. The
`Ipv4Addrs`/`Ipv6Addrs` siblings are the address-only projections of this
dict. Mask tokens are normalized by the baseline's `mask` helper: a prefix
length expands to its dotted-quad netmask, a hex (`0xffffff00`) or
dotted-quad netmask counts its bits. In the text branch the state is a
token heuristic (`UP` or `DOWN` anywhere in the device section, else
`UNKNOWN`), device names keep any `@parent` suffix, and a later section
for the same name wins outright; the JSON branch reads `operstate` and
keeps an `ether` even for loopback. Addresses stay raw strings, without
validation. Empty or undecodable output reads as `{}`, the baseline's
`default = dict`. Unreadable entries are skipped silently (the baseline logs
them through its logger) and non-dict JSON devices or address entries
are skipped rather than raising — reemote hardens the parser.

`DefaultIpv4Address` also takes no arguments: it runs
`ip -j route show default 2> /dev/null || ip route show default 2> /dev/null || route -n 2> /dev/null || true`
to find the interface carrying the default route and its gateway, then
runs the sibling `NetworkDevices` read to look that interface's own
primary IPv4 address up, and returns a `DefaultIpv4AddressInfo` record
`{address, mask_bits, interface, gateway}` — a reemote original with no
baseline counterpart, the `ansible_default_ipv4` counterpart the
`hosts`-file and similar "name this host's own address" templates
need. The routing table, not the interface listing, decides which
address is *the* default one: `Ipv4Addrs` and `NetworkDevices`
intentionally carry no routing semantics, so a control-side heuristic
over their listings can name the wrong interface on a multi-homed
host. A default route whose interface carries no IPv4 address still
resolves to a record with `address` `None` and no `mask_bits` — the
interface and gateway are facts about the routing table that survive an
unrelated address-lookup miss — and a directly connected default route
(an `ip route show default` row without a `via` token, or a `route -n`
row with a `0.0.0.0` gateway) reports `gateway` `None`. Malformed JSON,
a non-list document and an entry without `dev` are skipped rather than
raising. Unlike the collection facts on this page, a host with no
default route at all — or with neither `ip` nor `route` installed, every
branch guarded, the chain ending in `|| true` — reads as `None`, the
same absent-record fallback the `IptablesVersion` sibling uses, rather
than an empty dict.

`SmbiosInfo` also takes no arguments: it runs
`dmidecode -q 2> /dev/null || sudo -n dmidecode -q 2> /dev/null || true`
and maps each SMBIOS section's
verbatim title (`BIOS Information`, `System Information`,
`Chassis Information`, ...) to its field dict — a reemote original with
no baseline counterpart and the privileged sibling of `DmiInfo`:
`dmidecode` usually requires root (and the binary must be installed),
but in exchange it decodes the full tables — the chassis `Type` arrives
as a label (`Rack Mount Chassis`, `Notebook`, `Other`, ...) rather than
`DmiInfo`'s numeric code, and sections beyond the identity fields
(processor, memory, ports, ...) are included too. When the direct read
fails, the command retries through `sudo -n dmidecode -q` — a deliberate,
documented deviation from "facts never elevate": `-n` never prompts, so
the retry succeeds only for a root login or passwordless (`NOPASSWD`)
sudo, creates no askpass file and raises no `PrivilegeError`; the
inventory's `sudo_password` is deliberately **not** consulted (the
library's askpass elevation belongs to operations). The `-q` flag
suppresses the handle/SMBIOS-version preamble. A field whose value is a
list of deeper-indented items (e.g. `Characteristics`) collects them
into a list of strings; every other value stays a raw string, and a
colon-bearing field with no value and no items reads as `""`. A repeated
section title (`Memory Device` appears once per DIMM) keeps the last
occurrence — the identity, BIOS and chassis sections each appear once.
A failed read (missing `dmidecode`, no root or passwordless sudo, no
SMBIOS tables) is swallowed by the command and maps to `{}` — an empty
dict cannot distinguish "no tables" from "no access"; use `DmiInfo` for
an unprivileged read. The dict stays plain (no entry TypedDict): its keys
are `dmidecode`'s verbatim section titles and field names, an open-ended
set — the agreed dynamic-key exception, the same as `CpuInfo`.

`SwapEnabled` also takes no arguments: it runs `swapon --show` and returns
whether any swap device or file is currently active as a bool. pyinfra
implements no such fact; the shape follows the hypothetical
`hardware.SwapEnabled` sketch in which any output line means an active
swap area (`len(output) > 0`). Verified against util-linux 2.39: a
swap-less system prints *nothing* — no header, no hint line — while a
system with swap on prints the `NAME TYPE SIZE USED PRIO` header followed
by one row per active area. reemote hardens the parser: the header row is
recognised by its leading `NAME` token and skipped wherever it appears,
blank and whitespace-only lines are ignored, and an empty or header-only
listing reads as `False` (the swap-less answer, hardened against the
header variants other `swapon` builds emit). Like every `hardware` fact
there is no `requires_command` gate — a missing `swapon` exits 127,
reported as
[`CommandNotFoundError`][reemote.hosts.CommandNotFoundError]. The
`hardware` namespace holds no swap operation, so this fact is read-only:
a `swapoff`/`mkswap` step maps to a Shell action outside a deploy, guarded
by this fact's answer.


## Example

The read-only fact-gathering scripts `hardware_block_devices.py`,
`hardware_cpu_info.py`, `hardware_cpus.py`, `hardware_default_ipv4_address.py`,
`hardware_disk_stats.py`,
`hardware_dmi_info.py`, `hardware_ipv4_addrs.py`,
`hardware_ipv6_addrs.py`, `hardware_lsblk.py`, `hardware_memory.py`,
`hardware_network_devices.py`, `hardware_smbios_info.py` and
`hardware_swap_enabled.py`
under
[`examples/modules/hardware/`](../examples/modules/hardware.md) gather
`BlockDevices`, `CpuInfo`, `Cpus`, `DefaultIpv4Address`, `DiskStats`, `DmiInfo`, `Ipv4Addrs`,
`Ipv6Addrs`, `LsBlk`, `Memory`, `NetworkDevices`, `SmbiosInfo` and `SwapEnabled` respectively
across an inventory with
[`gather_fact`][reemote.drivers.gather_fact] and print each host's result
as JSON. None of them guards on `host.family`: each gathers on every inventory
host named by `--inventory` (for example `inventory.json`, validated up front
with `validate_inventory`), and the four whose command is not in every family's
base install
(`hardware_cpu_info.py`, `hardware_lsblk.py`, `hardware_memory.py` and
`hardware_swap_enabled.py`) assume the standalone
`provision_hardware.py --inventory inventory.json --present True` prerequisite
has installed `util-linux` plus `procps`/`procps-ng` with the family's own
package operation so `lscpu`, `lsblk`, `vmstat` and `swapon --show` exist where
BusyBox omits them (the examples do not provision it themselves and only import
utility functions from the helper). Without the binary the read exits 127 and
raises [`CommandNotFoundError`][reemote.hosts.CommandNotFoundError] instead.

--->
