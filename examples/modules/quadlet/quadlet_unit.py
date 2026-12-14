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
request carries the family's escalator; a repeat deploy converges to a no-op.

The elevation is family-aware: a stock Alpine image ships
no ``sudo`` at all -- only a passwordless ``doas`` -- so the request spreads
``privilege_kwargs(host.family)`` from the table below, the spelling
``files_download_url.py`` establishes.

The reload half is what ties this example to systemd: Quadlet is a *systemd*
generator, so ``quadlet.unit`` chains ``systemctl daemon-reload`` after every
write and the request carries ``when=is_systemd_host``. On the ``Alpine`` hosts,
which boot OpenRC, the unit file would be written and never read by anything, and
the reload would fail with ``systemctl: not found``; they are planned as skipped
instead.

**Host prerequisite.** The generator that reload invokes is not part of systemd -- the
``podman`` package installs it -- and a demo host is not handed over with Podman, so
without provisioning the file is written, the reload succeeds and no ``.service`` is
ever generated: the example would demonstrate the write half only. It therefore awaits
``provision_generator`` from the sibling ``provision_quadlet.py`` before its deploy,
which installs Podman on each systemd-family host through that family's package manager
(idempotent, so a host that already has it sends nothing).

**Port.** Nothing here binds a socket -- the unit is written, never started -- but the
source names the mapping a later ``systemctl start`` would use, and ``8080`` is the
port the crowdsec suite's Local API takes on every family (and ``18080``/``18081`` the
podman article's). Loopback ``19080`` is unclaimed, and it keeps this file's content
from colliding with ``web.container``, which publishes ``19081``.

Run it with::

    uv run python examples/modules/quadlet/quadlet_unit.py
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

# The escalation tool per OS family: the unit write needs root, but a stock
# Alpine image ships no sudo at all, only a passwordless doas, so the sudo-only
# spelling that works on Ubuntu and RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}

NGINX_SECTIONS = (
    (
        "Container",
        (
            ("Image", "docker.io/library/nginx:alpine"),
            # Loopback on a port no other demo in the sweep claims, and distinct from
            # the one web.container publishes (see the module docstring).
            ("PublishPort", "127.0.0.1:19080:80"),
            ("Volume", "nginx-cache:/var/cache/nginx"),
        ),
    ),
    ("Service", (("Restart", "always"),)),
)


def is_systemd_host(host: Host) -> bool:
    """Keep the example on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``), never a mutable fact, so
    the prepare and apply phases reach the same eligibility decision. The
    ``Alpine`` family boots OpenRC, which runs no Quadlet generator and ships no
    ``systemctl`` to reload it.
    """
    return host.family in {"Ubuntu", "RedHat"}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the nginx Quadlet unit under the rootful generator directory."""
    yield op(
        quadlet.unit,
        name="Install the nginx quadlet",
        filename="nginx.container",
        sections=NGINX_SECTIONS,
        path="/etc/containers/systemd",
        when=is_systemd_host,
        **privilege_kwargs(host.family),
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Podman installs the generator the chained daemon-reload runs, so the write
        # actually yields a service (see provision_quadlet.py).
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
        print(f"Quadlet deployment failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
