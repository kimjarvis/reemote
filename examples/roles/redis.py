# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``redis`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.redis`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``redis`` role mapping (``port``, ``bind_interface``, ``save``,
   ``requirepass``, ``enabled`` and the rest of the
   :class:`~reemote.roles.redis.RedisVars` fields) is bound under the bare field
   names, the call-site ``REDIS_OVERRIDES`` below wins over them, and a bad
   value raises before any host is contacted.
3. Build the deploy -- ``redis(vars_set)`` is the role's whole task list and its
   handler, one per-host generator, wrapped so that the RedHat hosts cross the
   SELinux port label described below first -- and drive it with ``run_waves``,
   the barrier-aware driver a role needs: the ``checkpoint("configure done")``
   that reads the config change and selects the ``restart redis`` hosts sits
   *inside* the body, not in a separate gather-then-run split. ``run_waves`` owns
   the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

Installing and running
----------------------

The role renders ``redis.conf.j2`` with Jinja2, which reemote does not ship:
install the ``reemote[templates]`` extra (or run inside this repo, whose
``dev`` group declares jinja2). Run it with::

    uv run python examples/roles/redis.py

The call-site ``overrides`` channel
-----------------------------------

``REDIS_OVERRIDES`` moves the listen port to ``6380`` and disables snapshot
persistence (an empty ``save``), so the demonstration writes a config that
visibly differs from the packaged default and the ``restart redis`` handler has
something to fire on. Overrides and the inventory mapping both use the model's
bare field names -- there is no key prefix anywhere -- and the overrides win
over the inventory's ``redis`` role mapping for every host. Everything else
stays default: the loopback ``bind_interface`` keeps the daemon off the network,
and both families install before configuring -- the ``redis:redis`` ownership
the role converges on names an account the package creates, so the file tasks
can only chown after the install (the role's deviation D9).

The SELinux port label the RedHat half needs
--------------------------------------------

One of those overrides is not portable on its own. On Enterprise Linux the daemon
runs in the SELinux ``redis_t`` domain, whose stock policy grants it ``name_bind``
only on ports labelled ``redis_port_t`` -- 6379 and the TLS and sentinel ports.
Ask it to bind 6380 and the service dies at start with
``Could not create server TCP listening socket 127.0.0.1:6380: bind: Permission
denied``, with an AVC denial against ``unreserved_port_t`` -- on EL9's Redis and
EL10's Valkey alike, since both ship in that domain. (Measured on this fleet's
AlmaLinux 10: ``/usr/bin/valkey-server`` carries ``redis_exec_t``, and
``semanage port -ln`` still lists ``redis_port_t tcp 6379, 16379, 26379``, so the
label the example adds is the same one on either target.) So this example's
deploy puts three requests in front of the role's, the way an operator would:
install ``policycoreutils-python-utils``, the package owning
``/usr/sbin/semanage``; park on ``fact(files.FileExists, "/usr/sbin/semanage")``;
then ``selinux.port`` labels ``tcp/6380`` as ``redis_port_t``.

The middle item is not decoration. ``selinux.port`` is not a blind write -- it
first shells ``semanage port -ln`` to learn whether the port is already labelled,
and a bare Enterprise Linux image has no such binary. The dry preview materializes
requests without applying any of them, so a label planned in the same wave as the
install that would provide its tool reads through a binary the deploy has only
promised to place: ``semanage: command not found``, exit 127, raised as a
``CommandNotFoundError`` that aborts the pass on the host that hit it. The barrier
closes the wave instead: the preview parks with the install pending and never
plans the label, and on the apply phase the same park costs one wave boundary --
install lands, ``FileExists`` answers true, and the label's read then runs against
a tool that exists. This is the haproxy example's prerequisite, barrier and all.

The guard is the static ``host.family``, so the Ubuntu half -- AppArmor, no such
label -- and every off-target host see exactly the waves they would see without
the prerequisite. Keeping the SELinux step in the example rather than in the role
is the same call the solr example makes with ``selinux.permissive_domain``.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- the release read a
RedHat host makes is a ``fact`` barrier, not factory IO -- so ``redis(vars_set)``
is *called*, not awaited.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass plans the request
wave and then parks -- an Ubuntu host on the role's ``checkpoint`` barrier
(``run_waves`` stops there: the notification read needs a real apply report), a
RedHat host one step earlier, on the ``FileExists`` read that gates its port
label. Either way nothing is applied.

