# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: per-host variation keyed on static inventory data.

This is a *usage* example, not part of the library. It uses the same
two-phase ``run`` flow over the real asyncssh transport as the other
composition examples and shows the fifth composition scenario: one deploy
whose request sequence differs per host -- extra canary tooling on one
machine only -- without endangering the determinism guard.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated up front with ``validate_inventory``, and
every host in it takes part. Two independent static axes vary the schedule:
the *family* axis, which picks the package manager (``dnf``/``apt``/``apk``),
the escalation tool (``sudo`` on Ubuntu and RedHat, the passwordless ``doas``
on the sudo-less Alpine hosts) and the distro's own package names, so all
three families run real work instead of being guarded out; and the *canary*
axis, which adds one step to a single host. The
canary is not a name hard-coded in this file -- a reader's fleet would not have it
-- but the first host of whichever roster is loaded, pinned once at assembly time
by :func:`build_deploy`.

The rule: never branch on *mutable* facts inside a deploy body (the
prepare and apply phases would flatten differently and ``run_apply`` would
raise ``DeterminismError``), but branching on **static** inputs is safe.
``host.name`` and ``host.family`` come from the inventory entry and read
identically in both phases, so ``if host.name == canary`` and the family
lookups produce the same sequence per host every time the driver re-invokes
``deploy(host)``.

The per-host roles are delegated with plain ``yield from`` -- the simplest
composition, needing no helper because nothing is renamed or elevated at the
composition site. The canary role is still written as a standalone
sub-deploy so it stays independently testable and reusable.

nginx is the deploy's own payload, so the cleanup pass at the end stops and
disables the unit (already left down by ``role_web`` -- the stop converges)
and hands the family's whole nginx install back to its manager, dependencies
named: naming the metapackage alone leaves the daemon installed. The baseline
tools and the canary's debugging tools come from the base repositories and
are deliberately kept -- a removal cannot tell "installed by this run" from
"shipped with the image". Each example here installs its own payloads.

Run it with::

    uv run python examples/core/composition/composed_per_host_roles.py --inventory inventory.json

``--check`` stops after the plan: the dry run still gathers the
installed-package facts over SSH, so the plan shows the canary's extra step
without sending a single mutating command.
"""

import argparse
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
    apk,
    apt,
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
# ``family``: a host is never addressed by a manager it does not have.
PACKAGE_MODULES = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}

# The escalation tool per OS family: a stock Alpine image ships no ``sudo`` at
# all -- only a passwordless ``doas``.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The same baseline intent, spelled the way each distribution names it: RHEL's
# stripped editor is ``vim-minimal``, Debian/Ubuntu ships ``vim-tiny`` and
# Alpine's package is simply ``vim``.
BASELINE_PACKAGES = {
    "Ubuntu": ("ca-certificates", "curl", "vim-tiny"),
    "RedHat": ("ca-certificates", "curl", "vim-minimal"),
    "Alpine": ("ca-certificates", "curl", "vim"),
}
# One web server per fleet, and it is nginx everywhere: the family package tables
# differ in whether installing the server starts the daemon (only the deb does), and
# apache2 and nginx both bind port 80, so a fleet that installed both would fail
# whichever transaction came second. Alpine splits the OpenRC init script out of the
# daemon apk, hence the second package there.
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


# The canary's live-debugging tools share names across the three families.
CANARY_PACKAGES = ("strace", "tcpdump")


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def role_baseline(host: Host) -> Generator[OperationRequest]:
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install baseline tools",
        packages=BASELINE_PACKAGES[host.family],
        **privilege_kwargs(host.family),
    )


def role_web(host: Host) -> Generator[OperationRequest]:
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


def role_canary_extras(host: Host) -> Generator[OperationRequest]:
    """Extra live-debugging tooling for the canary host only."""
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install canary tooling",
        packages=CANARY_PACKAGES,
        **privilege_kwargs(host.family),
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Undo the demo: the unit down and off boot, then the packages handed back.

    The deploy's own two nginx requests, inverted and folded into one pass:
    requests execute in lockstep, so every host's unit is stopped before any
    host's transaction starts. Fact-gated like the deploy it mirrors -- an
    absent unit and an absent package each read as satisfied, so a host
    nothing was installed to sends nothing. ``apt`` is the only manager of
    the three that keeps configuration files behind on a plain removal, so
    the purge flag travels with Ubuntu alone, and the ``.get`` defaults keep
    an unexpected family's kwargs evaluable.
    """
    if host.family == "Alpine":
        yield op(
            openrc.service,
            name="Stop and disable nginx",
            service=WEB_SERVICE,
            running=False,
            enabled=False,
            **privilege_kwargs(host.family),
        )
    else:
        yield op(
            systemd.service,
            name="Stop and disable nginx",
            service=WEB_SERVICE,
            running=False,
            enabled=False,
            **privilege_kwargs(host.family),
        )
    yield op(
        PACKAGE_MODULES.get(host.family, apk.packages),
        name="Remove nginx",
        packages=web_removal_packages(host.family),
        present=False,
        purge=host.family == "Ubuntu",
        **privilege_kwargs(host.family),
    )


def build_deploy(canary: str) -> Callable[[Host], Generator[OperationRequest]]:
    """Assemble the deploy, pinning ``canary`` as the host that gets the extras.

    The name is resolved from the loaded roster by ``main`` and frozen here,
    before either phase runs, so the returned generator -- and the ``if``
    inside it -- is the same object in both passes. Every family still runs the
    shared roles; only the extra step is host-specific.
    """

    def deploy(host: Host) -> Generator[OperationRequest]:
        """Compose per host: shared roles, plus canary extras on one machine.

        The branch reads ``host.name`` -- static inventory data, identical in
        the prepare and apply phases -- so each host's request sequence is
        stable across phases and lockstep pairing works even though the hosts'
        sequences differ in length (a finished host simply idles at the
        barrier while the others run their extra step).
        """
        yield from role_baseline(host)
        yield from role_web(host)
        if host.name == canary:
            yield from sub_deploy(role_canary_extras, name_prefix="canary")(host)

    return deploy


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
        if not inventory:
            print("\nEmpty inventory; nothing to do.")
            return

        # The canary is the roster's first host, so the demo shows both faces
        # of the per-host axis on any fleet: one machine with the extra step,
        # every machine of every family with the shared ones.
        canary = inventory[0]["host"]
        deploy = build_deploy(canary)
        print(f"\n== Canary host: {canary} ==")

        # --dry: prepare phase only. The canary's plan holds one more entry
        # than its siblings'; no mutating command is sent.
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
