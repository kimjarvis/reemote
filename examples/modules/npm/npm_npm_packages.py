# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``npm.NpmPackages`` fact on real Ubuntu and RedHat servers.

This is a *usage* example, not part of the library. Like
the other module fact examples (for example
``examples/modules/apk/apk_apk_package.py``), it reads a single **fact** directly over
the *real SSH transport* (asyncssh) instead of driving the two-phase execution model --
the target hosts are not hard-coded: read the inventory file named by
``--inventory`` (for example ``--inventory inventory.json``):

1. Parse the inventory as JSON -- an inventory is just a list of dictionaries,
   which is exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Guard the gather with a ``when`` predicate, the same style as the deploy
   meta-parameter (see ``examples/core/composition/
   composed_when_guard.py``): ``is_ubuntu_or_redhat`` reads only **static**
   inventory data -- ``host.family`` -- and the fact is gathered on the hosts
   that pass it. ``gather_fact`` itself takes no ``when`` parameter, so the
   predicate filters the host list before the fan-out -- the direct equivalent
   of a driver-side skip. The shared inventory holds Ubuntu and RedHat hosts
   alongside ``"Alpine"`` hosts, so the run prints the deb/rpm results plus a
   ``== Skipped (when guard is_ubuntu_or_redhat): ... ==`` line naming the
   Alpine hosts.
4. Gather ``NpmPackages`` on the guarded hosts at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a host-name-keyed
   mapping -- then print each host's list of ``NpmPackageInfo`` entries (a
   ``name`` plus the ``version`` npm reports) with ``json.dumps(...,
   indent=2)``. The script gathers the fact four times to exercise every scope
   and command option: the default global tree, an absent project directory, an
   absent relocated prefix, and an explicit ``executable``/``registry`` pair.
   All four are read-only: the absent directory and prefix answer ``[]``, and the
   explicit npm binary and registry are the host's own defaults.

