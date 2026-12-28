# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage and inspect Caddyfiles with ``caddy.config`` and ``caddy.CaddyConfig``.

The deploy exercises the operation's parameters: the default Caddyfile is
validated, installed with its metadata and reloaded on systemd families; a
custom path is installed with an explicit mode, owner and group and then re-run
to show convergence; a third path is installed with ``validate=False`` and
removed again with ``present=False`` to cover the skip-validation and removal
branches. The reloaded default Caddyfile listens on ``:8083`` rather than
``:80`` so it does not collide with the provisioned web server; the custom and
unvalidated files are validation-only and never loaded. After the apply phase
the script gathers ``CaddyConfig`` for the default and custom paths.

The example assumes the supporting software is already present: run the
standalone ``provision_caddy.py --inventory inventory.json --present True``
first. It does not provision Caddy itself and only imports utility functions
from that script. It is self-restoring: the default Caddyfile through a
pre-deploy content and metadata snapshot plus the systemd service state, and the
custom-path files are removed in a cleanup deploy in ``finally`` (a cleanup
failure never masks the apply error and exits non-zero only when the apply
succeeded). ``--check`` stops after the dry plan and never runs the cleanup.

Elevation is per family too: Ubuntu and RedHat allow passwordless ``sudo``, while
a stock Alpine image ships only a passwordless ``doas``, so the request spreads
``privilege_kwargs(host.family)``; the ``reload`` trigger stays off on Alpine
because it renders a ``systemctl`` call that OpenRC has no equivalent of.

