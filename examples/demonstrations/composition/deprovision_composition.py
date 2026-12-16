# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the composition directory's web-server state after its sweep.

This is a *usage* example, not part of the library. Two scripts in
``examples/demonstrations/composition`` leave a live web server behind.
``handler_restart.py`` installs nginx, writes a comment-only drop-in and -- because
that write is one of the ``NOTIFYING`` request names -- runs its restart handler,
which *starts* the unit on a host where it was only installed. ``two_deploy_split.py``
installs the same package and stages ``/tmp/nginx.conf``. That is issue #107's class A
residue seen from this side, and the December sweep proved it: the unit came up minutes
after the install transaction and was still holding ``:80`` long after the tree had
moved on::

    # Ubuntu / RedHat                              Alpine
    sudo systemctl stop nginx                     doas rc-service nginx stop
    sudo systemctl disable nginx                  doas rc-update del nginx default
    sudo rm /etc/nginx/conf.d/...conf             doas rm /etc/nginx/http.d/...conf
    rm /tmp/nginx.conf                            rm /tmp/nginx.conf
    sudo dnf -y remove nginx nginx-core ...       doas apk del nginx nginx-openrc

Because every example in the directory now dispatches per family, so does this
teardown: the same four barriers walk every supported host, each choosing that
host's init system, its escalation tool, its drop-in path and its package names.
The barriers stay in reverse dependency order and each one is fact-gated, so a host
the directory never wrote to sends nothing and a re-run converges clean. The unit
goes down and off boot first -- while its package and drop-in are still in place,
the way the module teardown examples order their own stop pass -- and ahead of it on the
OpenRC hosts goes one guarded ``Shell`` action, because the runtime half of that
first barrier is unreachable there (:func:`stop_ad_hoc_daemon` says why, and it is
the one place in the directory where an operation has to be replaced by an action).
Then the drop-in
``files.install`` wrote, at the example's own ``CONF_DESTS`` path, elevated because
the write was; then the two unprivileged ``/tmp`` payloads, ``two_deploy_split``'s
staged config and ``composed_sudo_policy``'s healthcheck marker. Then the package
transaction, which is the only step no sibling exports: the removal set is the
install *union* per family, verified against the demo hosts, because naming the
metapackage alone leaves the daemon installed -- which is what the December
residue was.

Everything else this directory installs is deliberately *not* reversed here, and
that is a documented gap rather than an oversight. ``composed_sudo_policy``'s
redis (``redis-server``/``redis``/``valkey`` plus ``redis-openrc``) and the boot
symlink it links stay: the ``redis`` role in ``examples/roles`` owns that service
on these hosts, and removing a package another tree re-creates is the same
"leaves the package installed" reasoning as the module teardown examples. So does the
``epel-release`` ``composed_repo_ordering`` installs -- repository metadata the
``examples/modules`` tree both adds and drops for reasons of its own, since
``provision_caddy`` opens with it and ``provision_ruff --present False`` closes
with it, and this script has no business racing another tree over a shared repo
file. The tool
packages -- ``htop``/``wget``, the ``strace``/``tcpdump``/``telnet`` sets the
per-host, environment and family-tag demos install -- come from the base
repositories and cost nothing to keep. ``conf_d_cleanup`` leaves its four
``/etc/datadog-agent/conf.d`` check configs, a path the ``datadog`` role
demonstration writes tree-wide and tears down there. And ``composed_patch_window``
runs a rolling update, which no teardown can invert. The invariant this script
protects is the one that breaks other examples: no bound port ``80``.

The module is runnable on its own::

    uv run python examples/demonstrations/composition/deprovision_composition.py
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
    apk,
    apt,
    dnf,
    files,
    gather_action,
    op,
    openrc,
    run,
    systemd,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from composed_sudo_policy import MARKER_PATH
from handler_restart import CONF_DESTS, CONF_LEAF, SERVICE_NAME
from two_deploy_split import STAGED_CONF

# The repository inventory, resolved from this file so the script runs from any
# working directory. Read inside :func:`main` rather than at import, so that
# importing the module touches no host state at all.
INVENTORY_PATH = _HERE.parents[2] / "inventory.json"

# The manager, the escalation tool and the supported families, taken from the
# examples whose writes this script reverses -- one table per concern, imported
# rather than restated so the teardown cannot drift from the deploys.
PACKAGE_MODULES = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The unit ``handler_restart``'s handler brings up, which is also the name every
# role demo asks its init system to leave down.
WEB_UNIT = SERVICE_NAME

# What each family's nginx transaction actually leaves installed, metapackage and
# dependencies named: Ubuntu's ``nginx`` pulls ``nginx-core`` and ``nginx-common``,
# the RedHat build splits ``nginx-core``/``nginx-filesystem`` off the daemon, and
# Alpine keeps the OpenRC script in its own apk. An entry is what the family's
# manager is handed; a name that is not installed is simply not in the removal set
# the fact gate produces.
WEB_PACKAGES = {
    "Ubuntu": ("nginx", "nginx-core", "nginx-common"),
    "RedHat": ("nginx", "nginx-core", "nginx-filesystem"),
    "Alpine": ("nginx", "nginx-openrc"),
}

