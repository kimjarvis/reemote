# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: a ``fact`` barrier -- branch a deploy on what the host reports.

This is a *usage* example, not part of the library. A ``fact`` barrier parks
the deploy body mid-stream, the driver runs the fact on the real host, and
``gen.send`` resumes the body with the result -- so the requests *after* the
barrier can depend on what the host just said, without tripping any
determinism guard: ``run_waves`` materializes and applies one request per
step, so there is no prepare/apply window for the branch to diverge in.

The stream, run over SSH against the inventory hosts:

1. install ``nginx`` with the family's own manager (``apt``/``dnf``/``apk``
   and that family's escalation tool);
2. ensure the family's nginx drop-in directory exists (``conf.d`` on Ubuntu
   and RedHat, ``http.d`` on Alpine, whose stock ``nginx.conf`` includes
   ``conf.d`` outside ``http{}``);
3. ``yield fact(PACKAGE_FACTS[host.family], ...)`` -- the barrier: the
   package-presence fact of whichever manager the host owns. The fact classes
   return different shapes per family (apk's entries carry a scalar
   ``version``, the others a ``versions`` list), but all of them name the
   package under ``entry["name"]``, which is the only field the branch reads;
4. only when the host really reports nginx -- which it just installed -- write
   a redirect drop-in and start the service (``systemd`` on Ubuntu and
   RedHat, ``openrc`` on Alpine, whose ``nginx`` apk also needs the separate
   ``nginx-openrc`` init-script subpackage installed up front).

A second ``run_waves`` pass over the same real hosts then shows the
converged face: every install, write and start replays as ``no change``,
because the first pass left the state it wanted behind. That replaces the
in-memory seeding the wave examples used to do with ``SimulatedHost``: on
real hosts, convergence is what the second pass *measures*, not what a
fixture pre-seeds.

The example undoes itself: a cleanup deploy in a ``finally`` stops the
service, removes the drop-in and uninstalls the demo packages again, on
every family.

Run it with::

    uv run python examples/core/waves/barrier_fact.py --inventory inventory.json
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
from reemote.stages import StageItem, fact

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_waves`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_waves import inventory_parser

# The package manager, the escalation tool and the package-presence fact per
# OS family, selected from the host's static ``family``: a host is never
# addressed by a manager it does not have, and a stock Alpine image ships no
# ``sudo`` at all -- only a passwordless ``doas``.
PACKAGE_MODULES = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}
PACKAGE_FACTS = {
    "Ubuntu": apt.AptPackages,
    "RedHat": dnf.DnfPackages,
    "Alpine": apk.ApkInstalledPackages,
}

# nginx's drop-in directory is a family fact: Ubuntu and RedHat include
# ``conf.d`` inside ``http{}``, while Alpine's stock ``nginx.conf`` includes
# ``conf.d`` at the main level -- outside ``http{}``, where a ``server{}``
# block is rejected -- and keeps its http-level drop-ins in ``http.d``. The
# redirect carries a ``server_name`` so it cannot collide with the stock
# catch-all default site on the families that ship one.
CONF_DIRS = {
    "Ubuntu": "/etc/nginx/conf.d",
    "RedHat": "/etc/nginx/conf.d",
    "Alpine": "/etc/nginx/http.d",
}
CONF_NAME = "waves-redirect.conf"
CONTENT = "server { server_name waves.local; return 301 https://$host$request_uri; }\n"


def conf_path(family: str) -> str:
    """The drop-in's full path for this family's nginx layout."""
    return f"{CONF_DIRS[family]}/{CONF_NAME}"

# The package set the example installs and, in cleanup, removes again. On
# Alpine the ``nginx`` apk is daemon-only -- its OpenRC init script lives in
# the separate ``nginx-openrc`` subpackage, so the service request would have
# nothing to start without it.
NGINX_PACKAGES = ("nginx",)
ALPINE_INIT_PACKAGE = "nginx-openrc"


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def service_flag_kwargs(family: str) -> dict[str, object]:
    """The service request's manager module and privilege flag per family."""
    if family == "Alpine":
        return {"module": openrc.service, "doas": True}
    return {"module": systemd.service, "sudo": True}


def configure(host: Host) -> Generator[StageItem]:
    """Install nginx, read the fact back, then act on the answer.

    Everything before the barrier runs unconditionally; everything after it
    is gated on what the host reported. The gate is the whole point: on a
    host where the fact had come back empty the drop-in and the service start
    would simply not be yielded.
    """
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
        files.directory,
        name="Ensure the drop-in directory",
        path=CONF_DIRS[host.family],
        **privilege_kwargs(host.family),
    )

    # The barrier: park until every host is here, run the family's
    # package-presence fact on the real host, resume with the result. The
    # fact class is chosen by *static* inventory data (the Subscript keeps
    # the static arity scan honest: a fact resolved per family cannot be
    # checked against one signature), while the *value* is fresh host state.
    present = yield fact(PACKAGE_FACTS[host.family], name="Is nginx installed?")
    installed = any(entry["name"] == "nginx" for entry in present)
    print(f"{host.name}: fact says nginx installed={installed}")

    if installed:
        yield op(
            files.install,
            name="Write the redirect drop-in",
            dest=conf_path(host.family),
            content=CONTENT,
            mode="0644",
            **privilege_kwargs(host.family),
        )
        service = service_flag_kwargs(host.family)
        yield op(
            service.pop("module"),
            name="Start nginx",
            service="nginx",
            running=True,
            **service,
        )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Undo the example: stop the service, remove the drop-in, uninstall."""
    service = service_flag_kwargs(host.family)
    yield op(
        service.pop("module"),
        name="Stop nginx",
        service="nginx",
        running=False,
        **service,
    )
    yield op(
        files.file,
        name="Remove the redirect drop-in",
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

    ok = False
    try:
        # First pass: the install changes, the fact barrier sees nginx, the
        # gated write and start land on every host.
        report, _hosts = await run_waves(inventory, configure)
        print("\n== Wave tree: install, fact barrier, gated configure ==")
        print(report.tree())

        # Converged replay over the same real hosts: the barrier still fires
        # (the host really has nginx), but every gated request now replays as
        # no change. The install is the canary: it must report no change,
        # because the first pass left the package behind.
        again, _hosts = await run_waves(inventory, configure)
        print("\n== Converged replay ==")
        print(again.tree())
        reinstalled = [
            entry.host
            for entry in again.merged().log
            if entry.name == "Install nginx" and entry.changed
        ]
        assert not reinstalled, f"install changed again on: {reinstalled}"
        print("converged: the fact-gated branch replays with no change anywhere")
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
