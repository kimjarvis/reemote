# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``files.SameFile`` fact on real hosts of every family.

This is a *usage* example, not part of the library. Like
``examples/modules/files/files_link.py``, it reads **facts** directly over
the *real SSH transport* (asyncssh) instead of driving the two-phase
execution model:

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON -- an inventory is just a list of dictionaries, which
   is exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Gather the fact on **every** inventory host -- no ``when`` guard filters the
   list. ``gather_fact`` takes no ``when`` parameter of its own, and with every
   host eligible there is nothing to skip: the read is family-neutral shell
   text (``stat``/``ls``/``find``/``grep``/a digest tool), so hosts in the
   ``\"Alpine\"``, ``\"Ubuntu\"`` and ``\"RedHat\"`` families all answer it and
   no host is named on a ``== Skipped ... ==`` line.
4. Gather ``Link`` for ``/etc/os-release`` first -- the release-info
   symlink -- to learn each host's target, then gather ``SameFile`` twice
   per host: once between ``/etc/os-release`` and that resolved target,
   once between the
   unrelated pair ``/etc/hosts`` and ``/etc/hostname``, and print both
   verdicts with ``json.dumps(..., indent=2)``.

``SameFile`` mirrors the baseline's ``files.SameFile``: one
``test <path> -ef <target> && echo true || echo false`` probe, always
exiting zero and returning the plain bool -- the two paths name one and
the same device *and* inode, or they do not. The ``-ef`` operator compares
*resolved* inodes, so the symlink and the file it points at
share one inode and answer ``True`` -- the same reading
``files.link`` uses to recognize an existing *hard* link
(``symbolic=False``), which the ``Link`` fact alone cannot see. An
unrelated pair, a missing path, or a directory answers the plain
``False``, never a failed read.

The link-target probe takes a per-host argument (each host spells its
symlink target its own way), so it calls ``SameFile.process`` directly per
host under
``asyncio.gather``; the fixed unrelated pair goes through the
``gather_fact`` helper, which fans the fact out across the inventory and
returns a host-name-keyed mapping.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory path is given by ``--inventory`` (e.g. ``inventory.json``); edit
that file to target your machines. This read-only example makes no host changes,
so it has no ``--check`` flag and no cleanup pass.

Run it with::

    uv run python examples/modules/files/files_same_file.py --inventory inventory.json
"""

import asyncio
import json
import posixpath
import sys
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    Link,
    SameFile,
    gather_fact,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_files`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_files import inventory_parser

# The symlink every mainstream distro ships, and the unrelated pair
# expected to answer False on any ordinary host.
OS_RELEASE = "/etc/os-release"
UNRELATED = ("/etc/hosts", "/etc/hostname")


async def same_as_os_release(host: Host, target: str | None) -> bool | None:
    """Compare ``/etc/os-release`` against its resolved link target.

    ``None`` (the Link fact answered ``None`` absent or ``False`` non-link,
    so there is no target to compare) passes through as ``None`` instead of
    probing -- the fact itself never returns ``None``, this is the
    example's reading aid. A relative ``link_target`` (``../usr/lib/...``)
    is normalized against the link's own directory first, because
    ``test -ef`` would otherwise resolve it against the shell's working
    directory.
    """
    if target is None:
        return None
    if not target.startswith("/"):
        target = posixpath.normpath(
            posixpath.join(posixpath.dirname(OS_RELEASE), target)
        )
    return await SameFile.process(host, OS_RELEASE, target)


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Gather every inventory entry: the read needs no family guard, so no
        # host is filtered out of the fan-out and none is skipped. Hosts in the
        # "Alpine", "Ubuntu" and "RedHat" families all answer the command with
        # their own metadata (or their own absent/empty answer).
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # First reading: gather_fact fans Link.process out with
        # asyncio.gather and returns a host-name-keyed mapping, so the SSH
        # round-trips overlap. A dict carries link_target (the packaged
        # os-release file); False means the path is not a symlink and None
        # it is absent. datetime values are not needed here, only the target.
        links = await gather_fact(hosts, Link, OS_RELEASE)
        targets: dict[str, str | None] = {}
        for host in hosts:
            info = links[host.name]
            targets[host.name] = (
                info.get("link_target") if isinstance(info, dict) else None
            )
        # Second reading: the symlink against its own target answers True
        # (same device and inode -- exactly what makes files.link's hard
        # links idempotent), gathered per host because the target differs.
        answers = await asyncio.gather(
            *(same_as_os_release(host, targets[host.name]) for host in hosts)
        )
        same_as_target = dict(zip((host.name for host in hosts), answers))
        # Third reading: the unrelated pair through the plain gather_fact
        # helper -- one fixed argument pair broadcast to every host, the
        # answer the probe gives for anything that is not one file.
        unrelated = await gather_fact(hosts, SameFile, *UNRELATED)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        # The library reports an unreachable host or a failed fact command as
        # a typed error whose message already names the host. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection the fact gathering may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    verdicts: dict[str, dict[str, Any]] = {}
    for host in hosts:
        verdicts[host.name] = {
            f"{OS_RELEASE} -ef {targets[host.name]}": same_as_target[host.name],
            f"{UNRELATED[0]} -ef {UNRELATED[1]}": unrelated[host.name],
        }
    # Print in inventory order (the gatherings key the results by host name).
    for host in hosts:
        print(f"== {host.name}: files.SameFile ==")
        print(json.dumps(verdicts[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
