# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: a deploy, then a bespoke action, then a second deploy.

This is a *usage* example, not part of the library. It is the action analogue
of ``examples/core/composition/two_deploy_split.py`` and shows
where a direct ``gather_action`` call belongs under ``run()``: BEFORE, BETWEEN
and AFTER deploys, never inside one. (On the ``run_waves`` barrier path an
action has an in-body form, ``yield act(Shell, ...)`` -- see the closing
paragraph below.)
The scenario is "install nginx, probe it with a bespoke command, then
configure it only where the probe succeeded":

1. ``install_nginx`` -- a deploy that installs the ``nginx`` package with each
   family's own manager: one request per family, each carrying its own static
   ``when`` guard (``dnf``/``apt`` with ``sudo`` on RedHat and Ubuntu, ``apk``
   with the passwordless ``doas`` the demo Alpine hosts ship on Alpine). Every
   host resolves exactly one of the three guards against its static
   ``family``, so both phases yield the same single request per host.
2. An ACTION between the runs: ``gather_action(hosts, Shell,
   command="nginx -v")`` runs a command the library knows nothing about and
   returns a ``{host.name: Result}`` mapping. ``nginx -v`` prints its version
   to stderr and exits 0 where nginx is installed (127 where it is not), so
   each ``Result``'s ``exit_status`` reports whether the install actually put
   nginx on the box. The probe fans out over the WHOLE host list -- an action
   has no ``when`` meta-parameter, and nginx is now installed on every family.
   The apply-phase join of run 1 is the barrier: every host has finished
   installing before any host's probe runs; the awaited ``gather_action`` is
   itself a barrier, so every probe has finished before run 2 is built.
3. ``build_configure_nginx(probe)`` -- a factory closing over that frozen
   ``Result`` dict, returning the second deploy. Its ``if`` consults
   ``probe.get(host.name)`` and the exit status -- an ordinary lookup on a
   snapshot taken BEFORE this deploy's prepare phase -- so the generator is a
   pure function of static input: prepare and apply resolve the branch
   identically and the determinism guard holds. The staged ``files.put`` rides
   the connection's scp channel (family-invariant, never elevated) and runs on
   every host the probe found nginx on.

This is exactly the two-deploy split, with an action ``Result`` playing the
role the ``DnfPackages`` fact snapshot plays there. The action is the escape
hatch for a probe no fact models; because its outcome is frozen into a dict
between deploys, branching on it is determinism-safe. Branching on a LIVE
action inside a deploy is both illegal (the in-deploy guard raises
``ActionInDeployError``) and impossible (a sync generator cannot await).

The hosts come from the inventory file named by ``--inventory`` (e.g.
``inventory.json``), parsed as JSON and validated with ``validate_inventory``,
so every family runs the
installs, the probe and the configure pass. The deploy is widened rather than
filtered: each request picks the tool its family actually has (dnf/apt/apk,
sudo/doas) instead of skipping hosts on a single-family guard.

The configure step stages the config with ``files.put`` to ``/tmp``: transfers
ride the connection's scp channel as the login user and are never elevated.
The put source is a module-level ``io.StringIO`` -- one stable identity across
both phases, as ``OperationRequest`` compares a stream by identity.

Connection lifecycle: ``run`` closes the hosts it owns, and ``gather_action``
re-connects them for the probe then closes them again (each action call
re-connects). Run 2 builds fresh hosts from the same inventory via the default
factory, so no manual ``aclose`` is needed anywhere in this script.

``--check`` stops after a dry plan of deploy 1: prepare consults only each
host's static family, so the plan is honest and nothing is sent. Without
``--check`` the run is unchanged.

The example undoes its own change: a cleanup deploy in a ``finally`` hands
nginx back -- ``systemd.service``/``openrc.service`` stop and disable the unit
(apt's postinst starts nginx on the Debian half, so the teardown must not race
a running daemon), then the staged config is removed with ``files.file``, then
the package transaction is reversed with ``present=False`` through the same
per-family guards as the install. The requests are fact-gated, so a host the
example never touched sends nothing and a re-run converges clean. A cleanup
failure is printed on its own and never replaces the original failure, while
a cleanup failure after a successful run still exits non-zero.

