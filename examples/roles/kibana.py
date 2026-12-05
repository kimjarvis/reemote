# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``kibana`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.kibana`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``kibana`` role mapping (``version``, ``package``, ``service_state``,
   ``server_port``, ``elasticsearch_url`` and the rest of the
   :class:`~reemote.roles.kibana.KibanaVars` fields) is bound under the bare
   field names, the call-site ``KIBANA_OVERRIDES`` below wins over them, and a
   bad value raises before any host is contacted.
3. Build the deploy -- ``kibana(vars_set)`` is the role's whole task list and
   its handler, one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver a role needs: the ``checkpoint("configure done")`` that
   reads the config change and selects the ``restart kibana`` hosts sits *inside*
   the body, not in a separate gather-then-run split. ``run_waves`` owns the
   host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines. The Elasticsearch signing key is fetched *control-side* (the
controller needs egress to ``artifacts.elastic.co``; the host downloads
nothing), and the Elastic repository -- the apt drop-in, or the ``dnf.key`` /
``dnf.repo`` pair on RedHat -- brings in the ``kibana`` package, so the apply
pass transfers a few hundred megabytes on a fresh host.

Installing and running
----------------------

The role renders ``kibana.yml.j2`` with Jinja2, which reemote does not ship:
install the ``reemote[templates]`` extra (or run inside this repo, whose
``dev`` group declares jinja2). Run it with::

    uv run python examples/roles/kibana.py

The call-site overrides channel
-------------------------------

``KIBANA_OVERRIDES`` binds the server to ``127.0.0.1`` instead of the role's
``0.0.0.0``, so the demonstration leaves the UI off the network *and* writes a
config that visibly differs from the packaged default -- which is what gives
the ``restart kibana`` handler something to fire on through the checkpoint.
Overrides and the inventory mapping both use the model's bare field names --
there is no key prefix anywhere -- and the overrides win over the inventory's
``kibana`` role mapping for every host. Everything else stays default: the
``7.x`` repository channel, the ``kibana`` package, the started-and-enabled
service and ``http://localhost:9200`` as the Elasticsearch backend.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- the role reads no
facts, its only barrier is the checkpoint -- so ``kibana(vars_set)`` is *called*,
not awaited.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass plans the request
wave and parks on the ``checkpoint`` barrier (``run_waves`` stops there: the
notification read needs a real apply report), so nothing is applied.
Convergence is what the offline pytest suite pins: on a rerun against a
converged host every request reports no change -- the dependencies and the
package are installed, the key and the repository line are in place (so the
change-gated ``apt-get update`` never runs), the config is byte-identical with
root:root ``0644`` metadata, the service is running and enabled -- the
notification set is empty, and the handler wave never appears.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host (there is
no Alpine branch in the Ansible role) returns before its first ``yield`` and
appears in no wave. On RedHat the setup pair runs through ``dnf.key`` and
``dnf.repo`` behind a leading ``control(files.fetch_url)`` key fetch, so a dry
pass there parks at that barrier instead of the checkpoint, and the stream is
three waves rather than two.

The undo pass
-------------

Like the apache example's restore finally, ``main`` ends by handing the machine
back -- a plain ``run`` of the removal directions: ``systemd.service``
down-and-disables ``kibana``; the family's artifacts go (Ubuntu the shared
``/etc/apt/trusted.gpg.d/elasticsearch.asc`` key download and the ``deb`` line
from ``/etc/apt/sources.list.d/kibana-7.x.list``, RedHat the
``kibana-7.x`` repo file -- issue #107's residue of that name -- plus
``dnf.key(keyid=ELASTIC_KEY_ID)``); the package comes out (``purge=True`` on
apt); and ``files.directory`` clears ``/etc/kibana``, since an RPM keeps
modified configs as ``.rpmsave`` siblings after remove. Fact-gated throughout,
so an untouched host or a teardown re-run plans nothing.
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    apt,
    dnf,
    files,
    op,
    resolve_vars,
    run,
    run_waves,
    systemd,
    validate_inventory,
)
from reemote.roles import KibanaVars, kibana
from reemote.roles.kibana import (
    ELASTIC_KEY_ID,
    KEY_PATH,
    REPO_URL_BASE,
    SERVICE,
)

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# Binding to the loopback instead of ``0.0.0.0`` keeps the demonstration's Kibana
# off the network *and* makes the rendered config differ from the packaged
# default, so the first apply demonstrably writes the file and demonstrably
# restarts the service through the checkpoint -> handler wave. Overrides use the
# model's bare field names -- the same names the inventory's ``kibana`` role
# mapping uses -- and win over it for every host.
KIBANA_OVERRIDES = {
    "server_host": "127.0.0.1",
}

