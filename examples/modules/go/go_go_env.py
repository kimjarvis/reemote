# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``go.GoEnv`` fact on real hosts of all three families.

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
   fact command is the same ``go env`` listing everywhere, so the read is not
   per-family work but one fan-out over the whole inventory, and every host is
   connected and printed.
4. Gather ``GoEnv`` -- first the full listing, then a filtered read of the
   module/cache/proxy keys -- on those hosts at once with the driver's
   ``gather_fact`` helper, which fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a host-name-keyed
   mapping, then print each answer with ``json.dumps(..., indent=2)``.

``GoEnv`` returns the effective ``go env`` configuration as a ``KEY -> value``
mapping: hosts override ``GOPATH``, ``GOBIN``, ``GOMODCACHE`` or ``GOPROXY`` in
``/etc/profile`` or a user profile, so reading ``go env`` avoids hardcoding the
default paths. ``go env`` single-quotes every value; the parser strips one
matched outer quote pair and otherwise splits on the first ``=`` only, so a
``GOPROXY`` comma or a ``GOFLAGS`` space survives whole.

The shell is always the full ``go env`` listing and a filtered read narrows the
parsed mapping in ``process`` -- the baseline's filtered design ran
``go env <KEY>...``, which prints bare values with no ``KEY=`` prefix and is
unparseable back into a mapping; filtering in ``process`` also keeps the shell
(and the fact cache's key) independent of the key list. A filtered read keeps
the requested order and drops unset variables, and a host without go -- the
guarded command exits 0 on empty output, never 127 -- answers ``{}``. To make
the read a *meaningful* one, this script provisions the toolchain first,
awaiting ``provision_go`` from the sibling ``provision_go.py`` (an idempotent
install of the family's own package -- ``golang-go`` through ``apt.packages``,
``golang`` through ``dnf.packages``, ``go`` through ``apk.packages``) before the
gathers, so the fact command runs against a real ``go`` on every demo host.

The filtered keys are a module-level tuple so both passes build the same
hashable fact-cache entry.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

Run it with::

    uv run python examples/modules/go/go_go_env.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    GoEnv,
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

# The keys the filtered second read asks for: where modules, cached builds
# and the module proxy actually live on the host. A tuple, so gather_fact
# hashes it into a stable fact-cache entry.
INTERESTING_KEYS = ("GOPATH", "GOMODCACHE", "GOPROXY")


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
        # so each family's host is connected and gets its own mapping.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the full listing across the hosts concurrently:
        # gather_fact fans GoEnv.process out with asyncio.gather and returns a
        # host-name-keyed mapping of every ``go env`` variable to its
        # unquoted value.
        envs = await gather_fact(hosts, GoEnv)
        # The same fact with its ``keys`` argument: still the full listing on
        # the wire, narrowed in process to the requested order -- an unset or
        # unknown variable simply has no entry. gather_fact forwards fact
        # arguments and keys the cache by them, so this is a different (and
        # independently cached) read.
        filtered = await gather_fact(hosts, GoEnv, INTERESTING_KEYS)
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
        # self-guarding command reads it as an empty ``{}`` -- so the errors
        # reaching here are the connection, privilege and package-manager
        # provisioning ones. Print that message -- no traceback -- and exit
        # non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: go.GoEnv ==")
        print(json.dumps(envs[host.name], indent=2))
        print(f"== {host.name}: go.GoEnv({', '.join(INTERESTING_KEYS)}) ==")
        print(json.dumps(filtered[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