On the barrier path (``run_waves``) this is one stream: the ``nginx -v`` probe
becomes ``result = yield act(Shell, command="nginx -v")`` inside the body and
the configure branch reads ``result["exit_status"]`` there -- the driver parks
the generator, runs the action between waves and resumes it with the
``Result``, so there is no live-action await to forbid and no second pass to
disagree. ``examples/core/waves/barrier_act.py`` is that twin. This
script keeps the deploy/action/deploy shape because on the ``run()`` path a
direct ``gather_action`` inside a body still raises ``ActionInDeployError`` and
a synchronous generator cannot await anyway; running the action *between* two
``run()`` cycles is the legitimate way to fold a bespoke probe into a plan that
stays fully previewable.

Run it with::

    uv run python examples/core/actions/deploy_action_deploy.py --inventory inventory.json
"""

import argparse
import asyncio
import io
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
    Result,
    Shell,
    apk,
    apt,
    dnf,
    files,
    format_log,
    format_plan,
    gather_action,
    op,
    openrc,
    run,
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

# The config payload, created once on the control machine: a stream, never a
# local path. The same object is passed to put in every phase, so the prepare
# and apply request sequences compare equal.
NGINX_CONF = io.StringIO(
    "# Managed by reemote -- staged by the deploy/action/deploy example.\n"
    "worker_processes auto;\n"
)

# Staging destination under /tmp: the unprivileged scp transfer can write it
# as the login user. Moving it into /etc/nginx would need an elevated op.
STAGED_CONF = "/tmp/nginx.conf"

# The unit the install makes possible, taken down before the package removal:
# apt's postinst starts nginx on the Debian half, so the cleanup must not race
# a running daemon.
WEB_UNIT = "nginx"

# The families managed with systemd(1) on the demo hosts; the rest (Alpine) run
# OpenRC, so the cleanup reaches for ``openrc.service`` there instead.
SYSTEMD_FAMILIES = ("RedHat", "Ubuntu")

# The packages each family's install transaction put on the box: the metapackage
# drags the daemon packages in, so the reversal names the whole union. A name
# the host never had is a fact-gated no-op, so the union needs no variant probe.
REDHAT_PACKAGES = ("nginx", "nginx-core", "nginx-filesystem")
UBUNTU_PACKAGES = ("nginx", "nginx-core", "nginx-common")
ALPINE_PACKAGES = ("nginx",)


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family (dnf)."""
    return host.family == "RedHat"


