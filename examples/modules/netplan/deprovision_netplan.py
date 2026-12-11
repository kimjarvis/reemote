# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision netplan after the netplan directory's examples.

This is a *usage* example, not part of the library. The directory ensures netplan
through ``provision_netplan.py`` -- the ``netplan.io`` deb on Ubuntu, which ships it
as its default network generator, and the EPEL ``netplan`` RPM on Enterprise Linux,
which does not carry it in any base repository::

    sudo dnf -y remove netplan   # RedHat only (what provision_netplan installed)

Only the Enterprise Linux install is a provisioning *delta*, so only it is taken
back off. Ubuntu's ``netplan.io`` is base-image-owned -- the host came with it and
the whole network stack depends on it -- so purging it would strip distro tooling
rather than restore the pre-sweep state, and the Ubuntu deploy is deliberately empty.
``epel-release`` is kept too: it is a shared repository package other examples in the
fleet install from, not this directory's payload. The managed drop-ins the examples
write (``/etc/netplan/99-reemote-*.yaml``) are already removed by the examples
themselves -- each is self-restoring -- so there is no file to delete here.

One barrier, fact-gated so a host without the RPM (the Ubuntu family, or a re-run
after teardown) sends nothing: ``dnf.packages`` with ``present=False`` removes
``netplan`` through the host's own manager. netplan owns no long-running unit of its
own -- it is a generator, not a daemon -- so there is no service to stop first.

Before that removal comes a second, read-only pass the examples cannot make for
themselves: a resolver self-check over every netplan host. ``netplan_apply.py`` runs
``netplan try --timeout 30`` against the interface carrying its own SSH session, and
the reconfiguration that follows drops and re-takes the lease; on some hosts the
re-take never hands the DNS scope back to ``resolved``, leaving networkd holding a
server that name service cannot see -- the host still pings an IP and still has a
route, but every lookup fails, and a later directory's package install then dies on
a fetch error that names nothing nearby. ``getent hosts`` on one control name asks
the question directly (an exit-code-only ``apt-get update`` answers 0 while every
fetch fails, so it is not the probe), and a host that fails gets exactly one repair:
``networkctl reload``, gated on ``systemd-networkd`` actually running so an
Enterprise Linux box whose links belong to NetworkManager is left alone. The probe
runs again after it; a host still without name service is *reported*, not raised --
the teardown's own job is the package, and a lab with no external DNS is a host
condition rather than an example defect. The order is the point: a host that cannot
resolve names is repaired before a transaction that may need to fetch metadata, and
a teardown that leaves the fleet resolvable keeps the fault from travelling nine rows
and two directories downstream.

The module is runnable on its own::

    uv run python examples/modules/netplan/deprovision_netplan.py
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    dnf,
    gather_action,
    op,
    run,
    validate_inventory,
)

# The RPM provision_netplan installs on Enterprise Linux, removed again here. A
# module-level tuple so the request kwargs stay hashable and identical across the
# prepare and apply phases.
REDHAT_NETPLAN_PACKAGES = ("netplan",)

# The families the directory's examples guard on (their ``is_netplan_host``): the
# two that carry a netplan generator, and therefore the only ones whose apply or
# ``netplan try`` could have left the running stack out of step with resolved.
NETPLAN_FAMILIES = ("Ubuntu", "RedHat")

# The resolver control: one name only name service can answer for. It is not a
# package mirror on purpose -- a lookup that fails because egress is closed would
# be read as a resolver fault -- and ``getent`` asks the host's own NSS stack, so a
# stale ``/etc/hosts`` line cannot answer for it either. The read is unprivileged:
# it observes, it never changes anything.
RESOLVER_CONTROL = "pypi.org"
RESOLVER_PROBE_COMMAND = f"getent hosts {RESOLVER_CONTROL}"

# The single repair a host that fails the probe is given. networkd re-reads its
# links and re-attaches the DNS scope, and the short pause lets the reconfigure
# settle before the re-probe. ``is-active`` gates it: where the links belong to
# NetworkManager, reloading an idle networkd is a no-op at best.
NETWORKD_RELOAD_COMMAND = (
    "if systemctl is-active --quiet systemd-networkd; then "
    "networkctl reload && sleep 2; "
    "fi"
)


def uninstall_netplan_redhat(host: Host) -> Generator[OperationRequest]:
    """Remove the EPEL ``netplan`` RPM (fact-gated on the installed-packages fact)."""
    yield op(
        dnf.packages,
        name="Remove netplan",
        packages=REDHAT_NETPLAN_PACKAGES,
        present=False,
        sudo=True,
    )


