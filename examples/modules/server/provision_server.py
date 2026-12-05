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

Package names and repositories are the other family-specific facts.
``lsb-release`` (Debian) and ``lsb-release-minimal`` (Alpine) both put
``/usr/bin/lsb_release`` on the PATH. Enterprise Linux ships no such package in
its own repositories on *either* major: the RPM is an EPEL one, and a bare EL
host enables no EPEL out of the box, so the RedHat sequence runs ``epel-release``
as its own request ahead of the tools -- the same two-step the ``ufw`` examples
use for their EPEL-only firewall and the ``repo_epel`` role uses in its first
wave -- because a single transaction cannot see the repository file that
transaction installs. That release package needs no guessing either: it resolves
from the distribution's own extras repository on both majors (verified live as
``epel-release`` in CentOS Stream 9's ``extras-common``, and as a virtual provide
of ``epel-release-almalinux-altarch`` in AlmaLinux 10's ``extras``). The *name*
of the lsb RPM is then asked of the host instead of assumed.
``LSB_PROBE_COMMAND`` lists the two spellings the lsb core has ever carried and
the helper keeps the first its now-enabled repositories offer. Both demo
Enterprise Linux hosts answer ``lsb_release`` -- literally, on EL9 (CentOS Stream
9: ``lsb_release-3.2-2.el9``) and on EL10 (AlmaLinux 10.3:
``lsb_release-3.3-5.el10_0``) -- and neither repo set carries ``redhat-lsb-core``,
the older Fedora name: a live ``dnf install redhat-lsb-core`` on the Enterprise
Linux 10 demo host reports ``No match for argument``. Probing rather than
pinning the major version is what keeps the step working if a future EL revision
(or a differently-spelled repository) renames it back; an inconclusive probe
falls back to the EPEL name so the failure lands in dnf's own report instead of a
silently skipped tool.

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
    Shell,
    apk,
    apt,
    dnf,
    files,
    gather_action,
    op,
    run,
    validate_inventory,
)

# The Ubuntu debs: ``lsb-release`` owns ``/usr/bin/lsb_release``, ``locales``
# owns ``/etc/locale.gen`` and ``locale-gen``, and ``curl`` is what
# ``server.wait_url`` polls with. A module-level tuple, so the request kwargs
# stay hashable and identical in the prepare and apply phases.
UBUNTU_SERVER_PACKAGES = ("lsb-release", "locales", "curl")

# The Enterprise Linux tool packages other than the lsb RPM:
# ``glibc-langpack-fr`` is what puts ``fr_FR.UTF-8`` in ``locale -a`` (glibc
# itself provides the command) and comes from BaseOS/AppStream, and ``curl`` is
# already in the base image but is named so the step is complete on a bare host.
REDHAT_TOOL_TAIL = ("glibc-langpack-fr", "curl")

# The names an Enterprise Linux repository has used for the RPM owning
# ``/usr/bin/lsb_release``, in the order the probe prefers them. EPEL spells it
# ``lsb_release`` on EL9 *and* EL10 (verified live on both demo hosts);
# ``redhat-lsb-core`` is the older Fedora name, kept as a candidate so a host
# whose repository carries only that spelling still gets the command.
LSB_PACKAGE_CANDIDATES = ("lsb_release", "redhat-lsb-core")

# The spelling used for a host the probe could not answer for -- the EPEL name,
# so an unanswerable probe leaves the report in dnf's own output rather than in a
# silently skipped prerequisite.
LSB_DEFAULT_PACKAGE = "lsb_release"

# The RedHat tool packages on that default spelling: the lsb RPM first, then the
# two base-repository ones.
REDHAT_SERVER_PACKAGES = (LSB_DEFAULT_PACKAGE, *REDHAT_TOOL_TAIL)

# Asks the host which of the two candidate names its enabled repositories
# offer, one name per line (``--queryformat`` avoids parsing the NEVRA the
# default output prints). Read-only. A name the repositories do not carry simply
# prints nothing, so the command exits 0 whether or not either half exists.
LSB_PROBE_COMMAND = (
    "dnf -q repoquery " + " ".join(LSB_PACKAGE_CANDIDATES) + " --queryformat '%{name}\\n'"
)

