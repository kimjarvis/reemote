# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory and preview/apply plumbing for the pam-u2f article examples.

The article runs across every family in the inventory: the PAM stack, the
``/etc/security`` config file and the ``pam_u2f`` package all exist on Ubuntu,
RedHat and Alpine, and the module's own install operation already dispatches
``apt-get``/``dnf``/``apk``. The single family boundary is the ``sshd`` restart
example, which drives a systemd unit that the OpenRC Alpine hosts do not have.

The PAM rows carry a second, per-host boundary. ``enable_pam_u2f_service`` refuses
to invent a missing ``/etc/pam.d/<service>``, and a rule naming a module the host
does not have denies login rather than protecting it, so :func:`execute` takes the
services a row protects and reads ``FileExists`` and ``PamU2fInstalled`` for them
ahead of the preview. The two ``can_protect_*`` guards turn those snapshots into
``when=`` predicates: a host that cannot carry the rule plans
``[skipped: when guard can_protect_sudo]`` instead of failing the batch for the
hosts that can. Nothing is installed on the side -- installing here would be the
``install_u2f`` row's job, run without the operator asking for it.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path

from reemote import (
    ApplyReport,
    CommandError,
    FileExists,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PamU2fInstalled,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
    run,
    validate_inventory,
)

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"
Deploy = Callable[[Host], Generator[OperationRequest]]

# Where the PAM service files live, spelled once so the probe and the requests
# name the same path the operation derives from ``service``/``pam_dir``.
PAM_DIR = "/etc/pam.d"

# Whether ``/etc/pam.d/<service>`` exists on each host, and whether ``pam_u2f.so``
# is installed, filled by :func:`capture_services` ahead of any deploy. The guards
# read only these static snapshots, so their prepare and apply answers agree, and
# offline both are empty -- the harness then plans the request as skipped.
SERVICE_FILES: dict[str, dict[str, bool]] = {}
MODULE: dict[str, bool] = {}

# The escalation tool per OS family: every managed file is root-owned, so each
# request elevates, but a stock Alpine image ships no sudo -- only a
# passwordless doas -- so the sudo-only spelling is not portable.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` combines ``sudo``, ``su`` and ``doas`` in the fixed order doas then
    sudo then su, so exactly one is ever set here; an unknown family falls back
    to ``sudo``. The run-as user and any password stay in the inventory.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def _load_inventory() -> list[dict]:
    inventory = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    # Every family takes part -- nothing is filtered out by family here.
    # An empty inventory is a valid no-op.
    return inventory


INVENTORY = _load_inventory()


def is_systemd_host(host: Host) -> bool:
    """``systemd.service`` drives a real unit only on the systemd families.

    The OpenRC Alpine hosts manage sshd through ``rc-service`` instead, so the
    restart example skips them -- a capability block, not a missing package.
    """
    return host.family != "Alpine"


def _protected(host: Host, service: str) -> bool:
    """Both snapshots say this host can carry a ``pam_u2f`` rule for ``service``.

    ``is True`` rather than plain truthiness, so a host the probe never reached --
    an offline run, or one added to the inventory after the capture -- reads as
    unready and is skipped rather than sent.
    """
    return (
        SERVICE_FILES.get(service, {}).get(host.name) is True
        and MODULE.get(host.name) is True
    )


def can_protect_sudo(host: Host) -> bool:
    """``when`` guard: the host has ``/etc/pam.d/sudo`` and the ``pam_u2f`` module.

    Reads only the static snapshots :func:`capture_services` filled -- never a
    mutable fact at request time -- and stays a stable module-level function, the
    two rules that keep the guard's answer identical in both deploy phases.
    """
    return _protected(host, "sudo")


def can_protect_sshd(host: Host) -> bool:
    """``when`` guard: the host has ``/etc/pam.d/sshd`` and the ``pam_u2f`` module.

    The sshd twin of :func:`can_protect_sudo`, with the same snapshot-only, stable
    module-level contract.
    """
    return _protected(host, "sshd")


async def capture_services(services: tuple[str, ...]) -> None:
    """Probe the host state the PAM rows refuse to guess at, before planning.

    Two read-only facts per host: whether ``/etc/pam.d/<service>`` exists for each
    service the row protects, and whether ``pam_u2f.so`` is installed. Both have
    to be answered before the request is built rather than inside it -- the
    operation raises ``OperationError`` on a missing service file, because
    inventing one is how a host gets locked out, and PAM treats a module it cannot
    load as a failure, so an ``auth required`` line naming an absent module denies
    logins. The answers land in the module-level snapshots the ``can_protect_*``
    guards read, and are printed per host and per reason so a skip is visible in
    the run log rather than inferred from its absence. Fresh ``Host`` objects on
    connections this function owns and closes in its ``finally``; the whole
    inventory is probed, including hosts no request will reach.
    """
    if not INVENTORY:
        return
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        for service in services:
            SERVICE_FILES[service] = await gather_fact(
                hosts, FileExists, f"{PAM_DIR}/{service}"
            )
        MODULE.update(await gather_fact(hosts, PamU2fInstalled))
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    print(f"== pam_u2f.so installed, {PAM_DIR}/<service> exists (the when guards) ==")
    print(
        json.dumps(
            {
                name: {
                    "module": MODULE.get(name, False),
                    **{
                        service: SERVICE_FILES.get(service, {}).get(name, False)
                        for service in services
                    },
                }
                for name in sorted(entry["host"] for entry in INVENTORY)
            },
            indent=2,
        )
    )
    unready = sorted(name for name in MODULE if not MODULE[name])
    if unready:
        print("== Skipped (no pam_u2f.so): " + ", ".join(unready) + " ==")
    for service in services:
        missing = sorted(
            name
            for name, found in SERVICE_FILES.get(service, {}).items()
            if not found
        )
        if missing:
            print(
                f"== Skipped (no {PAM_DIR}/{service}): " + ", ".join(missing) + " =="
            )


def parse_apply_flag(description: str, argv: list[str] | None = None) -> bool:
    """Parse the explicit opt-in to mutating the real inventory hosts."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="apply the previewed changes (default: preview only)",
    )
    return parser.parse_args(argv).apply


async def execute(
    deploy: Deploy, *, apply_changes: bool, protects: tuple[str, ...] = ()
) -> ApplyReport | None:
    """Preview over SSH, then apply only when explicitly requested.

    ``protects`` names the PAM services whose requests carry a ``can_protect_*``
    guard; the snapshots behind those guards are filled here, ahead of the
    preview, so the plan already shows each host's skip and the apply phase agrees
    with it. A row that touches no PAM service passes nothing and probes nothing.
    """
    try:
        print("== Inventory (Ubuntu, RedHat and Alpine hosts) ==")
        print(
            ", ".join(
                f"{entry['host']} ({entry['family']})" for entry in INVENTORY
            )
        )

        if not INVENTORY:
            print("\nNo hosts in the inventory; nothing to do.")
            return None
        if protects:
            await capture_services(protects)
        plans, report, _hosts = await run(INVENTORY, deploy, dry=True)
        print("\n== Plan (prepare phase, read-only) ==")
        print(format_plan(plans))
        assert report is None

        if not apply_changes:
            print("\nPreview only; pass --apply to change the host.")
            return None

        _plans, report, _hosts = await run(INVENTORY, deploy)
        print("\n== Applied ==")
        assert report is not None
        print(format_log(report, show_commands=True))
        return report
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
