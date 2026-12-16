# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: one role factory, two instances — ``scoped`` labels, nothing collapses.

``scoped("eu", role)`` stamps ``("eu",)`` onto the ``scope`` of every item
the child yields, so the report tree shows one labelled block per *call site*
— while the request's ``name`` stays untouched, because ``changed_hosts``
matches names and rule 5 forbids rewriting them for scoping. This file runs
the same factory twice, ``scoped("eu", ...)`` and ``scoped("us", ...)`` in one
body, over SSH against the inventory hosts.

The traps it makes visible are the §13 limits, as output rather than prose:

- **No instance identity.** Two invocations of one factory are two report
  paths, not one role instance — nothing in the engine knows they are "the
  same role", and ``scope`` is manual and never collapses (§7.2).
- **No de-duplication.** The second instance re-issues byte-identical
  requests. On the first pass over real hosts each ``us`` request resolves to
  *no change* — the ``eu`` instance just installed jq and wrote the marker, so
  the idempotent operations find their work already done — but the commands
  still round-trip: a shared prerequisite must be hoisted to the composition
  site, not trusted to merge.

The role installs ``jq`` and writes a marker file with the family's own
manager and escalation tool (``apt``/``dnf`` + ``sudo``, ``apk`` +
passwordless ``doas``). A second ``run_waves`` pass over the same real hosts
replays the double-scoped stream against converged state: the same requests
are issued twice again, and now *neither* instance changes anything.

The example undoes itself: a cleanup deploy in a ``finally`` removes the
marker and uninstalls jq again, on every family.

Run it with::

    uv run python examples/core/waves/scope_two_instances.py --inventory inventory.json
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
    files,
    op,
    run,
    run_waves,
    validate_inventory,
)
from reemote.stages import StageItem, scoped

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_waves`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_waves import inventory_parser

# The package manager and the escalation tool per OS family, selected from
# the host's static ``family``: a host is never addressed by a manager it
# does not have, and a stock Alpine image ships no ``sudo`` at all -- only a
# passwordless ``doas``.
PACKAGE_MODULES = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

MARKER = "/etc/deployed-scoped-marker"
TEXT = "managed by two scoped role instances\n"
PACKAGES = ("jq",)


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def base_role(host: Host) -> Generator[StageItem]:
    """The role: one package stage, one file stage, no barriers.

    Deliberately instance-blind — it never learns whether it is running as
    ``eu`` or ``us``. Identity, if any is wanted, lives at the composition
    site in the ``scoped`` label.
    """
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install base packages",
        packages=PACKAGES,
        **privilege_kwargs(host.family),
    )
    yield op(
        files.install,
        name="Write marker",
        dest=MARKER,
        content=TEXT,
        mode="0644",
        **privilege_kwargs(host.family),
    )


def deploy(host: Host) -> Generator[StageItem]:
    """Run one factory twice, labelled as two instances.

    ``scoped`` forwards ``send()`` values inward and the child's ``return``
    value outward, so barriers would survive the wrap; here the children are
    request-only and the point is the *report*: each block is contiguous and
    in wave order, without the wave counter being sorted globally (§7.2).
    """
    yield from scoped("eu", base_role)(host)
    yield from scoped("us", base_role)(host)


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Undo the example: remove the marker, uninstall jq."""
    yield op(
        files.file,
        name="Remove marker",
        path=MARKER,
        present=False,
        **privilege_kwargs(host.family),
    )
    yield op(
        PACKAGE_MODULES[host.family],
        name="Uninstall jq",
        packages=PACKAGES,
        present=False,
        **privilege_kwargs(host.family),
    )


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))
    if not inventory:
        print("\nEmpty inventory; nothing to do.")
        return

    ok = False
    try:
        report, _hosts = await run_waves(inventory, deploy)
        assert report is not None
        print("== Wave tree: two scope groups per host, identical requests ==")
        print(report.tree())

        # The no-collapse proof, on records not rendering: every request name
        # appears twice in the log, once per scope path — the duplicate was
        # executed, never merged away.
        entries = report.merged().log
        eu = [e.name for e in entries if "eu" in e.scope]
        us = [e.name for e in entries if "us" in e.scope]
        # The merged log is host-major -- one entry per host per request -- so
        # the proof is over the whole roster: both scope groups issued the
        # byte-identical name sequence, twice per host, nothing merged away.
        assert eu == us, (eu, us)
        assert len(eu) == 2 * len(inventory), eu
        assert set(eu) == {"Install base packages", "Write marker"}, eu
        print(
            f"\nrequests per instance: {len(eu) // len(inventory)} per host across"
            f" {len(inventory)} hosts (issued twice — no dedupe across instances)"
        )

        # The idempotence half, on real state: ``eu`` ran first and changed
        # everything it touches; the byte-identical ``us`` requests then found
        # the work already done and changed nothing.
        eu_changed = sorted(e.name for e in entries if "eu" in e.scope and e.changed)
        us_changed = sorted(e.name for e in entries if "us" in e.scope and e.changed)
        assert len(eu_changed) == 2 * len(inventory), eu_changed
        assert set(eu_changed) == {"Install base packages", "Write marker"}, eu_changed
        assert not us_changed, us_changed
        print("eu changed both on every host; us re-issued both and changed nothing")

        # Replaying the double-scoped stream against the converged hosts
        # issues the same four requests per host again — and no instance
        # changes anything.
        again, _hosts = await run_waves(inventory, deploy)
        assert again is not None
        changed = [e for e in again.merged().log if e.changed]
        print(f"changed entries on replay: {len(changed)} (duplicate, but each a no-op)")
        assert not changed, changed
        ok = True
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed
        # error naming the host and the failing command. Print it -- no
        # traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Undo whatever landed, on every host, whatever happened above. A
        # cleanup failure must not replace the run's own error; a cleanup
        # failure after a successful run still exits non-zero.
        print("\n== Cleaning up: remove the marker, uninstall jq ==")
        try:
            await run(inventory, cleanup)
        except Exception as exc:
            print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
            if ok:
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
