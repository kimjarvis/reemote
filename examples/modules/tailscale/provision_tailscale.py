# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision Tailscale on the demo hosts before the tailscale examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/tailscale/``: the
reemote ``tailscale`` namespace drives the ``tailscale`` command line (and
reads ``tailscale status --json``), but never installs it, so on a host
without the binary every fact command exits 127 and the gather or operation
raises ``CommandNotFoundError``. The issue #112 sweep showed exactly that:
none of the demo hosts carries Tailscale. This module installs the client and
brings the ``tailscaled`` daemon up on every supported family, which is what
the examples themselves document as the standing prerequisite.

Provisioning is the reemote equivalent of these shell commands::

    # Ubuntu (the archive ships no tailscale; the vendor repo is per release)
    curl https://pkgs.tailscale.com/stable/ubuntu/noble.gpg > /etc/apt/keyrings/tailscale-stable.asc
    printf 'Types: deb\\nURIs: https://pkgs.tailscale.com/stable/ubuntu\\nSuites: noble\\n...' \\
        > /etc/apt/sources.list.d/tailscale-stable.sources
    sudo apt-get update && sudo apt-get install -y tailscale
    sudo systemctl enable --now tailscaled

    # RedHat (one tree per enterprise-linux major version)
    printf '[tailscale-stable]\\nbaseurl=https://pkgs.tailscale.com/stable/rhel/9/$basearch\\n...' \\
        > /etc/yum.repos.d/tailscale-stable.repo
    sudo dnf -y install tailscale
    sudo systemctl enable --now tailscaled

    doas apk add tailscale        # Alpine: the community repository has it
    doas rc-service tailscale start && doas rc-update add tailscale default

The two vendor-repository steps need the release identity, which lives on the
host, not in the inventory: the apt tree is keyed by Ubuntu release *codename*
(``jammy`` through ``resolute`` are published) and the RPM tree by the
enterprise-linux *major version* (``9`` and ``10``). So the helper first gathers
the ``LinuxDistribution`` fact over the hosts of those two families, groups the
entries by the segment their repository needs, and drives one install deploy
per group. Alpine needs neither: the package lives in the community repository
every stock image already carries, so one deploy installs it from the default
sources.

Every step is idempotent on its own fact. ``apt.sources_file`` compares the
deb822 entry against ``AptSources`` (and the fetched keyring against its
content), ``dnf.repo`` rewrites the ``.repo`` only when the text differs from
``DnfRepoFile``, each ``*.packages`` request reads its installed-packages fact,
and the service steps read the unit state -- a host the examples already left
provisioned plans no change and sends nothing. Because a deploy's facts are
read before any of its commands run, the daemon start is a second pass over
the same hosts: planning the unit in the install deploy would read a service
the package has not created yet.

The daemon start is spelled per init system: ``systemd.service`` for the two
sudo families, ``openrc.service`` for Alpine, whose package installs the
``tailscale`` OpenRC script (the service name there is ``tailscale``, not
``tailscaled``). Stock Alpine ships no ``sudo``, only a passwordless
``doas``, so every Alpine request escalates with ``doas=True`` while the Ubuntu
and RedHat requests use ``sudo=True``.

Authentication is deliberately *not* provisioned: it needs an
``TAILSCALE_AUTH_KEY`` secret that has no place in an inventory-driven helper,
and the module already exposes it as its own example
(``tailscale_ensure_authenticated.py``). After provisioning, the four facts
read the logged-out node cleanly -- ``tailscale status --json`` answers while
the daemon runs, whatever the backend state.

The module is importable (``from provision_tailscale import provision_tailscale``)
and also runnable on its own to provision the hosts without running an
example::

    uv run python examples/modules/tailscale/provision_tailscale.py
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
    LinuxDistribution,
    OperationRequest,
    PrivilegeError,
    apk,
    apt,
    dnf,
    gather_fact,
    op,
    openrc,
    run,
    systemd,
    validate_inventory,
)

# The client package, named identically in all three repositories; a
# module-level tuple so the request kwargs stay hashable and identical in the
# prepare and apply phases.
TAILSCALE_PACKAGES = ("tailscale",)

# The vendor's apt repository: one deb822 ``.sources`` file plus the matching
# ``/etc/apt/keyrings/tailscale-stable.asc`` keyring its URL ``signed_by``
# installs (the per-codename ``.gpg`` files are served ASCII-armored, which is
# exactly what ``apt.sources_file`` accepts). Suites and key URL interpolate the
# Ubuntu release codename gathered from the host.
APT_REPO_FILENAME = "tailscale-stable"
APT_REPO_URI = "https://pkgs.tailscale.com/stable/ubuntu"

