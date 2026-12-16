# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ``dry=True`` on the wave path -- an honest one-wave preview.

This is a *usage* example, not part of the library. A ``run_waves(dry=True)``
preview is one wave deep by construction: no barrier ever runs, because a
barrier's outcome may depend on requests that were planned but never applied
(§6.3 / §16.6). The first parked barrier is recorded ``unknown until run``
and the loop stops there. That is the honest answer -- the deploy below
*reads* the package fact after installing jq, and no preview can know what a
mutating step it refused to apply would have made the fact say.

The stream, run over SSH against the inventory hosts:

1. install ``jq`` with the family's own manager (``apt``/``dnf``/``apk`` and
   that family's escalation tool -- a stock Alpine image ships no ``sudo``,
   only passwordless ``doas``);
2. ``yield fact(PACKAGE_FACTS[host.family], ...)`` -- the barrier: the
   package-presence fact of whichever manager the host owns (apk's entries
   carry a scalar ``version``, the others a ``versions`` list, but all name
   the package under ``entry["name"]``);
3. only when the host reports jq present, write a note file recording that
   the dry preview could not have promised it.

The script runs the preview first -- which *does* gather facts over SSH and
print plan lines, but never mutates -- then the real run, and prints both
trees so the difference is the lesson: the preview's install is a plan line,
its barrier reads ``unknown until run``, and nothing after the barrier exists
at all; the real run carries the barrier's answer and the gated write.
``--check`` stops after the preview.

The example undoes itself: a cleanup deploy in a ``finally`` removes the
note and uninstalls jq again, on every family; ``--check`` runs neither the
real deploy nor that cleanup, so it changes nothing.

Run it with::

    uv run python examples/core/waves/dry_one_wave.py --inventory inventory.json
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
from reemote.stages import StageItem, fact

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_waves`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_waves import inventory_parser

# The package manager, the escalation tool and the package-presence fact per
# OS family, selected from the host's static ``family``: a host is never
# addressed by a manager it does not have, and a stock Alpine image ships no
# ``sudo`` at all -- only a passwordless ``doas``.
PACKAGE_MODULES = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}
PACKAGE_FACTS = {
    "Ubuntu": apt.AptPackages,
    "RedHat": dnf.DnfPackages,
    "Alpine": apk.ApkInstalledPackages,
}

NOTE = "/etc/deployed-dry-note"
CONTENT = "written only after the dry preview refused to guess\n"
JQ_PACKAGES = ("jq",)


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def deploy(host: Host) -> Generator[StageItem]:
    """Install jq, read the fact back, then write the note only if present.

    The gated write is the point of the preview limit: a dry run cannot know
    whether the install it refused to apply will make the fact report jq, so
    everything after the barrier is simply unknown to it.
    """
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install jq",
        packages=JQ_PACKAGES,
        **privilege_kwargs(host.family),
    )

    # The barrier: park until every host is here, run the family's
    # package-presence fact on the real host, resume with the result.
    present = yield fact(PACKAGE_FACTS[host.family], name="Is jq installed?")
    installed = any(entry["name"] == "jq" for entry in present)
    print(f"{host.name}: fact says jq installed={installed}")

    if installed:
        yield op(
            files.install,
            name="Write the post-run note",
            dest=NOTE,
            content=CONTENT,
            mode="0644",
            **privilege_kwargs(host.family),
        )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Undo the example: remove the note, uninstall jq."""
    yield op(
        files.file,
        name="Remove the post-run note",
        path=NOTE,
        present=False,
        **privilege_kwargs(host.family),
    )
    yield op(
        PACKAGE_MODULES[host.family],
        name="Uninstall jq",
        packages=JQ_PACKAGES,
        present=False,
        **privilege_kwargs(host.family),
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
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
        # The preview: real SSH, real fact reads in the *plan*, no mutation.
        # One wave deep -- the barrier stops it, marked unknown.
        dry, _hosts = await run_waves(inventory, deploy, dry=True)
        dry_tree = dry.tree()
        print("\n== Dry preview (one wave deep, no barrier runs) ==")
        print(dry_tree)
        assert "unknown until run" in dry_tree, dry_tree

        if args.check:
            return

        # The real run: the install applies, the barrier returns the fact's
        # answer, and the gated write lands.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Real run ==")
        print(report.tree())
        written = [
            entry.host
            for entry in report.merged().log
            if entry.name == "Write the post-run note" and entry.changed
        ]
        assert {entry["host"] for entry in inventory} == set(written), written
        print("the note the preview could not promise is now on every host")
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
        # failure after a successful run still exits non-zero. Check mode
        # applied nothing and must not touch a host either, so its cleanup
        # is skipped.
        if not args.check:
            print("\n== Cleaning up: remove the note, uninstall jq ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
