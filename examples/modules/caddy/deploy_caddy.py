# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deploy Caddy from its official APT repository on Debian/Ubuntu hosts.

The deploy adds prerequisites, the Cloudsmith key and repository, installs
Caddy, writes a validated Caddyfile on ``:8083`` and reconciles
``caddy.service``. The port avoids ``:80``, which the provisioned web server
owns. Configuration validation runs against the staged bytes before the live
file changes; the service reload is gated on a real content or metadata change.
DNS and firewall configuration remain the operator's responsibility.

``apt.key`` takes a controller-side stream and a required ``dest`` keyring
name, not a URL, so the key bytes, key id and repository line are imported
from the sibling ``provision_caddy.py`` -- whose older-Ubuntu deploy writes
the identical ``apt.key`` + ``apt.repo`` pair -- instead of being restated
here. Each request is fact-gated (``AptKeys``, ``AptSources``, the package
fact). The package-index refresh (``update=True``) is passed only when the
host's preflight snapshot shows missing prerequisites or an absent Caddy
package, so re-running the deploy over a converged host plans no change.

The example assumes the supporting software is already present: run the
standalone ``provision_caddy.py --inventory inventory.json --present True``
first. It does not provision Caddy itself and only imports utility functions
and shared artifact constants from that script. Every request is guarded to the
Ubuntu family and the example is self-restoring: ``main`` snapshots the default
Caddyfile content/metadata, the service state, which repository prerequisites
were absent, and whether the Caddy APT repository and signing key existed
before planning; a cleanup deploy in ``finally`` restores that state (a cleanup
failure never masks the apply error and exits non-zero only when the apply
succeeded). ``--check`` stops after the dry plan and never runs cleanup.

Run it with::

    uv run python examples/modules/caddy/deploy_caddy.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    AptKeys,
    AptPackages,
    AptSources,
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
    apt,
    caddy,
    files,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# The Cloudsmith key stream and repository artifacts live beside this script in
# provision_caddy.py; add its directory to sys.path so the import resolves
# whether the example is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_caddy import (
    CADDY_KEY,
    CADDY_KEY_DEST,
    CADDY_KEYID,
    CADDY_KEYRING_PATH,
    CADDY_REPO_FILENAME,
    CADDY_REPO_SRC,
    inventory_parser,
)

DEFAULT_PATH = "/etc/caddy/Caddyfile"
CADDYFILE = ":8083 {\n\trespond \"Caddy is running\"\n}\n"
PREREQUISITE_PACKAGES = (
    "debian-keyring",
    "debian-archive-keyring",
    "apt-transport-https",
    "curl",
)
REPO_URL = "https://dl.cloudsmith.io/public/caddy/stable/deb/debian"

# Per-host pre-deploy snapshots, captured by ``main`` before either phase. The
# cleanup deploy reads only these frozen values so its prepare and apply phases
# agree; offline the mappings are empty.
ORIGINAL_CONFIG: dict[str, tuple[str, str, str, str] | None] = {}
ORIGINAL_SERVICE: dict[str, tuple[bool, bool]] = {}
MISSING_PACKAGES: dict[str, tuple[str, ...]] = {}
CADDY_WAS_INSTALLED: dict[str, bool] = {}
KEY_WAS_PRESENT: dict[str, bool] = {}
REPO_WAS_PRESENT: dict[str, bool] = {}


def is_debian(host: Host) -> bool:
    return host.family == "Ubuntu"


def _source_matches(entry: dict) -> bool:
    """Whether one parsed ``AptSources`` entry is the Cloudsmith repository."""
    return (
        entry.get("type") == "deb"
        and entry.get("url") == REPO_URL
        and entry.get("distribution") == "any-version"
        and entry.get("components") == ["main"]
    )


async def snapshot_original(hosts: list[Host]) -> None:
    """Record the Ubuntu hosts' pre-deploy config, service, packages and repo."""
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
    states = await gather_fact(hosts, CaddyServiceState)
    enabled = await gather_fact(hosts, CaddyServiceEnabled)
    for host in hosts:
        ORIGINAL_SERVICE[host.name] = (
            states[host.name] == "active",
            bool(enabled[host.name]),
        )
    packages = await gather_fact(hosts, AptPackages)
    for host in hosts:
        installed = {entry["name"] for entry in packages[host.name]}
        MISSING_PACKAGES[host.name] = tuple(
            package for package in PREREQUISITE_PACKAGES if package not in installed
        )
        CADDY_WAS_INSTALLED[host.name] = "caddy" in installed
    keys = await gather_fact(hosts, AptKeys)
    for host in hosts:
        KEY_WAS_PRESENT[host.name] = any(
            key.get("id") == CADDY_KEYID for key in keys[host.name]
        )
    sources = await gather_fact(hosts, AptSources)
    for host in hosts:
        REPO_WAS_PRESENT[host.name] = any(
            _source_matches(entry) for entry in sources[host.name]
        )


