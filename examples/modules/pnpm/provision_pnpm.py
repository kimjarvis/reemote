# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision pnpm on the Ubuntu and RedHat demo hosts for the pnpm examples.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/pnpm/``. The pnpm
facts deliberately drop pyinfra's ``requires_command`` gate, so a missing client
raises ``CommandNotFoundError`` rather than answering quietly, and every
operation in the suite drives the ``pnpm`` binary itself. A host of either family
is handed over with neither the client nor the demo project the scripts act on,
so this helper supplies both. Its five steps are the reemote equivalent of::

    sudo dnf -y install nodejs npm        # RedHat; apt-get install nodejs on Ubuntu
    sudo npm install --global pnpm
    sudo sh -c '... write /usr/sbin/pnpm ...'   # only where sudo cannot see pnpm
    pnpm config set global-bin-dir ~/.local/bin   # only where pnpm has no answer
    sudo mkdir -p /opt/demo-pnpm-app            # plus its package.json

Step one is the npm examples' own helper: pnpm is distributed as an npm package,
so the runtime and the client have to exist before pnpm can be asked for at all.
Step two is the install the module's name promises -- ``npm.packages`` with the
``pnpm`` name, its default global scope made explicit, and ``latest`` so a host
carrying an old client is refreshed rather than left alone. Both are idempotent
on their package-manager fact, so a converged host plans no change and sends
nothing.

Step three is what that install leaves undone on Enterprise Linux, and it is the
reason the helper is more than one operation. Enterprise Linux sudo runs its
command with ``secure_path = /sbin:/bin:/usr/sbin:/usr/bin``, while npm's global
prefix is ``/usr/local`` -- so ``/usr/local/bin/pnpm`` is on the login user's
PATH and on no part of root's. Every privileged request in the suite
(``cd <project> && pnpm ...``) would then die with ``pnpm: command not found``
even though the client is installed, which is how the pnpm examples failed on a
bare AlmaLinux 10 host. The fix is a small exec wrapper inside ``secure_path``,
the same shape the ``lxd`` examples use for the snap binaries: an elevated
``Shell`` action writes
``exec "<npm global bin>/pnpm" "$@"`` to ``/usr/sbin/pnpm``, mode 755, guarded by
``command -v pnpm`` so the step is a no-op on a host whose sudo already finds the
client (Ubuntu's ``secure_path`` carries ``/usr/local/bin``, and its distro npm
installs into ``/usr/bin``). A symlink would not do: npm's own launcher shim
derives the package directory from the path it was invoked as, so a link from
``/usr/sbin`` would make it look for ``/usr/lib/node_modules/pnpm``. The action
ends with ``pnpm --version``, so a host where the client really is missing fails
here with a ``CommandError`` naming it, instead of confusingly later.

Step four answers a question the client asks only when it writes. pnpm reads and
lists its global tree for anyone, but refuses to add to it until the directory it
links the executables into is on ``PATH``, and on a host that has never run it that
directory is the ``~/.local/share/pnpm/bin`` no non-interactive session exports --
so ``pnpm --global add`` exits 1 with ``ERR_PNPM_GLOBAL_BIN_DIR_NOT_IN_PATH``.
The step is a second ``Shell`` action, deliberately unprivileged: pnpm's global
tree belongs to the login user, and a request elevated past it is refused outright
(``ERR_PNPM_SUDO_NOT_SUPPORTED``), which is why the examples that write globally
carry no ``sudo=True``. The command retargets the directory at the first ``PATH``
entry the user can actually write to -- their ``~/.local/bin`` on both demo
families -- and creates that directory on a host whose ``PATH`` holds nothing
writable, because making it is what puts it on the login shell's ``PATH``, and a
provisioning step that failed there would break the read-only examples too.
That is however the *login* shell's answer: the transport runs each command in a
non-login, non-interactive shell, which never reads ``~/.profile``, so on the
Ubuntu demo hosts the directory the step falls back to is still missing from the
``PATH`` the write runs with, and pnpm rechecks it on every ``--global add``.
:func:`pnpm_global_path` reads the configured directory back and puts it on the
``PATH`` of the requests that need it, which is why the global-write example is
the one script of the suite that carries an ``env`` on its operations.

