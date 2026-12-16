# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision CrowdSec on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``crowdsec`` module drives ``cscli`` and the Local API and
deliberately does not install the engine. The module drops the baseline's
``requires_command`` gate, so a bare host raises ``CommandNotFoundError`` (or
fails to reach the Local API) rather than answering an invented empty
inventory. No demo host is handed over with CrowdSec installed: Ubuntu's
archive carries an older package and Enterprise Linux ships none in its base
repositories at all -- the AlmaLinux 10 demo host reports ``Error: No matching
Packages to list`` for it.

The other example scripts in this directory assume CrowdSec is already present
on their hosts and do not call this script to install it; they only import
utility functions such as :func:`inventory_parser`, :func:`privilege_kwargs` and
:data:`SUPPORTED_FAMILIES` from here. Run this script separately to provision
the hosts before the examples, or deprovision them afterwards.

Provisioning is the reemote equivalent of the vendor's install commands per
family::

    # Ubuntu
    curl -fsSL https://packagecloud.io/crowdsec/crowdsec/gpgkey   # fetched control-side
    ... > /etc/apt/keyrings/crowdsec-crowdsec.asc                # installed by apt.sources_file
    printf 'Types: deb\\n...' > /etc/apt/sources.list.d/crowdsec-crowdsec.sources
    sudo apt-get update && sudo apt-get install -y crowdsec

    # RedHat
    printf '[crowdsec_crowdsec]\\n...' > /etc/yum.repos.d/crowdsec_crowdsec.repo
    sudo dnf -y install crowdsec

    sudo systemctl enable --now crowdsec                          # both families

The two repository steps are the same vendor repository (CrowdSec publishes one
set of packages for every distribution through packagecloud) spelled in each
manager's own grammar. ``apt.sources_file`` writes the deb822 file and, because
its ``signed_by`` is an ``https`` URL, fetches the ASCII-armored key on the
controller and installs it as the repo-named keyring the file references -- the
vendor's own ``[signed-by=...]`` instruction. ``dnf.repo`` *constructs* the
``.repo`` file from its arguments and leaves the keys to dnf: every
whitespace-separated ``gpgkey=`` URL is imported during the transaction that
first needs it, which is why the RPM half needs no separate key operation. It
needs three of them. packagecloud signs the repository *metadata* with the
``/gpgkey`` key, and the RPMs with its own package-signing keys, so the
``gpgkey=`` line carries the metadata URL plus the two per-package ones exactly
as packagecloud's generated repo file writes it -- pointing dnf at the metadata
key alone imports a keyring that cannot verify the package signature, and the
install aborts with ``Public key for crowdsec-...rpm is not installed`` followed
by ``Error: GPG check FAILED``. The baseurl is packagecloud's
``rpm_any`` tree rather than the ``el/$releasever`` one an older vendor script
generates: CrowdSec publishes no EL10 directory, so the ``$releasever`` spelling
resolves to nothing on Enterprise Linux 10 while ``rpm_any`` carries the current
RPM there.

Both ``*.packages`` requests are idempotent on their manager's installed-packages
fact, so a host that already has the engine plans no change and sends nothing,
and both are elevated because the transaction writes a root-owned package
database.

The last provisioning step rides its own deploy rather than the install one.
Installing the package normally starts the engine from its maintainer scripts,
but every example below needs more than a binary: the decision, bouncer, machine
and collection commands and five of the six facts talk to the Local API, and
``crowdsec.acquis_config`` finishes with ``systemctl reload crowdsec``. So
:func:`start_crowdsec` asks for ``enabled=True, running=True`` through
``systemd.service``, which is itself idempotent on the unit facts -- a host
whose package already brought the service up plans no change. It runs as a
second pass over the same family group because a deploy's facts are gathered
before any of its commands run: planning the unit in the install deploy would
read a service the package has not created yet. Starting it is also the step an
already-occupied port can stop: the Local API binds ``127.0.0.1:8080``, which is
where the ``caddy`` article example leaves its demonstration backend running on
the shared Ubuntu host, so that example has to be taken down before CrowdSec can
come up there.

