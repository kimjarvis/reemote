# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``java`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.java`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``java`` role mapping (``packages``, ``home`` -- the two
   variables of :class:`~reemote.roles.java.JavaVars`) is bound under the bare
   field names,
   the call-site ``JAVA_OVERRIDES`` below wins over them, and a bad value raises
   before any host is contacted.
3. Build the deploy -- ``java(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: the ``LinuxDistribution`` barrier (the per-family
   ``vars/<OS>-<major>.yml`` dispatch, which selects the package list and,
   on Ubuntu, gates the ``man1`` workaround) sits *inside* the body, not in a
   separate gather-then-run split. ``run_waves`` owns the host connections and
   closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- the distribution read
is a ``fact`` barrier, not factory IO -- so ``java(vars_set)`` is *called*, not
awaited.

The call-site ``overrides`` channel
-----------------------------------

``JAVA_OVERRIDES`` sets ``home`` (the role mapping's own key for the JDK
path) to a concrete JDK path, so the demonstration exercises the
``/etc/profile.d/java_home.sh`` write and not just the package install.
Overrides and the inventory mapping both use the model's bare field names --
there is no key prefix anywhere. Precedence is model
defaults < inventory role mapping < these overrides. The package list deliberately
stays unset so the vars table derives it from each host's gathered release.
The path below is Ubuntu-flavored; upstream's ``java_home`` is one global
variable too, so RedHat hosts receive the same profile line.

Installing and running
----------------------

The role renders nothing with a template engine: its one template is the
single line ``export JAVA_HOME={{ java_home }}``, reproduced byte-for-byte by a
plain f-string, so no ``reemote[templates]`` extra is needed. Run it with::

    uv run python examples/roles/java.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep
-- ``run_waves`` parks on the ``LinuxDistribution`` fact barrier and stops
(``barrier: LinuxDistribution -> unknown until run``), reading no further state
and applying nothing. A converged rerun is the honest preview: run the whole
program a second time and it reports no change, because the package is
installed (via apt with a fresh cache stamp on Ubuntu, via dnf on RedHat),
the man1 directory exists, and the profile script is byte-identical with the
right mode.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host (Alpine,
which upstream has no path for) returns before its first ``yield`` and appears
in no wave. A host whose gathered distribution does not match its declared
family, or whose release the role ships no vars file for, raises at the
barrier -- before any request is built, so nothing is half-installed.

Undoing the demo
----------------

The program does not leave a JDK on the hosts: like the apache example's restore
pass, ``main`` ends with an undo pass in a ``finally``, so a failed or
interrupted run tears the demo down too. Which OpenJDK release to hand back is
exactly what the role's ``include_vars`` dispatch decides from the gathered
release, so the undo pass reads the same fact through the same barrier -- it is
a second ``run_waves`` stream, not a plain ``run`` -- and asks
:func:`~reemote.roles.java.java_plan` (over the model defaults, which is what
this demo's ``packages`` field is left unset to mean) for the package tuple to
remove. The profile file the template task wrote goes first, as a
``files.file(present=False)`` removal that needs no dispatch at all; the
packages follow with the family's own manager (``purge=True`` on apt). The man
directory is deliberately left in place: ``/usr/share/man/man1`` is a stock
system path the role only ensured existed, and deleting a man directory is not
part of handing a JDK back. Every request is fact-gated, so an already-clean
host plans nothing, and an unsupported family receives no requests at all.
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
    PrivilegeError,
    StageItem,
    apt,
    dnf,
    fact,
    files,
    op,
    resolve_vars,
    run_waves,
    server,
    validate_inventory,
)
from reemote.roles import JavaVars, java
from reemote.roles.java import JAVA_HOME_PROFILE, TARGET_FAMILIES, java_plan

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# ``home`` turns on the JAVA_HOME profile write (the template task the role
# skips when ``home`` is empty), so the demonstration covers the full
# stream, not just the packages. ``packages`` stays unset on purpose: the
# per-family ``vars/<OS>-<major>.yml`` table then selects the OpenJDK version
# from each host's gathered release. Overrides use the model's bare field
# names -- the same names the inventory's ``java`` role mapping uses -- and
# win over it for every host.
JAVA_OVERRIDES = {
    "home": "/usr/lib/jvm/java-21-openjdk-amd64",
}

# The undo reuses the role's own dispatch, so it needs the variables the
# dispatch runs on: ``packages`` unset, i.e. the ``vars/<OS>-<major>.yml``
# selection the demo installs, and ``home`` irrelevant for the removal.
_UNDO_VARS = JavaVars()


def undo_java(host: Host) -> Generator[StageItem, Any]:
    """Hand everything the role installed back: the profile, then the JDK.

    The profile removal is family-agnostic, so it is yielded before the
    barrier; the ``LinuxDistribution`` read that follows is the role's own
    dispatch source, which is what names the packages to remove. An
    unsupported host raises here exactly as the role's body does -- and the
    undo pass reports it without masking the demo's own error.
    """
    if host.family not in TARGET_FAMILIES:
        return
    yield op(
        files.file,
        name=f"Remove {JAVA_HOME_PROFILE}",
        path=JAVA_HOME_PROFILE,
        present=False,
        sudo=True,
    )
    info = yield fact(server.LinuxDistribution)
    plan = java_plan(_UNDO_VARS, info, host.family)
    if host.family == "RedHat":
        yield op(
            dnf.packages,
            name="Remove the installed OpenJDK",
            packages=plan.packages,
            present=False,
            sudo=True,
        )
    else:
        yield op(
            apt.packages,
            name="Remove the installed OpenJDK",
            packages=plan.packages,
            present=False,
            purge=True,
            sudo=True,
        )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo wave over the families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run_waves(entries, undo_java)
    print("\n== Undo pass: JAVA_HOME profile and the dispatched OpenJDK removed ==")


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
        # inventory's java role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(JavaVars, "java", inventory, overrides=JAVA_OVERRIDES)
        # The role's whole task list: one per-host generator, barrier and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = java(vars_set)

        # Dry preview: one wave deep. The run parks on the LinuxDistribution
        # fact barrier (the first item the body yields) and stops, reading no
        # further state and applying nothing. run_waves owns the hosts and
        # closes them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- the distribution read, then the man1 directory (Ubuntu),
        # the OpenJDK install (apt with the folded cache refresh, or dnf), and
        # the JAVA_HOME profile install plus its mode convergence.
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
        # A rejected role variable (pydantic's ValidationError is a ValueError),
        # or the role body's own hard error at the LinuxDistribution barrier:
        # the host reports a distribution outside its declared family, carries
        # no readable major version, or names a release the role ships no vars
        # file for. Each raises before the request wave is built, so nothing is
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
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded JDK on an otherwise clean run must fail the program, a
        # teardown hiccup on a failed run must not mask it.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