Step five stages the project that ``pnpm.install``, ``pnpm.update``,
``pnpm.run`` and ``PnpmOutdated`` all act on. ``/opt/demo-pnpm-app`` is the path
those examples name, and a bare host has no ``/opt`` content at all, so the first
request creates the directory and the second installs
:data:`PROJECT_PACKAGE_JSON` into it. The manifest is deliberately small but
complete for the suite: one pinned, now-ancient dependency, so the outdated and
update examples see a real pending change instead of an empty answer, and a
``build`` script, so the run example executes something. Because the install is
idempotent on content, a run of ``pnpm.update`` that rewrote the version range is
put back by the next provisioning pass, which is what keeps the shared demo host
converged to the state the examples were written against.

The families are selected *before* any deploy runs, so no deploy carries a
``when`` guard: :func:`provision_pnpm` filters the inventory on ``family`` and
contacts only the Ubuntu and RedHat hosts. ``"Alpine"`` is deliberately absent --
the npm prerequisite it would need has no Alpine provisioner, and the pnpm
examples skip that family outright, so an Alpine entry is never connected here.
Within the Ubuntu half, one release is old enough to fail the install itself,
so :func:`provision_pnpm` also gates by release major before touching it and
returns a ``{host: reason}`` map of hosts it refused; the exported
:func:`drop_blocked` turns that map into ``== Skipped`` banners and a surviving
inventory, the corpus's capability-gate shape. Elevation is ``sudo``
throughout, which both supported families ship.

The module is importable (``from provision_pnpm import provision_pnpm``) and also
runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/pnpm/provision_pnpm.py

The basename is deliberately ``provision_pnpm.py`` rather than ``install.py`` or
``provision.py``: the flatpak, server, gem, lxd, go, cargo, npm and mysql example
directories already own those module names, and the offline example harness
imports every example in one process, where a reused basename would resolve
``from ... import`` against the wrong directory's cached helper.

``provision_npm`` is the npm examples' helper, so it sits in the ``npm`` example
directory beside this one, and both directories go on ``sys.path`` below. The
bare-name import convention the example suites share resolves purely from the
path: adding only this one let the import succeed under the offline harness,
which imports every example in a single process and has already put the npm
directory there, while a direct run of any pnpm example failed with
``ModuleNotFoundError``.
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
    Shell,
    files,
    gather_action,
    gather_fact,
    npm,
    op,
    run,
    server,
    validate_inventory,
)

# The npm provisioner lives in the sibling npm example directory, so both
# directories go on sys.path: ``import provision_npm`` has to resolve whether a
# pnpm example is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
_NPM_DIR = _HERE.parent / "npm"
for _dir in (_HERE, _NPM_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))
from provision_npm import provision_npm

# The families the pnpm suite reaches, and the only entries any step below
# contacts. Selection happens before a deploy, so no request needs a ``when``
# guard, and an Alpine entry is never materialized or connected.
PNPM_FAMILIES = ("Ubuntu", "RedHat")

# The oldest Ubuntu major release the pnpm client can be installed on. Ubuntu
# 22.04's archive Node is v12, and pnpm's postinstall loads ESM that uses
# optional chaining, which that Node's translator cannot parse: ``npm install
# -g pnpm`` dies on jammy with a ``SyntaxError`` before any example of the
# suite runs, while every newer lane takes the same install -- including
# CentOS 9's Node 16, where optional chaining parses fine. The guard is
# therefore by Ubuntu release major, the way ``provision_incus.py`` routes
# pre-noble hosts to a repository of their own; nothing in the ``pnpm`` module
# is broken on 22.04, it is the client distribution that cannot land there.
PNPM_UBUNTU_MIN_MAJOR = 24

# The npm package that provides the ``pnpm`` client the whole module drives. A
# module-level tuple, so the request kwargs stay hashable and identical in the
# prepare and apply phases.
PNPM_PACKAGES = ("pnpm",)

# The project directory the four project-scoped examples name. Root-owned, since
# their requests elevate.
PROJECT_DIRECTORY = "/opt/demo-pnpm-app"

# Where the demo manifest lands, and what ``pnpm outdated``/``install``/``run``
# read. ``files.install``'s elevated step creates this path's parent as well; the
# explicit directory request above names the shape the examples depend on.
PROJECT_MANIFEST = f"{PROJECT_DIRECTORY}/package.json"

# The demo project's manifest. One ancient pin, so ``PnpmOutdated`` reports a real
# pending change and ``pnpm.update`` has a command to yield, and one ``build``
# script, so ``pnpm.run`` has a script to run. A module-level string: the content
# is what ``FileContents`` compares, so it must be byte-identical in both deploy
# phases and across re-runs.
PROJECT_PACKAGE_JSON = (
    "{\n"
    '  "name": "reemote-pnpm-demo",\n'
    '  "version": "1.0.0",\n'
    '  "private": true,\n'
    '  "scripts": {\n'
    '    "build": "echo reemote-pnpm-demo-build"\n'
    "  },\n"
    '  "dependencies": {\n'
    '    "typescript": "5.0.4"\n'
    "  }\n"
    "}\n"
)

