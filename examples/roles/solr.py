# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``solr`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.solr`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``solr`` role mapping (``version``, ``user``, ``port``, the two heap sizes,
   ``cores`` and the rest of the :class:`~reemote.roles.solr.SolrVars` field
   surface) is bound under the bare field names, the call-site
   ``SOLR_OVERRIDES`` below wins over them, and a bad value raises before any
   host is contacted.
3. Build the deploy -- ``solr(vars_set)`` is the role's whole task list and its
   one handler, one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver a role needs: the ``FileExists`` read that gates the
   whole install branch and the ``checkpoint("configure done")`` that selects
   the ``restart solr`` hosts sit *inside* the body, not in a separate
   gather-then-run split. ``run_waves`` owns the host connections and closes
   them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines. The release tarball is fetched *control-side* twice on a fresh host
(the download and the URL-sourced extraction -- see deviations D2/D3 on the
role page), so the apply pass transfers a few hundred megabytes before the
target's own ``install_solr_service.sh`` takes over. Solr also needs a Java
runtime on the target -- the README's ``geerlingguy.java`` prerequisite; compose
the shipped ``java`` role or install a JDK before running this.

Installing and running
----------------------

No extra is needed beyond the library itself -- the role renders no templates;
the config file is managed by line-level transforms::

    pip install reemote

Run it with::

    uv run python examples/roles/solr.py

The call-site overrides channel
-------------------------------

``SOLR_OVERRIDES`` lowers the two heap sizes to ``128M``/``256M`` and pins the
managed ``opts`` line, so the demonstration leaves ``/etc/default/solr.in.sh``
visibly different from what the install script wrote -- which is what gives the
first apply a config change and a demonstrable ``restart solr`` handler through
the checkpoint. Overrides and the inventory mapping both use the model's bare
field names -- there is no key prefix anywhere -- and the overrides win over
the inventory's ``solr`` role mapping for every host. Everything else stays
default: version ``9.11.0`` from the Apache archive, the ``solr`` user and
group created under workspace ``/root``, installed to ``/opt/solr`` with home
``/var/solr``, started and enabled on port ``8983``, core ``collection1``.

``run_waves`` is a coroutine, so ``main`` is async and driven by
``asyncio.run``. The factory itself is a plain (non-``async``) function -- the
role's barriers (the distribution and ``FileExists`` facts, the script and
probe acts, the checkpoint) are all built inside the body -- so ``solr(vars_set)``
is *called*, not awaited.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass plans the account
wave and parks on the ``LinuxDistribution`` barrier (the wrapper-package
dispatch needs a real fact), so nothing beyond wave 0 is planned and nothing is
applied. Convergence is what the offline pytest suite pins: on a rerun against
a converged host the ``FileExists`` gate reads the installer's ``bin/solr`` and
the whole download/extract/script branch is never emitted, the config
transforms are byte-identical fixes, the service is running and enabled, and
the notification set is empty so the restart handler never appears. (The core
probe and create chain ride every pass -- the same ``when:`` the Ansible loop
used -- and an ``act`` never logs a change.)

Hosts whose family is neither ``"Ubuntu"`` nor ``"RedHat"`` emit nothing at all
-- the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave; with this repo's own
``inventory.json``, the ``alpine`` entry is the one skipped host. The upstream
role's ``meta/main.yml`` ships no Alpine support either, so that silence is the
migration's family parity, not a scope cut.

Sharing the demo host
---------------------

The ``ubuntu`` demo host also runs the other role examples. This role leaves a
``solr`` user, ``/opt/solr``, ``/var/solr``, ``/etc/default/solr.in.sh`` and a
running ``solr.service`` behind, which no other role reads. To undo a real
run::

    ssh <user>@<ubuntu-host> 'sudo systemctl disable --now solr; sudo rm -rf /opt/solr /var/solr /etc/default/solr.in.sh /root/solr-*; sudo userdel -r solr; sudo groupdel solr'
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
from reemote.roles import SolrVars, solr

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names (``xmx``) -- the same names the
# inventory's ``solr`` role mapping uses -- and win over it for every host.
# The smaller heap keeps the demo light on the shared host; the pinned
# ``opts`` guarantees the first apply writes a visible config change, which is
# what gives the checkpoint a notified host and the handler a restart to run.
SOLR_OVERRIDES: dict[str, object] = {
    "xms": "128M",
    "xmx": "256M",
}


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's solr role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(SolrVars, "solr", inventory, overrides=SOLR_OVERRIDES)
        # The role's whole task list and handler: one per-host generator,
        # barriers and all. A plain (non-async) factory, so it is called, not
        # awaited.
        deploy = solr(vars_set)

        # Dry preview: one wave deep. run_waves plans the account requests,
        # parks on the fact(LinuxDistribution) barrier -- the wrapper dispatch
        # needs the real fact -- and stops, applying nothing. run_waves owns the
        # hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- accounts, the package wave its FileExists gate decides,
        # the fetch/script wave (fresh hosts only), the service and configure
        # wave, the checkpoint-fed restart, the core loop, and the trim tail.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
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
        # A rejected role variable (pydantic's ValidationError is a ValueError)
        # or a typoed role-mapping key (RoleVarsError): a non-dotted version, a
        # major below 5, a port out of range. Both are raised while the
        # inventory is resolved, so no host was contacted.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including the
        # errors the role raises from its own barrier results: a failing
        # install script, an unreachable core probe, a failed create chain.
        # Print that message -- no traceback -- and exit non-zero so the
        # failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
