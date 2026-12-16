# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Persist and clear ``go env`` settings with ``go env -w`` / ``go env -u``.

This is a *usage* example, not part of the library. It shows how an application
drives reemote's two-phase execution model end to end over a **real SSH
transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) -- an inventory is just a list of dictionaries, each
   holding a host's name plus its SSH ``connection`` information (address,
   username and client key), which is exactly what JSON expresses -- and
   validate it up front with ``validate_inventory``, so a malformed file fails
   with an ``InventoryError`` naming the offending entry before any host is
   materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest`` objects,
   none of them guarded by a ``when`` predicate, so every host in the inventory
   runs the same six requests.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example uses
the *default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens
an asyncssh connection from its ``connection`` data, gathers facts and runs
commands for real, and ``run`` closes those connections when it finishes. The
inventory is read from the file named by ``--inventory``; edit it there to
target your machines.

``go.env`` persists or removes go's own configuration -- the ``go env`` file a
host keeps across shells, where ``GOPATH``, ``GOPROXY`` or ``GOFLAGS`` actually
live. Its one option, ``settings``, is a tuple of ``(key, value)`` pairs (the
mapping spelled as pairs because ``op()`` rejects an unhashable dict), and a
``None`` value means *unset this key*. The operation is idempotent per key
against the ``GoEnv`` fact: an unset fires only for a key the host currently
holds a non-empty value for, a set only for a key whose value drifts, so a
converged request yields no command at all.

The script covers the option set and both command batches, and it is
*self-restoring*: it first sets two keys (``GOPRIVATE`` and ``GONOPROXY``) and
re-asserts the same request (a guaranteed no-op in the apply phase through the
fresh per-step fact cache); then it sends a combined *rename* request -- unset
both keys and set ``GOFLAGS`` in the same request, which the operation emits as
the unset batch before the set batch -- and repeats it as a no-op; then it unsets
``GOFLAGS`` and re-runs the unset (its own no-op). A ``cleanup`` deploy in a
``finally`` unsets all three keys again if the main run fails partway, leaving
the go env file as found -- as long as those keys held no persistent values
beforehand, the caveat ``go env -u`` cannot undo. ``GOPRIVATE``/``GONOPROXY``
match only module paths that nothing else in the example sweep fetches, and
``GOFLAGS`` is removed again before the run ends, so the temporary values
disturb no other example.

No request flags ``sudo``: ``go env -w``/``-u`` edit the *connecting user's* go
env file, and elevating them would edit root's instead -- a file the
unprivileged ``GoEnv`` read never sees.

No request carries a ``when`` guard: the deploy runs on every host the supplied
inventory holds -- both Alpine hosts, both RedHat hosts and all three Ubuntu
hosts -- because ``go env -w``/``-u`` edit the *connecting user's* go env file
the same way on every distribution. Plan and log therefore show a line per host
instead of a ``[skipped: when guard ...]`` one. The ``go env`` shells themselves
are not self-guarding, so this example assumes go is already provisioned on
every host: run the standalone
``provision_go.py --inventory inventory.json --present True`` first. It does not
provision go itself -- it only imports the shared ``inventory_parser`` utility
from the helper -- and it leaves the supporting software installed.

Run it with::

    uv run python examples/modules/go/go_env.py --inventory inventory.json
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
    format_log,
    format_plan,
    go,
    op,
    run,
    validate_inventory,
)

# The go provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_go`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_go import inventory_parser

# The settings to persist, rename, then clear again -- module-level tuples of
# ``(key, value)`` pairs so the request kwargs stay hashable and identical in
# the prepare and apply phases. A ``None`` value is the operation's *unset*
# marker, not a missing value.
SETTINGS_SET = (
    ("GOPRIVATE", "internal.example.com"),
    ("GONOPROXY", "internal.example.com"),
)
SETTINGS_RENAME = (
    ("GOFLAGS", "-mod=mod"),
    ("GOPRIVATE", None),
    ("GONOPROXY", None),
)
SETTINGS_CLEAR = (("GOFLAGS", None),)
SETTINGS_CLEANUP = (
    ("GOPRIVATE", None),
    ("GONOPROXY", None),
    ("GOFLAGS", None),
)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Set two keys, rename them into one, then clear the last key.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError). The first
    request writes both keys the ``GoEnv`` listing does not carry yet; the
    second carries the same arguments and is a no-op in the apply phase once
    the first landed, because the fresh per-step fact cache re-reads the
    configuration against the updated state. The third unsets both keys and
    sets ``GOFLAGS`` in the same request -- exercising the unset-before-set
    batch order -- and the fourth repeats it as a no-op. The fifth unsets
    ``GOFLAGS`` and the sixth is its no-op repeat, leaving the go env file as
    found so the shared-host example sweep is not polluted.

    No request is elevated: both shells edit the connecting user's go env
    file, and ``sudo`` would touch root's instead.
    """
    yield op(
        go.env,
        name="Persist the demo GOPRIVATE and GONOPROXY",
        settings=SETTINGS_SET,
    )
    yield op(
        go.env,
        name="Re-assert the same settings (no-op)",
        settings=SETTINGS_SET,
    )
    yield op(
        go.env,
        name="Unset the pair and rename to GOFLAGS",
        settings=SETTINGS_RENAME,
    )
    yield op(
        go.env,
        name="Re-assert the rename (no-op)",
        settings=SETTINGS_RENAME,
    )
    yield op(
        go.env,
        name="Clear the demo GOFLAGS",
        settings=SETTINGS_CLEAR,
    )
    yield op(
        go.env,
        name="Re-run the unset (no-op)",
        settings=SETTINGS_CLEAR,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Unset every demo key again -- the self-restoring cleanup.

    Each key is fact-gated on the current ``GoEnv`` listing, so a cleanup after
    a successful deploy is an apply-phase no-op and one after a partial failure
    removes whatever was left behind.
    """
    yield op(
        go.env,
        name="Unset the example go env keys",
        settings=SETTINGS_CLEANUP,
    )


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

        # --dry: prepare phase only. Facts are still gathered over SSH (the
        # ``go env`` listing is read-only) so the plan reflects each host's real
        # pre-deployment state; no command that mutates a host is sent. No
        # request carries a ``when`` guard, so every inventory host is planned.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            # The first set writes the go env file; its no-op repeat, the
            # combined rename and its repeat, then the clear and its repeat.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Unset any demo key the deploy left behind -- a partial failure
            # must not pollute the shared hosts. A cleanup failure must not
            # replace the deploy's own error: print it and exit non-zero only
            # when the deploy itself succeeded.
            print("\n== Cleaning up the example go env keys ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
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
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command (a missing go
        # binary surfaces as CommandNotFoundError, a CommandError subclass --
        # only the *fact* read swallows it, never the ``go env -w``/``-u``
        # shells). Print that message -- no traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
