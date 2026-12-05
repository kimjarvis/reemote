# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``redis`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.redis`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``redis`` role mapping (``port``, ``bind_interface``, ``save``,
   ``requirepass``, ``enabled`` and the rest of the
   :class:`~reemote.roles.redis.RedisVars` fields) is bound under the bare field
   names, the call-site ``REDIS_OVERRIDES`` below wins over them, and a bad
   value raises before any host is contacted.
3. Build the deploy -- ``redis(vars_set)`` is the role's whole task list and its
   handler, one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver a role needs: the ``checkpoint("configure done")`` that
   reads the config change and selects the ``restart redis`` hosts sits *inside*
   the body, not in a separate gather-then-run split. ``run_waves`` owns the
   host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

Installing and running
----------------------

The role renders ``redis.conf.j2`` with Jinja2, which reemote does not ship:
install the ``reemote[templates]`` extra (or run inside this repo, whose
``dev`` group declares jinja2). Run it with::

    uv run python examples/roles/redis.py

The call-site ``overrides`` channel
-----------------------------------

``REDIS_OVERRIDES`` moves the listen port to ``6380`` and disables snapshot
persistence (an empty ``save``), so the demonstration writes a config that
visibly differs from the packaged default and the ``restart redis`` handler has
something to fire on. Overrides and the inventory mapping both use the model's
bare field names -- there is no key prefix anywhere -- and the overrides win
over the inventory's ``redis`` role mapping for every host. Everything else
stays default: the loopback ``bind_interface`` keeps the daemon off the network,
and each family keeps its own ordering -- config before package install on the
role's Debian hosts, install first on RedHat.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- the role reads no
facts, its only barrier is the checkpoint -- so ``redis(vars_set)`` is *called*,
not awaited.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass plans the request
wave and parks on the ``checkpoint`` barrier (``run_waves`` stops there: the
notification read needs a real apply report), so nothing is applied.
Convergence is what the offline pytest suite pins: on a rerun against a
converged host every request reports no change, the notification set is empty,
and the handler wave never appears -- the package is installed, the config
directory is redis:redis in the family's mode (``02770`` on Ubuntu, ``0750`` on
RedHat), the config is byte-identical with redis:redis metadata at the family's
mode (``0640``/``0644``), and the service is running and enabled. The rerun
converges on a *live* host too: ``dpkg`` re-owns ``/etc/redis`` to
``redis:redis 02770``, so the unprivileged idempotence probe cannot traverse
into that directory and reads the managed file as absent -- GitHub issue #70's
traversal gate answers that with an elevated re-probe, which sees the file and
reports no change. The elevated rerun, on both families, is pinned offline by
``tests/roles/test_redis.py``.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run tears the demo down too. The pass gives
back the package the role installed under the family's
:data:`~reemote.roles.redis.PACKAGE_DEFAULTS` name (``redis-server`` on Ubuntu,
``redis`` on RedHat) and then the configuration the role rendered over the packaged
one, :data:`~reemote.roles.redis.CONF_PATH`. On Ubuntu the purge would take
``/etc/redis/redis.conf`` on its own; the explicit removal is there for the RedHat
half, where ``dnf`` leaves a ``%config`` file behind. Both names come from frozen
family tables, so -- as with ``memcached`` -- the pass needs no
``LinuxDistribution`` read and runs as one wave of fact-gated requests.

Three things are deliberately kept. ``/etc/redis`` and the ``redis`` user and group
are the packaging's own, which the role only re-modes; the RDB dump and
``/var/log/redis`` are data the daemon wrote, not the role; and the ``enablerepo``
of a RedHat host scopes that one transaction and persists nothing -- the repository
itself belongs to ``repo_epel``/``repo_remi``. The unit is stopped and disabled by
the package removal, so no ``systemd.service`` request is issued here.
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    apt,
    dnf,
    files,
    op,
    resolve_vars,
    run,
    run_waves,
    validate_inventory,
)
from reemote.roles import RedisVars, redis
from reemote.roles.redis import (
    CONF_PATH,
    PACKAGE_DEFAULTS,
    TARGET_FAMILIES,
)

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# ``port`` and the empty ``save`` make the rendered config differ from the
# packaged default, so the first apply demonstrably writes the file and
# demonstrably restarts the service through the checkpoint -> handler wave.
# Overrides use the model's bare field names -- the same names the inventory's
# ``redis`` role mapping uses -- and win over it for every host.
REDIS_OVERRIDES = {
    "port": 6380,
    "save": (),
}


def undo_redis(host: Host) -> Generator[OperationRequest]:
    """Hand the package and the rendered config back.

    The family table entry is the whole answer for the package name, so the
    stream carries no barrier and the pass is one wave.
    """
    if host.family not in TARGET_FAMILIES:
        return
    package = PACKAGE_DEFAULTS[host.family]
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Remove Redis.",
            packages=(package,),
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Remove Redis.",
            packages=(package,),
            present=False,
            sudo=True,
        )
    yield op(
        files.file,
        name="Remove the Redis configuration.",
        path=CONF_PATH,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the two families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_redis)
    print("\n== Undo pass: the redis package and its configuration removed ==")


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo finally
    # below: while it is still ``None`` no host was contacted, so there is
    # nothing to hand back. ``demo_ok`` distinguishes the two ways the program
    # can fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's redis role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(RedisVars, "redis", inventory, overrides=REDIS_OVERRIDES)
        # The role's whole task list and handler: one per-host generator,
        # barrier and all. A plain (non-async) factory, so it is called, not
        # awaited.
        deploy = redis(vars_set)

        # Dry preview: the request wave is planned, then the run parks on the
        # checkpoint barrier -- the notification read needs a real apply report,
        # so the handler wave stays unplanned (like Ansible's --check skipping
        # handlers). Nothing is applied. run_waves owns the hosts and closes
        # them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, parked at the checkpoint) ==")
        print(report.tree())

        # Real run: the configure wave (configuration directory, rendered config
        # install plus its metadata companion, package, service start/enable),
        # the checkpoint, then the handler wave on the notified hosts only.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        demo_ok = True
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
        # A rejected role variable: pydantic's ValidationError is a ValueError,
        # raised by resolve_vars before any host is contacted. An ImportError
        # here would mean the reemote[templates] extra is missing -- the render
        # happens when the first configure wave is built.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded daemon package and config file on an otherwise clean run
        # must fail the program.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
