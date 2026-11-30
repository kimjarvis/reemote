# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: load kernel modules on real hosts of every family.

This is a *usage* example, not part of the library. It shows reemote's
``server.modprobe`` operation, baseline ``server.modprobe`` parity for
loading kernel modules: the deploy first ensures the software behind the
request is installed, then loads a single module and ensures a whole tuple
of them, both under the family's own escalator because ``modprobe`` needs
root.

**Prerequisite software.** A ``modprobe`` request needs two things on the
host: the ``modprobe`` binary itself (the ``kmod`` package) and, for a module
that is not loaded yet, the module file inside the *running* kernel's
``/lib/modules`` directory. ``main`` therefore drives a small *install
deploy* (``install``) before the modprobe deploy -- the same two-run split
``two_deploy_split.py`` demonstrates -- and that deploy picks the family's
own package manager for the one package: ``apk.packages`` on Alpine,
``apt.packages`` on Ubuntu, ``dnf.packages`` on RedHat. Every demo host
already carries ``kmod``, so the install is a verified no-op there; it is
the step that makes the example self-contained on a host that does not.

What the example deliberately does *not* install is a ``kernel-modules-*``
package. A bare install of one only populates ``/lib/modules`` for the
*newest* installed kernel, so on a host that has not been rebooted into it
``modprobe`` answers "not found in directory" -- a version-sensitive trap
rather than a prerequisite. The module files requested below ship with the
kernel each demo host booted, which is what makes the example reproducible.

**Which modules, per family.** ``MODULES`` holds one tuple per family: the
first name is what the single-module request loads, and the whole tuple is
what the ``modprobe -a`` request that follows ensures. The Ubuntu and RedHat
hosts ask for ``nbd`` (loaded on web2 only), plus ``loop`` and ``brd`` -- all
three resolve against the running kernel's tree on those hosts. The Alpine
demo host is the interesting case: it boots ``6.18.58-0-virt`` while its
``/lib/modules`` carries ``6.18.65-0-virt``, so *no* modprobe can succeed
there -- not ``nbd``, not ``loop``, not ``ext4``. Asking for modules the host
already carries is what makes the request evaluable, so Alpine manages
``loop`` and ``ext4``, the two modules that host has had loaded since boot
(and needs for its loop-backed ``/data`` mount). The operation reads them off
``/proc/modules``, reports them loaded and yields no command.

The operation is idempotent on every family: it reads the ``KernelModules``
fact (the loaded modules from ``/proc/modules``) and yields a ``modprobe -a``
only for the names that are missing, so a host where ``loop`` is already
loaded re-loads nothing and a second run is a no-op everywhere. ``module``
accepts a single name or a tuple of names (tuples keep ``op()`` requests
hashable), and ``force=True`` would render ``modprobe -f`` -- without ever
forcing a reload of an already-loaded module. Unloading is the mirror image:
``present=False`` yields ``modprobe -r -a`` only for the names that are
loaded.

Every failure mode of the run -- an unreachable host, a rejected elevation,
or a ``modprobe`` that exits non-zero (a module unknown to the running
kernel, or in use on removal) -- reaches ``main`` as a typed error whose
message already names the host, so ``main`` catches them and prints one line
each instead of a traceback.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``): each plain ``Host``
lazily opens an asyncssh connection, reads ``/proc/modules`` for real, and
runs ``modprobe`` under ``sudo`` (or, on Alpine, the driver's passwordless
``doas -n``) where a module is missing.

No request carries a ``when`` guard, so no step renders as ``[skipped: when
guard ...]`` in its lockstep slot: kernel modules are system state on every
Linux distribution, and the ``"Alpine"``, ``"Ubuntu"`` and ``"RedHat"`` hosts
all get both the install request and both modprobe requests. What differs by
family is the package manager that installs ``kmod``, the module names each
request carries and the escalator -- and all three read the static
``host.family`` inside the deploy body, never a mutable fact, so the prepare
and apply phases reach the same decisions.

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/server/server_modprobe.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    apk,
    apt,
    dnf,
    format_log,
    format_plan,
    op,
    run,
    server,
    validate_inventory,
)

