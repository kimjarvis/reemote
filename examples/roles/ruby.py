# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``ruby`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.ruby`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``ruby`` role mapping (``packages``, ``rubygems_package``,
   ``development_group``, ``install_bundler``, ``install_gems`` -- the fields of
   :class:`~reemote.roles.ruby.RubyVars`) is bound under the bare field names,
   the call-site ``RUBY_OVERRIDES`` below wins over them, and a bad value raises
   before any host is contacted. Each of the three provisioning fields defaults
   to ``None``, which means "take the host's family answer": the package list,
   the rubygems package and the package group all come from the role's
   ``FAMILIES`` profile unless the inventory says otherwise.
3. Build the deploy -- ``ruby(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs. The role yields one ``fact(FileExists, "/usr/bin/gem")``
   barrier between the provisioning requests and the gem loop, so the driver's
   wave sequencing is what keeps the loop's ``gem list`` probes from running
   before the family's rubygems package has landed the binary. ``run_waves``
   owns the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function, so ``ruby(vars_set)`` is
*called*, not awaited.

The call-site ``overrides`` channel
-----------------------------------

``RUBY_OVERRIDES`` turns on the ``install_gems`` loop with a version-pinned
system gem and a bare user-scope gem, so the demonstration exercises the whole
stream -- the family's ruby packages, the rubygems package, the package group on
the dnf half, the profile script, Bundler and the gem loop -- and not just the
interpreter install. Overrides and the inventory mapping both use the model's
bare field names -- there is no key prefix anywhere. Precedence is model
defaults < inventory role mapping < these overrides.

Installing and running
----------------------

The role needs no extra: it renders no template and reads no YAML (the
``php``/``pip`` precedent). Run it with::

    uv run python examples/roles/ruby.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. Because the role has a
barrier, the dry preview parks at it: wave 0 (both targets' package installs,
the RedHat half's group install and the profile script) is planned with its
real change verdicts -- fact reads, no writes -- and the run stops at
``barrier: FileExists -> unknown until run`` without reading anything. The real
apply then runs wave 0, reads the barrier once ``gem`` is on the machine, and
follows with the gem loop in wave 1. Run the program a second time and it must
report no change -- the packages are installed, the cache stamp is fresh on the
apt half, the ``Development Tools`` group reads back as installed on the dnf
half, the profile script already holds its content, and every gem (in its
chosen scope) is already present at its requested version. That is the
migration's idempotence claim, and the offline suite asserts it on both families.

Hosts outside the ``"Ubuntu"``/``"RedHat"`` families emit nothing at all -- the
role's family guard is its body's opening ``if``, so such a host returns before
its first ``yield`` and appears in no wave; the Alpine entry of the sample
inventory is that host. The opt-in build-from-source branch is out of scope, so
an inventory that sets ``install_from_source`` fails resolution outright.
Within the two target families the provisioning wave is what dispatches: two
``apt.packages`` requests with the gated cache refresh and no group on Ubuntu,
two ``dnf.packages`` requests plus the ``dnf.group`` install of
``Development Tools`` -- the ``'@development tools'`` entry of upstream's
``vars/RedHat.yml``, which a package list cannot carry -- on RedHat. Everything
after the barrier, and the profile script before it, is shared.

Undoing the demo
----------------

Nothing is left behind: like the apache example's restore pass, ``main`` ends with
an undo pass in a ``finally``, so a failed or interrupted run tears the demo
down too. The pass runs over the two families the role served and inverts its
stream item by item -- the ``/etc/profile.d`` script, Bundler and each
``install_gems`` entry by bare name (``<pkg>=<version>`` is the install-direction
spelling), the ``Development Tools`` group on the dnf half, then the dispatched
package list and its rubygems provider with ``purge=True`` on apt. The profile
removal leads the
stream because the gem removals cannot: each ``gem.packages`` request reads the
``GemPackages`` fact while it is planned, so -- exactly as in the role itself --
the loop sits behind a ``fact(FileExists, GEM_BIN)`` barrier, and the undo needs
the same one to avoid probing for ``gem`` on a host that never had it. The
barrier's answer only steers which requests follow, and every one of them is
fact-gated, so an already-clean host plans nothing.

The ``Bundler`` removal, unlike the ``install_gems`` ones, is gated further -- on
what this run actually installed rather than on what the host happens to have:
like the ``pip`` example's restore pass, ``main`` records, per host, the
``(gem name, scope)`` pair of every ``GemInstallCommand`` the apply phase really
sent, and the undo hands Bundler back only when its pair is in that record. An
``install_gems`` entry needs no such gate -- nothing but this role's own loop
puts one on the machine -- but a distribution's ``ruby``/``rubygems`` install
often ships Bundler itself: an Enterprise Linux ``rubygem-bundler`` RPM, say, so
the role's ``Install Bundler.`` line no-ops and reports it present. That copy
lives at ``/usr/share/gems``, while ``gem uninstall``, run as root, resolves its
install directory to the writable ``/usr/local/share/gems`` the distribution's
built-in gem default names, and refuses the RPM's copy outright ("bundler is not
installed in GEM_HOME") -- what this gate keeps the teardown from dying on. That
Bundler belongs to the package manager, and tearing it down is the package
removal at the end of the stream's job, not gem's (the same boundary issue #120
draws inside ``gem.packages``' own removal gate, for a default gem). A host the
run never reported -- the apply died or was interrupted before any record
existed -- keeps no entry and falls back to the unconditional Bundler removal.
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    ApplyReport,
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
    gem,
    op,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.roles import RubyVars, ruby
from reemote.roles.ruby import (
    FAMILIES,
    GEM_BIN,
    RUBYGEMS_PROFILE_PATH,
    development_group_for,
)

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# ``install_gems`` turns on the gem loop so the demonstration covers the full
# stream: a version-pinned system-scope gem (installed with escalation) and a
# bare user-scope gem (installed into the login user's own gem directory, the
# Ansible module's default, no escalation). Overrides use the model's bare field
# names -- the same names the inventory's ``ruby`` role mapping uses -- and win
# over it for every host.
RUBY_OVERRIDES = {
    "install_gems": [
        {"name": "rake", "version": "13.2.1", "user_install": False},
        "colorize",
    ],
}

# The variables the undo runs on: the model with this demo's call-site overrides
# folded in, so it removes exactly what the role was handed. ``packages``,
# ``rubygems_package`` and ``development_group`` stay ``None``, which is how the
# deploy resolves them too -- both passes read the same :data:`FAMILIES` answer.
_UNDO_VARS = RubyVars(**RUBY_OVERRIDES)

# Per host, the ``(gem name, user_install)`` pairs whose install the apply phase
# really sent. ``main`` fills this from the finished run just before the undo
# pass reads it; a host with no entry was never reported -- the apply raised or
# was interrupted before any record existed -- and its undo falls back to the
# unconditional Bundler removal, since nothing is known about what landed.
_GEMS_INSTALLED_BY_DEPLOY: dict[str, frozenset[tuple[str, bool]]] = {}


def deployed_gem_installs(report: ApplyReport) -> dict[str, frozenset[tuple[str, bool]]]:
    """Group the gems one finished apply really installed, per host.

    ``LogEntry.commands`` holds only the commands the driver executed, so a
    request that no-oped contributes nothing -- which is exactly the Enterprise
    Linux case the gate exists for: the ``rubygem-bundler`` RPM already ships
    Bundler, the role's own install line reports it present, and the undo must
    not queue a removal of it. ``GemInstallCommand.packages`` holds gem's own
    ``<pkg>`` or ``<pkg>:<version>`` install tokens -- the operation translates
    reemote's ``=`` pin into that spelling -- so the bare name is everything
    before the last ``:``. The scope flag rides alongside, since a name
    installed into the system store and into the login user's own directory is
    two different presences to hand back. Only the install direction is
    recorded: an upgrade (``latest=True``) acts on a gem the host already had.
    """
    pairs: dict[str, set[tuple[str, bool]]] = {}
    hosts: set[str] = set()
    for entry in report.log:
        # Every host the run reported gets an entry, even one that installed
        # nothing -- a missing key is how the undo spots a host it cannot explain.
        hosts.add(entry.host)
        for command in entry.commands:
            if isinstance(command, gem.GemInstallCommand):
                for package in command.packages:
                    name = package.rpartition(":")[0] or package
                    pairs.setdefault(entry.host, set()).add((name, command.user_install))
    return {host: frozenset(pairs.get(host, ())) for host in hosts}


def undo_ruby(host: Host) -> Generator[StageItem, Any]:
    """Hand everything the role installed back: profile, gems, group, packages.

    The guard and the barrier are the role's own -- an off-target family emits
    nothing, and the gem removals are planned only once ``gem`` provably exists,
    because each one reads the ``GemPackages`` fact while being planned. When the
    answer is no the packages are still handed back: the demo may have stopped
    after wave 0, and a removal of something absent is fact-gated to no line.
    Only the Bundler removal reads :data:`_GEMS_INSTALLED_BY_DEPLOY` too: unlike
    an ``install_gems`` entry, which only this role ever puts on the machine,
    Enterprise Linux and Ubuntu both ship Bundler as part of the
    ``ruby``/``rubygems`` package itself, so the role's own ``Install Bundler.``
    line often no-ops -- and a gem the apply never sent an install command for
    is not this run's to hand back, and ``gem uninstall`` refuses an RPM-owned
    copy besides. A host with no record was never reported at all, and its
    Bundler removal stays unconditional.
    """
    if host.family not in FAMILIES:
        return
    profile = FAMILIES[host.family]
    created = _GEMS_INSTALLED_BY_DEPLOY.get(host.name)
    yield op(
        files.file,
        name="Remove the RubyGems PATH profile",
        path=RUBYGEMS_PROFILE_PATH,
        present=False,
        sudo=True,
    )
    gem_bin = yield fact(files.FileExists, GEM_BIN)
    if gem_bin:
        # The install no-oped on a host whose distribution already ships Bundler
        # as an RPM/deb gem outside the store ``gem uninstall`` reaches: handing
        # it back is the package removal at the end of the stream's job, not
        # gem's, and asking gem for it outright only fails the teardown. A host
        # with no record at all (the apply died before any record) keeps the
        # unconditional removal.
        if _UNDO_VARS.install_bundler and (
            created is None or ("bundler", False) in created
        ):
            yield op(
                gem.packages,
                name="Remove Bundler.",
                packages=("bundler",),
                user_install=False,
                present=False,
                sudo=True,
            )
        for item in _UNDO_VARS.install_gems:
            yield op(
                gem.packages,
                name=f"Remove gem {item.name}.",
                packages=(item.name,),
                user_install=item.user_install,
                present=False,
                sudo=not item.user_install,
            )
    group = development_group_for(_UNDO_VARS, profile)
    if group:
        yield op(
            dnf.group,
            name=f"Remove the {group} package group.",
            group=group,
            present=False,
            sudo=True,
        )
    packages = (
        _UNDO_VARS.packages if _UNDO_VARS.packages is not None else profile.packages
    )
    rubygems_package = (
        _UNDO_VARS.rubygems_package
        if _UNDO_VARS.rubygems_package is not None
        else profile.rubygems_package
    )
    removal = (*packages, rubygems_package)
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Remove ruby, rubygems and the build dependencies.",
            packages=removal,
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Remove ruby, rubygems and the build dependencies.",
            packages=removal,
            present=False,
            sudo=True,
        )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run_waves(entries, undo_ruby)
    print(
        "\n== Undo pass: profile script, gems, group and the ruby packages "
        "removed =="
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
        # inventory's ruby role mappings, overlaid with the call-site overrides.
        # A rejected value raises here -- a pydantic ValidationError, which is a
        # ValueError -- not mid-run.
        vars_set = resolve_vars(RubyVars, "ruby", inventory, overrides=RUBY_OVERRIDES)
        # The role's whole task list: one per-host generator. A plain (non-async)
        # factory, so it is called, not awaited.
        deploy = ruby(vars_set)

        # Dry preview: the run plans wave 0 (both families' installs, the group
        # request on the dnf half, and the profile script) with real change
        # verdicts, then parks at the gem-binary barrier -- nothing is read and
        # nothing is applied. run_waves owns the hosts it materializes and
        # closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, parked at the barrier) ==")
        print(report.tree())

        # Real run: wave 0 provisions over SSH -- the family's ruby packages
        # (with the gated cache refresh on Ubuntu), the rubygems package, the
        # package group on the dnf half, and the profile script. The FileExists
        # barrier then closes the wave, reads the freshly landed ``gem``, and
        # the gem loop (Bundler, then one request per install_gems item) follows
        # in wave 1.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        # Arm the undo pass below with the gems this run really installed, so it
        # leaves a Bundler the base image already shipped -- an Enterprise Linux
        # ``rubygem-bundler`` RPM, say -- alone instead of handing back something
        # it never added.
        _GEMS_INSTALLED_BY_DEPLOY.update(deployed_gem_installs(report.merged()))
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
        # A rejected role variable (pydantic's ValidationError, a RoleVarsError
        # for an unknown key or the scoped-out install_from_source in the ruby
        # mapping, are all a ValueError). The deploy body raises nothing: the
        # barrier's answer only steers which requests follow.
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
        # converged, raised one of the errors above or was cut short between two
        # waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded ruby install on an otherwise clean run must fail the program,
        # a teardown hiccup on a failed run must not mask it.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
