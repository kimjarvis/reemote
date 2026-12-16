# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision pam-u2f on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is Yubico's ``pam-u2f`` project: the PAM module (``pam_u2f.so``) and
the registration utility ``pamu2fcfg``. That pair is the shared prerequisite for
every other script in this directory -- the reemote ``pam_u2f`` module manages
configuration, mappings and service rules but deliberately does not enroll an
authenticator. The other example scripts assume both pieces are already present
on their hosts and do not call this script to install them; they only import
utilities such as :func:`inventory_parser`, :func:`privilege_kwargs`,
:func:`epel_release_installed` and :data:`SUPPORTED_FAMILIES` from here. Run
this script separately to provision the hosts before the examples, or
deprovision them afterwards.

The recommended installation method per supported family is:

* **Ubuntu** -- install the PAM module and registration tool from Ubuntu's
  repositories::

      sudo apt update
      sudo apt install libpam-u2f pamu2fcfg

  Optionally add Yubico's PPA first to get newer releases::

      sudo apt install software-properties-common
      sudo add-apt-repository ppa:yubico/stable
      sudo apt update
      sudo apt install libpam-u2f pamu2fcfg

  Verify with ``pamu2fcfg --version`` (it prints a version number rather than
  ``command not found``). This helper installs from the default repositories;
  it does not add the PPA.

* **RedHat** -- on RHEL 9 or 10 the packages come from **EPEL** (Extra Packages
  for Enterprise Linux). Enable the repository for the host's major version
  (replace ``<MAJOR>`` with ``9`` or ``10``), then install::

      sudo dnf install \\
          https://dl.fedoraproject.org/pub/epel/epel-release-latest-<MAJOR>.noarch.rpm
      sudo dnf makecache
      sudo dnf install pam-u2f pamu2fcfg

  Verify with ``rpm -q pam-u2f pamu2fcfg`` (both packages listed as installed).
  ``dnf install epel-release`` as used by this helper resolves the matching
  EPEL release package from the distribution repositories; on AlmaLinux 10
  altarch that package is named ``epel-release-almalinux-altarch``. Note that
  the library's ``install_pam_u2f`` dnf branch installs ``epel-release`` and
  ``pam-u2f`` only; this helper installs both ``pam-u2f`` and ``pamu2fcfg`` so
  that the examples and the operator's manual enrollment both work.

Registration with ``pamu2fcfg`` is manual: run it on a machine with the
authenticator attached, touch the key when prompted, and store the result in
``~/.config/Yubico/u2f_keys`` (or in a shared path such as
``/etc/u2f_mappings`` when the home directory is encrypted at login and is not
available before authentication). Never pass private keys to
``sync_u2f_mappings``; the mapping file holds public authentication material
only.

Keep an independent root shell or console session open when changing
authentication, and test the new rule in a second session: a bad PAM stack can
lock out ``sudo`` or login. Remote SSH does not automatically forward a local
authenticator, so pam-u2f still evaluates on the target. On RHEL systems using
``authselect`` for shared profiles such as ``system-auth``, direct edits can be
overwritten when ``authselect`` runs, so test carefully. The examples append a
rule carrying ``nouserok`` so a host without enrolled keys is not locked out.

The ``"Alpine"`` family is deliberately absent from :data:`SUPPORTED_FAMILIES`
and :data:`PROVISIONERS`: this provisioner and the module examples support only
``Ubuntu`` and ``RedHat``. The library's ``install_pam_u2f`` operation still
retains its ``apk`` branch. An Alpine entry is never provisioned, never
contacted and never sent a package command, and the operation examples guard
their requests with ``is_supported`` or include it in ``when=can_protect``.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions
pam-u2f on every host of the supported families, idempotently. On Ubuntu it
installs ``libpam-u2f`` and ``pamu2fcfg`` through ``apt.packages``, refreshing
the package index only when the preflight ``AptPackages`` read found the module
absent. On RedHat it installs ``epel-release`` through ``dnf.packages``, drops
a marker file only when the preflight ``DnfPackages`` read found no installed
package whose name starts with ``epel-release`` (AlmaLinux 10 altarch
preinstalls ``epel-release-almalinux-altarch``), then installs ``pam-u2f`` and
``pamu2fcfg``; a host that already carried EPEL keeps it at deprovision time.
``--present False`` (``-p False``, also accepted as ``-p=False``) removes the
packages through the same managers and removes EPEL only when the marker file
preflight finds the record this helper wrote.
Each removal request is fact-gated, so a host that never provisioned plans no
change. This script is responsible only for installing and uninstalling
supporting software, not for undoing changes made by the example scripts; each
example undoes its own runtime changes.

