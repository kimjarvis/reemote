# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``quadlet.QuadletLint`` fact over SSH.

This is a *usage* example, not part of the library. It runs the Quadlet generator
in a throwaway output directory on each systemd-family host and collects the
diagnostics it writes to stderr as a list of ``QuadletLintEntry`` records (each
``{message}``) -- an unknown option, a bad section, a malformed value. An empty
list means the sources generated cleanly, and a non-empty list is what
``quadlet.validate(strict=True)`` would fail the deploy on.

The read is flagged with the family's escalator (``sudo`` on Ubuntu and RedHat).
The generator scans every standard Quadlet source root, including the
``/run/containers/systemd`` runtime directory, and on the RedHat family its parent
``/run/containers`` is root-only, so an unprivileged dry-run exits non-zero and
prints ``open /run/containers/systemd: permission denied`` lines no consumer can
tell apart from a real diagnostic (issue #117).

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); connections are closed with ``aclose`` once gathered.

**Host prerequisite.** The supporting software is installed separately: run
``provision_quadlet.py --inventory inventory.json --present True`` first. This
script assumes Podman (which carries the Quadlet generator) is already present,
does not provision it, and only imports utility functions from that script.

**Per-host capability.** Installing Podman is not the same as having Quadlet:
the generator was only vendored into Podman at 4.4, and Ubuntu 22.04 pools
3.4.4, so that host installs cleanly and has no generator to dry-run (the fact
itself would answer ``[]``, indistinguishable from a clean tree).
``gather_generator_paths`` reads the generator back before gathering, and the
host list is filtered to systemd hosts that actually carry a generator, so the
old release is reported as skipped instead of producing a vacuous empty lint.

The probe runs systemd's Quadlet generator, so the gather is also scoped to the
families that boot it: ``gather_fact`` takes no ``when`` guard, so the OpenRC
``Alpine`` hosts are filtered out through ``is_systemd_host`` and reported as
skipped.

Run it with::

    uv run python examples/modules/quadlet/quadlet_quadlet_lint.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    QuadletLint,
    gather_fact,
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
)


def is_systemd_host(host: Host) -> bool:
    """Keep the gather on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``); the ``Alpine`` family
    boots OpenRC, which never invokes the generator being dry-run here.
    """
    return host.family in {"Ubuntu", "RedHat"}


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    all_hosts: list[Host] = []
    hosts: list[Host] = []
    lint: dict[str, object] = {}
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

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [
            host
            for host in all_hosts
            if is_systemd_host(host) and host.name in generators
        ]

        # Elevated: the generator's scan of the root-only /run/containers runtime
        # root reads as permission-denied diagnostics for a login user (issue #117).
        # Both supported families (Ubuntu and RedHat) escalate with sudo.
        lint = await gather_fact(hosts, QuadletLint, sudo=True)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in all_hosts))

    for host in hosts:
        print(f"== {host.name}: quadlet.QuadletLint ==")
        print(json.dumps(lint[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
