# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: a handler in one stream — ``checkpoint`` + ``changed_hosts`` + restart.

``examples/core/composition/handler_restart.py`` shows the barrier-free
notification idiom: run the configuring deploy, read its ``ApplyReport`` in
the gap *between* two complete ``run()`` cycles, freeze the changed hosts
with ``changed_hosts``, and let a second deploy carry the restart. On the
wave path the same Ansible ``notify:`` fan-in needs no gap at all — a
``checkpoint`` barrier *is* the read: it closes the wave the notifying
requests just ran in and sends back that wave's ``ApplyReport``, sliced to
the checkpoint's scope, with no host contact (§4.3).

This file also makes the one silent failure of the model runnable: **check-
point placement**. A checkpoint reports only the wave that just ended, so a
second checkpoint placed straight after the first closes a barrier-only wave
and reads an empty report — every notification it meant to relay is lost,
and the run still exits 0. Both the correct placement and the misplaced twin
are run below, because a trap only described in prose gets rediscovered as a
bug report.

Everything here runs over SSH against the inventory hosts, with the family's
own manager and escalation tool (``apt``/``dnf`` + ``sudo``, ``apk`` +
passwordless ``doas``) and the family's init system (``systemd`` on Ubuntu
and RedHat, ``openrc`` on Alpine -- whose ``nginx`` apk needs the separate
``nginx-openrc`` init-script subpackage, so the handler has something to
restart). The restart handler itself,
:func:`reemote.handlers.restart_handler`, yields ``systemd.service``
requests, so the Alpine hosts take the manual ``openrc.service`` branch of
the same idiom; the request name is spelled identically so the assertion
cannot tell the difference.

Three passes over the same real hosts:

1. the correct stream -- install, write, checkpoint, restart where changed;
   on a first pass every host changed, so every host is restarted;
2. a converged replay -- nothing changes, the checkpoint notifies nobody and
   the handler wave empties itself;
3. the misplaced twin -- the same drop-in is rewritten with *different*
   content (a real change, seen by the correctly placed checkpoint), then a
   second checkpoint straight after reads the empty barrier-only wave and
   feeds the handler nothing. The config changed; nobody was restarted; the
   run still exits 0.

The example undoes itself: a cleanup deploy in a ``finally`` stops the
service, removes the drop-in and uninstalls the demo packages again.

Run it with::

    uv run python examples/core/waves/checkpoint_handler.py --inventory inventory.json
