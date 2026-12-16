# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: drive every family's package manager with the same ``env`` value.

This is a *usage* example, not part of the library, and the real-transport
sibling of ``environment_apt_proxy.py``: where that one renders ``op(...,
env=...)`` against an in-memory ``SimulatedHost``, this one opens real SSH
connections and hands one environment to the package manager of every OS family
reemote supports -- ``apt.packages`` on Ubuntu, ``dnf.packages`` on the RedHat
family and ``apk.packages`` on Alpine -- from a single deploy.

The deploy branches on ``host.family``, which is static inventory data, so the
prepare and apply phases reach the same dispatch on every host: each branch
yields the family's own install request and, to undo itself, the family's own
removal request. A host of any other family plans nothing.

The environment is the same tuple of ``(key, value)`` pairs on every branch::

    INSTALL_ENV = (
        ("LC_ALL", "C"),
        ("REEMOTE_ENV_NOTE", "set through the env meta-parameter"),
    )

``LC_ALL=C`` is a genuinely effective variable -- apt, dnf and apk print their
messages in the C locale instead of the host's configured one, the classic
reason a script pins a command's environment. ``REEMOTE_ENV_NOTE`` has no
effect on the package managers; its value carries spaces, so the rendered
prefix shows the per-entry shell quoting every value goes through
(``REEMOTE_ENV_NOTE='set through the env meta-parameter'``). A mapping
(``{"LC_ALL": "C", ...}``) would normalize to the same pairs; the tuple is the
hashable spelling a module-level constant takes.

The prefix sits **innermost**, inside the escalator -- ``sudo env LC_ALL=C ...
apt-get ...`` on Ubuntu and the RedHat hosts, ``doas -n env LC_ALL=C ... apk
...`` on Alpine -- because ``sudo`` and ``doas`` reset the caller's environment
by policy, so a prefix applied outside the escalation would be dropped before
the package manager ran.

Each host's second request removes the package again and deliberately carries
**no** ``env``, so the log shows both directions: the install commands wear the
prefix, the removals do not, and a host the example installed ``tree`` on ends
as it started. The removal is fact-gated like every package operation, but it
is unconditional about *whose* package it removes, so on a host that already
had ``tree`` installed the example removes that pre-existing copy too. The
package is small and lives in every family's default repositories, so a demo
host converges with one request per direction.

No request carries a ``when`` guard: the deploy runs on every host the
inventory holds, one install and one removal per host. After the run, the
script reads each family's installed-package fact (``AptPackages``,
``DnfPackages``, ``ApkInstalledPackages``) on that family's hosts alone -- the
fact classes run their package manager's listing command, so mixing families in
one ``gather_fact`` would fail on the command's absence -- and asserts ``tree``
is gone everywhere.

This example assumes no supporting software: the package managers ship with the
OS. ``provision_environment.py`` -- the no-op bookend this script imports for
its ``inventory_parser`` -- brackets a directory sweep with ``--present True``
and ``--present False`` without contacting a host. This example does not
provision anything itself.

Run it with::

    uv run python examples/core/environment/environment_family_env.py --inventory inventory.json

``--check`` stops after the plan, which is read-only: the installed-package
facts are the only commands it sends.
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    ApkInstalledPackages,
    AptPackages,
    CommandError,
    DnfPackages,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    apk,
    apt,
    dnf,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# The environment provisioning helper sits beside this script; add its directory
# to sys.path so ``import provision_environment`` resolves whether the example
# is run by path or imported by the offline example harness. The helper is
# imported for its ``inventory_parser`` alone -- the provisioning action is a
# no-op bookend the example never calls.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_environment import inventory_parser

# The environment every install request carries. ``LC_ALL`` is real: apt, dnf
# and apk print their messages in the C locale when it is set. The note's value
# carries spaces, so the rendered prefix quotes it as one shell word -- the
# per-entry quoting every ``env`` value goes through. Written as a tuple of
# pairs rather than a dict: it is a module-level constant that ends up in a
# request, and a tuple is hashable without ``OperationRequest`` having to copy
# it. A mapping would normalize to the same pairs.
INSTALL_ENV = (
    ("LC_ALL", "C"),
    ("REEMOTE_ENV_NOTE", "set through the env meta-parameter"),
)

