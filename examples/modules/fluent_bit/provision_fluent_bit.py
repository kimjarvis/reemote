# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the Fluent Bit binary on the demo hosts before the fluent_bit examples run.

This is a *usage* example, not part of the library. It is the shared prerequisite
step for the scripts under ``examples/modules/fluent_bit/`` that drive the
``fluent-bit`` command line: ``fluent_bit.configure`` spools the main
configuration and dry-runs it with ``fluent-bit --dry-run`` before installing, and
``fluent_bit.service`` reconciles a unit the package owns. Neither installs Fluent
Bit itself -- the reemote ``fluent_bit`` namespace drives an executable that has to
be present -- so on a host that ships no ``fluent-bit`` the ``command -v`` probe
falls through to the upstream tarball path ``/opt/fluent-bit/bin/fluent-bit``, which
is not there either, and the validation fails with ``No such file or directory``
(issue #107's ``fluent_bit_configure`` on a bare EL10 where the config example ran
before the package example). This helper installs the package, and each family's
package answers one of those two probes: the EPEL RPM ships
``/usr/bin/fluent-bit`` (``dnf repoquery --whatprovides /usr/bin/fluent-bit`` names
it there, and nothing in EPEL provides the ``/opt`` path), while the vendor's
Ubuntu deb is itself a tarball-layout install whose only binary is
``/opt/fluent-bit/bin/fluent-bit`` -- ``dpkg -L`` lists nothing on ``PATH`` -- so
the module reaches it through the fallback branch. Either way the dry-run runs
against a real engine.

Provisioning is the reemote equivalent of these shell commands::

    sudo dnf -y install epel-release    # RedHat: the repo that carries fluent-bit
    sudo dnf -y install fluent-bit      # RedHat (via fluent_bit.install)
    curl -fsSL https://packages.fluentbit.io/fluentbit.key \
        > /etc/apt/keyrings/fluentbit.asc                  # Ubuntu, by apt.sources_file
    printf 'Types: deb\nURIs: .../ubuntu/noble\n...' \
        > /etc/apt/sources.list.d/fluentbit.sources        # Ubuntu
    sudo apt-get install -y fluent-bit                     # Ubuntu

``fluent_bit.install`` selects apt or dnf from the host's Linux family and is
idempotent on that manager's installed-packages fact, so a converged host sends
nothing; it covers both target families (unlike ``caddy.packages``), so neither
needs a bespoke package request. On Enterprise Linux the package lives in EPEL,
not the base repositories, so the RedHat deploy installs ``epel-release`` as a
leading request in the same generator before the Fluent Bit install -- one ``dnf``
transaction cannot see the repository file another transaction of that same run
writes, hence the two ordered requests rather than one.

Ubuntu needs the same treatment from the other side of the fence: no Ubuntu
archive carries ``fluent-bit`` at all (measured on 24.04 and 26.04: the package
name resolves in neither, so ``apt-get install`` exits 100 with ``Unable to
locate package fluent-bit``), and the vendor's own APT repository is keyed by
release codename -- ``.../ubuntu/noble``, ``.../ubuntu/resolute``. A codename is
per-host runtime data, so the Ubuntu half cannot be a branch-free request list:
it opens with a ``server.LinuxDistribution`` barrier and is driven by
``run_waves`` instead of ``run``, exactly the way the shipped ``fluentd``,
``docker`` and ``php_versions`` roles lay a codename-named vendor repository.
``apt.sources_file`` writes the deb822 file and, because its ``signed_by`` is an
``https`` URL, fetches the vendor's ASCII-armored key on the controller and
installs it as the keyring the file references. Verified live on the 24.04 demo
host: the pair lands, the install resolves ``fluent-bit 5.2.1`` from the vendor
lane, and `configure` and `service` apply against that engine; the directory's
deprovisioner takes package, key and source file off again.

The ``"Alpine"`` family stays absent from :data:`PROVISIONERS` because the package
does not exist there: the apk indexes answer ``No matching packages found`` for
``fluent-bit`` on every current branch -- main, community and testing -- and the
vendor publishes no Alpine repository lane, so ``apk add`` has nothing to resolve
and enabling ``testing`` is not a route to it. The directory's examples guard
themselves to the two installable families (``is_fluent_bit_host``), so an Alpine
entry is never asked to run a ``fluent-bit`` command and needs no package installed.

