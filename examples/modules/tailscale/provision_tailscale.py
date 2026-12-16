# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Tailscale on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``tailscale`` module drives the ``tailscale`` command line (and
reads ``tailscale status --json``) but never installs it, so on a host without
the binary an unprivileged fact command exits 127 (elevated ``sudo``/``doas``
exits 1 with a command-not-found diagnostic) and the gather or operation raises
``CommandNotFoundError``. The issue #112 sweep showed exactly that: none of the
demo hosts carries Tailscale.

The other example scripts in this directory assume Tailscale is already present
on their hosts and do not call this script to install it; they only import
utility functions such as :func:`inventory_parser` and :func:`privilege_kwargs`
from here. Run this script separately to provision
the hosts before the examples, or deprovision them afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions
Tailscale on the hosts of the three supported families -- Ubuntu, RedHat and
Alpine -- and brings the daemon up:

* Ubuntu and RedHat follow Tailscale's official Linux install procedure,
  ``curl -fsSL https://tailscale.com/install.sh | sh``, split across reemote's
  two halves the same way ``provision_uv.py`` stages Astral's installer. First
  :func:`download_tailscale_installer` yields a ``files.download`` request that
  stages the official script on the target at ``/tmp/reemote-tailscale-install.sh``:
  the target fetches it itself with ``curl`` or ``wget``, idempotently on the
  ``File`` fact, with no control-side fetch and no elevation. Then an elevated
  ``Shell`` action runs the staged script under ``sh`` only when the ``tailscale``
  and ``tailscaled`` commands are still missing, so a host with an existing
  install runs no installer, and a second provisioning run (when the staged
  script is already in place) plans the download as a no-op on the ``File`` fact
  too. Because elevated ``sudo`` executes its command directly, the guarded body
  is wrapped in an explicit ``sh -c``. Finally :func:`start_tailscaled` enables
  and starts the systemd ``tailscaled`` unit -- a second pass over the same
  hosts, because a deploy's facts are read before any of its commands run and
  the unit does not exist until the installer lands it.
* Alpine uses ``apk`` and OpenRC rather than systemd, so
  :func:`install_tailscale_apk` installs ``tailscale`` and
  ``tailscale-openrc`` with ``apk.packages`` (flagged ``doas=True``; stock
  Alpine ships no ``sudo``, only a passwordless ``doas``) and
  :func:`start_tailscale_openrc` enables and starts the package's OpenRC service
  ``tailscale``. ``apk.packages`` is idempotent on its installed-packages fact;
  unlike the reference ``apk update && apk add`` shell sequence, the helper does
  not issue the stateless ``apk.update`` operation, which would always report a
  change and break a second provisioning run's no-op. Alpine's package index is
  refreshed by apk as needed when the fact-gated install runs.

The daemon start is spelled per init system: ``systemd.service`` for the two
sudo families, ``openrc.service`` for Alpine, whose package installs the
``tailscale`` OpenRC script (the service name there is ``tailscale``, not
``tailscaled``). Apart from the unprivileged ``files.download`` staging
request, every Ubuntu and RedHat request escalates with ``sudo=True`` and every
Alpine request with ``doas=True``.

``--present False`` (``-p False``, also accepted as ``-p=False``) reverses that
installation, leaving unrelated host state alone: it stops and disables the
daemon (``systemd.service`` / ``openrc.service`` with ``running=False,
enabled=False``), removes the packages (``apt.packages(present=False,
purge=True)`` for ``tailscale`` and ``tailscale-archive-keyring`` on Ubuntu,
``dnf.packages(present=False)`` on RedHat, and ``apk.packages(present=False)``
for both Alpine packages), removes the
repository files the Ubuntu/RedHat install script wrote (``files.file`` with
``present=False`` for the apt ``.list`` and keyring and the dnf ``.repo``),
and runs one guarded elevated shell per family that removes the daemon's state
trees (``/var/lib/tailscale``, ``/var/run/tailscale``), the Alpine log file and
the staged installer script. Every package and file step is fact-gated, so a
converged host plans no change and a second provisioning or deprovisioning run
is idempotent.

Authentication is deliberately *not* provisioned: it needs a
``TAILSCALE_AUTH_KEY`` secret that has no place in an inventory-driven helper,
and the module already exposes it as its own example
(``tailscale_ensure_authenticated.py``). After provisioning, the four facts
read the logged-out node cleanly -- ``tailscale status --json`` answers while
the daemon runs, whatever the backend state.

The module is importable (``from provision_tailscale import provision_tailscale``)
and also a standalone program. Pass the inventory file with ``--inventory``
(``-i``) and the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/tailscale/provision_tailscale.py --inventory inventory.json --present True
    uv run python examples/modules/tailscale/provision_tailscale.py --inventory inventory.json --present False