Convergence is what the offline pytest suite pins: on a rerun against a
converged host every request reports no change, the notification set is empty,
and the handler wave never appears -- the package is installed, the config
directory is owned in the target's mode (``02770`` on Ubuntu, ``0750`` on
RedHat), the config is byte-identical with matching metadata at the target's
mode (``0640``/``0644``/``0640``), and the service is running and enabled. The
rerun converges on a *live* host too: ``dpkg`` re-owns ``/etc/redis`` to
``redis:redis 02770``, so the unprivileged idempotence probe cannot traverse
into that directory and reads the managed file as absent -- GitHub issue #70's
traversal gate answers that with an elevated re-probe, which sees the file and
reports no change. The elevated rerun, on every target, is pinned offline by
``tests/roles/test_redis.py``.

A RedHat host of this deploy reads its distribution before installing anything:
RHEL 10 retired the ``redis`` package for ``valkey``, so the role's RedHat arm
dispatches on the Enterprise Linux major and names the package, unit,
configuration file and paths from the target that read resolved (the role's
deviation D8). Nothing in this script branches on the release.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run tears the demo down too. The pass
gives back the package the role installed and then the configuration it rendered
over the packaged one, and it names both through the very same
:func:`~reemote.roles.redis.redis_plan` the deploy used -- so an EL10 host hands
back ``valkey`` and ``/etc/valkey/valkey.conf``, not the Redis pair the RedHat
family name alone would suggest (D8). That is why the pass is driven by
``run_waves`` and not ``run``: on RedHat it leads with the same
``LinuxDistribution`` barrier the role crosses, and only after the answer can the
package be named. On Ubuntu nothing is read and the pass is one wave of
fact-gated requests. On Ubuntu the purge would take ``/etc/redis/redis.conf`` on
its own; the explicit removal is there for the RedHat half, where ``dnf`` leaves
a ``%config`` file behind. The RedHat half ends with one request more: it drops
the ``tcp/6380`` label the prerequisite added, once the daemon that needed it is
gone -- and it runs ``semanage``, so it relies on that package having stayed
behind. The package itself stays: a distro tool the host may well have had
before, like the solr example's.

Three things are deliberately kept. The configuration directory and the daemon's
user and group are the packaging's own, which the role only re-modes; the RDB
dump and the daemon's log directory are data the daemon wrote, not the role; and
the ``enablerepo`` of an EL9 host scopes that one transaction and persists
nothing -- the repository itself belongs to ``repo_epel``/``repo_remi``. The unit
is stopped and disabled by the package removal, so no ``systemd.service`` request
is issued here.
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
    PrivilegeError,
    StageItem,
    apt,
    dnf,
    fact,
    files,
    op,
    resolve_vars,
    run_waves,
    selinux,
    server,
    validate_inventory,
)
from reemote.roles import RedisVars, redis
from reemote.roles.redis import TARGET_FAMILIES, redis_plan

#: The demo listen port, kept in one place because two things have to agree on it:
#: the ``port`` override below, and the SELinux label that lets the daemon bind it
#: on an enforcing Enterprise Linux host.
DEMO_PORT = 6380

#: The SELinux port type the daemon's own ``redis_t`` domain may bind. The stock
#: policy lists 6379 under it and nothing else, so an off-list port needs adding.
REDIS_SE_TYPE = "redis_port_t"

#: The Enterprise Linux package that ships ``/usr/sbin/semanage``, which the label
#: runs -- the same dependency the solr example installs for its exemption.
SEMANAGE_PACKAGE = "policycoreutils-python-utils"

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# ``port`` and the empty ``save`` make the rendered config differ from the
# packaged default, so the first apply demonstrably writes the file and
# demonstrably restarts the service through the checkpoint -> handler wave.
# Overrides use the model's bare field names -- the same names the inventory's
# ``redis`` role mapping uses -- and win over it for every host.
REDIS_OVERRIDES = {
    "port": DEMO_PORT,
    "save": (),
}