# The bring-up npm's global install leaves to the operator, in one elevated shell.
# ``command -v pnpm`` asks the question as root, in root's own ``secure_path``, so
# the wrapper is written only on the hosts that need it; ``$(npm prefix -g)`` is
# where the client was installed, resolved on the host rather than assumed here,
# and ``test -x`` fails loudly if it is not there. ``hash -r`` drops the shell's
# negative lookup so the final ``pnpm --version`` sees the wrapper it just wrote,
# and is what turns a host with no pnpm at all into a non-zero exit rather than a
# silent pass. The tools it names (command, npm, printf, chmod, hash) all sit
# inside sudo's ``secure_path``.
PNPM_PATH_COMMAND = (
    "sh -c 'set -e; "
    "if ! command -v pnpm >/dev/null 2>&1; then "
    'bin="$(npm prefix -g)/bin/pnpm"; '
    'test -x "$bin"; '
    'printf "%s\\n" "#!/bin/sh" "exec \\"$bin\\" \\"\\$@\\"" > /usr/sbin/pnpm; '
    "chmod 755 /usr/sbin/pnpm; "
    "hash -r 2>/dev/null || true; "
    "fi; "
    "pnpm --version >/dev/null'"
)

# Tells pnpm where to put the executables of globally installed packages, run
# unprivileged so the setting lands in the login user's own ``~/.npmrc``. pnpm
# refuses ``--global add`` when its global bin directory is not on ``PATH``
# (``ERR_PNPM_GLOBAL_BIN_DIR_NOT_IN_PATH``), and on a bare host it defaults to
# ``~/.local/share/pnpm/bin``, which nothing exports outside an interactive shell.
# The loop takes the first ``PATH`` entry the user can actually write to -- their
# ``~/.local/bin`` on both demo families -- rather than inventing a directory no
# shell looks in, and the comparison keeps the step a no-op once the setting is
# right. ``pnpm setup`` is not the alternative it looks like: it points the bin
# directory at a new ``PNPM_HOME`` and records the export in the shell rc files,
# which a non-interactive command run over SSH never reads. Where no ``PATH``
# entry is writable the step falls back to the conventional ``~/.local/bin`` and
# creates it -- creating the directory is what makes the login shell export it, and
# failing here would break the read-only examples along with the write. The
# non-login shell the transport actually runs gets no such export, which is what
# :data:`PNPM_GLOBAL_PATH_COMMAND` exists to close.
PNPM_GLOBAL_BIN_COMMAND = (
    "sh -c 'set -e; "
    "target=\"\"; "
    "IFS=:; "
    'for dir in $PATH; do '
    'if [ -d "$dir" ] && [ -w "$dir" ]; then target="$dir"; break; fi; '
    "done; "
    'if [ -z "$target" ]; then target="$HOME/.local/bin"; mkdir -p "$target"; fi; '
    'if [ "$(pnpm config get global-bin-dir)" != "$target" ]; then '
    'pnpm config set global-bin-dir "$target"; '
    "fi'"
)


# What the write requests have to run with. The command above can only retarget
# the tree at a ``PATH`` entry the user owns if one exists, and on the Ubuntu demo
# hosts none does, so the setting lands on a directory the non-login session does
# not export. pnpm reads the value back from ``~/.npmrc``, so the answer is read
# on the host rather than assumed here: where it names an existing directory it is
# prepended to the session ``PATH`` for the duration of one request, and where it
# does not -- no setting, or the untouched ``~/.local/share/pnpm/bin`` default --
# the command echoes the host's own ``PATH`` unchanged and pnpm's refusal, if it
# comes, stays visible.
PNPM_GLOBAL_PATH_COMMAND = (
    "sh -c 'd=\"$(pnpm config get global-bin-dir 2>/dev/null)\"; "
    "if [ -n \"$d\" ] && [ -d \"$d\" ]; then "
    'printf "%s:%s\\n" "$d" "$PATH"; '
    "else printf \"%s\\n\" \"$PATH\"; fi'"
)


