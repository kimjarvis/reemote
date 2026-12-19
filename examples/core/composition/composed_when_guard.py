# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: a shared schedule with per-host eligibility via ``when`` guards.

This is a *usage* example, not part of the library. It builds on
``composed_per_host_roles.py`` (same two-phase ``run`` flow over the real
asyncssh transport) and shows the declarative alternative to that example's
``if host.name == ...`` branching: a ``when`` guard on the request itself.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated up front with ``validate_inventory``, and
every host in it takes part: each role reads the host's static ``family`` to
pick the package manager
(``dnf``/``apt``/``apk``), the escalation tool (``sudo`` on Ubuntu and RedHat, the
passwordless ``doas`` on the sudo-less Alpine hosts) and the family's own package
names. Guards still select who runs what, at two levels, and they compose by
conjunction:

- a **role-level** guard ``when=is_supported`` wraps the whole deploy at the
  composition site (``sub_deploy(deploy, when=is_supported)``), the analogue of
  Ansible's block-level ``when``. It states the families the schedule knows how
  to serve, so a host of an unknown family skips the entire deploy -- and because
  a skipped request is never materialized, the package fact behind each step is
  not read on it either;
- a **request-level pair** ``when=is_openrc`` / ``when=is_systemd`` states one
  intent -- the web server is installed but must not serve yet -- twice, once at
  each init system's door, so every host runs the verb its own init answers and
  skips the other. This is where a per-family difference belongs in a schedule
  built from guards: not an ``if`` that swaps the request out, but two requests
  that split which hosts execute them;
- a **request-level** guard ``when=is_canary`` rides on the canary tooling
  request alone, opting one host (the first of the loaded roster) into the extra
  step while the others skip just that one.

The difference from an ``if`` is the schedule. An ``if`` in the deploy body
changes the request *sequence* per host. A ``when`` guard keeps every host's
sequence identical -- all hosts share one schedule, and the driver skips the
guarded request on ineligible hosts, rendering it as
``[skipped: when guard is_canary]`` side by side with the hosts that run it. The
request still consumes its lockstep slot, so the Nth operation on host A always
pairs with the Nth operation on host B. On the demo fleet the wrapper predicate
is true everywhere, so the skips that appear are the canary's plus exactly one
half of the service pair on every host; add an unsupported host and the same run
shows both kinds, because guards compose by conjunction (both must pass) and a
wrapper can only *restrict* eligibility, never widen it -- the skip then names
the *outermost* failing predicate.

``when`` is a meta-parameter like ``sudo``: captured on the request, never
forwarded to the operation. Two rules keep it deterministic:

- the predicate reads **static** inventory data only (here ``host.family``
  and ``host.name``), never mutable facts, so prepare and apply reach the
  same skip decision;
- the predicate is a **stable function object** defined at module level --
  an inline ``lambda`` in the deploy body would be a fresh object on each
  phase invocation and the determinism guard would (correctly) report the
  requests as divergent.

nginx is the deploy's own payload, so the cleanup pass at the end undoes it
stated the same way the deploy was: the stop intent is spelled at both init
systems' doors with the same ``is_openrc``/``is_systemd`` pair -- every host
executes the one its init answers -- and the package removal rides the
role-level ``is_supported`` guard. Fact-gated like the deploy they mirror: an
absent unit and an absent package each read as satisfied, and the removal
set names the dependencies Ubuntu and RedHat pull in, because removing the
metapackage alone leaves the daemon installed. The baseline tools and the
canary's debugging tools come from the base repositories and are
deliberately kept -- a removal cannot tell "installed by this run" from
"shipped with the image". Each example here installs its own payloads.

Run it with::

    uv run python examples/core/composition/composed_when_guard.py --inventory inventory.json

``--check`` stops after the plan: the dry run still gathers the
installed-package facts over SSH, so the plan shows the guarded schedule --
skips included -- without sending a single mutating command.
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

# One web server per fleet, and it is nginx everywhere: the deb and the rpm/apk
# packages differ in whether installing them starts the daemon (only the deb does)
# and apache2 and nginx both bind port 80, so one server per fleet keeps every
# transaction on the same port. Alpine splits the OpenRC init script out of the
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


#: The families this deploy knows how to serve. Every host of the demo
#: inventory is one of them, so the wrapper guard only ever fires for a reader
#: who adds a host this schedule cannot address.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The canary is inventory data, not a gathered fact: exactly one host opts into
# the extra tooling. ``main`` fills this from the loaded roster before either
# phase runs and never touches it again, so ``is_canary`` reads the same static
# value in both passes.
CANARY_HOSTS: tuple[str, ...] = ()


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def is_supported(host: Host) -> bool:
    """``when`` guard: the host runs a family this deploy was written for.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows so
    both deploy phases reach the same eligibility decision. Because the package
    manager is selected *per host* rather than guarded away, the block-level
    guard states the deploy's supported set instead of naming one family: a
    host outside it skips the whole schedule.
    """
    return host.family in SUPPORTED_FAMILIES


def is_openrc(host: Host) -> bool:
    """``when`` guard: OpenRC is the init that answers for this host's services.

    The other half of the service pair below; reads ``host.family``, which is
    inventory data and therefore the same in both phases.
    """
    return host.family == "Alpine"