# The modules one family's deploy manages: the first name is the module the
# single-module request loads, the whole tuple is what the tuple request
# ensures. Module names are compared verbatim against /proc/modules, so a
# name counts as managed only in this exact spelling.
MODULES = {
    "Alpine": ("loop", "ext4"),
    "Ubuntu": ("nbd", "loop", "brd"),
    "RedHat": ("nbd", "loop", "brd"),
}

# A family missing from the table still gets a module its kernel can resolve:
# ``loop`` is loadable or built in on every Linux kernel this example runs on.
DEFAULT_MODULES = ("loop",)

# The package that provides the modprobe binary. The name is the same on all
# three families; only the package manager differs.
KMOD_PACKAGES = ("kmod",)


def modules_for(host: Host) -> tuple[str, ...]:
    """The module names this host's two requests manage.

    Reads only the static ``host.family``, so the deploy body decides the same
    way in the prepare and apply phases. The Alpine entry is the pre-satisfied
    one: that host's running kernel has no module tree, so it is asked only
    for modules it already has loaded.
    """
    return MODULES.get(host.family, DEFAULT_MODULES)


def is_alpine(host: Host) -> bool:
    """Whether the host elevates with ``doas`` rather than ``sudo``.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- but the escalator
    choice: the Alpine demo host ships no ``sudo`` binary, so its elevated
    commands ride the driver's passwordless ``doas -n``, while the Ubuntu and
    RedHat hosts elevate through ``sudo``.
    """
    return host.family == "Alpine"


def install(host: Host) -> Generator[OperationRequest]:
    """Install the package that provides ``modprobe``, per family.

    One request per host, always the same name, so each host's sequence is
    identical in the prepare and apply phases; which package manager runs is a
    static ``host.family`` choice, not a ``when`` guard. Package installs are
    idempotent -- ``kmod`` is present on every demo host, so the deploy plans
    no change there.
    """
    doas = is_alpine(host)
    if doas:
        yield op(
            apk.packages,
            name="Install kmod",
            packages=KMOD_PACKAGES,
            doas=True,
        )
    elif host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Install kmod",
            packages=KMOD_PACKAGES,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Install kmod",
            packages=KMOD_PACKAGES,
            sudo=True,
        )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Load one module, then ensure the family's whole module set.

    Branch-free in shape -- two requests, the same names on every host -- so
    the sequence is identical in the prepare and apply phases. Only the
    ``module`` argument varies, from the static ``host.family`` table, and
    which of those names are missing is decided inside the operation against
    the freshly gathered ``KernelModules`` fact.
    """
    doas = is_alpine(host)
    names = modules_for(host)
    yield op(
        server.modprobe,
        name="Load a single module",
        module=names[0],
        sudo=not doas,
        doas=doas,
    )
    yield op(
        server.modprobe,
        name="Load a tuple of modules",
        module=names,
        sudo=not doas,
        doas=doas,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        planned = ", ".join(
            "{} ({})".format(
                entry["host"],
                ", ".join(
                    MODULES.get(str(entry.get("family", "")), DEFAULT_MODULES)
                ),
            )
            for entry in inventory
        )
        print(f"\n== Modules to manage: {planned} ==")

        # Prerequisite run: modprobe needs the kmod binary, so the family's
        # own package manager puts it in place -- idempotently -- before the
        # deploy below gathers its facts and loads.
        await run(inventory, install)

        # --dry: prepare phase only. The module list is still gathered over
        # SSH (read-only) so the plan reflects each host's real pre-deployment
        # state; nothing is loaded.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply in lockstep across hosts. Step 1
        # loads the family's first module where missing; step 2 loads just
        # the missing ones of the whole tuple.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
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
    except HostConnectionError as exc:
        # A host could not be reached over SSH at all. Report it plainly --
        # naming every unreachable host -- instead of dumping an asyncssh
        # traceback, and exit non-zero so the failure is script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except PrivilegeError as exc:
        # The host was reached but rejected the elevation -- a wrong
        # ``sudo_password``, or a run-as user the login user may not become.
        # One line naming the host; the detail stays on ``__cause__``.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except CommandError as exc:
        # A ``modprobe`` invocation exited non-zero (a module unknown to the
        # running kernel, or in use on removal). The typed message
        # already names the host, the credential-free command and its
        # stderr, so print just that.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