def deploy(host: Host) -> Generator[OperationRequest]:
    refresh_prerequisites = bool(MISSING_PACKAGES.get(host.name, ()))
    refresh_caddy_index = not CADDY_WAS_INSTALLED.get(host.name, False)
    yield op(
        apt.packages,
        name="Install Caddy repository prerequisites",
        packages=PREREQUISITE_PACKAGES,
        update=refresh_prerequisites,
        sudo=True,
        when=is_debian,
    )
    yield op(
        apt.key,
        name="Add Caddy signing key",
        src=CADDY_KEY,
        dest=CADDY_KEY_DEST,
        keyid=CADDY_KEYID,
        sudo=True,
        when=is_debian,
    )
    yield op(
        apt.repo,
        name="Add Caddy APT repository",
        src=CADDY_REPO_SRC,
        filename=CADDY_REPO_FILENAME,
        sudo=True,
        when=is_debian,
    )
    yield op(
        caddy.packages,
        name="Install Caddy",
        update=refresh_caddy_index,
        sudo=True,
        when=is_debian,
    )
    yield op(
        caddy.config,
        name="Install validated Caddyfile",
        content=CADDYFILE,
        reload=True,
        sudo=True,
        when=is_debian,
    )
    yield op(caddy.service, name="Ensure Caddy running and enabled", sudo=True, when=is_debian)


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Restore the pre-deploy config, service, repository and packages."""
    if host.name not in ORIGINAL_CONFIG:
        return
    state = ORIGINAL_CONFIG[host.name]
    original_service = ORIGINAL_SERVICE.get(host.name, (False, False))
    running, enabled = original_service
    if state is None:
        yield op(
            caddy.config,
            name="Remove the example Caddyfile",
            path=DEFAULT_PATH,
            present=False,
            sudo=True,
            when=is_debian,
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
            reload=running,
            sudo=True,
            when=is_debian,
        )
    yield op(
        caddy.service,
        name="Restore caddy.service state",
        service="caddy.service",
        running=running,
        enabled=enabled,
        sudo=True,
        when=is_debian,
    )
    if not REPO_WAS_PRESENT.get(host.name, False):
        yield op(
            apt.repo,
            name="Remove the Caddy APT repository",
            src=CADDY_REPO_SRC,
            filename=CADDY_REPO_FILENAME,
            present=False,
            sudo=True,
            when=is_debian,
        )
    if not KEY_WAS_PRESENT.get(host.name, False):
        yield op(
            files.file,
            name="Remove the Caddy signing keyring",
            path=CADDY_KEYRING_PATH,
            present=False,
            sudo=True,
            when=is_debian,
        )
    missing = MISSING_PACKAGES.get(host.name, ())
    if missing:
        yield op(
            apt.packages,
            name="Remove the example repository prerequisites",
            packages=missing,
            present=False,
            sudo=True,
            when=is_debian,
        )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    all_hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_debian(host)]
        skipped = [host.name for host in all_hosts if not is_debian(host)]
        if skipped:
            print("\n== Skipped (when guard is_debian): " + ", ".join(skipped) + " ==")
        await snapshot_original(hosts)
        print("\n== Original Ubuntu state (captured for cleanup) ==")
        print(
            json.dumps(
                {
                    host.name: {
                        "config_present": ORIGINAL_CONFIG.get(host.name) is not None,
                        "service": ORIGINAL_SERVICE.get(host.name),
                        "missing_packages": MISSING_PACKAGES.get(host.name),
                        "key_present": KEY_WAS_PRESENT.get(host.name),
                        "repo_present": REPO_WAS_PRESENT.get(host.name),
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
            ok = True
        finally:
            print("\n== Restoring the pre-deploy Ubuntu state ==")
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
        await asyncio.gather(*(host.aclose() for host in all_hosts))


if __name__ == "__main__":
    asyncio.run(main())
