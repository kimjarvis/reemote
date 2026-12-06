# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision Ruff (and the uv it installs through) on the demo hosts before the ruff examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/ruff/``: the reemote
``ruff`` namespace drives the ``ruff`` command line (``ruff check``, ``ruff
format``, ``ruff --version``, ...) and, for ``ruff.installed``, an installer such
as ``uv`` -- but it never installs either tool itself. Because every fact command
is bare ``ruff ...`` (or a ``command -v ruff`` probe), a host without the binary
exits 127 and the gather or operation raises ``CommandNotFoundError``. The demo
hosts ship no Ruff in apt, dnf or apk, so this helper first makes ``uv`` available
and then installs Ruff with it, so the examples demonstrate the real
``ruff check``/``ruff format`` reading and the ``uv tool install ruff`` path.

Provisioning is the reemote equivalent of these shell commands::

    sudo snap install astral-uv --classic    # Ubuntu, RedHat (with snapd bring-up)
    doas apk add uv                          # Alpine
    uv tool install ruff                     # every family, unprivileged

with the same snapd bring-up ahead of the snap on Enterprise Linux that the ``uv``
examples use (a bare EL9/EL10 host ships no snap client, so EPEL's ``snapd`` RPM
is installed and the units enabled first). Each step is a real, idempotent
operation: the uv snaps/apk and ``ruff.installed`` all report no change on a host
that already carries the tool, so a converged host sends nothing.

Ruff is installed *unprivileged* through :func:`install_ruff`, which yields
``ruff.installed(version=RUFF_VERSION, installer="uv")`` -- ``uv tool`` puts the
``ruff`` executable in the connecting user's ``~/.local/bin``. That directory is
on the login PATH of the RedHat hosts but not on the non-login PATH an SSH exec
command sees on the Ubuntu and Alpine demo hosts, where a bare ``ruff check``
would otherwise still exit 127 after a successful install; :func:`_link_ruff_on_path`
makes the binary resolve system-wide with one guarded symlink per family. The
uv installs, by contrast, are root jobs (the snap writes root-owned system
state; the apk needs the escalator), which is why provisioning runs first, as
the examples' own deploy would if it managed the tool.

The three uv deploys carry no ``when`` guard -- the family is selected *before*
the deploy runs, because each half needs its own package manager and its own
escalator (the Alpine host has no ``sudo``). ``provision_ruff`` groups the
inventory by ``family``, brings snapd up on RedHat, installs uv per family, and
then runs the ruff install over every host it provisioned. An unknown family is
left alone entirely, so a bare-ruff request is never sent to a host with no uv.

Where a real application points ``PATHS`` at its own tree, the demo hosts carry
no Python sources, so a bare ``ruff check src`` would exit with an ``E902``
input/output error rather than a lint result. After the tool is in place
:func:`_seed_demo_tree` therefore drops two modules in the connecting user's home
(relative to the login directory, exactly where the ruff examples' relative
``PATHS`` resolve). Ruff's *default* rule set includes the isort ``I`` group, so an
unsorted import is a plain-``ruff check`` finding just as much as a ``ruff fix``
one -- the read-only gate and the fixer cannot share a path. ``src/reemote_demo.py``
is lint-clean under the default rules (sorted, fully-used imports) but deliberately
unformatted (single quotes, padded calls), so ``ruff_check.py`` over ``src`` plans no
command while ``ruff_format.py`` over ``src`` has a real rewrite to converge on.
``src_demo/fixable.py`` carries the fixable ``F401``/``I001`` findings that only
``ruff_fix.py`` and ``ruff_check_issues.py`` address, so those two demonstrate a real
fix and a populated diagnostics listing without ever entering the check path.

The module is importable (``from provision_ruff import provision_ruff``) and also
runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/ruff/provision_ruff.py

