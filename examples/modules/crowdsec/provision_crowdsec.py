# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision CrowdSec on the Ubuntu and RedHat hosts for the crowdsec examples.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/crowdsec/``: the
``crowdsec`` module drives the ``cscli`` client and deliberately drops the
baseline's ``requires_command`` gate, so a host without it answers
``CommandNotFoundError`` rather than an invented empty inventory, and no demo
host is handed over with the engine installed. Enterprise Linux ships no
``crowdsec`` package in its base repositories at all -- the AlmaLinux 10 demo
host reports ``Error: No matching Packages to list`` for it -- so every fact
read and every operation the examples send would fail before doing anything.
This module makes both example families runnable.

Provisioning is the reemote equivalent of three shell commands per family::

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

The last step rides its own deploy rather than the install one. Installing the
package normally starts the engine from its maintainer scripts, but every
example below needs more than a binary: the decision, bouncer, machine and
collection commands and five of the six facts talk to the Local API, and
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

The ``"Alpine"`` family is deliberately absent from :data:`PROVISIONERS`.
CrowdSec publishes no Alpine package and the distro carries one only in its
``testing`` repository, so the examples guard every request with
``is_ubuntu_or_redhat`` instead of installing a non-default repo: an Alpine
entry is never provisioned, never contacted and never sent a ``cscli`` command.

The module is importable (``from provision_crowdsec import provision_crowdsec``)
and also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/crowdsec/provision_crowdsec.py

The basename is deliberately ``provision_crowdsec.py`` rather than ``install.py``
or ``provision.py``: the flatpak and server example directories already own those
module names, and the offline example harness imports every example in one
process, where a reused basename would resolve ``from ... import`` against the
wrong directory's cached helper.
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
    dnf,
    op,
    run,
    systemd,
    validate_inventory,
)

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


# Each supported inventory family's provisioning deploy -- its package manager,
# its vendor repository spelling and its escalator, frozen into two requests
# each. A family with no entry here is left alone entirely.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_crowdsec_apt,
    "RedHat": install_crowdsec_dnf,
}


async def provision_crowdsec(inventory: list[dict[str, Any]]) -> None:
    """Install and start CrowdSec on every Ubuntu and RedHat inventory host.

    The shared prerequisite every crowdsec example awaits before its own gather
    or deploy. Per family listed in :data:`PROVISIONERS` the matching entries are
    grouped from the static ``family`` key and driven through two ``run`` calls --
    the repository-plus-package deploy, then :func:`start_crowdsec` -- so no host
    is contacted by a package manager it does not have and an Alpine entry is
    never connected. Each ``run`` owns the hosts it builds and closes them, which
    is also why the service step is a second deploy rather than a step inside the
    first: its facts have to be read after the install commands have run.

    Returns nothing and prints nothing -- it is a pure helper; the caller (an
    example's ``main`` or this module's) owns the output. An unreachable host or
    a rejected escalation raises ``HostConnectionError`` / ``PrivilegeError``; a
    failed repository write, install or ``systemctl`` step raises ``CommandError``
    naming the host and the command.
    """
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        await run(entries, deploy)
        await run(entries, start_crowdsec)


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

    provisioned = False
    for family in PROVISIONERS:
        hosts = [
            entry["host"] for entry in inventory if entry.get("family") == family
        ]
        if not hosts:
            continue
        provisioned = True
        print(f"== Provisioning CrowdSec on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to provision =="
        )
        return

    try:
        await provision_crowdsec(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== crowdsec ready (sudo cscli version runs on the host) ==")


if __name__ == "__main__":
    asyncio.run(main())