def is_ubuntu(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` OS family (apt)."""
    return host.family == "Ubuntu"


def is_alpine(host: Host) -> bool:
    """``when`` guard: the host is on the ``"Alpine"`` family (apk, doas-only)."""
    return host.family == "Alpine"


def uses_systemd(host: Host) -> bool:
    """``when`` guard: the host's family is managed with systemd, not OpenRC."""
    return host.family in SYSTEMD_FAMILIES


def install_nginx(host: Host) -> Generator[OperationRequest]:
    """Deploy 1: install nginx with the family's own package manager.

    One request per family, each with its own static ``when`` guard, so every
    host installs nginx with the tool it has: ``dnf``/``apt`` (elevated with
    ``sudo``) on RedHat and Ubuntu, ``apk`` (elevated with the passwordless
    ``doas`` the demo Alpine hosts ship) on Alpine. ``host.family`` is inventory
    data, so the guard resolves identically in the prepare and apply phases and
    a skipped request is never materialized -- its facts are not read either.
    """
    yield op(
        dnf.packages,
        name="Install nginx",
        packages=("nginx",),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        apt.packages,
        name="Install nginx",
        packages=("nginx",),
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        apk.packages,
        name="Install nginx",
        packages=("nginx",),
        doas=True,
        when=is_alpine,
    )


def build_configure_nginx(
    probe: dict[str, Result],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Deploy 2 factory: close over the frozen post-install action Results.

    The returned generator branches on ``probe.get(host.name)`` and its
    ``exit_status`` -- an ordinary dict lookup on a snapshot taken BEFORE this
    deploy's prepare phase -- so both phases resolve the branch identically.
    The probe visited every host, so ``.get`` returns a ``Result`` for each and
    the branch opens only where the probe found nginx (exit 0). Running the
    action live here instead would trip the in-deploy guard (and could not be
    awaited in a sync generator anyway).
    """

    def configure_nginx(host: Host) -> Generator[OperationRequest]:
        result = probe.get(host.name)
        if result is not None and result["exit_status"] == 0:
            yield op(
                files.put,
                name="Stage nginx.conf",
                src=NGINX_CONF,
                dest=STAGED_CONF,
            )

    return configure_nginx


def cleanup_nginx(host: Host) -> Generator[OperationRequest]:
    """The cleanup deploy: hand back everything the example put on the host.

    The mirror of ``install_nginx`` in reverse dependency order, with the same
    static family guards, so a host the example never touched sends nothing
    and a re-run converges clean. The unit goes down first (apt's postinst
    starts nginx on the Debian half, and the package removal must not race a
    running daemon), then the staged config -- the login user's own, no
    escalation -- then the package transaction with the family's own manager.
    """
    yield op(
        systemd.service,
        name="Stop and disable nginx",
        service=WEB_UNIT,
        running=False,
        enabled=False,
        sudo=True,
        when=uses_systemd,
    )
    yield op(
        openrc.service,
        name="Stop and disable nginx",
        service=WEB_UNIT,
        running=False,
        enabled=False,
        doas=True,
        when=is_alpine,
    )
    yield op(
        files.file,
        name=f"Remove {STAGED_CONF}",
        path=STAGED_CONF,
        present=False,
    )
    yield op(
        dnf.packages,
        name="Remove nginx",
        packages=REDHAT_PACKAGES,
        present=False,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        apt.packages,
        name="Remove nginx",
        packages=UBUNTU_PACKAGES,
        present=False,
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        apk.packages,
        name="Remove nginx",
        packages=ALPINE_PACKAGES,
        present=False,
        doas=True,
        when=is_alpine,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    # The inventory file named by --inventory -- the same inventory.json the
    # library's other examples read; the default host_factory materializes
    # each entry into a plain Host connecting over asyncssh.
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file itself is missing or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    ok = False
    try:
        if args.check:
            # --check: plan deploy 1 -- the install -- and stop before any
            # host changes. The plan is honest: prepare consults only each
            # host's static family, so no request depends on host state.
            plans, _, _hosts = await run(inventory, install_nginx, dry=True)
            print("== Deploy 1 plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            return

        # Run 1: prepare + apply the install. Its apply-phase join is the
        # barrier guaranteeing every host finished before the probe below.
        plans, report, hosts = await run(inventory, install_nginx)
        print("== Deploy 1: install nginx ==")
        print(format_plan(plans))
        assert report is not None
        print(format_log(report))

        # The ACTION between deploys: a bespoke probe no fact models.
        # gather_action re-connects the (closed) hosts, runs `nginx -v` on every
        # one concurrently, returns {host.name: Result}, and closes them again.
        # nginx is now installed on all three families, so the probe touches the
        # whole host list -- no `when`, and no family filter. The await is the
        # barrier before run 2 is built.
        probe = await gather_action(hosts, Shell, command="nginx -v")
        print("\n== Between deploys: action probe (nginx -v) ==")
        for name, result in probe.items():
            # nginx -v writes its version to stderr; ok is exit_status == 0.
            version = result["stderr"].strip() or "(absent)"
            print(f"{name}: ok={result['exit_status'] == 0} {version}")

        # Build deploy 2 ONCE, before either of its phases: both the dry run
        # and the real run use the very same callable closing over the same
        # frozen Result dict -- determinism by construction.
        configure = build_configure_nginx(probe)

        # --dry for deploy 2: the plan is honest because the branch consults
        # the post-install probe, not pre-deployment state.
        plans, _, _hosts = await run(inventory, configure, dry=True)
        print("\n== Deploy 2 plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run 2: configure the hosts whose probe shows nginx present.
        plans, report, _hosts = await run(inventory, configure)
        print("\n== Deploy 2 run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
        ok = True
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays
        # script-visible. (A bespoke action's own non-zero exit is NOT this
        # path -- it travels back in the Result; only the deploys' elevated
        # commands raise CommandError here.)
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        if not args.check:
            # Self-undo: hand back everything the runs above put on the
            # hosts -- unit down, staged config gone, package removed -- in
            # the order the host depends on them (apt's postinst starts
            # nginx, so the daemon must not race its own removal). A cleanup
            # failure must not replace the run's own error: print it and
            # exit non-zero only when the run itself succeeded.
            print(
                "\n== Cleanup: stop nginx, remove staged config and package =="
            )
            try:
                await run(inventory, cleanup_nginx)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
