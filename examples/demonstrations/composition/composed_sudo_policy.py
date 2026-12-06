# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: a site-wide privilege policy over unprivileged third-party roles.

This is a *usage* example, not part of the library. It builds on
``dnf_packages.py`` (same two-phase ``run`` flow over the real asyncssh
transport) and shows the third composition scenario: role functions written
elsewhere -- here, as if by a colleague targeting a root login -- that carry
no ``sudo`` flags at all, adopted under a site policy that connects as an
ordinary user and elevates everywhere.

The inventory is read from the ``inventory.json`` in the current working directory
(validated up front with ``validate_inventory``), which holds RedHat-family hosts
alongside hosts in other families. The same ``sub_deploy`` wrapper that sets the
elevation policy also carries ``when=is_redhat``, so the redis role is eligible only on
the RedHat hosts; the driver skips it -- without reading the ``DnfPackages`` fact -- on
the Alpine and Ubuntu hosts. Privilege and eligibility are independent axes: ``sudo``
fills the unflagged requests (inner-wins), while ``when`` restricts who may run them at
all (conjunction).

``sub_deploy(role_redis, sudo=True)`` retro-fits the policy without editing
the role: ``sudo=True`` is a *forced-elevation* policy that fills in every
request which has no opinion of its own. ``sudo``/``su`` are a tri-state
(``reemote.core.Privilege``: ``ON``/``OFF``/``UNSET``), so the inheritance
rule is *inner wins* -- a request that already set ``sudo=True`` (``ON``)
passes through untouched, an unflagged one (``UNSET``) is elevated by the
policy, and a request that deliberately set ``sudo=False`` (``OFF``) opts out
and stays unprivileged. That opt-out is exactly what a plain bool could not
express: a bool cannot tell "run this one unprivileged" from "never flagged",
so a ``sudo=True`` wrapper elevated both. The wrapping is a pure request-stream
transform (``dataclasses.replace`` over the frozen ``OperationRequest``), so
prepare and apply flatten identically and the determinism guard holds.

The role below shows all three states: the install omits the flag (``UNSET``,
elevated by the policy), the boot link already asks for ``sudo=True`` (``ON``,
preserved), and a healthcheck marker deliberately sets ``sudo=False`` (``OFF``)
to stay unprivileged even under the site-wide policy -- it only touches a
world-writable path, so it needs no root. In the run log the elevated commands
render with their ``sudo`` prefix (``$ sudo dnf install -y redis``, or
``-y valkey`` on EL10) and the opt-out does not (``$ touch /tmp/redis-managed``),
since ``format_log`` maps descriptors through the same ``command_shell`` the real
transport uses.

That package name is the one detail that is not scenery: Enterprise Linux 10
dropped the ``redis`` RPM in favour of ``valkey``, a Redis-compatible fork
whose unit is ``valkey.service``, so the install, the unit and the boot link all
follow the release. ``host.family`` reads the same ``"RedHat"`` on EL9 and EL10,
and the release cannot be read inside the role -- this is the two-phase ``run``
driver, which has no barriers, and neither ``sub_deploy`` nor ``compose`` will
accept one. So :func:`resolve_redis_targets` reads ``server.LinuxDistribution``
once, control-side, before the first ``run``, and the role looks the answer up
per host. Because the table is filled before both phases, they still flatten to
the same stream and the determinism guard holds; a host with no entry -- an
offline plan, a non-RedHat host the guard skips -- falls back to ``redis``.

Run it with::

    uv run python examples/demonstrations/composition/composed_sudo_policy.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    compose,
    dnf,
    files,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    server,
    sub_deploy,
    validate_inventory,
)

# Where the distro ships the unit, and where ``systemctl enable`` records it. Both
# requests below address the unit by file name, which follows the package name.
UNIT_DIR = "/usr/lib/systemd/system"
WANTS_DIR = "/etc/systemd/system/multi-user.target.wants"

