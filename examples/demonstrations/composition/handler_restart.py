# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: Ansible-style handlers -- restart a service only on change.

It demonstrates the sanctioned answer to a gap every Ansible role closes
with ``notify:`` / handlers: "restart nginx only when a package install or
a config write actually changed something" -- built from the reusable
helpers ``reemote.changed_hosts`` and ``reemote.restart_handler`` (shipped
in ``reemote.handlers``) so a role migration does not hand-roll a bespoke
``notifying_hosts``/``build_restart_*`` pair. ``systemd.service(restarted=True)``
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
   their names form the NOTIFYING set, the analogue of Ansible's
   ``notify: restart nginx`` on every config task. Where the drop-in goes,
   which packages bring the service under a manager, and how the host
   elevates are all read from the host's static ``family``: Ubuntu and
   RedHat nginx read ``/etc/nginx/conf.d`` and are one ``nginx`` package,
   while Alpine's package ships ``/etc/nginx/http.d`` and no init script at
   all -- that lives in the separate ``nginx-openrc`` apk -- and its hosts
   have no ``sudo``, only a passwordless ``doas``.
2. The notification read: ``changed_hosts(report, NOTIFYING)`` filters run
   1's ``ApplyReport.log`` for entries that are ``changed`` AND named in
   NOTIFYING, and freezes the host names into a ``frozenset``. A
   ``changed`` entry is trustworthy: the driver is fail-fast (a non-zero
   exit raises ``CommandError``), so it means the commands really ran.
   The apply-phase join of run 1 is the barrier -- every config write has
   landed before any restart is planned.
3. The handler deploy, assembled from that frozen set: ``restart_handler``
   for the systemd families, and -- because every helper in
   ``reemote.handlers`` names ``systemd.service`` and elevates with ``sudo``
   -- the :func:`openrc_restart_handler` twin for the OpenRC hosts. Both
   branches consult the frozen set, never a live fact or report, so the
   generator is a pure function of static input and the determinism guard
   holds. Deduplication and end-of-run flushing come free: at most one
   restart request per host, after ALL notifying operations, exactly like
   an Ansible handler.

The service semantics inside the handler are the same on both managers:
``restarted=True`` only restarts a service that is already running; the
default ``running=True`` starts a stopped one. So the first pass (fresh
install, unit stopped) STARTS nginx, and a converged re-run of the whole
script does nothing: run 1 reports no change, the frozen set is empty, and
the handler deploy yields no request at all.

The trade-offs, mirroring Ansible: the restart happens in a second full
prepare/apply cycle, and a ``dry=True`` preview of run 1 cannot know
whether the handler will fire (Ansible check mode skips handlers for the
same reason). The dry preview of run 2 below IS honest -- it is computed
against the frozen outcome of run 1.

The inventory is read from the ``inventory.json`` in the current working directory
(validated up front with ``validate_inventory``); every request carries
``when=is_supported``, which states the families the example dispatches for rather
than naming one, and the run-2 factory builds fresh hosts from the same inventory
via the default factory.

On the barrier path (``run_waves``) this is one stream, not two runs: the
notification read becomes ``notified = changed_hosts(yield
checkpoint("configure done"), NOTIFYING)`` and the handler requests follow in
the same body -- the checkpoint closes the wave whose ``changed`` flags it
reports, so the branch needs no frozen snapshot and no second ``run()``. The
library still ships the two-deploy form because ``run()`` has no ``checkpoint``:
a plain deploy body cannot observe its own earlier outcomes, so the split into
``changed_hosts(report, NOTIFYING)`` between two cycles is how a ``run()``
deploy notifies. ``examples/demonstrations/waves/checkpoint_handler.py`` is the
in-stream twin. The two-``run()`` split below stays legitimate -- and is what a
deploy on the barrier-free path must use.

Run it with::

    uv run python examples/demonstrations/composition/handler_restart.py
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator, Iterable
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
    changed_hosts,
    dnf,
    files,
    format_log,
    format_plan,
    op,
    openrc,
    restart_handler,
    run,
    validate_inventory,
)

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

# The package manager and escalation tool per OS family: a stock Alpine image
# ships no ``sudo`` at all -- only a passwordless ``doas``.
PACKAGE_MODULES = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

#: The families this example knows how to configure and restart; every host in
#: the demo inventory is one of them, so nothing is skipped for being unknown.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The notification channel: request names whose `changed` outcome queues
# the restart handler -- the analogue of Ansible's `notify:` list.
NOTIFYING = frozenset({"Install nginx", "Install demo config"})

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

    Both requests are named after their NOTIFYING entries; whether they
    report ``changed`` is decided by the operations themselves against
    real host state (package present? content identical?), never here.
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


def openrc_restart_handler(hosts: Iterable[str], service: str) -> Deploy:
    """Hand-built OpenRC twin of :func:`reemote.restart_handler`.

    Every factory in ``reemote.handlers`` builds ``systemd.service`` requests
    and elevates with ``sudo``, so an OpenRC host cannot use them -- but the
    handler *contract* transfers unchanged: pure over the frozen host set, one
    request per host per service, the same ``"Restart {service} (handler)"``
    label. Only the verb's home and the escalation tool differ.
    """
    notified = frozenset(hosts)

    def handler(host: Host) -> Generator[OperationRequest]:
        if host.name in notified:
            yield op(
                openrc.service,
                name=f"Restart {service} (handler)",
                service=service,
                restarted=True,
                doas=True,
            )

    return handler


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Run 1: the notifying tasks. Its apply-phase join is the barrier
        # guaranteeing every config write landed before the handler plans.
        plans, report, _hosts = await run(inventory, configure_nginx)
        print("\n== Deploy 1: install + configure nginx ==")
        print(format_plan(plans))
        assert report is not None
        print(format_log(report))

        # The notification read: freeze which hosts the handler must visit,
        # with the library helper -- one pass over run 1's apply log selecting
        # the entries whose name is in NOTIFYING and that reported a change.
        changed = changed_hosts(report, NOTIFYING)
        print("\n== Handler notifications ==")
        if changed:
            print("restart queued for: " + ", ".join(sorted(changed)))
        else:
            print("no notifying operation changed -- handler idle")

        # Build the handler deploy ONCE, before either of its phases: the
        # dry run and the real run use the very same callable closing over
        # the same frozen set -- determinism by construction. The library
        # factory covers the systemd families; the OpenRC arm covers Alpine.
        systemd_restart = restart_handler(changed, SERVICE_NAME, when=is_supported)
        openrc_restart = openrc_restart_handler(changed, SERVICE_NAME)

        def restart(host: Host) -> Generator[OperationRequest]:
            if host.family == "Alpine":
                yield from openrc_restart(host)
            else:
                yield from systemd_restart(host)

        # --dry for the handler: an honest preview, because the branch
        # consults run 1's frozen outcome, not pre-deployment state.
        plans, _, _hosts = await run(inventory, restart, dry=True)
        print("\n== Handler plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real handler run: restart (or start) nginx on notified hosts only.
        plans, report, _hosts = await run(inventory, restart)
        print("\n== Handler run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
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