The basename is deliberately ``provision_tailscale.py`` rather than
``provision.py`` or ``install.py``: the offline example harness imports every
example in one process, where a reused basename would resolve
``from ... import`` against the wrong directory's cached helper.
"""

import argparse
import asyncio
import json
import shlex
import sys
from collections.abc import Generator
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

# Families the tailscale examples cover. All three reemote families are
# supported; an inventory entry of any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The escalation tool per OS family: Ubuntu and RedHat ship passwordless sudo,
# while a stock Alpine image ships only passwordless doas and no sudo at all.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The two families that install Tailscale with the official install script and
# run the daemon under systemd; Alpine uses apk and OpenRC instead.
SYSTEMD_FAMILIES = ("Ubuntu", "RedHat")

# Tailscale's client package, the Ubuntu pair the official installer also puts
# on the host, and the Alpine pair adding the OpenRC service script.
# Module-level tuples so the request kwargs stay hashable and identical in the
# prepare and apply phases.
TAILSCALE_PACKAGES = ("tailscale",)
APT_TAILSCALE_PACKAGES = ("tailscale", "tailscale-archive-keyring")
ALPINE_TAILSCALE_PACKAGES = ("tailscale", "tailscale-openrc")

# Tailscale's official Linux install script and the unprivileged staging path
# the deploy writes it to. The target fetches it itself; the script runs via
# ``sh`` under the family's escalator, so it needs no executable bit.
TAILSCALE_INSTALL_URL = "https://tailscale.com/install.sh"
TAILSCALE_INSTALL_SCRIPT = "/tmp/reemote-tailscale-install.sh"

# The repository files Tailscale's official install script writes on the two
# sudo families; deprovisioning removes them again.
APT_SOURCES_PATH = "/etc/apt/sources.list.d/tailscale.list"
APT_KEYRING_PATH = "/usr/share/keyrings/tailscale-archive-keyring.gpg"
DNF_REPO_PATH = "/etc/yum.repos.d/tailscale.repo"

# The daemon unit: systemd names it ``tailscaled``, while the Alpine OpenRC
# script the package installs is named ``tailscale``.
SYSTEMD_UNIT = "tailscaled"
OPENRC_UNIT = "tailscale"

# Run the staged installer only when the client and daemon are still missing, so
# a second provisioning run is a no-op. Elevated sudo/doas execute their command
# directly, hence the explicit ``sh -c`` wrapper.
_INSTALL_SCRIPT_BODY = (
    "if command -v tailscale >/dev/null 2>&1 && "
    "command -v tailscaled >/dev/null 2>&1; then :; else "
    f'sh "{TAILSCALE_INSTALL_SCRIPT}"; fi'
)
TAILSCALE_INSTALL_COMMAND = f"sh -c {shlex.quote(_INSTALL_SCRIPT_BODY)}"

# The daemon's own trees, which no package owns: the state directory (node
# identity included) and the socket directory under ``/run``, plus the Alpine
# init script's log and the staged installer. Every removal is guarded or
# ``rm -f`` so a host that never ran the daemon stays a clean no-op.
_STATE_CLEANUP_BODY = (
    "if [ -d /var/lib/tailscale ]; then rm -rf /var/lib/tailscale; fi; "
    "if [ -d /var/run/tailscale ]; then rm -rf /var/run/tailscale; fi; "
    "rm -f /var/log/tailscaled.log; "
    f"rm -f {shlex.quote(TAILSCALE_INSTALL_SCRIPT)}"
)
STATE_CLEANUP_COMMAND = f"sh -c {shlex.quote(_STATE_CLEANUP_BODY)}"


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def _boolean(value: str) -> bool:
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise argparse.ArgumentTypeError(f"expected True or False, got: {value}")


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser shared by the Tailscale examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def download_tailscale_installer(host: Host) -> Generator[OperationRequest]:
    """Stage Tailscale's official installer with ``files.download``.

    The host fetches the script itself with ``curl`` or ``wget`` into
    ``/tmp/reemote-tailscale-install.sh``; no control-side fetch or scp transfer
    is involved, and the request is idempotent on the ``File`` fact (an existing
    script is left in place, reconciled for mode if needed). The request is
    unprivileged -- ``/tmp`` is writable by the connecting user -- so no
    elevation flag is set. A branch-free deploy yielding one request, so the
    sequence is identical in the prepare and apply phases.
    """
    yield op(
        files.download,
        name="Download Tailscale installer",
        src=TAILSCALE_INSTALL_URL,
        dest=TAILSCALE_INSTALL_SCRIPT,
        mode="0644",
    )


def install_tailscale_apk(host: Host) -> Generator[OperationRequest]:
    """Install Tailscale and its OpenRC script with ``apk.packages``.

    The Alpine half. ``apk.packages`` is idempotent on the
    ``ApkInstalledPackages`` fact: a host that already has both packages plans
    no change. Installing writes the root-owned apk database, so the request is
    flagged ``doas=True``: a stock Alpine image has no ``sudo``, and the driver
    runs the passwordless ``doas -n apk add`` its ``/etc/doas.conf`` allows.
    """
    yield op(
        apk.packages,
        name="Install tailscale",
        packages=ALPINE_TAILSCALE_PACKAGES,
        doas=True,
    )


def start_tailscaled(host: Host) -> Generator[OperationRequest]:
    """Enable and start the systemd ``tailscaled`` unit (Ubuntu, RedHat).

    The second pass of :func:`provision_tailscale` for those two families.
    ``systemd.service`` reads the unit state before it acts, so a host whose
    installer already brought the daemon up yields no command; the request only
    fills the gap where the unit is stopped or merely enabled. Managing a system
    unit needs root, hence ``sudo=True``.
    """
    yield op(
        systemd.service,
        name="Start the Tailscale daemon",
        service=SYSTEMD_UNIT,
        running=True,
        enabled=True,
        sudo=True,
    )


def start_tailscale_openrc(host: Host) -> Generator[OperationRequest]:
    """Enable and start the Alpine ``tailscale`` OpenRC service.

    The Alpine half of the same second pass. The package installs
    ``/etc/init.d/tailscale`` (an OpenRC script running ``tailscaled``), and the
    service name there is the script's own name. ``openrc.service`` compares the
    ``OpenrcServices`` and ``OpenrcEnabled`` words, so a daemon the package
    already left running is a no-op; either way the requests escalate with
    ``doas`` because stock Alpine ships no sudo.
    """
    yield op(
        openrc.service,
        name="Start the Tailscale daemon",
        service=OPENRC_UNIT,
        running=True,
        enabled=True,
        doas=True,
    )


def stop_tailscaled(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the systemd ``tailscaled`` unit (Ubuntu, RedHat).

    One branch-free request; ``systemd.service`` reads the unit facts first, so
    a host whose daemon is already down (or whose package is already gone)
    plans no change. Root owns the unit files, hence ``sudo=True``.
    """
    yield op(
        systemd.service,
        name="Stop the Tailscale daemon",
        service=SYSTEMD_UNIT,
        running=False,
        enabled=False,
        sudo=True,
    )


