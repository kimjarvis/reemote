# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``composer`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.composer`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``composer`` role mapping (``path``, ``version``, ``home_owner``,
   ``global_packages`` and the rest of the
   :class:`~reemote.roles.composer.ComposerVars` fields) is bound under the
   bare field names, and a
   bad value raises before any host is contacted. The one knob that is not a
   ``ComposerVars`` field, ``php_executable``, stays a top-level inventory key
   in ``host.extra`` and is read raw by the
   deploy body -- it is the image-wide PHP contract, not the composer role's.
   This script passes one call-site ``override`` so the
   global-require and ``$PATH`` halves are demonstrated; the library default for
   ``global_packages`` is the role's own empty list.
3. Build the deploy -- ``composer(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: its ``stat`` gate, its ``~/.composer`` home lookup, the
   control-side signature fetch and the installer/require actions are barriers
   *inside* the body, not separate ``run()`` calls. ``run_waves`` owns the host
   connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- the control-side
signature fetch is a per-host ``control`` barrier inside the body, not factory
IO -- so ``composer(vars_set)`` is *called*, not awaited.

Installing and running
----------------------

The role needs no extra: both templates (``auth.json`` and the ``$PATH`` entry)
are rendered with ``json.dumps`` and an f-string, so there is no Jinja2 and no
PyYAML. Run it with::

    uv run python examples/roles/composer.py

The signature and the installer are fetched **control-side**
(``files.fetch_url`` / ``files.download``), so the machine running this script --
not the target host -- needs egress to ``composer.github.io`` and
``getcomposer.org``. The target needs PHP >= 5.4 and ``git`` on its ``$PATH``
before the run, and -- for the demonstrated global-require step -- egress to
``packagist.org`` and ``github.com``, because that step is Composer itself
downloading on the host exactly as the Ansible role does.

The PHP half is the one prerequisite a bare host does not already carry (issue
#120 item 3: a fresh Ubuntu 26.04 has no ``php`` on the path, and the role's
installer run dies with ``php: command not found``), so ``deploy`` leads the
Ubuntu branch with an ``apt.packages`` request for the CLI plus the extensions
the demonstrated global package and Composer's own downloader need, exactly
like the ``nodejs`` example leads with ``npm``. ``phpunit/phpunit`` requires
``ext-dom``, ``ext-xmlwriter`` and ``ext-mbstring``, and the require action's
dist download goes through ``ZipDownloader``, which wants ``ext-zip`` or an
external ``unzip``/``7z`` -- and reports ``The zip extension and unzip/7z
commands are both missing`` even where ``unzip`` is installed, because it
resolves the fallback through the PHP process's own environment (issue #125
finding 19). ``php<series>-cli`` pulls only ``php<series>-common`` -- whose
ini set ships none of the four -- so the require action dies on
``phpunit/phpunit ... require ext-dom * -> it is missing from your system``,
or on the download above, unless
``php<series>-xml``, ``php<series>-mbstring`` and ``php<series>-zip`` land
beside the CLI; ``-zip`` is likewise in the archive for every release the php
role's table carries, and the Composer docs recommend it over the shell
fallback. The package names are *versioned*: the unversioned ``php-cli``
metapackage tracks whatever newest series the host's repositories advertise (a
third-party PHP repository on the demo hosts resolves it to a pre-release 8.6
build), while ``select_php_clis`` reads the release's own
series from the php role's Ubuntu table and names that -- ``php8.1-cli`` on
22.04, ``php8.3-cli`` on 24.04, ``php8.5-cli`` on 26.04, every one of them in the
archive. The name rides the entry as a top-level key beside the role's own raw
``php_executable``, which is what ``host.extra`` is for; a release the table does
not carry keeps the metapackage spelling, and the three extension names are
derived from whichever value won. Installing them is idempotent, so the request
plans no change on a converged host. ``git`` needs no such lead: every
Ubuntu host in the corpus ships it in its base install (measured December 2026),
and purging a general-purpose tool the demo did not own would leave the host
worse than it was found.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The preview is one wave deep, and
that wave is the prerequisite: the PHP CLI install is planned, then the run parks
at the role's ``FileExists`` stat gate on the composer binary (``barrier:
FileExists -> unknown until run``), fetching nothing and applying no request. A
converged rerun is the honest preview: run the whole program a second time and it
reports no change, because the CLI is already installed (so the lead plans no
change), the binary exists (so the whole installer half, the signature fetch
included, is skipped) and every configured package's ``vendor`` directory exists
(so no require action re-runs).

Hosts outside the ``"Ubuntu"`` family emit nothing at all -- the lead is a family
check and the role's own guard is its body's opening ``if``, so such a host
returns before its first ``yield`` and appears in no wave.

Undoing the demo
----------------