The module is both importable (``from provision_pam_u2f import
provision_pam_u2f``) and a standalone program. Pass the inventory file with
``--inventory`` (``-i``) and the desired state with ``--present`` (``-p``), for
example::

    uv run python examples/modules/pam_u2f/provision_pam_u2f.py --inventory inventory.json --present True
    uv run python examples/modules/pam_u2f/provision_pam_u2f.py --inventory inventory.json --present False

The basename is deliberately ``provision_pam_u2f.py`` rather than ``install.py``
or ``provision.py``: other example directories already own those module names,
and the offline example harness imports every example in one process, where a
reused basename would resolve ``from ... import`` against the wrong directory's
cached helper.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Callable, Generator, Iterable
from pathlib import Path
from typing import Any

from reemote import (
    AptPackages,
    CommandError,
    DnfPackages,
    File,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    apt,
    dnf,
    files,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# Families the pam_u2f examples cover; an inventory entry of any other family
# is left alone entirely. See the module docstring for why Alpine is excluded.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

# The escalation tool per OS family: both supported families ship passwordless
# sudo. The map still names each tool explicitly for the shared helper pattern.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo"}

# The PAM module and registration utility packages, named per vendor's
# repositories. Module-level tuples so the request kwargs stay hashable and
# identical in the prepare and apply phases.
UBUNTU_PACKAGES = ("libpam-u2f", "pamu2fcfg")
REDHAT_PACKAGES = ("pam-u2f", "pamu2fcfg")

# On RedHat the packages live in EPEL, enabled via the epel-release package.
EPEL_PACKAGES = ("epel-release",)

# Marker dropped when this helper installed EPEL itself, so deprovisioning can
# remove EPEL again while preserving an EPEL that pre-dated provisioning.
EPEL_STATE_PATH = "/var/lib/reemote-pam-u2f-epel"
EPEL_STATE_CONTENT = "epel-release was installed by provision_pam_u2f\n"

# Per-host preflight maps filled by :func:`provision_pam_u2f` and
# :func:`deprovision_pam_u2f`; the deploys read only these static snapshots so
# their prepare and apply phases agree. Offline they are empty.
PAM_U2F_WAS_INSTALLED: dict[str, bool] = {}
EPEL_WAS_MISSING: dict[str, bool] = {}
EPEL_MARKER_PRESENT: dict[str, bool] = {}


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
    """Build the parser shared by the pam_u2f examples for their inventory path."""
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


def epel_release_installed(package_names: Iterable[str]) -> bool:
    """Whether an installed package name identifies an EPEL release package.

    Standard RedHat hosts install ``epel-release``, while AlmaLinux 10 altarch
    preinstalls ``epel-release-almalinux-altarch`` (which provides the bare
    ``epel-release`` capability). Match the release-package prefix rather than
    the exact name so both forms count as EPEL.
    """
    return any(name.startswith("epel-release") for name in package_names)


def install_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Install the Ubuntu packages, refreshing the index only when absent.

    The single ``apt.packages`` request passes ``update=True`` only when the
    ``AptPackages`` preflight found the pair absent, so a converged host plans
    no change. It writes the root-owned dpkg database, hence ``sudo=True``.
    """
    refresh_index = not PAM_U2F_WAS_INSTALLED.get(host.name, False)
    yield op(
        apt.packages,
        name="Install pam-u2f packages",
        packages=UBUNTU_PACKAGES,
        update=refresh_index,
        sudo=True,
    )


def install_redhat(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL, record it if added, then install the RedHat packages.

    ``dnf.packages`` is idempotent on the installed-packages fact. The marker
    is yielded only when the ``DnfPackages`` preflight found no installed
    package whose name starts with ``epel-release``, so deprovisioning knows
    whether this helper added EPEL itself.
    ``files.install`` writes the marker under ``/var/lib``, hence ``sudo=True``
    on every request.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
    )
    if EPEL_WAS_MISSING.get(host.name, False):
        yield op(
            files.install,
            name="Record the provisioning-installed EPEL repository",
            content=EPEL_STATE_CONTENT,
            dest=EPEL_STATE_PATH,
            mode="0644",
            sudo=True,
        )
    yield op(
        dnf.packages,
        name="Install pam-u2f packages",
        packages=REDHAT_PACKAGES,
        sudo=True,
    )


def remove_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Remove the Ubuntu packages through ``apt.packages`` (fact-gated)."""
    yield op(
        apt.packages,
        name="Remove pam-u2f packages",
        packages=UBUNTU_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_redhat(host: Host) -> Generator[OperationRequest]:
    """Remove the RedHat packages and any EPEL this helper installed.

    The ``epel-release`` removal and marker cleanup are yielded only when the
    marker preflight found the record this helper wrote at provision time, so
    an EPEL that pre-dated provisioning is never removed.
    """
    yield op(
        dnf.packages,
        name="Remove pam-u2f packages",
        packages=REDHAT_PACKAGES,
        present=False,
        sudo=True,
    )
    if EPEL_MARKER_PRESENT.get(host.name, False):
        yield op(
            dnf.packages,
            name="Remove the provisioning-installed EPEL repository",
            packages=EPEL_PACKAGES,
            present=False,
            sudo=True,
        )
        yield op(
            files.file,
            name="Remove the EPEL provisioning marker",
            path=EPEL_STATE_PATH,
            present=False,
            sudo=True,
        )


# Each supported inventory family's provisioning and removal deploy. A family
# with no entry here is left alone entirely.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_ubuntu,
    "RedHat": install_redhat,
}

DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_ubuntu,
    "RedHat": remove_redhat,
}


