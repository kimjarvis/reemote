# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``munin_node`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.munin_node`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``munin_node`` role mapping holds the fields of
   :class:`~reemote.roles.munin_node.MuninNodeVars` (upstream's ``munin_node_*``
   variables with the prefix dropped), the call-site ``MUNIN_NODE_OVERRIDES``
   below wins over them for every host, and a bad value raises before any host
   is contacted.
3. Build the deploy -- ``munin_node(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware driver
   a role needs: the handler notification is read from a
   :func:`~reemote.stages.checkpoint` *inside* the body, not from a second
   ``run()`` call. ``run_waves`` owns the host connections and closes them
   itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

The call-site ``overrides`` channel
-----------------------------------

``MUNIN_NODE_OVERRIDES`` is the README's own worked example: two enabled plugins
(including the ``if_eth0`` -> ``if_`` rename, where the enabled name differs from
the packaged one), one ``ps_test`` plugin-config section, one plugin downloaded
from a URL and one extra ``allow`` regexp for the munin master's address. They are
handed to ``resolve_vars`` and win over the inventory's ``munin_node`` mapping for
every host. Overrides and the inventory mapping both use the model's bare field
names -- there is no key prefix anywhere -- so ``roles.munin_node.bind_port`` in
the inventory and ``bind_port`` here set the same field. Precedence is model
defaults < inventory role mapping < these overrides. The shipped
``inventory.json`` carries no ``munin_node`` role mapping, so these overrides are
the whole configuration.

The downloaded plugin is fetched on the **controller**, not on the target: the URL
must be reachable from where this program runs, and the bytes are then installed
into ``/usr/share/munin/plugins/`` over SSH.

Installing and running
----------------------

The role renders ``munin-node.conf`` and the plugin-conf fragment control-side
with Jinja2, so it needs the template extra::

    pip install "reemote[templates]"

Run it with::

    uv run python examples/roles/munin_node.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep --
``run_waves`` plans the package install, the two config writes with their metadata
companions, the plugin downloads and the symlinks, then parks on
``checkpoint("configure done")`` and stops (``barrier: configure done -> unknown
until run``), applying nothing. The handler wave is therefore **absent from the
preview**: whether ``Restart munin-node (handler)`` runs is decided by what the
configure wave actually changed. A converged rerun is the honest preview: run the
whole program a second time and every request reports ``no change``, nobody
notifies and the wave tree loses the handler wave entirely.

The role targets both the ``"Ubuntu"`` and ``"RedHat"`` families -- the two
upstream ships tasks and ``vars/`` files for. The two differ in exactly two
places: the package task (``apt`` on Ubuntu, ``dnf`` with ``--enablerepo=epel`` on
RedHat) and the default daemon log path (``/var/log/munin/`` against
``/var/log/munin-node/``). Hosts outside both families -- Alpine, say -- emit
nothing at all: the family guard is the body's opening ``if``, so such a host
returns before its first ``yield`` and appears in no wave.

**RedHat needs EPEL first.** Upstream assumes the ``epel`` release package is
already installed (its README points at ``geerlingguy.repo-epel``) and only scopes
the install with ``enablerepo=epel``. This script does not assume it: it composes
the shipped :func:`~reemote.roles.repo_epel.repo_epel` role ahead of this one on
RedHat hosts (the ``elasticsearch_curator`` example's pattern), so the demo run
installs the repository itself.

**This role opens a monitoring port.** munin-node binds ``*:4949`` by default, and
every ``allow``/``cidr_allow`` line is an access grant to the system statistics
that node serves -- the overrides below add the demo LAN's address range so a
master on it can poll. Run it only on a host where that is intended, and pin
:attr:`~reemote.roles.munin_node.MuninNodeVars.bind_host` or the allow list to
your actual master instead of a /16-equivalent regexp. The shipped
``inventory.json`` is live-demo data: its ``ubuntu`` entry is a real Ubuntu host and
``web1``/``web2`` declare the ``"RedHat"`` family, so running this program against
it installs and starts munin-node on those machines.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the node back too. The demo is
two roles -- the EPEL prerequisite on RedHat hosts, then munin-node -- so the
pass is the same pair, reversed: the node's own files, the package, then the
repository that carried it.

Three kinds of file outlive the package and are named for that reason. The
plugin links under ``/etc/munin/plugins`` are symlinks this role made (a
package removal would leave them dangling), the fetched plugin lives in
``/usr/share/munin/plugins`` beside the packaged ones, and
``/etc/munin/plugin-conf.d/zzz-ansible.conf`` is the role's own file, not a
conffile. ``munin-node.conf`` is packaged configuration -- but it is
*modified* by the demo's render, and rpm leaves a modified file orphaned on
erase, so it is named on both families and the apt half is a no-op.

Every path is derived from ``MuninNodeVars(**MUNIN_NODE_OVERRIDES)``, the same
model the demo resolved: the links come from ``plugins``, the fetched file from
``install_plugins``, and the trailing slashes those two fields carry are the
role's, not a guess. The EPEL teardown sweeps the pinned key-id table rather
than re-reading the host's major version, exactly as the ``repo_epel`` example
does -- each ``dnf.key`` reads the rpm keyring first, so ids this host never
imported plan nothing.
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
    scoped,
    validate_inventory,
)
from reemote.roles import (
    EpelVars,
    MuninNodeVars,
    munin_node,
    repo_epel,
)
from reemote.roles.munin_node import (
    CONF_PATH,
    PLUGIN_CONF_PATH,
    SERVICE,
    TARGET_FAMILIES,
)
from reemote.roles.repo_epel import EPEL_KEY_IDS

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names (``plugins``, ``config``) -- the same
# names the inventory's ``munin_node`` role mapping uses -- and win over it for
# every host. ``resolve_vars`` validates each list item into a frozen
# ``MuninPlugin``/``MuninInstallPlugin``, so a typo in one item fails here rather
# than mid-deploy.
MUNIN_NODE_OVERRIDES = {
    # The README's two enable-by-symlink cases: the identity link, and the
    # ``if_eth0`` instance of the packaged ``if_`` plugin.
    "plugins": (
        {"name": "uptime"},
        {"name": "if_eth0", "plugin": "if_"},
    ),
    # One ``[ps_test]`` section of plugin-conf.d/zzz-ansible.conf.
    "config": {"ps_test": {"env.regex": "bash", "env.name": "bash"}},
    # Fetched control-side, installed 0755 under /usr/share/munin/plugins/.
    "install_plugins": (
        {
            "remote_src": "https://raw.githubusercontent.com/"
            "ohitz/phpfpm-multi-munin-plugin/master/phpfpm-multi"
        },
    ),
    # The munin master polls from the demo LAN; munin-node otherwise only ever
    # answers localhost.
    "allowed_ips": (r"^127\.0\.0\.1$", r"^::1$", r"^192\.168\.0\."),
}


def is_redhat(host: Host) -> bool:
    """Whether the host belongs to the ``"RedHat"`` family.

    Reads only the static inventory entry (``host.family``), never a fact, so
    the composed prerequisite and the ``when`` guards on its requests take the
    same branch in the prepare and apply phases.
    """
    return host.family == "RedHat"


# The variables the undo runs on. ``resolve_vars`` validated each plugin
# item into a frozen model, and the model does the same again here, so the
# links and files the pass removes are the ones the demo created.
_UNDO_VARS = MuninNodeVars(**MUNIN_NODE_OVERRIDES)


def undo_munin_node(host: Host) -> Generator[OperationRequest]:
    """Remove the plugins, the configuration, the package, EPEL.

    Static lookups and one loop per plugin list -- no fact, no checkpoint,
    one wave. ``files.link(present=False)`` takes only the symlink, which is
    what the packaged source plugin needs to keep existing.
    """
    if host.family not in TARGET_FAMILIES:
        return
    for plugin in _UNDO_VARS.plugins:
        yield op(
            files.link,
            name=f"Remove the {plugin.name} plugin link.",
            path=f"{_UNDO_VARS.plugin_dest_path}{plugin.name}",
            present=False,
            sudo=True,
        )
    for item in _UNDO_VARS.install_plugins:
        source = item.remote_src or item.src
        if source is None:
            continue
        yield op(
            files.file,
            name="Remove the installed plugin.",
            path=f"{_UNDO_VARS.plugin_src_path}{source.rsplit('/', 1)[-1]}",
            present=False,
            sudo=True,
        )
    yield op(
        files.file,
        name="Remove the plugin configuration.",
        path=PLUGIN_CONF_PATH,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the munin-node configuration.",
        path=CONF_PATH,
        present=False,
        sudo=True,
    )
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Remove munin-node.",
            packages=(SERVICE,),
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Remove munin-node.",
            packages=(SERVICE,),
            present=False,
            sudo=True,
        )
        yield op(
            dnf.packages,
            name="Remove the EPEL release package.",
            packages=("epel-release",),
            present=False,
            sudo=True,
        )
        for key_id in EPEL_KEY_IDS.values():
            yield op(
                dnf.key,
                name=f"Remove the EPEL GPG key ({key_id}).",
                keyid=key_id,
                present=False,
                sudo=True,
            )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the two families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_munin_node)
    print("\n== Undo pass: munin-node, its plugins and the EPEL prerequisite removed ==")


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo finally
    # below: while it is still ``None`` no host was contacted, so there is
    # nothing to hand back. ``demo_ok`` distinguishes the two ways the program
    # can fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's munin_node role mappings, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            MuninNodeVars, "munin_node", inventory, overrides=MUNIN_NODE_OVERRIDES
        )
        # The prerequisite role's variables: the stock ``/etc/yum.repos.d/
        # epel.repo``, no repo_disable, the version-derived URL and key. Nothing
        # needs overriding -- the munin-node install only needs the repo.
        epel_vars = resolve_vars(EpelVars, "epel", inventory)

        # One per-host generator embedding both role factories: EPEL first and
        # only on RedHat-family hosts (repo_epel raises elsewhere), then the
        # munin_node role, whose RedHat package task names that repo. The scope
        # labels put each role in front of its lines in the wave tree.
        def deploy(host: Host):
            if is_redhat(host):
                yield from scoped("epel", repo_epel(epel_vars))(host)
            yield from scoped("munin_node", munin_node(vars_set))(host)

        # Dry preview: one wave deep. Facts are still gathered over SSH
        # (read-only) so the plan reflects each host's real pre-deployment
        # state, but the run parks on the "configure done" checkpoint and applies
        # nothing -- so the handler wave is not planned yet. run_waves owns the
        # hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: both waves, planned and applied in lockstep across hosts over
        # SSH -- the configure wave, then the checkpoint that closes it and the
        # restart on exactly the hosts whose configuration changed.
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
        # A rejected role variable (pydantic's ValidationError is a ValueError)
        # -- an empty ``bind_port``, a plugin item with no ``name``, an install
        # item with neither ``src`` nor ``remote_src``, or a key the model does
        # not have, which resolve_vars reports as a RoleVarsError rather than
        # ignoring. It is raised before any host is contacted, so nothing is
        # half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- an install
        # whose repository is unreachable (EPEL missing on a RedHat host), a
        # plugin download the controller could not fetch, or ``systemctl start``
        # of a unit the package did not ship. Print that message -- no traceback
        # -- and exit non-zero so the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded monitoring agent on an otherwise clean run must fail the
        # program.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