# The runtime stop the typed request cannot deliver on an OpenRC host, in two
# clauses because the daemon can be running two ways: the init script's own
# ``stop`` (which is also what clears the ``/run/openrc/started/nginx`` marker) behind
# an existence test, so a host that never installed the package sends nothing instead
# of failing the teardown; then a ``pkill`` for a master whose script is already gone --
# the state an interrupted teardown leaves, where there is nothing left to ask. The
# bracket in ``DAEMON_PATTERN`` keeps the pattern from matching the command line that
# carries it, and the path keeps it off the ``openresty`` build's identically named
# daemon, which runs from ``/usr/local`` and may well share the host. The pattern is
# assembled from the whole path so the leading ``/`` the match needs is never a loose
# character someone can drop from, or add to, one of the two literals here.
#
# The whole body rides one ``sh -c``: an action's escalation is applied to the
# command *string*, so a bare ``;`` would put every clause after the first back on
# the login user -- and ``rc-service`` and ``pkill`` on a root-owned daemon are
# exactly the steps that need root. Same reason the inner quoting is double here.
#
# The trailing ``|| true`` is deliberate, and it masks the body's exit status:
# ``sh -c`` exits with its last command, so the action reports 0 whatever the two
# clauses did. ``pkill`` is the guarantee this step exists for, and a ``stop`` that
# objects because the daemon is already gone is not a teardown failure -- the same
# ``; true`` tail ``deprovision_docker_compose_v2`` documents on ``PROJECT_DOWN_COMMAND``.
WEB_INIT = f"/etc/init.d/{WEB_UNIT}"
WEB_DAEMON = "/usr/sbin/nginx"
DAEMON_PATTERN = f"[{WEB_DAEMON[0]}]{WEB_DAEMON[1:]}"
WEB_STOP_BODY = (
    f"test ! -x {WEB_INIT} || rc-service {WEB_UNIT} stop; "
    f'pkill -f "{DAEMON_PATTERN}" || true'
)
WEB_STOP_COMMAND = f"sh -c '{WEB_STOP_BODY}'"


def removal_packages(family: str) -> tuple[str, ...]:
    """The names to hand back for this family, empty for a family none of that.

    A helper rather than an inline ``WEB_PACKAGES.get(...)`` because the request
    arguments are what the immutable-container rule covers, and a mapping lookup
    spelled at the call site reads as the mapping itself.
    """
    return WEB_PACKAGES.get(family, ())


# A teardown barrier: the same shape the directory's deploys have.
Deploy = Callable[[Host], Generator[OperationRequest]]


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def is_supported(host: Host) -> bool:
    """``when`` guard: the host runs a family whose writes this script can name.

    The same predicate shape the examples use, reading static inventory data
    (``host.family``). Here it is a safety rail rather than a demonstration: a
    teardown must never crash on an unexpected host, so every lookup below
    carries a default as well, and an unsupported host simply sends nothing.
    """
    return host.family in SUPPORTED_FAMILIES