def install_pnpm(host: Host) -> Generator[OperationRequest]:
    """Install pnpm itself with ``npm.packages``, globally and elevated.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. pnpm ships as an npm package, so this is the
    install step: ``npm.packages`` is idempotent on ``NpmPackages`` read over the
    same global scope, meaning a host that already carries pnpm plans no change
    and sends nothing. ``global_`` is the operation's default but is spelled out
    because it is the whole point -- a project-local install would put the client
    in one ``node_modules`` tree and leave the ``pnpm`` the module's commands and
    facts invoke unresolvable. ``latest`` refreshes an installed client beside
    installing a missing one, which is what keeps the demo hosts on a pnpm that
    still speaks the ``--format json`` and ``--package-import-method`` spellings
    the examples use. The global tree is root-owned, hence ``sudo=True``.
    """
    yield op(
        npm.packages,
        name="Install pnpm globally",
        packages=PNPM_PACKAGES,
        global_=True,
        latest=True,
        sudo=True,
    )


def stage_project(host: Host) -> Generator[OperationRequest]:
    """Create ``/opt/demo-pnpm-app`` and install its ``package.json``.

    The prerequisite the project-scoped examples assume: their commands are
    ``cd <directory> && pnpm ...``, so a host with no such directory fails before
    pnpm does anything. ``files.directory`` is idempotent on the ``FileExists``
    and ``File`` facts, so an existing project plans no change -- its
    ``node_modules`` and lockfile are left exactly as an earlier example run
    placed them. ``files.install`` spools the manifest to ``/tmp`` unprivileged
    and writes it with an elevated ``sh -c``, and is idempotent on content, so the
    host converges back to the pinned dependency the examples were written
    against even after ``pnpm.update`` rewrote the range. Both steps write under
    ``/opt``, which the login user does not own, hence ``sudo=True``.
    """
    yield op(
        files.directory,
        name="Create the demo pnpm project",
        path=PROJECT_DIRECTORY,
        mode="0755",
        sudo=True,
    )
    yield op(
        files.install,
        name="Install the demo project manifest",
        content=PROJECT_PACKAGE_JSON,
        dest=PROJECT_MANIFEST,
        mode="0644",
        sudo=True,
    )


async def _expose_pnpm_to_sudo(entries: list[dict[str, Any]]) -> None:
    """Write the ``/usr/sbin/pnpm`` wrapper on the hosts that need it.

    :data:`PNPM_PATH_COMMAND` rides a ``Shell`` *action*, not a deploy: it reads
    the host's own answer to ``command -v pnpm`` and ``npm prefix -g``, and a
    request generator that branched on host state would raise
    ``DeterminismError``. Between deploys that is allowed, so the helper awaits
    the install barrier first and fans this out afterwards. ``gather_action``
    re-connects (the deploys closed their hosts) and closes them again; a non-zero
    exit is raised as a ``CommandError`` naming the host, which is what surfaces a
    host with no pnpm at all instead of deferring the surprise to an example's
    first request.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=PNPM_PATH_COMMAND, sudo=True)
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name,
                f"sudo {PNPM_PATH_COMMAND}",
                result["exit_status"],
                result["stderr"],
            )


async def _set_global_bin_dir(entries: list[dict[str, Any]]) -> None:
    """Point pnpm's global bin directory at a ``PATH`` entry the user owns.

    The second thing a plain install does not do: pnpm will list and run its
    global tree happily but refuses to *add* to it until the directory for the
    executables it links is on ``PATH``, so ``pnpm_packages_op.py`` would fail on
    a freshly provisioned host with ``ERR_PNPM_GLOBAL_BIN_DIR_NOT_IN_PATH``. This
    is the login user's own setting, read and written as that user -- never
    elevated, because elevating it would configure root's tree while the examples
    address the user's. Like the wrapper step it rides an action between deploys,
    and a non-zero exit becomes a ``CommandError`` naming the host.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=PNPM_GLOBAL_BIN_COMMAND)
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name,
                PNPM_GLOBAL_BIN_COMMAND,
                result["exit_status"],
                result["stderr"],
            )


