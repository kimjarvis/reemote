# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the Smallstep binaries on the demo hosts before the step_ca examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/step_ca/`` except
the installation demo itself: the reemote ``step_ca`` namespace drives the
``step`` and ``step-ca`` command lines (``step certificate inspect``,
``step ca init``, ``step-ca --version``, ...) but never installs them, so on a
host without the CLI the operation fails with ``step: command not found`` --
the class the issue #112 sweep recorded for ``step_ca_initialize_ca.py``. The
version facts answer cleanly when a binary is absent, but with nothing
installed they merely report emptiness; putting the binaries down first makes
every script in the directory demonstrate the real thing.

Provisioning is the reemote equivalent of downloading the two pinned
Smallstep release archives, verifying their SHA-256 digests and linking the
binaries into ``/usr/local/bin`` -- exactly what the directory's own
``step_ca_install_binaries.py`` demonstrates through the
``step_ca.install_binaries`` operation, which this helper simply reuses. There
is no package to install: Smallstep ships ``step`` and ``step-ca`` only as
GitHub release assets, identical across families, so one deploy serves Ubuntu,
RedHat and Alpine alike.

The operation is idempotent on the ``StepCaVersion``/``StepCliVersion`` facts:
a host that already carries the pinned version plans no change and sends
nothing. The defaults pin the Linux amd64 v0.28.2 assets to their published
digests; ``REEMOTE_STEP_VERSION``, ``REEMOTE_STEP_CLI_URL``,
``REEMOTE_STEP_CLI_SHA256``, ``REEMOTE_STEP_CA_URL`` and
``REEMOTE_STEP_CA_SHA256`` override them for another release or architecture,
mirroring the environment contract of ``step_ca_install_binaries.py``.

Only the binaries are provisioned. The service account, the CA directories and
an initialized PKI are *not*: each of those is another operation's own demo
subject (``step_ca.ensure_user``, ``step_ca.ensure_directories``,
``step_ca.initialize_ca``), so seeding them here would turn those examples
into permanent no-ops. Stock Alpine ships no ``sudo``, only a passwordless
``doas``, so the deploy spells its escalation per family -- ``sudo`` on Ubuntu
and RedHat, ``doas`` on Alpine.

The module is importable (``from provision_step_ca import provision_step_ca``)
and also runnable on its own to provision the hosts without running an
example::

    uv run python examples/modules/step_ca/provision_step_ca.py
"""

import asyncio
import json
import os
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
    op,
    run,
    step_ca,
    validate_inventory,
)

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


def install_step_ca(host: Host) -> Generator[OperationRequest]:
    """Install the pinned Smallstep binaries on one host.

    One branch-free request whose escalation is spelled from the host's static
    ``family`` -- ``sudo`` on Ubuntu and RedHat, ``doas`` on Alpine, which
    ships no ``sudo``. Installing writes into the root-owned ``/usr/local/bin``
    and verifies each archive against its digest before linking anything.
    """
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


async def provision_step_ca(inventory: list[dict[str, Any]]) -> None:
    """Put the pinned ``step`` and ``step-ca`` binaries on every host.

    The shared prerequisite the step_ca examples await before their own gather
    or deploy. The release assets are family-independent, so one ``run`` over
    the whole inventory drives the install; the deploy's escalation is
    per-host. Returns nothing and prints nothing -- it is a pure helper; the
    caller owns the output. An unreachable host or a rejected escalation raises
    ``HostConnectionError`` / ``PrivilegeError``; a failed download, digest
    mismatch or install raises ``CommandError`` naming the host and command.
    """
    await run(inventory, install_step_ca)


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
    print(f"== Provisioning step/step-ca {VERSION} on every host ==")

    try:
        await provision_step_ca(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Smallstep binaries ready (step and step-ca run) ==")


if __name__ == "__main__":
    asyncio.run(main())
