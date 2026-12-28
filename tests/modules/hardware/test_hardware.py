# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the hardware module: ``BlockDevices``, ``CpuInfo``, ``Cpus``,
``DefaultIpv4Address``, ``DiskStats``, ``DmiInfo``, ``Ipv4Addrs``,
``Ipv6Addrs``, ``LsBlk``, ``Memory``, ``NetworkDevices``, ``SmbiosInfo`` and
``SwapEnabled``.

Fact commands, parsing (JSON/text/ifconfig shapes, counter and page
calculators, duplicate last-wins, malformed/empty fallbacks) and the entry
TypedDict literal shapes are covered by the YAML fixtures under
``tests/fixtures/modules/hardware/``. The pytests here keep only what the
fixture harness cannot model: the ``SimulatedHost`` fact seams (read, default
value, copy/deep-copy semantics), ``gather_fact`` fan-out across hosts, and
the namespace export identity checks for the fact classes and their entry
TypedDicts.
"""

from reemote.drivers import gather_fact
from reemote.modules import hardware
from reemote.modules.hardware.hardware import (
    BlockDevice,
    BlockDevices,
    CpuInfo,
    Cpus,
    DefaultIpv4Address,
    DefaultIpv4AddressInfo,
    DiskStat,
    DiskStats,
    DmiInfo,
    Ipv4Address,
    Ipv4Addrs,
    Ipv6Address,
    Ipv6Addrs,
    LsBlk,
    LsBlkNode,
    Memory,
    NetworkDevice,
    NetworkDevices,
    SmbiosInfo,
    SwapEnabled,
)
from tests.simulated_host import SimulatedHost

# --- BlockDevices --------------------------------------------------------------


async def test_block_devices_reads_the_simulated_seam():
    devices = {
        "/dev/sda1": {
            "blocks": "500",
            "used": "100",
            "available": "400",
            "used_percent": "36",
            "mount": "/",
        }
    }
    host = SimulatedHost(name="h", block_devices=devices)
    assert await BlockDevices.process(host) == devices
    # The seam defaults to {}: a simulated machine with no devices listed.
    assert await BlockDevices.process(SimulatedHost(name="h")) == {}


async def test_block_devices_seam_returns_a_copy():
    host = SimulatedHost(
        name="h",
        block_devices={
            "/dev/sda1": {
                "blocks": "500",
                "used": "100",
                "available": "400",
                "used_percent": "36",
                "mount": "/",
            }
        },
    )
    devices = await BlockDevices.process(host)
    devices["/dev/sda1"]["used"] = "500"
    devices["/dev/sdb1"] = {
        "blocks": "100",
        "used": "0",
        "available": "100",
        "used_percent": "0",
        "mount": "/data",
    }
    assert host.block_devices == {
        "/dev/sda1": {
            "blocks": "500",
            "used": "100",
            "available": "400",
            "used_percent": "36",
            "mount": "/",
        }
    }


async def test_block_devices_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(
            name="web1",
            block_devices={
                "/dev/sda1": {
                    "blocks": "500",
                    "used": "100",
                    "available": "400",
                    "used_percent": "36",
                    "mount": "/",
                }
            },
        ),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, BlockDevices) == {
        "web1": {
            "/dev/sda1": {
                "blocks": "500",
                "used": "100",
                "available": "400",
                "used_percent": "36",
                "mount": "/",
            }
        },
        "web2": {},
    }


def test_block_devices_is_exported_through_the_namespace():
    # Both import paths resolve to the same class: hardware.BlockDevices
    # through the package and BlockDevices through the module source. The
    # BlockDevice entry TypedDict rides the same two paths.
    assert hardware.BlockDevices is BlockDevices
    assert "BlockDevices" in hardware.__all__
    assert hardware.BlockDevice is BlockDevice
    assert "BlockDevice" in hardware.__all__


# --- CpuInfo -------------------------------------------------------------------


async def test_cpu_info_reads_the_simulated_seam():
    info = {"Architecture": "x86_64", "Flags": ["fpu", "vme"]}
    host = SimulatedHost(name="h", cpu_info=info)
    assert await CpuInfo.process(host) == info
    # The seam defaults to {}: a simulated machine reporting no lscpu rows.
    assert await CpuInfo.process(SimulatedHost(name="h")) == {}


async def test_cpu_info_seam_returns_a_copy():
    host = SimulatedHost(
        name="h",
        cpu_info={"Architecture": "x86_64", "Flags": ["fpu", "vme"]},
    )
    info = await CpuInfo.process(host)
    info["Architecture"] = "aarch64"
    info["Flags"].append("de")
    info["CPU(s)"] = "8"
    assert host.cpu_info == {"Architecture": "x86_64", "Flags": ["fpu", "vme"]}


async def test_cpu_info_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(
            name="web1",
            cpu_info={"Architecture": "x86_64", "Flags": ["fpu", "vme"]},
        ),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, CpuInfo) == {
        "web1": {"Architecture": "x86_64", "Flags": ["fpu", "vme"]},
        "web2": {},
    }


def test_cpu_info_is_exported_through_the_namespace():
    # Both import paths resolve to the same class: hardware.CpuInfo through
    # the package and CpuInfo through the module source.
    assert hardware.CpuInfo is CpuInfo
    assert "CpuInfo" in hardware.__all__


# --- Cpus ----------------------------------------------------------------------


async def test_cpus_reads_the_simulated_seam():
    host = SimulatedHost(name="h", cpus=8)
    assert await Cpus.process(host) == 8
    # The seam defaults to the baseline's fixture value (1): a single-CPU
    # simulated machine, never falling through to the shell.
    assert await Cpus.process(SimulatedHost(name="h")) == 1


async def test_cpus_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", cpus=4),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, Cpus) == {"web1": 4, "web2": 1}


def test_cpus_is_exported_through_the_namespace():
    # Both import paths resolve to the same class: hardware.Cpus through
    # the package and Cpus through the module source.
    assert hardware.Cpus is Cpus
    assert "Cpus" in hardware.__all__


# --- DiskStats -----------------------------------------------------------------


async def test_disk_stats_reads_the_simulated_seam():
    stats = {
        "sda": {
            "reads_completed": 12345,
            "reads_merged": 678,
            "sectors_read": 901234,
            "ms_reading": 5678,
            "writes_completed": 23456,
            "writes_merged": 7890,
            "sectors_written": 1234567,
            "ms_writing": 8901,
            "ios_in_progress": 0,
            "ms_doing_io": 12345,
            "weighted_ms_doing_io": 14567,
        }
    }
    host = SimulatedHost(name="h", disk_stats=stats)
    assert await DiskStats.process(host) == stats
    # The seam defaults to {}: a simulated machine with no rows listed.
    assert await DiskStats.process(SimulatedHost(name="h")) == {}


async def test_disk_stats_seam_returns_a_copy():
    host = SimulatedHost(name="h", disk_stats={"sda": {"reads_completed": 10}})
    stats = await DiskStats.process(host)
    stats["sda"]["reads_completed"] = 99
    stats["sdb"] = {"reads_completed": 1}
    assert host.disk_stats == {"sda": {"reads_completed": 10}}


async def test_disk_stats_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", disk_stats={"sda": {"reads_completed": 10}}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, DiskStats) == {
        "web1": {"sda": {"reads_completed": 10}},
        "web2": {},
    }


def test_disk_stats_is_exported_through_the_namespace():
    # Both import paths resolve to the same class: hardware.DiskStats
    # through the package and DiskStats through the module source. The
    # DiskStat entry TypedDict rides the same two paths.
    assert hardware.DiskStats is DiskStats
    assert "DiskStats" in hardware.__all__
    assert hardware.DiskStat is DiskStat
    assert "DiskStat" in hardware.__all__


# --- DmiInfo -------------------------------------------------------------------


async def test_dmi_info_reads_the_simulated_seam():
    info = {"sys_vendor": "QEMU", "product_name": "Standard PC (Q35 + ICH9, 2009)"}
    host = SimulatedHost(name="h", dmi_info=info)
    assert await DmiInfo.process(host) == info
    # The seam defaults to {}: a simulated machine with no DMI identity.
    assert await DmiInfo.process(SimulatedHost(name="h")) == {}


async def test_dmi_info_seam_returns_a_copy():
    host = SimulatedHost(name="h", dmi_info={"sys_vendor": "Dell Inc."})
    info = await DmiInfo.process(host)
    info["sys_vendor"] = "HPE"
    info["product_name"] = "ProLiant DL380"
    assert host.dmi_info == {"sys_vendor": "Dell Inc."}


async def test_dmi_info_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", dmi_info={"chassis_type": "23"}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, DmiInfo) == {
        "web1": {"chassis_type": "23"},
        "web2": {},
    }


def test_dmi_info_is_exported_through_the_namespace():
    # Both import paths resolve to the same class: hardware.DmiInfo
    # through the package and DmiInfo through the module source.
    assert hardware.DmiInfo is DmiInfo
    assert "DmiInfo" in hardware.__all__


# --- Ipv4Addrs -----------------------------------------------------------------


async def test_ipv4_addrs_reads_the_simulated_seam():
    addrs = {"eth0": ["192.168.0.240", "10.0.0.1"]}
    host = SimulatedHost(name="h", ipv4_addrs=addrs)
    assert await Ipv4Addrs.process(host) == addrs
    # The seam defaults to {}: a simulated machine with no interfaces.
    assert await Ipv4Addrs.process(SimulatedHost(name="h")) == {}


async def test_ipv4_addrs_seam_returns_a_copy():
    host = SimulatedHost(name="h", ipv4_addrs={"eth0": ["192.168.0.240"]})
    addrs = await Ipv4Addrs.process(host)
    addrs["eth0"].append("10.0.0.1")
    addrs["eth1"] = ["10.0.0.2"]
    assert host.ipv4_addrs == {"eth0": ["192.168.0.240"]}


async def test_ipv4_addrs_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", ipv4_addrs={"eth0": ["192.168.0.240"]}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, Ipv4Addrs) == {
        "web1": {"eth0": ["192.168.0.240"]},
        "web2": {},
    }


def test_ipv4_addrs_is_exported_through_the_namespace():
    # Both import paths resolve to the same class: hardware.Ipv4Addrs
    # through the package and Ipv4Addrs through the module source.
    assert hardware.Ipv4Addrs is Ipv4Addrs
    assert "Ipv4Addrs" in hardware.__all__


# --- Ipv6Addrs -----------------------------------------------------------------


async def test_ipv6_addrs_reads_the_simulated_seam():
    addrs = {"eth0": ["fe80::c4c5:60ff:fecd:73f1", "2a01::01"]}
    host = SimulatedHost(name="h", ipv6_addrs=addrs)
    assert await Ipv6Addrs.process(host) == addrs
    # The seam defaults to {}: a simulated machine with no interfaces.
    assert await Ipv6Addrs.process(SimulatedHost(name="h")) == {}


async def test_ipv6_addrs_seam_returns_a_copy():
    host = SimulatedHost(name="h", ipv6_addrs={"eth0": ["fe80::1"]})
    addrs = await Ipv6Addrs.process(host)
    addrs["eth0"].append("2a01::01")
    addrs["eth1"] = ["fe80::2"]
    assert host.ipv6_addrs == {"eth0": ["fe80::1"]}


async def test_ipv6_addrs_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", ipv6_addrs={"eth0": ["fe80::1"]}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, Ipv6Addrs) == {
        "web1": {"eth0": ["fe80::1"]},
        "web2": {},
    }


def test_ipv6_addrs_is_exported_through_the_namespace():
    # Both import paths resolve to the same class: hardware.Ipv6Addrs
    # through the package and Ipv6Addrs through the module source.
    assert hardware.Ipv6Addrs is Ipv6Addrs
    assert "Ipv6Addrs" in hardware.__all__


# --- LsBlk ---------------------------------------------------------------------


async def test_lsblk_reads_the_simulated_seam():
    devices = [
        {
            "name": "sda",
            "type": "disk",
            "size": 21474836480,
            "mountpoint": None,
            "children": [
                {
                    "name": "sda1",
                    "type": "part",
                    "size": 1073741824,
                    "mountpoint": "/boot",
                }
            ],
        }
    ]
    host = SimulatedHost(name="h", lsblk_devices=devices)
    assert await LsBlk.process(host) == devices
    # The seam defaults to []: a simulated machine with no devices listed.
    assert await LsBlk.process(SimulatedHost(name="h")) == []


async def test_lsblk_seam_returns_a_deep_copy():
    host = SimulatedHost(
        name="h",
        lsblk_devices=[
            {
                "name": "sda",
                "type": "disk",
                "children": [{"name": "sda1", "mountpoint": "/boot"}],
            }
        ],
    )
    devices = await LsBlk.process(host)
    devices[0]["type"] = "lvm"
    devices[0]["children"][0]["mountpoint"] = "/data"
    devices.append({"name": "sdb"})
    assert host.lsblk_devices == [
        {
            "name": "sda",
            "type": "disk",
            "children": [{"name": "sda1", "mountpoint": "/boot"}],
        }
    ]


async def test_lsblk_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", lsblk_devices=[{"name": "sda", "type": "disk"}]),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, LsBlk) == {
        "web1": [{"name": "sda", "type": "disk"}],
        "web2": [],
    }


def test_lsblk_is_exported_through_the_namespace():
    # Both import paths resolve to the same class: hardware.LsBlk through
    # the package and LsBlk through the module source. The LsBlkNode entry
    # TypedDict rides the same two paths.
    assert hardware.LsBlk is LsBlk
    assert "LsBlk" in hardware.__all__
    assert hardware.LsBlkNode is LsBlkNode
    assert "LsBlkNode" in hardware.__all__


# --- Memory --------------------------------------------------------------------


async def test_memory_reads_the_simulated_seam():
    host = SimulatedHost(name="h", memory=16384)
    assert await Memory.process(host) == 16384
    # The seam defaults to the baseline's fixture value (1024): a fixed
    # simulated machine, never falling through to the shell.
    assert await Memory.process(SimulatedHost(name="h")) == 1024


async def test_memory_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", memory=8192),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, Memory) == {"web1": 8192, "web2": 1024}


def test_memory_is_exported_through_the_namespace():
    # Both import paths resolve to the same class: hardware.Memory through
    # the package and Memory through the module source.
    assert hardware.Memory is Memory
    assert "Memory" in hardware.__all__


# --- SwapEnabled ---------------------------------------------------------------


async def test_swap_enabled_reads_the_simulated_seam():
    assert await SwapEnabled.process(SimulatedHost(name="h", swap_enabled=True)) is True
    # The seam defaults to False -- a fixed simulated machine with swap off,
    # never falling through to the shell (the non-None default invariant:
    # ``False is not None`` holds, so the seam short-circuits).
    assert await SwapEnabled.process(SimulatedHost(name="h")) is False


async def test_swap_enabled_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", swap_enabled=True),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, SwapEnabled) == {"web1": True, "web2": False}


def test_swap_enabled_is_exported_through_the_namespace():
    # Both import paths resolve to the same class: hardware.SwapEnabled
    # through the package and SwapEnabled through the module source.
    assert hardware.SwapEnabled is SwapEnabled
    assert "SwapEnabled" in hardware.__all__


# --- NetworkDevices ------------------------------------------------------------


async def test_network_devices_reads_the_simulated_seam():
    # The baseline's documented example result (the enp1s0/wlo1 entries): the
    # seam holds the parsed device dict verbatim, additional_ips included.
    devices = {
        "enp1s0": {
            "ether": "12:34:56:78:9A:BC",
            "mtu": 1500,
            "state": "UP",
            "ipv4": {
                "address": "192.168.1.100",
                "mask_bits": 24,
                "netmask": "255.255.255.0",
            },
            "ipv6": {
                "address": "2001:db8:85a3::8a2e:370:7334",
                "mask_bits": 64,
                "additional_ips": [
                    {"address": "fe80::1234:5678:9abc:def0", "mask_bits": 64}
                ],
            },
        },
        "wlo1": {"ether": "77:88:99:AA:BB:CC", "mtu": 1500, "state": "UNKNOWN"},
    }
    host = SimulatedHost(name="h", network_devices=devices)
    assert await NetworkDevices.process(host) == devices
    # The seam defaults to {}: a simulated machine with no interfaces.
    assert await NetworkDevices.process(SimulatedHost(name="h")) == {}


async def test_network_devices_seam_returns_a_copy():
    host = SimulatedHost(
        name="h",
        network_devices={
            "eth0": {
                "state": "UP",
                "ipv4": {
                    "address": "10.0.0.1",
                    "additional_ips": [{"address": "10.0.0.2"}],
                },
            }
        },
    )
    devices = await NetworkDevices.process(host)
    devices["eth0"]["state"] = "DOWN"
    devices["eth0"]["ipv4"]["address"] = "10.9.9.9"
    devices["eth0"]["ipv4"]["additional_ips"][0]["address"] = "10.9.9.8"
    devices["eth1"] = {"state": "UP"}
    assert host.network_devices == {
        "eth0": {
            "state": "UP",
            "ipv4": {
                "address": "10.0.0.1",
                "additional_ips": [{"address": "10.0.0.2"}],
            },
        }
    }


async def test_network_devices_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", network_devices={"eth0": {"state": "UP"}}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, NetworkDevices) == {
        "web1": {"eth0": {"state": "UP"}},
        "web2": {},
    }


def test_network_devices_is_exported_through_the_namespace():
    # Both import paths resolve to the same class: hardware.NetworkDevices
    # through the package and NetworkDevices through the module source.
    # The NetworkDevice entry TypedDict and its Ipv4Address/Ipv6Address
    # address blocks ride the same two paths.
    assert hardware.NetworkDevices is NetworkDevices
    assert "NetworkDevices" in hardware.__all__
    assert hardware.NetworkDevice is NetworkDevice
    assert "NetworkDevice" in hardware.__all__
    assert hardware.Ipv4Address is Ipv4Address
    assert "Ipv4Address" in hardware.__all__
    assert hardware.Ipv6Address is Ipv6Address
    assert "Ipv6Address" in hardware.__all__


# --- DefaultIpv4Address --------------------------------------------------------


async def test_default_ipv4_address_reads_the_simulated_seam():
    info: DefaultIpv4AddressInfo = {
        "address": "192.168.1.100",
        "mask_bits": 24,
        "interface": "eth0",
        "gateway": "192.168.1.1",
    }
    host = SimulatedHost(name="h", default_ipv4_addr=info)
    assert await DefaultIpv4Address.process(host) == info
    # The seam defaults to {}: a simulated host with no routing table
    # seeded reads None, the fact's absent-record fallback.
    assert await DefaultIpv4Address.process(SimulatedHost(name="h")) is None


async def test_default_ipv4_address_seam_returns_a_copy():
    host = SimulatedHost(
        name="h",
        default_ipv4_addr={
            "address": "192.168.1.100",
            "mask_bits": 24,
            "interface": "eth0",
            "gateway": "192.168.1.1",
        },
    )
    info = await DefaultIpv4Address.process(host)
    assert info is not None
    info["address"] = "10.9.9.9"
    assert host.default_ipv4_addr["address"] == "192.168.1.100"


async def test_default_ipv4_address_gather_fact_across_hosts():
    info: DefaultIpv4AddressInfo = {"address": "10.0.0.2", "interface": "eth0", "gateway": None}
    hosts = [
        SimulatedHost(name="web1", default_ipv4_addr=info),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, DefaultIpv4Address) == {"web1": info, "web2": None}


def test_default_ipv4_address_is_exported_through_the_namespace():
    # Both import paths resolve to the same class: hardware.DefaultIpv4Address
    # through the package and DefaultIpv4Address through the module
    # source, with the DefaultIpv4AddressInfo entry TypedDict riding the
    # same two paths.
    assert hardware.DefaultIpv4Address is DefaultIpv4Address
    assert "DefaultIpv4Address" in hardware.__all__
    assert hardware.DefaultIpv4AddressInfo is DefaultIpv4AddressInfo
    assert "DefaultIpv4AddressInfo" in hardware.__all__


# --- SmbiosInfo ----------------------------------------------------------------


async def test_smbios_info_reads_the_simulated_seam():
    info = {
        "System Information": {"Manufacturer": "VMware, Inc."},
        "Chassis Information": {"Type": "Other"},
    }
    host = SimulatedHost(name="h", smbios_info=info)
    assert await SmbiosInfo.process(host) == info
    # The seam defaults to {}: a simulated machine whose dmidecode read
    # fails.
    assert await SmbiosInfo.process(SimulatedHost(name="h")) == {}


async def test_smbios_info_seam_returns_a_copy():
    host = SimulatedHost(
        name="h",
        smbios_info={
            "BIOS Information": {
                "Vendor": "Dell Inc.",
                "Characteristics": ["PCI is supported"],
            }
        },
    )
    info = await SmbiosInfo.process(host)
    info["BIOS Information"]["Vendor"] = "HPE"
    info["BIOS Information"]["Characteristics"].append("BIOS is upgradeable")
    info["System Information"] = {"Manufacturer": "HPE"}
    assert host.smbios_info == {
        "BIOS Information": {
            "Vendor": "Dell Inc.",
            "Characteristics": ["PCI is supported"],
        }
    }


async def test_smbios_info_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(
            name="web1", smbios_info={"Chassis Information": {"Type": "Rack Mount Chassis"}}
        ),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, SmbiosInfo) == {
        "web1": {"Chassis Information": {"Type": "Rack Mount Chassis"}},
        "web2": {},
    }


def test_smbios_info_is_exported_through_the_namespace():
    # Both import paths resolve to the same class: hardware.SmbiosInfo
    # through the package and SmbiosInfo through the module source.
    assert hardware.SmbiosInfo is SmbiosInfo
    assert "SmbiosInfo" in hardware.__all__