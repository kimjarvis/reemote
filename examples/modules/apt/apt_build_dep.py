# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install a source package's build dependencies over a real SSH transport.

``apt.build_dep`` first simulates ``apt-get build-dep`` and runs the real
command only when apt proposes changes. Build-dependency resolution reads
source-package metadata, so the target needs a ``deb-src`` repository --
without one apt fails with ``E: You must put some 'deb-src' URIs in your
sources.list``, and reemote does not add source repositories automatically.
The example therefore installs its own prerequisite: the first request is
``apt.sources_file``, writing ``/etc/apt/sources.list.d/ubuntu-src.sources``
with ``types=("deb-src",)`` for the archive suite ``hello`` is built from.
Only the source type is declared, because the release's own
``ubuntu.sources`` already configures the binary index; ``signed_by`` points
at the archive keyring the host already trusts, and ``update_cache=True``
makes the operation append the ``apt-get update`` that fetches the source
indexes the build-dep step then reads. The example yields that request twice,
the same convergence proof the build-dep gets: in the apply phase the write
from the first request is visible to the repeat through the fresh per-step
fact cache, so it plans nothing -- not even the refresh, which an
``apt.sources_file`` appends only on a real change. The gate itself is
``AptSources`` matching a repository wherever it is configured, so a host that
already carries that exact ``deb-src`` entry is a no-op too. The final request
then removes the file again (with another refresh), the self-restoring shape
``apt_sources_file.py`` uses, so the shared demo host keeps exactly the apt
sources it was swept with.

The deploy yields the build-dep request twice. The prepare phase plans both as
changes, while the apply phase installs on the first and reports the second as
a no-op through the fresh per-step fact cache. The optional
``update_cache=True`` refreshes package indexes before resolving build
dependencies; it is left unset on those two requests so the repeat is a
complete no-op -- the refresh the prerequisite needs already happened in the
step before them.

Because the prepare phase sends nothing, its fact reads still describe the
host as it was before the run: there the two build-dependency lines report
``changed: build-dependency simulation failed, will run anyway``, the
operation's fallback when the dry run cannot produce package counts, while the
apply phase -- after the source index has been written and fetched -- reports
real counts on the first request and the no-op on the second. A host that has
run the example before still has the packages installed (the script removes
only the source file it added, never the dependencies -- installing them is
irreversible and left behind), so there both
apply-phase build-dependency lines read
``no change: build dependencies already present``.

The example reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``) and assumes the module's supporting software is already
provisioned with ``provision_apt.py --inventory inventory.json --present True``;
it does not provision it itself. ``--check`` (``-c``) stops after the dry plan
without touching any host. The Ubuntu ``when`` guard skips hosts where apt is
unavailable without materializing the requests -- the prerequisite and the
build-dep ride the same guard, since a source index is only worth writing where
apt will read it. The example removes only the source file it added: installed
build dependencies are irreversible artifacts and are left behind.

Run it with::

    uv run python examples/modules/apt/apt_build_dep.py --inventory inventory.json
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
    apt,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The apt provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_apt`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_apt import inventory_parser

# The prerequisite for ``apt.build_dep``: the Ubuntu archive's source index as
# a deb822 file, declaring the ``deb-src`` type only (the ``deb`` half already
# comes from the release's own ubuntu.sources) for the suite and component
# ``hello`` is built from. signed_by is a path, so nothing is fetched or
# installed: the file points at the archive keyring the host already trusts.
# Tuples keep the values hashable and identical across the two phases. Shared
# by the add request below and, by filename, the removal that undoes it.
UBUNTU_SOURCE_SOURCES = {
    "filename": "ubuntu-src",
    "types": ("deb-src",),
    "uris": ("http://archive.ubuntu.com/ubuntu",),
    "suites": ("noble",),
    "components": ("main",),
    "signed_by": "/usr/share/keyrings/ubuntu-archive-keyring.gpg",
}


def is_ubuntu(host: Host) -> bool:
    """Skip non-Ubuntu hosts using only static inventory data."""
    return host.family == "Ubuntu"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install hello's build dependencies, with the deb-src source they need.

    The first request writes the source index the operation needs and refreshes
    apt's indexes so the fetch covers it; the second carries the same arguments
    and is a no-op in the apply phase. The two build-dependency requests
    demonstrate convergence; the last removes the file again (and refreshes
    once more, so the source indexes go with it), leaving the host's apt
    sources as found.
    """
    yield op(
        apt.sources_file,
        name="Add the Ubuntu archive source index (deb-src)",
        update_cache=True,
        sudo=True,
        when=is_ubuntu,
        **UBUNTU_SOURCE_SOURCES,
    )
    yield op(
        apt.sources_file,
        name="Re-add the Ubuntu archive source index (no-op)",
        update_cache=True,
        sudo=True,
        when=is_ubuntu,
        **UBUNTU_SOURCE_SOURCES,
    )
    yield op(
        apt.build_dep,
        package="hello",
        name="Install build dependencies",
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        apt.build_dep,
        package="hello",
        name="Re-run build dependencies (no-op)",
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        apt.sources_file,
        name="Remove the Ubuntu archive source index",
        filename=UBUNTU_SOURCE_SOURCES["filename"],
        present=False,
        update_cache=True,
        sudo=True,
        when=is_ubuntu,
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

        # Facts are gathered in a dry run, but no package mutation is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