Both remaining families escalate through ``sudo`` and own a systemd unit, so the
install writes the root-owned package database behind a ``sudo=True`` request.
``provision_fluent_bit`` groups the inventory by ``family`` and runs each family's
deploy from :data:`PROVISIONERS` -- ``run_waves`` for the Ubuntu barrier, ``run``
for the RedHat one -- so no host is contacted by a package manager it does not
have; an Alpine entry, or one of any other family, is left alone.

The module is importable (``from provision_fluent_bit import provision_fluent_bit``)
and also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/fluent_bit/provision_fluent_bit.py

The basename is deliberately ``provision_fluent_bit.py`` rather than ``provision.py``:
the server example directory owns that module name, and the offline example harness
imports every example in one process, where a reused basename would resolve
``from ... import`` against the wrong directory's cached helper. It is
self-contained for the same reason -- it does not import another directory's helper,
since the harness re-imports each example with only its own directory on ``sys.path``.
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
    StageItem,
    apt,
    dnf,
    fact,
    fluent_bit,
    op,
    run,
    run_waves,
    server,
    validate_inventory,
)

# The EPEL repository-release package, enabled on Enterprise Linux before Fluent Bit
# so the binary resolves there on a bare EL9/EL10 host. A module-level tuple so the
# request kwargs stay hashable and identical across the prepare and apply phases.
EPEL_PACKAGES = ("epel-release",)

# The vendor's APT repository, which no Ubuntu archive replaces: Fluent Bit
# publishes its own deb tree per Ubuntu release under
# ``packages.fluentbit.io/ubuntu/<codename>`` with the codename repeated as the
# suite. ``apt.sources_file`` builds the deb822 file from these parts and writes
# ``/etc/apt/sources.list.d/<filename>.sources``, and the URL ``signed_by`` puts
# the key at ``/etc/apt/keyrings/<filename>.asc`` -- the vendor's own
# ``[signed-by=...]`` instruction, in the non-deprecated location. Verified live:
# the served key is ASCII-armored (``-----BEGIN PGP PUBLIC KEY BLOCK-----``),
# which is the only form a URL ``signed_by`` accepts, and the ``jammy``, ``noble``
# and ``resolute`` lanes each publish a ``Release`` file carrying ``fluent-bit``.
APT_REPO_FILENAME = "fluentbit"
APT_REPO_URI_TEMPLATE = "https://packages.fluentbit.io/ubuntu/{codename}"
APT_REPO_COMPONENTS = ("main",)
REPO_KEY_URL = "https://packages.fluentbit.io/fluentbit.key"


def install_fluent_bit_redhat(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL, then install Fluent Bit with ``fluent_bit.install`` (RedHat/dnf).

    Two ordered requests in one branch-free deploy, so the prepare and apply
    sequences match: the ``epel-release`` transaction first, then the Fluent Bit
    install which reads the now-enabled repository. Both write the root-owned rpm
    database, hence ``sudo=True``; each is idempotent on the installed-packages
    fact, so a converged host plans no change.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
    )
    yield op(
        fluent_bit.install,
        name="Install Fluent Bit",
        present=True,
        sudo=True,
    )


def ubuntu_codename(info: dict[str, Any], host_name: str) -> str:
    """The release codename a host's ``LinuxDistribution`` read reports.

    ``server.LinuxDistribution`` parses ``/etc/os-release`` into ``release_meta``,
    where Ubuntu carries ``VERSION_CODENAME`` (``noble`` on 24.04, ``resolute`` on
    26.04) -- the same string the vendor's own ``add-apt-repository`` instruction
    asks a user to substitute. A missing codename is raised rather than passed on
    as the empty suite it would become: apt rejects a source file with no suite
    and the install then fails several requests later with a resolver message that
    names neither the repository nor the codename. The shipped ``containerd`` and
    ``php_versions`` roles treat it the same way.
    """
    codename = (info.get("release_meta") or {}).get("VERSION_CODENAME")
    if not codename:
        raise ValueError(
            f"{host_name}: no VERSION_CODENAME in the distribution facts "
            f"(release_meta={info.get('release_meta')!r}); the Fluent Bit "
            "vendor repository is keyed by Ubuntu release codename"
        )
    return str(codename)


