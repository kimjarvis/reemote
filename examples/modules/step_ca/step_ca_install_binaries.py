# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install checksum-pinned Smallstep CLI and CA release archives.

Set ``REEMOTE_STEP_VERSION``, ``REEMOTE_STEP_CLI_URL``,
``REEMOTE_STEP_CLI_SHA256``, ``REEMOTE_STEP_CA_URL`` and
``REEMOTE_STEP_CA_SHA256`` to release assets for the target architecture.
Defaults pin the Linux amd64 v0.28.2 assets to their published SHA-256 digests, so
the apply verifies and installs as-is; override the version (and its digests) for
another architecture or release. The CLI and CA archives are separate upstream
release assets.

The inventory is read from ``inventory.json``. A dry run precedes the apply, and
``step_ca.install_binaries`` needs elevated privileges.

Run it with::

    REEMOTE_STEP_CLI_SHA256=<digest> REEMOTE_STEP_CA_SHA256=<digest> \
        uv run python examples/modules/step_ca/step_ca_install_binaries.py
"""

import asyncio
import json
import os
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    op,
    run,
    step_ca,
    validate_inventory,
)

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


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        step_ca.install_binaries, name="Install Smallstep binaries",
        version=VERSION, cli_source_url=CLI_URL, cli_sha256=CLI_SHA256,
        ca_source_url=CA_URL, ca_sha256=CA_SHA256,
        sudo=host.family != "Alpine", doas=host.family == "Alpine",
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        plans, report, _ = await run(inventory, deploy, dry=True)
        print(format_plan(plans))
        assert report is None
        _, report, _ = await run(inventory, deploy)
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError, ValueError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