async def pnpm_global_path(inventory: list[dict[str, Any]]) -> dict[str, str]:
    """``{host: PATH}`` for the requests that write to pnpm's global tree.

    pnpm refuses ``--global add`` unless its configured global bin directory is on
    ``PATH``, and :func:`_set_global_bin_dir` can only point it at a writable
    ``PATH`` entry where one exists -- on the Ubuntu demo hosts it does not, so it
    falls back to a directory only the *login* shell exports. The examples run in a
    non-login shell, so the write carries its own ``PATH``: the constant
    :data:`PNPM_GLOBAL_PATH_COMMAND` reads the setting back on the host and echoes
    it prepended to the session ``PATH``, and an entry with nothing to add echoes
    the session ``PATH`` untouched. Values are resolved before the deploy, so the
    request sequence stays identical on every host and only the ``env`` text
    differs; a host the read could not reach is simply absent from the map, and the
    example then sends the request with the environment it was given.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        results = await gather_action(hosts, Shell, command=PNPM_GLOBAL_PATH_COMMAND)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    paths: dict[str, str] = {}
    for name, result in results.items():
        value = (result["stdout"] or "").strip()
        if result["exit_status"] == 0 and value:
            paths[name] = value
    return paths


async def _blocked_releases(entries: list[dict[str, Any]]) -> dict[str, str]:
    """``{host: reason}`` for Ubuntu entries older than :data:`PNPM_UBUNTU_MIN_MAJOR`.

    ``host.family`` reads ``"Ubuntu"`` on every release, so the guard cannot be
    a ``when`` predicate: the distribution major is gathered control-side from
    ``server.LinuxDistribution`` the way the incus provisioner splits its
    Ubuntu lane, across hosts built and closed here. A host whose major is
    missing or unparseable stays unblocked, the lane the supported demo
    releases are all on; RedHat entries are never blocked, since even the
    fleet's Node 16 installs pnpm fine.
    """
    ubuntu = [entry for entry in entries if entry.get("family") == "Ubuntu"]
    if not ubuntu:
        return {}
    hosts = [Host.from_inventory(entry) for entry in ubuntu]
    try:
        distros = await gather_fact(hosts, server.LinuxDistribution)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    blocked: dict[str, str] = {}
    for entry in ubuntu:
        major = (distros.get(entry["host"]) or {}).get("major")
        try:
            too_old = major is not None and int(major) < PNPM_UBUNTU_MIN_MAJOR
        except (TypeError, ValueError):
            too_old = False
        if too_old:
            blocked[entry["host"]] = (
                f"Ubuntu {major} cannot install pnpm: its archive Node "
                "cannot parse the client's installer"
            )
    return blocked


async def provision_pnpm(inventory: list[dict[str, Any]]) -> dict[str, str]:
    """Install pnpm on each provisionable Ubuntu and RedHat host and stage the project.

    The shared prerequisite every pnpm example awaits before its own logic, in
    five barriers: the npm helper's Node.js and npm install, the pnpm install
    deploy, the elevated PATH bring-up, the global bin directory setting, then the
    demo project. Before any of it the Ubuntu half is gated by release major
    through :func:`_blocked_releases`, because jammy's Node cannot even run
    pnpm's installer; the blocked entries are handed to no step and the helper
    returns their ``{host: reason}`` map -- empty on the demo fleet's newer
    lanes -- for the caller to report with :func:`drop_blocked`. The helper
    itself prints nothing; the caller (an example's ``main`` or this module's)
    owns the output.

    Filtering on ``family`` happens up front, so a host is contacted exactly once
    per step and only by tooling it has; with no provisionable Ubuntu or RedHat
    entry the helper does nothing at all. An unreachable host or a rejected sudo
    credential raises ``HostConnectionError`` / ``PrivilegeError``; a failed
    install or a client that stays unresolvable raises ``CommandError`` naming
    the host and the command.
    """
    eligible = [entry for entry in inventory if entry.get("family") in PNPM_FAMILIES]
    blocked = await _blocked_releases(eligible)
    provisionable = [entry for entry in eligible if entry["host"] not in blocked]
    if not provisionable:
        return blocked
    await provision_npm(provisionable)
    await run(provisionable, install_pnpm)
    await _expose_pnpm_to_sudo(provisionable)
    await _set_global_bin_dir(provisionable)
    await run(provisionable, stage_project)
    return blocked


def drop_blocked(
    inventory: list[dict[str, Any]], blocked: dict[str, str]
) -> list[dict[str, Any]]:
    """Print one ``== Skipped`` line per blocked host and return the survivors.

    The corpus's capability-gate report shape: a blocked release is announced,
    not failed, and the run proceeds on the hosts that can carry it.
    """
    survivors: list[dict[str, Any]] = []
    for entry in inventory:
        reason = blocked.get(entry["host"])
        if reason is None:
            survivors.append(entry)
        else:
            print(f"== Skipped ({entry['host']}): {reason} ==")
    return survivors


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in PNPM_FAMILIES
    ]
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to provision =="
        )
        return
    print(f"== Provisioning pnpm on the demo hosts: {', '.join(hosts)} ==")

    try:
        blocked = await provision_pnpm(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    drop_blocked(inventory, blocked)
    print("== pnpm ready (pnpm --version runs as the login user and under sudo) ==")


if __name__ == "__main__":
    asyncio.run(main())
