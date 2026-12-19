# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: Ansible-style handlers -- restart a service only on change.

It demonstrates the sanctioned answer to a gap every Ansible role closes
with ``notify:`` / handlers: "restart nginx only when a package install or
a config write actually changed something" -- built from the reusable
helpers ``reemote.changed_hosts``, ``reemote.restart_handler`` and
``reemote.reload_handler`` (shipped in ``reemote.handlers``) so a role
migration does not hand-roll a bespoke ``notifying_hosts``/``build_restart_*``
pair. ``systemd.service(restarted=True)``
cannot express that by itself -- ``restarted`` is deliberately stateless, so it
restarts a running unit on EVERY deploy that reaches it, and nothing feeds
an earlier operation's outcome back into a later request:

- ``when`` guards read static inventory data only, never run outcomes;
- ``ctx.changed`` flows one way (operation -> driver -> ``ApplyReport``),
  so a deploy body cannot observe its own earlier operations' results;
- under ``run()``, branching on "did the config write change?" inside ONE
  deploy would yield different request sequences per phase (prepare sees
  pre-state, apply sees live state) and ``run_apply`` raises
  ``DeterminismError``. On the ``run_waves`` barrier path a ``checkpoint``
  reads those same outcomes in-stream -- see the closing paragraph below.

The fix is the **two-deploy outcome split**, a sibling of the fact split
in ``two_deploy_split.py``: the outcome read moves into the gap between
two complete prepare/apply cycles.

1. ``configure_nginx`` -- a branch-free deploy that installs nginx and
   writes a comment-only drop-in with ``files.install`` (the
   spool-and-install family, content-idempotent). Both requests are named;
   their names are the notifying sets, the analogue of Ansible's ``notify:``
   on every task -- the install name queues the restart channel, the config
   name the reload one. Where the drop-in goes,
   which packages bring the service under a manager, and how the host
   elevates are all read from the host's static ``family``: Ubuntu and
   RedHat nginx read ``/etc/nginx/conf.d`` and are one ``nginx`` package,
   while Alpine's package ships ``/etc/nginx/http.d`` and no init script at
   all -- that lives in the separate ``nginx-openrc`` apk -- and its hosts
   have no ``sudo``, only a passwordless ``doas``.
2. The notification reads: ``changed_hosts(report, ...)`` filters run
   1's ``ApplyReport.log`` for entries that are ``changed`` AND named in
   the channel's set, and freezes the host names into a ``frozenset`` -- one
   read per channel. A
   ``changed`` entry is trustworthy: the driver is fail-fast (a non-zero
   exit raises ``CommandError``), so it means the commands really ran.
   The apply-phase join of run 1 is the barrier -- every config write has
   landed before any handler is planned.
3. The handler deploys, assembled from those frozen sets: two notification
   channels, the canonical role pairing -- a package change restarts the
   daemon (``RESTARTING`` -> ``restart_handler``) while a config write merely
   reloads it (``RELOADING`` -> ``reload_handler``) -- for the systemd
   families, and -- because every factory in ``reemote.handlers`` names
   ``systemd.service`` and elevates with ``sudo`` -- the
   :func:`openrc_service_handler` twin for the OpenRC hosts, pinning the
   same two verbs. All four branches consult frozen sets, never a live fact
   or report, so every generator is a pure function of static input and the
   determinism guard holds. Deduplication and end-of-run flushing come free:
   at most one request per host per handler, after ALL notifying operations,
   exactly like an Ansible handler.

The verb semantics are the same on both managers and both handlers:
``restarted=True`` only restarts a service that is already running and
``reloaded=True`` only reloads one; the default ``running=True`` starts a
stopped one. So the first pass (fresh install, unit stopped) STARTS nginx --
both queues are full, so a notified host restarts and then reloads, the
redundancy two queued Ansible handlers would also produce -- and a converged
re-run of the whole script does nothing: run 1 reports no change, both frozen
sets are empty, and the handler deploys yield no request at all.

