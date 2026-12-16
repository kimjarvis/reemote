# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: exercise ``fluent_bit.install`` on real Ubuntu and RedHat hosts.

``fluent_bit.install`` selects apt or dnf from each host's normalized Linux
family and compares the request with that package manager's installed-package
fact. An already-installed package yields no command; ``present=False`` removes
it, and ``version`` pins an exact distribution package version.

The deploy walks the operation through its states: ensure ``fluent-bit`` is
installed, repeat the request as a no-op, remove it with ``present=False``,
repeat the removal as a no-op, reinstall it, and repeat that reinstall as a
no-op. On Ubuntu the reinstall is pinned to the exact version captured from the
host's ``AptPackages`` fact; on RedHat the package is reinstalled from the
repository default, because the module's ``fluent-bit=<version>`` pin syntax is
apt's and dnf does not match it.

**Host prerequisite.** The example assumes Fluent Bit is already provisioned on
the target hosts: run the standalone
``provision_fluent_bit.py --inventory inventory.json --present True`` first. It
does not provision Fluent Bit itself and only imports utility constants and
functions from the helper.

Every request carries ``when=is_fluent_bit_host``: the guard admits only the
Ubuntu and RedHat families ``SUPPORTED_FAMILIES`` lists -- the two officially
supported Fluent Bit Linux package targets -- and skips other hosts such as
Alpine, which is not an officially supported target (musl libc, no vendor package
lane), so there is nothing to install there. The driver skips such a host as
``[skipped: when guard is_fluent_bit_host]``, commands and facts alike, and both
families this example does target escalate through ``sudo``.

The script snapshots each supported host's ``fluent-bit`` package presence and
installed version through ``AptPackages`` or ``DnfPackages``, and for a package
that was already present also snapshots whether the ``fluent-bit`` service was
active and enabled. A service state other than ``active``/``inactive`` fails the
snapshot instead of being treated as stopped. The example is self-restoring: a
cleanup deploy in ``finally`` reinstalls the package when the package was present
before (pinned to the captured apt version on Ubuntu, repository default on
RedHat) and restores its service running and enable state, or removes the package
again when the host had none, even after a failed apply, so the shared host is
left as found; ``--check`` never runs it.

Run the prepare phase to get a plan and the apply phase to execute it;
``--check`` stops after the plan without changing any host. ``run`` closes its
SSH connections, and the pytest suite never executes this script against the
network.

Run it with::

    uv run python examples/modules/fluent_bit/fluent_bit_install.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    AptPackages,
    CommandError,
    DnfPackages,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    SystemdServiceEnabled,
    SystemdServiceState,
    fluent_bit,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# The Fluent Bit provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_fluent_bit`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_fluent_bit import SUPPORTED_FAMILIES, inventory_parser

PACKAGE_NAME = "fluent-bit"
SERVICE_NAME = "fluent-bit"

# Only states whose running half is unambiguous may be snapshotted; anything else
# (None when systemctl cannot be read, failed, activating, ...) fails the
# snapshot closed rather than guessing "not running".
SNAPSHOT_SERVICE_STATES = ("active", "inactive")


class SnapshotError(RuntimeError):
    """Raised when a host's package or service state cannot be snapshotted safely."""


