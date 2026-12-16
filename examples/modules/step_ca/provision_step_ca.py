# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the Smallstep binaries for the step_ca examples.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for the example scripts in this directory:
the reemote ``step_ca`` namespace drives the ``step`` and ``step-ca`` command
lines (``step certificate inspect``, ``step ca init``, ``step-ca --version``,
...) and deliberately does not install them. A host without the binaries would
fail with ``step: command not found`` -- the class the issue #112 sweep recorded
for ``step_ca_initialize_ca.py``. The other example scripts assume this script
has already been run and do not call it themselves; they only import utility
functions such as :func:`inventory_parser`.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions the
hosts, and ``--present False`` (``-p False``, also accepted as ``-p=False``)
uninstalls the binaries and returns the hosts to their previous state. The
script owns only supporting software, never example residue: the service
account, directories, PKI, systemd unit and provisioners each example creates
are undone by that example itself.

Provisioning is the reemote equivalent of downloading the two pinned Smallstep
release archives, verifying their SHA-256 digests and installing the binaries
into ``/usr/local/bin`` through the module's own ``step_ca.install_binaries``
operation -- the operation ``step_ca_install_binaries.py`` demonstrates. The
release assets are family-independent, so one deploy serves Ubuntu, RedHat and
Alpine alike. ``step_ca.install_binaries`` fetches with ``curl -fsSL``, which
the stock Alpine image lacks (only BusyBox ``wget``) and which the Ubuntu demo
hosts also lack, so provisioning installs the ``curl`` package first on Ubuntu
(``apt.packages``, ``sudo=True``) and Alpine (``apk.packages``, ``doas=True``),
while RedHat already ships ``curl`` because ``rpm`` depends on it. The package
steps are fact-gated and idempotent; a host already carrying the pinned version
plans no binary change.

Deprovisioning mirrors that work: one elevated, guarded ``Shell`` action per
family unlinks exactly ``/usr/local/bin/step`` and ``/usr/local/bin/step-ca``
(``unlink`` touches one named entry and is guarded with ``|| true``, so an
unprovisioned host is a clean no-op), then ``curl`` is removed with
``apt.packages(present=False)`` on Ubuntu and
``apk.packages(present=False)`` on Alpine. RedHat keeps its base-provided
``curl``. Escalation is spelled per family because stock Alpine ships no
``sudo``: ``sudo`` on Ubuntu and RedHat, passwordless ``doas`` on Alpine.

The demo pins the Linux amd64 v0.28.2 assets to their published digests;
``REEMOTE_STEP_VERSION``, ``REEMOTE_STEP_CLI_URL``, ``REEMOTE_STEP_CLI_SHA256``,
``REEMOTE_STEP_CA_URL`` and ``REEMOTE_STEP_CA_SHA256`` override them for another
release or architecture, mirroring ``step_ca_install_binaries.py``.

For production deployments, prefer each family's packaged installation rather
than this digest-pinned tarball demo: Ubuntu uses Smallstep's official APT
repository (or ``.deb``) for ``step-ca`` and ``step-cli``; RedHat installs the
official Smallstep RPMs (``step-cli_amd64.rpm`` and ``step-ca_amd64.rpm``) with
``dnf`` or generic tarballs into ``/usr/local/bin``; Alpine uses the community
``apk`` packages ``step-cli`` and ``step-certificates`` (or tarballs), noting
Alpine's musl libc and OpenRC rather than glibc and systemd. Installing both the
CA and the CLI is recommended, and ``step version`` / ``step-ca version``
verify them.

The module is both importable and a standalone program. Pass the inventory file
with ``--inventory`` (``-i``) and the desired state with ``--present``
(``-p``), for example::

    uv run python examples/modules/step_ca/provision_step_ca.py --inventory inventory.json --present True
    uv run python examples/modules/step_ca/provision_step_ca.py --inventory inventory.json --present False