"""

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
    files,
    op,
    openrc,
    run,
    run_waves,
    systemd,
    validate_inventory,
)
from reemote.handlers import changed_hosts, restart_handler
from reemote.stages import StageItem, checkpoint

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_waves`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_waves import inventory_parser

# The package manager and the escalation tool per OS family, selected from
# the host's static ``family``: a host is never addressed by a manager it
# does not have, and a stock Alpine image ships no ``sudo`` at all -- only a
# passwordless ``doas``.
PACKAGE_MODULES = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# nginx's drop-in directory is a family fact: Ubuntu and RedHat include
# ``conf.d`` inside ``http{}``, while Alpine's stock ``nginx.conf`` includes
# ``conf.d`` at the main level -- outside ``http{}``, where a ``server{}``
# block is rejected -- and keeps its http-level drop-ins in ``http.d``. The
# drop-in is a name-based ``server{}`` on port 80: the RedHat hosts run
# SELinux, which confines nginx to its labeled port set, so a demo cannot
# invent a high port, and a bare top-level ``server_tokens`` is rejected
# outright (a duplicate of the stock setting on every family here). The
# rewrite below changes the response body, so it is a real change the
# checkpoint can see.
CONF_DIRS = {
    "Ubuntu": "/etc/nginx/conf.d",
    "RedHat": "/etc/nginx/conf.d",
    "Alpine": "/etc/nginx/http.d",
}
CONF_NAME = "waves-greeting.conf"
CONTENT = 'server { listen 80; server_name waves-greeting.local; return 200 "hello from $hostname"; }\n'
CONTENT_V2 = 'server { listen 80; server_name waves-greeting.local; return 200 "hello again from $hostname"; }\n'


def conf_path(family: str) -> str:
    """The drop-in's full path for this family's nginx layout."""
    return f"{CONF_DIRS[family]}/{CONF_NAME}"

# The notification channel: the request names that queue the handler, exactly
# the ``notify:`` list an Ansible handler would carry. ``changed_hosts``
# matches these against ``LogEntry.name`` -- the literal ``name=`` of the
# request, not the text rendered in the tree.
NOTIFYING = {"Install nginx", "Write nginx drop-in"}

NGINX_PACKAGES = ("nginx",)
ALPINE_INIT_PACKAGE = "nginx-openrc"


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def installing(host: Host) -> Generator[OperationRequest]:
    """The notifying stages shared by both streams: install, then write."""
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install nginx",
        packages=NGINX_PACKAGES,
        **privilege_kwargs(host.family),
    )
    if host.family == "Alpine":
        yield op(
            apk.packages,
            name="Install the nginx init script",
            packages=(ALPINE_INIT_PACKAGE,),
            doas=True,
        )
    yield op(
        files.install,
        name="Write nginx drop-in",
        dest=conf_path(host.family),
        content=CONTENT,
        mode="0644",
        **privilege_kwargs(host.family),
    )


def restart_when_notified(
    notified: frozenset[str], host: Host
) -> Generator[OperationRequest]:
    """The handler half, per init system, with one shared request name.

    ``restart_handler`` yields ``systemd.service`` requests, so on the
    systemd families it is composed in directly. On Alpine the same idiom is
    spelled with ``openrc.service(restarted=True)`` under the same name, so
    the merged log cannot tell the two managers apart.
    """
    if host.family == "Alpine":
        if host.name in notified:
            yield op(
                openrc.service,
                name="Restart nginx (handler)",
                service="nginx",
                restarted=True,
                doas=True,
            )
        return
    yield from restart_handler(notified, "nginx")(host)


def deploy(host: Host) -> Generator[StageItem]:
    """Configure nginx and restart it only where the config actually changed.

    The stream: install, write, ``yield checkpoint(...)`` -- the report the
    two-deploy split read in the gap between runs now arrives *inside* the
    body -- and the handler requests after it. The checkpoint must
    immediately follow the stage it reports on; that is rule 4 of the role
    model, and the misplaced stream below proves what breaking it costs.
    """
    yield from installing(host)

    # The in-stream notification read: closes the wave the requests above
    # just ran in and returns its ApplyReport. No host contact, no second run.
    report = yield checkpoint("configure done")
    notified = changed_hosts(report, NOTIFYING)
    print(f"{host.name}: notified={sorted(notified) or 'nobody'}")

    # The handler composes with plain ``yield from``; run_waves gives it its
    # own wave after the checkpoint.
    yield from restart_when_notified(notified, host)


def misplaced(host: Host) -> Generator[StageItem]:
    """The anti-pattern: a second checkpoint right after the first.

    The rewrite with ``CONTENT_V2`` is a *real* change, so the correctly
    placed checkpoint sees it -- and the second checkpoint, straight after,
    closes a barrier-only wave, reads an empty report, and feeds the handler
    nobody. The config changed and nobody was restarted, silently.
    """
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install nginx",
        packages=NGINX_PACKAGES,
        **privilege_kwargs(host.family),
    )
    yield op(
        files.install,
        name="Write nginx drop-in",
        dest=conf_path(host.family),
        content=CONTENT_V2,
        mode="0644",
        **privilege_kwargs(host.family),
    )

    report = yield checkpoint("configure done")
    notified = changed_hosts(report, NOTIFYING)
    lost = yield checkpoint("configure done (again)")
    stale = changed_hosts(lost, NOTIFYING)
    print(f"{host.name}: correct={sorted(notified)} misplaced={sorted(stale) or 'nobody'}")
    yield from restart_when_notified(stale, host)


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Undo the example: stop the service, remove the drop-in, uninstall."""
    if host.family == "Alpine":
        yield op(
            openrc.service,
            name="Stop nginx",
            service="nginx",
            running=False,
            doas=True,
        )
    else:
        yield op(
            systemd.service,
            name="Stop nginx",
            service="nginx",
            running=False,
            sudo=True,
        )
    yield op(
        files.file,
        name="Remove nginx drop-in",
        path=conf_path(host.family),
        present=False,
        **privilege_kwargs(host.family),
    )
    yield op(
        PACKAGE_MODULES[host.family],
        name="Uninstall nginx",
        packages=NGINX_PACKAGES,
        present=False,
        **privilege_kwargs(host.family),
    )
    if host.family == "Alpine":
        yield op(
            apk.packages,
            name="Uninstall the nginx init script",
            packages=(ALPINE_INIT_PACKAGE,),
            present=False,
            doas=True,
        )


def _restarts(report) -> set[str]:
    """The hosts the handler restarted, read off the merged log."""
    return {
        entry.host
        for entry in report.merged().log
        if "(handler)" in entry.name and entry.changed
    }


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))
    if not inventory:
        print("\nEmpty inventory; nothing to do.")
        return
    roster = {entry["host"] for entry in inventory}

    ok = False
    try:
        # First pass: everything changes, so the checkpoint notifies every
        # host and the handler restarts nginx on every host.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree: one stream, handler after the checkpoint ==")
        print(report.tree())
        restarted = _restarts(report)
        print(f"restarted: {', '.join(sorted(restarted)) or 'nobody'}")
        assert restarted == roster, restarted

        # Converged replay: no write changes, so the checkpoint notifies
        # nobody and the handler wave empties itself.
        again, _hosts = await run_waves(inventory, deploy)
        print("\n== Converged replay ==")
        print(f"handler entries: {len(_restarts(again))} (nothing changed; nobody restarted)")
        assert not _restarts(again), _restarts(again)

        # The trap, run for real: the rewrite is a genuine change the correct
        # checkpoint sees, the misplaced one reads an empty report, and the
        # handler it feeds restarts nobody -- while the run still exits 0.
        print("\n== Misplaced checkpoint (the silent-loss anti-pattern) ==")
        trap, _hosts = await run_waves(inventory, misplaced)
        print(trap.tree())
        lost_restarts = _restarts(trap)
        assert not lost_restarts, lost_restarts
        print("the drop-in changed; the misplaced checkpoint restarted nobody")
        ok = True
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed
        # error naming the host and the failing command. Print it -- no
        # traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Undo whatever landed, on every host, whatever happened above. A
        # cleanup failure must not replace the run's own error; a cleanup
        # failure after a successful run still exits non-zero.
        print("\n== Cleaning up: stop, remove the drop-in, uninstall ==")
        try:
            await run(inventory, cleanup)
        except Exception as exc:
            print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
            if ok:
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