def install_fluent_bit_ubuntu(host: Host) -> Generator[StageItem, Any]:
    """Add the vendor's APT repository, then install Fluent Bit (Ubuntu/apt).

    Two requests, but not a branch-free list: the repository URI and its suite
    both carry the host's release codename, which is runtime data, so the deploy
    opens with a ``server.LinuxDistribution`` barrier and is driven by
    :func:`~reemote.run_waves`. ``apt.sources_file`` writes the deb822 file and,
    because ``signed_by`` is an ``https`` URL, fetches the vendor's armored key
    control-side and installs the keyring the file references -- the same single
    request the ``containerd`` role's ``setup-Debian`` half uses. The key and the
    sources file are re-compared on a converged host, so the pair is a no-op there
    and no separate ``apt.update`` request is needed: ``update_cache=True`` rides
    the source write.
    """
    info = yield fact(server.LinuxDistribution)
    codename = ubuntu_codename(info, host.name)
    yield op(
        apt.sources_file,
        name="Add the Fluent Bit repository",
        filename=APT_REPO_FILENAME,
        types=("deb",),
        uris=(APT_REPO_URI_TEMPLATE.format(codename=codename),),
        suites=(codename,),
        components=APT_REPO_COMPONENTS,
        signed_by=REPO_KEY_URL,
        update_cache=True,
        sudo=True,
    )
    yield op(
        fluent_bit.install,
        name="Install Fluent Bit",
        present=True,
        sudo=True,
    )


# Each inventory family's provisioning deploy -- its package manager and its
# repository lane. Both go through ``fluent_bit.install`` (which picks apt or dnf
# itself); RedHat leads with the EPEL enablement the package needs and Ubuntu
# with the vendor repository its codename names. Alpine has no entry because apk
# carries no ``fluent-bit`` package on any branch, so there is nothing there to
# install and no Alpine host is contacted.
PROVISIONERS: dict[str, Callable[[Host], Generator[StageItem, Any]]] = {
    "Ubuntu": install_fluent_bit_ubuntu,
    "RedHat": install_fluent_bit_redhat,
}

# The families whose deploy yields a barrier and so must be driven by
# :func:`~reemote.run_waves`; the others are request lists ``run`` can flatten.
WAVE_FAMILIES = frozenset({"Ubuntu"})


async def provision_fluent_bit(inventory: list[dict[str, Any]]) -> None:
    """Install the ``fluent-bit`` binary on every Ubuntu and RedHat host.

    The shared prerequisite the configure/service examples await before their own
    logic. The inventory is grouped by ``family`` and each family runs only its own
    deploy from :data:`PROVISIONERS`, so no host is contacted by a package manager it
    does not have; an entry of an unknown family is skipped entirely. A family listed
    in :data:`WAVE_FAMILIES` is driven by :func:`~reemote.run_waves`, which resolves
    its ``fact`` barriers between waves, and the rest by :func:`~reemote.run`, which
    needs two static phases and no barrier. Returns nothing and prints nothing -- it
    is a pure helper; the caller (an example's ``main`` or this module's) owns the
    output.

    An unreachable host or a rejected escalation raises ``HostConnectionError`` /
    ``PrivilegeError``; a failing package transaction raises ``CommandError`` naming
    the host and the command; an Ubuntu host whose facts carry no codename raises
    ``ValueError`` before any request is sent.
    """
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        drive = run_waves if family in WAVE_FAMILIES else run
        await drive(entries, deploy)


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

    provisioned = False
    for family in PROVISIONERS:
        hosts = [
            entry["host"] for entry in inventory if entry.get("family") == family
        ]
        if not hosts:
            continue
        provisioned = True
        print(
            f"== Provisioning fluent_bit on the {family} hosts: {', '.join(hosts)} =="
        )
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to provision =="
        )
        return

    try:
        await provision_fluent_bit(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== fluent-bit ready (fluent-bit --version runs on the host) ==")


if __name__ == "__main__":
    asyncio.run(main())
