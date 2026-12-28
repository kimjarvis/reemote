# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: independently written roles sharing a baseline, deduplicated.

This is a *usage* example, not part of the library. It uses the same
two-phase ``run`` flow over the real asyncssh transport as the other
composition examples and shows the first composition scenario: roles written
in isolation that each declare the same prerequisite.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated up front with ``validate_inventory``, and
every host in it takes part. Each role reads the host's static ``family`` to
pick the package manager (``dnf``/``apt``/``apk``), the escalation tool
(``sudo`` on Ubuntu and RedHat, the passwordless ``doas`` on the sudo-less
Alpine hosts) and the family's own package names, so no per-family ``when``
guard is needed to keep a host off a manager it does not have. The wrapper
guard that *is* still there -- ``sub_deploy(..., when=is_supported)`` -- states
the deploy's supported set rather than excluding any family in the fleet, and
exists to show how a guard and dedupe interact.

``role_web`` and ``role_monitoring`` both re-declare ``role_baseline``'s
request -- each under its *own* name ("Install baseline tools", "Install nginx
prerequisites", "Install monitoring prerequisites"), the way
independently written roles naturally would. ``compose(..., dedupe=True)``
still collapses them, by *effective identity* -- ``func``, args, kwargs and
the elevation axis, but **not** ``name`` -- to their first occurrence, which
keeps its name. Names are excluded from the key because they never reach the
host: they only label plan and log entries. So despite the three differing
labels (and the differing ``sub_deploy`` name prefixes on top), the plan
holds a single "baseline: Install baseline tools" entry -- first name wins.
The dispatch does not disturb that either: on one host all three copies
resolve to the *same* manager, the same package tuple and the same
escalation flag, so they stay value-identical. (Two hosts of different
families never share a dedupe decision -- each host flattens its own
stream.) Without dedupe the duplicates would remain as separate plan
entries (harmless: the package operation re-reads its own installed-package
fact at each lockstep step and reports no change).

The dedupe key is a whole-request identity, and ``role_monitoring`` exploits
a second axis of it: it re-declares the baseline a fourth time carrying an
``env`` stamp (``REEMOTE_DEMO=monitoring``). Everything else about the
request is identical to the collapsed copies, but ``env`` *participates* in
the effective identity the same way the elevation flags and the ``when``
guard do, so this copy survives dedupe as its own plan entry -- the one
request the three-way collapse does not absorb. The plan shows it beside the
collapsed baseline entry: same packages, same manager, different environment.
The stamp is a tuple of pairs rather than a dict, because every request
argument must hash, and the normalized pairs are what the key sees.

The determinism guard is unaffected: it still compares *full* request
values (name included), since both phases flatten the same composed
deploy. Dedupe itself is deterministic too -- the ``seen`` set is created
per invocation, so the prepare and apply phases collapse identically.

nginx is this scenario's vehicle, so it is also the one thing a run leaves
behind: the cleanup pass at the end stops and disables the unit (already left
down by ``role_web`` -- the stop converges) and hands the family's whole
nginx install back to its manager. The removal set names the metapackage
*and* the dependencies it pulled in, because naming the metapackage alone
leaves the daemon installed. The baseline tools (``ca-certificates``,
``curl``, ``vim``) and the troubleshooting tools (``tcpdump``, ``wget``) are
deliberately kept: they come from the base repositories, and a removal cannot
tell "installed by this run" from "shipped with the image". The env-stamped
request installs the same baseline packages a third time, so it leaves
nothing of its own to undo. Each example here installs its own payloads.

Run it with::

    uv run python examples/core/composition/composed_baseline_dedupe.py --inventory inventory.json

``--check`` stops after the plan: the dry run still gathers the
installed-package facts over SSH, so the plan shows the deduplicated
baseline (plus the surviving env-stamped copy) without sending a single
mutating command.
"""

import argparse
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
    apk,
    apt,
    compose,
    dnf,
    format_log,
    format_plan,
    op,
    openrc,
    run,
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
# ``family``: a host is never addressed by a manager it does not have, which
# is what lets one composed deploy cover the whole fleet.
PACKAGE_MODULES = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}

# The escalation tool per OS family: every request below writes system state,
# but a stock Alpine image ships no ``sudo`` binary at all -- only a
# passwordless ``doas`` -- so the ``sudo=True`` spelling that elevates on
# Ubuntu and RedHat cannot work there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The same three prerequisites, spelled the way each distribution names them:
# ``vim-minimal`` is RHEL's, ``vim-tiny`` Debian's, and Alpine's ``vim`` is the
# full editor (its base image ships neither of the other two).
BASELINE_PACKAGES = {
    "Ubuntu": ("ca-certificates", "curl", "vim-tiny"),
    "RedHat": ("ca-certificates", "curl", "vim-minimal"),
    "Alpine": ("ca-certificates", "curl", "vim"),
}

# One web server per fleet, and it is nginx everywhere: the Debian/Ubuntu deb and
# the rpm/apk packages differ in whether installing them starts the daemon (only
# the deb does), but apache2 and nginx both bind port 80, so a fleet that installed
# both would fail whichever transaction came second. nginx is the server this
# directory's handler example drives, so every role follows it. Alpine
# splits the OpenRC init script out of the daemon apk, hence the second package.
WEB_PACKAGES = {"Ubuntu": ("nginx",), "RedHat": ("nginx",), "Alpine": ("nginx", "nginx-openrc")}
WEB_SERVICE = "nginx"

# What each family's nginx transaction actually leaves installed, metapackage
# and dependencies named: Ubuntu's ``nginx`` pulls ``nginx-core`` and
# ``nginx-common``, the RedHat build splits ``nginx-core``/``nginx-filesystem``
# off the daemon, and Alpine keeps the OpenRC script in its own apk. This is
# the *removal* set the cleanup hands back; a name that is not installed is
# simply not in the removal set the fact gate produces.
WEB_REMOVAL_PACKAGES = {
    "Ubuntu": ("nginx", "nginx-core", "nginx-common"),
    "RedHat": ("nginx", "nginx-core", "nginx-filesystem"),
    "Alpine": ("nginx", "nginx-openrc"),
}


def web_removal_packages(family: str) -> tuple[str, ...]:
    """The names to hand back for this family, empty for a family none of that.

    A helper rather than an inline ``WEB_REMOVAL_PACKAGES.get(...)`` because the
    request arguments are what the immutable-container rule covers, and a mapping
    lookup spelled at the call site reads as the mapping itself.
    """
    return WEB_REMOVAL_PACKAGES.get(family, ())


# The monitoring role's troubleshooting tools carry the same names everywhere.
TROUBLESHOOTING_PACKAGES = ("tcpdump", "wget")

#: The families this deploy knows how to serve; every host in the demo
#: inventory is one of them, so nothing is skipped for being unknown.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool.

    Exactly one of ``sudo``/``doas``/``su`` is ever set, so a request states
    one opinion about elevation and stays comparable -- and deduplicable --
    against the copies the other roles declare.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def is_supported(host: Host) -> bool:
    """``when`` guard: the host runs a family this deploy was written for.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. Because the
    package manager is now selected *per host* instead of guarded away, the
    predicate states the deploy's supported set rather than naming one family:
    on the demo fleet it is true everywhere, and only a host of an unknown
    family (a reader's SUSE box, say) draws a ``[skipped: when guard
    is_supported]`` line.
    """
    return host.family in SUPPORTED_FAMILIES


def role_baseline(host: Host) -> Generator[OperationRequest]:
    """The prerequisite every role below assumes, stated once."""
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install baseline tools",
        packages=BASELINE_PACKAGES[host.family],
        **privilege_kwargs(host.family),
    )


def role_web(host: Host) -> Generator[OperationRequest]:
    """Web-server role: re-declares the baseline under its own name."""
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install nginx prerequisites",
        packages=BASELINE_PACKAGES[host.family],
        **privilege_kwargs(host.family),
    )
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install nginx",
        packages=WEB_PACKAGES[host.family],
        **privilege_kwargs(host.family),
    )
    # Stated intent, not a guess about the package: installed, not yet serving.
    # Debian/Ubuntu's deb postinst starts nginx and binds port 80, so this step is
    # a real change there, while the RPM and apk leave the unit inactive and
    # disabled -- the fact-gated operations they get report no change. Only the
    # verb's home and the escalation tool vary by family.
    if host.family == "Alpine":
        yield op(
            openrc.service,
            name="Leave nginx down",
            service=WEB_SERVICE,
            running=False,
            enabled=False,
            doas=True,
        )
    else:
        yield op(
            systemd.service,
            name="Leave nginx down",
            service=WEB_SERVICE,
            running=False,
            enabled=False,
            sudo=True,
        )


def role_monitoring(host: Host) -> Generator[OperationRequest]:
    """Monitoring role: the same packages again, yet another name -- twice.

    The first copy collapses into the baseline like every other bare
    re-declaration. The second carries an ``env`` stamp, which participates in
    the dedupe key the way the elevation flags do, so it survives as its own
    plan entry: the one request in the stream the collapse cannot absorb.
    """
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install monitoring prerequisites",
        packages=BASELINE_PACKAGES[host.family],
        **privilege_kwargs(host.family),
    )
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install monitoring prerequisites (env-stamped)",
        packages=BASELINE_PACKAGES[host.family],
        env=(("REEMOTE_DEMO", "monitoring"),),
        **privilege_kwargs(host.family),
    )
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install troubleshooting tools",
        packages=TROUBLESHOOTING_PACKAGES,
        **privilege_kwargs(host.family),
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Undo the demo: the unit down and off boot, then the packages handed back.

    The deploy's own two nginx barriers, inverted and folded into one pass:
    requests execute in lockstep, so every host's unit is stopped before any
    host's transaction starts. Fact-gated like the deploy it mirrors -- an
    absent unit and an absent package each read as satisfied, so a host
    nothing was installed to sends nothing. ``apt`` is the only manager of
    the three that keeps configuration files behind on a plain removal, so
    the purge flag travels with Ubuntu alone; the ``.get`` defaults keep an
    unsupported family's kwargs evaluable, its request skipped by the guard
    either way.
    """
    if host.family == "Alpine":
        yield op(
            openrc.service,
            name="Stop and disable nginx",
            service=WEB_SERVICE,
            running=False,
            enabled=False,
            **privilege_kwargs(host.family),
            when=is_supported,
        )
    else:
        yield op(
            systemd.service,
            name="Stop and disable nginx",
            service=WEB_SERVICE,
            running=False,
            enabled=False,
            **privilege_kwargs(host.family),
            when=is_supported,
        )
    yield op(
        PACKAGE_MODULES.get(host.family, apk.packages),
        name="Remove nginx",
        packages=web_removal_packages(host.family),
        present=False,
        purge=host.family == "Ubuntu",
        **privilege_kwargs(host.family),
        when=is_supported,
    )


# Prefixed per role for readable plans; the shared baseline request still
# collapses even though all three copies carry different names, because
# the dedupe key ignores names (first name wins) -- but not the env stamp,
# which the monitoring role's fourth copy carries and dedupe keeps. The
# outer ``sub_deploy`` adds the ``is_supported`` eligibility guard to every
# request at once -- the same predicate tuple on each copy, so it does not
# disturb the dedupe.
deploy = sub_deploy(
    compose(
        sub_deploy(role_baseline, name_prefix="baseline"),
        sub_deploy(role_web, name_prefix="web"),
        sub_deploy(role_monitoring, name_prefix="monitoring"),
        dedupe=True,
    ),
    when=is_supported,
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

        # --dry: prepare phase only. The deduplicated plan shows one baseline
        # entry despite three roles yielding it, on every host, plus the
        # env-stamped copy that dedupe keeps; no mutating command is sent.
        # Each host's entry names the manager its family uses.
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
            # Hand the demo's own payload back whatever happened above -- the
            # shared hosts must come back as the sweep found them (see
            # cleanup()). A cleanup failure must not replace the run's own
            # error: print it and exit non-zero only when the run succeeded.
            print("\n== Cleaning up: nginx stopped and removed ==")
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
