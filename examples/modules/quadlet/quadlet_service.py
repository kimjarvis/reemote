# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install a Quadlet unit and start the systemd service it generates.

``quadlet.service`` manages the *generated* unit, not the ``.container`` source:
``web.container`` becomes ``web.service``, ``db.pod`` becomes ``db-pod.service``.
It reads ``QuadletGeneratedUnits`` and issues only the ``systemctl`` verbs that
still differ, so a start converges to no change on a second pass. Pass
``user_mode=True`` to drive the per-user manager for a rootless Quadlet (usually no
``sudo`` then).

Quadlet *is* a systemd generator -- the source directory is
``/etc/containers/systemd``, writing a unit chains a ``daemon-reload``, and the
generated service is reconciled with ``systemctl`` -- so both requests carry a
``when`` guard for the systemd families. The ``Alpine`` hosts in the shared inventory
boot OpenRC, where none of that exists, so they are planned as skipped instead of
failing with ``systemctl: not found``; the ``openrc`` module is the family's own
service vocabulary.

**Host prerequisite.** ``start`` acts on the unit the generator *produces*, and the
generator comes from the ``podman`` package rather than from systemd. On a host without
it the reload finds nothing to run, ``web.service`` is never generated and the second
request dies with ``Unit web.service not found``. The script therefore awaits
``provision_generator`` from the sibling ``provision_quadlet.py`` before its deploy,
which installs Podman on each systemd-family host through that family's package manager
(idempotent, so a host that already has it sends nothing).

**Per-host capability.** Installing Podman does not guarantee the generator: it was
only vendored into Podman at 4.4, and Ubuntu 22.04 pools 3.4.4, so that host installs
cleanly and generates nothing -- ``start`` would then fail the row for every release
that can run the unit. ``provision_generator`` reads the generator back and returns the
hosts that have one; both requests are gated on that mapping next to the family, so the
old release is planned as skipped. The gate is decided before the deploy runs, which
keeps the generator branch-free.

**Port.** ``PublishPort`` binds on the *host*, so the mapping has to be a port nothing
else in the sweep claims. ``8080`` is the Local API port of the crowdsec suite's own
demo (``127.0.0.1:8080`` is that daemon's documented default on every family), and
``18080``/``18081`` belong to the podman article's rootless demo, so the quadlet units
publish loopback ``19080`` (nginx) and ``19081`` (web) instead. Binding loopback only
keeps the published port off the hosts' public interface too.

**Boot state.** ``enabled`` is left at ``None`` here, and the source carries an
``[Install]`` table instead. systemd treats a generator's output as transient, so
``systemctl enable`` refuses a Quadlet unit outright -- measured on alma10 once the
port was free:

```
Failed to enable unit: Unit /run/systemd/generator/web.service is transient or generated
```

and ``QuadletGeneratedUnits`` reports that state as its own ``enabled`` answer,
``generated``. Podman's Quadlet documentation is explicit that enabling is not
supported and that the generator applies the source's ``[Install]`` section during
generation "in the same way ``systemctl enable`` does", so the file's ``WantedBy``
is the boot state and ``enabled=True`` can never be satisfied. The article's own
Quadlet demo takes the same position (see ``docs/articles/podman.md``), and the
``systemd`` module is where an enable/disable request belongs.

Run it with::

    uv run python examples/modules/quadlet/quadlet_service.py
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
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
    (
        "Container",
        (
            ("Image", "docker.io/library/nginx:alpine"),
            # Loopback on a port no other demo in the sweep claims: crowdsec's Local
            # API binds 127.0.0.1:8080 on every family, and the podman article takes
            # 18080/18081 (see the module docstring).
            ("PublishPort", "127.0.0.1:19081:80"),
        ),
    ),
    # The boot state of a generated unit is spelled here, not by ``systemctl
    # enable``: the generator applies this table when it writes the unit, and
    # ``multi-user.target`` is the system manager's target that a rootful
    # container belongs to. The podman article uses ``default.target`` for its
    # rootless unit, where that is what the user manager reaches.
    ("Install", (("WantedBy", "multi-user.target"),)),
)


def is_systemd_host(host: Host) -> bool:
    """Keep the example on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``), never a mutable fact, so
    the prepare and apply phases reach the same eligibility decision. The
    ``Alpine`` family boots OpenRC, which has neither the generator directory nor
    ``systemctl``.
    """
    return host.family in {"Ubuntu", "RedHat"}


def make_deploy(generators: dict[str, str]) -> Callable[[Host], Generator[OperationRequest]]:
    """Build the write-and-start deploy for the hosts that have a generator.

    ``generators`` is what ``provision_generator`` located after the install, so the
    capability is settled before the deploy runs: the predicate below answers from
    that mapping and the static family, never from a mutable fact, which keeps the
    prepare and apply phases on the same eligibility decision.
    """

    def can_run_quadlet(host: Host) -> bool:
        """Keep the deploy on systemd hosts whose podman ships the generator."""
        return is_systemd_host(host) and host.name in generators

    def deploy(host: Host) -> Generator[OperationRequest]:
        """Write the unit file, then start the service it generates."""
        yield op(
            quadlet.unit,
            name="Install the web quadlet",
            filename="web.container",
            sections=WEB_SECTIONS,
            sudo=True,
            when=can_run_quadlet,
        )
        yield op(
            quadlet.service,
            name="Start the web quadlet",
            unit="web.container",
            state="started",
            # ``enabled`` stays None: a generated unit cannot be enabled (see the
            # "Boot state." paragraph), and the [Install] table above is what puts
            # the container on boot.
            enabled=None,
            sudo=True,
            when=can_run_quadlet,
        )

    return deploy


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # quadlet.service can only start a unit the Quadlet generator wrote, so install
        # the runtime before the deploy and act only where it landed (see
        # provision_quadlet.py).
        print("== Provisioning the podman Quadlet generator (provision_quadlet.py) ==")
        generators = await provision_generator(inventory)
        plans, report, _hosts = await run(inventory, make_deploy(generators), dry=True)
        print("== Plan (dry run) ==")
        print(format_plan(plans))
        assert report is None
        plans, report, _hosts = await run(inventory, make_deploy(generators))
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
