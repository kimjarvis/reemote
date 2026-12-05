# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the tools the server examples read or manage, on every family.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for the ``server`` examples that shell out to a tool the demo
images do not all carry:

* ``server_lsb_release.py`` reads ``server.LsbRelease`` (``lsb_release -ca``) and
  ``server_locales.py`` reads ``server.Locales`` (``locale -a``). Neither binary
  is on the Alpine base image -- BusyBox has no ``locale`` applet and no
  ``lsb_release`` -- and the RedHat hosts ship neither ``lsb_release`` nor a
  French glibc locale package. A missing binary exits 127, which the library
  raises as ``CommandNotFoundError``, so an unguarded gather would abort on those
  hosts instead of answering.
* ``server_op_locale.py`` drives ``server.locale``, which reads
  ``/etc/locale.gen`` *before* its idempotence gate and raises ``OperationError``
  when no line matches. Debian-family systems own that file; the RedHat and
  Alpine images have none at all, so the seed is part of the prerequisite.
* ``server_wait_url.py`` polls an endpoint with ``server.wait_url``, whose
  ``HttpEndpoint`` fact shells out to ``curl`` -- absent on the Alpine base image
  -- against the family's own web server, which is provisioned too.

Each step is a real operation, so provisioning is the reemote equivalent of one
shell command per family::

    sudo apt-get install -y lsb-release locales curl      # Ubuntu
    sudo dnf -y install epel-release                       # RedHat
    sudo dnf -y install lsb_release glibc-langpack-fr     # RedHat
    doas apk add lsb-release-minimal musl-locales curl    # Alpine

The deploys are idempotent on their manager's installed-packages fact: the Ubuntu
demo host already carries all three debs and plans nothing, and a host that has
the packages since a previous run sends no transaction either.

The deploys carry no ``when`` guard: the family is selected *before* the deploy
runs, because each one needs its own package manager, its own package names and
its own escalator. Every entry point groups the inventory by ``family`` and
drives only the matching deploy, so a host is contacted exactly once and by the
manager that exists on it. Elevation differs the same way: ``apt``/``dnf`` write a
root-owned package database that ``sudo`` reaches, while the Alpine host has no
``sudo`` installed at all -- ``sudo apk add`` would die with ``sh: sudo: not
found`` before reaching ``apk`` -- so its requests are flagged ``doas=True`` and
the driver runs passwordless ``doas -n``.

Package names are the other family-specific fact. ``lsb-release`` (Debian) and
``lsb-release-minimal`` (Alpine) both put ``/usr/bin/lsb_release`` on the PATH,
while Enterprise Linux has no ``redhat-lsb-core`` to ask for -- the name is
absent from the EL9 and the EL10 repositories alike (a live ``dnf install
redhat-lsb-core`` reports ``No match for argument`` on AlmaLinux 10, and ``dnf
repoquery 'redhat-lsb*'`` answers nothing there) -- and EPEL's own package is
literally named ``lsb_release`` on both majors, ``lsb_release-3.2-2.el9`` on the
EL9 host and ``lsb_release-3.3-5.el10_0`` on the EL10 one. The Enterprise Linux
gap is therefore the repository, not the spelling: a bare EL host ships no EPEL,
so ``install_tools_dnf`` yields a ``dnf.packages`` request for ``epel-release``
before the one for the tools -- the two-step the ``ufw`` examples use for their
EPEL-only firewall, and what the ``repo_epel`` role does in its first wave.
``locale -a`` comes from
``locales`` on Debian, from glibc itself on Enterprise Linux (where the *French*
data needs ``glibc-langpack-fr``) and from ``musl-locales`` on Alpine, which is
the apk owning ``/usr/bin/locale``. The same split explains ``/etc/locale.gen``:
the Debian package installs the full distro file, the other two families have no
owner for it and receive a one-line seed that names only the locale the example
manages -- enough for the operation's definition-line lookup, which runs before
the gate that decides nothing needs doing.

The module is importable (``from provision_server import provision_server_tools``)
and also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/server/provision_server.py

