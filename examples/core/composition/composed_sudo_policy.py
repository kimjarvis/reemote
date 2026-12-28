# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: a site-wide privilege policy over unprivileged third-party roles.

This is a *usage* example, not part of the library. It uses the same
two-phase ``run`` flow over the real asyncssh transport as the other
composition examples and shows the third composition scenario: role
functions written elsewhere -- here, as if by a colleague targeting a root
login -- that carry no elevation flags at all, adopted under a site policy
that connects as an ordinary user and elevates everywhere.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated up front with ``validate_inventory``, and
every host in it takes part. The same ``sub_deploy`` wrapper that sets the
elevation policy also carries
``when=is_supported``, so a host of a family this example does not know is skipped
-- without its package fact being read -- while Ubuntu, RedHat and Alpine hosts all
run the role. Privilege and eligibility are independent axes: the policy fills the
unflagged requests (inner-wins), while ``when`` restricts who may run them at all
(conjunction).

One detail the original single-host spelling hid: elevation is not one switch.
Ubuntu and RedHat hosts have ``sudo``, a stock Alpine image has no ``sudo`` binary
at all -- only a passwordless ``doas`` -- so ``sub_deploy(sudo=True)`` could never
elevate the whole fleet. The policy is therefore *composed per host*, inside a
deploy body that asks the host's static ``family`` which tool to name:

    sub_deploy(role_redis, ..., **privilege_kwargs(host.family))

``sub_deploy(role_redis, doas=True)`` -- like its ``sudo`` twin -- retro-fits the
policy without editing the role: it is a *forced-elevation* policy that fills in
every request which has no opinion of its own. Each axis is tri-state
(``reemote.core.Privilege``: ``ON``/``OFF``/``UNSET``), so the inheritance rule is
*inner wins* -- a request that already asked to be elevated (``ON``) passes through
untouched, an unflagged one (``UNSET``) is elevated by the policy, and a request
that deliberately opted out (``OFF``) stays unprivileged. That opt-out is exactly
what a plain bool could not express: a bool cannot tell "run this one unprivileged"
from "never flagged", so a forced-elevation wrapper elevated both. The wrapping is
a pure request-stream transform (``dataclasses.replace`` over the frozen
``OperationRequest``), so prepare and apply flatten identically and the determinism
guard holds.

The role below shows all three states: the install omits the flag (``UNSET``,
elevated by the policy), the boot artifact already asks to be elevated (``ON``,
preserved), and a healthcheck marker deliberately opts out (``OFF``) and stays
unprivileged even under the site-wide policy -- it only touches a world-writable
path, so it needs no root. In the run log the elevated commands render with their
tool prefix (``$ sudo dnf install -y redis`` on EL9, ``-y valkey`` on EL10,
``$ doas apk add redis redis-openrc`` on Alpine) and the opt-out does not
(``$ touch /tmp/redis-managed``), since ``format_log`` maps descriptors through the
same ``command_shell`` the real transport uses.

Even the boot artifact is family-dependent, which is why the role looks up a per
family *triple* rather than one path pair: systemd records an enable as a symlink
into ``multi-user.target.wants``, OpenRC as a symlink into a runlevel directory,
and the package names differ too. Enterprise Linux 10 is the one detail no family
table can answer -- it dropped the ``redis`` RPM in favour of ``valkey``, a
Redis-compatible fork whose unit is ``valkey.service`` -- and ``host.family`` reads
the same ``"RedHat"`` on EL9 and EL10. The release cannot be read inside the role
either: this is the two-phase ``run`` driver, which has no barriers, and neither
``sub_deploy`` nor ``compose`` will accept one. So :func:`resolve_redis_targets`
reads ``server.LinuxDistribution`` once, control-side, before the first ``run``, and
the role looks the answer up per host. Because the table is filled before both
phases, they still flatten to the same stream and the determinism guard holds; a
host with no entry -- an offline plan, or a non-RedHat host, whose family table
already has the right names -- falls back to that family's default.

Everything the role writes is this example's own payload, so the cleanup
pass at the end undoes it through the same per-host triple the role reads --
an EL10 host's ``valkey`` names are removed with the same
release-dependent answer the install used. The pass states its own
escalation flags explicitly instead of riding a wrapper: the marker removal
keeps the role's deliberate ``OFF``, and the link, service and package
removals name the family's tool directly. In the reverse of the install
order, the unit goes down before its boot link is deleted, and the packages
are handed back last -- dependencies named, because removing the metapackage
alone leaves the daemon installed.

