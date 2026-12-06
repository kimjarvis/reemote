# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the website article's stack after the directory sweep.

This is a *usage* example, not part of the library. Every script in this
directory runs against the ``"Ubuntu"`` entries of ``inventory.json`` only, and
each one leaves the stack up: ``nginx.py`` installs and starts nginx,
``static_site.py`` and ``https.py`` publish a site on port ``80``, and
``web_app.py`` adds a Flask service behind it. Issue #107 class A is what that
residue costs the rest of the corpus -- a server parked on ``80`` makes every
later example that starts Apache die on
``could not bind to address [::]:80``, so this teardown is what hands the port
back at the directory boundary::

    sudo systemctl stop reemote-app && sudo systemctl disable reemote-app
    sudo systemctl stop nginx && sudo systemctl disable nginx
    sudo rm -f /etc/nginx/sites-enabled/<domain> /etc/nginx/sites-available/<domain>
    sudo rm -f /etc/nginx/sites-enabled/<domain>-acme /etc/nginx/sites-available/<domain>-acme
    sudo rm -rf /var/www/<domain>
    sudo rm -f /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh
    sudo rm -f /etc/systemd/system/reemote-app.service; sudo systemctl daemon-reload
    sudo rm -rf /opt/reemote-app /etc/opt/reemote-app
    sudo userdel -rf reemote-app; sudo groupdel reemote-socket; sudo groupdel reemote-app
    sudo apt-get purge -y nginx certbot python3-venv

The barriers run in reverse dependency order, the same way the sibling
teardowns under ``examples/modules/`` do. First both units go down while their
unit files and binaries still exist -- the Flask app before nginx, because
nginx proxies to the app's socket and a reload of a half-gone upstream is the
noisier failure. Then the fixtures and the files the examples wrote: the two
``/tmp`` greetings, the nginx site pairs (``sites-enabled`` half through
``files.link``, which is how ``nginx_site`` created it, ``sites-available`` half
through ``files.file``), the webroot, and the Certbot renewal hook. Then the
application tree -- unit file plus an unconditional ``daemon-reload``,
``/etc/opt/reemote-app`` and ``/opt/reemote-app``, which carries the virtualenv
and therefore the ``flask``/``gunicorn`` wheels -- and the service accounts.
Last the packages: ``apt.packages`` with ``present=False, purge=True`` over the
names this directory installed.

Every request is fact-gated, so a host the examples never landed on (an
inventory with no ``"Ubuntu"`` entry, or one already torn down) sends nothing
and a re-run converges clean. Two things are deliberately *not* reversed.
``python3`` is named by ``app_site`` but ships in the base image, so purging it
would drop the host below its pre-example state rather than restore it; and the
packaged ``sites-enabled/default`` link, which ``nginx_base`` disables, comes
back with the package on the next install and so needs no re-creation here.
Issued certificate material under ``/etc/letsencrypt`` also stays put: only
``certbot delete`` understands that store, and this directory's examples
normally never get a real certificate anyway, since the inventory's
``site_domain`` is not a public DNS name.

The module is runnable on its own::

    uv run python examples/articles/website/deprovision_website.py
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
    apt,
    files,
    op,
    run,
    server,
    systemd,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from website import RENEWAL_HOOK_PATH, acme_paths, site_domain

# The repository inventory, resolved from this file so the script runs from any
# working directory. Read inside :func:`main` rather than at import, so that
# importing this module (which the offline example harness does) touches no host
# state at all.
INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"

# A teardown barrier: the same shape the directory's deploys have.
Deploy = Callable[[Host], Generator[OperationRequest]]

# The one family the article's examples serve. Every barrier is gated on it, so
# a RedHat-only or Alpine-only inventory sends nothing here.
FAMILIES = ("Ubuntu",)

# The greeting files ``hello.py`` and ``operations.py`` write as the login user,
# so their removal needs no elevation either.
GREETING_PATHS = ("/tmp/reemote-hello.txt", "/tmp/reemote-host.txt")

# The application tree ``app_site`` builds and the unit it installs. Named from
# the same constants the article's deploy uses -- the paths are literals in
# ``website.py``, repeated here as teardown inputs.
APP_UNIT = "reemote-app"
APP_UNIT_PATH = f"/etc/systemd/system/{APP_UNIT}.service"
APP_SOURCE_PATH = "/opt/reemote-app"
APP_CONFIG_PATH = "/etc/opt/reemote-app"

# The accounts ``app_users`` creates. ``www-data`` is only ever *granted* the
# socket group, and that membership lives in the ``reemote-socket`` line of
# ``/etc/group``, so removing the group takes it back -- the packaged account
# itself is never touched here.
APP_USER = "reemote-app"
APP_GROUPS = ("reemote-socket", "reemote-app")

# The debs this directory installs. ``nginx`` comes from ``nginx_base``,
# ``certbot`` from ``nginx_site``'s HTTPS branch and ``python3-venv`` from
# ``app_site``; ``python3`` is base-image-owned and kept (see the docstring).
REMOVED_PACKAGES = ("nginx", "certbot", "python3-venv")


