# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: write and update Podman Quadlet ``.container`` units, then remove them.

``quadlet.unit`` renders the desired ``[Section]``/``Key=Value`` body, writes it
only when it differs from what is on disk (through the private content fact), and
triggers ``systemctl daemon-reload`` so the Quadlet generator re-runs and the
generated ``.service`` follows. ``sections`` is a nested tuple of
``(section, (key, value), ...)`` pairs -- a value is a ``str`` or a tuple of
``str`` for a repeated key -- because a ``dict`` cannot key an
``OperationRequest``. The write needs root (``/etc/containers/systemd``), so the
request carries the family's escalator; a repeat deploy converges to a no-op.

The deploy exercises every branch of the operation: it installs
``nginx.container`` with a repeated ``Environment`` key, repeats the install as
a no-op, updates the content, repeats the update as a no-op, installs a second
``extra.container`` with ``daemon_reload=False`` (and repeats it), removes that
second source with ``daemon_reload=False`` (and repeats the removal as a no-op),
then removes ``nginx.container`` with the default ``daemon_reload=True`` and
repeats the removal as a no-op. The script's ``finally`` cleanup removes both
sources again so the shared host is left as found.

The reload half is what ties this example to systemd: Quadlet is a *systemd*
generator, so ``quadlet.unit`` chains ``systemctl daemon-reload`` after every
write and the request carries ``when=is_systemd_host``. On the ``Alpine`` hosts,
which boot OpenRC, the unit file would be written and never read by anything, and
the reload would fail with ``systemctl: not found``; they are planned as skipped
instead.

**Host prerequisite.** The supporting software is installed separately: run
``provision_quadlet.py --inventory inventory.json --present True`` first. This
example assumes Podman (which carries the Quadlet generator) is already present,
does not provision it, and only imports utility functions from that script.
``--check`` stops after printing the dry plan and makes no host changes.

**Port.** Nothing here binds a socket -- the unit is written, never started -- but
the source names the mapping a later ``systemctl start`` would use. Loopback
``19080`` is unclaimed and keeps this file's content from colliding with
``web.container``, which publishes ``19081``, and ``extra.container`` publishes
loopback ``19082``.

Run it with::

    uv run python examples/modules/quadlet/quadlet_unit.py --inventory inventory.json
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
from provision_quadlet import inventory_parser, privilege_kwargs

NGINX_SECTIONS = (
    (
        "Container",
        (
            ("Image", "docker.io/library/nginx:alpine"),
            # Loopback on a port no other demo in the sweep claims, and distinct
            # from the one web.container publishes (see the module docstring).
            ("PublishPort", "127.0.0.1:19080:80"),
            ("Volume", "nginx-cache:/var/cache/nginx"),
            # A repeated key: the tuple renders one Environment= line per entry.
            ("Environment", ("NGINX_ENTRYPOINT_QUIET_LOGS=1", "REEMOTE_DEMO=1")),
        ),
    ),
    ("Service", (("Restart", "always"),)),
)

UPDATED_NGINX_SECTIONS = (
    (
        "Container",
        (
            ("Image", "docker.io/library/nginx:alpine"),
            ("PublishPort", "127.0.0.1:19080:80"),
            ("Volume", "nginx-cache:/var/cache/nginx"),
            ("Environment", ("NGINX_ENTRYPOINT_QUIET_LOGS=1", "REEMOTE_DEMO=2")),
        ),
    ),
    ("Service", (("Restart", "on-failure"),)),
)

EXTRA_SECTIONS = (
    (
        "Container",
        (
            ("Image", "docker.io/library/nginx:alpine"),
            ("PublishPort", "127.0.0.1:19082:80"),
        ),
    ),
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
    """Exercise create, no-op, update, no-reload install and removal branches."""
    privilege = privilege_kwargs(host.family)
    yield op(
        quadlet.unit,
        name="Install the nginx quadlet",
        filename="nginx.container",
        sections=NGINX_SECTIONS,
        path="/etc/containers/systemd",
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.unit,
        name="Repeat install the nginx quadlet (no-op)",
        filename="nginx.container",
        sections=NGINX_SECTIONS,
        path="/etc/containers/systemd",
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.unit,
        name="Update the nginx quadlet",
        filename="nginx.container",
        sections=UPDATED_NGINX_SECTIONS,
        path="/etc/containers/systemd",
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.unit,
        name="Repeat update the nginx quadlet (no-op)",
        filename="nginx.container",
        sections=UPDATED_NGINX_SECTIONS,
        path="/etc/containers/systemd",
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.unit,
        name="Install the extra quadlet without daemon reload",
        filename="extra.container",
        sections=EXTRA_SECTIONS,
        path="/etc/containers/systemd",
        daemon_reload=False,
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.unit,
        name="Repeat install the extra quadlet (no-op)",
        filename="extra.container",
        sections=EXTRA_SECTIONS,
        path="/etc/containers/systemd",
        daemon_reload=False,
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.unit,
        name="Remove the extra quadlet without daemon reload",
        filename="extra.container",
        path="/etc/containers/systemd",
        present=False,
        daemon_reload=False,
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.unit,
        name="Repeat remove the extra quadlet (no-op)",
        filename="extra.container",
        path="/etc/containers/systemd",
        present=False,
        daemon_reload=False,
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.unit,
        name="Remove the nginx quadlet",
        filename="nginx.container",
        path="/etc/containers/systemd",
        present=False,
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.unit,
        name="Repeat remove the nginx quadlet (no-op)",
        filename="nginx.container",
        path="/etc/containers/systemd",
        present=False,
        when=is_systemd_host,
        **privilege,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove both Quadlet sources if the example left them behind."""
    privilege = privilege_kwargs(host.family)
    for filename in ("nginx.container", "extra.container"):
        yield op(
            quadlet.unit,
            name=f"Remove the {filename} quadlet source",
            filename=filename,
            path="/etc/containers/systemd",
            present=False,
            when=is_systemd_host,
            **privilege,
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
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        if args.check:
            return
        ok = False
        try:
            _, report, _ = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Restore pass (undo the example) ==")
            try:
                _, cleanup_report, _ = await run(inventory, cleanup)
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