Run it with::

    uv run python examples/core/composition/composed_sudo_policy.py --inventory inventory.json

``--check`` stops after the plan: the dry run still gathers facts over SSH
(the release read happens first, read-only), so the plan shows the policy's
elevated and opt-out requests without sending a single mutating command.
"""

import argparse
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
    apk,
    apt,
    dnf,
    files,
    format_log,
    format_plan,
    gather_fact,
    op,
    openrc,
    run,
    server,
    sub_deploy,
    systemd,
    validate_inventory,
)


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser for this example's inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser

# The package manager per OS family, selected from the host's static
# ``family``: a host is never addressed by a manager it does not have.
PACKAGE_MODULES = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}

# The escalation tool per OS family: a stock Alpine image ships no ``sudo`` at
# all -- only a passwordless ``doas``.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# Where systemd ships the unit and where ``systemctl enable`` records it, and the
# OpenRC equivalents: ``/etc/init.d`` holds the init script a package installs,
# ``/etc/runlevels/default`` the symlink that starts it at boot.
UNIT_DIR = "/usr/lib/systemd/system"
WANTS_DIR = "/etc/systemd/system/multi-user.target.wants"
INIT_DIR = "/etc/init.d"
RUNLEVEL_DIR = "/etc/runlevels/default"

# The healthcheck marker the role touches unprivileged. Named here rather than
# inline because it is this example's own scratch file: the cleanup pass below
# removes it through the same constant, so the undo cannot drift from the
# write.
MARKER_PATH = "/tmp/redis-managed"

# Per family: the packages to install, then the ``(link, target)`` pair that
# enables the service at boot. The same tuple is what the cleanup hands back,
# so every package the install pulls in is named here: Alpine splits the init
# script into its own ``redis-openrc`` subpackage, so the service needs two
# packages before the symlink it links to exists, and Ubuntu's ``redis-server``
# deb drags ``redis-tools`` in as a hard dependency that a plain apt removal
# would leave installed.
BOOT_TARGETS: dict[str, tuple[tuple[str, ...], str, str]] = {
    "Ubuntu": (("redis-server", "redis-tools"), f"{WANTS_DIR}/redis-server.service", f"{UNIT_DIR}/redis-server.service"),
    "RedHat": (("redis",), f"{WANTS_DIR}/redis.service", f"{UNIT_DIR}/redis.service"),
    "Alpine": (("redis", "redis-openrc"), f"{RUNLEVEL_DIR}/redis", f"{INIT_DIR}/redis"),
}

# ``(packages, link, target)`` resolved per host by :func:`resolve_redis_targets`
# -- only for the family whose answer is release-dependent. An entry overrides the
# family default entirely, and stands in for both phases because it is filled
# before either of them runs.
REDIS_TARGETS: dict[str, tuple[tuple[str, ...], str, str]] = {}

#: The families this deploy knows how to serve; every host in the demo
#: inventory is one of them, so nothing is skipped for being unknown.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")


def privilege_kwargs(family: str, *, elevate: bool = True) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool.

    Exactly one of ``sudo``/``doas``/``su`` is ever named, so a request states
    one opinion about elevation; ``elevate=False`` is how a request states the
    opposite one on that same axis instead of on a tool it does not have.
    """
    return {BECOME_METHODS.get(family, "sudo"): elevate}


def is_supported(host: Host) -> bool:
    """``when`` guard: the host runs a family this deploy was written for.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. The redis role
    now dispatches manager, tool and paths per family, so the guard states the
    deploy's supported set rather than naming one family.
    """
    return host.family in SUPPORTED_FAMILIES


