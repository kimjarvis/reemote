# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install a Quadlet unit and start, restart and stop its service.

``quadlet.service`` manages the *generated* unit, not the ``.container`` source:
``web.container`` becomes ``web.service``, ``db.pod`` becomes ``db-pod.service``.
It reads ``QuadletGeneratedUnits`` and issues only the ``systemctl`` verbs that
still differ, so a start converges to no change on a second pass. Pass
``user_mode=True`` to drive the per-user manager for a rootless Quadlet (usually no
``sudo`` then).

The deploy exercises the service lifecycle end to end: it installs
``web.container``, starts it, repeats the start as a no-op, restarts it, stops it
with ``enabled=False`` (a generated unit reports the ``generated`` boot state, so
no disable verb is emitted) and repeats the stop as a no-op, then starts it
again. The script's ``finally`` cleanup stops the generated service, removes the
``systemd-web`` container and the pulled ``nginx:alpine`` image, and removes the
unit source (whose ``daemon-reload`` retires the generated unit). Cleanup
carries the same generator-aware guard as the deploy, so a skipped host's
pre-existing state is left untouched.

Quadlet *is* a systemd generator -- the source directory is
``/etc/containers/systemd``, writing a unit chains a ``daemon-reload``, and the
generated service is reconciled with ``systemctl`` -- so every request carries a
``when`` guard for the systemd families. The ``Alpine`` hosts in the shared
inventory boot OpenRC, where none of that exists, so they are planned as skipped
instead of failing with ``systemctl: not found``; the ``openrc`` module is the
family's own service vocabulary.

**Host prerequisite.** The supporting software is installed separately: run
``provision_quadlet.py --inventory inventory.json --present True`` first. This
example assumes Podman (which carries the Quadlet generator) is already present,
does not provision it, and only imports utility functions from that script.

**Per-host capability.** Installing Podman does not guarantee the generator: it
was only vendored into Podman at 4.4, and Ubuntu 22.04 pools 3.4.4, so that host
installs cleanly and generates nothing. ``gather_generator_paths`` reads the
generator back before the deploy and the requests are gated on that mapping next
to the family, so the old release is planned as skipped. The gate is decided
before the deploy runs, which keeps the generator branch-free.

**Port.** ``PublishPort`` binds on the *host*, so the mapping has to be a port
nothing else in the sweep claims. Loopback ``19081`` is used here, distinct from
the ``19080`` of ``quadlet_unit.py`` and the crowdsec/podman ports.

**Boot state.** ``enabled`` is left at ``None`` here, and the source carries an
``[Install]`` table instead. systemd treats a generator's output as transient, so
``systemctl enable`` refuses a Quadlet unit outright::

    Failed to enable unit: Unit /run/systemd/generator/web.service is transient or generated

Podman's Quadlet documentation is explicit that enabling is not supported and
that the generator applies the source's ``[Install]`` section during generation
"in the same way ``systemctl enable`` does", so the file's ``WantedBy`` is the
boot state and ``enabled=True`` can never be satisfied.

``main`` prints a dry-run plan followed by the real apply log (``--check`` stops
after the plan and makes no host changes, including no cleanup).

Run it with::

    uv run python examples/modules/quadlet/quadlet_service.py --inventory inventory.json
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
    podman,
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
from provision_quadlet import (
    gather_generator_paths,
    inventory_parser,
    is_systemd_entry,
    privilege_kwargs,
)

IMAGE = "docker.io/library/nginx:alpine"

