# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: role outputs relayed across a ``scoped`` barrier.

This is a *usage* example, not part of the library. A ``scoped`` barrier
groups one role's requests under a label and, when the role's generator
``return``s a value, hands that value to the *caller* -- the wave loop sends
it back through ``gen.send``, so the composing deploy can use a child role's
result as input for its own later requests. That is the relay: the child
reads a fact and returns a frozen dataclass; the parent installs what the
child discovered.

The stream, run over SSH against the inventory hosts:

1. the ``child`` role reads ``LinuxDistribution`` (a ``fact`` barrier inside
   the scope) and returns ``ChildOutputs(family, extra_packages=("jq",))`` --
   the *fact's* family answer, which is ``"Debian"`` on the inventory's
   ``Ubuntu`` entries, not ``"Ubuntu"``;
2. the parent receives those outputs across the scope boundary, installs the
   child's extra packages with the host family's own manager and escalation
   tool (``apt``/``dnf`` + ``sudo``, ``apk`` + passwordless ``doas``), and
   writes a marker file named after the relayed family --
   ``/etc/deployed-relay-debian`` on an Ubuntu host -- so the relayed value
   is visible on the real filesystem.

The relay is load-bearing, not decorative: the parent cannot know ``out``
before the child's barrier resolves, and ``run_waves``'s one-request-per-step
ordering is what carries the return value through.

The example undoes itself: a cleanup deploy in a ``finally`` removes the
relay markers (all three, whichever the host wrote) and uninstalls jq again.

Run it with::

    uv run python examples/core/waves/role_outputs_relay.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from dataclasses import dataclass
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
from reemote.modules.server import LinuxDistribution
from reemote.stages import StageItem, fact, scoped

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

# Every marker path the relay can write, one per fact family, so the cleanup
# can sweep them without re-deriving the fact it was named after.
RELAY_MARKERS = (
    "/etc/deployed-relay-debian",
    "/etc/deployed-relay-redhat",
    "/etc/deployed-relay-alpine",
)


@dataclass(frozen=True)
class ChildOutputs:
    """What the child role returns across the scope boundary.

    A frozen dataclass with tuple fields, so the value is hashable and
    immutable once relayed -- the same discipline an ``op(...)`` argument
    follows.
    """

    family: str
    extra_packages: tuple[str, ...]


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def child(host: Host) -> Generator[StageItem]:
    """The child role: read the distribution, return what it discovered.

    The ``return`` is the relay: ``scoped`` hands it back to the caller when
    the scope's wave resolves. Every path through the role returns outputs,
    so the parent can rely on the value after the barrier.
    """
    distro = yield fact(LinuxDistribution, name="Which distribution")
    return ChildOutputs(family=distro["family"], extra_packages=("jq",))


def parent(host: Host) -> Generator[StageItem]:
    """The composing role: relay the child's outputs into its own requests.

    ``out`` does not exist until the child's barrier has resolved, so the
    install below is downstream of a real host answer -- on an Ubuntu
    inventory entry the relayed family is ``"Debian"``, and the marker file
    is named after *that*.
    """
    out: ChildOutputs = yield from scoped("child", child)(host)
    print(f"{host.name}: child relayed family={out.family} packages={out.extra_packages}")

    yield op(
        PACKAGE_MODULES[host.family],
        name="Install the relayed packages",
        packages=out.extra_packages,
        **privilege_kwargs(host.family),
    )
    yield op(
        files.install,
        name="Record the relayed family",
        dest=f"/etc/deployed-relay-{out.family.lower()}",
        content=f"{host.name}: relayed from the child scope: {out.family}\n",
        mode="0644",
        **privilege_kwargs(host.family),
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Undo the example: remove every relay marker, uninstall jq."""
    for path in RELAY_MARKERS:
        yield op(
            files.file,
            name="Remove the relay marker",
            path=path,
            present=False,
            **privilege_kwargs(host.family),
        )
    yield op(
        PACKAGE_MODULES[host.family],
        name="Uninstall jq",
        packages=("jq",),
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
        report, _hosts = await run_waves(inventory, parent)
        print("\n== Wave tree: child scope returns, parent consumes ==")
        print(report.tree())

        # Every host recorded *a* relay marker -- the file name says which
        # family the fact reported, Debian on the Ubuntu entries.
        recorded = [
            entry.host
            for entry in report.merged().log
            if entry.name == "Record the relayed family" and entry.changed
        ]
        assert {entry["host"] for entry in inventory} == set(recorded), recorded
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
        print("\n== Cleaning up: remove the relay markers, uninstall jq ==")
        try:
            await run(inventory, cleanup)
        except Exception as exc:
            print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
            if ok:
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