Run it with::

    uv run python examples/modules/caddy/caddy_config.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CaddyConfig,
    CaddyServiceEnabled,
    CaddyServiceState,
    CommandError,
    File,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    caddy,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_caddy`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_caddy import inventory_parser, privilege_kwargs

DEFAULT_PATH = "/etc/caddy/Caddyfile"
CUSTOM_PATH = "/etc/caddy/reemote-example.Caddyfile"
UNVALIDATED_PATH = "/etc/caddy/reemote-example-unvalidated.Caddyfile"
CADDYFILE = ":8083 {\n\trespond \"Caddy is running\"\n}\n"
CUSTOM_CADDYFILE = ":8080 {\n\trespond \"Custom Caddyfile\"\n}\n"
UNVALIDATED_CADDYFILE = ":8081 {\n\trespond \"Unvalidated Caddyfile\"\n}\n"

# Per-host pre-deploy snapshots, captured by ``main`` before either phase. The
# cleanup deploy reads only these frozen values so its prepare and apply phases
# agree; offline the mappings are empty.
ORIGINAL_CONFIG: dict[str, tuple[str, str, str, str] | None] = {}
ORIGINAL_SERVICE: dict[str, tuple[bool, bool]] = {}


def is_systemd_host(host: Host) -> bool:
    """``when`` guard: keep service requests on systemd families.

    Reads only static inventory data (``host.family``); the Alpine family boots
    OpenRC, where ``systemctl`` is absent.
    """
    return host.family in {"Ubuntu", "RedHat"}


async def snapshot_original(hosts: list[Host]) -> None:
    """Record each host's default Caddyfile content/metadata and service state."""
    if not hosts:
        return
    contents = await gather_fact(hosts, CaddyConfig, DEFAULT_PATH)
    stats = await gather_fact(hosts, File, DEFAULT_PATH)
    for host in hosts:
        content = contents.get(host.name)
        if content is None:
            ORIGINAL_CONFIG[host.name] = None
        else:
            meta = stats.get(host.name)
            if isinstance(meta, dict):
                ORIGINAL_CONFIG[host.name] = (
                    content,
                    str(meta["mode"]),
                    str(meta["user"]),
                    str(meta["group"]),
                )
            else:
                ORIGINAL_CONFIG[host.name] = (content, "644", "root", "caddy")
    systemd_hosts = [host for host in hosts if is_systemd_host(host)]
    if systemd_hosts:
        states = await gather_fact(systemd_hosts, CaddyServiceState)
        enabled = await gather_fact(systemd_hosts, CaddyServiceEnabled)
        for host in systemd_hosts:
            ORIGINAL_SERVICE[host.name] = (
                states[host.name] == "active",
                bool(enabled[host.name]),
            )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install validated, metadata-bearing and unvalidated Caddyfiles."""
    yield op(
        caddy.config,
        name="Install validated Caddyfile",
        content=CADDYFILE,
        reload=host.family != "Alpine",
        **privilege_kwargs(host.family),
    )
    yield op(
        caddy.config,
        name="Install custom-path Caddyfile with metadata",
        path=CUSTOM_PATH,
        content=CUSTOM_CADDYFILE,
        mode="0640",
        user="root",
        group="caddy",
        validate=True,
        reload=False,
        **privilege_kwargs(host.family),
    )
    yield op(
        caddy.config,
        name="Verify custom-path Caddyfile (no-op)",
        path=CUSTOM_PATH,
        content=CUSTOM_CADDYFILE,
        mode="0640",
        user="root",
        group="caddy",
        validate=True,
        reload=False,
        **privilege_kwargs(host.family),
    )
    yield op(
        caddy.config,
        name="Install unvalidated Caddyfile",
        path=UNVALIDATED_PATH,
        content=UNVALIDATED_CADDYFILE,
        validate=False,
        reload=False,
        **privilege_kwargs(host.family),
    )
    yield op(
        caddy.config,
        name="Remove unvalidated Caddyfile",
        path=UNVALIDATED_PATH,
        present=False,
        **privilege_kwargs(host.family),
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example Caddyfiles and restore the captured state."""
    yield op(
        caddy.config,
        name="Remove custom-path Caddyfile",
        path=CUSTOM_PATH,
        present=False,
        **privilege_kwargs(host.family),
    )
    yield op(
        caddy.config,
        name="Remove unvalidated Caddyfile",
        path=UNVALIDATED_PATH,
        present=False,
        **privilege_kwargs(host.family),
    )
    if host.name not in ORIGINAL_CONFIG:
        return
    state = ORIGINAL_CONFIG[host.name]
    original_service = ORIGINAL_SERVICE.get(host.name)
    running = original_service[0] if original_service is not None else False
    if state is None:
        yield op(
            caddy.config,
            name="Remove the example default Caddyfile",
            path=DEFAULT_PATH,
            present=False,
            **privilege_kwargs(host.family),
        )
    else:
        content, mode, user, group = state
        yield op(
            caddy.config,
            name="Restore the pre-existing Caddyfile",
            path=DEFAULT_PATH,
            content=content,
            mode=mode,
            user=user,
            group=group,
            validate=True,
            reload=running and is_systemd_host(host),
            **privilege_kwargs(host.family),
        )
    if original_service is not None:
        service_running, service_enabled = original_service
        yield op(
            caddy.service,
            name="Restore caddy.service state",
            service="caddy.service",
            running=service_running,
            enabled=service_enabled,
            sudo=True,
            when=is_systemd_host,
        )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        hosts = [Host.from_inventory(entry) for entry in inventory]
        await snapshot_original(hosts)
        print("\n== Original Caddyfile and service state (captured for cleanup) ==")
        print(
            json.dumps(
                {
                    host.name: {
                        "config_present": ORIGINAL_CONFIG.get(host.name) is not None,
                        "service": ORIGINAL_SERVICE.get(host.name),
                    }
                    for host in hosts
                }
            )
        )

        plans, _, _ = await run(inventory, deploy, dry=True)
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
            # ``run`` closes the hosts it owns, so read the applied files back
            # over this script's still-open hosts list (closed in ``finally``).
            default_contents = await gather_fact(hosts, CaddyConfig, DEFAULT_PATH)
            custom_contents = await gather_fact(hosts, CaddyConfig, CUSTOM_PATH)
            for host in hosts:
                print(f"== {host.name} ==")
                print(f"default: {default_contents[host.name]!r}")
                print(f"custom: {custom_contents[host.name]!r}")
            ok = True
        finally:
            # Remove the example files and restore the captured Caddyfile and
            # service state whatever happened above -- the shared host must come
            # back as the sweep found it. A cleanup failure must not replace the
            # apply error: print it and exit non-zero only when apply succeeded.
            print("\n== Cleaning up the example Caddyfiles ==")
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
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