# The same vendor in dnf's grammar, keyed by enterprise-linux major version.
# ``dnf.repo`` constructs the file and leaves the keys to dnf: the ``gpgkey``
# URL is imported during the transaction that first needs it, and
# ``repo_gpgcheck`` mirrors the metadata signature check the vendor's own
# generated repo file turns on.
DNF_REPO_ID = "tailscale-stable"
DNF_REPO_URI = "https://pkgs.tailscale.com/stable/rhel"

# The daemon unit: systemd names it ``tailscaled``, the Alpine OpenRC script
# installs under the package name, ``tailscale``.
SYSTEMD_UNIT = "tailscaled"
OPENRC_UNIT = "tailscale"


def _ubuntu_deploy(codename: str) -> Callable[[Host], Generator[OperationRequest]]:
    """The install deploy for one Ubuntu release codename.

    The repository and the package ride one branch-free deploy so the sequence
    is identical in the prepare and apply phases; the codename enters as a
    closed-over constant, which is what lets hosts of the same release share a
    single ``run``.
    """

    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(
            apt.sources_file,
            name="Add the Tailscale repository",
            filename=APT_REPO_FILENAME,
            types="deb",
            uris=APT_REPO_URI,
            suites=codename,
            components=("main",),
            signed_by=f"{APT_REPO_URI}/{codename}.gpg",
            update_cache=True,
            sudo=True,
        )
        yield op(
            apt.packages,
            name="Install tailscale",
            packages=TAILSCALE_PACKAGES,
            sudo=True,
        )

    return deploy


def _redhat_deploy(major: str) -> Callable[[Host], Generator[OperationRequest]]:
    """The install deploy for one enterprise-linux major version.

    ``$basearch`` is expanded by dnf on the host, so one constant base URL
    serves every architecture of the major version. The ``.repo`` write and the
    transaction both touch root-owned state, hence ``sudo=True``.
    """

    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(
            dnf.repo,
            name="Add the Tailscale repository",
            src=DNF_REPO_ID,
            baseurl=f"{DNF_REPO_URI}/{major}/$basearch",
            description="Tailscale stable",
            gpgkey=f"{DNF_REPO_URI}/{major}/repo.gpg",
            repo_gpgcheck=True,
            sudo=True,
        )
        yield op(
            dnf.packages,
            name="Install tailscale",
            packages=TAILSCALE_PACKAGES,
            sudo=True,
        )

    return deploy


def install_tailscale_apk(host: Host) -> Generator[OperationRequest]:
    """Install Tailscale with ``apk.packages`` (Alpine, which has no ``sudo``).

    The community repository carries the package on the stock images, so no
    repository step precedes it. Idempotent on the installed-packages fact; the
    request is flagged ``doas=True`` and the driver runs the passwordless
    ``doas -n apk add tailscale`` its doas config allows.
    """
    yield op(
        apk.packages,
        name="Install tailscale",
        packages=TAILSCALE_PACKAGES,
        doas=True,
    )


def start_tailscaled(host: Host) -> Generator[OperationRequest]:
    """Enable and start the systemd ``tailscaled`` unit (Ubuntu, RedHat).

    The second pass of :func:`provision_tailscale` for those two families.
    ``systemd.service`` reads the unit state before it acts, so a host whose
    package maintainer script already brought the daemon up yields no command;
    the request only fills the gap where the unit is masked-out default stopped
    or merely enabled. Managing a system unit needs root, hence ``sudo=True``.
    """
    yield op(
        systemd.service,
        name="Start the Tailscale daemon",
        service=SYSTEMD_UNIT,
        running=True,
        enabled=True,
        sudo=True,
    )


def start_tailscaled_openrc(host: Host) -> Generator[OperationRequest]:
    """Enable and start the Alpine ``tailscale`` OpenRC service.

    The Alpine half of the same second pass. The package installs
    ``/etc/init.d/tailscale`` (an OpenRC script running ``tailscaled`` as a
    supervise-daemon), and the service name there is the script's own name.
    ``openrc.service`` compares the ``OpenrcServices`` and ``OpenrcEnabled``
    words, so a daemon the package already left running is a no-op; either way
    the requests escalate with ``doas`` because stock Alpine ships no sudo.
    """
    yield op(
        openrc.service,
        name="Start the Tailscale daemon",
        service=OPENRC_UNIT,
        running=True,
        enabled=True,
        doas=True,
    )


