# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: persist a swap entry in /etc/fstab with server.fstab.

This is a *usage* example, not part of the library. It shows reemote's
``server.fstab`` operation, the Ansible ``mount`` module's fstab half: the
deploy ensures the entry keyed by ``/swapfile`` reads exactly
``/swapfile none swap sw 0 0`` -- geerlingguy.swap's central declaration,
Ansible's ``name: none`` swap form -- appending it to ``/etc/fstab`` when
the file has no such entry and rewriting it in place when a column
drifts. It corrects the old docs claim that fstab persistence was a
``files.edit`` recipe: a transfer never elevates, so the root-owned
``/etc/fstab`` was never writable that way.

The operation is idempotent and reads two facts. The parsed ``Fstab``
fact maps each mount point to its entry -- device-keyed for a ``none``
(swap) line, the Ansible identification rule -- and when the entry
already matches every requested column the request is a no-op with the
house reasons ("entry already present in", "already absent from"); an
equivalent line in another spacing (tabs) reads as no change, not a
duplicate. When a change is due, the ``AuthorizedKeysFile`` raw-content
fact supplies the file's current text and a pure controller-side
transform rewrites just the matching line (appending when absent,
dropping it on removal), preserving every other line, comment and blank
line verbatim; unrequested columns merge from the current entry, like
Ansible rewriting only the differing fields.

The write is a spool-and-install pair: the transformed text rides an
unprivileged scp to a ``/tmp`` spool whose name is derived from the
managed path, then an ``sh -c 'mkdir -p ... && cp ... && chmod 0644 ... && rm -rf ...'``
install overlays the fstab file and removes the spool directory. The scp
half stays unprivileged even under an elevated request -- transfers never
elevate -- so the log shows two privilege levels in one request: a
``$ scp <fstab file> -> ...`` line followed by a ``$ sudo sh -c '...'``
line (``$ doas -n sh -c '...'`` on the Alpine host). ``/etc/fstab`` is
root-owned, so both requests here are elevated with the family's own tool.

``options`` is a tuple (a comma-separated string works too): every
``op()`` argument must stay hashable for ``compose(dedupe=True)``, so a
list would be rejected with ``UnhashableArgumentError``. This is the
persistent half only: activating the swap file (``swapon``) is issue #47,
and the live table stays ``server.mount``'s. The entry itself is inert
while the file is missing, so running this on a host without a
``/swapfile`` just manages the line.

Unlike the pytest suite -- which injects the test framework's
``SimulatedHost`` via ``run``'s ``host_factory`` and never touches the
network -- this example uses the *default* factory (``Host.from_inventory``):
each plain ``Host`` lazily opens an asyncssh connection, reads the real
``/etc/fstab`` for the fact comparison and the content transform, and
runs the spool-and-install pair only where the entry differs.

Every failure mode of the run -- an unreachable host, a rejected
elevation, a ``ValueError`` for a missing required column, or a command
that exits non-zero -- reaches ``main`` as a typed error whose message
already names the host (or the argument), so ``main`` catches them and
prints one line each instead of a traceback.

The run is self-restoring: ``main`` snapshots the ``Fstab`` mapping before
applying and a cleanup deploy in a ``finally`` removes the entry it added --
or writes back the earlier columns when the swap device was already listed --
so even a failed run leaves ``/etc/fstab`` as it found it. ``--check`` (``-c``)
stops after the read-only dry plan and skips the cleanup because nothing is
applied.

No request carries a ``when`` guard: the state this operation manages exists
on every Linux distribution, so the deploy runs on the ``"Alpine"``,
``"Ubuntu"`` and ``"RedHat"`` hosts alike and no step renders as
``[skipped: when guard ...]`` in its lockstep slot. What does differ by family
is the escalator: ``is_alpine`` reads the static ``host.family`` and each
request passes ``sudo=not doas, doas=doas``, because the Alpine demo host
ships no ``sudo`` binary at all and its elevated commands have to ride the
driver's passwordless ``doas -n``.

The inventory is read from the file named by ``--inventory`` (e.g. ``inventory.json``);
edit that file to target your machines.

Run it with::

    uv run python examples/modules/server/server_fstab.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Fstab,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    server,
    validate_inventory,
)

# The server provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_server`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_server import inventory_parser

# No
# ``privilege`` entry is needed: the elevated install assumes passwordless
# sudo for the login user; a password would come from ``privilege`` in the
# inventory, never the op.
# The entry to ensure, exactly geerlingguy.swap's fstab declaration
# (Ansible mount: name none, src, fstype swap, opts sw, state present).
# options is a tuple, because ``op()`` arguments must stay hashable.
SWAP_DEVICE = "/swapfile"
SWAP_KWARGS = {
    "device": SWAP_DEVICE,
    "mountpoint": "none",
    "fs_type": "swap",
    "options": ("sw",),
    "dump": 0,
    "passno": 0,
}