The basename is deliberately ``provision_ruff`` rather than ``provision.py``: the
server example directory owns that module name, and the offline example harness
imports every example in one process, where a reused basename would resolve
``from ... import`` against the wrong directory's cached helper. The helper is
self-contained (it does not import the ``uv`` directory's ``provision_uv``) for the
same reason: the harness re-imports each example with only its own directory on
``sys.path``, so a cross-directory helper import would not resolve.
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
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
    apk,
    dnf,
    gather_action,
    op,
    ruff,
    run,
    snap,
    validate_inventory,
)

# The pinned Ruff the examples operate on. ``ruff.installed`` is idempotent on the
# installed-ruff version fact, so a host already carrying this release sends no
# install command. Module-level so the request kwargs stay hashable and identical
# across the prepare and apply phases.
RUFF_VERSION = "0.17.2"

# The one Snap Store publication that puts ``uv`` on the PATH on both
# snap-equipped families (Astral ships it as ``astral-uv``, classic confinement).
UV_SNAPS = ("astral-uv",)

# The Alpine community apk that owns ``/usr/bin/uv``.
UV_PACKAGES = ("uv",)

# The EPEL repository-release package and the ``snapd`` client it supplies,
# installed on Enterprise Linux before the uv snap.
EPEL_PACKAGES = ("epel-release",)
SNAPD_PACKAGES = ("snapd",)

# Where the snapd RPM puts its snaps' application binaries -- outside sudo's
# ``secure_path`` on Enterprise Linux, which is why the ``uv`` wrapper exists.
SNAP_BIN_DIR = "/var/lib/snapd/snap/bin"

# Two seeded trees, split because Ruff 0.17.2's *default* rules already include the
# isort ``I`` group: an unsorted import is a plain ``ruff check`` finding as much as
# a ``ruff fix`` one, so the check gate and the fixer cannot read the same path.
# ``src/reemote_demo.py`` (below) is lint-clean under the default rules -- sorted,
# fully-used imports -- but deliberately unformatted (a single-quoted string, padded
# calls), so ``ruff check src`` reports nothing while ``ruff format src`` has a real
# rewrite. Both files are written relative to the connecting user's login directory,
# where each example's relative ``PATHS`` resolves.
DEMO_SOURCE = '''\
"""A demo module seeded by ``provision_ruff``: lint-clean, but not formatted."""

import json
import os

SEPARATOR = '/'


def list_paths(folder):
    return os.listdir( folder )


def as_text(value):
    return json.dumps( value )
'''

# The fixable fixture, in a *separate* ``src_demo`` tree so it never enters the
# ``ruff_check.py`` path. An unused ``sys`` import (``F401``) and an unsorted import
# block (``I001``) give ``ruff_fix.py`` a safe fix to apply and re-converge on, and
# give ``ruff_check_issues.py`` a populated diagnostics array to print.
FIXABLE_SOURCE = '''\
"""A demo module seeded by ``provision_ruff``: carries fixable findings."""

import os
import sys
import json


def combine(values):
    return json.dumps(values)


def names(folder):
    return os.listdir(folder)
'''

# The unprivileged seed action: ``cat >`` two here-documents into ``src/`` and
# ``src_demo/`` relative to the login directory (SSH exec's working directory).
# ``mkdir -p`` and the ``>`` truncation make it a no-op-preserving overwrite on a
# re-run, so the examples always start from the same known trees regardless of what
# the previous example's ``ruff fix``/``ruff format`` mutated. The quoted ``'PY'``
# delimiters suppress any shell expansion of the content's dollar signs and quotes.
SEED_DEMO_COMMAND = (
    "mkdir -p src src_demo\n"
    "cat > src/reemote_demo.py <<'PY'\n"
    f"{DEMO_SOURCE}"
    "PY\n"
    "cat > src_demo/fixable.py <<'PY'\n"
    f"{FIXABLE_SOURCE}"
    "PY\n"
)

