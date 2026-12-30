# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install Incus for each host's family and initialize the daemon once.

The install is per-family package work, so it is not spelled out here: the
shared ``provision_incus`` helper (the library ``incus.provision`` wave) does it,
installing the deb on ``Ubuntu``, the Copr RPM on ``RedHat`` and the apk on
``Alpine``, starting that family's service and granting the login user the
``incus-admin`` group. What this script adds is the article's own view of the
last of those steps -- the probe-gated ``incus admin init --minimal`` -- because
installing the package is not the same as initializing the daemon.

Run it with::

    uv run python examples/articles/incus/incus_bootstrap.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import Host, Shell, gather_action

sys.path.insert(0, str(Path(__file__).resolve().parent))
from incus_article_common import (
    execute,
    load_inventory,
    parser,
    privilege_kwargs,
)

PROBE_COMMAND = "incus storage list --format json"
INIT_COMMAND = "incus admin init --minimal"


def deploy(host):
    """Yield no request: the daemon install is the provisioner's per-family step.

    Package names, the repository that has to exist before they resolve and the
    escalation tool all differ by family, and that routing belongs to
    :func:`provision_incus` rather than to a script a reader copies onto one
    host. ``execute`` awaits it ahead of the preview -- package work is the
    daemon's prerequisite, not this deploy's change -- so the preview below shows
    exactly what this example itself changes: nothing, until ``--apply``.
    """
    yield from ()


async def _gather_by_family(hosts, command):
    """Run one elevated ``Shell`` action once per family group and merge the results.

    A gather takes a single escalation spelling for its whole host list, so the
    ``sudo`` call that works on Ubuntu and RedHat cannot reach the sudo-less
    Alpine host. Grouping by ``host.family`` -- static inventory data, so the
    two gathers stay identical across a re-run -- lets each group carry its own
    tool, and the per-host results merge back into one mapping.
    """
    groups = {}
    for host in hosts:
        groups.setdefault(host.family, []).append(host)
    results = {}
    for family, group in groups.items():
        results.update(
            await gather_action(
                group, Shell, command=command, **privilege_kwargs(family)
            )
        )
    return results


async def initialize(inventory):
    """Probe each daemon and seed only the hosts whose probe came back empty.

    ``incus storage list --format json`` either fails (no daemon to talk to) or
    answers ``[]`` (a daemon with no storage pool); only those hosts are sent
    ``incus admin init --minimal``. An initialized daemon is therefore never
    re-seeded, because a second preseed is a real reconfiguration there, so this
    is a no-op on a host the provisioner has already brought up.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        probes = await _gather_by_family(hosts, PROBE_COMMAND)
        uninitialized = [
            host
            for host in hosts
            if probes[host.name]["exit_status"] != 0
            or probes[host.name]["stdout"].strip() in ("", "[]")
        ]
        if not uninitialized:
            print("Incus is already initialized on every host")
            return {}
        results = await _gather_by_family(uninitialized, INIT_COMMAND)
        for host in uninitialized:
            result = results[host.name]
            if result["exit_status"]:
                raise RuntimeError(
                    f"{host.name}: incus admin init failed: {result['stderr'].strip()}"
                )
            print(f"{host.name}: Incus initialized")
        return results
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    inventory = load_inventory(args.inventory)
    report = await execute(inventory, deploy, apply_changes=args.apply)
    if report is not None:
        await initialize(inventory)


if __name__ == "__main__":
    asyncio.run(main())
