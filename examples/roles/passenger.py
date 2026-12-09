# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``passenger`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.passenger`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``passenger`` role mapping (``server_name``, ``app_root``, ``app_env``,
   ``user``, ``worker_processes``, ``worker_connections``,
   ``remove_default_vhost`` and the rest of the
   :class:`~reemote.roles.passenger.PassengerVars` fields) is bound under the
   bare field names, the call-site ``PASSENGER_OVERRIDES`` below wins over them,
   and a bad value raises before any host is contacted.
3. Build the deploy -- ``passenger(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware driver
   a role needs: the ``fact`` barrier that reads the release (its
   ``VERSION_CODENAME`` is the apt repository's suite and its ``name`` picks which
   arm of ``nginx.conf`` renders), the ``control`` barrier that fetches Phusion's
   signing key from the keyserver on the controller, the ``fact(hardware.Cpus)``
   barrier behind the ``worker_processes`` default, the ``notify`` checkpoint and
   the ``restart nginx`` handler all sit *inside* the body, not in separate
   ``run()`` calls. ``run_waves`` owns the host connections and closes them
   itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- the key fetch is a
``control`` barrier and the two reads are ``fact`` barriers -- so
``passenger(vars_set)`` is *called*, not awaited.

What the overrides demonstrate
------------------------------

``PASSENGER_OVERRIDES`` is handed to ``resolve_vars`` and wins over the
inventory's ``passenger`` role mapping for every host. Two entries are practical
necessities rather than decoration:

* ``app_root`` -- the role's default ``/opt/example/public`` is the README's
  placeholder; the rendered vhost's ``root`` line has to point at a real Rack or
  Rails ``public`` directory or nginx serves nothing.
* ``server_name`` -- the default ``www.example.com`` lands in the vhost that also
  carries ``listen 80 default_server``, so it is the name clients actually
  resolve.

``worker_processes`` is deliberately **not** set: leaving it null is the role's
``"{{ ansible_processor_vcpus | default(ansible_processor_count) }}"`` default, so
the ``fact(hardware.Cpus)`` barrier supplies the count and the directive renders
the host's own number -- a value no static inventory could know.
``remove_default_vhost`` is likewise left at its default ``True``, which is what
keeps the config valid: the role's vhost declares ``default_server``, and
Ubuntu's packaged ``sites-enabled/default`` declares the same, so nginx refuses to
start while both are enabled. Overrides and the inventory mapping both use the
model's bare field names -- there is no key prefix anywhere. Precedence is model
defaults < inventory role mapping < these overrides.

Installing and running
----------------------

The role renders two Jinja2 templates, so it needs the optional extra:
``pip install "reemote[templates]"`` (``uv sync --extra templates``, or plain
``uv run`` in this repo). Run it with::

    uv run python examples/roles/passenger.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep --
``run_waves`` parks on the ``LinuxDistribution`` fact barrier and stops
(``barrier: LinuxDistribution -> unknown until run``), reading no further state
and applying nothing, because without the release neither the repository suite
nor a template arm can be chosen. A converged rerun is the honest preview: run
the whole program a second time and it reports no change and queues no restart,
because the keyring, the sources file and both packages are in place, the module
and vhost symlinks exist, the default site is gone, and both rendered files are
byte-identical with their ``root:root 0644`` metadata -- so the checkpoint
notifies nobody and the handler wave disappears.

One real-host note: the key is fetched from ``keyserver.ubuntu.com`` and the
packages from ``oss-binaries.phusionpassenger.com``, so the first pass needs both
reachable. The role only ever installs the distro's ``nginx`` plus the vendor's
``libnginx-mod-http-passenger`` package -- there is no source build and no
enterprise variant anywhere in its task list, so nothing else needs to be
prepared on the host.

Hosts outside the ``"Ubuntu"`` family emit nothing at all -- the role's family
guard is its body's opening ``if``, so such a host returns before its first
``yield`` and appears in no wave.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run tears the demo down too. The pass
undoes the role's writes in the reverse of the order it made them: the passenger
vhost symlink and its file, the ``modules-enabled`` symlink, then the vendor
repository -- the codename-derived ``deb`` line the role laid with ``apt.repo``,
removed through the role's own :func:`~reemote.roles.passenger.distribution_codename`
on the same ``LinuxDistribution`` read -- then the keyring under
``/etc/apt/trusted.gpg.d``, then ``nginx`` down and off boot, and finally the
vendor package.

Two packages are deliberately left installed. ``nginx`` is an archive package the
host may have had before the demo, and only ``libnginx-mod-http-passenger``,
which exists solely as the vendor's payload, is certain to have come from this
run; the packaged default site the role deletes is not rewritten by hand either,
since purging the passenger module leaves the ``nginx`` package's own conffile
state to dpkg's judgement, which is where a
``/etc/nginx/sites-enabled/default`` should come back from if it comes back at
all.

What is no longer left *running* is that same ``nginx``. The role's ``restart
nginx`` handler restarts the unit under :data:`reemote.roles.passenger.SERVICE_NAME`
-- and a restart of a stopped unit is a start -- which is issue #107's class A:
handing the next example directory a server still bound to ``:80`` makes it die on
``could not bind to address [::]:80``. So the pass stops and disables the unit,
named from the same role constant the handler uses so the two cannot drift, and it
does so before purging the module out from under a live server. "Taking a serving
webserver down is the worse error" was the reasoning here, and it still governs
the package -- the demo does not uninstall what the host may have arrived with --
but it no longer buys the running unit. Both reads gate the request: a unit that
is already down and off boot answers ``inactive`` with an empty
``UnitFileState``, so it receives neither a ``stop`` nor a ``disable``. Every
request is fact-gated, so an already-clean host plans nothing.

A final recovery pass then clears the one failure mode a teardown cannot leave
behind. When the *forward* install was interrupted, the vendor module is left
half-configured (``iF``), the state that makes dpkg refuse every later apt
transaction -- the same exit 100 that, on the shared demo roster, cascaded from
this row into the caddy and docker_compose_v2 columns (issue #125 finding 22). So
after the removal deploy, :func:`recover_stranded_packages` runs
:data:`DPKG_RECOVERY_COMMAND` on every Ubuntu host: ``dpkg --configure -a`` finishes
the interrupted transaction, a ``dpkg --purge`` catches the case where the module
would not move, and the host is only reported failed (non-zero, a
``CommandError`` naming it) if it is still half-installed after that -- so a clean
or already-purged host exits 0 and the pass never masks a real failure, while the
boundary cannot report a hand-back that left dpkg stranded.
"""

import asyncio
import json
import shlex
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
    Shell,
    StageItem,
    apt,
    fact,
    files,
    gather_action,
    op,
    resolve_vars,
    run_waves,
    server,
    systemd,
    validate_inventory,
)
from reemote.roles import PassengerVars, passenger
from reemote.roles.passenger import (
    APT_FILENAME,
    KEYRING_PATH,
    MODULE_LOAD_DEST,
    REPO_URL,
    SERVICE_NAME,
    VHOST_AVAILABLE,
    VHOST_ENABLED,
    distribution_codename,
)

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# The two path-ish entries point the rendered vhost at a real application and a
# name clients resolve; ``worker_processes`` and ``remove_default_vhost`` are
# left alone on purpose, so the CPU-count barrier supplies the directive and the
# packaged default site is removed as the role intends. Overrides use the
# model's bare field names -- the same names the inventory's ``passenger`` role
# mapping uses -- and win over it for every host.
PASSENGER_OVERRIDES = {
    "server_name": "passenger.example.com",
    "app_root": "/var/www/example/public",
    "app_env": "production",
}


# The package the vendor repository exists for. ``nginx`` itself is
# deliberately kept -- see the undo's second paragraph -- but the service it
# owns is stopped and disabled by the third.
PASSENGER_PACKAGE = "libnginx-mod-http-passenger"

# A failed forward install can leave the vendor module half-configured -- the
# ``iF``/``iU``/``iH`` dpkg states -- which is the condition that makes dpkg refuse
# every later apt transaction on the host, so one example's stranded package
# poisoned the next directory's rows (issue #125 finding 22: the caddy and
# docker_compose_v2 ubuntu24 columns died on the same apt exit 100). The undo's
# recovery pass below finishes the interrupted transaction with
# ``dpkg --configure -a`` and, if the module is *still* stuck, purges it with dpkg
# directly (which moves an ``iF`` package that apt refuses); the host only counts
# as failed if it remains half-installed after that, so a clean or already-purged
# host exits 0 and the boundary cannot report success while still stranded. The
# raw dpkg calls carry ``DEBIAN_FRONTEND=noninteractive`` and the confdef/confold
# force options *inside* the elevated ``sh -c`` (not just the outer env, which
# ``sudo``'s env_reset would drop), because an unattended-but-interactive postrm
# blocks reading a stdin pipe and hangs the whole undo -- the issue #107 postgresql
# hang class, guarded the same way the library's own apt descriptor guards it.
_DPKG_FORCE = "--force-confdef --force-confold"
_DPKG_STUCK_CHECK = f"dpkg -l {PASSENGER_PACKAGE} 2>/dev/null | grep -qE '^i[UFH]'"
_DPKG_RECOVERY_INNER = (
    "export DEBIAN_FRONTEND=noninteractive; "
    f"dpkg {_DPKG_FORCE} --configure -a; "
    f"if {_DPKG_STUCK_CHECK}; then dpkg {_DPKG_FORCE} --purge {PASSENGER_PACKAGE}; fi; "
    f"if {_DPKG_STUCK_CHECK}; then exit 1; fi"
)
DPKG_RECOVERY_COMMAND = f"sh -c {shlex.quote(_DPKG_RECOVERY_INNER)}"

# The variables the undo runs on: the model with this demo's call-site
# overrides folded in, so the paths it names are the paths the vhost was
# rendered at.
_UNDO_VARS = PassengerVars(**PASSENGER_OVERRIDES)


def undo_passenger(host: Host) -> Generator[StageItem, Any]:
    """Take the vhost, module link, repo, key and the restarted service back.

    The three static paths lead the stream, so a drain sees requests before the
codename barrier the repository removal needs; the link removals touch the
symlink only, never the ``sites-available``/``modules-available`` originals, and
the ``systemd.service`` request goes down ``SERVICE_NAME`` -- the unit the role's
handler restarted -- before the module purge takes the module out of it.
    """
    if host.family != "Ubuntu":
        return
    yield op(
        files.link,
        name="Disable the passenger virtual host.",
        path=VHOST_ENABLED,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the passenger virtual host.",
        path=VHOST_AVAILABLE,
        present=False,
        sudo=True,
    )
    yield op(
        files.link,
        name="Disable the passenger nginx module.",
        path=MODULE_LOAD_DEST,
        present=False,
        sudo=True,
    )
    codename = distribution_codename(
        (yield fact(server.LinuxDistribution)), host.name
    )
    yield op(
        apt.repo,
        name="Remove the Phusion apt repo.",
        src=f"deb {REPO_URL} {codename} main",
        filename=APT_FILENAME,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the Passenger apt keyring.",
        path=KEYRING_PATH,
        present=False,
        sudo=True,
    )
    yield op(
        systemd.service,
        name=f"Stop and disable {SERVICE_NAME}",
        service=SERVICE_NAME,
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        apt.packages,
        name="Remove the Passenger nginx module.",
        packages=(PASSENGER_PACKAGE,),
        present=False,
        purge=True,
        sudo=True,
    )


async def recover_stranded_packages(entries: list[dict[str, Any]]) -> None:
    """Finish any interrupted dpkg transaction the demo could have stranded.

    Run unconditionally after the removal deploy, because on the host that
    motivated this the deploy's own ``apt-get purge`` never returned -- an
    interrupted ``iF`` package makes apt exit 100 on the *next* command too, so the
    recovery cannot live behind a successful purge. One elevated
    :data:`DPKG_RECOVERY_COMMAND` per Ubuntu entry clears the state, and a host the
    command still reports stuck raises ``CommandError`` naming it. Same
    connect-and-close shape as a barrier-bearing action elsewhere: the hosts are
    opened here, run, and closed in a ``finally``.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=DPKG_RECOVERY_COMMAND, sudo=True
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name,
                f"sudo {DPKG_RECOVERY_COMMAND}",
                result["exit_status"],
                result["stderr"],
            )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the Ubuntu hosts, then un-strand dpkg.

    The removal deploy is run first, then the recovery pass always runs, over the
    same Ubuntu entries -- whether or not the deploy got there, since a stranded
    install is exactly the case where its final purge fails. A ``finally`` gives
    that ordering without swallowing anything: if the deploy raised but the
    recovery left every host clean, the deploy's own error propagates unchanged
    (the demo genuinely failed); a host the recovery could not clear raises from
    the recovery pass, with the deploy error kept as its context -- the stranded
    host is the failure the boundary must never hide.
    """
    entries = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if not entries:
        print("\n== Undo pass: no Ubuntu entries, nothing to hand back ==")
        return
    try:
        await run_waves(entries, undo_passenger)
    finally:
        await recover_stranded_packages(entries)
    print(
        "\n== Undo pass: vhost, module link, repository and keyring removed, "
        "nginx off, port 80 free, dpkg unstranded =="
    )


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
        # inventory's passenger role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            PassengerVars, "passenger", inventory, overrides=PASSENGER_OVERRIDES
        )
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = passenger(vars_set)

        # Dry preview: one wave deep. The run parks on the LinuxDistribution
        # fact barrier (the first item the body yields) and stops, reading no
        # further state and applying nothing. run_waves owns the hosts and
        # closes them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- the release read, the keyserver fetch, the keyring, the
        # Phusion repository and both packages, the module symlink, the CPU
        # count, the two rendered files with their metadata, the vhost symlink
        # and the default-site removal, then the checkpoint and the
        # ``restart nginx`` handler it notifies.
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
        # or the role body's own hard error: the gathered distribution carries no
        # VERSION_CODENAME, so the repository line would get an empty suite, or
        # the CPU count could not be read for the ``worker_processes`` default.
        # Both are raised at their barrier, before any request is built, so
        # nothing is half-applied.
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
        # stranded vendor repository or vhost on an otherwise clean run must
        # fail the program.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