The role ships no removal variables -- ``global_packages`` empty would skip the
require loop, not reverse it -- so the undo takes the second route: it undoes the
actions. Like the apache example's restore pass, ``main`` ends with that pass in a
``finally``, so a failed or interrupted run tears the demo down too. The four
paths the role wrote are named by the role's own constants and helpers: the
``/etc/profile.d`` entry, the phar at ``composer_path``, and the two ``/tmp``
staging files (the installer download and the phar the role's ``mv`` equivalent
already consumes -- re-issuing its removal costs nothing and covers a run that
stopped between the action and the copy). The composer home itself cannot be
named statically: ``~/.composer`` is tilde-expanded against the gathered
``server.Home`` of ``home_owner``, so the undo reads the same fact the role does
and then removes the whole directory with ``files.directory(present=False)``
(``rm -rf``) -- the directory the role created, holding ``composer.json``, the
``vendor`` tree the ``global require`` action downloaded and ``auth.json``. Every
request is fact-gated, so a host the demo never touched plans nothing. The last
request pairs the prerequisite lead: the release's PHP CLI package and the three
extensions go back with the phar that needed them, under the same names the lead
installed -- a host whose PHP came from the ``php`` role's example instead is
that example's own business, and its teardown reinstalls nothing this pass can
strand.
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
    fact,
    files,
    gather_fact,
    op,
    resolve_vars,
    run_waves,
    server,
    validate_inventory,
)
from reemote.roles import ComposerVars, composer
from reemote.roles.composer import (
    INSTALLER_PATH,
    PHAR_PATH,
    PROFILE_PATH,
    resolve_home,
    resolve_settings,
)
from reemote.roles.php import UBUNTU_PHP_VERSIONS

# The one call-site override the demo passes: a global package, so both the
# require half and the ``$PATH`` entry are exercised. The library default for
# ``global_packages`` is the role's own empty list.
COMPOSER_OVERRIDES = {"global_packages": (("phpunit/phpunit", "@stable"),)}

# The variables the undo runs on: the model with this demo's call-site override
# folded in, so ``resolve_settings`` hands it the same phar path, home and
# package list the deploy resolved.
_UNDO_VARS = ComposerVars(**COMPOSER_OVERRIDES)

#: The entry key :func:`select_php_clis` writes the release's PHP CLI package
#: into, and the name ``php_cli_package`` falls back to when an entry carries no
#: value (an unreachable host, or a release the php role's table does not name).
#: It is a top-level inventory key rather than a ``composer`` role-mapping one for
#: the same reason ``php_executable`` is: it names no ``ComposerVars`` field, and
#: an unknown key inside the role mapping is a rejected typo.
PHP_CLI_KEY = "php_cli_package"
PHP_CLI_FALLBACK = "php-cli"

#: The extensions the demonstrated global package *and Composer's own dist
#: download* need besides the CLI, as suffixes of the release's own package
#: series. ``phpunit/phpunit`` requires ``ext-dom`` and ``ext-xmlwriter``, both
#: shipped by ``php<series>-xml``, and ``ext-mbstring``, shipped by
#: ``php<series>-mbstring``; the ``global require`` step fetches each dist
#: through ``ZipDownloader``, which without ``ext-zip`` falls back to an
#: external ``unzip``/``7z`` and aborts on a PHP process whose own environment
#: does not resolve it (issue #125 finding 19). None of them ride the CLI
#: package, whose only PHP dependency is ``php<series>-common``.
PHP_EXTENSION_SUFFIXES = ("-xml", "-mbstring", "-zip")


def php_cli_package(host: Host) -> str:
    """The PHP CLI package this host's release resolves to.

    Reads the gate's entry value out of ``host.extra`` -- the same raw channel the
    role reads its ``php_executable`` from -- so both the prerequisite install and
    its undo name one value from one source.
    """
    return host.extra.get(PHP_CLI_KEY) or PHP_CLI_FALLBACK


def php_prerequisite_packages(host: Host) -> tuple[str, ...]:
    """The PHP packages this demo's prerequisite lead installs and hands back.

    The CLI composer runs on, followed by the extensions the demonstrated global
    package and Composer's own dist download require. The extension names are
    derived from the same armed value :func:`php_cli_package` reads --
    ``php8.3-cli`` gives ``php8.3-xml``, ``php8.3-mbstring`` and ``php8.3-zip`` --
    so they always name the interpreter series the release resolved to, and a
    release the php role's table does not carry keeps the metapackage spelling
    (``php-xml``, ``php-mbstring``, ``php-zip``).
    """
    cli = php_cli_package(host)
    stem = cli.removesuffix("-cli")
    return (cli, *(f"{stem}{suffix}" for suffix in PHP_EXTENSION_SUFFIXES))


