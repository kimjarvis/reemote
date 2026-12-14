# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create and remove a virtualenv with ``uv venv``.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``, so
   a malformed file fails with an ``InventoryError`` before any host is
   materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, none of them guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

Unlike the pytest suite -- which injects ``SimulatedHost`` via ``run``'s
``host_factory`` and never touches the network -- this example uses the *default*
factory (``Host.from_inventory``); each ``Host`` lazily opens an asyncssh
connection and ``run`` closes it when the deploy finishes.

``uv.venv`` is reemote's port of pyinfra's ``uv.venv``: it creates (or, with
``present=False``, removes) a virtualenv with ``uv venv``. The operation is
idempotent on a private existence probe -- a guarded ``test -e <path>/bin/activate``
-- so a venv that already exists is simply converged and no command is sent. The
script yields the *same* create request twice and the *same* removal request
twice to show that idempotence across the two phases: prepare plans both halves of
each pair as changes, while apply runs the first and reports the second as a
no-op against the fresh per-step fact cache. Creating and then removing the venv
restores the venv path. A final ``uv.pythons`` removal, issued only on hosts that
had no uv-managed ``3.13.*`` interpreter before the run, uninstalls the managed
Python 3.13 the create may have downloaded; a pre-existing managed 3.13 is
preserved. The eligibility is read from ``Pythons`` before the deploy starts, so
the removed interpreter is one this example caused to exist.

``path`` is treated as the venv directory itself throughout -- the probe, the
``uv venv <path>`` create and the ``rm -rf <path>`` removal all point at the same
location -- which corrects pyinfra's own mismatch (it keyed existence on
``<path>/.venv/bin/activate`` yet created the venv *at* ``<path>``). The create
here passes ``seed=True`` (bootstrap ``pip`` into the venv), a base
``python="3.13"``, ``link_mode="copy"``, ``site_packages=True`` and
``extra_args="--no-cache"``, rendered as ``uv venv --seed --link-mode copy
--system-site-packages --python 3.13 --no-cache <path>``. A host whose system
interpreter is not 3.13 does not fail: uv downloads its own managed 3.13 build
first, which was verified live on the musl (Alpine) and glibc (Ubuntu,
Enterprise Linux) demo hosts alike. ``allow_existing`` and ``clear_existing``
are mutually exclusive: each is exercised on its own separate ``/tmp`` path
(``allow_existing`` on ``/tmp/reemote-uv-example-venv-allow``,
``clear_existing`` on ``/tmp/reemote-uv-example-venv-clear``), each created and
removed again in the same deploy. The mutual exclusion, like an empty ``path``,
is rejected before the fact read so a bad request fails without an SSH round
trip.

The venv lives in the SSH user's own writable ``/tmp`` path, so both the create
and the removal are unprivileged on every family -- no request carries ``sudo``
(``doas=True`` on the sudo-less Alpine host would be needed to create under a
root-owned parent instead).

No request carries a ``when`` guard: the deploy runs on every host the supplied
inventory holds -- the Alpine host, both RedHat hosts and the Ubuntu one
-- because ``uv venv`` is the same command on all three families and the ``/tmp``
path it names is writable for every SSH user. Plan and log therefore show eight
lines per host where a managed Python 3.13 already existed (it is preserved) and
nine where the cleanup request is built, instead of a ``[skipped: when guard
...]`` one. Every host really runs all four create/remove cycles; the cleanup
runs only where the create may have downloaded the managed 3.13, so a
pre-existing managed interpreter is never deleted.

This example assumes uv is already provisioned on every host: run the standalone
``provision_uv.py --inventory inventory.json --present True`` first. The
existence probe's ``uv venv`` and the fact commands both need uv on the PATH.
This example does not provision uv itself.

Run it with::

    uv run python examples/modules/uv/uv_venv.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    PythonInfo,
    Pythons,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    uv,
    validate_inventory,
)

# The uv provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_uv`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_uv import inventory_parser

# The virtualenv directory to create and remove again -- a per-user ``/tmp`` path
# so the whole cycle is unprivileged. A module-level constant, so the request
# kwargs stay hashable and identical across the two phases.
VENV_PATH = "/tmp/reemote-uv-example-venv"

# Separate paths for the mutually exclusive ``allow_existing`` and
# ``clear_existing`` creates, each removed again in the same deploy so the
# shared host is left as found.
ALLOW_VENV_PATH = "/tmp/reemote-uv-example-venv-allow"
CLEAR_VENV_PATH = "/tmp/reemote-uv-example-venv-clear"