def stop_units(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the app, then nginx, while their units still exist."""
    yield op(
        systemd.service,
        name="Stop and disable the Flask app",
        service=APP_UNIT,
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        systemd.service,
        name="Stop and disable nginx",
        service="nginx",
        running=False,
        enabled=False,
        sudo=True,
    )


def remove_fixtures(host: Host) -> Generator[OperationRequest]:
    """Delete the two ``/tmp`` files the first examples write."""
    for path in GREETING_PATHS:
        yield op(
            files.file,
            name=f"Remove {path}",
            path=path,
            present=False,
        )


def remove_site_files(host: Host) -> Generator[OperationRequest]:
    """Delete one host's nginx sites, webroot and certificate renewal hook.

    The domain is ``site_domain``'s own answer -- the inventory's ``site_domain``
    extra, else the host name -- so the teardown names exactly the files
    ``home_site`` and ``app_site`` wrote, and reads only static inventory data
    the way the article's deploys do. Each site exists twice (the installed file
    under ``sites-available`` and the enabling symlink under ``sites-enabled``),
    plus the ``-acme`` pair ``https.py`` adds.
    """
    domain = site_domain(host)
    available, enabled = acme_paths(domain)
    yield op(
        files.link,
        name=f"Disable site {domain}",
        path=f"/etc/nginx/sites-enabled/{domain}",
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name=f"Remove site {domain}",
        path=f"/etc/nginx/sites-available/{domain}",
        present=False,
        sudo=True,
    )
    yield op(
        files.link,
        name=f"Disable ACME site {domain}",
        path=enabled,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name=f"Remove ACME site {domain}",
        path=available,
        present=False,
        sudo=True,
    )
    yield op(
        files.directory,
        name=f"Remove webroot /var/www/{domain}",
        path=f"/var/www/{domain}",
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name=f"Remove {RENEWAL_HOOK_PATH}",
        path=RENEWAL_HOOK_PATH,
        present=False,
        sudo=True,
    )


def remove_app_tree(host: Host) -> Generator[OperationRequest]:
    """Delete the unit file (then reload), the source tree and the config.

    The ``daemon_reload`` is the unconditional form on purpose: ``run`` builds
    the whole plan before it applies a step, so a state-gated reload asked about
    the *pre-removal* unit and would skip the reload that deleting the file
    needs. ``/opt/reemote-app`` holds the virtualenv, so its ``pip.packages``
    installs leave with the directory rather than needing their own request.
    """
    yield op(
        files.file,
        name=f"Remove {APP_UNIT_PATH}",
        path=APP_UNIT_PATH,
        present=False,
        sudo=True,
    )
    yield op(
        systemd.daemon_reload,
        name="Reload systemd after removing the app unit",
        sudo=True,
    )
    for path in (APP_CONFIG_PATH, APP_SOURCE_PATH):
        yield op(
            files.directory,
            name=f"Remove {path}",
            path=path,
            present=False,
            sudo=True,
        )


def remove_app_accounts(host: Host) -> Generator[OperationRequest]:
    """Delete the service account and the two groups the article creates."""
    yield op(
        server.user,
        name="Remove the app service account",
        user=APP_USER,
        present=False,
        remove_home=True,
        sudo=True,
    )
    for group in APP_GROUPS:
        yield op(
            server.group,
            name=f"Remove the {group} group",
            group=group,
            present=False,
            sudo=True,
        )


def remove_packages(host: Host) -> Generator[OperationRequest]:
    """Purge nginx, Certbot and the venv tooling this directory installed."""
    yield op(
        apt.packages,
        name="Remove nginx, certbot and python3-venv",
        packages=REMOVED_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


# The barriers, in the order the teardown walks them: the article's own
# dependency order reversed, with the package transaction last.
BARRIERS: tuple[tuple[str, Deploy], ...] = (
    ("units down", stop_units),
    ("example fixtures gone", remove_fixtures),
    ("nginx sites gone", remove_site_files),
    ("application tree gone", remove_app_tree),
    ("service accounts gone", remove_app_accounts),
    ("packages removed", remove_packages),
)


def ubuntu_entries(inventory: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The inventory's Ubuntu hosts -- the only ones the article deploys to."""
    return [entry for entry in inventory if entry.get("family") in FAMILIES]


async def deprovision_website(inventory: list[dict[str, Any]]) -> None:
    """Tear the article's stack back down on every Ubuntu host.

    Same error contract as the directory's examples: ``HostConnectionError`` /
    ``PrivilegeError`` for transport and escalation failures, ``CommandError``
    naming the host for a failing systemctl, ``userdel``/``groupdel`` or apt
    transaction. An inventory with no Ubuntu host is a no-op, not an error.
    """
    entries = ubuntu_entries(inventory)
    if not entries:
        return
    for _label, deploy in BARRIERS:
        await run(entries, deploy)


async def main() -> None:
    try:
        inventory = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Ubuntu inventory ==")
    hosts = [entry["host"] for entry in ubuntu_entries(inventory)]
    print(", ".join(hosts) if hosts else "(empty)")
    if not hosts:
        print("\n== No Ubuntu host in the inventory; nothing to deprovision ==")
        return

    print(f"== Deprovisioning the website article stack on: {', '.join(hosts)} ==")
    try:
        await deprovision_website(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("\n== nginx removed; port 80 is free again ==")


if __name__ == "__main__":
    asyncio.run(main())
