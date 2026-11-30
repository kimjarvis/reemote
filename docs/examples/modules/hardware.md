# Module examples: hardware

Scripts under `examples/modules/hardware/` — one per fact of the
[`hardware`](../../modules/hardware.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The read-only fact-gathering examples (`hardware_block_devices.py` reading
`BlockDevices`, `hardware_cpu_info.py` reading `CpuInfo`,
`hardware_cpus.py` reading `Cpus`, `hardware_default_ipv4_address.py` reading
`DefaultIpv4Address`, `hardware_disk_stats.py` reading
`DiskStats`, `hardware_dmi_info.py` reading `DmiInfo`,
`hardware_ipv4_addrs.py` reading `Ipv4Addrs`,
`hardware_ipv6_addrs.py` reading `Ipv6Addrs`, `hardware_lsblk.py` reading
`LsBlk`, `hardware_memory.py` reading `Memory`,
`hardware_network_devices.py` reading `NetworkDevices`,
`hardware_smbios_info.py` reading `SmbiosInfo`, and
`hardware_swap_enabled.py` reading `SwapEnabled`, each
over `gather_fact`) are not rendered
here — they read a single fact, and the facts themselves are documented on the
[`hardware` module page](../../modules/hardware.md).

No script on the page carries a `when` guard: each gathers on **every** entry
of the shared `inventory.json`, so hosts in the `Alpine`, `Ubuntu` and
`RedHat` families all answer the read and no host is named on a
`== Skipped ... ==` line or left unconnected. `gather_fact` takes no `when`
parameter of its own, and the family is never consulted — the only per-family
difference lives in the packages the helper installs and in the escalator it
uses (`sudo` on Ubuntu and RedHat, passwordless `doas` on Alpine, which ships
no `sudo` binary).

The provisioning helper (`provision_hardware.py`) is not rendered here either —
it is the shared prerequisite step four scripts await, not a per-fact
demonstration: `hardware_cpu_info.py` needs `lscpu`, `hardware_lsblk.py` needs
`lsblk`, `hardware_memory.py` needs `vmstat` and `hardware_swap_enabled.py`
needs `swapon --show`. Alpine's BusyBox image carries none of them (its
`swapon` applet knows no `--show` and exits 1), and the module drops the
baseline's `requires_command` gating, so a host without the binary exits 127
and the gather raises `CommandNotFoundError` rather than answering `None`,
`[]` or `False`. The helper installs each family's own pair — `util-linux`
plus `procps` through `apt.packages`, `util-linux` plus `procps-ng` through
`dnf.packages`, the same pair through `apk.packages` — idempotently, so the
request no-ops on the Ubuntu and RedHat demo hosts that already carry the
tools. The other nine reads need nothing: `df`, `getconf`,
`/proc/diskstats`, `ip`/`ifconfig` and the sysfs globs are in every family's
base install, and the two `dmidecode` reads shell-guard with `|| true`.