A stale redirect on that port fails more confusingly than an occupied one, and is
what issue #121's crowdsec cluster actually recorded. A ``nat``-table rule
sending ``tcp dport 8080`` to ``:80`` -- the ``firewall`` role example's
``forwarded_tcp_ports`` forward, which its undo pass leaves loaded in the kernel
-- lets the Local API bind ``127.0.0.1:8080`` and list it in ``ss`` as though
nothing were wrong, while the ``OUTPUT``-chain copy of the same rule carries the
engine's own login to the URL in ``/etc/crowdsec/local_api_credentials.yaml`` to
the redirect's target. CrowdSec then exits with ``while initializing LAPIClient:
authenticate watcher ... connect: connection refused``, its postinst fails
alongside it and dpkg keeps the package ``iF``, which is enough to fail every
example in the directory. ``sudo nft -a list table ip nat`` shows the rule and
its handle; deleting it hands the port back, the unit starts, and
``sudo dpkg --configure crowdsec`` completes.

The ``"Alpine"`` family is deliberately absent from :data:`SUPPORTED_FAMILIES`
and :data:`PROVISIONERS`. CrowdSec publishes packages for deb and rpm systems
through packagecloud and documents no Alpine repository; the Alpine 3.22 and
3.25 demo branches carry no ``crowdsec`` or ``crowdsec-openrc`` package in their
``main``/``community`` repositories (only the standalone
``cs-firewall-bouncer``), and their stable ``testing`` repository URL does not
exist. CrowdSec exists in Alpine ``edge/testing`` only, and that build requires
newer ``abseil``/``re2`` sonames that Alpine 3.22 cannot resolve while mixing
edge repositories into a stable branch is unsupported. Installing a non-default
edge repository is therefore not something this helper does: an Alpine entry is
never provisioned, never contacted and never sent a ``cscli`` command, and every
example guards its requests with ``is_supported``.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions
CrowdSec on every host of the supported families, idempotently.
``--present False`` (``-p False``, also accepted as ``-p=False``) reverses the
same steps in the order the dependencies force: stop and disable the
``crowdsec`` unit through ``systemd.service``, purge the Ubuntu deb through
``apt.packages`` and remove its deb822 sources file and ``signed_by`` keyring,
or remove the Enterprise Linux RPM through ``dnf.packages`` and delete the
``.repo`` file with ``dnf.repo(present=False)``. Each removal request is
fact-gated, so a host that never provisioned plans no change. This script is
responsible only for installing and uninstalling supporting software, not for
undoing changes made by the example scripts; each example undoes its own
runtime changes.

The module is both importable (``from provision_crowdsec import
provision_crowdsec``) and a standalone program. Pass the inventory file with
``--inventory`` (``-i``) and the desired state with ``--present`` (``-p``), for
example::

    uv run python examples/modules/crowdsec/provision_crowdsec.py --inventory inventory.json --present True
    uv run python examples/modules/crowdsec/provision_crowdsec.py --inventory inventory.json --present False

