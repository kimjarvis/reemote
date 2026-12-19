# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: per-host roles selected by ``host.name``, ``host.family`` and ``host.tags``.

This is a *usage* example, not part of the library. It builds on
``composed_per_host_roles.py`` -- one deploy whose request sequence differs
per host -- and shows the same idea driven by the inventory's static
classifiers: a single ``deploy`` generator that branches on ``host.name``,
``host.family`` and ``host.tags`` to select which roles each machine gets.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``), validated up front with ``validate_inventory`` -- the same
file the other composition examples use -- and its hosts span three families:
two ``"RedHat"``, three ``"Ubuntu"`` and two ``"Alpine"``. Every one of them
gets real work. The classifiers here select
*which* manager, which escalation tool and which extra package a role uses -- not
*whether* the host takes part -- so the example runs on a mixed fleet instead of
guarding two thirds of it out.

Three static axes, three selection styles. ``host.family`` is a lookup: it picks the
package manager (``dnf``/``apt``/``apk``) and the escalation tool (``sudo`` on Ubuntu
and RedHat, the passwordless ``doas`` on the sudo-less Alpine hosts) inside every
role, and it is also one literal ``if`` -- the Alpine web role carries a second step,
because the Alpine ``nginx`` apk ships no init script. ``host.tags`` is an opt-in: it
pulls a host into the apt database role and the apk tooling role. ``host.name`` is a
pin: the backup role goes to a single machine, and ``main`` takes that machine from
the loaded roster rather than hard-coding a name a reader's fleet may not have. The
RedHat hosts carry neither tag, so they exercise the family and name axes only --
which is also what makes their sequence the shortest.

The rule that makes this safe is the one ``composed_per_host_roles.py``
states: never branch on a *mutable* fact inside a deploy body (the prepare and
apply phases would flatten differently and ``run_apply`` would raise
``DeterminismError``), but branching on **static** inventory data is fine.
``host.name``, ``host.family`` and ``host.tags`` all come from the inventory
entry and read identically in both phases, so ``deploy(host)`` produces the
same per-host sequence every time the driver re-invokes it -- even though the
sequences differ in length across hosts (a finished host simply idles at the
lockstep barrier while the others run their extra steps).

The roles are delegated with plain ``yield from`` -- the simplest composition,
needing no helper because nothing is renamed or elevated at the composition
site -- and each stays a standalone sub-deploy so it is independently reusable.

Unlike the other demonstrations, this one runs **entirely in memory** and opens
no SSH connection: it injects the test framework's ``SimulatedHost`` through
``run``'s ``host_factory`` argument, so the plan and the run log reflect a
simulated pre-deployment state rather than a real machine. That keeps the
example runnable anywhere, with nothing to point at your own hosts. ``SimulatedHost``
is test-framework scaffolding (it lives in ``tests/``, never in the library), so
the project root is added to ``sys.path`` to import it. Each family's package state
lives in its own seam -- ``packages`` for dnf, ``apt_packages`` for apt,
``apk_packages`` for apk -- and ``main`` pre-seeds ``nginx`` on every host but the
first of its family, so one plan shows both faces of the same role: a real install
on a clean machine and a no-op where nginx is already there.

Because every request lands on a ``SimulatedHost``, a run leaves no real host
state to undo -- there is no cleanup pass, unlike the directory's other
examples, and nothing here installs anything anywhere but this process's
memory.

Run it with::

    uv run python examples/core/composition/composed_family_tag_roles.py --inventory inventory.json