The basename is deliberately ``provision_server.py`` rather than
``provision.py``: the server directory already owns ``provision.py`` for the
mount prerequisites ``server_mount.py`` needs, and the offline example harness
imports every example in one process, where a second bare ``provision`` would
resolve ``from provision import ...`` against whichever directory was imported
first.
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
    apk,
    apt,
    dnf,
    files,
    op,
    run,
    validate_inventory,
)

# The Ubuntu debs: ``lsb-release`` owns ``/usr/bin/lsb_release``, ``locales``
# owns ``/etc/locale.gen`` and ``locale-gen``, and ``curl`` is what
# ``server.wait_url`` polls with. A module-level tuple, so the request kwargs
# stay hashable and identical in the prepare and apply phases.
UBUNTU_SERVER_PACKAGES = ("lsb-release", "locales", "curl")

# The Enterprise Linux RPMs: EPEL's ``lsb_release`` ships the command the
# ``LsbRelease`` fact runs, ``glibc-langpack-fr`` is what puts ``fr_FR.UTF-8``
# in ``locale -a`` (glibc itself provides the command), and ``curl`` is already
# in the base image but is named so the step is complete on a bare host. The
# names are the same on EL9 and EL10; what differs is that neither ships EPEL
# enabled, hence the ``EPEL_PACKAGES`` request that precedes this one.
REDHAT_SERVER_PACKAGES = ("lsb_release", "glibc-langpack-fr", "curl")

# The repository-release package that puts EPEL's ``lsb_release`` in reach, on
# both Enterprise Linux majors. In its own request ahead of the tools because one
# ``dnf`` transaction cannot see the repository file a package of the same
# transaction installs. A module-level tuple, so the request kwargs stay hashable
# and identical in the prepare and apply phases.
EPEL_PACKAGES = ("epel-release",)

# The Alpine apks: BusyBox carries no ``locale`` applet and no ``lsb_release``,
# so ``musl-locales`` and ``lsb-release-minimal`` are real work on the base
# image, next to ``curl``.
ALPINE_SERVER_PACKAGES = ("lsb-release-minimal", "musl-locales", "curl")

# The ``/etc/locale.gen`` seed for the two families that ship no such file.
# ``server.locale`` looks the definition line up *before* its gate, so the file
# has to exist and carry exactly one line matching ``<locale>[ \t]``; the locale
# itself is pre-generated by the package step, so the operation plans no change.
# musl spells a locale without a charset (``locale -a`` prints ``fr_FR``), where
# glibc prints ``fr_FR.UTF-8`` -- hence two different seeds.
ALPINE_LOCALE_GEN = "fr_FR UTF-8\n"
REDHAT_LOCALE_GEN = "fr_FR.UTF-8 UTF-8\n"
LOCALE_GEN_PATH = "/etc/locale.gen"

# The web server each family ships and whose default site the wait examples poll.
# On Alpine the init script is a separate apk, and the OpenRC service name the
# ``openrc.service`` request manages is ``nginx``.
UBUNTU_WEB_PACKAGES = ("nginx",)
REDHAT_WEB_PACKAGES = ("httpd",)
ALPINE_WEB_PACKAGES = ("nginx", "nginx-openrc", "curl")