def is_alpine(host: Host) -> bool:
    """Whether the host escalates with ``doas`` rather than ``sudo``.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- but the escalator
    choice: the Alpine demo host ships no ``sudo`` binary at all, so its
    elevated commands need the driver's passwordless ``doas -n``, while the
    Ubuntu and RedHat hosts elevate through ``sudo``.
    """
    return host.family == "Alpine"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the swap entry in /etc/fstab, elevated.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases; whether the entry already matches is decided inside the
    operation against the freshly gathered facts, per phase.
    """
    doas = is_alpine(host)
    # First request: append or rewrite the entry keyed by SWAP_DEVICE (the
    # ``none`` mountpoint means the device keys it, Ansible's name: none
    # rule). /etc/fstab is root-owned, so the request is elevated with the
    # family's own tool -- the scp spool half
    # stays unprivileged regardless, only the install shell elevates.
    yield op(
        server.fstab,
        name="Persist the swap file in /etc/fstab",
        sudo=not doas,
        doas=doas,
        **SWAP_KWARGS,
    )
    # Second, identical request demonstrates the per-phase fact cache: in the
    # *plan* both requests read the same pre-deployment state, so both show a
    # change; in the *apply* each step re-reads the facts, so this step sees
    # the entry the first step wrote and yields nothing -- a no-op.
    yield op(
        server.fstab,
        name="Ensure the same entry again (idempotence check)",
        sudo=not doas,
        doas=doas,
        **SWAP_KWARGS,
    )


async def _read_fstab(
    inventory: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """One unprivileged ``Fstab`` snapshot over every inventory host.

    The mapping records what each host's ``/etc/fstab`` held before the run, so
    the cleanup deploy can remove only the line this example added, or restore
    the columns an existing entry carried. Every connection opened here is
    closed again, whatever the gather raises.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        return await gather_fact(hosts, Fstab)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def build_cleanup(
    snapshot: dict[str, dict[str, Any]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Cleanup factory: remove the added swap entry or restore the earlier one.

    *snapshot* maps each host name to its pre-run ``Fstab`` entries. The
    returned deploy removes the entry this example added when ``SWAP_DEVICE``
    was absent, or writes back the earlier columns when its row differed from
    ``SWAP_KWARGS``. Both phases look the host up in the frozen mapping, so the
    sequence is deterministic, and a run that already restored the file is a
    no-op.
    """

    def cleanup_fstab(host: Host) -> Generator[OperationRequest]:
        doas = is_alpine(host)
        prior = snapshot.get(host.name, {}).get(SWAP_DEVICE)
        if prior is None:
            yield op(
                server.fstab,
                name="Remove the example /etc/fstab entry",
                device=SWAP_DEVICE,
                present=False,
                sudo=not doas,
                doas=doas,
            )
        elif (
            prior["mountpoint"] != SWAP_KWARGS["mountpoint"]
            or prior["fs_type"] != SWAP_KWARGS["fs_type"]
            or prior["options"] != SWAP_KWARGS["options"]
            or prior["dump"] != SWAP_KWARGS["dump"]
            or prior["passno"] != SWAP_KWARGS["passno"]
        ):
            yield op(
                server.fstab,
                name="Restore the earlier /etc/fstab entry",
                device=SWAP_DEVICE,
                mountpoint=prior["mountpoint"],
                fs_type=prior["fs_type"],
                options=tuple(prior["options"]),
                dump=prior["dump"] if prior["dump"] is not None else 0,
                passno=prior["passno"] if prior["passno"] is not None else 0,
                sudo=not doas,
                doas=doas,
            )

    return cleanup_fstab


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

        snapshot = await _read_fstab(inventory)
        cleanup = build_cleanup(snapshot)

        # --dry: prepare phase only. The fstab file is still gathered over
        # SSH (read-only cat) so the plan reflects each host's real
        # pre-deployment state; nothing is spooled and nothing is installed.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts. Each step
            # re-reads the facts, so a second run of this script plans no change
            # anywhere.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Restore /etc/fstab whatever happened above -- the shared hosts
            # must come back as the sweep found them. A cleanup failure must
            # not replace the deploy's own error: print it and exit non-zero
            # only when the deploy itself succeeded.
            print("\n== Cleaning up the example /etc/fstab entry ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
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
    except ValueError as exc:
        # Parameter validation: a missing device/mountpoint/fs_type column
        # for the requested state. Raised in the prepare phase before
        # anything is sent.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except PrivilegeError as exc:
        # The host was reached but rejected the elevation the install
        # needs. One line naming the host; the detail stays on __cause__.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except CommandError as exc:
        # The install command exited non-zero. The typed message already
        # names the host, the credential-free command and its stderr, so print
        # just that.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