``--check`` stops after the plan; both runs here execute in memory either way,
so neither phase touches a host.
"""

import argparse
import asyncio
import copy
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    Host,
    InventoryError,
    OperationRequest,
    apk,
    apt,
    dnf,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# examples/core/composition/composed_family_tag_roles.py -> the
# project root, so ``tests`` is importable (running a script by path puts
# its own folder, not the root, on sys.path).
PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tests.simulated_host import SimulatedHost


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser for this example's inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


# The package manager per OS family, selected from the host's static
# ``family``: a host is never addressed by a manager it does not have.
PACKAGE_MODULES = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}

# The escalation tool per OS family: a stock Alpine image ships no ``sudo`` at
# all -- only a passwordless ``doas``.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The simulated package state per OS family: the ``SimulatedHost`` attribute the
# corresponding manager's fact reads, so the seeding and the final report are the
# same three lines for every family.
SEAM_ATTRS = {"Ubuntu": "apt_packages", "RedHat": "packages", "Alpine": "apk_packages"}

# The tag-selected roles, and the tag each one waits for. The tag names spell out
# the family they belong to, which is why the roles under them may name that
# family's manager and escalation tool directly instead of looking them up.
DATABASE_TAG = "ubuntu_host"
TOOLING_TAG = "apk_package_manager"
TAG_BY_FAMILY = {"Ubuntu": DATABASE_TAG, "Alpine": TOOLING_TAG}

# The host the backup role is pinned to, resolved from the roster by ``main``
# before either phase runs. Empty on import, so the offline harness -- which
# drives ``deploy`` on a stand-in host -- simply leaves that step out.
BACKUP_HOST = ""

# Simulated pre-deployment state per host name (test-framework data, NOT
# inventory): filled in by ``main`` for every host but the first of its family,
# which already has nginx. That is what makes the plan show both ``changed`` and
# ``no change`` for one and the same role.
INITIAL_STATE: dict[str, dict[str, object]] = {}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def simulated_factory(entry: dict) -> SimulatedHost:
    """``host_factory`` building SimulatedHosts with the seeded initial state.

    Injected into ``run`` in place of the default ``Host.from_inventory``, so
    the whole example executes against the in-memory stand-in and never opens
    an SSH connection. ``SimulatedHost.from_inventory`` maps the same
    ``tags`` keys a real ``Host`` does; the seeding only adds the
    simulated package/link state the facts read.
    """
    host = SimulatedHost.from_inventory(entry)
    # Deep-copy: send_command mutates the host's collections in place, which
    # must not leak back into the shared INITIAL_STATE fixture.
    for attr, value in INITIAL_STATE.get(host.name, {}).items():
        setattr(host, attr, copy.deepcopy(value))
    return host


def role_web(host: Host) -> Generator[OperationRequest]:
    """The web-server role, applied to every host in the fleet.

    The family decides *how* the role runs, not whether it does: the same nginx
    install goes out through ``dnf``, ``apt`` or ``apk`` with that family's
    escalation tool.
    """
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install nginx",
        packages=("nginx",),
        **privilege_kwargs(host.family),
    )
    # The family axis spelled as an ``if`` rather than a lookup: Alpine's nginx
    # apk is daemon-only, its OpenRC init script living in a separate
    # ``nginx-openrc`` subpackage, so only the Alpine hosts yield this second
    # step. ``host.family`` is static inventory data, so the longer Alpine
    # sequence is identical in both phases.
    if host.family == "Alpine":
        yield op(
            apk.packages,
            name="Install the nginx init script",
            packages=("nginx-openrc",),
            doas=True,
        )


def role_apk_tools(host: Host) -> Generator[OperationRequest]:
    """Extra tooling, applied to hosts tagged ``apk_package_manager`` (Alpine)."""
    yield op(
        apk.packages,
        name="Install apk tooling",
        packages=("strace", "tcpdump"),
        doas=True,
    )


def role_database(host: Host) -> Generator[OperationRequest]:
    """The database role, applied to every host tagged ``ubuntu_host``."""
    yield op(
        apt.packages,
        name="Install postgresql",
        packages=("postgresql",),
        sudo=True,
    )


def role_backup(host: Host) -> Generator[OperationRequest]:
    """Backup tooling for one named host, selected by ``host.name``."""
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install backup agent",
        packages=("rsync",),
        **privilege_kwargs(host.family),
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Compose per host from the inventory's static classifiers.

    Three independent branch kinds, all reading data that is identical in the
    prepare and apply phases: ``host.family`` chooses the manager, the
    escalation tool and the Alpine-only init-script step, ``host.tags`` opts a
    host into the ubuntu database role and the apk tooling role, and
    ``host.name`` pins the backup role to one machine. Because the branches are
    static, each host's request sequence is stable across phases and lockstep
    pairing holds even though the sequences differ in length.
    """
    yield from role_web(host)
    if DATABASE_TAG in host.tags:
        yield from role_database(host)
    if TOOLING_TAG in host.tags:
        yield from role_apk_tools(host)
    if host.name == BACKUP_HOST:
        yield from role_backup(host)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    global BACKUP_HOST
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason; no host is
        # contacted (the run is in memory), so there is no traceback to show.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))
    if not inventory:
        print("\nEmpty inventory; nothing to do.")
        return

    # The demo fleet's entries carry other tags, so the two tag-selected roles
    # are stamped onto the loaded roster here -- one host per family that owns a
    # tagged role -- to show the tag axis firing. A reader whose fleet is already
    # tagged by tier deletes this block and changes nothing else.
    stamped: list[str] = []
    tagged: set[str] = set()
    for entry in inventory:
        tag = TAG_BY_FAMILY.get(entry["family"])
        if tag is not None and entry["family"] not in tagged:
            entry.setdefault("tags", []).append(tag)
            tagged.add(entry["family"])
            stamped.append(f"{entry['host']}={tag}")
    print("\n== Seeded tags: " + ", ".join(stamped) + " ==")

    # The name axis works the same way: the pin follows the roster, so the demo
    # shows a single-host role on any fleet.
    BACKUP_HOST = inventory[0]["host"]
    print(f"== Backup host: {BACKUP_HOST} ==")

    # Seed the simulated state for every host but the first of its family, so the
    # web role plans a change on a clean machine and no change on its sibling.
    clean: set[str] = set()
    for entry in inventory:
        family = entry["family"]
        if family in clean:
            INITIAL_STATE[entry["host"]] = {SEAM_ATTRS[family]: {"nginx": [""]}}
        clean.add(family)

    # --dry: prepare phase only. The Alpine host plans two web steps and the
    # tagged hosts one extra role, while the pre-seeded siblings' installs are
    # already satisfied. Nothing is executed.
    plans, _, _hosts = await run(
        inventory, deploy, host_factory=simulated_factory, dry=True
    )
    print("\n== Plan (prepare phase, --dry) ==")
    print(format_plan(plans))

    if args.check:
        return

    # Apply phase: the SimulatedHost seam mutates in-memory state in lockstep.
    _plans, report, hosts = await run(inventory, deploy, host_factory=simulated_factory)
    print("\n== Run log (apply phase) ==")
    assert report is not None
    print(format_log(report))

    print("\n== Final simulated state ==")
    for host in hosts:
        assert isinstance(host, SimulatedHost)
        # Each family's packages live in its own manager's seam: dnf in
        # ``packages``, apt in ``apt_packages``, apk in ``apk_packages``.
        installed = sorted(getattr(host, SEAM_ATTRS[host.family]))
        print(f"{host.name}: tags={host.tags} packages={installed}")


if __name__ == "__main__":
    asyncio.run(main())
