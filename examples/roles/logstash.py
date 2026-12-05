# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``logstash`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.logstash`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``logstash`` role mapping (``version``, ``package``, ``listen_port_beats``,
   ``elasticsearch_hosts``, ``install_plugins``, the two ``ssl_*_file`` paths
   and the rest of the :class:`~reemote.roles.logstash.LogstashVars` fields) is
   bound under the bare field names, the call-site ``LOGSTASH_OVERRIDES`` below
   wins over them, and a bad value raises before any host is contacted.
3. Build the deploy -- ``logstash(vars_set)`` is the role's whole task list and
   its handler, one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver a role needs: the ``checkpoint("configure done")`` that
   reads the config changes and selects the ``restart logstash`` hosts, and the
   two ``logstash-plugin`` ``act`` barriers that read which plugins are
   installed, sit *inside* the body, not in a separate gather-then-run split.
   ``run_waves`` owns the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines. The Elasticsearch signing key is fetched *control-side* on both
families -- inside ``files.download`` on Ubuntu, as the ``RedHat`` stream's
leading ``control`` barrier on RedHat, where it closes an empty wave 0 -- and
the Elastic repository (apt on Ubuntu, ``dnf.repo`` on RedHat) brings in the
``logstash`` package, so the apply pass transfers a few hundred megabytes on a
fresh host. The two ``logstash-plugin`` commands then run on the target: the
``list`` read every pass, and one ``install`` per plugin the read does not
report. Logstash itself needs a Java runtime on the target -- the README's
``geerlingguy.java`` prerequisite; compose the shipped ``java`` role or install
a JDK before running this. The rendered output config also points at
Elasticsearch (this repo's own ``elasticsearch`` role ships it); the role only
writes the config, so the pipeline needs the output host reachable.

Installing and running
----------------------

The role renders the beats/syslog/output templates with Jinja2, which reemote
does not ship: install the ``reemote[templates]`` extra (or run inside this
repo, whose ``dev`` group declares jinja2). Run it with::

    uv run python examples/roles/logstash.py

The call-site overrides channel
-------------------------------

``LOGSTASH_OVERRIDES`` moves the ``beats`` input off its default ``5044`` and
points the output at two Elasticsearch nodes instead of the single
``localhost:9200``, so the demonstration writes both config files visibly
different from the role's defaults -- which is what gives the
``restart logstash`` handler something to fire on through the checkpoint.
Overrides and the inventory mapping both use the model's bare field names --
there is no key prefix anywhere -- and the overrides win over the inventory's
``logstash`` role mapping for every host. Everything else stays default: the
``7.x`` repository channel, the ``logstash`` package, the local-syslog input,
the shipped filter files, no SSL pair, the two default plugins, the
started-and-enabled-on-boot service.

``run_waves`` is a coroutine, so ``main`` is async and driven by
``asyncio.run``. The factory itself is a plain (non-``async``) function -- the
role's barriers are the checkpoint, the plugin ``act`` pair (plus the RedHat
key fetch), all built inside the body -- so ``logstash(vars_set)`` is *called*,
not awaited.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass plans the request
wave and parks on the ``checkpoint`` barrier (``run_waves`` stops there: the
notification read needs a real apply report), so the plugin ``act`` pair, the
service task and the handler stay unplanned. (On RedHat the first barrier is
the key fetch instead, so the dry pass parks there and plans nothing at all.)
Convergence is what the offline pytest suite pins: on a rerun against a
converged host every *state* request reports no change -- the dependencies and
the package are installed, the key and the repository are in place (on Ubuntu
the repo line, so the change-gated ``apt-get update`` never runs; on RedHat the
keyring entry and the ``/etc/yum.repos.d`` file), the ``logstash`` user is in
the ``adm`` group, every config file is byte-identical with root:root ``0644``
metadata, the service is running and enabled, and the notification set is empty
so the restart handler never appears. The plugin ``list`` read still runs -- an
``act`` is not a state gate, it runs every pass like the upstream
``changed_when: false`` task -- but the reported plugins make the ``install``
half absent, so the second pass changes nothing at all.

Hosts whose family is neither ``"Ubuntu"`` nor ``"RedHat"`` emit nothing at all
-- the role's family guard is its body's opening ``if``, and the upstream role
has no Alpine branch, so such a host returns before its first ``yield`` and
appears in no wave; with this repo's own ``inventory.json``, the ``alpine``
entry is the one skipped host.

The undo pass
-------------