async def select_php_clis(
    entries: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[tuple[str, str]]]:
    """Inventory copies carrying the release's PHP CLI package name.

    Returns ``(armed, named)``. ``armed`` holds a copy of every entry; an Ubuntu
    host whose release the php role's :data:`~reemote.roles.php.UBUNTU_PHP_VERSIONS`
    table names carries ``<key>: php<series>-cli`` at the top level, which
    ``php_prerequisite_packages`` reads back -- and derives the extension names from
    -- on both the install and the removal. A release outside the table is left
    alone, so the metapackage spelling is used for it --
    which is what such a host's own default PHP is. ``named`` pairs each rewritten
    host with the name chosen, for the note ``main`` prints. The hosts this read
    builds are closed here: the deploy runs its own passes afterwards, and a
    pre-run fact read must not leave an idle SSH session behind.
    """
    ubuntu = [entry for entry in entries if entry.get("family") == "Ubuntu"]
    hosts = [Host.from_inventory(entry) for entry in ubuntu]
    try:
        distros = await gather_fact(hosts, server.LinuxDistribution)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    armed: list[dict[str, Any]] = []
    named: list[tuple[str, str]] = []
    for entry in entries:
        if entry.get("family") != "Ubuntu":
            armed.append(entry)
            continue
        info = distros.get(entry["host"]) or {}
        package = UBUNTU_PHP_VERSIONS.get(info.get("major"))
        if not package:
            armed.append(entry)
            continue
        package = f"php{package}-cli"
        armed.append({**entry, PHP_CLI_KEY: package})
        named.append((entry["host"], package))
    return armed, named


def undo_composer(host: Host) -> Generator[StageItem, Any]:
    """Remove every artifact the role left: phar, staging files, home, profile.

    The four fixed paths lead the stream -- they need no gathered state -- and
    the composer home follows the ``server.Home`` barrier, because the role
    expands ``~/.composer`` against the owner's home on the target. A host
    outside the family returns before its first ``yield``, exactly as the role
    does.
    """
    if host.family != "Ubuntu":
        return
    settings = resolve_settings(_UNDO_VARS, host)
    yield op(
        files.file,
        name="Remove the composer $PATH entry.",
        path=PROFILE_PATH,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the composer phar.",
        path=settings.composer_path,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the staged composer installer.",
        path=INSTALLER_PATH,
        present=False,
    )
    yield op(
        files.file,
        name="Remove the staged composer.phar.",
        path=PHAR_PATH,
        present=False,
        sudo=True,
    )
    home_base = yield fact(server.Home, user=settings.home_owner)
    yield op(
        files.directory,
        name="Remove the composer home.",
        path=resolve_home(settings.home_path, home_base),
        present=False,
        sudo=True,
    )
    yield op(
        apt.packages,
        name="Remove the PHP packages this demo installed.",
        packages=php_prerequisite_packages(host),
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the family the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if not entries:
        print("\n== Undo pass: no Ubuntu entries, nothing to hand back ==")
        return
    await run_waves(entries, undo_composer)
    print("\n== Undo pass: phar, staging files, composer home and profile removed ==")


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

        # The prerequisite gate (issue #120 item 3): the release's own PHP series
        # decides the CLI package name, per entry. Re-arming ``inventory`` with
        # the copies keeps every host -- only the entry key is added -- so the
        # undo finally below removes the name the lead installed.
        armed, named = await select_php_clis(inventory)
        if named:
            print("\n== The PHP CLI each Ubuntu host is given as a prerequisite ==")
            for host_name, package in named:
                print(f"{host_name}: {package}")
        inventory = armed

        # Resolve the role's variables before any host is contacted: the
        # inventory's composer role mapping over the model defaults. A rejected
        # value -- a relative path, a scoped-out branch, a malformed
        # package list -- or a key that names no field raises here, not
        # mid-run. The one override demonstrates the global-require and $PATH
        # halves; the library default for global_packages is the role's own [].
        vars_set = resolve_vars(
            ComposerVars,
            "composer",
            inventory,
            overrides=COMPOSER_OVERRIDES,
        )

        # The role's whole task list, embedded in a per-host generator that leads
        # the Ubuntu branch with the PHP CLI composer runs on plus the extensions
        # its demonstrated global package and its dist downloader require: a
        # bare host has no ``php`` on the path, so the role's installer command
        # fails before its first artifact lands, and one with only the CLI (or
        # no ``zip``) fails later, at the require action. The
        # names are the release's own series (see the docstring), already-installed
        # on a converged host, and the undo pass pairs them.
        def deploy(host: Host):
            if host.family == "Ubuntu":
                yield op(
                    apt.packages,
                    name="Ensure the PHP composer runs on is installed",
                    packages=php_prerequisite_packages(host),
                    sudo=True,
                )
            yield from composer(vars_set)(host)

        # Dry preview: one wave deep. That wave is the PHP CLI prerequisite --
        # planned, not applied -- and the run then parks at the role's first item,
        # the FileExists stat gate on the composer binary, so it reads no further
        # state and fetches nothing. run_waves owns the hosts it materializes and
        # closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH, each barrier closing its own wave. The wave count grows with
        # the configured package list -- one require action per missing package.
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
        # A rejected role variable (pydantic's ValidationError and a RoleVarsError
        # for an unknown key in the composer mapping are both a ValueError), or
        # the role body's
        # own hard error: an empty php_executable in host.extra, or a
        # home_owner whose home directory cannot be resolved on the
        # target. Each is raised before any request runs, so nothing is
        # half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including the
        # installer or a composer global require action that exited non-zero,
        # which the role raises as a CommandError from the barrier's own Result.
        # Print that message -- no traceback -- and exit non-zero so the failure
        # stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between two
        # waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded phar on an otherwise clean run must fail the program, a
        # teardown hiccup on a failed run must not mask it.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
