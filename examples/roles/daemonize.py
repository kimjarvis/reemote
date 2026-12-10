# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``daemonize`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.daemonize`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``daemonize`` role mapping (``version``, ``workspace`` and ``install_path``,
   the whole :class:`~reemote.roles.daemonize.DaemonizeVars` surface) is bound
   under the bare field names, the call-site ``DAEMONIZE_OVERRIDES`` below wins
   over them, and a bad value raises before any host is contacted.
3. Build the deploy -- ``daemonize(vars_set)`` is the role's whole task list,
   one per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: the read that decides the build (``is daemonize
   already on PATH?``) is a ``fact`` barrier *inside* the body, not a separate
   ``run()`` call. ``run_waves`` owns the host connections and closes them
   itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

The call-site ``overrides`` channel
-----------------------------------

``DAEMONIZE_OVERRIDES`` is empty: the role's three defaults (``version``
``1.7.7``, ``workspace`` ``/root``, ``install_path`` ``/usr``) are the upstream
role's own ``defaults/main.yml``, so nothing needs pinning for the shipped
inventory. It shows where a site would set them -- overrides use the model's
bare field names and win over the inventory's ``daemonize`` role mapping for
every host. Precedence is model defaults < inventory role mapping < these
overrides.

Installing and running
----------------------

No extra is needed beyond the library itself -- the role renders nothing, it is
one tarball and one build::

    pip install reemote

Run it with::

    uv run python examples/roles/daemonize.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep
-- ``run_waves`` plans the setup requests (the family's toolchain, the tarball
extraction), parks on the ``fact(server.Which)`` barrier and stops
(``barrier: which daemonize -> unknown until run``), gathering nothing and
applying nothing. A converged pass is the honest preview: run the deploy again
over a host the undo pass never touched and the toolchain request is a no-op,
the ``creates:`` gate skips the extraction, and the ``PATH`` probe finds
``daemonize``, so the build barrier is never emitted at all -- the shape the
second ``run_waves`` reports in the offline suite. The program's own undo pass
removes the binary and the tree when it ends, so the next full run builds again.

The real run needs outbound HTTPS to ``github.com`` on the *controller* (the
tarball is fetched control-side and spooled to the host), and the build wave
compiles as root on the host. Hosts outside the ``"Ubuntu"`` and ``"RedHat"``
families emit nothing at all -- the role's family guard is its body's opening
``if``, so such a host returns before its first ``yield`` and appears in no
wave. The Alpine entries of the shipped inventory are therefore skipped, and
the one request that differs between the served families is the toolchain that
opens the deploy: ``build-essential`` through ``apt`` on Ubuntu, ``gcc`` and
``make`` through ``dnf`` on RedHat. Everything after it -- the tarball, the
``PATH`` read, the ``configure``/``make`` chain -- is the same shell on both.

The compiler capability gate
----------------------------

Upstream ``daemonize.c`` calls ``initgroups()`` without ``#include <grp.h>``, so
a default compiler that treats an implicit function declaration as an error
aborts the build. Both rules below name such a release, and the gate drops
those hosts from the deploy rather than letting them fail mid-wave: Ubuntu 26.04
``resolute`` (gcc 15) and Enterprise Linux 10 (gcc 14, verified on the demo
host, where the build stops on exactly that diagnostic). EL9 (gcc 11) and the
older Ubuntu releases only warn, so they build. The read is one ``/etc/os-release``
line per target host; a host the probe cannot answer for stays in, because the
rule is about the distribution's default compiler, not about the probe.

Sharing the demo host
---------------------

The demo hosts also run the other role examples. This role leaves a compiled
``/usr/sbin/daemonize`` (plus the source tree under ``/root``) on each host it
serves, which no other role reads. To undo a real run::

    ssh <user>@<host> 'sudo rm -f /usr/sbin/daemonize && sudo rm -rf /root/daemonize-release-*'

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the utility back too. Two
requests, both read out of the role's own plan: the installed binary under
``<install_path>/sbin`` -- where ``make install`` puts it for the prefix the
build was given -- and the source tree the ``files.unarchive`` request unpacked
into the workspace, objects and all. The tarball needs no removal:
``files.unarchive`` spools it and cleans the spool up behind itself.

The toolchain is deliberately left installed. The role asks for it as a
declarative prerequisite rather than as the demo's payload, and the same sweep
that runs this example runs ``passenger``, ``php_xdebug`` and ``ruby``, each of
which builds something. Purging a compiler collection here would have a
teardown uninstall software it only ever asserted was present, and would make
every later build in the directory start from an empty ``/usr/include``.

Nothing else survives: the build wrote no configuration, created no user and no
unit, and the source tree is the only thing under the workspace this role
touched.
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
    Shell,
    files,
    gather_action,
    op,
    resolve_vars,
    run,
    run_waves,
    validate_inventory,
)
from reemote.roles import DaemonizeVars, daemonize
from reemote.roles.daemonize import TARGET_FAMILIES, resolve_daemonize

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names (``version``) -- the same names the
# inventory's ``daemonize`` role mapping uses -- and win over it for every
# host. See the docstring: the shipped defaults already match upstream, so
# there is nothing to pin here; this is where a site would change them.
DAEMONIZE_OVERRIDES: dict[str, str] = {}

#: Ubuntu codenames whose default gcc enforces C23 (implicit function
#: declarations are hard errors). The upstream ``daemonize.c`` calls
#: ``initgroups()`` without ``#include <grp.h>``, so the build aborts.
GCC_C23_CODENAMES = frozenset({"resolute"})