def is_fluent_bit_host(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact --
    the rule every ``when`` predicate follows so the guard stays stable. Fluent
    Bit publishes official packages for Ubuntu and the Red Hat family only, so an
    Alpine host is skipped on purpose and never contacted.
    """
    return host.family in SUPPORTED_FAMILIES


# Per-host pre-deployment package state: whether ``fluent-bit`` was installed and
# its captured version (None when absent). Empty at import time so the offline
# harness can drain ``deploy`` and ``restore_deploy`` without connecting.
PACKAGE_SNAPSHOT: dict[str, tuple[bool, str | None]] = {}

# Per-host service state for hosts whose package was already present:
# (was active, was enabled).
SERVICE_SNAPSHOT: dict[str, tuple[bool, bool]] = {}


def _pinned_version(host: Host, version: str | None) -> str | None:
    """The apt version pin on Ubuntu; dnf only accepts an unpinned install."""
    return version if host.family == "Ubuntu" else None


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install, no-op, remove, no-op, reinstall, no-op."""
    _present, version = PACKAGE_SNAPSHOT.get(host.name, (False, None))
    version = _pinned_version(host, version)
    yield op(
        fluent_bit.install,
        name="Ensure Fluent Bit is installed",
        present=True,
        sudo=True,
        when=is_fluent_bit_host,
    )
    yield op(
        fluent_bit.install,
        name="Ensure Fluent Bit is installed (no-op)",
        present=True,
        sudo=True,
        when=is_fluent_bit_host,
    )
    yield op(
        fluent_bit.install,
        name="Remove Fluent Bit",
        present=False,
        sudo=True,
        when=is_fluent_bit_host,
    )
    yield op(
        fluent_bit.install,
        name="Remove Fluent Bit again (no-op)",
        present=False,
        sudo=True,
        when=is_fluent_bit_host,
    )
    yield op(
        fluent_bit.install,
        name="Reinstall Fluent Bit",
        present=True,
        version=version,
        sudo=True,
        when=is_fluent_bit_host,
    )
    yield op(
        fluent_bit.install,
        name="Reinstall Fluent Bit again (no-op)",
        present=True,
        version=version,
        sudo=True,
        when=is_fluent_bit_host,
    )


async def _snapshot_packages(
    hosts: list[Host],
) -> dict[str, tuple[bool, str | None]]:
    """Read each host's ``fluent-bit`` presence and version from its manager."""
    snapshot: dict[str, tuple[bool, str | None]] = {}
    for family in SUPPORTED_FAMILIES:
        family_hosts = [host for host in hosts if host.family == family]
        if not family_hosts:
            continue
        if family == "Ubuntu":
            listings = await gather_fact(family_hosts, AptPackages)
        elif family == "RedHat":
            listings = await gather_fact(family_hosts, DnfPackages)
        else:
            continue
        for host in family_hosts:
            versions = [
                version
                for package in listings.get(host.name, [])
                if package["name"] == PACKAGE_NAME
                for version in package.get("versions", [])
            ]
            snapshot[host.name] = (
                bool(versions),
                versions[0] if versions else None,
            )
    return snapshot


async def _snapshot_services(hosts: list[Host]) -> dict[str, tuple[bool, bool]]:
    """Snapshot the fluent-bit service running and enable state for ``hosts``."""
    if not hosts:
        return {}
    states = await gather_fact(hosts, SystemdServiceState, SERVICE_NAME)
    enabled_states = await gather_fact(hosts, SystemdServiceEnabled, SERVICE_NAME)
    snapshot: dict[str, tuple[bool, bool]] = {}
    for host in hosts:
        state = states.get(host.name)
        if state not in SNAPSHOT_SERVICE_STATES:
            raise SnapshotError(
                f"{host.name}: cannot determine {SERVICE_NAME} running state: "
                f"{state!r}"
            )
        snapshot[host.name] = (
            state == "active",
            bool(enabled_states.get(host.name)),
        )
    return snapshot


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Restore the captured package version and service state."""
    package_state = PACKAGE_SNAPSHOT.get(host.name)
    if package_state is None:
        return
    present, version = package_state
    version = _pinned_version(host, version)
    if not present:
        yield op(
            fluent_bit.install,
            name="Remove the Fluent Bit package installed by the example",
            present=False,
            sudo=True,
            when=is_fluent_bit_host,
        )
        return
    yield op(
        fluent_bit.install,
        name="Restore the Fluent Bit package",
        present=True,
        version=version,
        sudo=True,
        when=is_fluent_bit_host,
    )
    service_state = SERVICE_SNAPSHOT.get(host.name)
    if service_state is None:
        return
    was_running, was_enabled = service_state
    yield op(
        fluent_bit.service,
        name="Restore the Fluent Bit service state",
        service=SERVICE_NAME,
        running=was_running,
        enabled=was_enabled,
        sudo=True,
        when=is_fluent_bit_host,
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

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_fluent_bit_host(host)]
        skipped = [host.name for host in all_hosts if not is_fluent_bit_host(host)]
        if skipped:
            print(
                "\n== Skipped (when guard is_fluent_bit_host): "
                + ", ".join(skipped)
                + " =="
            )
        PACKAGE_SNAPSHOT.clear()
        PACKAGE_SNAPSHOT.update(await _snapshot_packages(hosts))
        SERVICE_SNAPSHOT.clear()
        present_hosts = [
            host for host in hosts if PACKAGE_SNAPSHOT.get(host.name, (False, None))[0]
        ]
        SERVICE_SNAPSHOT.update(await _snapshot_services(present_hosts))

        plans, _, _ = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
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
            # Restore the package and service state whatever happened above --
            # the shared host must come back as the sweep found it. A cleanup
            # failure must not replace the apply error: print it and exit
            # non-zero only when the apply succeeded.
            print("\n== Cleaning up the example Fluent Bit package state ==")
            try:
                _, cleanup_report, _ = await run(inventory, restore_deploy)
                assert cleanup_report is not None
                print(format_log(cleanup_report))
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError, SnapshotError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command; SnapshotError reports
        # an ambiguous service state. Print it and exit non-zero -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
