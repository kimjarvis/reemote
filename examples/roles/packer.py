# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``packer`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.packer`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``packer`` role mapping (``version``, ``arch`` and ``bin_path``, the whole of
   :class:`~reemote.roles.packer.PackerVars`) is bound under the bare field
   names, the call-site ``PACKER_OVERRIDES`` below wins over them, and a bad
   value raises before any host is contacted.
3. Build the deploy -- ``packer(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs. This role yields no barrier at all (no version probe, no
   ``register``/``when`` read, no handler), so both tasks land in one wave;
   ``run_waves`` still owns the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and stubs the release download -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real, and the controller really fetches the zip from
``releases.hashicorp.com``. Edit ``inventory.json`` in the current directory to
target your machines.

The call-site ``overrides`` channel
-----------------------------------

``PACKER_OVERRIDES`` pins ``version`` to a current Packer release. The role's own
default is upstream's faithful pin -- ``packer_version: "1.0.0"``, exactly
``defaults/main.yml`` -- which is a 2017 binary, so a demonstration that meant to
produce a usable install asks for something newer. Precedence is model defaults <
inventory role mapping < these overrides, and every name is the model's bare
field name: there is no ``packer_`` prefix anywhere.

``arch`` stays at ``amd64`` rather than being read from the host: the upstream
role never consults ``ansible_architecture``, and its URL hard-codes the
``linux`` platform (there is no ``packer_platform`` variable to carry), so the
migration freezes both into :data:`~reemote.roles.packer.PLATFORM` and the
default. Override ``arch`` per host in the inventory mapping -- e.g.
``"roles": {"packer": {"arch": "arm64"}}`` -- to install elsewhere.

Installing and running
----------------------

The role renders nothing with a template engine -- the upstream role ships no
``templates/`` directory -- so no ``reemote[templates]`` extra is needed. Run it
with::

    uv run python examples/roles/packer.py

``main`` drives the deploy three times: a ``dry=True`` preview, the apply, then a
second apply. Because the role yields no barrier, the dry pass does not park
early the way ``java``/``helm`` do on their first ``fact`` barrier -- it plans the
*entire* wave (the ``apt`` read of the installed packages, the ``FileExists``
``creates`` gate, and the control-side zip fetch all fire) and applies nothing.
The second apply is the honest idempotence report: the ``unzip`` package is
already installed and the apt cache is younger than the role's
``cache_valid_time``, so the first request is a no-op, and the extraction's
``creates`` gate short-circuits before its fetch -- zero commands, and the zip is
not downloaded a second time.

Two behaviours are worth knowing before you re-run this against a host you already
installed. Raising ``version`` does *not* upgrade an installed binary (deviation
D7): the ``creates`` gate sees ``<bin_path>/packer`` and stops. Remove that file
to re-extract. And the extraction deliberately carries no ``mode`` (deviation
D5): ``files.unarchive`` would render it as ``chmod -R 755 /usr/local/bin``,
which would re-mode every other executable on the host; Packer's zip stores the
binary as ``0755`` and the operation's ``unzip -o`` restores it. The whole archive
is extracted, so a modern release also drops its ``LICENSE.txt`` next to the
binary -- as the upstream role's single task does.

Hosts outside the ``"Ubuntu"`` family emit nothing at all -- the role's family
guard is its body's opening ``if``, so such a host returns before its first
``yield`` and appears in no wave. Upstream retired its RedHat support and never
claimed Alpine, so those hosts in the sample inventory are skipped rather than
served by a second path.
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.roles import PackerVars, packer

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# ``version`` replaces the role's upstream-faithful 2017 default with a release
# that is still supported; ``arch`` and ``bin_path`` keep their defaults, so the
# demo also shows that a partial override leaves the rest of
# ``defaults/main.yml`` intact. Overrides use the model's bare field names -- the
# same names the inventory's ``packer`` role mapping uses.
PACKER_OVERRIDES = {
    "version": "1.16.3",
}


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's packer role mappings, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            PackerVars, "packer", inventory, overrides=PACKER_OVERRIDES
        )
        # The role's whole task list: one per-host generator. A plain (non-async)
        # factory, so it is called, not awaited.
        deploy = packer(vars_set)

        # Dry preview: no barrier to park on, so run_waves plans the ENTIRE wave
        # -- including the control-side zip fetch that stages the spool -- and
        # applies nothing. run_waves owns the hosts and closes them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, whole wave planned) ==")
        print(report.tree())

        # Real run: both requests are applied over SSH -- the ``unzip``
        # prerequisite with its chained apt cache refresh, then the extraction of
        # the fetched release zip into the bin directory.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())

        # Second run: the idempotence claim. Both requests still appear -- a
        # role's stream does not depend on remote state -- but neither changes
        # anything, and the release zip is not fetched again.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (second apply, expect no change) ==")
        print(report.tree())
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
    except (ValueError, TypeError) as exc:
        # A rejected role variable (pydantic's ValidationError is a ValueError),
        # or the role body's own hard error: ``bin_path`` exists as a file, so
        # ``files.unarchive`` refuses to extract into it. Both raise before
        # anything is half-installed.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