# The payload: small, present in every family's default repositories, and
# unlikely to be preinstalled on a demo host.
PACKAGE = "tree"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install ``tree`` with the demo environment, then remove it without one.

    The branch reads only static inventory data (``host.family``), so the
    prepare and apply phases reach the same dispatch. Each family yields its
    own install request carrying ``INSTALL_ENV`` and its own removal request
    carrying none -- the contrast the log shows, and the self-undo. The
    removal runs whenever the package is present: on a host that already had
    ``tree`` installed, it removes that pre-existing copy too.
    """
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Install tree with the demo environment",
            packages=(PACKAGE,),
            sudo=True,
            env=INSTALL_ENV,
        )
        yield op(
            apt.packages,
            name="Remove tree again (no environment)",
            packages=(PACKAGE,),
            present=False,
            sudo=True,
        )
    elif host.family == "RedHat":
        yield op(
            dnf.packages,
            name="Install tree with the demo environment",
            packages=(PACKAGE,),
            sudo=True,
            env=INSTALL_ENV,
        )
        yield op(
            dnf.packages,
            name="Remove tree again (no environment)",
            packages=(PACKAGE,),
            present=False,
            sudo=True,
        )
    elif host.family == "Alpine":
        yield op(
            apk.packages,
            name="Install tree with the demo environment",
            packages=(PACKAGE,),
            doas=True,
            env=INSTALL_ENV,
        )
        yield op(
            apk.packages,
            name="Remove tree again (no environment)",
            packages=(PACKAGE,),
            present=False,
            doas=True,
        )
    # A host of any other family plans nothing: the three package managers are
    # the families reemote's examples cover.


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(f"{entry['host']} ({entry['family']})" for entry in inventory))

        # --dry: prepare phase only. Facts are gathered over SSH (the package
        # managers' installed-package reads are read-only) so the plan reflects
        # each host's real pre-deployment state; no mutating command is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        # Real run: prepare, then apply in lockstep across hosts over SSH. The
        # install lands with the env prefix inside the escalator; the removal
        # that follows it re-reads the fact and carries no environment.
        _plans, report, hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        log = format_log(report)
        print(log)

        # Every install command wears the environment inside the escalator
        # (``sudo env ...``/``doas -n env ...``), and every removal wears none
        # -- the contrast the deploy is built to show. Which hosts ran an
        # install depends on what was already installed, so the check is
        # per-line rather than a count.
        for line in log.splitlines():
            stripped = line.strip()
            if not stripped.startswith("$"):
                continue
            if (
                "install tree" in stripped
                or "install -y tree" in stripped
                or "apk add tree" in stripped
            ):
                assert "env LC_ALL=C REEMOTE_ENV_NOTE=" in stripped, stripped
            if (
                "remove tree" in stripped
                or "remove -y tree" in stripped
                or "apk del tree" in stripped
            ):
                assert "REEMOTE_ENV_NOTE=" not in stripped, stripped

        # The removal converged on every family: read each family's
        # installed-package fact on that family's hosts alone -- the fact
        # classes run their package manager's listing command, so mixing
        # families in one gather_fact would fail on the command's absence.
        print("\n== Post-run package state ==")
        for family, fact in (
            ("Ubuntu", AptPackages),
            ("RedHat", DnfPackages),
            ("Alpine", ApkInstalledPackages),
        ):
            family_hosts = [host for host in hosts if host.family == family]
            if not family_hosts:
                continue
            installed = await gather_fact(family_hosts, fact)
            for name, entries in installed.items():
                assert not any(entry["name"] == PACKAGE for entry in entries), (
                    f"{name}: {PACKAGE} is still installed"
                )
            print(f"{family}: {PACKAGE} absent on {', '.join(sorted(installed))}")
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print it and exit
        # non-zero -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
