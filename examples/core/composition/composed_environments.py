# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: layered environments assembled from static configuration.

This is a *usage* example, not part of the library. It uses the same
two-phase ``run`` flow over the real asyncssh transport as the other
composition examples and shows the second composition scenario: staging and
production deploys differing only in *which* roles are assembled.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated up front with ``validate_inventory``, and
every host in it takes part. Each role picks its package manager, its
escalation tool and its package names from the host's static ``family`` --
``dnf``/``apt``/``apk``, ``sudo``/``sudo``/``doas`` (the Alpine hosts ship no
``sudo`` binary), the distro's own names for the same software -- so one
environment assembles across all three families with nothing guarded away.
``sub_deploy(..., when=is_supported)`` still wraps the schedule, and states
which families the deploy was written for: only a host of an unknown family
would be skipped, which is what the guard is for on a reader's mixed fleet.

The deploy body must never branch on mutable facts -- the prepare and
apply phases would flatten differently and ``run_apply`` would raise
``DeterminismError``. The legitimate place to branch is *assembly time*:
``build_deploy(env)`` consults a static environment table and returns one
composed callable that both phases then use unchanged, so determinism is
structural rather than something to be careful about. Branching on
``host.family`` inside a role is the same rule applied one level down: the
family is inventory data, identical in both phases, so each host's sequence
stays stable while the fleet's families differ.

Each role is wrapped with ``sub_deploy(name_prefix=...)`` so the plan
output shows which role produced which request. Prefixing is safe here
because the roles do not share value-identical requests (no dedupe is
requested); see ``composed_baseline_dedupe.py`` for the interaction
between prefixes and deduplication.

The prod environment's hardening role *removes* packages a hardened host
should not carry (``telnet``, or Alpine's resolver suite) -- a genuinely
one-way demo, since no operation can restore a package the host may never
have had; on the reinitialized demo fleet nothing pre-existing is removed,
and a host that never carried the package reports no change. nginx is the
environment's own payload, so the cleanup pass at the end stops and disables
the unit (already left down by ``role_web`` -- the stop converges) and hands
the family's whole nginx install back to its manager, dependencies named:
naming the metapackage alone leaves the daemon installed. The baseline tools
and the staging-only debug tools come from the base repositories and are
deliberately kept -- a removal cannot tell "installed by this run" from
"shipped with the image". Each example here installs its own payloads.

Run it with::

    uv run python examples/core/composition/composed_environments.py --inventory inventory.json

``--check`` stops after the plan: the dry run still gathers the
installed-package facts over SSH, so the plan shows the prod environment's
schedule without sending a single mutating command.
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
# all -- only a passwordless ``doas`` -- so a ``sudo=True`` request cannot
# elevate there, and the debug/hardening writes below all touch root-owned state.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The baseline tools carry the same names on all three families. The web server is
# nginx everywhere: this environment installs one server per host, and apache2 and
# nginx both bind port 80, so mixing them within a fleet would make the second
# transaction fail on whichever host already has the other. Only the deb starts its
# daemon on install; Alpine splits the OpenRC init script out of the daemon apk,
# hence the second package there.
BASELINE_PACKAGES = ("ca-certificates", "curl")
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


DEBUG_PACKAGES = ("strace", "lsof", "tcpdump")

# The hardened host drops its interactive network client: ``telnet`` on the two
# sudo families, and on Alpine the closest equivalent the image does not ship --
# ``bind-tools``, the resolver client suite (``dig``/``nslookup``).
HARDENING_REMOVALS = {
    "Ubuntu": ("telnet",),
    "RedHat": ("telnet",),
    "Alpine": ("bind-tools",),
}

#: The families this deploy knows how to serve; every host in the demo
#: inventory is one of them, so nothing is skipped for being unknown.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def is_supported(host: Host) -> bool:
    """``when`` guard: the host runs a family this deploy was written for.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. The roles select
    their own manager per host, so the guard no longer has to protect a
    ``dnf``-only fleet: it protects against a family the tables do not name.
    """
    return host.family in SUPPORTED_FAMILIES


def role_baseline(host: Host) -> Generator[OperationRequest]:
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install baseline tools",
        packages=BASELINE_PACKAGES,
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


def role_debug_tools(host: Host) -> Generator[OperationRequest]:
    """Staging only: interactive troubleshooting packages."""
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install debug tools",
        packages=DEBUG_PACKAGES,
        **privilege_kwargs(host.family),
    )


def role_hardening(host: Host) -> Generator[OperationRequest]:
    """Production only: remove packages a hardened host should not carry."""
    yield op(
        PACKAGE_MODULES[host.family],
        name="Remove insecure clients",
        packages=HARDENING_REMOVALS[host.family],
        present=False,
        **privilege_kwargs(host.family),
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Undo the environment's own payload: nginx down, then handed back.

    The deploy's own two nginx requests, inverted and folded into one pass:
    requests execute in lockstep, so every host's unit is stopped before any
    host's transaction starts. Fact-gated like the deploy it mirrors -- an
    absent unit and an absent package each read as satisfied, so a host
    nothing was installed to sends nothing. ``apt`` is the only manager of
    the three that keeps configuration files behind on a plain removal, so
    the purge flag travels with Ubuntu alone; the ``.get`` defaults keep an
    unsupported family's kwargs evaluable, its request skipped by the guard
    either way. The hardening removals are deliberately *not* undone here:
    reinstalling a package the host may never have had would not restore
    anything.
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


# Static table: the environment decides the role list, not any host fact.
ENVIRONMENTS: dict[str, tuple[Callable[[Host], Generator[OperationRequest]], ...]] = {
    "staging": (role_baseline, role_web, role_debug_tools),
    "prod": (role_baseline, role_web, role_hardening),
}


def build_deploy(env: str) -> Callable[[Host], Generator[OperationRequest]]:
    """Assemble one environment's deploy from its role list.

    The outer ``sub_deploy`` adds the ``is_supported`` eligibility guard to
    every request the environment composes, so the whole deploy is bounded by
    the families the tables cover without touching the individual roles.
    """
    return sub_deploy(
        compose(
            *(
                sub_deploy(role, name_prefix=role.__name__.removeprefix("role_"))
                for role in ENVIRONMENTS[env]
            )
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

        # The branch happens here, once, before either phase: both the dry run
        # and the real run below use the very same composed callable.
        deploy = build_deploy("prod")

        # --dry: prepare phase only, facts gathered read-only over SSH.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan for prod (prepare phase, --dry) ==")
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
            # Hand the environment's own payload back whatever happened above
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