# ``(dnf package name, systemd unit stem)`` the role installs, per host, filled
# in by :func:`resolve_redis_targets`. EL10 renamed the package and the unit with
# it, so the pair cannot be a constant; the default is the EL9-and-earlier answer
# and stands in for any host whose release was never resolved.
REDIS_TARGET_DEFAULT = ("redis", "redis")
REDIS_TARGETS: dict[str, tuple[str, str]] = {}


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. The redis role
    installs through ``dnf``, so the guard keeps it (and the facts it reads)
    off the Alpine and Ubuntu hosts.
    """
    return host.family == "RedHat"


def role_redis(host: Host) -> Generator[OperationRequest]:
    """A colleague's role, written for a root login: mostly no sudo flags.

    Do not "fix" it by sprinkling ``sudo=True`` through the body -- the
    point of the example is that the elevation policy lives at the
    composition site, not inside the role. The one ``sudo=False`` below is
    not a fix either: it is a deliberate opt-out for the single command that
    must stay unprivileged, which the tri-state lets the policy honour.

    The step names are release-independent, the way a colleague would write
    them; only the package and the unit it owns change (see
    :func:`resolve_redis_targets`).
    """
    package, service = REDIS_TARGETS.get(host.name, REDIS_TARGET_DEFAULT)
    yield op(dnf.packages, name="Install redis", packages=(package,))
    yield op(
        files.link,
        name="Enable redis at boot",
        path=f"{WANTS_DIR}/{service}.service",
        target=f"{UNIT_DIR}/{service}.service",
        sudo=True,  # the author did flag this one; the policy preserves it
    )
    yield op(
        files.file,
        name="Write healthcheck marker",
        path="/tmp/redis-managed",
        present=True,
        sudo=False,  # deliberate opt-out: stays unprivileged under the policy
    )


# The policy statement: everything this role yields runs elevated, and only
# on the RedHat hosts -- ``sudo`` fills the unflagged requests (inner-wins),
# ``when`` restricts eligibility (conjunction), both at the composition site.
deploy = compose(sub_deploy(role_redis, name_prefix="redis", sudo=True, when=is_redhat))


async def resolve_redis_targets(inventory: list[dict[str, Any]]) -> None:
    """Fill :data:`REDIS_TARGETS` with the redis package each RedHat host has.

    EL10 renamed the package (``redis`` -> ``valkey``) and its unit with it, and
    ``host.family`` reads the same ``"RedHat"`` on both releases, so the release
    can only come from a fact. The role cannot yield one -- this example drives
    the two-phase ``run`` API, which has no barriers, and both ``sub_deploy`` and
    ``compose`` reject one outright -- so the read happens here instead: the
    RedHat entries are materialized, ``server.LinuxDistribution`` is gathered
    across them once, and the hosts are closed again, since the ``run`` passes
    below open their own connections. Every entry whose ``major`` parses to ten
    or higher gets the ``valkey`` pair; a missing or unparseable major keeps the
    historical ``redis`` name. Hosts in other families are never contacted and
    never entered, because the ``when`` guard skips the role on them anyway.

    An unreachable RedHat host raises ``HostConnectionError`` before anything is
    deployed; the caller's error handling is the example's own.
    """
    entries = [entry for entry in inventory if entry.get("family") == "RedHat"]
    if not entries:
        return
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        distros = await gather_fact(hosts, server.LinuxDistribution)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for entry in entries:
        major = (distros.get(entry["host"]) or {}).get("major")
        try:
            is_el10 = major is not None and int(major) >= 10
        except (TypeError, ValueError):
            is_el10 = False
        REDIS_TARGETS[entry["host"]] = (
            ("valkey", "valkey") if is_el10 else REDIS_TARGET_DEFAULT
        )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Read the release-dependent package name before either run, so the dry
        # plan and the apply phase resolve it to the same value.
        await resolve_redis_targets(inventory)
        if REDIS_TARGETS:
            print("\n== Redis package per RedHat host ==")
            print(
                ", ".join(
                    f"{name}={package}"
                    for name, (package, _unit) in sorted(REDIS_TARGETS.items())
                )
            )

        # --dry: prepare phase only. The plan already carries the wrapper's
        # names and privilege flags; no mutating command is sent. On the
        # non-RedHat hosts every step is [skipped: when guard is_redhat].
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