def is_systemd(host: Host) -> bool:
    """``when`` guard: the mirror of :func:`is_openrc`, true on the other two families.

    The two predicates partition the supported families exactly, so every host
    runs one of the two service requests and skips the other -- and a host of an
    unknown family, which the wrapper guard already skips whole, would have run
    this one, so the pair never loses a host's intent.
    """
    return host.family != "Alpine"


def is_canary(host: Host) -> bool:
    """Static inventory predicate: the same function object in both phases.

    Keys on ``host.name``, which ``main`` resolved from the roster into
    ``CANARY_HOSTS`` before the first phase, so -- exactly like ``is_supported``
    -- the function is module-level and its input is static. It guards the canary
    tooling request alone.
    """
    return host.name in CANARY_HOSTS


def role_baseline(host: Host) -> Generator[OperationRequest]:
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install baseline tools",
        packages=("ca-certificates", "curl"),
        **privilege_kwargs(host.family),
    )


def role_web(host: Host) -> Generator[OperationRequest]:
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install nginx",
        packages=WEB_PACKAGES[host.family],
        **privilege_kwargs(host.family),
    )
    # One intent, two doors: the installed server must not be serving yet. Only the
    # Debian/Ubuntu deb postinst starts nginx and binds port 80, so there this pair
    # is a real change; the RPM and apk leave the unit inactive and disabled, so
    # there the running verb is fact-gated to no change. Whichever family a host is
    # in, it executes exactly one of these two and skips the other -- so the request
    # *sequence* is the same on every host, which is what an ``if`` here would lose.
    yield op(
        openrc.service,
        name="Leave nginx down",
        service=WEB_SERVICE,
        running=False,
        enabled=False,
        doas=True,
        when=is_openrc,
    )
    yield op(
        systemd.service,
        name="Leave nginx down",
        service=WEB_SERVICE,
        running=False,
        enabled=False,
        sudo=True,
        when=is_systemd,
    )


def role_canary_extras(host: Host) -> Generator[OperationRequest]:
    """Extra live-debugging tooling, guarded for canary hosts only.

    The guard travels with the request, so this role yields the same single
    request on every host; the driver decides eligibility per host.
    """
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install canary tooling",
        packages=("strace", "tcpdump"),
        **privilege_kwargs(host.family),
        when=is_canary,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Undo the demo, stated with the same guard pair the deploy used.

    The stop intent is spelled at both init systems' doors, exactly like the
    role's "Leave nginx down" pair -- every host executes the one its init
    answers and skips the other -- and the whole pass rides the role-level
    ``is_supported`` guard: the wrapper below keeps the ``is_systemd`` arm
    (true for any non-Alpine family) off an unsupported host, just as the
    deploy's wrapper does. Fact-gated like the deploy it mirrors: an absent
    unit and an absent package each read as satisfied, so a host nothing was
    installed to sends nothing, and the ``.get`` defaults keep an unsupported
    family's kwargs evaluable.
    """
    yield op(
        openrc.service,
        name="Stop and disable nginx",
        service=WEB_SERVICE,
        running=False,
        enabled=False,
        doas=True,
        when=is_openrc,
    )
    yield op(
        systemd.service,
        name="Stop and disable nginx",
        service=WEB_SERVICE,
        running=False,
        enabled=False,
        sudo=True,
        when=is_systemd,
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


# The same role-level guard wraps the cleanup pass: without it the
# ``is_systemd`` arm would run on any non-Alpine family, including an
# unsupported one.
cleanup = sub_deploy(cleanup, when=is_supported)


def deploy(host: Host) -> Generator[OperationRequest]:
    """One schedule for all hosts; the guards select who runs which step.

    No branching here at all: every host yields the same five requests in both
    phases, so the determinism guard holds by construction and the plans stay
    comparable line by line across hosts -- including the two guarded spellings
    of the service intent, whose skip lines are what a per-family ``if`` would
    have hidden from the plan.
    """
    yield from role_baseline(host)
    yield from role_web(host)
    yield from role_canary_extras(host)


# The role-level guard: the whole schedule runs only on a family this deploy
# can address. It composes by conjunction with the request-level ``is_canary``
# guard above -- both must pass, and a skip reports the outermost failing
# predicate.
deploy = sub_deploy(deploy, when=is_supported)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    global CANARY_HOSTS
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))
        if not inventory:
            print("\nEmpty inventory; nothing to do.")
            return

        # Pin the canary before either phase runs: the roster's first host takes
        # the extra step, every other host -- of any family -- skips it.
        CANARY_HOSTS = (inventory[0]["host"],)
        print(f"\n== Canary host: {CANARY_HOSTS[0]} ==")

        # --dry: prepare phase only. Every plan holds the same five entries, and a
        # host runs three or four of them: each skips one half of the service pair,
        # and each non-canary host skips the last one too
        # ([skipped: when guard is_canary]). No mutating command is sent -- and a
        # skipped operation was never even materialized, so no facts were read
        # for it there.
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
            # Undo the demo's own payload whatever happened above -- the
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