def stop_tailscale_openrc(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the Alpine ``tailscale`` OpenRC service.

    The Alpine half of the same step, spelled against the OpenRC words:
    ``rc-service tailscale stop`` only when ``OpenrcServices`` says started,
    ``rc-update del`` only when ``OpenrcEnabled`` says enabled. Elevated with
    ``doas`` because stock Alpine ships no ``sudo``.
    """
    yield op(
        openrc.service,
        name="Stop the Tailscale daemon",
        service=OPENRC_UNIT,
        running=False,
        enabled=False,
        doas=True,
    )


def remove_tailscale_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the tailscale debs with ``apt.packages``.

    ``present=False`` and ``purge=True`` so the package's config tree goes with
    the binary; idempotent on ``AptPackages``, so a host that never carried the
    debs sends nothing. The official Ubuntu installer also installs the
    ``tailscale-archive-keyring`` package, so both packages are removed. The
    dpkg database is root-owned, hence ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Remove tailscale",
        packages=APT_TAILSCALE_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_tailscale_apt_repo(host: Host) -> Generator[OperationRequest]:
    """Remove the apt source list and keyring written by the install script.

    Two branch-free ``files.file`` requests with ``present=False``, idempotent
    on the ``File`` fact, so a host with neither file plans no change. Both
    paths are root-owned, hence ``sudo=True``.
    """
    yield op(
        files.file,
        name="Remove the Tailscale apt source list",
        path=APT_SOURCES_PATH,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the Tailscale apt keyring",
        path=APT_KEYRING_PATH,
        present=False,
        sudo=True,
    )


def remove_tailscale_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the tailscale RPM with ``dnf.packages``.

    Idempotent on the installed-packages fact; the rpm database is root-owned,
    hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Remove tailscale",
        packages=TAILSCALE_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_tailscale_dnf_repo(host: Host) -> Generator[OperationRequest]:
    """Remove the dnf repository file written by the install script.

    Idempotent on the ``File`` fact, so a host with no such file plans no
    change. Root owns ``/etc/yum.repos.d``, hence ``sudo=True``.
    """
    yield op(
        files.file,
        name="Remove the Tailscale dnf repository",
        path=DNF_REPO_PATH,
        present=False,
        sudo=True,
    )


def remove_tailscale_apk(host: Host) -> Generator[OperationRequest]:
    """Remove the Alpine tailscale packages with ``apk.packages``.

    Removes both ``tailscale`` and ``tailscale-openrc``, idempotently on
    ``ApkInstalledPackages``; the request is flagged ``doas=True`` and the
    driver runs the passwordless ``doas -n apk del`` its doas config allows.
    """
    yield op(
        apk.packages,
        name="Remove tailscale",
        packages=ALPINE_TAILSCALE_PACKAGES,
        present=False,
        doas=True,
    )


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    One ``gather_action`` per supported family, because each family's escalator
    differs (``sudo`` on Ubuntu and RedHat, passwordless ``doas`` on Alpine).
    Fresh ``Host`` objects are built and closed here; an action's exit status is
    data, so a non-zero result is raised as a ``CommandError`` naming the host
    and the command.
    """
    for family in SUPPORTED_FAMILIES:
        family_entries = [
            entry for entry in entries if entry.get("family") == family
        ]
        if not family_entries:
            continue
        hosts = [Host.from_inventory(entry) for entry in family_entries]
        try:
            results = await gather_action(
                hosts,
                Shell,
                command=command,
                **privilege_kwargs(family),
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name, command, result["exit_status"], result["stderr"]
                )


async def provision_tailscale(inventory: list[dict[str, Any]]) -> None:
    """Install Tailscale and start the daemon on every supported host.

    The shared prerequisite for the tailscale examples, returning nothing and
    printing nothing -- it is a pure helper; the caller owns the output. Ubuntu
    and RedHat stage the official install script with
    :func:`download_tailscale_installer`, execute it with an elevated ``Shell``
    where the client is missing, and start systemd's ``tailscaled`` with
    :func:`start_tailscaled`. Alpine installs the two apk packages with
    :func:`install_tailscale_apk` and starts the OpenRC service with
    :func:`start_tailscale_openrc`. A family with no entry in the inventory is
    skipped, and an unknown family is left alone entirely.

    An unreachable host raises ``HostConnectionError``; a rejected escalation
    raises ``PrivilegeError``; a failed download, installer run, package
    transaction or service command raises ``CommandError`` naming the host and
    the command.
    """
    entries = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    systemd_entries = [
        entry for entry in entries if entry.get("family") in SYSTEMD_FAMILIES
    ]
    alpine_entries = [
        entry for entry in entries if entry.get("family") == "Alpine"
    ]
    if systemd_entries:
        await run(systemd_entries, download_tailscale_installer)
        await _run_shell(systemd_entries, TAILSCALE_INSTALL_COMMAND)
        await run(systemd_entries, start_tailscaled)
    if alpine_entries:
        await run(alpine_entries, install_tailscale_apk)
        await run(alpine_entries, start_tailscale_openrc)


async def deprovision_tailscale(inventory: list[dict[str, Any]]) -> None:
    """Stop the daemon, then remove package, repository and state per family.

    The mirror of :func:`provision_tailscale`, returning nothing and printing
    nothing. The inventory is grouped by the static ``family`` key, each family
    rides its own teardown deploys in order (service down, package out,
    repository out), and one guarded elevated shell removes the daemon's state
    trees and staged installer with the family's own escalator. A family with
    no entry in the inventory is skipped and an unknown family is left alone
    entirely. Same error contract as the provisioner: ``HostConnectionError`` /
    ``PrivilegeError`` for unreachable hosts and rejected escalations,
    ``CommandError`` naming the host and command for a failing transaction or
    shell.
    """
    groups = {
        family: [entry for entry in inventory if entry.get("family") == family]
        for family in SUPPORTED_FAMILIES
    }
    ubuntu, redhat, alpine = groups["Ubuntu"], groups["RedHat"], groups["Alpine"]

    if ubuntu:
        await run(ubuntu, stop_tailscaled)
        await run(ubuntu, remove_tailscale_apt)
        await run(ubuntu, remove_tailscale_apt_repo)
    if redhat:
        await run(redhat, stop_tailscaled)
        await run(redhat, remove_tailscale_dnf)
        await run(redhat, remove_tailscale_dnf_repo)
    if alpine:
        await run(alpine, stop_tailscale_openrc)
        await run(alpine, remove_tailscale_apk)

    entries = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if entries:
        await _run_shell(entries, STATE_CLEANUP_COMMAND)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether tailscale should be present (True) or absent (False)",
    )
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    action = "provision" if args.present else "deprovision"
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} tailscale on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_tailscale(inventory)
        else:
            await deprovision_tailscale(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print(
            "== tailscale ready (tailscale status --json runs against a live daemon) =="
        )
    else:
        print("== tailscale removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