# The base interpreter to build the venv from, passed as ``uv venv --python``.
BASE_PYTHON = "3.13"

# Free-form arguments appended unquoted to the main create -- the global
# ``--no-cache`` flag exercises ``extra_args`` on the create command.
VENV_EXTRA_ARGS = "--no-cache"


def _has_managed_python(pythons: list[PythonInfo]) -> bool:
    """Whether *pythons* already carries a uv-managed ``BASE_PYTHON`` build."""
    parts = BASE_PYTHON.split(".")
    return any(
        entry["managed"] and entry["version"].split(".")[: len(parts)] == parts
        for entry in pythons
    )


def make_deploy(
    cleanup_hosts: frozenset[str],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Bind the pre-run cleanup eligibility to a deploy of the venv cycle.

    ``main`` gathers ``Pythons`` before the run and puts a host in
    *cleanup_hosts* only when it carried no uv-managed ``3.13.*`` interpreter at
    that point. The returned deploy branches on that frozen snapshot -- never on
    a live fact -- so the prepare and apply phases build the same request
    sequence.
    """

    def deploy(host: Host) -> Generator[OperationRequest]:
        """Create the venv -- twice, to show idempotence -- then remove it.

        The first request creates the venv where the existence probe finds
        none, with ``seed``, ``link_mode``, ``site_packages`` and ``extra_args``
        set; the second carries the same arguments and is a no-op in the apply
        phase once the first created it. The third removes the whole tree again
        (``present=False``) and the fourth is its no-op repeat, leaving the venv
        path as found so the shared-host sweep is not polluted. The next four
        exercise the mutually exclusive ``allow_existing`` and ``clear_existing``
        flags on their own paths -- create then remove each -- so every ``uv
        venv`` option is built at apply.

        Only a host in *cleanup_hosts* gets the ninth request, which removes the
        uv-managed Python 3.13 the create may have downloaded (``uv venv
        --python 3.13`` fetches one where the system lacks it). A host that
        already had a managed 3.13 before the run keeps it.

        The venvs sit in the user's own ``/tmp`` paths on every family, so no
        request needs elevation.
        """
        yield op(
            uv.venv,
            name="Create the venv",
            path=VENV_PATH,
            python=BASE_PYTHON,
            seed=True,
            link_mode="copy",
            site_packages=True,
            extra_args=VENV_EXTRA_ARGS,
        )
        yield op(
            uv.venv,
            name="Re-run create (no-op)",
            path=VENV_PATH,
            python=BASE_PYTHON,
            seed=True,
            link_mode="copy",
            site_packages=True,
            extra_args=VENV_EXTRA_ARGS,
        )
        yield op(
            uv.venv,
            name="Remove the venv again",
            path=VENV_PATH,
            present=False,
        )
        yield op(
            uv.venv,
            name="Re-run removal (no-op)",
            path=VENV_PATH,
            present=False,
        )
        yield op(
            uv.venv,
            name="Create the venv with allow_existing",
            path=ALLOW_VENV_PATH,
            python=BASE_PYTHON,
            allow_existing=True,
        )
        yield op(
            uv.venv,
            name="Remove the allow_existing venv again",
            path=ALLOW_VENV_PATH,
            present=False,
        )
        yield op(
            uv.venv,
            name="Create the venv with clear_existing",
            path=CLEAR_VENV_PATH,
            python=BASE_PYTHON,
            clear_existing=True,
        )
        yield op(
            uv.venv,
            name="Remove the clear_existing venv again",
            path=CLEAR_VENV_PATH,
            present=False,
        )
        if host.name in cleanup_hosts:
            yield op(
                uv.pythons,
                name="Remove the managed Python 3.13",
                versions=(BASE_PYTHON,),
                present=False,
            )

    return deploy


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Gather Pythons control-side first: the cleanup request is built only
        # for hosts that carried no managed 3.13 before the example began, and
        # the frozen host set keeps prepare and apply sequences identical.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        try:
            pythons = await gather_fact(hosts, Pythons)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        cleanup_hosts = frozenset(
            host.name
            for host in hosts
            if not _has_managed_python(pythons[host.name])
        )
        deploy = make_deploy(cleanup_hosts)

        # --dry: prepare phase only. The existence probe is read-only, so the
        # plan reflects each host's real pre-deployment state; no create or
        # removal command is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print it and exit
        # non-zero -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