Use ``--present False`` to deprovision. The basename is deliberately
``provision_crowdsec.py`` rather than ``install.py`` or ``provision.py``: other
example directories already own those module names, and the offline example
harness imports every example in one process, where a reused basename would
resolve ``from ... import`` against the wrong directory's cached helper.
"""

import argparse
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
    dnf,
    files,
    op,
    run,
    systemd,
    validate_inventory,
)

# Families the crowdsec examples cover; an inventory entry of any other family
# is left alone entirely. See the module docstring for why Alpine is excluded.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

# The escalation tool per OS family: both supported families ship passwordless
# sudo. The map still names each tool explicitly for the shared helper pattern.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo"}

# The Security Engine package, named identically in both vendors' repositories;
# a module-level tuple so the request kwargs stay hashable and identical in the
# prepare and apply phases.
CROWDSEC_PACKAGES = ("crowdsec",)

# The vendor's repository-signing key, served ASCII-armored -- the form
# ``apt.sources_file``'s URL ``signed_by`` installs verbatim, and the key
# packagecloud signs the repository metadata of both formats with.
REPO_KEY_URL = "https://packagecloud.io/crowdsec/crowdsec/gpgkey"

# packagecloud's *package*-signing keys, named per repository and served only at
# their own URLs. apt never needs them (it verifies the Release file, not each
# .deb), but dnf does: an RPM whose signing key is absent from the keyring fails
# the transaction with ``Error: GPG check FAILED``.
PACKAGE_KEY_URLS = (
    "https://packagecloud.io/crowdsec/crowdsec/gpgkey/crowdsec-crowdsec-C822EDD6B39954A1.pub.gpg",
    "https://packagecloud.io/crowdsec/crowdsec/gpgkey/crowdsec-crowdsec-FED78314A2468CCF.pub.gpg",
)

# The deb822 repository's identity: one ``.sources`` file (and, from the URL
# ``signed_by``, one matching ``/etc/apt/keyrings/<filename>.asc`` keyring) that
# the example suite owns and can remove again. ``any`` is packagecloud's
# distribution-agnostic suite/component pair -- CrowdSec builds one deb set for
# every release rather than one per Ubuntu codename.
APT_REPO_FILENAME = "crowdsec-crowdsec"
APT_REPO_URI = "https://packagecloud.io/crowdsec/crowdsec/any"
APT_REPO_SUITE = "any"
APT_REPO_COMPONENTS = ("main",)

# Where apt.sources_file's relative ``signed_by`` name landed: a bare keyring
# name resolves under /etc/apt/keyrings (see the operation's dest handling),
# so the URL key became <filename>.asc there. Not sources-file payload, so the
# teardown removes it as its own files.file request.
APT_KEYRING_PATH = f"/etc/apt/keyrings/{APT_REPO_FILENAME}.asc"

# The same repository in dnf's grammar. ``rpm_any`` is the distribution-agnostic
# tree; ``$basearch`` is expanded by dnf itself, so the value stays one constant
# string across architectures. ``dnf.repo`` writes its ``gpgkey`` as one line and
# validates every whitespace-separated token, so the metadata key and the two
# package-signing keys travel together in the single string dnf splits again.
DNF_REPO_ID = "crowdsec_crowdsec"
DNF_REPO_BASEURL = "https://packagecloud.io/crowdsec/crowdsec/rpm_any/rpm_any/$basearch"
DNF_REPO_GPGKEY = " ".join((REPO_KEY_URL, *PACKAGE_KEY_URLS))

# The unit the package installs. Both the Local API and the log processor run in
# one ``crowdsec`` process, so this is the only service the examples need.
SERVICE_NAME = "crowdsec"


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
    """Build the parser shared by the crowdsec examples for their inventory path."""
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


def install_crowdsec_apt(host: Host) -> Generator[OperationRequest]:
    """Add the CrowdSec deb repository and install the engine with ``apt``.

    A branch-free deploy yielding two requests, so the sequence is identical in
    the prepare and apply phases. ``apt.sources_file`` writes the deb822 file and
    the keyring its URL ``signed_by`` implies, both only when the content differs
    from what the host carries, and ``update_cache=True`` refreshes the index
    after a real change so the next request can resolve the package.
    ``apt.packages`` is then idempotent on ``AptPackages``: a host that already
    has the deb plans no change. Installing writes the root-owned dpkg database
    and the keyring under ``/etc/apt``, hence ``sudo=True`` on both.
    """
    yield op(
        apt.sources_file,
        name="Add the CrowdSec repository",
        filename=APT_REPO_FILENAME,
        types="deb",
        uris=APT_REPO_URI,
        suites=APT_REPO_SUITE,
        components=APT_REPO_COMPONENTS,
        signed_by=REPO_KEY_URL,
        update_cache=True,
        sudo=True,
    )
    yield op(
        apt.packages,
        name="Install crowdsec",
        packages=CROWDSEC_PACKAGES,
        sudo=True,
    )


def install_crowdsec_dnf(host: Host) -> Generator[OperationRequest]:
    """Add the CrowdSec RPM repository and install the engine with ``dnf``.

    The RedHat half of the same step. ``dnf.repo`` constructs
    ``/etc/yum.repos.d/crowdsec_crowdsec.repo`` and rewrites it only when the
    text differs from ``DnfRepoFile``; every ``gpgkey`` URL is imported by dnf
    during the transaction rather than in an operation of its own, so the line
    names the metadata key and both package-signing keys -- the set
    packagecloud's own generated repo file emits, and the only one that lets the
    RPM signature verify. ``repo_gpgcheck`` checks that same metadata signature,
    which is why the vendor ships it on. ``dnf.packages`` is idempotent on the
    installed-packages fact, and both requests carry ``sudo=True`` because the
    repository directory and the rpm database are root-owned.
    """
    yield op(
        dnf.repo,
        name="Add the CrowdSec repository",
        src=DNF_REPO_ID,
        baseurl=DNF_REPO_BASEURL,
        description="CrowdSec repository",
        gpgkey=DNF_REPO_GPGKEY,
        repo_gpgcheck=True,
        sudo=True,
    )
    yield op(
        dnf.packages,
        name="Install crowdsec",
        packages=CROWDSEC_PACKAGES,
        sudo=True,
    )


def start_crowdsec(host: Host) -> Generator[OperationRequest]:
    """Enable and start the ``crowdsec`` unit the examples all depend on.

    The second pass of :func:`provision_crowdsec`, sent to the same family group
    after the package deploy has completed. ``systemd.service`` reads the unit
    state before it acts, so a host whose package brought the service up yields
    no command at all; the request only fills the gap where the maintainer
    scripts left the unit disabled or stopped. Managing a system unit needs
    root, hence ``sudo=True`` on both families.
    """
    yield op(
        systemd.service,
        name="Start the CrowdSec service",
        service=SERVICE_NAME,
        running=True,
        enabled=True,
        sudo=True,
    )


def stop_crowdsec(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the unit the bring-up enabled (fact-gated)."""
    yield op(
        systemd.service,
        name="Stop and disable CrowdSec",
        service=SERVICE_NAME,
        running=False,
        enabled=False,
        sudo=True,
    )