"""

import argparse
import asyncio
import json
import os
import shlex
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
    apt,
    gather_action,
    op,
    run,
    step_ca,
    validate_inventory,
)

# Families the step_ca examples cover; an inventory entry of any other family
# is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The escalation tool per OS family: stock Alpine ships no sudo, only a
# passwordless doas.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The pinned release assets, with the same environment overrides as
# step_ca_install_binaries.py so one exported version moves the demo and the
# provisioning helper together.
VERSION = os.environ.get("REEMOTE_STEP_VERSION", "0.28.2")
CLI_URL = os.environ.get(
    "REEMOTE_STEP_CLI_URL",
    "https://github.com/smallstep/cli/releases/download/v{version}/step_linux_{version}_amd64.tar.gz",
)
CA_URL = os.environ.get(
    "REEMOTE_STEP_CA_URL",
    "https://github.com/smallstep/certificates/releases/download/v{version}/step-ca_linux_{version}_amd64.tar.gz",
)
CLI_SHA256 = os.environ.get(
    "REEMOTE_STEP_CLI_SHA256",
    "2908f3c7d90181eec430070b231da5c0861e37537bf8e2388d031d3bd6c7b8c6",
)
CA_SHA256 = os.environ.get(
    "REEMOTE_STEP_CA_SHA256",
    "228541a964f8122d3c90d225f1e443fee29bc674d80d1e3a7642e3844e9512d2",
)

# Where ``step_ca.install_binaries`` links the two binaries; the release
# archives differ in layout but the operation resolves each into bin_dir.
BIN_DIR = "/usr/local/bin"

# The packages the downloader needs, installed on the families whose base image
# lacks curl. Module-level tuples keep the request kwargs hashable and identical
# in both deploy phases.
CURL_PACKAGES = ("curl",)

# The uninstall of the two linked binaries, mirroring the install's privilege:
# elevated, because ``step_ca.install_binaries`` wrote into the root-owned
# ``/usr/local/bin``. ``unlink`` touches exactly one named entry and fails when
# absent, so each call is guarded and a never-provisioned host is a no-op.
BINARIES_CLEANUP_SCRIPT = (
    f"unlink {BIN_DIR}/step 2>/dev/null || true; "
    f"unlink {BIN_DIR}/step-ca 2>/dev/null || true"
)
BINARIES_CLEANUP_COMMAND = f"sh -c {shlex.quote(BINARIES_CLEANUP_SCRIPT)}"


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def _boolean(value: str) -> bool:
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise argparse.ArgumentTypeError(f"expected True or False, got: {value}")


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser shared by the step_ca examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def install_step_ca(host: Host) -> Generator[OperationRequest]:
    """Install curl where needed, then the pinned Smallstep binaries.

    The request sequence reads only the static ``host.family``, never a mutable
    fact, so it is identical in the prepare and apply phases. Ubuntu installs
    ``curl`` with ``apt.packages`` under ``sudo``, Alpine with ``apk.packages``
    under ``doas``, and RedHat needs neither because ``rpm`` requires ``curl``.
    ``step_ca.install_binaries`` runs elevated with the same family tool and is
    a no-op when both binaries already report the pinned version.
    """
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Install curl",
            packages=CURL_PACKAGES,
            sudo=True,
        )
    elif host.family == "Alpine":
        yield op(
            apk.packages,
            name="Install curl",
            packages=CURL_PACKAGES,
            doas=True,
        )
    yield op(
        step_ca.install_binaries,
        name="Install Smallstep binaries",
        version=VERSION,
        cli_source_url=CLI_URL,
        cli_sha256=CLI_SHA256,
        ca_source_url=CA_URL,
        ca_sha256=CA_SHA256,
        bin_dir=BIN_DIR,
        sudo=host.family != "Alpine",
        doas=host.family == "Alpine",
    )


def remove_curl_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Remove the curl package installed on Ubuntu."""
    yield op(
        apt.packages,
        name="Remove curl",
        packages=CURL_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_curl_alpine(host: Host) -> Generator[OperationRequest]:
    """Remove the curl package installed on Alpine."""
    yield op(
        apk.packages,
        name="Remove curl",
        packages=CURL_PACKAGES,
        present=False,
        doas=True,
    )


# RedHat is absent on purpose: rpm requires curl, so it ships in the base image
# and cannot be removed without breaking dnf/rpm.
REMOVAL_DEPLOYS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_curl_ubuntu,
    "Alpine": remove_curl_alpine,
}


async def _run_shell(
    entries: list[dict[str, Any]], command: str, method: str
) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it."""
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=command, **{method: True}
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, command, result["exit_status"], result["stderr"])


async def _run_for_families(
    inventory: list[dict[str, Any]],
    table: dict[str, Callable[[Host], Generator[OperationRequest]]],
) -> None:
    """Drive one family-keyed deploy table across the matching hosts."""
    for family, deploy in table.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def provision_step_ca(inventory: list[dict[str, Any]]) -> None:
    """Install curl where needed and the pinned Smallstep binaries on supported hosts."""
    supported = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if supported:
        await run(supported, install_step_ca)


async def deprovision_step_ca(inventory: list[dict[str, Any]]) -> None:
    """Remove the Smallstep binaries and the curl packages this helper installed."""
    supported = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not supported:
        return
    for family, method in BECOME_METHODS.items():
        entries = [entry for entry in supported if entry.get("family") == family]
        if entries:
            await _run_shell(entries, BINARIES_CLEANUP_COMMAND, method)
    await _run_for_families(supported, REMOVAL_DEPLOYS)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether Smallstep binaries should be present (True) or absent (False)",
    )
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    supported = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    action = "provision" if args.present else "deprovision"
    if not supported:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            f"nothing to {action} =="
        )
        return

    verb = "Provisioning" if args.present else "Deprovisioning"
    print(f"== {verb} Smallstep binaries on: {', '.join(supported)} ==")
    try:
        if args.present:
            await provision_step_ca(inventory)
        else:
            await deprovision_step_ca(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== Smallstep binaries ready (step and step-ca run) ==")
    else:
        print("== Smallstep binaries removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
