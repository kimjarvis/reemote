# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``rabbitmq`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.rabbitmq`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``rabbitmq`` role mapping (``version``, ``state``, ``enabled``, the two
   repository URL overrides and the key URLs -- the fields of
   :class:`~reemote.roles.rabbitmq.RabbitmqVars`) is bound under the bare field
   names, the call-site ``RABBITMQ_OVERRIDES`` below wins over them, and a bad
   value raises before any host is contacted.
3. Build the deploy -- ``rabbitmq(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: its ``fact`` barrier (the ``LinuxDistribution`` release
   read that derives the codename-fed repository URLs, the Erlang pin branch and
   the Ubuntu ``>= 18`` man-directory gate) and, on RedHat only, the
   ``control(files.fetch_url)`` barrier that reads the vendor signing key before
   ``dnf.key`` sit *inside* the body, not in separate ``run()`` calls.
   ``run_waves`` owns the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- the distribution read
is a ``fact`` barrier and the GPG key read is a ``control`` barrier, not
factory IO -- so ``rabbitmq(vars_set)`` is *called*, not awaited.

The call-site ``overrides`` channel
-----------------------------------

``RABBITMQ_OVERRIDES`` pins ``version="3.13.7"``, so the demonstration exercises
the *modern* branch of the upstream ``apt_pin.j2`` template (Erlang ``
1:26.2.5.9-1`` instead of the ``3.12.2`` default's ``1:25.3.2.18-1``) and the
matching ``rabbitmq-server=3.13.7-1`` apt pin / ``rabbitmq-server-3.13.7-1.el8.
noarch.rpm`` GitHub release download -- not just the stock defaults. (The
version is chosen because that revision is actually published in the vendor
``noble`` repository; the upstream default ``3.12.2`` is no longer there.)
Overrides and the inventory mapping both use the model's bare field names --
there is no key prefix anywhere. Precedence is model defaults < inventory role
mapping < these overrides.

Installing and running
----------------------

The role renders nothing: the Erlang pin file is an f-string (the one Jinja
template upstream ships has no control flow beyond a version compare), so no
``reemote[templates]`` extra is needed. Run it with::

    uv run python examples/roles/rabbitmq.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep
-- ``run_waves`` parks on the ``LinuxDistribution`` fact barrier and stops
(``barrier: LinuxDistribution -> unknown until run``), reading no further state
and applying nothing. On a *converged* rerun Ubuntu changes exactly one entry,
``Update apt cache.`` -- upstream's ``apt: update_cache=true`` task carries no
``cache_valid_time`` and reported changed on every run too (D5); everything
else no-ops by content or by the package database, and the service is already
running and enabled. A converged RedHat host changes nothing at all: the key
fetch still runs (``rpm_key`` downloaded before consulting the keyring, D6),
but the import is gated on ``RpmGpgKeys``, the download is content-idempotent,
and the install converges on the rpm database through the
``package=``/``version=`` hint even after ``/tmp`` cleaned the staged ``.rpm``.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave.
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.roles import RabbitmqVars, rabbitmq

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# The version pins the modern-Erlang branch of the upstream template, so the
# demonstration covers the derived pin file, the apt spec and the release RPM
# URL -- not just the stock 3.12.2 defaults. Overrides use the model's bare
# field names -- the same names the inventory's ``rabbitmq`` role mapping uses
# -- and win over it for every host.
RABBITMQ_OVERRIDES = {
    "version": "3.13.7",
}


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's rabbitmq role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            RabbitmqVars, "rabbitmq", inventory, overrides=RABBITMQ_OVERRIDES
        )
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = rabbitmq(vars_set)

        # Dry preview: one wave deep. The run parks on the LinuxDistribution
        # fact barrier (the first item the body yields) and stops, reading no
        # further state and applying nothing. run_waves owns the hosts and
        # closes them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- the release read, then on Ubuntu the man gate, the two
        # deb822 repos and their keyrings, the Erlang pin, the cache refresh
        # and the packages; on RedHat the erlang install, the control-side key
        # fetch and import, the staged release RPM and its install. The
        # service state closes the stream on both families.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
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
    except (ValueError, TypeError) as exc:
        # A rejected role variable (pydantic's ValidationError is a ValueError)
        # or the role body's own hard error: a version that is not dotted
        # digits, a Debian host whose gathered release carries no
        # VERSION_CODENAME for the repository URLs, or a host declared into the
        # RedHat family whose gathered distribution says otherwise. Each is
        # raised before the requests it gates are built, so nothing is
        # half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