Like the apache example's restore finally, ``main`` ends by handing the machine
back -- a plain ``run`` of the removal directions: ``systemd.service``
down-and-disables ``logstash``; the family's artifacts go (Ubuntu the
``/etc/apt/trusted.gpg.d/logstash.asc`` key download and the ``deb`` line out
of ``sources.list``, RedHat the ``logstash-7.x`` repo file -- issue #107's
residue of that name -- plus ``dnf.key(keyid=ELASTIC_KEY_ID)``); the package
comes out; the ``logstash`` account goes with a ``server.user`` removal
(``present=False``); and ``files.directory`` clears ``/etc/logstash``, the
rendered ``conf.d`` files included, since an RPM keeps modified configs as
``.rpmsave`` siblings after remove. The ``logstash-plugin`` gems live under the
package's ``/usr/share/logstash`` and leave with it. Fact-gated throughout, so
an untouched host or a re-run plans nothing.
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path, PurePosixPath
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
    server,
    systemd,
    validate_inventory,
)
from reemote.roles import LogstashVars, logstash
from reemote.roles.logstash import (
    CONF_DIR,
    ELASTIC_KEY_ID,
    KEY_PATH,
    REPO_URL_BASE,
    SERVICE,
    USER_NAME,
)

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# A non-default beats port and a two-node output list make both rendered config
# files differ from the role's defaults on the first apply -- which is what
# gives the checkpoint a notification and the ``restart logstash`` handler
# something to fire on. Overrides use the model's bare field names -- the same
# names the inventory's ``logstash`` role mapping uses -- and win over it for
# every host.
LOGSTASH_OVERRIDES = {
    "listen_port_beats": 5045,
    "elasticsearch_hosts": ("http://localhost:9200", "http://es2.example:9200"),
}

# The role's default channel and package -- what the demo installs against;
# ``LOGSTASH_OVERRIDES`` moves neither. The config tree the renders land in is
# the package's own ``conf.d`` parent, named for removal after the dnf side
# would otherwise leave ``.rpmsave`` litter.
VERSION = "7.x"
PACKAGE = "logstash"
CONF_DIRECTORY = str(PurePosixPath(CONF_DIR).parent)
FAMILIES = ("Ubuntu", "RedHat")


def undo_logstash(host: Host) -> Generator[OperationRequest]:
    """Stop the unit, drop key/repository, remove package, user and config.

    Same shape as the elasticsearch example's undo, with the one extra the
    logstash role has: the ``logstash`` account. Every branch reads only
    ``host.family`` (static inventory data) and every request is fact-gated.
    """
    if host.family not in FAMILIES:
        return
    yield op(
        systemd.service,
        name="Stop and disable logstash",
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
            name="Remove the Elastic repository",
            src=f"deb {REPO_URL_BASE}/{VERSION}/apt stable main",
            present=False,
            sudo=True,
        )
        yield op(
            apt.packages,
            name="Remove logstash",
            packages=(PACKAGE,),
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.repo,
            name="Remove the Logstash repository",
            src=f"logstash-{VERSION}",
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
            name="Remove logstash",
            packages=(PACKAGE,),
            present=False,
            sudo=True,
        )
    yield op(
        server.user,
        name=f"Remove the {USER_NAME} account",
        user=USER_NAME,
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
    await run(entries, undo_logstash)
    print("\n== Undo pass: logstash removed, repo/key/user/config handed back ==")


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
        # inventory's logstash role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            LogstashVars, "logstash", inventory, overrides=LOGSTASH_OVERRIDES
        )
        # The role's whole task list and handler: one per-host generator,
        # barriers and all. A plain (non-async) factory, so it is called, not
        # awaited.
        deploy = logstash(vars_set)

        # Dry preview: the request wave is planned, then the run parks on the
        # checkpoint barrier -- the notification read needs a real apply report,
        # so the plugin acts, the service task and the handler stay unplanned
        # (like Ansible's --check skipping handlers). Nothing is applied.
        # run_waves owns the hosts and closes them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, parked at the checkpoint) ==")
        print(report.tree())

        # Real run: the configure wave (dependency install, key download,
        # repository plus gated refresh, package, the adm-group user, rendered
        # config installs and their metadata companions, the shipped filter
        # files), the checkpoint, then the plugin-list act and any plugin
        # installs, the service task and the handler wave on the notified hosts
        # only -- in the role's own flush-at-play-end order.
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
        # raised by resolve_vars before any host is contacted -- the SSL pair's
        # both-or-neither rule rejects here too. An ImportError here would mean
        # the reemote[templates] extra is missing -- the render happens when
        # the first configure wave is built.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including the
        # role's own raise when a ``logstash-plugin`` command exits non-zero.
        # Print that message -- no traceback -- and exit non-zero so the failure
        # stays script-visible.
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
