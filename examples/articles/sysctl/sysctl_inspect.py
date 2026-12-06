# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read back runtime and persisted sysctl state, and report config/runtime drift.

This script mutates nothing. It gathers the facts both sysctl namespaces offer:

* ``Sysctl`` — the live kernel settings as a ``key -> value`` dict, with simple
  values int-coerced exactly as ``sysctl -a`` prints them;
* ``SysctlEffective`` — the same live settings but kept as raw strings, the
  textual counterpart that makes a direct comparison against a config file safe;
* ``SysctlFiles`` — every ``/etc/sysctl.conf`` and ``/etc/sysctl.d/*.conf`` file
  the administrator manages, parsed into ``path -> {key: value}``;
* ``SysctlDropInFiles`` / ``SysctlDropInConfig`` — the drop-ins in one directory
  and the assignments in a single named file.

Comparing what a file *says* against what the kernel *runs* is the whole point:
a value can be on disk but not applied (drifted, or staged with ``apply=False``),
or live but unpersisted (set by hand, lost on reboot). ``Sysctl`` and
``SysctlEffective`` read the shared runtime state; the file facts read the shared
content store, so an install or removal from the other examples shows up here
immediately. The comparison normalises whitespace tokens, because ``/proc``
prints multi-value parameters like ``net.ipv4.ip_local_port_range`` with tab
separators while the config file uses spaces — the same value, differently
spaced. Pass ``--check`` to exit nonzero while any managed drop-in disagrees
with the running kernel.

Run it with::

    uv run python examples/articles/sysctl/sysctl_inspect.py
    uv run python examples/articles/sysctl/sysctl_inspect.py --check
"""

import asyncio
import sys
from pathlib import Path

from reemote import (
    Host,
    Sysctl,
    SysctlDropInConfig,
    SysctlEffective,
    SysctlFiles,
    gather_fact,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sysctl_article_common import (
    MANAGED_DROPINS,
    SWAPPINESS_KEY,
    load_inventory,
    parser,
)


async def collect(hosts):
    """Gather the runtime dump and the persisted files, then compute drift."""
    typed = await gather_fact(hosts, Sysctl)
    runtime = await gather_fact(hosts, SysctlEffective)
    files = await gather_fact(hosts, SysctlFiles)
    parsed = {}
    for path in MANAGED_DROPINS:
        configs = await gather_fact(hosts, SysctlDropInConfig, path)
        parsed[path] = configs
    rows = {}
    for host in hosts:
        live = runtime[host.name]
        persisted = files[host.name]
        managed = {
            key: value
            for path, per_host in parsed.items()
            for key, value in per_host[host.name].items()
        }
        drift = {}
        for key, wanted in managed.items():
            current = live.get(key)
            # ``/proc`` separates multi-token values with tabs; files use spaces.
            if current is None or " ".join(str(current).split()) != " ".join(
                str(wanted).split()
            ):
                drift[key] = (wanted, current)
        rows[host.name] = {
            "files": sorted(persisted),
            "managed": {
                path: bool(parsed[path][host.name]) for path in MANAGED_DROPINS
            },
            "swappiness": typed[host.name].get(SWAPPINESS_KEY),
            "drift": drift,
        }
    return rows


def converged(rows):
    """Whether every host has applied every managed assignment it declares."""
    return all(not row["drift"] for row in rows.values())


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument(
        "--check",
        action="store_true",
        help="exit nonzero while any managed assignment differs at runtime",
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
        print("persisted files:")
        for path in row["files"]:
            kind = "managed" if path in MANAGED_DROPINS else "unmanaged"
            print(f"  {path}  [{kind}]")
        print("managed drop-ins:")
        for path, has_settings in row["managed"].items():
            state = "has assignments" if has_settings else "absent or empty"
            print(f"  {path}: {state}")
        print(f"{SWAPPINESS_KEY} (typed runtime fact): {row['swappiness']!r}")
        if row["drift"]:
            print("config/runtime drift:")
            for key, (wanted, current) in sorted(row["drift"].items()):
                print(f"  {key}: file says {wanted!r}, kernel runs {current!r}")
        else:
            print("no config/runtime drift")

    if args.check:
        if not converged(rows):
            drifting = [name for name, row in rows.items() if row["drift"]]
            print(f"drift on: {', '.join(drifting)}")
            raise SystemExit(1)
        print("every managed assignment is live")
    return rows


if __name__ == "__main__":
    asyncio.run(main())
