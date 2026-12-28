# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ordering guarantees across roles -- repositories before packages.

This is a *usage* example, not part of the library. It uses the same
two-phase ``run`` flow over the real asyncssh transport as the other
composition examples and shows the fourth composition scenario: a package
that only resolves once an extra index is in place, and ``compose`` making
that ordering explicit and reusable.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated up front with ``validate_inventory``, and
every host in it takes part. Each family has its own prerequisite layer, so
the provider role dispatches on the
host's static ``family`` instead of excluding anyone: ``epel-release`` has to be
installed before ``dnf`` can see ``htop`` on a RedHat host, while on the apt and
apk hosts the same "the index may be stale or missing" step is an index refresh
(``apt.update`` / ``apk.update``) -- ``htop`` lives in ``universe`` there and in
``community`` on Alpine. The escalation tool dispatches too (``sudo`` on Ubuntu and
RedHat, the passwordless ``doas`` on the sudo-less Alpine hosts), and the composed
deploy is wrapped with ``sub_deploy(..., when=is_supported)`` so a host of a family
this example does not know skips both steps -- without reading the package fact --
instead of failing on a manager it does not have.

Composition order *is* execution order, and the driver executes it in
cross-host lockstep: every host runs the Nth request before any host pulls
request N+1. So composing the provider role first guarantees that both web1 and
web2 have their extra index in place before *either* host starts installing
``htop`` from it -- an ordering property that would otherwise have to be
hand-maintained inside one flat generator.

The roles are wrapped with ``sub_deploy(name_prefix=...)`` so the plan
shows which layer each request came from. No dedupe is requested: the two
roles share no requests, and prefixing would rename any that they did
(``name`` participates in request equality).

Both installed layers are this example's own payloads, so the cleanup pass
at the end removes ``htop`` on every host and, on the RedHat hosts, the
``epel-release`` package the provider role installed -- in the reverse of
the install order, package before repository, so nothing is asked of an
index that is already gone. The index refreshes on the apt and apk hosts
leave nothing behind to undo. Each example here installs its own payloads.

Run it with::

    uv run python examples/core/composition/composed_repo_ordering.py --inventory inventory.json

``--check`` stops after the plan: the dry run still gathers the
installed-package facts over SSH, so the plan shows the provider-then-
package ordering without sending a single mutating command.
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
    run,
    sub_deploy,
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

# The index-refresh operation per family, for the hosts whose manager reads a
# local package index rather than a ``.repo`` file: apt and apk both install
# straight from a cached index, so a stale or absent one is their equivalent of
# a missing repository definition.
UPDATE_OPS = {"Ubuntu": apt.update, "Alpine": apk.update}

# The package manager per OS family, selected from the host's static ``family``.
PACKAGE_MODULES = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}

# The escalation tool per OS family: a stock Alpine image ships no ``sudo`` at
# all -- only a passwordless ``doas``.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The package that needs the provider layer: EPEL-only on Enterprise Linux,
# ``universe``-only on Ubuntu, ``community``-only on Alpine.
MONITORING_PACKAGES = ("htop",)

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
    module-level function -- the two rules every ``when`` predicate follows so
    both deploy phases reach the same eligibility decision. The provider role
    already dispatches per family, so the guard's job is only to keep a host of
    an unknown family off operations (and facts) that would have nothing to
    select for it.
    """
    return host.family in SUPPORTED_FAMILIES


def role_repo_provider(host: Host) -> Generator[OperationRequest]:
    """The prerequisite layer: make the extra index available for the next role.

    One step per host, but not the same step everywhere -- Enterprise Linux
    enables EPEL by installing a package that drops a ``.repo`` file, whereas
    the apt and apk hosts refresh the index they already point at.
    """
    if host.family == "RedHat":
        yield op(
            dnf.packages,
            name="Install epel-release",
            packages=("epel-release",),
            **privilege_kwargs(host.family),
        )
        return
    yield op(
        UPDATE_OPS[host.family],
        name="Refresh package indexes",
        **privilege_kwargs(host.family),
    )


def role_monitoring(host: Host) -> Generator[OperationRequest]:
    """Packages that only resolve once the provider layer is in place."""
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install monitoring tools",
        packages=MONITORING_PACKAGES,
        **privilege_kwargs(host.family),
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Undo the demo: the payload first, then the repo layer that provided it.

    The install order inverted: ``htop`` goes from every host, and only
    after that does the RedHat host hand back the ``epel-release`` package
    that made it resolvable -- the reverse of the install order, so nothing
    is asked of a repository that is already gone. Fact-gated like the
    deploy it mirrors: an absent package reads as satisfied, so a host
    nothing was installed to sends nothing, and the ``.get`` default keeps
    an unsupported family's kwargs evaluable, its request skipped by the
    guard either way.
    """
    yield op(
        PACKAGE_MODULES.get(host.family, apk.packages),
        name="Remove monitoring tools",
        packages=MONITORING_PACKAGES,
        present=False,
        **privilege_kwargs(host.family),
        when=is_supported,
    )
    if host.family == "RedHat":
        yield op(
            dnf.packages,
            name="Remove epel-release",
            packages=("epel-release",),
            present=False,
            **privilege_kwargs(host.family),
        )


# Argument order is the ordering statement: repos strictly before packages.
# The outer ``sub_deploy`` adds the ``is_supported`` eligibility guard to both
# roles at once, so the ordering only ever plays out on a known family.
deploy = sub_deploy(
    compose(
        sub_deploy(role_repo_provider, name_prefix="repos"),
        sub_deploy(role_monitoring, name_prefix="monitoring"),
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

        # --dry: prepare phase only. The plan lists the provider request first on
        # each host; no mutating command is sent. On a host of an unsupported
        # family both steps are [skipped: when guard is_supported].
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: the lockstep barrier between steps is what guarantees
            # every host has its extra index before any host installs htop
            # from it.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Hand both installed layers back whatever happened above -- the
            # shared hosts must come back as the sweep found them (see
            # cleanup()). A cleanup failure must not replace the run's own
            # error: print it and exit non-zero only when the run succeeded.
            print("\n== Cleaning up: htop and epel-release removed ==")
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