# Family teardown deploys. Ubuntu is absent: its ``netplan.io`` is a base-image
# package the examples only asserted was present, never installed, so there is
# nothing to remove; Alpine never installed anything.
PACKAGE_REMOVERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": uninstall_netplan_redhat,
}


async def _probe_resolver(entries: list[dict[str, Any]]) -> list[str]:
    """Return the hosts that cannot resolve :data:`RESOLVER_CONTROL` right now.

    One unprivileged ``Shell`` action fanned out over ``entries``; the exit status
    is the answer, so a non-zero result is data rather than a raised
    ``CommandError`` (only an unreachable host or a refused credential raises, from
    the fan-out itself). ``gather_action`` closes the connections it opened, and
    the ``finally`` closes every host again so a raise cannot leak a session.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=RESOLVER_PROBE_COMMAND)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return sorted(
        name for name, result in results.items() if result["exit_status"] != 0
    )


async def check_resolver(entries: list[dict[str, Any]]) -> list[str]:
    """Probe name service on every netplan host, repair once, report the rest.

    Returns the hosts that still cannot resolve :data:`RESOLVER_CONTROL` after
    their one ``networkctl reload`` -- empty on a healthy fleet, which is the
    normal case and prints nothing at all. A host that fails the first probe is
    named on stdout, reloaded, and probed again; one that still fails is named on
    stderr as a warning, because a teardown cannot fix a host whose DNS was already
    broken by something outside this directory, and pretending otherwise would
    blame the examples for a host condition. Transport and escalation errors
    propagate, exactly as they do for the package barrier.
    """
    failing = await _probe_resolver(entries)
    if not failing:
        return []
    print(
        f"== Resolver self-check: no answer for {RESOLVER_CONTROL} on "
        + ", ".join(failing)
        + ", reloading networkd =="
    )
    by_host = {entry["host"]: entry for entry in entries}
    repair = [by_host[name] for name in failing]
    hosts = [Host.from_inventory(entry) for entry in repair]
    try:
        await gather_action(hosts, Shell, command=NETWORKD_RELOAD_COMMAND, sudo=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    still = await _probe_resolver(repair)
    if not still:
        print(
            "== Resolver self-check: name service restored on "
            + ", ".join(failing)
            + " =="
        )
        return []
    print(
        f"== WARNING ({', '.join(still)}): still cannot resolve {RESOLVER_CONTROL} "
        "after a networkd reload; lookups on this host will fail ==",
        file=sys.stderr,
    )
    return still


async def deprovision_netplan(inventory: list[dict[str, Any]]) -> list[str]:
    """Check the fleet still resolves, then take the netplan RPM back off.

    The resolver self-check runs first and across both netplan families (see
    :func:`check_resolver`): a host that cannot look up a name is repaired before a
    package transaction that may need to fetch metadata, and it is the step that
    keeps an apply-induced resolver fault inside this directory. The removal stays
    RedHat-only and fact-gated.

    Returns the netplan hosts left without name service -- empty when the fleet is
    healthy. Same error contract as the directory's examples:
    ``HostConnectionError`` / ``PrivilegeError`` for transport and escalation
    failures, ``CommandError`` naming the host for a failing package transaction.
    """
    netplan_entries = [
        entry for entry in inventory if entry.get("family") in NETPLAN_FAMILIES
    ]
    unresolved = await check_resolver(netplan_entries) if netplan_entries else []

    for family, deploy in PACKAGE_REMOVERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)
    return unresolved


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    netplan_hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in NETPLAN_FAMILIES
    ]
    removable = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in PACKAGE_REMOVERS
    ]
    if not netplan_hosts:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family: nothing to check "
            "and nothing to remove =="
        )
        return

    if removable:
        print(f"== Deprovisioning netplan on: {', '.join(removable)} ==")
    else:
        print(
            "== No RedHat host carries a netplan install to remove; the resolver "
            "self-check still runs =="
        )
    try:
        unresolved = await deprovision_netplan(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if unresolved:
        # The warning above already named the cause; say plainly that the
        # teardown finished but this fleet did not leave resolvable.
        print(
            "== netplan removed; "
            + ", ".join(unresolved)
            + " still has no name service =="
        )
        return

    print(
        "== netplan removed (RedHat hosts back to their pre-sweep state) and every "
        "netplan host resolves again =="
    )


if __name__ == "__main__":
    asyncio.run(main())
