# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``quadlet.QuadletLint`` fact over SSH.

This is a *usage* example, not part of the library. It runs the Quadlet generator
in a throwaway output directory on each systemd-family host and collects the
diagnostics it writes to stderr as a list of ``QuadletLintEntry`` records (each
``{message}``) -- an unknown option, a bad section, a malformed value. An empty
list means the sources generated cleanly, and a non-empty list is what
``quadlet.validate(strict=True)`` would fail the deploy on.

The read is flagged ``sudo=True``. The generator scans every standard Quadlet
source root, including the ``/run/containers/systemd`` runtime directory, and on
the RedHat family its parent ``/run/containers`` is root-only, so an
unprivileged dry-run exits non-zero and prints
``open /run/containers/systemd: permission denied`` lines no consumer can tell
apart from a real diagnostic (issue #117).

The inventory is read from ``inventory.json`` in the current working directory;
connections are closed with ``aclose`` once gathered.

The probe runs systemd's Quadlet generator, so the gather is scoped to the
families that boot it: ``gather_fact`` takes no ``when`` guard, so the OpenRC
``Alpine`` hosts -- which carry no generator to complain -- are filtered out
through ``is_systemd_host`` and reported as skipped rather than answered with an
empty list.

**Host prerequisite.** systemd runs the generator, but the ``podman`` package is what
installs it, and a demo host is not handed over with Podman -- without it an empty
list means "no generator", not "generated cleanly". The script awaits
``provision_generator`` from the sibling ``provision_quadlet.py`` before gathering, so
every host it reads has the binary the fact dry-runs. The install is idempotent and
scoped to the same two families as the guard.

Run it with::

    uv run python examples/modules/quadlet/quadlet_quadlet_lint.py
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
from provision_quadlet import provision_generator


def is_systemd_host(host: Host) -> bool:
    """Keep the gather on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``); the ``Alpine`` family
    boots OpenRC, which never invokes the generator being dry-run here.
    """
    return host.family in {"Ubuntu", "RedHat"}


async def main() -> None:
    all_hosts: list[Host] = []
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Podman installs the generator this fact dry-runs, so provision it first:
        # without it an empty list is ambiguous (see provision_quadlet.py).
        print("== Provisioning the podman Quadlet generator (provision_quadlet.py) ==")
        await provision_generator(inventory)

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_systemd_host(host)]
        skipped = [host.name for host in all_hosts if not is_systemd_host(host)]
        if skipped:
            print("\n== Skipped (when guard is_systemd_host): " + ", ".join(skipped) + " ==")

        # Elevated: the generator's scan of the root-only /run/containers runtime
        # root reads as permission-denied diagnostics for a login user (issue #117).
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
