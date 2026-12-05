# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``composer`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.composer`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``composer`` role mapping (``path``, ``version``, ``home_owner``,
   ``global_packages`` and the rest of the
   :class:`~reemote.roles.composer.ComposerVars` fields) is bound under the
   bare field names, and a
   bad value raises before any host is contacted. The one knob that is not a
   ``ComposerVars`` field, ``php_executable``, stays a top-level inventory key
   in ``host.extra`` and is read raw by the
   deploy body -- it is the image-wide PHP contract, not the composer role's.
   This script passes one call-site ``override`` so the
   global-require and ``$PATH`` halves are demonstrated; the library default for
   ``global_packages`` is the role's own empty list.
3. Build the deploy -- ``composer(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: its ``stat`` gate, its ``~/.composer`` home lookup, the
   control-side signature fetch and the installer/require actions are barriers
   *inside* the body, not separate ``run()`` calls. ``run_waves`` owns the host
   connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- the control-side
signature fetch is a per-host ``control`` barrier inside the body, not factory
IO -- so ``composer(vars_set)`` is *called*, not awaited.

Installing and running
----------------------

The role needs no extra: both templates (``auth.json`` and the ``$PATH`` entry)
are rendered with ``json.dumps`` and an f-string, so there is no Jinja2 and no
PyYAML. Run it with::

    uv run python examples/roles/composer.py

The signature and the installer are fetched **control-side**
(``files.fetch_url`` / ``files.download``), so the machine running this script --
not the target host -- needs egress to ``composer.github.io`` and
``getcomposer.org``. The target needs PHP >= 5.4 and ``git`` on its ``$PATH``
before the run, and -- for the demonstrated global-require step -- egress to
``packagist.org`` and ``github.com``, because that step is Composer itself
downloading on the host exactly as the Ansible role does.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep --
and because the role's very first item is the ``FileExists`` stat gate on the
composer binary, it parks there at once (``barrier: FileExists -> unknown until
run``), reading no state, fetching nothing and applying no request. A converged
rerun is the honest preview: run the whole program a second time and it reports
no change, because the binary exists (so the whole installer half, the signature
fetch included, is skipped) and every configured package's ``vendor`` directory
exists (so no require action re-runs).

Hosts outside the ``"Ubuntu"`` family emit nothing at all -- the role's family
guard is its body's opening ``if``, so such a host returns before its first
``yield`` and appears in no wave.

Undoing the demo
----------------

The role ships no removal variables -- ``global_packages`` empty would skip the
require loop, not reverse it -- so the undo takes the second route: it undoes the
actions. Like the apache example's restore pass, ``main`` ends with that pass in a
``finally``, so a failed or interrupted run tears the demo down too. The four
paths the role wrote are named by the role's own constants and helpers: the
``/etc/profile.d`` entry, the phar at ``composer_path``, and the two ``/tmp``
staging files (the installer download and the phar the role's ``mv`` equivalent
already consumes -- re-issuing its removal costs nothing and covers a run that
stopped between the action and the copy). The composer home itself cannot be
named statically: ``~/.composer`` is tilde-expanded against the gathered
``server.Home`` of ``home_owner``, so the undo reads the same fact the role does
and then removes the whole directory with ``files.directory(present=False)``
(``rm -rf``) -- the directory the role created, holding ``composer.json``, the
``vendor`` tree the ``global require`` action downloaded and ``auth.json``. Every
request is fact-gated, so a host the demo never touched plans nothing.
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
    fact,
    files,
    op,
    resolve_vars,
    run_waves,
    server,
    validate_inventory,
)
from reemote.roles import ComposerVars, composer
from reemote.roles.composer import (
    INSTALLER_PATH,
    PHAR_PATH,
    PROFILE_PATH,
    resolve_home,
    resolve_settings,
)

# The one call-site override the demo passes: a global package, so both the
# require half and the ``$PATH`` entry are exercised. The library default for
# ``global_packages`` is the role's own empty list.
COMPOSER_OVERRIDES = {"global_packages": (("phpunit/phpunit", "@stable"),)}

# The variables the undo runs on: the model with this demo's call-site override
# folded in, so ``resolve_settings`` hands it the same phar path, home and
# package list the deploy resolved.
_UNDO_VARS = ComposerVars(**COMPOSER_OVERRIDES)


def undo_composer(host: Host) -> Generator[StageItem, Any]:
    """Remove every artifact the role left: phar, staging files, home, profile.

    The four fixed paths lead the stream -- they need no gathered state -- and
    the composer home follows the ``server.Home`` barrier, because the role
    expands ``~/.composer`` against the owner's home on the target. A host
    outside the family returns before its first ``yield``, exactly as the role
    does.
    """
    if host.family != "Ubuntu":
        return
    settings = resolve_settings(_UNDO_VARS, host)
    yield op(
        files.file,
        name="Remove the composer $PATH entry.",
        path=PROFILE_PATH,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the composer phar.",
        path=settings.composer_path,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the staged composer installer.",
        path=INSTALLER_PATH,
        present=False,
    )
    yield op(
        files.file,
        name="Remove the staged composer.phar.",
        path=PHAR_PATH,
        present=False,
        sudo=True,
    )
    home_base = yield fact(server.Home, user=settings.home_owner)
    yield op(
        files.directory,
        name="Remove the composer home.",
        path=resolve_home(settings.home_path, home_base),
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the family the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if not entries:
        print("\n== Undo pass: no Ubuntu entries, nothing to hand back ==")
        return
    await run_waves(entries, undo_composer)
    print("\n== Undo pass: phar, staging files, composer home and profile removed ==")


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
        # inventory's composer role mapping over the model defaults. A rejected
        # value -- a relative path, a scoped-out branch, a malformed
        # package list -- or a key that names no field raises here, not
        # mid-run. The one override demonstrates the global-require and $PATH
        # halves; the library default for global_packages is the role's own [].
        vars_set = resolve_vars(
            ComposerVars,
            "composer",
            inventory,
            overrides=COMPOSER_OVERRIDES,
        )
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = composer(vars_set)

        # Dry preview: one wave deep. The role's first item is the FileExists
        # stat gate on the composer binary, so the run parks there before
        # reading any state, fetches nothing and applies nothing. run_waves owns
        # the hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH, each barrier closing its own wave. The wave count grows with
        # the configured package list -- one require action per missing package.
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
        # A rejected role variable (pydantic's ValidationError and a RoleVarsError
        # for an unknown key in the composer mapping are both a ValueError), or
        # the role body's
        # own hard error: an empty php_executable in host.extra, or a
        # home_owner whose home directory cannot be resolved on the
        # target. Each is raised before any request runs, so nothing is
        # half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including the
        # installer or a composer global require action that exited non-zero,
        # which the role raises as a CommandError from the barrier's own Result.
        # Print that message -- no traceback -- and exit non-zero so the failure
        # stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between two
        # waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded phar on an otherwise clean run must fail the program, a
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
