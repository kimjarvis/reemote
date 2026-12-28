# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: patch-window deploys -- the same roles, different intent.

This is a *usage* example, not part of the library. It uses the same
two-phase ``run`` flow over the real asyncssh transport as the other
composition examples and shows the sixth composition scenario: one package
list driving two different deploys -- a normal "ensure installed" run and a
patch-window run that upgrades the same packages.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated up front with ``validate_inventory``, and
every host in it takes part. Both composed deploys carry
``when=is_supported`` on their ``sub_deploy`` wrapper, so a host of a family
this example does not know is skipped -- without its package fact being read
-- while Ubuntu, RedHat and Alpine hosts all run real steps. The guard lives
at the composition site, not inside ``package_role``, so the factory stays a
pure package-list-to-deploy transform.

``package_role`` is a *factory*: it takes a package set (as ``*packages``,
which naturally yields the tuple ``OperationRequest`` kwargs must stay
hashable with) plus the ``latest`` flag, and returns a deploy-shaped
callable. Two more things are resolved *inside* that callable, from the
host's static ``family``: the manager (``dnf``/``apt``/``apk``) and the
escalation tool (``sudo`` on Ubuntu and RedHat, the passwordless ``doas`` on
the sudo-less Alpine hosts). The intent difference still lives entirely in the
manager's options: ``latest=False`` only installs missing packages, while
``latest=True`` additionally upgrades every installed, unpinned package
(``dnf update -y``, ``apt-get --only-upgrade install``, ``apk upgrade``).

Because a factory produces a fresh callable per intent, patch Tuesday is a
different *composed* deploy over the same package list -- no duplicated
role code, and each composed deploy is a pure function of the host, so
both satisfy the determinism guard.

This example prepares both deploys read-only (``dry=True``) so the two
plans can be compared, then really runs only the patch deploy: on hosts
missing the packages it installs them, and on hosts that have them it
upgrades them.

The patch deploy is what a run leaves behind, so the cleanup pass at the end
stops and disables the unit (Ubuntu's deb postinst started it during the
install -- the only family where that stop is a real change) and hands the
family's whole nginx install back to its manager, dependencies named:
naming the metapackage alone leaves the daemon installed. One caveat is
genuinely irreversible: on a host that *already* carried nginx, the patch
window upgraded it in place, and no operation here can downgrade it back --
on the reinitialized demo fleet the hosts start without nginx, so the
cleanup restores exactly the state it found.

Run it with::

    uv run python examples/core/composition/composed_patch_window.py --inventory inventory.json

``--check`` stops after the two plans: both dry runs still gather the
installed-package facts over SSH, so the plans show install-intent and
patch-intent side by side without sending a single mutating command.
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
# ``family``: a host is never addressed by a manager it does not have.
PACKAGE_MODULES = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}

# The escalation tool per OS family: a stock Alpine image ships no ``sudo`` at
# all -- only a passwordless ``doas``.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The packages a patch window covers. ``nginx`` is one of the few web-stack
# names all three managers spell identically (unlike ``httpd``/``apache2``), so
# a single list really does serve the whole fleet and the only difference
# between the two deploys below is the ``latest`` flag.
WEB_PACKAGES = ("nginx",)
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


#: The families this deploy knows how to serve; every host in the demo
#: inventory is one of them, so nothing is skipped for being unknown.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family this deploy was written for.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows so
    both deploy phases reach the same eligibility decision. The manager is
    selected per host rather than guarded away, so the predicate names the
    deploy's supported set instead of a single family.
    """
    return host.family in SUPPORTED_FAMILIES


def package_role(
    *packages: str, latest: bool = False
) -> Callable[[Host], Generator[OperationRequest]]:
    """Factory: build a sub-deploy ensuring one fixed package set.

    ``*packages`` is a tuple, satisfying the hashability rule for
    ``OperationRequest`` kwargs; ``latest`` selects the intent -- install
    missing packages only, or also upgrade the installed ones.
    """

    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(
            PACKAGE_MODULES[host.family],
            name=f"Ensure {', '.join(packages)}",
            packages=packages,
            latest=latest,
            **privilege_kwargs(host.family),
        )

    return deploy


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Undo the patch window's payload: the unit down, then handed back.

    The two nginx barriers folded into one pass: requests execute in
    lockstep, so every host's unit is stopped before any host's transaction
    starts. Fact-gated like the deploys it mirrors -- an absent unit and an
    absent package each read as satisfied, so a host nothing was installed to
    sends nothing. ``apt`` is the only manager of the three that keeps
    configuration files behind on a plain removal, so the purge flag travels
    with Ubuntu alone; the ``.get`` defaults keep an unsupported family's
    kwargs evaluable, its request skipped by the guard either way.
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


# Two intents over the same package list, each a composed deploy. The
# ``is_supported`` guard sits on the wrapper, so the inner factory request needs
# no guard of its own -- ``when`` composes down to every request it yields.
install_deploy = compose(
    sub_deploy(package_role(*WEB_PACKAGES), name_prefix="web", when=is_supported),
)
patch_deploy = compose(
    sub_deploy(
        package_role(*WEB_PACKAGES, latest=True),
        name_prefix="web-patch",
        when=is_supported,
    ),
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

        # --dry both intents: prepare phase only, facts gathered read-only
        # over SSH, so the plans show what each would do to the real hosts.
        # Every host gets a step; the two plans differ only in the name prefix
        # and the ``latest`` flag each request carries.
        install_plans, _, _hosts = await run(inventory, install_deploy, dry=True)
        print("\n== Install plan (prepare phase, --dry) ==")
        print(format_plan(install_plans))

        patch_plans, _, _hosts = await run(inventory, patch_deploy, dry=True)
        print("\n== Patch plan (prepare phase, --dry) ==")
        print(format_plan(patch_plans))

        if args.check:
            return

        ok = False
        try:
            # Real run of the patch deploy only: installs where missing,
            # upgrades where present (``dnf update -y nginx`` /
            # ``apt-get --only-upgrade install nginx`` / ``apk upgrade nginx``).
            _plans, report, _hosts = await run(inventory, patch_deploy)
            print("\n== Run log (patch deploy, apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Hand the patch window's own payload back whatever happened above
            # -- the shared hosts must come back as the sweep found them (see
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
