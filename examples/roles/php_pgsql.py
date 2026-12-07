# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``php_pgsql`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.php_pgsql`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``php_pgsql`` role mapping (``package``, ``enablerepo``, the two daemon names
   and the handler gates -- the :class:`~reemote.roles.php_pgsql.PhpPgsqlVars`
   fields) is bound under the bare field names, and a bad value raises before any
   host is contacted. No call-site ``overrides`` are passed here, so precedence
   is just model defaults < the inventory role mapping.
3. Build the deploy -- ``php_pgsql(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware driver
   a role needs: the distribution read and the ``install done`` checkpoint are
   barriers *inside* the body, not separate ``run()`` calls. ``run_waves`` owns
   the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

Installing and running
----------------------

The role installs one package and renders nothing, so it needs no template
extra. Run it with::

    uv run python examples/roles/php_pgsql.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep --
the role's very first item is the ``LinuxDistribution`` barrier, so it parks
there at once (``barrier: LinuxDistribution -> unknown until run``), gathering no
state, planning nothing and applying nothing. A converged rerun is the honest
preview: run the whole program a second time and it reports no change and queues
no restart, because the package is installed and the checkpoint then names
nobody -- so the handler wave is not appended at all, and the stream is two
waves instead of three.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave. The two families differ only
in the module and the package name: ``apt.packages`` of ``php8.3-pgsql`` on
Ubuntu, ``dnf.packages`` of ``php-pgsql`` on RedHat, and both stream the same
three waves. There is no repository step ahead of the install (unlike the
sibling :mod:`~reemote.roles.php_memcached` role, which reads ``dnf repolist``
and shells ``dnf config-manager`` first), and unlike the sibling
:mod:`~reemote.roles.php_redis` role the RedHat transaction carries **no**
``--enablerepo`` flag by default: ``php_enablerepo`` is the empty string in this
role's ``defaults/main.yml``, which Ansible's ``default(omit, true)`` dropped.
Set the mapping's ``enablerepo`` to ``"remi,epel"`` (the README's example) or to
``"remi,remi-php82"`` (the value the upstream converge playbook uses) to add
flags back; on Ubuntu the variable is inert.

**Shared demo hosts.** The upstream role's task notifies two handlers that live
in its dependency role (``geerlingguy.php``), and this role carries their
effective behaviour: the model defaults restart the webserver unit --
``apache2`` on Ubuntu, ``httpd`` on RedHat -- on the pass that installs the
package. On a host where another server owns the port the default unit would need
(the shipped ``ubuntu`` demo host runs nginx on ``:80`` while apache2 serves
``:8080``), restart the webserver first or point the mapping's
``webserver_daemon`` at the unit that actually serves, the same as an operator
setting ``php_webserver_daemon``; ``enable_webserver: false`` keeps the extension
install from touching any webserver at all. ``enable_php_fpm: true`` adds the
chained ``restart php-fpm`` handler after it.