#: Enterprise Linux majors whose default gcc is 14 or newer, i.e. the same
#: strictness: EL10 ships gcc 14 (the build aborts on the missing
#: ``initgroups()`` prototype there too), EL9 ships gcc 11, which warns.
GCC_C23_EL_MAJORS = frozenset({"10"})

#: Shell command the capability gate runs on each host in either target family:
#: the ``os-release`` fields both rules read, in one line. ``$VERSION_CODENAME``
#: is empty on an Enterprise Linux image that does not define it.
GCC_C23_PROBE = '. /etc/os-release && echo "$ID $VERSION_ID $VERSION_CODENAME"'


def gcc_is_strict(family: str, release: str) -> bool:
    """Whether one host's distribution release ships a C23-strict default gcc.

    ``release`` is the probe's ``"<id> <version_id> <codename>"`` line. An
    unreadable line answers ``False`` -- the gate drops a host on evidence, not
    on a missing fact.
    """
    fields = release.split()
    if len(fields) < 2:
        return False
    if family == "Ubuntu":
        codename = fields[2] if len(fields) > 2 else ""
        return codename in GCC_C23_CODENAMES
    return fields[1].split(".")[0] in GCC_C23_EL_MAJORS


async def daemonize_capable(
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """Inventory entries whose gcc can compile the daemonize source.

    Only the ``TARGET_FAMILIES`` entries are probed (the role's family guard
    drops others). Returns ``None`` when no such entry exists (nothing to
    gate); otherwise the full inventory minus hosts on a C23-strict release.
    """
    targets = [e for e in entries if e.get("family") in TARGET_FAMILIES]
    if not targets:
        return None
    blocked: set[str] = set()
    hosts = [Host.from_inventory(e) for e in targets]
    try:
        results = await gather_action(hosts, Shell, command=GCC_C23_PROBE)
    finally:
        await asyncio.gather(*(h.aclose() for h in hosts))
    for e in targets:
        result = results[e["host"]]
        release = (result["stdout"] if result else "").strip()
        if result and gcc_is_strict(e["family"], release):
            blocked.add(e["host"])
    return [e for e in entries if e["host"] not in blocked]


# The plan the undo reads its two paths from -- the same
# :func:`resolve_daemonize` the deploy calls, so a moved
# ``daemonize_workspace`` or ``daemonize_install_path`` moves this pass with
# it. Static input only, so no barrier is needed to answer it.
_UNDO_PLAN = resolve_daemonize(DaemonizeVars(**DAEMONIZE_OVERRIDES))


def undo_daemonize(host: Host) -> Generator[OperationRequest]:
    """Remove the binary, then the tree that built it.

    Both paths are plan fields, so the pass is one wave and never reads the
    host -- unlike the deploy, whose ``server.Which`` probe decides whether
    the build runs at all.
    """
    if host.family not in TARGET_FAMILIES:
        return
    yield op(
        files.file,
        name="Remove the installed daemonize binary.",
        path=f"{_UNDO_PLAN.install_path}/sbin/daemonize",
        present=False,
        force=True,
        sudo=True,
    )
    yield op(
        files.directory,
        name="Remove the daemonize build tree.",
        path=_UNDO_PLAN.src_dir,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the target-family hosts the role actually served."""
    entries = [
        entry for entry in inventory if entry.get("family") in TARGET_FAMILIES
    ]
    if not entries:
        print("\n== Undo pass: no Ubuntu or RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_daemonize)
    print("\n== Undo pass: the daemonize binary and its build tree removed ==")


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo finally
    # below: while it is still ``None`` no host was contacted, so there is
    # nothing to hand back. ``demo_ok`` distinguishes the two ways the program
    # can fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in entries))

        # Capability gate (issue #120 section 4, extended to the role's RedHat
        # half): a release whose default gcc treats an implicit function
        # declaration as an error -- Ubuntu 26.04 resolute (gcc 15), Enterprise
        # Linux 10 (gcc 14) -- cannot build the upstream ``daemonize.c``, which
        # calls ``initgroups()`` without ``#include <grp.h>``. Skip such hosts
        # cleanly instead of failing their build wave.
        capable = await daemonize_capable(entries)
        if capable is not None:
            if not any(e.get("family") in TARGET_FAMILIES for e in capable):
                print(
                    "\n== Skipped: every Ubuntu and RedHat host in this inventory "
                    "runs a C23-strict release that cannot build daemonize =="
                )
                return
            entries = capable

        inventory = entries

        # Resolve the role's variables before any host is contacted: the
        # inventory's daemonize role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            DaemonizeVars, "daemonize", inventory, overrides=DAEMONIZE_OVERRIDES
        )
        # The role's whole task list: one per-host generator, barrier and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = daemonize(vars_set)

        # Dry preview: one wave deep. run_waves plans the setup requests, parks
        # on the fact(server.Which) barrier and stops, applying nothing.
        # run_waves owns the hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- the setup wave, the PATH probe it closes, then (only on a
        # host the probe found bare) the build wave.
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
        # A rejected role variable (pydantic's ValidationError is a ValueError)
        # or a typoed role-mapping key (RoleVarsError). Both are raised while
        # the inventory is resolved, so no host was contacted.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including a
        # build whose ``configure``/``make`` chain exits non-zero, which the
        # role raises from the barrier's own ``Result``. Print that message --
        # no traceback -- and exit non-zero so the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded build tree on an otherwise clean run must fail the program.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