# The variables the undo runs on: the model with this demo's call-site overrides
# folded in, so the plan resolves the same package and the same configuration
# path the deploy wrote -- on either Redis target and on Valkey alike.
_UNDO_VARS = RedisVars(**REDIS_OVERRIDES)


def undo_redis(host: Host) -> Generator[StageItem, Any]:
    """Hand the package, the rendered config and the port label back.

    The RedHat half names neither without its release -- the role's
    ``LinuxDistribution`` dispatch (D8) is crossed here too, which is why the
    pass is driven by ``run_waves``. An Ubuntu host reads nothing and yields its
    two requests in the one wave.
    """
    if host.family not in TARGET_FAMILIES:
        return
    info: dict[str, Any] | None = None
    if host.family == "RedHat":
        info = yield fact(server.LinuxDistribution)
    plan = redis_plan(_UNDO_VARS, host.family, info)
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Remove Redis.",
            packages=(plan.package,),
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Remove Redis.",
            packages=(plan.package,),
            present=False,
            sudo=True,
        )
    yield op(
        files.file,
        name="Remove the Redis configuration.",
        path=plan.conf_path,
        present=False,
        sudo=True,
    )
    if host.family == "RedHat":
        # Last, because the label only matters while the daemon is up to use it:
        # the deploy put ``tcp/DEMO_PORT`` under ``redis_port_t`` for the
        # enforcing policy, and the demo leaves nothing else of SELinux behind.
        yield op(
            selinux.port,
            name=f"Unlabel tcp/{DEMO_PORT}",
            protocol="tcp",
            port_num=DEMO_PORT,
            present=False,
            sudo=True,
        )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the two families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run_waves(entries, undo_redis)
    print("\n== Undo pass: the redis package and its configuration removed ==")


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
        # inventory's redis role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(RedisVars, "redis", inventory, overrides=REDIS_OVERRIDES)
        # The role's whole task list and handler: one per-host generator,
        # barrier and all. A plain (non-async) factory, so it is called, not
        # awaited.
        role = redis(vars_set)

        def deploy(host: Host) -> Generator[StageItem, Any]:
            """The role's steps, behind the SELinux port label EL needs.

            On an enforcing Enterprise Linux host the daemon cannot bind
            ``DEMO_PORT`` as the policy stands: ``redis_t`` may only
            ``name_bind`` ports labelled ``redis_port_t``, so the service fails at
            start with ``bind: Permission denied``. Three requests, then the
            role's own -- the label has to exist before the ``systemd.service``
            start, and the ``FileExists`` barrier in the middle is what keeps the
            label's own ``semanage port -ln`` read out of the dry preview, where
            the install above it has not run. The guard reads only
            ``host.family``, so it takes the same branch in the plan and the apply
            phase, and Ubuntu and off-target hosts are untouched by it.
            """
            if host.family == "RedHat":
                yield op(
                    dnf.packages,
                    name="Install the SELinux port labeller",
                    packages=(SEMANAGE_PACKAGE,),
                    sudo=True,
                )
                # Barrier, not belt-and-braces: ``selinux.port`` below reads the
                # port table through ``semanage``, which the request above only
                # just installed. A dry preview never applies, so without this
                # park the read shells a missing binary and fails the pass with
                # exit 127 -- the same plan-time gate the haproxy example needs.
                yield fact(files.FileExists, "/usr/sbin/semanage")
                yield op(
                    selinux.port,
                    name=f"Allow the daemon to bind tcp/{DEMO_PORT}",
                    protocol="tcp",
                    port_num=DEMO_PORT,
                    se_type=REDIS_SE_TYPE,
                    sudo=True,
                )
            yield from role(host)

        # Dry preview: the request wave is planned, then the run parks -- the
        # Ubuntu hosts on the checkpoint barrier, the RedHat hosts on the
        # FileExists read that gates the port label. The notification read needs a
        # real apply report, so the handler wave stays unplanned (like Ansible's
        # --check skipping handlers). Nothing is applied. run_waves owns the hosts
        # and closes them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, parked at the first barrier) ==")
        print(report.tree())

        # Real run: the configure wave (package install, configuration
        # directory, rendered config install plus its metadata companion,
        # service start/enable), the checkpoint, then the handler wave on the
        # notified hosts only.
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
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded daemon package and config file on an otherwise clean run
        # must fail the program.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