The trade-offs, mirroring Ansible: the handlers act in a second full
prepare/apply cycle, and a ``dry=True`` preview of run 1 cannot know
whether they will fire (Ansible check mode skips handlers for the same
reason). The dry preview of run 2 below IS honest -- it is computed
against the frozen outcomes of run 1.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated up front with ``validate_inventory``; every
typed request carries ``when=is_supported``, which states the families the
example dispatches for rather than naming one -- the OpenRC twin's requests
instead gate on the frozen host set -- and the handler run builds fresh hosts
from the same inventory via the default factory.

On the barrier path (``run_waves``) this is one stream, not two runs: the
notification read becomes ``notified = changed_hosts(yield
checkpoint("configure done"), RESTARTING)`` and the handler requests follow in
the same body -- the checkpoint closes the wave whose ``changed`` flags it
reports, so the branch needs no frozen snapshot and no second ``run()``. The
library still ships the two-deploy form because ``run()`` has no ``checkpoint``:
a plain deploy body cannot observe its own earlier outcomes, so the split into
``changed_hosts(report, ...)`` between two cycles is how a ``run()``
deploy notifies. ``examples/core/waves/checkpoint_handler.py`` is the
in-stream twin. The two-``run()`` split below stays legitimate -- and is what a
deploy on the barrier-free path must use.

Everything the deploys write is this example's own payload, so a cleanup pass
in a ``finally`` undoes it, in the reverse of the deploy order: the unit the
handler started goes down and loses its boot assignment at the init system
the host actually runs, the drop-in is deleted through the same ``CONF_DESTS``
path, and the packages are handed back last -- dependencies named, because
removing the metapackage alone leaves the daemon installed. On the OpenRC
hosts the typed runtime stop is blind to the ad-hoc start (the handler never
assigned nginx a runlevel), so :func:`stop_ad_hoc_daemon` -- one guarded
elevated ``Shell`` action at the Alpine entries, the slot actions occupy
before, between and after deploys -- runs ahead of the typed teardown.
``--check`` stops after run 1's dry plan: a dry run cannot know whether the
handlers will fire (Ansible check mode skips handlers for the same reason),
so there is nothing honest to preview past it.

Run it with::

    uv run python examples/core/composition/handler_restart.py --inventory inventory.json
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Callable, Generator, Iterable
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
    changed_hosts,
    dnf,
    files,
    format_log,
    format_plan,
    gather_action,
    op,
    openrc,
    reload_handler,
    restart_handler,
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

# The config payload: a comment-only drop-in, valid nginx configuration.
# files.install takes a plain str (hashable, equal across phases) and is
# idempotent on content, so a re-run transfers and installs nothing.
NGINX_CONF_CONTENT = (
    "# Managed by reemote -- handler demonstration drop-in.\n"
    "# Editing this text is what notifies the nginx restart handler.\n"
)

# The service both the tasks and the handler address; the same name on all
# three families -- the systemd unit stem and the OpenRC init script alike.
SERVICE_NAME = "nginx"

# Where each family's nginx looks for server blocks: Debian/Ubuntu and the
# RedHat builds include ``conf.d/*.conf``, Alpine's ships ``http.d/*.conf``.
CONF_LEAF = "reemote-handler-demo.conf"
CONF_DESTS = {
    "Ubuntu": f"/etc/nginx/conf.d/{CONF_LEAF}",
    "RedHat": f"/etc/nginx/conf.d/{CONF_LEAF}",
    "Alpine": f"/etc/nginx/http.d/{CONF_LEAF}",
}

# The packages that put nginx under this host's service manager. Alpine splits
# the OpenRC script out of the daemon apk, so installing ``nginx`` alone leaves
# nothing for ``rc-service`` to start.
NGINX_PACKAGES = {
    "Ubuntu": ("nginx",),
    "RedHat": ("nginx",),
    "Alpine": ("nginx", "nginx-openrc"),
}