def remove_crowdsec_apt(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: purge the deb, then drop the repo file and its keyring.

    Three ordered requests in one deploy: package removal first (the unit is
    already down from the previous barrier), then the deb822 sources file via
    ``apt.sources_file`` with ``present=False`` -- idempotent on the same
    content fact the writer rode -- then the keyring ``signed_by`` installed.
    All elevated; each is a no-op on a host that never provisioned.
    """
    yield op(
        apt.packages,
        name="Remove crowdsec",
        packages=CROWDSEC_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )
    yield op(
        apt.sources_file,
        name="Remove the CrowdSec repository",
        filename=APT_REPO_FILENAME,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the CrowdSec keyring",
        path=APT_KEYRING_PATH,
        present=False,
        sudo=True,
    )


def remove_crowdsec_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: remove the RPM, then the repo file ``dnf.repo`` wrote."""
    yield op(
        dnf.packages,
        name="Remove crowdsec",
        packages=CROWDSEC_PACKAGES,
        present=False,
        sudo=True,
    )
    yield op(
        dnf.repo,
        name="Remove the CrowdSec repository",
        src=DNF_REPO_ID,
        present=False,
        sudo=True,
    )


# Each supported inventory family's provisioning and removal deploy. A family
# with no entry here is left alone entirely.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_crowdsec_apt,
    "RedHat": install_crowdsec_dnf,
}

DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_crowdsec_apt,
    "RedHat": remove_crowdsec_dnf,
}


async def provision_crowdsec(inventory: list[dict[str, Any]]) -> None:
    """Install and start CrowdSec on every supported inventory host.

    Per family listed in :data:`PROVISIONERS` the matching entries are grouped
    from the static ``family`` key and driven through two ``run`` calls -- the
    repository-plus-package deploy, then :func:`start_crowdsec` -- so no host is
    contacted by a package manager it does not have and an unsupported entry is
    never connected. Each ``run`` owns the hosts it builds and closes them, which
    is also why the service step is a second deploy rather than a step inside
    the first: its facts have to be read after the install commands have run.

    Returns nothing and prints nothing -- it is a pure helper; the caller (an
    example's ``main`` or this module's) owns the output. An unreachable host or
    a rejected escalation raises ``HostConnectionError`` / ``PrivilegeError``; a
    failed repository write, install or ``systemctl`` step raises
    ``CommandError`` naming the host and the command.
    """
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        await run(entries, deploy)
        await run(entries, start_crowdsec)


async def deprovision_crowdsec(inventory: list[dict[str, Any]]) -> None:
    """Tear CrowdSec down on every supported inventory host.

    The mirror of :func:`provision_crowdsec`: take the unit down first (its facts
    describe the installed unit, so it runs as its own pass), then each
    family's package-and-repository deploy; unsupported families are never
    contacted. Same error contract: ``HostConnectionError`` /
    ``PrivilegeError`` for transport and escalation failures, ``CommandError``
    naming the host for a failing transaction or file write.
    """
    supported = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not supported:
        return

    await run(supported, stop_crowdsec)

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
        help="whether crowdsec should be present (True) or absent (False)",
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} crowdsec on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_crowdsec(inventory)
        else:
            await deprovision_crowdsec(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== crowdsec ready (cscli version runs on the host) ==")
    else:
        print("== crowdsec removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