# The role's default channel and package -- what the demo installs against;
# ``KIBANA_OVERRIDES`` moves neither, so the undo names them directly. The
# repo drop-in is the plan's ``kibana-<version>`` name on both families.
VERSION = "7.x"
PACKAGE = "kibana"
REPO_NAME = f"kibana-{VERSION}"
CONF_DIRECTORY = "/etc/kibana"
FAMILIES = ("Ubuntu", "RedHat")


def undo_kibana(host: Host) -> Generator[OperationRequest]:
    """Stop the unit, drop key/repository, remove the package and its config.

    Same shape as the elasticsearch example's undo; every branch reads only
    ``host.family`` (static inventory data) and every request is fact-gated.
    """
    if host.family not in FAMILIES:
        return
    yield op(
        systemd.service,
        name="Stop and disable kibana",
        service=SERVICE,
        running=False,
        enabled=False,
        sudo=True,
    )
    if host.family == "Ubuntu":
        yield op(
            files.file,
            name=f"Remove {KEY_PATH}",
            path=KEY_PATH,
            present=False,
            sudo=True,
        )
        yield op(
            apt.repo,
            name="Remove the Kibana repository",
            src=f"deb {REPO_URL_BASE}/{VERSION}/apt stable main",
            filename=REPO_NAME,
            present=False,
            sudo=True,
        )
        yield op(
            apt.packages,
            name="Remove kibana",
            packages=(PACKAGE,),
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.repo,
            name="Remove the Kibana repository",
            src=REPO_NAME,
            present=False,
            sudo=True,
        )
        yield op(
            dnf.key,
            name="Remove the Elasticsearch GPG key",
            keyid=ELASTIC_KEY_ID,
            present=False,
            sudo=True,
        )
        yield op(
            dnf.packages,
            name="Remove kibana",
            packages=(PACKAGE,),
            present=False,
            sudo=True,
        )
    yield op(
        files.directory,
        name=f"Remove {CONF_DIRECTORY}",
        path=CONF_DIRECTORY,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_kibana)
    print("\n== Undo pass: kibana removed, repo/key/config handed back ==")


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo
    # finally below; ``demo_ok`` makes a failed teardown honest -- apache.py.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        inventory = entries
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's kibana role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(KibanaVars, "kibana", inventory, overrides=KIBANA_OVERRIDES)
        # The role's whole task list and handler: one per-host generator,
        # barrier and all. A plain (non-async) factory, so it is called, not
        # awaited.
        deploy = kibana(vars_set)

        # Dry preview: the request wave is planned, then the run parks on the
        # checkpoint barrier -- the notification read needs a real apply report,
        # so the handler wave stays unplanned (like Ansible's --check skipping
        # handlers). Nothing is applied. run_waves owns the hosts and closes
        # them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, parked at the checkpoint) ==")
        print(report.tree())

        # Real run: the configure wave (dependency install, key download,
        # repository plus gated refresh, package, service start/enable, rendered
        # config install plus its metadata companion), the checkpoint, then the
        # handler wave on the notified hosts only.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        demo_ok = True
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
        # A rejected role variable: pydantic's ValidationError is a ValueError,
        # raised by resolve_vars before any host is contacted. An ImportError
        # here would mean the reemote[templates] extra is missing -- the render
        # happens when the first configure wave is built.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass: runs whether the demo converged, raised or was cut
        # short. Same contract as the apache example's restore finally.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"\nERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
