# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gate a deploy on the Quadlet generator dry-running cleanly.

``quadlet.validate`` runs the located generator against a throwaway output
directory and, with ``strict=True``, fails the command on any diagnostic so broken
Quadlet syntax aborts the deploy before a ``daemon-reload`` reaches systemd. With
``strict=False`` the same diagnostics are printed but the command succeeds. It
reads no state and never reports a change -- it is a check, not a mutation -- and
raises ``OperationError`` when no generator is installed. The deploy exercises
both branches, ``strict=True`` followed by ``strict=False``; it changes nothing so
it needs no cleanup pass.

**Host prerequisite.** The supporting software is installed separately: run
``provision_quadlet.py --inventory inventory.json --present True`` first. This
example assumes Podman (which carries the Quadlet generator) is already present,
does not provision it, and only imports utility functions from that script.

**Per-host capability.** Installing Podman is not the same as having Quadlet: the
generator was only vendored into Podman at 4.4, and Ubuntu 22.04 pools 3.4.4, so
that host installs cleanly and still refuses the lint. ``gather_generator_paths``
reads the generator back before the deploy and the requests are gated on that
mapping as well as on the family -- the old release is planned as skipped rather
than deciding the row for the releases that can be linted. The gate is resolved
before the deploy runs, so the generator stays branch-free.

The gate exists to protect a ``daemon-reload``, and Quadlet is a systemd
generator, so the request also carries ``when`` for the families that boot
systemd: on the ``Alpine`` hosts, which boot OpenRC, there is no generator to
dry-run and no daemon to reload, so they are planned as skipped instead of
raising.

The request carries the family's escalator (``sudo`` on Ubuntu and RedHat): the
dry-run also walks the ``/run/containers/systemd`` runtime root, whose parent is
root-only on the RedHat family, so an unprivileged ``strict`` gate fails a tree
that is actually clean -- it reads the traversal denials as Quadlet diagnostics
(issue #117). ``OperationError`` (raised when no generator is installed) is
caught by the outer handler and aborts the run with a single ``ERROR:`` line on
stderr and exit status 1 rather than a traceback; in practice ``can_lint``
already plans such hosts as skipped.

``--check`` stops after printing the dry plan and makes no host changes.

Run it with::

    uv run python examples/modules/quadlet/quadlet_validate.py --inventory inventory.json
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
    OperationError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    op,
    quadlet,
    run,
    validate_inventory,
)

# The Quadlet provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_quadlet`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_quadlet import (
    gather_generator_paths,
    inventory_parser,
    is_systemd_entry,
    privilege_kwargs,
)


def is_systemd_host(host: Host) -> bool:
    """Keep the example on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``), never a mutable fact, so
    the prepare and apply phases reach the same eligibility decision. The
    ``Alpine`` family boots OpenRC, which runs no Quadlet generator.
    """
    return host.family in {"Ubuntu", "RedHat"}


def make_deploy(
    generators: dict[str, str],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Build the lint deploy for the hosts that actually have a Quadlet generator.

    ``generators`` is what :func:`gather_generator_paths` located, so the
    capability is settled before the deploy runs: the predicate below answers from
    that mapping and the static family, never from a mutable fact, which keeps the
    prepare and apply phases on the same eligibility decision.
    """

    def can_lint(host: Host) -> bool:
        """Keep the gate on systemd hosts whose podman ships the generator."""
        return is_systemd_host(host) and host.name in generators

    def deploy(host: Host) -> Generator[OperationRequest]:
        """Lint the rootful Quadlet tree strictly, then non-strictly."""
        privilege = privilege_kwargs(host.family)
        yield op(
            quadlet.validate,
            name="Lint the quadlet source tree (strict)",
            path="/etc/containers/systemd",
            strict=True,
            when=can_lint,
            **privilege,
        )
        yield op(
            quadlet.validate,
            name="Lint the quadlet source tree (non-strict)",
            path="/etc/containers/systemd",
            strict=False,
            when=can_lint,
            **privilege,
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

        entries = [entry for entry in inventory if is_systemd_entry(entry)]
        skipped = [
            entry["host"] for entry in inventory if not is_systemd_entry(entry)
        ]
        if skipped:
            print(
                "\n== Skipped (when guard is_systemd_host): "
                + ", ".join(skipped)
                + " =="
            )
        paths = await gather_generator_paths(entries)
        generators = {name: path for name, path in paths.items() if path}
        missing = sorted(name for name in paths if not paths[name])
        if missing:
            print(
                "\n== Skipped (the distribution's podman carries no Quadlet "
                "generator): " + ", ".join(missing) + " =="
            )

        plans, _, _hosts = await run(inventory, make_deploy(generators), dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        if args.check:
            return
        _, report, _ = await run(inventory, make_deploy(generators))
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError, OperationError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