def stop_web_unit(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the unit the restart handler started.

    The mirror of ``handler_restart``'s own service request with both axes set
    back to ``False``, at the init system the host actually runs: ``systemd`` on
    Ubuntu and RedHat, ``openrc`` -- ``rc-service stop`` plus ``rc-update del`` --
    on the Alpine hosts, whose boot state lives in a runlevel directory instead of
    a ``.wants`` symlink. Fact-gated: an absent or already-stopped unit reads as
    inactive and not-enabled, so a host the directory never reached sends nothing.

    On the OpenRC hosts, though, this request only reliably reaches the *boot*
    axis. ``openrc.service`` gates the runtime axis on ``rc-status <runlevel>``,
    which lists the services assigned to that runlevel and nothing else, and
    ``handler_restart``'s handler starts nginx without ever assigning it one -- so
    the daemon is running, is absent from the table, and reads as "service nginx is
    stopped". :func:`stop_ad_hoc_daemon` runs first precisely to cover that.
    """
    if host.family == "Alpine":
        yield op(
            openrc.service,
            name="Stop and disable nginx",
            service=WEB_UNIT,
            running=False,
            enabled=False,
            **privilege_kwargs(host.family),
            when=is_supported,
        )
    else:
        yield op(
            systemd.service,
            name="Stop and disable nginx",
            service=WEB_UNIT,
            running=False,
            enabled=False,
            **privilege_kwargs(host.family),
            when=is_supported,
        )


def remove_demo_config(host: Host) -> Generator[OperationRequest]:
    """Delete the drop-in the handler demonstration wrote.

    ``files.file`` with ``present=False`` is the inverse of the directory's
    ``files.install`` request; the path is the example's own ``CONF_DESTS`` --
    ``/etc/nginx/conf.d`` on the two systemd families, ``/etc/nginx/http.d`` on
    Alpine -- so the two can never disagree, and the write was elevated, so the
    removal is too. The default keeps an unsupported family's kwargs evaluable;
    its request is skipped by the guard either way.
    """
    dest = CONF_DESTS.get(host.family, f"/etc/nginx/conf.d/{CONF_LEAF}")
    yield op(
        files.file,
        name=f"Remove {dest}",
        path=dest,
        present=False,
        **privilege_kwargs(host.family),
        when=is_supported,
    )


def remove_staged_files(host: Host) -> Generator[OperationRequest]:
    """Delete the ``/tmp`` payloads the directory staged with ``files.put``.

    Both belong to the login user -- the scp transfer and the marker are the
    directory's two deliberately unprivileged writes -- so neither request
    elevates, on any family. ``two_deploy_split``'s staged config and
    ``composed_sudo_policy``'s healthcheck marker go in one barrier, sorted so
    the request order is stable across phases.
    """
    for path in sorted({STAGED_CONF, MARKER_PATH}):
        yield op(
            files.file,
            name=f"Remove {path}",
            path=path,
            present=False,
            when=is_supported,
        )


def remove_packages(host: Host) -> Generator[OperationRequest]:
    """Hand the ``nginx`` install back, after the unit and its files are gone.

    The manager is the family's own, and so is the argument that finishes the
    job: ``apt`` is the only one of the three that keeps configuration files
    behind on a plain removal, so the purge flag travels with that family
    alone -- ``dnf`` and ``apk`` have no such residue to clear.
    """
    yield op(
        PACKAGE_MODULES.get(host.family, apk.packages),
        name="Remove nginx",
        packages=removal_packages(host.family),
        present=False,
        purge=host.family == "Ubuntu",
        **privilege_kwargs(host.family),
        when=is_supported,
    )


async def stop_ad_hoc_daemon(inventory: list[dict[str, Any]]) -> None:
    """Take a running nginx down on the OpenRC hosts, one guarded action at them.

    ``openrc.service`` reads ``OpenrcServices`` -- ``rc-status <runlevel>`` -- for
    its runtime axis, and that table holds only the services *assigned to* the
    runlevel. ``handler_restart``'s handler starts nginx with ``rc-service nginx
    start`` and nothing ever adds it to ``default``, so the service runs, is missing
    from the table, and the typed stop above no-ops with "service nginx is stopped"
    on the one host that needs it most -- leaving :80 held. ``rc-status -a`` does
    list it, under "Dynamic Runlevel: manual", but ``manual`` is not a runlevel name
    ``rc-status`` answers to, so no typed request reaches it and no fact gate should
    have to: this is the case the action API exists for, and the case the sibling
    teardowns use it for -- ``deprovision_podman`` and
    ``deprovision_docker_compose_v2`` each ride one guarded elevated ``Shell``
    action for the residue their operations cannot name.

    Only the OpenRC hosts are contacted, so the systemd families keep their typed
    convergence untouched. The error contract is the deploy's for the two failures
    this step cannot absorb: an unreachable host raises ``HostConnectionError`` and a
    rejected ``doas`` raises ``PrivilegeError``, each naming the host. What the command
    itself did is deliberately *not* part of that contract -- :data:`WEB_STOP_BODY`
    ends in ``|| true``, so the carrier exits 0 whether or not the init script had an
    objection, and the ``CommandError`` below is the guard for a shell that never ran.
    """
    entries = [entry for entry in inventory if entry.get("family") == "Alpine"]
    if not entries:
        return
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=WEB_STOP_COMMAND, doas=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name, WEB_STOP_COMMAND, result["exit_status"], result["stderr"]
            )


# The barriers, in the order the teardown walks them: the daemon down while its
# package is still installed, then the config the handler demo wrote, then the
# staged payloads, then the transaction. On an OpenRC host the runtime half of the
# first one is :func:`stop_ad_hoc_daemon`, which runs ahead of the whole list.
BARRIERS: tuple[tuple[str, Deploy], ...] = (
    ("unit down", stop_web_unit),
    ("drop-in gone", remove_demo_config),
    ("staged files gone", remove_staged_files),
    ("package removed", remove_packages),
)


async def deprovision_composition(inventory: list[dict[str, Any]]) -> None:
    """Tear the directory's web-server state back down on every host it reached.

    Same error contract as the directory's examples: ``HostConnectionError`` /
    ``PrivilegeError`` for transport and escalation failures, ``CommandError``
    naming the host for a failing service verb or transaction. A host the
    ``when`` guards skip is a no-op, not an error.
    """
    if not inventory:
        return
    await stop_ad_hoc_daemon(inventory)
    for _label, deploy in BARRIERS:
        await run(inventory, deploy)


async def main() -> None:
    try:
        inventory = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    # The same static decision the barriers' ``when`` guards make, so the
    # headline names the hosts the teardown can actually reach.
    hosts = [
        entry["host"] for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not hosts:
        print("\n== No supported host in the inventory; nothing to deprovision ==")
        return

    print(f"== Deprovisioning the composition directory on: {', '.join(hosts)} ==")
    try:
        await deprovision_composition(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== nginx stopped and removed, demo drop-in gone; port 80 is free ==")


if __name__ == "__main__":
    asyncio.run(main())