async def provision_pam_u2f(inventory: list[dict[str, Any]]) -> None:
    """Install pam-u2f and pamu2fcfg on every supported inventory host.

    Package-fact preflights record which Ubuntu hosts lack the package pair
    (gating ``update=True`` so converged hosts plan no change) and which RedHat
    hosts have no installed package whose name starts with ``epel-release``
    (so teardown knows whether provisioning installed EPEL itself). Each
    preflight gather closes its own hosts in a
    ``finally``; then each family's deploy runs from :data:`PROVISIONERS`, so no
    host is contacted by a package manager it does not have and an unsupported
    entry is never connected. Returns nothing and prints nothing -- it is a pure
    helper; the caller owns the output.

    An unreachable host or a rejected escalation raises ``HostConnectionError``
    / ``PrivilegeError``; a failing package transaction or marker write raises
    ``CommandError`` naming the host and the command.
    """
    ubuntu_entries = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if ubuntu_entries:
        hosts = [Host.from_inventory(entry) for entry in ubuntu_entries]
        try:
            packages = await gather_fact(hosts, AptPackages)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for entry in ubuntu_entries:
            installed = {
                package["name"] for package in packages.get(entry["host"], [])
            }
            PAM_U2F_WAS_INSTALLED[entry["host"]] = all(
                package in installed for package in UBUNTU_PACKAGES
            )

    redhat_entries = [
        entry for entry in inventory if entry.get("family") == "RedHat"
    ]
    if redhat_entries:
        hosts = [Host.from_inventory(entry) for entry in redhat_entries]
        try:
            packages = await gather_fact(hosts, DnfPackages)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for entry in redhat_entries:
            installed = {
                package["name"] for package in packages.get(entry["host"], [])
            }
            PAM_U2F_WAS_INSTALLED[entry["host"]] = all(
                package in installed for package in REDHAT_PACKAGES
            )
            EPEL_WAS_MISSING[entry["host"]] = not epel_release_installed(
                installed
            )

    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def deprovision_pam_u2f(inventory: list[dict[str, Any]]) -> None:
    """Remove pam-u2f and pamu2fcfg on every supported inventory host.

    The mirror of :func:`provision_pam_u2f`: unsupported families are left alone
    entirely, and each supported family runs its ordered deploy from
    :data:`DEPROVISIONERS`. A marker-file preflight on RedHat tells its deploy
    whether this helper installed EPEL, so pre-existing EPEL is preserved. Every
    request is fact-gated, so a host that never provisioned (or a second run)
    plans no change. Same error contract: ``HostConnectionError`` /
    ``PrivilegeError`` for transport and escalation failures, ``CommandError``
    naming the host for a failing package transaction or marker removal.
    """
    redhat_entries = [
        entry for entry in inventory if entry.get("family") == "RedHat"
    ]
    if redhat_entries:
        hosts = [Host.from_inventory(entry) for entry in redhat_entries]
        try:
            markers = await gather_fact(hosts, File, EPEL_STATE_PATH)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for entry in redhat_entries:
            EPEL_MARKER_PRESENT[entry["host"]] = isinstance(
                markers.get(entry["host"]), dict
            )

    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether pam-u2f should be present (True) or absent (False)",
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
            "\n== No host in the 'Ubuntu' or 'RedHat' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} pam-u2f on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_pam_u2f(inventory)
        else:
            await deprovision_pam_u2f(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== pam-u2f ready (pamu2fcfg --version runs on the host) ==")
    else:
        print("== pam-u2f removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