# What each family's nginx transaction actually leaves installed, metapackage
# and dependencies named -- the *removal* set the cleanup hands back. A name
# that is not installed is simply not in the removal set the fact gate
# produces.
WEB_REMOVAL_PACKAGES = {
    "Ubuntu": ("nginx", "nginx-core", "nginx-common"),
    "RedHat": ("nginx", "nginx-core", "nginx-filesystem"),
    "Alpine": ("nginx", "nginx-openrc"),
}

# The package manager and escalation tool per OS family: a stock Alpine image
# ships no ``sudo`` at all -- only a passwordless ``doas``.
PACKAGE_MODULES = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The runtime stop the typed request cannot deliver on an OpenRC host, in two
# clauses because the daemon can be running two ways: the init script's own
# ``stop`` behind an existence test, then a ``pkill`` for a master whose
# script is already gone -- the state an interrupted cleanup leaves. The
# bracket in ``DAEMON_PATTERN`` keeps the pattern from matching the command
# line that carries it, and the whole path keeps it off the ``openresty``
# build's identically named daemon. The whole body rides one ``sh -c``: an
# action's escalation is applied to the command *string*, so a bare ``;``
# would put every clause after the first back on the login user. The trailing
# ``|| true`` masks the body's exit status: a ``stop`` that objects because
# the daemon is already gone is not a cleanup failure.
WEB_INIT = f"/etc/init.d/{SERVICE_NAME}"
WEB_DAEMON = "/usr/sbin/nginx"
DAEMON_PATTERN = f"[{WEB_DAEMON[0]}]{WEB_DAEMON[1:]}"
WEB_STOP_BODY = (
    f"test ! -x {WEB_INIT} || rc-service {SERVICE_NAME} stop; "
    f'pkill -f "{DAEMON_PATTERN}" || true'
)
WEB_STOP_COMMAND = f"sh -c '{WEB_STOP_BODY}'"

#: The families this example knows how to configure and restart; every host in
#: the demo inventory is one of them, so nothing is skipped for being unknown.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The notification channels: request names whose `changed` outcome queues
# each handler -- the analogue of Ansible's `notify:` list. The split is the
# canonical role pairing: a package change restarts the daemon, a config
# write merely reloads it.
RESTARTING = frozenset({"Install nginx"})
RELOADING = frozenset({"Install demo config"})

# A teardown/handler-shaped deploy, the same contract the library factories return.
Deploy = Callable[[Host], Generator[OperationRequest]]


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def is_supported(host: Host) -> bool:
    """``when`` guard: the host runs a family this example was written for.

    Reads only static inventory data and stays a stable module-level
    function -- the two rules every ``when`` predicate follows so both
    deploy phases reach the same eligibility decision. Manager, path, package
    set and restart verb are all dispatched per family below, so the guard
    names the supported set instead of one family.
    """
    return host.family in SUPPORTED_FAMILIES


def configure_nginx(host: Host) -> Generator[OperationRequest]:
    """Deploy 1: the notifying tasks, branch-free so both phases agree.

    Both requests are named; each name queues one notification channel --
    the install into ``RESTARTING``, the config write into ``RELOADING`` --
    and whether they report ``changed`` is decided by the operations
    themselves against real host state (package present? content
    identical?), never here.
    """
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install nginx",
        packages=NGINX_PACKAGES[host.family],
        when=is_supported,
        **privilege_kwargs(host.family),
    )
    yield op(
        files.install,
        name="Install demo config",
        content=NGINX_CONF_CONTENT,
        dest=CONF_DESTS[host.family],
        when=is_supported,
        **privilege_kwargs(host.family),
    )


