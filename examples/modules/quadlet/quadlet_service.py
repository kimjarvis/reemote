# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install a Quadlet unit and start the systemd service it generates.

``quadlet.service`` manages the *generated* unit, not the ``.container`` source:
``web.container`` becomes ``web.service``, ``db.pod`` becomes ``db-pod.service``.
It reads ``QuadletGeneratedUnits`` and issues only the ``systemctl`` verbs that
still differ, so start/enable converge on a second pass. Pass ``user_mode=True``
to drive the per-user manager for a rootless Quadlet (usually no ``sudo`` then).

Quadlet *is* a systemd generator -- the source directory is
``/etc/containers/systemd``, writing a unit chains a ``daemon-reload``, and the
generated service is reconciled with ``systemctl`` -- so both requests carry
``when=is_systemd_host``. The ``Alpine`` hosts in the shared inventory boot
OpenRC, where none of that exists, so they are planned as skipped instead of
failing with ``systemctl: not found``; the ``openrc`` module is the family's own
service vocabulary.

**Host prerequisite.** ``start`` acts on the unit the generator *produces*, and the
generator comes from the ``podman`` package rather than from systemd. On a host without
it the reload finds nothing to run, ``web.service`` is never generated and the second
request dies with ``Unit web.service not found``. The script therefore awaits
``provision_generator`` from the sibling ``provision_quadlet.py`` before its deploy,
which installs Podman on each systemd-family host through that family's package manager
(idempotent, so a host that already has it sends nothing).

Run it with::

    uv run python examples/modules/quadlet/quadlet_service.py
"""

import asyncio
import json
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
    quadlet,
    run,
    validate_inventory,
)

# The Quadlet provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_quadlet`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_quadlet import provision_generator

WEB_SECTIONS = (
    ("Container", (("Image", "docker.io/library/nginx:alpine"), ("PublishPort", "8080:80"))),
)


def is_systemd_host(host: Host) -> bool:
    """Keep the example on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``), never a mutable fact, so
    the prepare and apply phases reach the same eligibility decision. The
    ``Alpine`` family boots OpenRC, which has neither the generator directory nor
    ``systemctl``.
    """
    return host.family in {"Ubuntu", "RedHat"}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Write the unit file, then run the generated service enabled on boot."""
    yield op(
        quadlet.unit,
        name="Install the web quadlet",
        filename="web.container",
        sections=WEB_SECTIONS,
        sudo=True,
        when=is_systemd_host,
    )
    yield op(
        quadlet.service,
        name="Start and enable the web quadlet",
        unit="web.container",
        state="started",
        enabled=True,
        sudo=True,
        when=is_systemd_host,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # quadlet.service can only start a unit the Quadlet generator wrote, so install
        # the runtime before the deploy (see provision_quadlet.py).
        print("== Provisioning the podman Quadlet generator (provision_quadlet.py) ==")
        await provision_generator(inventory)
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
        print(f"Quadlet service deployment failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
