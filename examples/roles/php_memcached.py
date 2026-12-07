# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``php_memcached`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.php_memcached`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``php_memcached`` role mapping (``package``, ``enablerepo``, the two daemon
   names and the handler gates -- the
   :class:`~reemote.roles.php_memcached.PhpMemcachedVars` fields) is bound under
   the bare field names, and a bad value raises before any host is contacted. No
   call-site ``overrides`` are passed here, so precedence is just model defaults
   < the inventory role mapping.
3. Build the deploy -- one per-host generator that embeds ``php_memcached(vars_set)``,
   the role's whole task list, behind the composed ``repo_epel`` prerequisite on
   RedHat hosts -- and drive it with ``run_waves``, the barrier-aware driver a
   role needs: the distribution read, the ``DnfRepoList`` read, the
   ``config-manager`` action and the ``install done`` checkpoint are barriers
   *inside* the body, not separate ``run()`` calls. ``run_waves`` owns the host
   connections and closes them itself.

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

    uv run python examples/roles/php_memcached.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep
-- every host's first item is a ``LinuxDistribution`` read (the composed EPEL
role's on RedHat, the role's own elsewhere), so each one parks there at once
(``barrier: LinuxDistribution -> unknown until run``), gathering no state,
planning nothing and applying nothing. A converged rerun is the honest preview:
run the whole program a second time and it reports no change, queues no restart
and runs no ``dnf config-manager`` command, because the package is installed,
the repository read now answers ``enabled``, EPEL is already enabled, and the
checkpoint then names nobody.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave. The two families differ in
the module and in one extra step: ``apt.packages`` of the static
``php-memcached`` on Ubuntu, and on RedHat a ``dnf repolist --all`` read plus
``dnf config-manager --set-enabled crb`` (only while CRB is off, which is the
stock Rocky/Alma 9 state) ahead of ``dnf.packages`` of ``php-pecl-memcached``
(plus any ``--enablerepo`` from the mapping's ``enablerepo``).

**The EPEL prerequisite.** ``php-pecl-memcached`` is an EPEL name -- the PECL
build upstream ships there -- and CRB only carries the dependencies it builds
against, so on a RedHat host with no enabled EPEL the install has no repository
the name lives in. Both halves of that are measurable on the demo hosts: the two
CentOS Stream 9 entries carry no ``/etc/yum.repos.d/epel.repo`` and answer
``package epel-release is not installed``, while on the AlmaLinux 10 entry
``dnf repoquery --enablerepo=epel --disablerepo='*'`` answers the name from the
``epel`` repo its own release package ships. Issue #112's sweep recorded
``Unable to find a match: php-pecl-memcached`` on the EL demo host whose repo
file is enabled today, so that line is the observation rather than a proven
cause -- what the composition below answers is the documented prerequisite, not
the sweep. The role does not enable a repository (upstream never does; it only
offers ``php_enablerepo`` to *scope* a transaction), so this script composes the
shipped :func:`~reemote.roles.repo_epel.repo_epel` role ahead of
``php_memcached`` on RedHat hosts (the ``elasticsearch_curator`` example's
pattern) and the name resolves. A host that already carries
``/etc/yum.repos.d/epel.repo`` from its own release package is ``repo_epel``'s
own skip case: nothing is installed there, only the ``enabled=`` toggle runs.

**Shared demo hosts.** The upstream role's notify runs its two handlers, and
the model defaults restart the webserver unit -- ``apache2`` on Ubuntu,
``httpd`` on RedHat -- on the pass that installs the package. On a host where
another server owns the port the default unit would need (the shipped ``ubuntu``
demo host runs nginx on ``:80`` while apache2 serves ``:8080``), restart the
webserver first or point the mapping's ``webserver_daemon`` at the unit that
actually serves, the same as an operator setting ``php_webserver_daemon``;
``enable_webserver: false`` keeps the extension install from touching any
webserver at all.

**Third-party PHP repositories.** The Debian package name is the static
``php-memcached`` upstream chose, because on a stock Ubuntu host that package
tracks the distro's default PHP. Where a PPA takes over PHP packaging the same
name tracks *its* default instead: on the demo host, whose Sury repository won
the candidate, ``apt-get install -s php-memcached`` resolved Sury's metapackage,
whose dependency is ``php8.6-memcached`` -- nine new packages (a whole PHP 8.6
CLI stack included) and an upgrade of the ``php-cli``/``php-common``
metapackages, on a host that only runs PHP 8.3. Pinning the mapping's ``package``
to the series actually installed (``php8.3-memcached``) is upstream's own answer
for that case -- the README's ``php5-memcached`` note, and the Software
Collections spelling the RedHat README recommends. It is also the reason the
package name is a role variable rather than a constant: nothing else about the
stream changes.

Undoing the demo
----------------

The program does not leave the extension behind: like the apache example's
restore pass, ``main`` ends with an undo pass in a ``finally``, so a failed or
interrupted run tears the demo down too. The pass hands the one package back --
``apt.packages(present=False, purge=True)`` on Ubuntu, ``dnf.packages(present=False)``
on RedHat -- and needs no barrier to name it: the resolver's only use of the
``LinuxDistribution`` read is the FPM daemon name, and neither the package nor
the unit this pass stops depends on the release.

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

The two things the pass does not reverse are the repositories the RedHat half
leans on. The CRB repository the role enables is one: enabling is what the
role's
`dnf.DnfRepoList` read gates on, so a host that already
had CRB on would be turned off by a blind disable -- the safer reading of an
irreversible clue is to leave the repository enabled. The composed EPEL
repository is the other, for the same reason plus one more: ``epel-release`` is
a package the host may well have had before the demo, and the other examples
that need EPEL bring it up at their own boundary too.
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
    op,
    resolve_vars,
    run,
    run_waves,
    scoped,
    systemd,
    validate_inventory,
)
from reemote.roles import (
    EpelVars,
    PhpMemcachedVars,
    php_memcached,
    repo_epel,
)
from reemote.roles.php_memcached import (
    DEBIAN_PACKAGE,
    REDHAT_PACKAGE,
    REDHAT_WEBSERVER_DAEMON,
    TARGET_FAMILIES,
)

