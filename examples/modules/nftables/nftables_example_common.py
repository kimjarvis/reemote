# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory, provisioning, escalation and output for the nftables examples.

The namespace targets the families whose demo kernel carries ``nf_tables``; see
``NFTABLES_FAMILIES`` below. Both entry points apply that guard, so an example
run against the demo inventory reconciles a real ruleset on three hosts and
reports the fourth as skipped.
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
    apt,
    dnf,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# The escalator each family actually ships. Stock Alpine has no ``sudo`` binary
# (``command -v sudo`` is empty there, ``/usr/bin/doas`` is the configured
# escalator), so a literal ``sudo=True`` request dies on that host with exit 127
# before the ``nft`` command it wraps ever runs.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


# The package owning the ``nft`` binary the whole namespace drives. The name is
# identical on both supported families; the package manager is not. A module-level
# tuple so the provisioning request's kwargs stay hashable and identical in the
# two deploy phases, and the install is idempotent -- a host that already has
# ``nft`` (both demo families' baselines ship it) plans no change.
NFTABLES_PACKAGES = ("nftables",)

# The OS families this namespace reconciles. The demo Alpine host is skipped on
# purpose, and not because of its package manager: it runs Alpine's ``virt``
# kernel, which ships no ``nf_tables`` module (``modprobe nf_tables`` there is
# ``FATAL: Module nf_tables not found in directory /lib/modules/6.18.58-0-virt``),
# so ``nft`` cannot open its Netlink socket even as root --
# ``src/mnl.c:66: Unable to initialize Netlink socket: Protocol not supported``,
# exit 3. Installing ``nftables`` with ``apk`` therefore cannot make any request
# in this namespace converge; the guard below is what keeps the examples passing.
# An Alpine host booted on a kernel that does carry ``nf_tables`` needs only this
# tuple to change -- the escalator table above already speaks ``doas``.
NFTABLES_FAMILIES = ("Ubuntu", "RedHat")


def is_nftables_host(host: Host) -> bool:
    """``when`` guard: the host is in a family with a usable kernel.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows so
    both deploy phases reach the same eligibility decision.
    """
    return host.family in NFTABLES_FAMILIES


def install_nftables_apt(host: Host) -> Generator[OperationRequest]:
    """Install ``nftables`` (the ``nft`` binary) with ``apt.packages``."""
    yield op(
        apt.packages,
        name="Install nftables",
        packages=NFTABLES_PACKAGES,
        **privilege_kwargs(host.family),
    )


def install_nftables_dnf(host: Host) -> Generator[OperationRequest]:
    """Install ``nftables`` (the ``nft`` binary) with ``dnf.packages``."""
    yield op(
        dnf.packages,
        name="Install nftables",
        packages=NFTABLES_PACKAGES,
        **privilege_kwargs(host.family),
    )


# Each supported inventory family's provisioning step, so an example never assumes
# the host was handed with ``nft`` already installed.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_nftables_apt,
    "RedHat": install_nftables_dnf,
}


async def provision_nftables(inventory: list[dict[str, Any]]) -> None:
    """Install ``nft`` on every host of a family this module knows.

    The shared prerequisite of both helpers below: ``gather`` and ``run_example``
    await this before their own work, so an example on a bare host reads and
    reconciles a real ruleset instead of failing on ``nft: not found``. One
    ``run`` per family group, selected from static ``family`` data, so no host is
    contacted by a package manager it does not have. Families outside
    ``NFTABLES_FAMILIES`` have no provisioner and are left alone. Prints nothing
    -- the caller owns the output.
    """
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


def jsonable(value: Any) -> Any:
    """Convert tuple-keyed fact records into JSON-printable values."""
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return value


def load_inventory() -> list[dict[str, Any]]:
    """Read and validate the project-root inventory before connecting."""
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    return inventory


async def gather(fact: type, *args: Any, **kwargs: Any) -> None:
    """Install ``nft``, gather one fact on every eligible host, print it as JSON."""
    hosts: list[Host] = []
    try:
        inventory = load_inventory()
        await provision_nftables(inventory)
        # Apply the family guard before the fan-out: gather_fact has no ``when``
        # parameter of its own, so filtering the host list with the predicate is
        # the equivalent of the driver skipping a guarded request.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_nftables_host(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("== Skipped (guard is_nftables_host): " + ", ".join(skipped) + " ==")
        values = await gather_fact(hosts, fact, *args, **kwargs)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: {fact.__name__} ==")
        print(json.dumps(jsonable(values[host.name]), indent=2))


async def run_example(deploy: Callable[[Host], Any]) -> None:
    """Install ``nft`` if needed, plan and apply one deploy, print both phases.

    The whole inventory stays in play -- each example's own requests carry
    ``when=is_nftables_host``, so an ineligible host's slot renders as skipped in
    both the plan and the log instead of being dropped from it.
    """
    try:
        inventory = load_inventory()
        await provision_nftables(inventory)
        plans, _, _ = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        plans, report, _ = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