# The probe's outcome, keyed by inventory name and filled by
# :func:`probe_redhat_lsb_packages` between the EPEL install and the tool
# install. It is frozen before either deploy phase, which is what makes the
# per-host name legal for the determinism guard -- the deploy reads a stable
# table, never live state, so prepare and apply plan the identical request.
LSB_PACKAGE_BY_HOST: dict[str, str] = {}

# The EPEL repository-release package. Both Enterprise Linux majors ship the lsb
# RPM only from EPEL, and a bare host has no ``epel`` repository until this is
# installed, so it is its own ``dnf.packages`` request ahead of the tool request.
# The name itself resolves from the distribution's own extras repository on both
# majors -- CentOS Stream 9's ``extras-common`` carries it under its own name,
# AlmaLinux 10's ``extras`` as a virtual provide of
# ``epel-release-almalinux-altarch``, which ``dnf.packages`` matches through
# ``RpmProvides`` (issue #76), so the step converges there too. The bare name is
# the right ask on Enterprise Linux 10 as well: that demo host's own ``dnf``
# history transaction 14 ran ``install -y epel-release``, and the three packages
# of that release RPM are what put ``lsb_release`` in reach there.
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


def install_epel_dnf(host: Host) -> Generator[OperationRequest]:
    """Enable the EPEL repository that carries the lsb RPM.

    Its own deploy, run ahead of the tool install, because one dnf transaction
    cannot resolve against the repository file that same transaction installs.
    Branch-free and idempotent: ``dnf.packages`` is idempotent on the installed
    packages fact -- and on AlmaLinux 10 the request name ``epel-release`` is a
    virtual provide of ``epel-release-almalinux-altarch``, which the operation
    matches through ``RpmProvides`` (issue #76) -- so a host that already has EPEL
    plans no transaction. Both the rpm database and ``/etc/yum.repos.d`` are
    root-owned, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
    )


def redhat_server_packages(host: Host) -> tuple[str, ...]:
    """The host's RedHat tool tuple, with its probed lsb provider first.

    Reads the frozen :data:`LSB_PACKAGE_BY_HOST` table -- filled once by
    :func:`probe_redhat_lsb_packages` before either deploy phase -- so the two
    phases of one run plan the identical request; a host the probe did not answer
    for keeps :data:`LSB_DEFAULT_PACKAGE`.
    """
    return (LSB_PACKAGE_BY_HOST.get(host.name, LSB_DEFAULT_PACKAGE), *REDHAT_TOOL_TAIL)


def pick_lsb_package(stdout: str) -> str | None:
    """The first candidate name the probe's answer offers, or ``None``.

    Pure over the command's stdout, which is what makes the choice testable
    without a host: blank lines (dnf5 pads its answer) and names outside
    :data:`LSB_PACKAGE_CANDIDATES` are ignored, and candidate order is the
    preference, so an EL host offering both spellings gets the EPEL one.
    """
    offered = {line.strip() for line in stdout.splitlines() if line.strip()}
    return next((name for name in LSB_PACKAGE_CANDIDATES if name in offered), None)


def install_tools_dnf(host: Host) -> Generator[OperationRequest]:
    """Install the Enterprise Linux tool packages with ``dnf.packages``.

    The lsb name is the host's probed one (:func:`redhat_server_packages`), so the
    request names the package the host's now-enabled EPEL really offers;
    ``glibc-langpack-fr`` comes from BaseOS/AppStream and ``curl`` is in the base
    image. ``dnf.packages`` is idempotent on the installed-packages fact, so a host
    provisioned by an earlier run plans no transaction. The RPM database is
    root-owned, so ``sudo=True``.
    """
    packages = redhat_server_packages(host)
    yield op(
        dnf.packages,
        name=f"Install {packages[0]}, glibc-langpack-fr and curl",
        packages=packages,
        sudo=True,
    )


async def probe_redhat_lsb_packages(entries: list[dict[str, Any]]) -> dict[str, str]:
    """Ask each RedHat host which lsb package name its repositories offer.

    One read-only ``dnf repoquery`` per host, fanned out by ``gather_action`` --
    which re-connects (each deploy closed its hosts) and closes them again when it
    finishes, so fresh ``Host`` objects are built here and none leaks. The probe
    runs *after* the EPEL install because its answer must reflect the repository
    that install added, and it is elevated: an unprivileged dnf can stall on a
    GPG-import prompt for a repository whose vendor key is not yet imported.

    An action's exit status is data, not an error to raise: a host whose probe
    fails or names neither candidate is left out of the returned table and so
    falls back to :data:`LSB_DEFAULT_PACKAGE`, which keeps the report in dnf's own
    output instead of quietly skipping the tool the examples read.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=LSB_PROBE_COMMAND, sudo=True)
    picked: dict[str, str] = {}
    for name, result in results.items():
        if result["exit_status"] != 0:
            continue
        package = pick_lsb_package(result["stdout"])
        if package is not None:
            picked[name] = package
    return picked