WEB_SECTIONS = (
    (
        "Container",
        (
            ("Image", IMAGE),
            # Loopback on a port no other demo in the sweep claims (see docstring).
            ("PublishPort", "127.0.0.1:19081:80"),
        ),
    ),
    # The boot state of a generated unit is spelled here, not by ``systemctl
    # enable``: the generator applies this table when it writes the unit, and
    # ``multi-user.target`` is the system manager's target that a rootful
    # container belongs to.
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


def make_can_run_quadlet(
    generators: dict[str, str],
) -> Callable[[Host], bool]:
    """Build the guard for systemd hosts whose podman ships the generator.

    ``generators`` is what :func:`gather_generator_paths` located, so the
    capability is settled before a deploy runs: the predicate answers from that
    mapping and the static family, never from a mutable fact, which keeps the
    prepare and apply phases -- and the cleanup pass -- on the same eligibility
    decision.
    """

    def can_run_quadlet(host: Host) -> bool:
        """Keep a request on systemd hosts whose podman ships the generator."""
        return is_systemd_host(host) and host.name in generators

    return can_run_quadlet


def make_deploy(
    generators: dict[str, str],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Build the write-and-service deploy for the hosts that have a generator."""
    can_run_quadlet = make_can_run_quadlet(generators)

    def deploy(host: Host) -> Generator[OperationRequest]:
        """Write the unit file, then exercise the generated service lifecycle."""
        privilege = privilege_kwargs(host.family)
        yield op(
            quadlet.unit,
            name="Install the web quadlet",
            filename="web.container",
            sections=WEB_SECTIONS,
            when=can_run_quadlet,
            **privilege,
        )
        yield op(
            quadlet.service,
            name="Start the web quadlet",
            unit="web.container",
            state="started",
            # ``enabled`` stays None: a generated unit cannot be enabled (see the
            # "Boot state." paragraph), and the [Install] table is the boot state.
            enabled=None,
            when=can_run_quadlet,
            **privilege,
        )
        yield op(
            quadlet.service,
            name="Repeat start the web quadlet (no-op)",
            unit="web.container",
            state="started",
            enabled=None,
            when=can_run_quadlet,
            **privilege,
        )
        yield op(
            quadlet.service,
            name="Restart the web quadlet",
            unit="web.container",
            state="restarted",
            enabled=None,
            when=can_run_quadlet,
            **privilege,
        )
        yield op(
            quadlet.service,
            name="Stop the web quadlet",
            unit="web.container",
            state="stopped",
            enabled=False,
            when=can_run_quadlet,
            **privilege,
        )
        yield op(
            quadlet.service,
            name="Repeat stop the web quadlet (no-op)",
            unit="web.container",
            state="stopped",
            enabled=False,
            when=can_run_quadlet,
            **privilege,
        )
        yield op(
            quadlet.service,
            name="Start the web quadlet again",
            unit="web.container",
            state="started",
            enabled=None,
            when=can_run_quadlet,
            **privilege,
        )

    return deploy


def make_cleanup(
    generators: dict[str, str],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Build the cleanup for the hosts that have a generator.

    Cleanup carries the same guard as the deploy so a skipped host (OpenRC Alpine
    or a pre-4.4 Podman without a generator) never has a pre-existing container,
    image or unit source touched.
    """
    can_run_quadlet = make_can_run_quadlet(generators)

    def cleanup(host: Host) -> Generator[OperationRequest]:
        """Stop and remove the demo workload, its image and its Quadlet source."""
        privilege = privilege_kwargs(host.family)
        yield op(
            quadlet.service,
            name="Stop the web quadlet service",
            unit="web.container",
            state="stopped",
            enabled=False,
            when=can_run_quadlet,
            **privilege,
        )
        yield op(
            podman.container,
            name="Remove the web quadlet container",
            container="systemd-web",
            present=False,
            when=can_run_quadlet,
            **privilege,
        )
        yield op(
            podman.image,
            name="Remove the web quadlet image",
            image=IMAGE,
            present=False,
            when=can_run_quadlet,
            **privilege,
        )
        yield op(
            quadlet.unit,
            name="Remove the web quadlet source",
            filename="web.container",
            present=False,
            when=can_run_quadlet,
            **privilege,
        )

    return cleanup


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

        entries = [entry for entry in inventory if is_systemd_entry(entry)]
        skipped = [
            entry["host"] for entry in inventory if not is_systemd_entry(entry)
        ]
        if skipped:
            print(
                "\n== Skipped (when guard is_systemd_host): "
                + ", ".join(skipped)
                + " =="
            )
        paths = await gather_generator_paths(entries)
        generators = {name: path for name, path in paths.items() if path}
        missing = sorted(name for name in paths if not paths[name])
        if missing:
            print(
                "\n== Skipped (the distribution's podman carries no Quadlet "
                "generator): " + ", ".join(missing) + " =="
            )

        plans, _, _hosts = await run(inventory, make_deploy(generators), dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        if args.check:
            return
        ok = False
        try:
            _, report, _ = await run(inventory, make_deploy(generators))
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Restore pass (undo the example) ==")
            try:
                _, cleanup_report, _ = await run(
                    inventory, make_cleanup(generators)
                )
                assert cleanup_report is not None
                print(format_log(cleanup_report))
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
