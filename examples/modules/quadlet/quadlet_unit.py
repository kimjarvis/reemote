# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Write a Podman Quadlet ``.container`` unit and reload the daemon.

``quadlet.unit`` renders the desired ``[Section]``/``Key=Value`` body, writes it
only when it differs from what is on disk (through the private content fact), and
triggers ``systemctl daemon-reload`` so the Quadlet generator re-runs and the
generated ``.service`` follows. ``sections`` is a nested tuple of
``(section, (key, value), ...)`` pairs -- a value is a ``str`` or a tuple of
``str`` for a repeated key -- because a ``dict`` cannot key an
``OperationRequest``. The write needs root (``/etc/containers/systemd``), so the
request is flagged ``sudo=True``; a repeat deploy converges to a no-op.

Run it with::

    uv run python examples/modules/quadlet/quadlet_unit.py
"""

import asyncio
from collections.abc import Generator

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

INVENTORY = [
    {
        "host": "quadlet1",
        "family": "Ubuntu",
        "connection": {
            "address": "192.168.0.111",
            "username": "kjarvis",
            "known_hosts": None,
            "key_path": "~/.ssh/id_ed25519",
        },
    },
]

NGINX_SECTIONS = (
    (
        "Container",
        (
            ("Image", "docker.io/library/nginx:alpine"),
            ("PublishPort", "8080:80"),
            ("Volume", "nginx-cache:/var/cache/nginx"),
        ),
    ),
    ("Service", (("Restart", "always"),)),
)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the nginx Quadlet unit under the rootful generator directory."""
    yield op(
        quadlet.unit,
        name="Install the nginx quadlet",
        filename="nginx.container",
        sections=NGINX_SECTIONS,
        path="/etc/containers/systemd",
        sudo=True,
    )


async def main() -> None:
    try:
        validate_inventory(INVENTORY)
        plans, report, _hosts = await run(INVENTORY, deploy, dry=True)
        print("== Plan (dry run) ==")
        print(format_plan(plans))
        assert report is None
        plans, report, _hosts = await run(INVENTORY, deploy)
        print("\n== Apply log ==")
        assert report is not None
        print(format_log(report))
    except InventoryError as exc:
        print(f"Invalid inventory: {exc}")
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"Quadlet deployment failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