def openrc_service_handler(
    hosts: Iterable[str],
    service: str,
    *,
    restarted: bool = False,
    reloaded: bool = False,
) -> Deploy:
    """Hand-built OpenRC twin of :func:`reemote.service_handler`.

    Every factory in ``reemote.handlers`` builds ``systemd.service`` requests
    and elevates with ``sudo``, so an OpenRC host cannot use them -- but the
    handler *contract* transfers unchanged: pure over the frozen host set, one
    request per host, the same ``"{verb} {service} (handler)"`` label. Only the
    verb's home and the escalation tool differ; the verb flags match
    ``openrc.service``'s own -- ``restarted=True`` restarts a running unit,
    ``reloaded=True`` reloads one -- and the caller pins exactly one, so the
    label names the idiom queued.
    """
    notified = frozenset(hosts)
    verb = "Restart" if restarted else "Reload"

    def handler(host: Host) -> Generator[OperationRequest]:
        if host.name in notified:
            yield op(
                openrc.service,
                name=f"{verb} {service} (handler)",
                service=service,
                restarted=restarted,
                reloaded=reloaded,
                doas=True,
            )

    return handler


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Self-undo deploy: stop, unconfigure and uninstall the demo's nginx.

    The typed half of the teardown, in the reverse of the deploy order: the
    unit the handler started goes down and loses its boot assignment at the
    init system the host actually runs, the drop-in ``files.install`` wrote
    is deleted through the same ``CONF_DESTS`` path, and the packages are
    handed back last -- dependencies named, because removing the metapackage
    alone leaves the daemon installed. On the OpenRC hosts the runtime half
    of the first request is blind to the ad-hoc start (see
    :func:`stop_ad_hoc_daemon`), which runs ahead of this deploy in
    ``main``'s ``finally``. The defaults on the lookups keep an unsupported
    family's kwargs evaluable; its requests are skipped by the guard either
    way.
    """
    if host.family == "Alpine":
        yield op(
            openrc.service,
            name="Stop and disable nginx",
            service=SERVICE_NAME,
            running=False,
            enabled=False,
            **privilege_kwargs(host.family),
            when=is_supported,
        )
    else:
        yield op(
            systemd.service,
            name="Stop and disable nginx",
            service=SERVICE_NAME,
            running=False,
            enabled=False,
            **privilege_kwargs(host.family),
            when=is_supported,
        )
    dest = CONF_DESTS.get(host.family, f"/etc/nginx/conf.d/{CONF_LEAF}")
    yield op(
        files.file,
        name=f"Remove {dest}",
        path=dest,
        present=False,
        **privilege_kwargs(host.family),
        when=is_supported,
    )
    removal = WEB_REMOVAL_PACKAGES.get(host.family, ())
    yield op(
        PACKAGE_MODULES.get(host.family, apk.packages),
        name="Remove nginx",
        packages=removal,
        present=False,
        purge=host.family == "Ubuntu",
        **privilege_kwargs(host.family),
        when=is_supported,
    )


async def stop_ad_hoc_daemon(inventory: list[dict[str, Any]]) -> None:
    """Take the handler-started nginx down on the OpenRC hosts, one action at them.

    ``openrc.service`` reads ``OpenrcServices`` -- ``rc-status <runlevel>`` --
    for its runtime axis, and that table holds only the services *assigned to*
    the runlevel. The handler starts nginx with ``rc-service nginx start`` and
    nothing ever adds it to ``default``, so the daemon runs, is missing from
    the table, and the typed stop no-ops with "service nginx is stopped" on
    the one host that needs it most -- leaving :80 held. ``rc-status -a`` does
    list it, under "Dynamic Runlevel: manual", but ``manual`` is not a runlevel
    name ``rc-status`` answers to, so no typed request reaches it. Wrapping
    the action as ``op(Shell, ...)`` cannot express it either -- an action
    class is not an operation and ``materialize`` refuses it -- so the stop
    rides ``gather_action`` after the runs, the slot actions occupy before,
    between and after deploys
    (``examples/core/actions/action_in_deploy_guard.py``).

    Only the OpenRC hosts are contacted, so the systemd families keep their
    typed convergence untouched. The error contract is the deploy's for the
    two failures this step cannot absorb: an unreachable host raises
    ``HostConnectionError`` and a rejected ``doas`` raises ``PrivilegeError``,
    each naming the host. What the command itself did is deliberately *not*
    part of that contract -- :data:`WEB_STOP_BODY` ends in ``|| true``, so the
    carrier exits 0 whether or not the init script had an objection, and the
    ``CommandError`` below is the guard for a shell that never ran.
    """
    entries = [entry for entry in inventory if entry.get("family") == "Alpine"]
    if not entries:
        return
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=WEB_STOP_COMMAND, doas=True
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name, WEB_STOP_COMMAND, result["exit_status"], result["stderr"]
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

        # Dry plan for the notifying tasks. --check stops here: a dry run 1
        # cannot know whether the handlers will fire (Ansible check mode skips
        # handlers for the same reason), so there is nothing honest to preview
        # past this point.
        plans, _, _hosts = await run(inventory, configure_nginx, dry=True)
        print("\n== Deploy 1 plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        if args.check:
            return

        ok = False
        try:
            # Run 1: the notifying tasks. Its apply-phase join is the barrier
            # guaranteeing every config write landed before the handlers plan.
            plans, report, _hosts = await run(inventory, configure_nginx)
            print("\n== Deploy 1: install + configure nginx ==")
            print(format_plan(plans))
            assert report is not None
            print(format_log(report))

            # The notification reads: freeze which hosts each handler must
            # visit, with the library helper -- one pass over run 1's apply
            # log per channel, selecting the entries whose name is in that
            # channel's set and that reported a change.
            restart_changed = changed_hosts(report, RESTARTING)
            reload_changed = changed_hosts(report, RELOADING)
            print("\n== Handler notifications ==")
            if restart_changed:
                print("restart queued for: " + ", ".join(sorted(restart_changed)))
            else:
                print("no restarting operation changed -- restart handler idle")
            if reload_changed:
                print("reload queued for: " + ", ".join(sorted(reload_changed)))
            else:
                print("no reloading operation changed -- reload handler idle")

            # Build the handler deploys ONCE, before either of their phases:
            # the dry run and the real run use the very same callables closing
            # over the same frozen sets -- determinism by construction. The
            # library factories cover the systemd families (restart on a
            # package change, reload on a config write); the OpenRC twin pins
            # the same two verbs for Alpine.
            systemd_restart = restart_handler(
                restart_changed, SERVICE_NAME, when=is_supported
            )
            systemd_reload = reload_handler(
                reload_changed, SERVICE_NAME, when=is_supported
            )
            openrc_restart = openrc_service_handler(
                restart_changed, SERVICE_NAME, restarted=True
            )
            openrc_reload = openrc_service_handler(
                reload_changed, SERVICE_NAME, reloaded=True
            )

            def handlers(host: Host) -> Generator[OperationRequest]:
                if host.family == "Alpine":
                    yield from openrc_restart(host)
                    yield from openrc_reload(host)
                else:
                    yield from systemd_restart(host)
                    yield from systemd_reload(host)

            # --dry for the handlers: an honest preview, because the branch
            # consults run 1's frozen outcomes, not pre-deployment state.
            plans, _, _hosts = await run(inventory, handlers, dry=True)
            print("\n== Handler plan (prepare phase, --dry) ==")
            print(format_plan(plans))

            # Real handler run: on a first pass both queues are full, so a
            # notified host restarts and then reloads -- the redundancy two
            # queued Ansible handlers would also produce; on a converged
            # re-run both sets are empty and the deploy yields nothing.
            plans, report, _hosts = await run(inventory, handlers)
            print("\n== Handler run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Self-undo: the ad-hoc daemon stop goes first -- on the OpenRC
            # hosts the typed stop cannot reach a daemon the handler started
            # without a runlevel -- then the typed teardown. A cleanup failure
            # must not mask the main failure, but a cleanup failure after a
            # successful run still exits non-zero.
            print("\n== Cleaning up: nginx stopped and removed ==")
            try:
                await stop_ad_hoc_daemon(inventory)
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