# The variables the undo runs on: the model as the demo resolved it -- no
# call-site overrides, and no ``package`` in any inventory mapping, so the
# family's frozen name is what the role installed.
_UNDO_VARS = PhpMemcachedVars()

# The unit each family's ``restart webserver`` handler brought up: the two
# fallbacks :func:`~reemote.roles.php_memcached.resolve_memcached` uses when the
# mapping leaves ``webserver_daemon`` empty. Spelled out rather than resolved
# because the webserver half of that fallback interpolates no PHP version, which
# is what keeps this stream barrier-free.
WEB_SERVERS = {"Ubuntu": "apache2", "RedHat": REDHAT_WEBSERVER_DAEMON}


def undo_php_memcached(host: Host) -> Generator[OperationRequest]:
    """Hand the extension package back and take the restarted webserver down.

    Static names on both branches, so -- unlike the role itself -- the stream
    needs no barrier: the repository read and the version read only serve the
    install and the handler daemons.
    """
    if host.family not in TARGET_FAMILIES:
        return
    package = _UNDO_VARS.package or (
        REDHAT_PACKAGE if host.family == "RedHat" else DEBIAN_PACKAGE
    )
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Remove PHP Memcached extension (Debian).",
            packages=(package,),
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Remove PHP Memcached extension (RedHat).",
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
    await run(entries, undo_php_memcached)
    print("\n== Undo pass: the php-memcached package removed, port 80 free ==")


def is_redhat(host: Host) -> bool:
    """Whether the host belongs to the ``"RedHat"`` family.

    Reads only the static inventory entry (``host.family``), never a fact, so
    the composed EPEL prerequisite and the ``when`` guards on its requests take
    the same branch in the prepare and apply phases.
    """
    return host.family == "RedHat"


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
        # inventory's php_memcached role mappings over the model defaults. A
        # rejected value raises here -- a pydantic ValidationError, which is a
        # ValueError -- not mid-run.
        vars_set = resolve_vars(PhpMemcachedVars, "php_memcached", inventory)
        # The prerequisite role's variables: the stock ``/etc/yum.repos.d/
        # epel.repo``, no repo_disable, the version-derived URL and key. Nothing
        # needs overriding -- the RedHat ``php-pecl-memcached`` name only needs
        # the repo.
        epel_vars = resolve_vars(EpelVars, "epel", inventory)

        # One per-host generator embedding both role factories: EPEL first and
        # only on RedHat-family hosts (``repo_epel`` raises elsewhere), so the
        # ``php-pecl-memcached`` request that follows resolves; then the role
        # itself, barriers and all. The scope labels put each role in front of
        # its lines in the wave tree. Both factories are plain (non-async), so
        # they are called, not awaited.
        def deploy(host: Host):
            if is_redhat(host):
                yield from scoped("epel", repo_epel(epel_vars))(host)
            yield from scoped("php_memcached", php_memcached(vars_set))(host)

        # Dry preview: one wave deep. Every host's first item is a
        # LinuxDistribution barrier -- the composed EPEL role's on RedHat, the
        # role's own on Ubuntu -- so the run parks there before gathering any
        # further state, plans nothing and applies nothing; on RedHat it never
        # even reaches the repository read. run_waves owns the hosts it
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
        # not dotted digits. It is raised before any host is contacted, so
        # nothing is half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- a package
        # install that fails, the ``dnf config-manager`` enable the body raises
        # on (a host with no ``crb`` repository), or a handler restart of a unit
        # that cannot bind its ports. Print that message -- no traceback -- and
        # exit non-zero so the failure stays script-visible.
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