async def _gather_distributions(
    entries: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Read the ``LinuxDistribution`` fact over one family group.

    Fresh ``Host`` objects are built and closed here -- the repository segment
    is needed before any deploy can be shaped, and ``run`` owns (and closes)
    only the hosts it builds itself. A failure to reach a host raises
    ``HostConnectionError`` from inside the gather.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        return await gather_fact(hosts, LinuxDistribution)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def _ubuntu_codename(host: str, info: dict[str, Any]) -> str:
    """The release codename the apt tree is keyed by, or a hard error.

    Ubuntu's ``/etc/os-release`` carries ``VERSION_CODENAME``, which the fact
    upper-cases into ``release_meta``. An empty segment would render a
    repository apt rejects, so the host is named in the error (the docker and
    RabbitMQ role precedent).
    """
    codename = (info.get("release_meta") or {}).get("VERSION_CODENAME")
    if not codename:
        raise ValueError(
            f"{host}: cannot read VERSION_CODENAME from the distribution facts "
            f"(release_meta={info.get('release_meta')!r}); the Tailscale apt "
            "repository is keyed by the Ubuntu release codename"
        )
    return str(codename)


def _redhat_major(host: str, info: dict[str, Any]) -> str:
    """The enterprise-linux major version the RPM tree is keyed by.

    The fact's ``major`` may arrive as an int or an int-string; the vendor
    publishes ``rhel/9`` and ``rhel/10`` as plain numbers, so anything
    non-numeric is a hard error rather than a 404 mid-transaction.
    """
    major = str(info.get("major") or "").split(".")[0]
    if not major.isdigit():
        raise ValueError(
            f"{host}: cannot read a numeric major version from the distribution "
            f"facts (major={info.get('major')!r}); the Tailscale RPM repository "
            "is keyed by the enterprise-linux major version"
        )
    return major


async def provision_tailscale(inventory: list[dict[str, Any]]) -> None:
    """Install Tailscale and start the daemon on every supported host.

    The shared prerequisite the tailscale examples await before their own
    gather or deploy. The inventory is grouped by the static ``family`` key, so
    no host is contacted by a package manager it does not have, and the
    Ubuntu/RedHat groups are subdivided by the release segment their vendor
    repository needs (``_gather_distributions`` reads
    ``LinuxDistribution`` first). Installs run as one deploy per group; the
    daemon start is a second pass (``run`` closes each pass's hosts, and a
    deploy's facts predate its commands). A family with no entry in the
    inventory is skipped, and an unknown family is left alone entirely.

    Returns nothing and prints nothing -- it is a pure helper; the caller owns
    the output. An unreachable host or a rejected escalation raises
    ``HostConnectionError`` / ``PrivilegeError``; a failed repository write,
    install or service command raises ``CommandError`` naming the host and the
    command; an unreadable release identity raises ``ValueError`` naming the
    host.
    """
    by_family: dict[str, list[dict[str, Any]]] = {}
    for entry in inventory:
        by_family.setdefault(str(entry.get("family")), []).append(entry)

    systemd_entries: list[dict[str, Any]] = []

    ubuntu_entries = by_family.get("Ubuntu", [])
    if ubuntu_entries:
        distributions = await _gather_distributions(ubuntu_entries)
        by_codename: dict[str, list[dict[str, Any]]] = {}
        for entry in ubuntu_entries:
            codename = _ubuntu_codename(entry["host"], distributions[entry["host"]])
            by_codename.setdefault(codename, []).append(entry)
        for codename, group in by_codename.items():
            await run(group, _ubuntu_deploy(codename))
            systemd_entries.extend(group)

    redhat_entries = by_family.get("RedHat", [])
    if redhat_entries:
        distributions = await _gather_distributions(redhat_entries)
        by_major: dict[str, list[dict[str, Any]]] = {}
        for entry in redhat_entries:
            major = _redhat_major(entry["host"], distributions[entry["host"]])
            by_major.setdefault(major, []).append(entry)
        for major, group in by_major.items():
            await run(group, _redhat_deploy(major))
            systemd_entries.extend(group)

    if systemd_entries:
        await run(systemd_entries, start_tailscaled)

    alpine_entries = by_family.get("Alpine", [])
    if alpine_entries:
        await run(alpine_entries, install_tailscale_apk)
        await run(alpine_entries, start_tailscaled_openrc)


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    supported = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in ("Ubuntu", "RedHat", "Alpine")
    ]
    if not supported:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to provision =="
        )
        return

    for family in ("Ubuntu", "RedHat", "Alpine"):
        hosts = [
            entry["host"] for entry in inventory if entry.get("family") == family
        ]
        if hosts:
            print(f"== Provisioning tailscale on the {family} hosts: {', '.join(hosts)} ==")

    try:
        await provision_tailscale(inventory)
    except (CommandError, HostConnectionError, PrivilegeError, ValueError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== tailscale ready (tailscale status --json runs against a live daemon) ==")


if __name__ == "__main__":
    asyncio.run(main())