def role_redis(host: Host) -> Generator[OperationRequest]:
    """A colleague's role, written for a root login: mostly no elevation flags.

    Do not "fix" it by sprinkling ``sudo=True`` through the body -- the
    point of the example is that the elevation policy lives at the
    composition site, not inside the role. The two flagged requests below are
    not fixes either: the boot artifact is the author's own ``ON``, which the
    policy preserves, and the marker is a deliberate ``OFF`` for the single
    command that must stay unprivileged, which the tri-state lets the policy
    honour. Both name the *family's* tool, because opting out of ``sudo`` on a
    host that elevates with ``doas`` would say nothing at all.

    The step names are release-independent, the way a colleague would write
    them; only the packages and the boot artifact they link change (see
    :data:`BOOT_TARGETS` and :func:`resolve_redis_targets`).
    """
    packages, link, target = REDIS_TARGETS.get(host.name) or BOOT_TARGETS[host.family]
    yield op(PACKAGE_MODULES[host.family], name="Install redis", packages=packages)
    yield op(
        files.link,
        name="Enable redis at boot",
        path=link,
        target=target,
        **privilege_kwargs(host.family),  # the author did flag this one; preserved
    )
    yield op(
        files.file,
        name="Write healthcheck marker",
        path=MARKER_PATH,
        present=True,
        # deliberate opt-out: stays unprivileged under the site-wide policy
        **privilege_kwargs(host.family, elevate=False),
    )


# The policy statement, composed per host: everything the role yields runs
# elevated with the tool that host actually has, and only on a supported family
# -- the flag fills the unflagged requests (inner-wins), ``when`` restricts
# eligibility (conjunction), and both are set at the composition site.
def deploy(host: Host) -> Generator[OperationRequest]:
    yield from sub_deploy(
        role_redis,
        name_prefix="redis",
        when=is_supported,
        **privilege_kwargs(host.family),
    )(host)


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Undo the demo through the same per-host triple the role reads.

    The role's three writes, inverted in the reverse of their order. The
    release-dependent answer matters as much here as at install time: an EL10
    host's ``valkey`` unit and package are named by the triple
    :func:`resolve_redis_targets` filled, so the undo cannot miss the renamed
    daemon. Flags are stated directly rather than ridden through a wrapper:
    the marker removal keeps the role's deliberate ``OFF``, and the stop,
    link and package removals name the family's tool. A host whose family no
    table answers sends nothing at all -- the safety rail the wrapper's
    ``when`` guard provides the deploy.
    """
    triple = REDIS_TARGETS.get(host.name) or BOOT_TARGETS.get(host.family)
    if triple is None:
        return
    packages, link, target = triple
    # The unit name falls out of the boot artifact the role linked: the
    # systemd target is the unit file, the OpenRC one the init script.
    unit = target.rsplit("/", 1)[-1].removesuffix(".service")
    yield op(
        openrc.service if host.family == "Alpine" else systemd.service,
        name=f"Stop {unit}",
        service=unit,
        running=False,
        **privilege_kwargs(host.family),
    )
    yield op(
        files.link,
        name=f"Disable {unit} at boot",
        path=link,
        present=False,
        **privilege_kwargs(host.family),
    )
    yield op(
        files.file,
        name=f"Remove {MARKER_PATH}",
        path=MARKER_PATH,
        present=False,
        # the marker's own deliberate opt-out, preserved on the way out
        **privilege_kwargs(host.family, elevate=False),
    )
    yield op(
        PACKAGE_MODULES.get(host.family, apk.packages),
        name="Remove redis",
        packages=packages,
        present=False,
        purge=host.family == "Ubuntu",
        **privilege_kwargs(host.family),
    )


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
    or higher gets the ``valkey`` triple; a missing or unparseable major keeps the
    historical ``redis`` name. Hosts in other families are never contacted and
    never entered, because :data:`BOOT_TARGETS` already answers for them.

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
        REDIS_TARGETS[entry["host"]] = BOOT_TARGETS["RedHat"] if not is_el10 else (
            ("valkey",),
            f"{WANTS_DIR}/valkey.service",
            f"{UNIT_DIR}/valkey.service",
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

        # Read the release-dependent package name before either run, so the dry
        # plan and the apply phase resolve it to the same value.
        await resolve_redis_targets(inventory)
        if REDIS_TARGETS:
            print("\n== Redis package per RedHat host ==")
            print(
                ", ".join(
                    f"{name}={packages[0]}"
                    for name, (packages, _link, _target) in sorted(REDIS_TARGETS.items())
                )
            )

        # --dry: prepare phase only. The plan already carries the wrapper's
        # names and privilege flags; no mutating command is sent. On a host of
        # an unsupported family every step is [skipped: when guard is_supported].
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Undo the role's three writes whatever happened above -- the
            # shared hosts must come back as the sweep found them (see
            # cleanup()). A cleanup failure must not replace the run's own
            # error: print it and exit non-zero only when the run succeeded.
            print("\n== Cleaning up: redis stopped and removed ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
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
