# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install checksum-pinned Smallstep CLI and CA release archives.

The inventory file is named by ``--inventory`` (e.g. ``inventory.json``) and
validated up front with ``validate_inventory``. This example assumes the
Smallstep binaries are already provisioned on the hosts: run the standalone
``provision_step_ca.py --inventory inventory.json --present True`` first. It
does not provision them and only imports utility functions from that script.

``step_ca.install_binaries`` validates the semantic version and both
64-character SHA-256 digests, expands ``{version}`` in the two archive URLs, and
yields a single elevated command that downloads each archive with ``curl -fsSL``,
verifies its digest, extracts it and installs ``step`` and ``step-ca`` into
``bin_dir``. The operation is idempotent on the installed versions: when both
binaries already report the requested version it yields nothing, so against a
host provisioned by the helper the deploy plans no binary change. The example
passes every argument explicitly -- ``version``, both source URLs, both digests
and ``bin_dir`` -- and repeats the request to show the no-op.

Set ``REEMOTE_STEP_VERSION``, ``REEMOTE_STEP_CLI_URL``,
``REEMOTE_STEP_CLI_SHA256``, ``REEMOTE_STEP_CA_URL`` and
``REEMOTE_STEP_CA_SHA256`` to release assets for another architecture or
release; the defaults pin the Linux amd64 v0.28.2 assets to their published
digests. The binaries are supporting software owned by the provisioning helper,
so this example leaves them installed and has no restore pass: its default run
changes nothing, while an environment override intentionally replaces the two
binaries whose lifecycle ``provision_step_ca.py --present False`` owns.

The script prints a dry-run plan followed by the real apply log; ``--check``
stops after the plan and makes no host changes.

Run it with::

    uv run python examples/modules/step_ca/step_ca_install_binaries.py --inventory inventory.json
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

# The step_ca provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_step_ca`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_step_ca import inventory_parser

# The pinned release assets, overridable for another architecture or release.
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
BIN_DIR = "/usr/local/bin"

# The escalation tool per OS family: stock Alpine ships no sudo, only
# passwordless doas.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the pinned release, then repeat the same request as a no-op."""
    become = privilege_kwargs(host.family)
    for label in (
        "Install pinned Smallstep binaries",
        "Re-run install (no-op)",
    ):
        yield op(
            step_ca.install_binaries,
            name=label,
            version=VERSION,
            cli_source_url=CLI_URL,
            cli_sha256=CLI_SHA256,
            ca_source_url=CA_URL,
            ca_sha256=CA_SHA256,
            bin_dir=BIN_DIR,
            **become,
        )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        plans, _, _ = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        if args.check:
            return

        _, report, _ = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError, ValueError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