``NpmPackages`` runs ``npm ls -g --depth=0 --json`` and walks the top-level
``dependencies`` map of the answer, so the listing reports exactly the tree
``npm install``/``npm uninstall`` mutate: transitive dependencies are npm's own
business and never make a request look already satisfied. The JSON document is
read from the first ``{`` onwards, so the ``npm warn`` line a live npm prints
ahead of it is discarded; an entry flagged ``missing`` (a declared dependency
that is not installed) and one with no string version contribute nothing, and
output with no JSON at all reads as the empty list. Versions keep every shape
npm prints -- ``1.1.0-beta.4``, ``2.0.1+build.7``, even the ``latest`` dist-tag
-- because the reader is npm's own JSON rather than the baseline's box-drawing
tree regex, which could not express a scoped name or any of them. Names are
reported verbatim and compared verbatim: npm's registry names are
case-sensitive, so there is no normalization step to share (unlike pip's PEP 503
folding). The entries come back sorted and de-duplicated.

The fact takes optional scope arguments: ``prefix`` relocates the global tree
through ``NPM_CONFIG_PREFIX`` and ``directory`` asks for a project's own tree
instead -- ``! test -d <directory> || (cd <directory> && npm ls --depth=0
--json)``, guarded so a directory that does not exist yet answers ``[]`` rather
than failing. Both are the same arguments ``npm.packages`` passes when it reads
the fact, so an operation and this gather always describe the same store. The
``executable`` and ``registry`` arguments select the npm binary and registry
for the fact command, passed through as ``--registry``. The sibling
``NpmOutdated`` fact uses the same scope arguments to report pending updates;
``npm.packages(latest=True)`` updates an entry only when its ``wanted`` version
differs from ``current``.

npm is *not* installed by default on any of the guarded demo hosts, and the
baseline's ``requires_command`` gating is deliberately dropped here: a bare
``npm`` that is missing exits 127 and raises ``CommandNotFoundError`` rather than
silently answering an empty fact. This script assumes npm is already provisioned
-- run the standalone ``provision_npm.py --inventory inventory.json --present
True`` first -- and does not provision it itself. Each host reports its own
default global tree -- ``/usr/lib/node_modules`` on Ubuntu, where the deb's
prefix is ``/usr``, and ``/usr/local/lib/node_modules`` on Enterprise Linux. A
freshly provisioned host has no global packages, so the default tree answers
``[]``; ``npm_packages.py`` installs its own temporary global packages and
removes them again during its run.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families -- the ``"Alpine"``
ones -- are skipped by the ``when`` guard, so no ``npm`` command runs there. The
script is read-only and therefore needs no undo pass.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

Run it with::

    uv run python examples/modules/npm/npm_npm_packages.py --inventory inventory.json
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
    NpmPackages,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The npm provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_npm`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_npm import inventory_parser

# Read-only scope probes: an absent directory and an absent relocated prefix
# both answer ``[]`` without touching the host, and an explicit executable and
# registry exercise the command options against the host's own npm and
# registry.
ABSENT_DIRECTORY = "/tmp/reemote-npm-example-absent-project"
ABSENT_PREFIX = "/tmp/reemote-npm-example-absent-prefix"
EXPLICIT_EXECUTABLE = "npm"
EXPLICIT_REGISTRY = "https://registry.npmjs.org"


def is_ubuntu_or_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. The Ubuntu and
    RedHat demo hosts are the ones ``provision_npm.py`` installs npm on (see
    the module docstring), so the gather is guarded to those two families; on
    the Alpine hosts outside them the bare ``npm`` command would fail before
    answering anything, so they are filtered out instead.
    """
    return host.family in ("Ubuntu", "RedHat")


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry up front, then guard the gathers
        # below -- a skipped host never reaches the fan-out at all.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        # Apply the ``when`` guard before the fan-out: gather_fact has no
        # ``when`` parameter of its own, so filtering the host list with the
        # predicate is the equivalent of the driver skipping a guarded
        # request on ineligible hosts -- the skipped hosts are never
        # connected, exactly as a skipped request is never materialized.
        hosts = [host for host in all_hosts if is_ubuntu_or_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard is_ubuntu_or_redhat): "
                + ", ".join(skipped)
                + " =="
            )
        # Gather the fact across the guarded hosts concurrently: gather_fact
        # fans NpmPackages.process out with asyncio.gather and returns a
        # host-name-keyed mapping. process runs npm ls -g --depth=0 --json
        # over SSH and parses its JSON dependency map into a sorted list of
        # NpmPackageInfo entries. Each scope probe is read-only: the default
        # global tree, an absent project directory, an absent relocated prefix,
        # and an explicit npm executable and registry.
        npm_packages = await gather_fact(hosts, NpmPackages)
        directory_packages = await gather_fact(
            hosts, NpmPackages, directory=ABSENT_DIRECTORY
        )
        prefix_packages = await gather_fact(
            hosts, NpmPackages, prefix=ABSENT_PREFIX
        )
        selected_packages = await gather_fact(
            hosts,
            NpmPackages,
            executable=EXPLICIT_EXECUTABLE,
            registry=EXPLICIT_REGISTRY,
        )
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
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports an unreachable host, a failed fact command or a
        # rejected sudo credential as a typed error whose message already names
        # the host (a missing npm binary surfaces as CommandNotFoundError, a
        # CommandError subclass, since the baseline's requires_command gating is
        # dropped). Print that message -- no traceback -- and exit non-zero so
        # the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: npm.NpmPackages ==")
        print(json.dumps(npm_packages[host.name], indent=2))
        print(
            f"== {host.name}: npm.NpmPackages (directory={ABSENT_DIRECTORY}) =="
        )
        print(json.dumps(directory_packages[host.name], indent=2))
        print(f"== {host.name}: npm.NpmPackages (prefix={ABSENT_PREFIX}) ==")
        print(json.dumps(prefix_packages[host.name], indent=2))
        print(
            f"== {host.name}: npm.NpmPackages (executable={EXPLICIT_EXECUTABLE}, "
            f"registry={EXPLICIT_REGISTRY}) =="
        )
        print(json.dumps(selected_packages[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