def install_tools_apt(host: Host) -> Generator[OperationRequest]:
    """Install the Ubuntu tool packages with ``apt.packages``.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact, and the Ubuntu demo host already carries all three
    debs, so the request normally plans no change. Installing writes the
    root-owned package database, hence ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install lsb-release, locales and curl",
        packages=UBUNTU_SERVER_PACKAGES,
        sudo=True,
    )


def install_tools_dnf(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL, then install the Enterprise Linux tool packages.

    ``lsb_release`` comes from EPEL, which a bare EL9 or EL10 host does not
    enable out of the box, so the deploy yields a ``dnf.packages`` request for
    ``epel-release`` first and only then one for the tools; the separate requests
    let the second ``dnf`` run read the repository file the first installed.
    ``glibc-langpack-fr`` comes from BaseOS/AppStream and ``curl`` is in the base
    image. ``dnf.packages`` is idempotent on the installed-packages fact, so a
    host provisioned by an earlier run plans no transaction -- the release package
    aside, since the AlmaLinux 10 demo host installed it as
    ``epel-release-almalinux-altarch`` and that step replans, only for ``dnf`` to
    answer ``already installed / Nothing to do`` and exit 0. The bare name is still
    the right ask on EL10: the demo host's own ``dnf`` history transaction 14 ran
    ``install -y epel-release`` and installed the three packages of that release
    RPM, which is what put ``lsb_release`` in reach there. The RPM database is
    root-owned, so ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
    )
    yield op(
        dnf.packages,
        name="Install lsb_release, glibc-langpack-fr and curl",
        packages=REDHAT_SERVER_PACKAGES,
        sudo=True,
    )


def install_tools_apk(host: Host) -> Generator[OperationRequest]:
    """Install the Alpine tool packages with ``apk.packages``.

    The BusyBox base image has no ``lsb_release`` and no ``locale``, so
    ``lsb-release-minimal`` and ``musl-locales`` are what the two fact reads
    actually need there, and ``curl`` is what the wait examples need.
    ``apk.packages`` is idempotent on ``ApkInstalledPackages``. The request is
    flagged ``doas=True`` rather than ``sudo=True``: the Alpine host has no
    ``sudo``, and the driver runs the passwordless ``doas -n apk add`` that its
    ``/etc/doas.conf`` allows.
    """
    yield op(
        apk.packages,
        name="Install lsb-release-minimal, musl-locales and curl",
        packages=ALPINE_SERVER_PACKAGES,
        doas=True,
    )


def seed_locale_gen_dnf(host: Host) -> Generator[OperationRequest]:
    """Write the one-line ``/etc/locale.gen`` the Enterprise Linux image lacks.

    ``server.locale`` reads the file and searches it for the locale's definition
    line before it consults the ``Locales`` fact, so a host with no file raises
    ``OperationError`` even where the locale is already installed. The seed is
    installed by ``files.install`` -- the spool transfer rides the login user and
    the elevated ``sh -c`` writes ``/etc`` -- and is idempotent on content, so a
    host that already holds exactly these bytes plans no change.
    """
    yield op(
        files.install,
        name="Seed /etc/locale.gen",
        content=REDHAT_LOCALE_GEN,
        dest=LOCALE_GEN_PATH,
        mode="0644",
        sudo=True,
    )


def seed_locale_gen_apk(host: Host) -> Generator[OperationRequest]:
    """Write the one-line ``/etc/locale.gen`` the Alpine image lacks.

    The same seed as the RedHat step with musl's spelling of the locale name
    (``fr_FR``, no charset). ``/etc`` is root-owned, so the install elevates --
    with ``doas``, since the Alpine host has no ``sudo``.
    """
    yield op(
        files.install,
        name="Seed /etc/locale.gen",
        content=ALPINE_LOCALE_GEN,
        dest=LOCALE_GEN_PATH,
        mode="0644",
        doas=True,
    )


def install_web_apt(host: Host) -> Generator[OperationRequest]:
    """Install Ubuntu's web server (``nginx``) with ``apt.packages``.

    The wait examples start and enable the unit themselves; this step only puts
    the daemon on the box so their ``systemd.service`` request has something to
    manage. Idempotent: the demo host already runs nginx, so no change is
    planned.
    """
    yield op(
        apt.packages,
        name="Install nginx",
        packages=UBUNTU_WEB_PACKAGES,
        sudo=True,
    )


def install_web_dnf(host: Host) -> Generator[OperationRequest]:
    """Install the Enterprise Linux web server (``httpd``) with ``dnf.packages``.

    The demo RedHat hosts carry no web server in the base install, so this is
    real work: it pulls ``httpd-core`` and the distribution test page that the
    host's default vhost serves. ``sudo=True`` for the RPM database.
    """
    yield op(
        dnf.packages,
        name="Install httpd",
        packages=REDHAT_WEB_PACKAGES,
        sudo=True,
    )


def install_web_apk(host: Host) -> Generator[OperationRequest]:
    """Install Alpine's web server and its OpenRC init script with ``apk``.

    Two apks: ``nginx`` is the daemon, ``nginx-openrc`` the ``/etc/init.d``
    script the ``openrc.service`` request starts and adds to the ``default``
    runlevel -- without it Alpine has no way to talk about the service at all.
    ``curl`` rides along because ``server.wait_url`` polls with it. Every
    request is ``doas=True``: no ``sudo`` on this host.
    """
    yield op(
        apk.packages,
        name="Install nginx, nginx-openrc and curl",
        packages=ALPINE_WEB_PACKAGES,
        doas=True,
    )


# Each inventory family's tool-provisioning deploy: its package manager, the
# packages that own the commands the facts run and its escalator.
TOOL_PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_tools_apt,
    "RedHat": install_tools_dnf,
    "Alpine": install_tools_apk,
}

# The families that own no ``/etc/locale.gen`` and therefore need the seed. The
# Ubuntu entry is deliberately absent: ``locales`` installs the distro's full
# file, and overwriting it would be a downgrade rather than a prerequisite.
LOCALE_GEN_PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": seed_locale_gen_dnf,
    "Alpine": seed_locale_gen_apk,
}

# Each family's web-server deploy, keyed the same way.
WEB_PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_web_apt,
    "RedHat": install_web_dnf,
    "Alpine": install_web_apk,
}


async def _provision(
    inventory: list[dict[str, Any]],
    provisioners: dict[str, Callable[[Host], Generator[OperationRequest]]],
) -> None:
    """Drive one family-keyed deploy table across the matching hosts.

    The shared body of the three public helpers below: group the inventory by
    ``family``, then ``run`` each family's deploy -- and only that one -- to
    completion over the real SSH transport. ``run`` materializes and closes its
    own hosts, so every step is an independent barrier. An entry of a family the
    table does not know is left alone entirely.
    """
    for family, deploy in provisioners.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def provision_server_tools(inventory: list[dict[str, Any]]) -> None:
    """Install ``lsb_release``, the locale tooling and ``curl`` on every host.

    The shared prerequisite the two fact examples and ``server_op_locale.py``
    await before their own logic. Returns nothing and prints nothing -- it is a
    pure helper; the caller (an example's ``main`` or this module's) owns the
    output. An unreachable host or a rejected escalation raises
    ``HostConnectionError`` / ``PrivilegeError``; a failed install raises
    ``CommandError`` naming the host and the package command. With no host of a
    family in the inventory that family's step is skipped.
    """
    await _provision(inventory, TOOL_PROVISIONERS)


async def provision_locale_gen(inventory: list[dict[str, Any]]) -> None:
    """Seed ``/etc/locale.gen`` on the two families that ship none.

    ``server.locale``'s definition-line lookup runs before its change gate, so
    the RedHat and Alpine hosts need the file for the request to be evaluable at
    all. The Ubuntu family is skipped: its ``locales`` package already owns the
    real file. Same error contract and same no-host-of-family behaviour as
    :func:`provision_server_tools`.
    """
    await _provision(inventory, LOCALE_GEN_PROVISIONERS)


async def provision_web_server(inventory: list[dict[str, Any]]) -> None:
    """Install the family's web server (plus ``curl`` on Alpine).

    The prerequisite the four web-server examples await: ``server.wait_service``
    and the OpenRC wait poll a service the image has to have installed first.
    Starting and enabling it is the examples' own deploy, not this step.
    """
    await _provision(inventory, WEB_PROVISIONERS)


def _hosts_of(inventory: list[dict[str, Any]], family: str) -> list[str]:
    """The inventory names of one family, for the standalone report below."""
    return [entry["host"] for entry in inventory if entry.get("family") == family]


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    for label, provisioners in (
        ("server tools", TOOL_PROVISIONERS),
        ("locale.gen seed", LOCALE_GEN_PROVISIONERS),
        ("web server", WEB_PROVISIONERS),
    ):
        for family in provisioners:
            hosts = _hosts_of(inventory, family)
            if not hosts:
                continue
            print(
                f"\n== Provisioning {label} on the {family} hosts: "
                f"{', '.join(hosts)} =="
            )
        try:
            await _provision(inventory, provisioners)
        except (CommandError, HostConnectionError, PrivilegeError) as exc:
            # The library reports every host-level failure as a typed error
            # whose message names the host and the failing command. Print that
            # message -- no traceback -- and exit non-zero.
            print(f"\nERROR: {exc}", file=sys.stderr)
            raise SystemExit(1) from exc

    print("== server tools, locale.gen and web server ready on every family ==")


if __name__ == "__main__":
    asyncio.run(main())
