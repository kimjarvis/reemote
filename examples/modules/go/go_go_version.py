# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``go.GoVersion`` fact on real hosts of all three families.

This is a *usage* example, not part of the library. Like
``examples/modules/gem/gem_gem_packages.py``, it reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model -- the target hosts are not hard-coded: the inventory
comes from ``inventory.json`` in the current working directory:

1. Read ``inventory.json`` from the current working directory and parse it as
   JSON -- an inventory is just a list of dictionaries, which is exactly what
   JSON expresses -- then validate it up front with ``validate_inventory`` so a
   malformed file fails with an ``InventoryError`` naming the offending entry,
   *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Gather on every one of them, with no ``when`` predicate filtering the host
   list: the three families the shared ``inventory.json`` holds -- ``"Alpine"``,
   ``"Ubuntu"`` and ``"RedHat"`` -- each ship a Go toolchain the helper below can
   install. A family-only guard would be the wrong shape for this module: the
   fact command is the same guarded version/env shell everywhere, so the read is
   not per-family work but one fan-out over the whole inventory, and every host
   is connected and printed.
4. Gather ``GoVersion`` on those hosts at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out across
   the inventory with ``asyncio.gather`` and returns a host-name-keyed mapping --
   then print each host's ``GoVersionInfo`` answer (or ``None``) with
   ``json.dumps(..., indent=2)``.

``GoVersion`` answers the toolchain question a build or install precondition
needs: one guarded shell runs ``go version && go env GOOS GOARCH`` and the
answer is the active version with its ``go`` prefix stripped, the full header
line kept ``raw``, and the default ``goos``/``goarch`` target platform.
Positional ``go env KEY...`` prints the two bare values one per line (no
``KEY=`` prefix, unlike the plain listing), so the parser reads the three
lines positionally. A ``devel`` toolchain still answers, with an empty
``version`` and the raw line intact.

Absence is ``None``, not an empty dict: like every go fact here the baseline's
``requires_command = "go"`` gate is deliberately dropped and lives in the shell
instead -- ``command -v go || exit 0`` short-circuits a host without the
toolchain to empty output, never to exit 127 and ``CommandNotFoundError`` --
and a single-valued fact reports ``None`` for "no answer" (the ``Which``
precedent) so callers branch on the answer directly. To make the read a
*meaningful* one, this script provisions the toolchain first, awaiting
``provision_go`` from the sibling ``provision_go.py`` (an idempotent install of
the family's own package -- ``golang-go`` through ``apt.packages``, ``golang``
through ``dnf.packages``, ``go`` through ``apk.packages``) before the gather, so
the fact command runs against a real ``go`` on every demo host.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

Run it with::

    uv run python examples/modules/go/go_go_version.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    GoVersion,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The go provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_go`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_go import provision_go


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install the Go toolchain on every host, each family's own package
        # manager, before the fact is gathered, so the example reads against a
        # real ``go`` (see provision_go.py).
        print("\n== Provisioning the go toolchain (provision_go.py) ==")
        await provision_go(inventory)

        # Materialize every inventory entry up front: nothing is filtered out,
        # so each family's host is connected and gets its own answer.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across the hosts concurrently: gather_fact
        # fans GoVersion.process out with asyncio.gather and returns a
        # host-name-keyed mapping. process runs the guarded version/env shell
        # over SSH and parses its three lines into a GoVersionInfo entry; a
        # host without the toolchain answers None, not an empty dict.
        versions = await gather_fact(hosts, GoVersion)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, and it fails
        # before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports an unreachable host, a failed command or a
        # rejected sudo credential as a typed error whose message already names
        # the host. A missing go binary is *not* one of them -- the fact's
        # self-guarding command reads it as absence -- so the errors reaching
        # here are the connection, privilege and package-manager provisioning
        # ones. Print that message -- no traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: go.GoVersion ==")
        print(json.dumps(versions[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
