# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gate a deploy on the Quadlet generator dry-running cleanly.

``quadlet.validate`` runs the located generator against a throwaway output
directory and, with ``strict=True``, fails the command on any diagnostic so broken
Quadlet syntax aborts the deploy before a ``daemon-reload`` reaches systemd. It
reads no state and never reports a change -- it is a check, not a mutation -- and
raises ``OperationError`` when no generator is installed.

The gate exists to protect a ``daemon-reload``, and Quadlet is a systemd
generator, so the request carries ``when=is_systemd_host``: on the ``Alpine``
hosts, which boot OpenRC, there is no generator to dry-run and no daemon to
reload, so they are planned as skipped instead of raising.

Run it with::

    uv run python examples/modules/quadlet/quadlet_validate.py
"""

import asyncio
import json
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
    quadlet,
    run,
    validate_inventory,
)


def is_systemd_host(host: Host) -> bool:
    """Keep the example on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``), never a mutable fact, so
    the prepare and apply phases reach the same eligibility decision. The
    ``Alpine`` family boots OpenRC, which runs no Quadlet generator.
    """
    return host.family in {"Ubuntu", "RedHat"}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Lint the rootful Quadlet tree, failing the run on any diagnostic."""
    yield op(
        quadlet.validate,
        name="Lint the quadlet source tree",
        path="/etc/containers/systemd",
        strict=True,
        when=is_systemd_host,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        plans, report, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (dry run) ==")
        print(format_plan(plans))
        assert report is None
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Apply log ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read inventory.json: {exc}")
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"Invalid inventory: {exc}")
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"Quadlet validation failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