**The versioned Debian literal.** ``vars/Debian.yml`` hardcodes
``php8.3-pgsql`` -- it is the one sibling extension role whose default package
name carries a PHP version, and it interpolates nothing: not the release, not
``php_default_version_debian`` (which here moves only the carried FPM unit name).
So the default is right for Ubuntu 24.04, whose default PHP is 8.3, and wrong for
every other release -- on Ubuntu 22.04 there is no ``php8.3-pgsql`` in the archive
until a third-party repository provides it, and Ubuntu 26.04 (issue #120 item 3)
has no ``php8.3-pgsql`` either because its own PHP is 8.5. Pinning the mapping's
``package`` to the series actually installed (``php8.1-pgsql``, ``php8.5-pgsql``)
is exactly what the README's ``php_pgsql_package`` variable exists for: it lists
both defaults and describes the knob as the package "to install via apt/yum ... if
you need to install a unique/special package for PostgreSQL support". Nothing else
about the stream changes -- which is also why the name is a role variable and not a
constant.

``select_pgsql_packages`` does that pinning per release instead of asking the
operator to know it: it reads each Ubuntu host's ``LinuxDistribution`` before the
demo starts and writes ``package=php<series>-pgsql`` into the entry's
``php_pgsql`` role mapping, where ``<series>`` is what the sibling ``php`` role
resolves for that release (8.1 on 22.04, 8.3 on 24.04, 8.5 on 26.04). A role
mapping value is the channel ``resolve_vars`` leaves per-host -- call-site
``overrides`` would apply one name to every release and so reproduce the bug --
and an entry that already names a ``package`` keeps it. RedHat entries pass
through untouched: ``php-pgsql`` is unversioned there.

Undoing the demo
----------------

The program does not leave the extension behind: like the apache example's
restore pass, ``main`` ends with an undo pass in a ``finally``, so a failed or
interrupted run tears the demo down too. The pass hands the one package back --
``apt.packages(present=False, purge=True)`` on Ubuntu, ``dnf.packages(present=False)``
on RedHat -- and needs no barrier to name it: the resolver's only use of the
``LinuxDistribution`` read is the FPM daemon name, and neither the package nor
the unit this pass stops depends on the release. The name itself is read from
``host.roles``, the entry's own ``php_pgsql`` mapping -- the copy the release
gate armed the deploy with -- so the teardown purges ``php8.5-pgsql`` on the host
that got it rather than the literal the role defaults to.

Then the webserver the role's handler restarted goes down and off boot --
``apache2`` on Ubuntu, ``httpd`` on RedHat. That half used to be refused here,
on the grounds that removing an extension needs no service favour and a demo
should not touch a daemon it did not start. Issue #107's class A residue
outweighs it: the *install* pass did bring that unit up (its handler restarts a
running webserver, which starts a stopped one), and an example that leaves a
server holding port ``80`` makes the next one die on
``could not bind to address [::]:80``. So the teardown takes the unit back down
rather than deciding whether it should have been running: it is not removed or
purged (the package belongs to the apache role's example, not this one), and
every request is fact-gated -- a host with no Apache installed answers
``inactive`` and an empty ``UnitFileState``, so it sends neither a ``stop`` nor a
``disable``, and an already-clean host plans nothing at all.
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
    gather_fact,
    op,
    resolve_vars,
    run,
    run_waves,
    server,
    systemd,
    validate_inventory,
)
from reemote.roles import PhpPgsqlVars, PhpVars, php_pgsql
from reemote.roles.php import php_version
from reemote.roles.php_pgsql import (
    DEBIAN_PACKAGE,
    REDHAT_PACKAGE,
    REDHAT_WEBSERVER_DAEMON,
    TARGET_FAMILIES,
)

# The unit each family's ``restart webserver`` handler brought up: the two
# fallbacks :func:`~reemote.roles.php_pgsql.resolve_pgsql` uses when the mapping
# leaves ``webserver_daemon`` empty. Spelled out rather than resolved because
# the webserver half of that fallback interpolates no PHP version, which is what
# keeps this stream barrier-free.
WEB_SERVERS = {"Ubuntu": "apache2", "RedHat": REDHAT_WEBSERVER_DAEMON}


async def select_pgsql_packages(
    entries: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[tuple[str, str]]]:
    """Inventory copies whose ``php_pgsql`` mapping names the release's series.

    Returns ``(armed, pinned)``. ``armed`` holds a copy of every entry: an Ubuntu
    host carries ``package=php<series>-pgsql`` in its ``php_pgsql`` role mapping,
    ``<series>`` read from :func:`~reemote.roles.php.php_version` over the
    dependency role's defaults -- the same table the shipped ``php`` example
    installs from. An entry that already names a ``package`` keeps the operator's
    spelling; a host whose read carries no major version (unreachable) is left
    alone so the deploy reports the real failure. RedHat entries pass through
    untouched. ``pinned`` pairs each rewritten host with the name chosen, for the
    note ``main`` prints. The hosts this read builds are closed here: the deploy
    runs its own passes afterwards, and a pre-run fact read must not leave an
    idle SSH session behind.
    """
    ubuntu = [entry for entry in entries if entry.get("family") == "Ubuntu"]
    hosts = [Host.from_inventory(entry) for entry in ubuntu]
    try:
        distros = await gather_fact(hosts, server.LinuxDistribution)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    armed: list[dict[str, Any]] = []
    pinned: list[tuple[str, str]] = []
    for entry in entries:
        if entry.get("family") != "Ubuntu":
            armed.append(entry)
            continue
        info = distros.get(entry["host"]) or {}
        roles = dict(entry.get("roles") or {})
        mapping = roles.get("php_pgsql") or {}
        if not info.get("major") or mapping.get("package"):
            armed.append(entry)
            continue
        package = f"php{php_version(PhpVars(), info)}-pgsql"
        roles["php_pgsql"] = {**mapping, "package": package}
        armed.append({**entry, "roles": roles})
        pinned.append((entry["host"], package))
    return armed, pinned


def undo_php_pgsql(host: Host) -> Generator[OperationRequest]:
    """Hand the extension package back and take the restarted webserver down.

    The package name comes from the entry's own ``php_pgsql`` mapping -- the copy
    the release gate armed the deploy with -- and the family's frozen literal is
    the fallback, so the pass purges what the install put there rather than what
    ``vars/Debian.yml`` happens to name. The unit is static on both branches, so
    the removal stays a plain request stream: no fact, no checkpoint, one wave.
    """
    if host.family not in TARGET_FAMILIES:
        return
    mapping = (host.roles or {}).get("php_pgsql") or {}
    package = mapping.get("package") or (
        REDHAT_PACKAGE if host.family == "RedHat" else DEBIAN_PACKAGE
    )
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Remove PHP PostgreSQL dependencies (Debian).",
            packages=(package,),
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Remove PHP PostgreSQL dependencies (RedHat).",
            packages=(package,),
            present=False,
            sudo=True,
        )
    yield op(
        systemd.service,
        name=f"Stop and disable {WEB_SERVERS[host.family]}",
        service=WEB_SERVERS[host.family],
        running=False,
        enabled=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the two families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_php_pgsql)
    print("\n== Undo pass: the php-pgsql package removed, port 80 free ==")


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

        # The release gate (issue #120 item 3): the Debian literal names one PHP
        # series, so each Ubuntu host is handed the series its own release
        # installs. Re-arming ``inventory`` with the copies keeps every host --
        # only its role mapping changes -- so the undo finally below names the
        # package the install actually used.
        armed, pinned = await select_pgsql_packages(inventory)
        if pinned:
            print("\n== The release's PHP series each Ubuntu host is pinned to ==")
            for host_name, package in pinned:
                print(f"{host_name}: {package}")
        inventory = armed

        # Resolve the role's variables before any host is contacted: the
        # inventory's php_pgsql role mappings over the model defaults. A
        # rejected value raises here -- a pydantic ValidationError, which is a
        # ValueError -- not mid-run.
        vars_set = resolve_vars(PhpPgsqlVars, "php_pgsql", inventory)
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = php_pgsql(vars_set)

        # Dry preview: one wave deep. The role's first item is the
        # LinuxDistribution barrier, so the run parks there before gathering any
        # state, plans nothing and applies nothing. run_waves owns the hosts it
        # materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH, each barrier closing its own wave.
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
        # -- a non-Literal fpm_state, an empty package name, a version that is
        # not dotted digits, or a key the model does not carry. It is raised
        # before any host is contacted, so nothing is half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- a package
        # install that fails (the versioned Debian literal is not in an older
        # release's archive; on RedHat, an ``--enablerepo`` id the host does not
        # have), or a handler restart of a unit that cannot bind its ports. Print
        # that message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded extension package on an otherwise clean run must fail the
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
