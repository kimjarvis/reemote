# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: the wave tree — ``format_waves`` on a two-role program.

``run_waves`` returns a ``WaveReport``, and §7.2's tree is the design's *main
user-visible output*: the whole point of parking a body at a barrier is that
the run is no longer a flat list of commands but a scope-then-wave tree, with
each barrier printed inside the wave it closed. ``report.tree()`` and the
module-level ``format_waves(report)`` render the same string — the method is
just an alias — and nothing else in the corpus prints it, so this file is the
one that does.

Two library-shaped roles are composed into a single program to make the tree
non-trivial on its own:

- ``base_role`` installs nginx with the host family's own manager (``apt``/
  ``dnf``/``apk`` and that family's escalation tool — ``sudo`` on Ubuntu and
  RedHat, passwordless ``doas`` on the sudo-less Alpine hosts, whose ``nginx``
  apk also needs the separate ``nginx-openrc`` init-script subpackage) and
  reads it back through a ``fact`` barrier;
- ``site_role`` writes the app drop-in and starts the service with the
  family's init system (``systemd`` on Ubuntu and RedHat, ``openrc`` on
  Alpine).

``scoped("base", ...)`` and ``scoped("site", ...)`` label the two blocks, so
``format_waves`` groups first by *scope path*, then by *wave* (§7.2) — the
``(root)`` group holds the program's own stages, and a barrier-only wave shows
up with nothing but its ``barrier:`` line. Because every line still renders
through ``format_plan``/``format_log``, a wave-tree line is byte-identical to
what a plain ``run()`` example prints; only the headings are new.

Everything here runs over SSH against the inventory hosts, and the example
undoes itself: a cleanup deploy in a ``finally`` stops the service, removes
the drop-in and the preflight directory, and uninstalls the demo packages
again, on every family.

Run it with::

    uv run python examples/core/waves/run_waves_report.py --inventory inventory.json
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
    format_waves,
    op,
    openrc,
    run,
    run_waves,
    systemd,
    validate_inventory,
)
from reemote.stages import Deploy, StageItem, fact, scoped

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_waves`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_waves import inventory_parser

# The package manager, the escalation tool and the package-presence fact per
# OS family, selected from the host's static ``family``: a host is never
# addressed by a manager it does not have.
PACKAGE_MODULES = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}
PACKAGE_FACTS = {
    "Ubuntu": apt.AptPackages,
    "RedHat": dnf.DnfPackages,
    "Alpine": apk.ApkInstalledPackages,
}

STATE_DIR = "/var/lib/waves-demo"
# nginx's drop-in directory is a family fact: Ubuntu and RedHat include
# ``conf.d`` inside ``http{}``, while Alpine's stock ``nginx.conf`` includes
# ``conf.d`` at the main level -- outside ``http{}``, where a ``server{}``
# block is rejected -- and keeps its http-level drop-ins in ``http.d``. The
# app drop-in is a name-based ``server{}`` on port 80: the RedHat hosts run
# SELinux, which confines nginx to its labeled port set, so a demo cannot
# invent a high port, and a bare top-level ``server_tokens`` is rejected
# outright (a duplicate of the stock setting on every family here).
CONF_DIRS = {
    "Ubuntu": "/etc/nginx/conf.d",
    "RedHat": "/etc/nginx/conf.d",
    "Alpine": "/etc/nginx/http.d",
}
CONF_NAME = "waves-app.conf"
CONTENT = 'server { listen 80; server_name waves-app.local; return 200 "waves app"; }\n'


def conf_path(family: str) -> str:
    """The drop-in's full path for this family's nginx layout."""
    return f"{CONF_DIRS[family]}/{CONF_NAME}"

NGINX_PACKAGES = ("nginx",)
ALPINE_INIT_PACKAGE = "nginx-openrc"


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def start_service_kwargs(family: str) -> dict[str, object]:
    """The service start request's manager module and privilege flag."""
    if family == "Alpine":
        return {"module": openrc.service, "doas": True}
    return {"module": systemd.service, "sudo": True}


def base_role() -> Deploy:
    """The runtime role: install the package, then *read* it back.

    The ``fact`` barrier closes this scope's wave, so the tree carries a
    ``barrier:`` line here even though no request follows it in the same wave.
    """

    def deploy(host: Host) -> Generator[StageItem]:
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
        yield fact(PACKAGE_FACTS[host.family], name="Check nginx presence")

    return deploy


def site_role() -> Deploy:
    """The application role: write the config, then start the service.

    Both are plain requests, so they land together in one wave of the
    ``site`` scope group — no barrier, no ``barrier:`` line.
    """

    def deploy(host: Host) -> Generator[StageItem]:
        yield op(
            files.install,
            name="Write app drop-in",
            dest=conf_path(host.family),
            content=CONTENT,
            mode="0644",
            **privilege_kwargs(host.family),
        )
        service = start_service_kwargs(host.family)
        yield op(
            service.pop("module"),
            name="Start nginx",
            service="nginx",
            running=True,
            **service,
        )

    return deploy


def program(host: Host) -> Generator[StageItem]:
    """Compose both roles under labels, plus the program's own stage.

    ``yield from scoped(label, deploy)(host)`` runs the child in the *same*
    stream and tags its report block; the ``Preflight`` op at the top belongs
    to no scope, so it lands in the ``(root)`` group — that is what makes the
    tree show more than one group.
    """
    yield op(
        files.directory,
        name="Preflight",
        path=STATE_DIR,
        **privilege_kwargs(host.family),
    )
    yield from scoped("base", base_role())(host)
    yield from scoped("site", site_role())(host)


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Undo the example: stop the service, remove the artifacts, uninstall."""
    service = start_service_kwargs(host.family)
    yield op(
        service.pop("module"),
        name="Stop nginx",
        service="nginx",
        running=False,
        **service,
    )
    yield op(
        files.file,
        name="Remove app drop-in",
        path=conf_path(host.family),
        present=False,
        **privilege_kwargs(host.family),
    )
    yield op(
        files.directory,
        name="Remove the preflight directory",
        path=STATE_DIR,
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
        report, _hosts = await run_waves(inventory, program)
        assert report is not None

        # The design's headline output, printed by the module-level renderer.
        tree = format_waves(report)
        print("== format_waves(report): grouped by scope, then wave ==")
        print(tree)

        # The method is a pure alias for the function — one string, two names —
        # so a caller who has the report can reach it either way.
        assert tree == report.tree(), "tree() must be format_waves()"

        # Structure the tree makes visible: three scope groups (the program's
        # own (root) stage, plus the two labelled roles) and one barrier line,
        # from base_role's fact, sitting in the wave it closed.
        groups = {line for line in tree.splitlines() if not line.startswith(" ")}
        assert {"(root)", "base", "site"} <= groups, groups
        assert "barrier:" in tree and "Check nginx presence" in tree
        print(
            "\nscope groups: (root) + base + site; "
            "the 'barrier: Check nginx presence' line is base_role's fact, "
            "printed inside the wave it parked — format_waves is the only renderer"
        )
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
        print("\n== Cleaning up: stop, remove the artifacts, uninstall ==")
        try:
            await run(inventory, cleanup)
        except Exception as exc:
            print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
            if ok:
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