async def provision_redhat_tools(entries: list[dict[str, Any]]) -> None:
    """Enable EPEL, probe the lsb name, then install the tool packages.

    Three awaited steps: the probe needs the repository the first step installs,
    and the tool install needs the name the probe answered -- an action cannot run
    inside a deploy, since prepare must never send. The table is frozen before
    either ``run``, so each deploy's prepare and apply phases plan identically.
    Same error contract as the public helpers below.
    """
    await run(entries, install_epel_dnf)
    LSB_PACKAGE_BY_HOST.update(await probe_redhat_lsb_packages(entries))
    await run(entries, install_tools_dnf)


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


# The inventory families whose tools need one branch-free deploy: its package
# manager, the packages that own the commands the facts run and its escalator.
# RedHat is deliberately absent -- that family's tools are a three-step sequence
# (repository, probe, install), so it runs through
# :func:`provision_redhat_tools` instead of this one-deploy table.
TOOL_PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_tools_apt,
    "Alpine": install_tools_apk,
}

# Every family the tools step reports on, in report order: the two one-deploy
# families above plus RedHat, whose sequence lives in
# :func:`provision_redhat_tools`.
TOOL_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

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
    await before their own logic. The Ubuntu and Alpine deploys run through
    :data:`TOOL_PROVISIONERS`; the RedHat entries go to
    :func:`provision_redhat_tools`, which has to interleave an action between its
    two deploys. Returns nothing and prints nothing -- it is a pure helper; the
    caller (an example's ``main`` or this module's) owns the output. An
    unreachable host or a rejected escalation raises ``HostConnectionError`` /
    ``PrivilegeError``; a failed install raises ``CommandError`` naming the host
    and the package command. With no host of a family in the inventory that
    family's step is skipped.
    """
    await _provision(inventory, TOOL_PROVISIONERS)
    redhat = [entry for entry in inventory if entry.get("family") == "RedHat"]
    if redhat:
        await provision_redhat_tools(redhat)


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

    for label, families, step in (
        ("server tools", TOOL_FAMILIES, provision_server_tools),
        ("locale.gen seed", tuple(LOCALE_GEN_PROVISIONERS), provision_locale_gen),
        ("web server", tuple(WEB_PROVISIONERS), provision_web_server),
    ):
        for family in families:
            hosts = _hosts_of(inventory, family)
            if not hosts:
                continue
            print(
                f"\n== Provisioning {label} on the {family} hosts: "
                f"{', '.join(hosts)} =="
            )
        try:
            await step(inventory)
        except (CommandError, HostConnectionError, PrivilegeError) as exc:
            # The library reports every host-level failure as a typed error
            # whose message names the host and the failing command. Print that
            # message -- no traceback -- and exit non-zero.
            print(f"\nERROR: {exc}", file=sys.stderr)
            raise SystemExit(1) from exc

    print("== server tools, locale.gen and web server ready on every family ==")


if __name__ == "__main__":
    asyncio.run(main())