# The system-PATH visibility step, per family escalator (``sudo`` on Ubuntu and
# RedHat, passwordless ``doas -n`` on Alpine, which ships no sudo). Written as
# one *unprivileged* shell line that embeds its own escalation: the ``command
# -v`` guard makes the whole step a no-op where the bare command already
# resolves (the RedHat login PATH carries ``~/.local/bin``; a converged host
# carries the link), and expanding ``$HOME`` in the invoking, unprivileged
# shell before ``sudo``/``doas`` runs ``ln`` keeps the link target the
# connecting user's uv tool bin rather than root's.
PATH_LINK_COMMANDS = {
    family: (
        "command -v ruff >/dev/null 2>&1 || "
        f"{esc} ln -sf \"$HOME/.local/share/uv/tools/ruff/bin/ruff\" /usr/local/bin/ruff"
    )
    for family, esc in (("Ubuntu", "sudo"), ("RedHat", "sudo"), ("Alpine", "doas -n"))
}

# The RedHat snapd bring-up in one elevated shell: enable the units, link
# ``/snap`` and drop a ``/usr/sbin/uv`` exec wrapper into sudo's ``secure_path``.
# Each step is self-guarding so a re-run is a no-op.
SNAP_SETUP_COMMAND = (
    "sh -c 'set -e; "
    "systemctl enable --now snapd snapd.socket; "
    "[ -L /snap ] || ln -s /var/lib/snapd/snap /snap; "
    '[ -x "/usr/sbin/uv" ] || printf "%s\\n" "#!/bin/sh" '
    f'"exec {SNAP_BIN_DIR}/uv \\"\\$@\\"" > /usr/sbin/uv; '
    "chmod 755 /usr/sbin/uv'"
)


def install_uv_snap(host: Host) -> Generator[OperationRequest]:
    """Install the uv snap with ``snap.package`` (Ubuntu and RedHat).

    Idempotent on the ``SnapPackages`` fact; writes system state, so the request
    is flagged ``sudo=True``. Branch-free, so the sequence is identical in both
    phases.
    """
    yield op(
        snap.package,
        name="Install uv",
        packages=UV_SNAPS,
        classic=True,
        sudo=True,
    )


def install_uv_apk(host: Host) -> Generator[OperationRequest]:
    """Install uv with ``apk.packages`` (Alpine, which has no ``sudo``).

    Idempotent on ``ApkInstalledPackages``; the request is flagged ``doas=True``
    and the driver runs the passwordless ``doas -n apk add uv`` its doas config
    allows.
    """
    yield op(
        apk.packages,
        name="Install uv",
        packages=UV_PACKAGES,
        doas=True,
    )


def install_snapd_dnf(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL and install the snap client -- the RedHat pre-snap step.

    Two ordered ``dnf.packages`` requests (the ``snapd`` RPM lives in EPEL, which
    a bare EL host does not enable); each is idempotent, and the separate requests
    let the second ``dnf`` run read the repository file the first installed. Both
    write the root-owned rpm database, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
    )
    yield op(
        dnf.packages,
        name="Install snapd",
        packages=SNAPD_PACKAGES,
        sudo=True,
    )


def install_ruff(host: Host) -> Generator[OperationRequest]:
    """Install Ruff through uv with ``ruff.installed``.

    The unprivileged tail every ruff example depends on: ``uv tool install ruff``
    drops the ``ruff`` binary into the connecting user's ``~/.local/bin`` (on the
    login PATH), which is where the facts and operations look for it. No
    ``sudo``/``doas`` flag -- ``uv tool`` manages the user's own tool directory.
    Idempotent on the installed-ruff version fact, so a converged host sends
    nothing.
    """
    yield op(
        ruff.installed,
        name="Install ruff",
        version=RUFF_VERSION,
        installer="uv",
    )


# Each inventory family's uv-provisioning deploy -- its package manager, its
# uv-providing package and its escalator. The two snap families share the deploy;
# only Alpine swaps the apk for it. RedHat runs a snapd bring-up ahead of it.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_uv_snap,
    "RedHat": install_uv_snap,
    "Alpine": install_uv_apk,
}


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    ``gather_action`` re-connects (each deploy closed its hosts) and closes them
    again when it finishes, so fresh ``Host`` objects are built here. An action's
    exit status is data, so a non-zero result is raised as a ``CommandError``
    naming the host and the elevated command.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=command, sudo=True)
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name,
                f"sudo {command}",
                result["exit_status"],
                result["stderr"],
            )


