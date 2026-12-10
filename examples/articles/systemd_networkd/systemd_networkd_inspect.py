# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read back what systemd-networkd actually holds, using the four networkd facts.

This script mutates nothing. It gathers the four facts the ``systemd_networkd``
module offers:

* ``NetworkdUnits`` — every unit file under ``/etc/systemd/network`` as
  filename -> ``kind``/``path``/``mode``, one shell round trip;
* ``NetworkdUnitFile`` — the raw text of one named file, so each managed unit
  can be checked for presence without parsing anything;
* ``NetworkdLinks`` — ``networkctl list --json=short`` projected per interface:
  the administrative and operational states, the kernel ``up`` flag, the MAC,
  the addresses in CIDR form and the ``.network`` file the link matched (which
  for a netplan-rendered host lives under ``/run/systemd/network`` — the
  volatile directory the fact deliberately does not manage);
* ``NetworkdConfig`` — the effective ``networkd.conf`` plus drop-in settings
  flattened to ``Section.Key``; an untouched host reads ``{}`` because the
  stock file comments every row.

None of the reads needs elevation, and each ``gather_fact`` fans out across the
hosts concurrently. Pass ``--check`` to exit nonzero until every unit this
article manages is present.

Run it with::

    uv run python examples/articles/systemd_networkd/systemd_networkd_inspect.py
"""

import asyncio
import sys
import textwrap
from pathlib import Path

from reemote import (
    Host,
    NetworkdConfig,
    NetworkdLinks,
    NetworkdUnitFile,
    NetworkdUnits,
    gather_fact,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from systemd_networkd_article_common import (
    MANAGED_PATHS,
    MANAGED_UNITS,
    NETWORK_DIR,
    load_inventory,
    parser,
)


async def collect(hosts):
    """Gather the four fact groups across the hosts and align them per host."""
    units = await gather_fact(hosts, NetworkdUnits)
    links = await gather_fact(hosts, NetworkdLinks)
    config = await gather_fact(hosts, NetworkdConfig)
    managed = {}
    for name, path in zip(MANAGED_UNITS, MANAGED_PATHS):
        texts = await gather_fact(hosts, NetworkdUnitFile, path)
        managed[name] = {host: text is not None for host, text in texts.items()}
    rows = {}
    for host in hosts:
        rows[host.name] = {
            "units": units[host.name],
            "links": links[host.name],
            "config": config[host.name],
            "managed": {name: flags[host.name] for name, flags in managed.items()},
        }
    return rows


def managed_are_present(rows):
    """Whether every managed unit exists on every host."""
    return all(all(row["managed"].values()) for row in rows.values())


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument(
        "--check",
        action="store_true",
        help="exit nonzero until every managed unit is present",
    )
    args = cli.parse_args(argv)
    inventory = load_inventory(args.inventory)
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        rows = await collect(hosts)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for name, row in rows.items():
        print(f"== {name} ==")
        if not row["units"]:
            print("units: (no admin-owned files under /etc/systemd/network)")
        else:
            print("units:")
            for unit, info in row["units"].items():
                kind = "managed" if unit in MANAGED_UNITS else "unmanaged"
                print(f"  {info['path']}  [{kind}, mode {info['mode']}]")
        print("managed units:")
        for unit, present in row["managed"].items():
            print(f"  {NETWORK_DIR}/{unit}: {'present' if present else 'absent'}")
        print("links known to networkctl:")
        for link, info in sorted(row["links"].items()):
            state = info["administrative_state"] or "?"
            flag = "up" if info["up"] else "down"
            matched = info["network_file"] or "(no unit matched)"
            print(f"  {link}: {state}, {flag}, {matched}")
        print("manager configuration:")
        if not row["config"]:
            print("  (default: every row commented out)")
        for key, value in sorted(row["config"].items()):
            print(textwrap.indent(f"{key} = {value}", "  "))

    if args.check:
        if not managed_are_present(rows):
            incomplete = [
                name for name, row in rows.items() if not all(row["managed"].values())
            ]
            print(f"incomplete on: {', '.join(incomplete)}")
            raise SystemExit(1)
        print("every managed unit is present")
    return rows


if __name__ == "__main__":
    asyncio.run(main())
