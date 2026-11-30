# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``rustup.RustupToolchains`` fact on every family's real server.

This is a *usage* example, not part of the library. Like
``examples/modules/cargo/cargo_cargo_packages.py``, it reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model -- the target hosts are not hard-coded: the
inventory comes from ``inventory.json`` in the current working directory:

1. Read ``inventory.json`` from the current working directory and parse it as
   JSON -- an inventory is just a list of dictionaries, which is exactly what
   JSON expresses -- then validate it up front with ``validate_inventory`` so a
   malformed file fails with an ``InventoryError`` naming the offending entry,
   *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Gather on every one of them, with no ``when`` predicate filtering the host
   list: the three families the shared ``inventory.json`` holds --
   ``"Alpine"``, ``"Ubuntu"`` and ``"RedHat"`` -- each ship a rustup the helper
   below can install. A family-only guard would be the wrong shape for this
   module: the fact command is the same ``rustup toolchain list`` everywhere, so
   the read is not per-family work but one fan-out over the whole inventory, and
   every host is connected and printed.
4. Gather ``RustupToolchains`` on those hosts at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out across
   the inventory with ``asyncio.gather`` and returns a host-name-keyed mapping --
   then print each host's toolchain-name -> ``RustupToolchainInfo`` mapping
   (whether each toolchain is the default, plus its release channel) with
   ``json.dumps(..., indent=2)``.

``RustupToolchains`` runs ``rustup toolchain list`` and detaches rustup's
trailing status marker from each row: the toolchain name is what precedes the
parenthesized part, and the toolchain is the default when the marker's flags --
``(default)``, ``(active)`` or ``(active, default)`` -- mention ``default``. The
channel is derived from the name: the whole leading field ``stable``, ``beta``
or ``nightly`` names those channels, everything else (a versioned install like
``1.83.0-x86_64-unknown-linux-gnu`` included) is ``custom``. The mapping comes
out sorted by toolchain name, the deterministic answer shape the module's
collection facts share.

The fact takes one optional argument, ``rustup_home``: with it the shell is
prefixed ``RUSTUP_HOME=<quoted> `` so a non-default install tree is listed;
without it the connecting user's own rustup home is read. This gather leaves it
at the default, so each host reports its own toolchains.

The design's ``requires_command = "rustup"`` gate is deliberately dropped, and
the fact command is bare: on a host without rustup it exits 127 and the gather
raises ``CommandNotFoundError`` (a ``CommandError``), because an environment
without the toolchain is an error the deployer hears about, not a silently
empty fact. To make the read a *meaningful* one, this script provisions the
toolchain manager first, awaiting ``provision_rustup`` from the sibling
``provision_rustup.py`` -- an idempotent install of each family's own rustup: the
``rustup`` deb through ``apt.packages`` on Ubuntu, upstream's static installer
placed at ``/usr/local/bin/rustup`` by an elevated ``Shell`` step on Enterprise
Linux, which ships no rustup RPM in any repository, and the ``rustup`` apk plus
the ``rustup-init`` symlink that turns it into a ``rustup`` on Alpine. Note that
none of the three downloads a *toolchain*: a freshly provisioned host has none
yet, so the honest first answer is the empty ``{}`` -- exactly the design's
``default = dict`` -- until ``rustup default stable`` or one of the operation
examples adds a toolchain.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

Run it with::

    uv run python examples/modules/rustup/rustup_rustup_toolchains.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    RustupToolchains,
    gather_fact,
    validate_inventory,
)

# The rustup provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_rustup`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_rustup import provision_rustup


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install the rustup toolchain manager on every host of the three
        # families before the fact is gathered, so the example reads against a
        # real ``rustup`` and the bare fact command never exits 127 (see
        # provision_rustup.py).
        print("\n== Provisioning rustup (provision_rustup.py) ==")
        await provision_rustup(inventory)

        # Materialize every inventory entry up front: nothing is filtered out,
        # so each family's host is connected and gets its own listing.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across the hosts concurrently: gather_fact
        # fans RustupToolchains.process out with asyncio.gather and returns a
        # host-name-keyed mapping. process runs ``rustup toolchain list`` over
        # SSH and parses its marker rows into a sorted name -> info mapping;
        # each host reports its own installed toolchains.
        rustup_toolchains = await gather_fact(hosts, RustupToolchains)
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
        # the host -- and a missing rustup too: the fact command is bare, so a
        # 127 exit surfaces as ``CommandNotFoundError``, a ``CommandError``
        # subclass caught here (it only reaches this if provisioning failed).
        # Print that message -- no traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: rustup.RustupToolchains ==")
        print(json.dumps(rustup_toolchains[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