async def _link_ruff_on_path(entries: list[dict[str, Any]]) -> None:
    """Symlink the uv tool binary into ``/usr/local/bin`` where PATH lacks it.

    The visibility tail after :func:`install_ruff`: run per family group (the
    escalator is spelled into the command, so the guard tests the *connecting
    user's* PATH), each group through one ``gather_action`` of unprivileged
    ``Shell`` requests. Fresh ``Host`` objects are built and closed per group,
    mirroring :func:`_seed_demo_tree`; a non-zero exit is raised as a
    ``CommandError`` naming the host and the command.
    """
    for family, command in PATH_LINK_COMMANDS.items():
        group = [entry for entry in entries if entry.get("family") == family]
        if not group:
            continue
        hosts = [Host.from_inventory(entry) for entry in group]
        try:
            results = await gather_action(hosts, Shell, command=command)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name, command, result["exit_status"], result["stderr"]
                )


async def _seed_demo_tree(entries: list[dict[str, Any]]) -> None:
    """Write the demo ``src/reemote_demo.py`` into each host's home directory.

    An unprivileged ``Shell`` action (no ``sudo``): the tree must belong to the
    connecting user, since the ruff operations run as that user and ``ruff
    format``/``ruff fix`` rewrite the files in place. Fresh ``Host`` objects are
    built and closed here, mirroring :func:`_run_shell`; a non-zero exit is
    raised as a ``CommandError`` naming the host and the seed command.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=SEED_DEMO_COMMAND)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name,
                SEED_DEMO_COMMAND,
                result["exit_status"],
                result["stderr"],
            )


async def provision_ruff(inventory: list[dict[str, Any]]) -> None:
    """Install uv, then Ruff, on every host of the three supported families.

    The shared prerequisite the ruff examples await before their own logic. On
    RedHat snapd is brought up first (the EPEL ``snapd`` install, then the
    elevated snap setup action), then uv is installed per family from
    :data:`PROVISIONERS` -- one ``run`` per family, so no host is contacted by a
    package manager it does not have. Once a host carries uv, the
    :func:`install_ruff` deploy installs Ruff into the user's tool bin. An
    entry of an unknown family is skipped entirely, so a bare-ruff request is
    never sent to a host with no uv. Returns nothing and prints nothing; the
    caller owns the output.

    An unreachable host or a rejected escalation raises ``HostConnectionError`` /
    ``PrivilegeError``; a failed install raises ``CommandError`` naming the host
    and the command.
    """
    provisioned: list[dict[str, Any]] = []

    # RedHat: bring snapd up from EPEL before the uv snap can install.
    redhat = [entry for entry in inventory if entry.get("family") == "RedHat"]
    if redhat:
        await run(redhat, install_snapd_dnf)
        await _run_shell(redhat, SNAP_SETUP_COMMAND)
        await run(redhat, install_uv_snap)
        provisioned.extend(redhat)

    # Ubuntu (ships snapd) and Alpine: the uv package itself, one run per family.
    for family, deploy in PROVISIONERS.items():
        if family == "RedHat":
            continue
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)
            provisioned.extend(entries)

    # Every host that now has uv: install Ruff into the user's tool bin.
    if provisioned:
        await run(provisioned, install_ruff)
        # ...make the user-level binary resolve on the non-login PATH the fact
        # commands and operations use (Ubuntu/Alpine lack ~/.local/bin there).
        await _link_ruff_on_path(provisioned)
        # ...then seed the demo source tree the examples lint/format/fix, so a
        # relative PATHS=("src",) resolves instead of erroring with E902.
        await _seed_demo_tree(provisioned)


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    provisioned = False
    for family in PROVISIONERS:
        hosts = [entry["host"] for entry in inventory if entry.get("family") == family]
        if not hosts:
            continue
        provisioned = True
        print(f"== Provisioning ruff on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to provision =="
        )
        return

    try:
        await provision_ruff(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== ruff ready (ruff --version runs on the login user's PATH) ==")


if __name__ == "__main__":
    asyncio.run(main())
