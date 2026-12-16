# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Incus on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``incus`` module drives the ``incus`` CLI and deliberately does not
install it, and a host without the client fails its fact read with
``CommandNotFoundError``. The module also assumes an initialized daemon and an
inventory user allowed to reach the admin socket.

The other example scripts in this directory assume Incus is already present on
their hosts and do not call this script to install it; they only import utility
functions such as :func:`inventory_parser`, :func:`bridge_blocked` and
:func:`drop_blocked` from here. Run this script separately to provision the
hosts before the examples, or to deprovision them afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions Incus;
``--present False`` (``-p False``, also accepted as ``-p=False``) uninstalls Incus
and removes the state this helper created; shared host packages such as
``epel-release`` are left in place. This script is responsible only
for installing and uninstalling supporting software, not for undoing changes
made by the example scripts: each example deletes its own storage pool, network,
profile or instances when it finishes (the module has no delete operations, so
those restore passes use an elevated ``Shell`` action).

``--reboot-if-needed`` (valid only with ``--present True``) adds one
capability-gated recovery step for Alpine: when a host's kernel refuses the
bridge probe while another installed kernel module tree carries the bridge
module, the helper regenerates that installed kernel's initramfs (``mkinitfs
<release>``, because bare ``mkinitfs`` targets the running kernel), reboots the
host, waits for SSH and a changed boot ID, and loads ``modprobe bridge``. A
host with a working bridge, or one that cannot gain it by a reboot, is left
untouched; the flag is off by default.

Provisioning is the reemote equivalent of these shell commands::

    sudo apt-get install -y incus incus-client          # Ubuntu 24.04 and newer
    printf 'Enabled: yes\n...' > /etc/apt/sources.list.d/zabbly-incus-stable.sources
    sudo apt-get install -y incus incus-client          # Ubuntu older than 24.04
    sudo dnf -y install epel-release                    # RedHat only
    printf '[neelc_incus]\\n...' > /etc/yum.repos.d/neelc_incus.repo
    sudo dnf -y install incus incus-client              # RedHat only
    sudo systemctl enable --now incus                   # Ubuntu and RedHat
    sudo apk add incus incus-client incus-openrc        # Alpine only
    sudo rc-update add incusd default; rc-service incusd start
    doas mkinitfs <installed-kernel-release>            # Alpine, --reboot-if-needed
    doas reboot                                        # only if bridge is still missing
    # wait for SSH and a new boot ID, then:
    doas modprobe bridge                               # Alpine, after that reboot
    incus storage list --format json                    # both: initialized?
    ip link add reemote-brprobe type bridge             # when not: bridge-capable?
    sudo incus admin init --minimal                     # only when it is
    sudo incus storage create default dir               # only when it is not
    incus profile device add default root ...           # only where the profile stayed empty
    sudo sh -c 'usermod -aG <socket group> <login user>'  # every family
    grep -q '^root:' /etc/subuid || echo 'root:100000:65536' >> /etc/subuid
    grep -q '^root:' /etc/subgid || echo 'root:100000:65536' >> /etc/subgid
    sudo systemctl restart incus                        # only when a line was added

Deprovisioning removes the installation in the opposite order (leaving shared
packages such as ``epel-release`` in place)::

    sudo/doas sh -c 'gpasswd -d <login user> <socket group>'  # the grant
    sudo systemctl disable --now incus            # Ubuntu and RedHat units
    doas rc-service incusd stop && doas rc-update del incusd    # Alpine
    sudo dnf -y remove incus incus-client                       # RedHat; keeps epel-release
    sudo rm /etc/yum.repos.d/neelc_incus.repo     # the Copr repo file
    doas apk delete incus incus-client incus-openrc             # Alpine
    sudo apt-get purge -y incus incus-client      # Ubuntu
    sudo rm -f /etc/apt/sources.list.d/zabbly-incus-stable.sources  # pre-noble Ubuntu
    sudo rm -f /etc/apt/keyrings/zabbly-incus-stable.asc  # its keyring
    sudo sh -c "sed -i '/^root:100000:65536$/d' /etc/subuid /etc/subgid"
    sudo rm -rf /var/lib/incus        # after killing stray monitors and unmounting
    sudo ip link delete incusbr0      # any leftover incusbr* kernel bridge link

Every family ships the same two package names -- the daemon (``incus``) and the
CLI (``incus-client``) -- so one :data:`INCUS_PACKAGES` tuple drives ``apt``,
``dnf`` and ``apk``. Ubuntu's archive carries both from 24.04 (Noble's
``universe`` publishes 6.0), Alpine's ``community`` repository publishes 7.0,
and Enterprise Linux is the one family that needs a repository first: no
``incus`` RPM exists in the EL base repositories *or* in EPEL, so the RedHat
half installs EPEL (for the shared dependencies), then writes the ``neelc/incus``
Copr repository file that the Incus project documents for EL9/EL10, and only
then installs. That file is per-major, not per-family: the Copr publishes its
EL9 build in a chroot called ``epel-9`` and its EL10 build in one called
``rhel+epel-10``, so no single ``$releasever`` spelling reaches both (see
:data:`COPR_REPO_BASEURL_EL9`), and :func:`provision_incus` splits the RedHat
group by distribution major the way ``provision_mysql.py`` splits it by package
rename. ``dnf.repo`` constructs the file from its arguments and leaves key
import to dnf itself, which fetches ``pubkey.gpg`` during the transaction that
first needs it. Each request is idempotent on its own fact -- the installs on
the installed-packages fact, the repo file on ``DnfRepoFile``, the service on
the unit facts -- so a converged host plans no change and a re-run sends nothing.

Ubuntu is not single-lane either. Its archive never packaged Incus for jammy
(``apt-cache policy incus`` answers ``Candidate: (none)`` there, where noble and
resolute publish 6.0 and 7.0), so a pre-noble host gets the Zabbly repository the
Incus project documents for the releases the archive does not cover. One URI
serves every supported codename because the release is the *suite*, read from the
host's own ``server.LinuxDistribution``, and the ``signed_by`` URL is fetched
control-side and written as the armored keyring that file references, with
``update_cache=True`` riding the write -- so the pair needs no separate
``apt.update`` request, exactly like the ``fluent_bit`` vendor repository. That
codename is runtime data, which is why the pre-noble deploy opens with a
``fact`` barrier and is driven by :func:`~reemote.run_waves` while the archive
hosts stay a flat :func:`~reemote.run` list, and why :func:`provision_incus`
splits the Ubuntu group by release major before building either one: ``host.family``
reads ``"Ubuntu"`` on all three demo releases, so no ``when`` guard can see the
difference.

The service step rides a *second* deploy rather than joining the install one,
for the reason every provisioning helper here learns: a deploy gathers its facts
before any of its commands run, so planning ``incus.service`` inside the install
deploy would read a unit the package has not written yet. The two init systems
are named by family -- ``systemd.service`` for Ubuntu and RedHat, ``openrc.service``
for Alpine, whose ``incus-openrc`` package supplies ``/etc/init.d/incusd`` --
which is why the starter table is keyed by family just like the installer one.

``incus admin init --minimal`` and the group grant have no operation
counterpart (reemote's ``incus`` module manages pools, networks, profiles and
instances, not the daemon's own initialization or the account database), so both
ride a ``Shell`` *action* through ``gather_action`` after the deploy barriers --
an action cannot run inside a deploy. The init is probe-gated exactly as the
article's bootstrap script gates it: ``incus storage list --format json`` either
fails (no daemon to talk to) or answers ``[]`` (a daemon with no pool), and only
those hosts are sent ``incus admin init --minimal``; an initialized daemon is
never re-seeded, because a second preseed is a real reconfiguration there. On
a kernel that refuses bridge devices the preseed itself is impossible: the init
seeds the pool, dies at the bridge with "operation not supported" and leaves the
profile empty. Uninitialized hosts are therefore probed once more -- create and
delete a bridge netdev -- and the capable ones get ``--minimal`` while the
incapable one gets only the ``default`` ``dir`` pool the completed init would
have made. Both then get the profile half back from the next step, the guarded
root-device add -- ``--minimal``'s third seeding -- so instances launch on the
bridge-less guest even though bridge networks never will. The
grant appends the admin socket's own group -- read host-side with
``stat -c %G`` -- to the login user named from the inventory entry rather than
``$SUDO_USER``, so the same step works under sudo on Ubuntu/RedHat and under
passwordless doas on Alpine -- and ``-aG`` appends, which makes it a no-op where
the group is already there. The group is deliberately not hardcoded: Ubuntu and
RedHat create ``incus-admin`` and bind the socket (under ``/run/incus``) to
``root:incus-admin``, while the Alpine packages create no such group and bind
``/var/lib/incus/unix.socket`` to ``root:incus`` -- and ``usermod -aG`` exits 6
on a group that does not exist, which is how the hardcoded spelling failed
issue #125's Alpine columns. That membership is what the read-only fact gathers
need: the admin socket is group-readable, and every reemote run opens a fresh
SSH session, which picks the new group up.

The last step is one the EL10 altarch demo host needs and the others may not:
a ``root`` subordinate-ID range. Incus's system daemon runs as root and carves
every container's user namespace out of root's ``/etc/subuid``/``/etc/subgid``
pool, but a minimal EL10 install can populate those files for the login users
and leave ``root`` out -- and ``incus launch`` then fails with "System doesn't
have a functional idmap setup". The step appends ``root:100000:65536`` to both
files and restarts the daemon so it re-reads them, guarded by a ``grep`` so a
host that already carries the range changes nothing and is never bounced. It is
the daemon's own prerequisite rather than instance state the ``incus`` module
tracks, so -- like ``admin init`` and the group grant -- it rides an elevated
:class:`~reemote.Shell` action rather than an operation.

Two exports serve the examples that *manage a bridge network*, which a
bridge-less kernel can never run: :func:`bridge_blocked` asks each supported
host whether its kernel can create a bridge device at all, and
:func:`drop_blocked` turns that mapping into ``== Skipped (host): reason ==``
lines plus a surviving inventory, so the incapable demo guest skips cleanly
instead of failing rows that are nothing but the host's limitation.

Teardown walks the same steps back in reverse: the group grant is revoked
first (the user comes from the inventory exactly as the grant did, the group is
read off the surviving socket exactly as the grant read it, and a membership
guard keeps a host that was never granted a no-op), then the daemon is stopped
and disabled -- ``systemd.service`` on the two sudo families,
``openrc.service`` with the ``incusd`` name on Alpine -- then the family's
packages and any vendor repository the deploy wrote are removed -- the
``neelc_incus`` Copr file on RedHat (with ``dnf.repo(present=False)``; the shared
``epel-release`` package is left in place) or, on a pre-noble Ubuntu host,
the Zabbly sources file and its managed keyring (with
``apt.sources_file(present=False)``). The exact ``root:100000:65536`` lines the
idmap step appended, recorded in :data:`IDMAP_MARKER`, are dropped from
``/etc/subuid`` and ``/etc/subgid``; a pre-existing ``root`` range is left
alone. The
``/var/lib/incus`` tree is what the ``--minimal`` init created and no package
transaction is guaranteed to take it back, so one guarded elevated action
removes it last -- first killing any container monitor still attached to the
tree (the bracket in the pattern keeps ``pkill -f`` from matching this very
shell), then lazily unmounting every mount under it (``guestapi``,
``shmounts`` and the per-instance ``devices`` bind mounts) before the recursive
delete. Leftover ``incusbr*`` kernel bridge links are deleted in the same
action: the init creates the bridge netdev, and removing the state tree does
not take it down, so a stale ``incusbr0`` would make the next init allocate
``incusbr1`` instead. Every removal is fact-gated, so a host that was never
provisioned is left unchanged. The profile root-device repair needs no undoing of
its own: the device lives in the state tree the last action removes. Deleting
instances is not part of teardown -- instances are example residue, so each
example's own restore pass deletes the resources it created.

The steps are scoped to the three families in :data:`SUPPORTED_FAMILIES`, and
:data:`PROVISIONERS` is the only route to a connection: an inventory entry whose
``family`` has no table entry is never materialized, never contacted and never
sent an ``incus`` command. Because all three are covered, an example may deploy
to every host of a demo inventory without a ``when`` guard of its own.

The module is importable (``from provision_incus import provision_incus``) and a
standalone program. Pass the inventory file with ``--inventory`` (``-i``) and
the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/incus/provision_incus.py --inventory inventory.json --present True

Use ``--present False`` to deprovision Incus again. Add ``--reboot-if-needed``
to the provisioning command to allow the capability-gated Alpine kernel reboot
described above.

The basename is deliberately ``provision_incus.py`` rather than ``install.py``
or ``provision.py``: the flatpak and server example directories already own those
module names, and the offline example harness imports every example in one
process, where a reused basename would resolve ``from ... import`` against the
wrong directory's cached helper.
"""

import argparse
import asyncio
import json
import shlex
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    ConnectionTimeoutError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    StageItem,
    WaitForConnection,
    apk,
    apt,
    dnf,
    fact,
    gather_action,
    gather_fact,
    op,
    openrc,
    run,
    run_waves,
    server,
    systemd,
    validate_inventory,
)

# The families Incus reaches on the demo inventory: the archive/repository
# packages named above exist in all three. Any other family is left alone.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The daemon and the client, spelled identically in the Ubuntu archive, the
# Copr repository Enterprise Linux uses and Alpine's community repository.
# Module-level tuples keep the request kwargs hashable and identical in the
# prepare and apply phases.
INCUS_PACKAGES = ("incus", "incus-client")

# Alpine additionally needs the package that ships ``/etc/init.d/incusd``;
# without it there is no service for the starter deploy to bring up.
ALPINE_PACKAGES = ("incus", "incus-client", "incus-openrc")

# The first Ubuntu release whose archive carries the ``incus`` debs. Jammy's
# archive never packaged Incus, so releases below this major need a repository of
# their own. The split is read from ``server.LinuxDistribution`` the way the
# EL9/EL10 split below is, because ``host.family`` reads ``"Ubuntu"`` on every
# release and a ``when`` guard may only read static inventory data.
UBUNTU_ARCHIVE_MAJOR = 24

# The Incus project's documented route for Ubuntu releases the archive does not
# cover. Verified live: the ``jammy``, ``noble`` and ``resolute`` lanes each
# answer 200 for ``dists/<codename>/Release``, and the key is published
# ASCII-armored, the only form a URL ``signed_by`` accepts. A repository whose
# ``Release`` fetches cannot strand a later ``apt-get update`` on the shared demo
# host, which is the property the ``apt_ppa`` example had to acquire the hard way.
ZABBLY_FILENAME = "zabbly-incus-stable"
ZABBLY_URI = "https://pkgs.zabbly.com/incus/stable"
ZABBLY_COMPONENTS = ("main",)
ZABBLY_KEY_URL = "https://pkgs.zabbly.com/key.asc"

# The EPEL release package, installed on Enterprise Linux before the Copr
# repository because the Incus RPMs depend on packages only EPEL carries.
EPEL_PACKAGES = ("epel-release",)

# The Copr Incus maintains for Enterprise Linux, whose two supported majors are
# published under two different chroot names: ``epel-9`` and ``rhel+epel-10``
# (both measured against their ``repodata/repomd.xml``), while ``rhel+epel-9``
# and ``epel-10`` answer 404. One constant therefore cannot serve both majors,
# and ``$releasever`` alone cannot bridge them -- the prefix differs, not just
# the number. Each spelling keeps ``$releasever``/``$basearch`` as dnf's own
# expansions so one value covers x86_64 and aarch64 within its major.
COPR_REPO_ID = "neelc_incus"
COPR_REPO_BASEURL_EL9 = (
    "https://download.copr.fedorainfracloud.org"
    "/results/neelc/incus/epel-$releasever-$basearch/"
)
COPR_REPO_BASEURL_EL10 = (
    "https://download.copr.fedorainfracloud.org"
    "/results/neelc/incus/rhel+epel-$releasever-$basearch/"
)
COPR_REPO_GPGKEY = (
    "https://download.copr.fedorainfracloud.org/results/neelc/incus/pubkey.gpg"
)

# The unit the RPM/deb packages install. Starting it is what the examples need:
# the CLI is useless until the daemon answers on its socket.
SERVICE_NAME = "incus"
OPENRC_SERVICE_NAME = "incusd"

# The group whose members may drive the daemon over the admin socket on the
# systemd families. Alpine ships no ``incus-admin`` at all -- its packages bind
# the socket to ``incus`` -- so the grant resolves the group from the socket
# (``stat -c %G``); this name is only the teardown's fallback once no socket
# survives to be stat'ed.
ADMIN_GROUP = "incus-admin"

# The admin socket's locations per packaging: the systemd families' units place
# it under ``/run/incus`` (measured on alma10), while Ubuntu's older lane and
# Alpine's OpenRC package keep it in the daemon's state directory (measured on
# ubuntu24 and both demo Alpine hosts). Steps that resolve the group try the
# candidates in order.
ADMIN_SOCKETS = ("/run/incus/unix.socket", "/var/lib/incus/unix.socket")

# The two shell steps. The probe is read-only and decides whether the init runs;
# ``--minimal`` seeds the defaults (a ``local``/``default`` dir pool and an
# ``incusbr0`` bridge) that every example below then reconciles against.
#
# The probe waits rather than asking once. ``rc-service incusd start`` answers
# before the daemon has built its state directory, so on a host whose tree was
# just deleted the first ``incus storage list`` can fail with "The incus daemon
# doesn't appear to be started (socket path: ...)" -- an exit 1 the step below
# would otherwise read as "not initialized" and answer with an ``incus storage
# create`` that fails the same way. The loop re-asks a bounded number of times and
# keeps the original contract: JSON on stdout and exit 0 once the daemon answers,
# non-zero if it never does. An uninitialized daemon is not a retry case -- it
# answers successfully with ``[]``.
INIT_PROBE_ATTEMPTS = 5
INIT_PROBE_DELAY = 3
INIT_PROBE_COMMAND = (
    "sh -c 'out=$(incus storage list --format json 2>/dev/null); rc=$?; i=0; "
    f"while [ \"$rc\" -ne 0 ] && [ \"$i\" -lt {INIT_PROBE_ATTEMPTS} ]; do "
    f"sleep {INIT_PROBE_DELAY}; "
    "out=$(incus storage list --format json 2>/dev/null); rc=$?; "
    "i=$((i+1)); done; printf %s \"$out\"; exit \"$rc\"'"
)
INIT_COMMAND = "incus admin init --minimal"

# The pool-only stand-in for the ``--minimal`` preseed on a kernel that refuses
# bridge devices. ``--minimal`` creates the ``dir`` pool first and only then the
# ``incusbr0`` bridge, so on such a host it exits 1 on the network step (the
# probe below decides when this lane runs instead); the pool line is exactly
# what the completed init would have made, and the profile step below supplies
# the third half.
POOL_CREATE_COMMAND = "incus storage create default dir"

# The completion step for a half-seeded daemon. ``admin init --minimal`` writes
# the pool first and reaches the ``default`` profile's root device only after
# the ``incusbr0`` bridge comes up; on a kernel that refuses bridge devices the
# init stops at the network and the profile stays empty, so every later
# ``incus launch`` dies with "No root device could be found". The step adds
# exactly the device a completed init would have, and only where both probes
# say it is missing: a ``default`` profile that carries no disk device on a daemon
# that does have a ``default`` pool. The read asks for a *disk* rather than for any
# device, because a preseed can stop after seeding the ``eth0`` nic -- the profile is
# then non-empty and still has no root device, the state the Ubuntu 22.04 lane
# reaches off the Zabbly stable channel -- and because a device named something
# other than ``root`` is still a root device. Healthy hosts match neither probe and
# change nothing. The add carries both properties a completed init seeds --
# ``pool`` and ``path``: an Incus disk device with only a pool is rejected as
# "missing the required source or path property".
PROFILE_SHOW_COMMAND = "incus profile show default"
POOL_INFO_COMMAND = "incus storage info default"
PROFILE_ROOT_ADD_COMMAND = (
    "incus profile device add default root disk pool=default path=/"
)

# The subordinate-ID range the Incus system daemon needs. Incus runs its daemon
# as root, and the daemon builds each container's user namespace out of root's
# own ``/etc/subuid``/``/etc/subgid`` range. A minimal EL10 install can list a
# range for every login user yet carry no ``root:`` line, and every
# ``incus launch`` then dies with "System doesn't have a functional idmap
# setup" -- a host prerequisite the ``incus`` module cannot model. ``100000`` is
# shadow-utils' own ``SUB_UID_START`` default, and the demo host's per-user
# blocks begin far above it, so a ``root`` range there never overlaps.
IDMAP_USER = "root"
IDMAP_RANGE = "100000:65536"

# Records which shadow files ``_idmap_command`` appended a root range to, so
# teardown removes only the helper's own lines and preserves a range that was
# already present before provisioning. The marker is removed by the matching
# teardown command.
IDMAP_MARKER = "/var/lib/reemote-incus-idmap"

# The command that restarts the daemon so it re-reads the two shadow files after
# a range is appended -- systemd on Ubuntu and RedHat, OpenRC on Alpine. Kept per
# family just like :data:`STARTERS`, using the same unit/service names.
IDMAP_RESTARTERS: dict[str, str] = {
    "Ubuntu": f"systemctl restart {SERVICE_NAME}",
    "RedHat": f"systemctl restart {SERVICE_NAME}",
    "Alpine": f"rc-service {OPENRC_SERVICE_NAME} restart",
}


def is_ubuntu(host: Host) -> bool:
    """``when`` guard half: the host belongs to the ``"Ubuntu"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows so
    both deploy phases reach the same eligibility decision.
    """
    return host.family == "Ubuntu"


def is_redhat(host: Host) -> bool:
    """``when`` guard half: the host belongs to the ``"RedHat"`` OS family.

    The same static read of ``host.family``. Enterprise Linux is the family that
    needs the Copr repository, because no EL repository carries an ``incus``
    RPM of its own.
    """
    return host.family == "RedHat"


def is_alpine(host: Host) -> bool:
    """``when`` guard half: the host belongs to the ``"Alpine"`` OS family.

    The same static read of ``host.family``. Alpine is the family that elevates
    with doas rather than sudo and runs OpenRC rather than systemd.
    """
    return host.family == "Alpine"


def is_systemd_host(host: Host) -> bool:
    """``when`` guard: the host runs the ``incus`` systemd unit.

    Composes the two single-family guards whose packages ship
    ``/usr/lib/systemd/system/incus.service``, so it stays a stable
    module-level function reading only static inventory data. It is the guard on
    :func:`start_incus_systemd`; the Alpine counterpart is
    :func:`start_incus_openrc`.
    """
    return is_ubuntu(host) or is_redhat(host)


def is_supported(host: Host) -> bool:
    """``when`` guard: the host runs a family :data:`SUPPORTED_FAMILIES` covers.

    Composes the three single-family guards, so it still reads only static
    inventory data inside a stable module-level function. It matches
    :data:`PROVISIONERS` exactly: a host this predicate rejects is never
    provisioned, so it must not be asked to run ``incus`` either.
    """
    return is_ubuntu(host) or is_redhat(host) or is_alpine(host)


def install_incus_apt(host: Host) -> Generator[OperationRequest]:
    """Install the Incus daemon and client from the Ubuntu archive.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already carries both debs plans no change.
    The transaction writes the root-owned dpkg database, hence ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install Incus",
        packages=INCUS_PACKAGES,
        sudo=True,
        when=is_ubuntu,
    )


def ubuntu_codename(info: dict[str, Any], host_name: str) -> str:
    """The release codename a host's ``LinuxDistribution`` read reports.

    Ubuntu keys its vendor repositories by codename rather than by number:
    ``server.LinuxDistribution`` parses ``/etc/os-release`` into ``release_meta``,
    where Ubuntu carries ``VERSION_CODENAME`` (``jammy`` on 22.04, ``noble`` on
    24.04). A missing codename is raised instead of passed on as the empty suite it
    would become, because apt rejects a source file with no suite and the install
    then fails several requests later with a resolver message that names neither
    the repository nor the codename.
    """
    codename = (info.get("release_meta") or {}).get("VERSION_CODENAME")
    if not codename:
        raise ValueError(
            f"{host_name}: no VERSION_CODENAME in the distribution facts "
            f"(release_meta={info.get('release_meta')!r}); the Incus repository for "
            "pre-24.04 Ubuntu is keyed by Ubuntu release codename"
        )
    return str(codename)


def install_incus_apt_pre_noble(host: Host) -> Generator[StageItem, Any]:
    """Add the Zabbly Incus repository, then install both debs (pre-24.04 Ubuntu).

    The Ubuntu half the archive cannot serve: ``incus`` was never packaged for
    jammy, so :func:`install_incus_apt` has no candidate to resolve there. Two
    requests behind one barrier. The ``server.LinuxDistribution`` ``fact`` yields
    the codename that :data:`ZABBLY_URI` needs as its suite -- runtime data, which
    is why this deploy is driven by :func:`~reemote.run_waves` rather than
    :func:`~reemote.run` -- and ``apt.sources_file`` then writes
    ``/etc/apt/sources.list.d/zabbly-incus-stable.sources`` with its armored
    keyring at the URL ``signed_by``, refreshing the cache as it writes.

    Both requests stay ``when=is_ubuntu`` guards and both are idempotent on their
    own facts, so a host that already carries the repository and the debs -- which
    is every host once this has run -- plans no change. The suite is the host's own
    codename, and the three supported lanes publish a fetchable ``Release``, so an
    entry left on the host cannot break a later apt transaction.
    """
    info = yield fact(server.LinuxDistribution)
    codename = ubuntu_codename(info, host.name)
    yield op(
        apt.sources_file,
        name="Add the Incus repository",
        filename=ZABBLY_FILENAME,
        types=("deb",),
        uris=(ZABBLY_URI,),
        suites=(codename,),
        components=ZABBLY_COMPONENTS,
        signed_by=ZABBLY_KEY_URL,
        update_cache=True,
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        apt.packages,
        name="Install Incus",
        packages=INCUS_PACKAGES,
        sudo=True,
        when=is_ubuntu,
    )


def install_incus_dnf(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL and the EL9 Copr lane, then install both RPMs.

    The Enterprise Linux 9 half. Three requests in dependency order, all
    idempotent and all elevated: ``epel-release`` enables the repository the
    RPMs' dependencies come from, ``dnf.repo`` constructs
    ``/etc/yum.repos.d/neelc_incus.repo`` (rewritten only when ``DnfRepoFile``
    says the text differs), and ``dnf.packages`` then resolves ``incus`` and
    ``incus-client`` through it. The order matters inside the apply phase, where
    each step re-reads its facts after the previous one's commands ran: the
    install sees the repository file the step before it wrote.

    ``skip_if_unavailable`` confines a Copr outage to this repository: an enabled
    repo whose metadata cannot download makes dnf fail *every* later transaction
    on the host, which is far worse than one unresolvable package here (the
    ``fluentd`` role documents the same containment for its vendor tree).
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.repo,
        name="Add the Incus Copr repository",
        src=COPR_REPO_ID,
        baseurl=COPR_REPO_BASEURL_EL9,
        description="Incus for Enterprise Linux 9",
        gpgkey=COPR_REPO_GPGKEY,
        gpgcheck=True,
        repo_gpgcheck=False,
        skip_if_unavailable=True,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Install Incus",
        packages=INCUS_PACKAGES,
        sudo=True,
        when=is_redhat,
    )


def install_incus_dnf_el10(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL and the EL10 Copr lane, then install both RPMs.

    The Enterprise Linux 10 twin of :func:`install_incus_dnf`, identical except
    for the chroot the same Copr publishes under a different name for this major
    (:data:`COPR_REPO_BASEURL_EL10`). Kept as its own module-level deploy rather
    than a parameterised factory so the offline example harness can drain each
    one against a simulated host, and selected by
    :func:`_split_redhat_by_major` before any deploy is built -- ``host.family``
    reads ``"RedHat"`` on both majors, so no ``when`` guard can tell them apart.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.repo,
        name="Add the Incus Copr repository",
        src=COPR_REPO_ID,
        baseurl=COPR_REPO_BASEURL_EL10,
        description="Incus for Enterprise Linux 10",
        gpgkey=COPR_REPO_GPGKEY,
        gpgcheck=True,
        repo_gpgcheck=False,
        skip_if_unavailable=True,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Install Incus",
        packages=INCUS_PACKAGES,
        sudo=True,
        when=is_redhat,
    )


def install_incus_apk(host: Host) -> Generator[OperationRequest]:
    """Install the daemon, the client and the OpenRC scripts with ``apk``.

    The Alpine half, and the only family that elevates with ``doas`` -- the demo
    host ships no ``sudo`` binary at all. ``incus-openrc`` joins the tuple
    because it, not the daemon package, owns ``/etc/init.d/incusd``.
    ``apk.packages`` is idempotent on the installed-packages fact.
    """
    yield op(
        apk.packages,
        name="Install Incus",
        packages=ALPINE_PACKAGES,
        doas=True,
        when=is_alpine,
    )


def start_incus_systemd(host: Host) -> Generator[OperationRequest]:
    """Enable and start the ``incus`` unit -- the systemd families' step.

    The second pass for Ubuntu and RedHat. ``systemd.service`` reads the unit
    state before it acts, so a host whose package already enabled and started
    the daemon (the Ubuntu default) yields no command at all, and the request
    only fills the gap where a fresh RPM left the unit disabled.
    """
    yield op(
        systemd.service,
        name="Start the Incus service",
        service=SERVICE_NAME,
        running=True,
        enabled=True,
        sudo=True,
        when=is_systemd_host,
    )


def start_incus_openrc(host: Host) -> Generator[OperationRequest]:
    """Enable and start ``incusd`` -- the Alpine step, in OpenRC's grammar.

    ``openrc.service`` reads ``OpenrcStatus`` for the ``default`` runlevel, so a
    service the previous run already started plans no change, and elevates with
    ``doas`` like every other Alpine request in this module.
    """
    yield op(
        openrc.service,
        name="Start the Incus service",
        service=OPENRC_SERVICE_NAME,
        running=True,
        enabled=True,
        doas=True,
        when=is_alpine,
    )


# Each supported inventory family's install deploy and service deploy, plus the
# escalator its shell steps use. A family with no entry here is left alone
# entirely, which is what keeps an unsupported host from ever being connected.
# The RedHat entry is the EL9 install; EL10 hosts are routed to
# :func:`install_incus_dnf_el10` by the major-version split below. The Ubuntu entry
# is the 24.04-and-newer archive install; pre-noble hosts are routed to
# :func:`install_incus_apt_pre_noble` by the same kind of split.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_incus_apt,
    "RedHat": install_incus_dnf,
    "Alpine": install_incus_apk,
}

STARTERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": start_incus_systemd,
    "RedHat": start_incus_systemd,
    "Alpine": start_incus_openrc,
}

ESCALATORS: dict[str, dict[str, bool]] = {
    "Ubuntu": {"sudo": True},
    "RedHat": {"sudo": True},
    "Alpine": {"doas": True},
}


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
    """Build the parser shared by the incus examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def _login_user(entry: dict[str, Any]) -> str:
    """The SSH user an inventory entry connects as -- the one to grant."""
    return str(entry["connection"]["username"])


async def _run_shell(
    entries: list[dict[str, Any]], command: str, escalate: dict[str, bool]
) -> None:
    """Fan one elevated shell command out over ``entries`` and check it.

    Both shell steps share this shape. ``gather_action`` re-connects (each
    deploy closed its hosts) and closes them again when it finishes, so fresh
    ``Host`` objects are built here. An action's exit status is data, so a
    non-zero result is raised as a ``CommandError`` naming the host and the
    command; an unreachable host or a rejected credential still raises
    ``HostConnectionError`` / ``PrivilegeError`` from the fan-out itself.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=command, **escalate)
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, command, result["exit_status"], result["stderr"])


async def _init_daemon(entries: list[dict[str, Any]], family: str) -> None:
    """Seed uninitialized daemons: ``admin init --minimal``, or bridge-less.

    The probe is the gate, exactly as in ``examples/articles/incus``: a host
    whose daemon already lists a storage pool is skipped, so provisioning never
    re-seeds a configured daemon. The probe's own failure -- no daemon, no
    socket, no permission -- is what "not initialized" means here, and the fix
    is the same elevated ``--minimal`` preseed a first-time operator runs. A
    daemon that has not finished starting is not that failure, so
    :data:`INIT_PROBE_COMMAND` retries before it reports one.
    Except on a kernel that refuses bridge devices, where that preseed is
    impossible: ``--minimal`` builds ``incusbr0`` after the pool, dies there
    with "operation not supported", and leaves the profile unseeded. The same
    probe :func:`bridge_blocked` exports for the examples answers that second
    question here, and blocked hosts get :data:`POOL_CREATE_COMMAND` -- the
    network-less equivalent -- with the profile half completed by the step
    below.
    """
    escalate = ESCALATORS[family]
    hosts = [Host.from_inventory(entry) for entry in entries]
    probes = await gather_action(hosts, Shell, command=INIT_PROBE_COMMAND, **escalate)
    uninitialized = [
        entry
        for entry in entries
        if (result := probes[entry["host"]])["exit_status"] != 0
        or result["stdout"].strip() in ("", "[]")
    ]
    if not uninitialized:
        return
    bridge_hosts = [Host.from_inventory(entry) for entry in uninitialized]
    bridges = await gather_action(
        bridge_hosts, Shell, command=BRIDGE_PROBE_COMMAND, **escalate
    )
    bridge_ok = [
        entry for entry in uninitialized if bridges[entry["host"]]["exit_status"] == 0
    ]
    bridge_less = [
        entry for entry in uninitialized if bridges[entry["host"]]["exit_status"] != 0
    ]
    if bridge_ok:
        await _run_shell(bridge_ok, INIT_COMMAND, escalate)
    if bridge_less:
        await _run_shell(bridge_less, POOL_CREATE_COMMAND, escalate)


def _default_profile_command() -> str:
    """One elevated ``sh -c`` body that completes a half-run ``admin init``.

    Same carrier as the idmap step below: a compound script wrapped in
    ``sh -c`` so the :class:`reemote.Shell` action elevates the whole thing in
    one call. Both reads are probes -- a ``default`` profile with no disk device
    *and* an existing ``default`` pool must hold before the device is added -- so
    the step is a no-op on a healthy daemon and on one that has no pool at all.
    The disk test greps the profile's own YAML for ``type: disk`` rather than
    asking for a device called ``root``, so a differently named disk still counts
    and a nic-only profile still gets completed.
    """
    body = (
        f"if ! ({PROFILE_SHOW_COMMAND} 2>/dev/null | grep -q 'type: disk'); then "
        f"if {POOL_INFO_COMMAND} >/dev/null 2>&1; then "
        f"{PROFILE_ROOT_ADD_COMMAND}; fi; fi"
    )
    return f"sh -c {shlex.quote(body)}"


async def _ensure_default_profile(
    entries: list[dict[str, Any]], family: str
) -> None:
    """Seed the ``default`` profile's root device where ``admin init`` skipped it.

    ``incus admin init --minimal`` seeds pool, bridge and profile devices in
    that order, and a host whose kernel refuses bridge devices -- a demo guest
    with no ``bridge`` module, where even root's ``ip link add ... type
    bridge`` answers ``Operation not permitted`` -- stops at the second step
    with an empty profile. Every example that launches an instance then fails
    through no fault of its own. This step re-runs only the third half of the
    init, so a bridge-less host can offer instances (still not bridge
    networks; see :func:`bridge_blocked`). Idempotent like every step here: a
    profile that already carries a device changes nothing.
    """
    await _run_shell(entries, _default_profile_command(), ESCALATORS[family])


async def _grant_group(entries: list[dict[str, Any]], family: str) -> None:
    """Append the admin socket's group to each host's SSH login user.

    Grouped by login user so one ``usermod`` serves every host sharing it. The
    user comes from the inventory rather than ``$SUDO_USER`` because the same
    step runs under sudo on two families and doas on the third, and only the
    inventory name is correct in both; ``-aG`` appends, so re-running is a
    no-op. The group is resolved host-side from the first admin socket that
    exists rather than hardcoded to ``incus-admin``: Alpine binds its socket to
    ``incus`` and has no ``incus-admin``, so the systemd families' spelling
    exits 6 there. A host with no socket at all is an error -- the service
    barrier has just brought the daemon up, so one must exist.
    """
    escalate = ESCALATORS[family]
    by_user: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        by_user.setdefault(_login_user(entry), []).append(entry)
    for username, owned in by_user.items():
        body = (
            f"for s in {' '.join(ADMIN_SOCKETS)}; do "
            'if [ -S "$s" ]; then '
            f'usermod -aG "$(stat -c %G "$s")" {shlex.quote(username)}; exit $?; '
            "fi; "
            "done; "
            'echo "incus: no admin socket to resolve the group from" >&2; exit 1'
        )
        command = f"sh -c {shlex.quote(body)}"
        await _run_shell(owned, command, escalate)


def _idmap_command(family: str) -> str:
    """One elevated ``sh -c`` body that gives ``root`` a subid range, then restarts.

    Each shadow file gets a ``root:`` line only where it has none, and the daemon
    is restarted only when a line was actually written -- so a converged host
    runs the two ``grep`` reads, changes nothing and never bounces a running
    daemon. Each file changed this way is recorded in :data:`IDMAP_MARKER`, so
    teardown can distinguish a range this helper added from one that predated
    it. The body is a compound script, so it is wrapped in ``sh -c`` exactly
    as :class:`reemote.Script` wraps its own before the :class:`reemote.Shell`
    action elevates the whole thing with a single ``sudo``/``doas``.
    """
    pattern = shlex.quote(f"^{IDMAP_USER}:")
    line = shlex.quote(f"{IDMAP_USER}:{IDMAP_RANGE}")
    marker = shlex.quote(IDMAP_MARKER)
    restart = IDMAP_RESTARTERS[family]
    body = (
        "changed=0; "
        "for f in /etc/subuid /etc/subgid; do "
        f"if ! grep -q {pattern} \"$f\"; then "
        f"echo {line} >> \"$f\"; changed=1; "
        f"grep -qxF \"$f\" {marker} 2>/dev/null || echo \"$f\" >> {marker}; fi; "
        "done; "
        f"if [ \"$changed\" = 1 ]; then {restart}; fi"
    )
    return f"sh -c {shlex.quote(body)}"


async def _ensure_idmap(entries: list[dict[str, Any]], family: str) -> None:
    """Give the root user a subordinate-ID range so ``incus launch`` converges.

    The last step, after the daemon is installed, started and initialized. Incus
    runs its system daemon as root and builds each container's user namespace
    from root's ``/etc/subuid``/``/etc/subgid`` range; where that ``root:`` line
    is missing (a minimal EL10 host that only carries per-user ranges) every
    ``incus launch`` fails with "System doesn't have a functional idmap setup".
    This is the daemon's own prerequisite rather than a fact the ``incus`` module
    models, so -- like the ``admin init`` and admin-group grant ahead of it -- it
    rides an elevated ``Shell`` action: append a ``root:`` range to both shadow
    files and restart the daemon so it re-reads them. Idempotent in both halves,
    so a host that already has the range is left running untouched.
    """
    await _run_shell(entries, _idmap_command(family), ESCALATORS[family])


def _unmap_command() -> str:
    """One elevated ``sh -c`` body that drops the root subid lines again.

    Only files recorded in :data:`IDMAP_MARKER` by :func:`_idmap_command` are
    considered, and only the exact ``root:100000:65536`` line is removed from a
    file that still carries it, so a host that never carried it -- or whose
    ``root:`` range predated provisioning -- is left untouched. The marker is
    removed after processing. The filtered text is written back through the
    original file (``cat``) rather than moved over it, so the file keeps its
    inode, mode and ownership.
    """
    line = shlex.quote(f"{IDMAP_USER}:{IDMAP_RANGE}")
    marker = shlex.quote(IDMAP_MARKER)
    body = (
        f"if [ -f {marker} ]; then "
        "for f in /etc/subuid /etc/subgid; do "
        f"if grep -qxF \"$f\" {marker} && [ -f \"$f\" ] && grep -qxF {line} \"$f\"; then "
        f"grep -vxF {line} \"$f\" > \"$f.reemote-tmp\"; "
        "cat \"$f.reemote-tmp\" > \"$f\"; rm -f \"$f.reemote-tmp\"; fi; "
        "done; "
        f"rm -f {marker}; "
        "fi"
    )
    return f"sh -c {shlex.quote(body)}"


async def _remove_idmap(entries: list[dict[str, Any]], family: str) -> None:
    """Take back the ``root`` subordinate-ID lines the provisioner appended.

    The teardown mirror of :func:`_ensure_idmap`. The daemon is already stopped
    and the packages removed by the time this runs, so no restart is needed;
    only the exact lines the provisioning half recorded in :data:`IDMAP_MARKER`
    are dropped.
    """
    await _run_shell(entries, _unmap_command(), ESCALATORS[family])


async def _split_ubuntu_by_major(
    entries: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split Ubuntu inventory entries into ``(pre_noble, archive)`` by release major.

    The sibling of :func:`_split_redhat_by_major` for the other family whose lane
    depends on a release number: the Ubuntu archive carries ``incus`` only from
    :data:`UBUNTU_ARCHIVE_MAJOR`, and ``host.family`` reads ``"Ubuntu"`` on every
    release, so the choice cannot live in a ``when`` guard or in one request.
    ``server.LinuxDistribution`` is gathered once across the entries -- the hosts
    are built and closed here, since :func:`provision_incus` runs its own passes
    against the inventory afterwards -- and every entry whose ``major`` parses
    below :data:`UBUNTU_ARCHIVE_MAJOR` lands in the first list. A host whose major
    is missing or unparseable falls into the archive list, the lane the supported
    demo releases are all on.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        distros = await gather_fact(hosts, server.LinuxDistribution)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    pre_noble: list[dict[str, Any]] = []
    archive: list[dict[str, Any]] = []
    for entry in entries:
        major = (distros.get(entry["host"]) or {}).get("major")
        try:
            is_pre_noble = major is not None and int(major) < UBUNTU_ARCHIVE_MAJOR
        except (TypeError, ValueError):
            is_pre_noble = False
        (pre_noble if is_pre_noble else archive).append(entry)
    return pre_noble, archive


async def _split_redhat_by_major(
    entries: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split RedHat inventory entries into ``(el10, el9)`` by distro major.

    ``host.family`` is static inventory data and reads the same ``"RedHat"`` on
    EL9 and EL10, while the Copr publishes the two majors in chroots with
    different *names* -- no ``$releasever`` spelling reaches both, so the choice
    cannot live in one request or in a ``when`` guard. ``server.LinuxDistribution``
    is gathered once across the entries (the hosts are built and closed here,
    since ``provision_incus`` runs its own ``run`` passes against the inventory
    afterwards) and every entry whose ``major`` parses to ten or higher lands in
    the first list. A host whose major is missing or unparseable falls into the
    EL9 list, the historically published lane.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        distros = await gather_fact(hosts, server.LinuxDistribution)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    el10: list[dict[str, Any]] = []
    el9: list[dict[str, Any]] = []
    for entry in entries:
        major = (distros.get(entry["host"]) or {}).get("major")
        try:
            is_el10 = major is not None and int(major) >= 10
        except (TypeError, ValueError):
            is_el10 = False
        (el10 if is_el10 else el9).append(entry)
    return el10, el9


async def provision_incus(
    inventory: list[dict[str, Any]], *, reboot_if_needed: bool = False
) -> None:
    """Install, start and initialize Incus on every supported inventory host.

    The shared prerequisite every incus example assumes has already run. Scoped
    to :data:`SUPPORTED_FAMILIES`: the inventory is split by family
    before anything is contacted, so a host of another family is never
    materialized. Per supported family the barriers, in order, are:

    1. the install deploy (``apt``/``dnf``/``apk``; the RedHat one carries the
       EPEL and Copr repository steps), driven to completion by ``run``. The
       RedHat family is first split by distribution major through
       :func:`_split_redhat_by_major`, so an EL9 host gets the ``epel-9`` chroot
       and an EL10 host the ``rhel+epel-10`` one;
    2. the service deploy (:data:`STARTERS`), a separate ``run`` because a
       deploy's facts are read before any of its commands execute;
    3. with ``reboot_if_needed=True``, an Alpine host whose running kernel
       cannot create bridge devices while another installed kernel module tree
       carries the bridge module is recovered before initialization: the
       initramfs for that installed kernel is regenerated with ``mkinitfs
       <release>``, the host is rebooted, and the helper waits for SSH and a
       changed boot ID before loading ``modprobe bridge``. The gate is the
       bridge probe plus the module-tree check, so a capable host or a kernel
       that cannot gain bridge support by rebooting is left alone;
    4. the probe-gated ``incus admin init --minimal`` shell step -- or, on a
       host whose kernel refuses bridge devices, its pool-only stand-in
       (neither runs where the pool probe already sees a configured daemon);
    5. the half-init repair: the ``default`` profile's root device, added only
       where the init seeded a pool but never reached the profile;
    6. the ``usermod -aG`` grant of the admin socket's group that the examples'
       unprivileged fact reads need for socket access;
    7. the ``root`` subordinate-ID range (with a guarded daemon restart) that
       ``incus launch`` needs to build a container's user namespace.

    Returns nothing and prints nothing -- it is a pure helper; the caller (this
    module's ``main`` or the article harness) owns the output. With no supported
    host in the inventory this is a no-op. A non-zero shell exit or a failed
    transaction raises ``CommandError`` naming the host; an unreachable host or
    a rejected credential raises ``HostConnectionError`` / ``PrivilegeError``.
    """
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        if family == "RedHat":
            # The Copr names its EL9 and EL10 chroots differently, which the
            # single "RedHat" family value cannot express: pick the deploy per
            # distribution major, read control-side before any deploy is built.
            el10, el9 = await _split_redhat_by_major(entries)
            if el9:
                await run(el9, install_incus_dnf)
            if el10:
                await run(el10, install_incus_dnf_el10)
        elif family == "Ubuntu":
            # The archive stops carrying the debs below 24.04, so the pre-noble
            # hosts need the vendor repository instead -- and that deploy reads its
            # suite from a barrier, which a flat ``run`` cannot drive.
            pre_noble, archive = await _split_ubuntu_by_major(entries)
            if archive:
                await run(archive, install_incus_apt)
            if pre_noble:
                await run_waves(pre_noble, install_incus_apt_pre_noble)
        else:
            await run(entries, deploy)
        await run(entries, STARTERS[family])
        if reboot_if_needed and family == "Alpine":
            await _reboot_alpine_if_needed(entries)
        await _init_daemon(entries, family)
        await _ensure_default_profile(entries, family)
        await _grant_group(entries, family)
        await _ensure_idmap(entries, family)


# The daemon's initialized state: created by the provisioner's ``incus admin
# init --minimal``, owned by no package guarantee. Guarded on existence. A
# container that outlived the daemon keeps the tree busy from inside it and
# squats on the instance's cgroup path, so its monitor is killed unconditionally
# first -- an already-purged host has no tree left to guard on but still holds the
# orphan, which is what poisons the next launch; the ``[l]xc`` bracket stops the
# pattern from matching this very shell, whose command line also names the path.
# Then every mount under the tree (``guestapi``, ``shmounts`` and the per-instance
# ``devices`` bind mounts) is detached deepest-first (the ``sort -r``) before the
# delete; dropping umount's stderr keeps a host that never launched an instance a
# pure no-op delete. The daemon's bridge netdevs (``incusbr*``) live in the
# kernel rather than under the tree, so each one that is still a bridge link is
# deleted after the tree; the sysfs guard keeps the glob a no-op when none is
# left and prevents deleting a non-bridge interface that happens to match. A
# failed delete is recorded and exits non-zero so it surfaces as a CommandError
# instead of reporting the host clean with the link still there.
MONITOR_KILL_COMMAND = 'pkill -f "[l]xc monitor.*/var/lib/incus" || true'
DATA_CLEANUP_COMMAND = (
    "sh -c '"
    f"{MONITOR_KILL_COMMAND}; "
    "if [ -d /var/lib/incus ]; then "
    'findmnt -rno TARGET | grep "^/var/lib/incus" | sort -r '
    "| xargs -r -n1 umount -l 2>/dev/null; "
    "rm -rf /var/lib/incus; fi; "
    "rc=0; "
    "for b in /sys/class/net/incusbr*; do "
    '[ -d "$b/bridge" ] || continue; '
    'if ! ip link delete "${b##*/}"; then rc=1; fi; '
    "done; exit \"$rc\"'"
)


def unstart_systemd(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the ``incus`` unit the starter pass enabled."""
    yield op(
        systemd.service,
        name="Stop and disable Incus",
        service=SERVICE_NAME,
        running=False,
        enabled=False,
        sudo=True,
    )


def unstart_openrc(host: Host) -> Generator[OperationRequest]:
    """Alpine's mirror: stop and del the ``incusd`` OpenRC service."""
    yield op(
        openrc.service,
        name="Stop and disable Incus",
        service=OPENRC_SERVICE_NAME,
        running=False,
        enabled=False,
        doas=True,
    )


def remove_incus_apt(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: purge the daemon and client debs, then the Zabbly repo file.

    The archive hosts never wrote a vendor repository, so the
    ``apt.sources_file`` removal is a no-op there; on a pre-noble host it takes
    back the deb822 sources file and the keyring URL ``signed_by`` installed,
    both gated on existence and without fetching. The purge runs first so apt
    still has the repository configured if package removal needs it.
    """
    yield op(
        apt.packages,
        name="Remove Incus",
        packages=INCUS_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )
    yield op(
        apt.sources_file,
        name="Remove the Incus repository",
        filename=ZABBLY_FILENAME,
        signed_by=ZABBLY_KEY_URL,
        present=False,
        update_cache=True,
        sudo=True,
    )


def remove_incus_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: remove the RPMs, then the Copr file.

    One ``dnf.packages`` request for the daemon and client, then ``dnf.repo``
    with ``present=False`` takes back ``/etc/yum.repos.d/neelc_incus.repo`` --
    the residue item issue #107 lists. Both fact-gated, both elevated. The
    shared ``epel-release`` package is deliberately left in place: it is a
    distribution repository package other tools rely on, and the deploy installs
    it only when absent.
    """
    yield op(
        dnf.packages,
        name="Remove Incus",
        packages=INCUS_PACKAGES,
        present=False,
        sudo=True,
    )
    yield op(
        dnf.repo,
        name="Remove the Incus Copr repository",
        src=COPR_REPO_ID,
        present=False,
        sudo=True,
    )


def remove_incus_apk(host: Host) -> Generator[OperationRequest]:
    """Alpine: delete all three apks, the OpenRC scripts included."""
    yield op(
        apk.packages,
        name="Remove Incus",
        packages=ALPINE_PACKAGES,
        present=False,
        doas=True,
    )


# Per family: package teardown and the service-units deploy that must precede
# it, keyed exactly like the provisioner's tables.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_incus_apt,
    "RedHat": remove_incus_dnf,
    "Alpine": remove_incus_apk,
}

STOPPERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": unstart_systemd,
    "RedHat": unstart_systemd,
    "Alpine": unstart_openrc,
}


async def _revoke_group(entries: list[dict[str, Any]], family: str) -> None:
    """Drop each host's SSH login user out of the admin group again.

    The mirror of ``_grant_group``: grouped by login user so one revoke serves
    every host sharing it, escalated the family's own way. The group is read
    off the surviving admin socket exactly as the grant read it -- Alpine's is
    ``incus``, not ``incus-admin`` -- falling back to :data:`ADMIN_GROUP` where
    no socket is left to stat (a teardown after an already-removed package is a
    no-op there, because the fallback name has no membership to undo either).
    The command is ``gpasswd -d`` rather than ``usermod -rG``, the form
    ``examples/roles/docker.py`` already uses, because shadow-utils only grew
    ``-r`` after 4.8.1 -- Ubuntu 22.04's ``usermod`` answers ``invalid option
    -- 'r'`` and exits 2, the same usage failure that is indistinguishable from
    "not a member". The guard therefore tests *membership* (``id -nG``) instead
    of the group's existence, so a host whose user was never granted sends
    nothing and a host that was gets a real removal.
    """
    escalate = ESCALATORS[family]
    by_user: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        by_user.setdefault(_login_user(entry), []).append(entry)
    for username, owned in by_user.items():
        quoted = shlex.quote(username)
        body = (
            'grp=""; '
            f"for s in {' '.join(ADMIN_SOCKETS)}; do "
            'if [ -S "$s" ]; then grp=$(stat -c %G "$s"); break; fi; '
            "done; "
            f"grp=${{grp:-{ADMIN_GROUP}}}; "
            f"if id -nG {quoted} 2>/dev/null | grep -qw \"$grp\"; then "
            f'gpasswd -d {quoted} "$grp"; fi'
        )
        command = f"sh -c {shlex.quote(body)}"
        await _run_shell(owned, command, escalate)


async def deprovision_incus(inventory: list[dict[str, Any]]) -> None:
    """Tear the Incus stack back down on every supported inventory host.

    The mirror of ``provision_incus`` in reverse: revoke the group grant, stop
    and disable the service, remove the family's packages and vendor repo file,
    drop the root subid lines it recorded, then the guarded daemon-data cleanup
    including any leftover ``incusbr*`` kernel bridge links. Unknown families are
    never contacted.
    Instances are example residue and are deleted by each example's own restore
    pass, never here. Same error contract as the provisioner: typed
    transport/escalation/transaction errors naming the host.
    """
    for family, stop_deploy in STOPPERS.items():  # same family keys as DEPROVISIONERS
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        await _revoke_group(entries, family)
        await run(entries, stop_deploy)
        await run(entries, DEPROVISIONERS[family])

    for family, flags in ESCALATORS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        await _remove_idmap(entries, family)
        await _run_shell(entries, DATA_CLEANUP_COMMAND, flags)


# Asked the way Incus will ask it later: can this kernel create a bridge
# netdev at all? The probe makes one and deletes it again, so a capable host
# ends exactly where it began and an incapable one never gets past the
# refusal -- which, on the bridge-less demo guest, arrives as ``Operation not
# permitted`` even for root, with no ``bridge`` module to load. The interface
# name stays within Linux's 15-character IFNAMSIZ limit (16 with NUL); a longer
# name is itself rejected by the kernel as an invalid attribute, which would
# make every capable host look bridge-blocked.
BRIDGE_PROBE_COMMAND = (
    "sh -c 'ip link add reemote-brprobe type bridge"
    " && ip link delete reemote-brprobe'"
)

# Reboot sequencing for the optional Alpine kernel recovery. ``mkinitfs`` with
# no kernel argument builds an initramfs for ``uname -r`` -- the old running
# kernel after an in-place ``linux-virt`` upgrade -- so the helper first reads
# the installed kernel release whose module tree carries ``bridge.ko*`` and
# passes that release explicitly. ``BRIDGE_REBOOT_KERNEL_COMMAND`` prints that
# release, or nothing when the running module tree already carries bridge (or
# no other tree does), which is the capability gate.
BOOT_ID_COMMAND = "cat /proc/sys/kernel/random/boot_id"
REBOOT_COMMAND = "reboot"
REBOOT_TIMEOUT = 300.0
REBOOT_RETRY = 5.0
BRIDGE_REBOOT_KERNEL_COMMAND = (
    "sh -c 'running=$(uname -r); "
    "has_running=no; "
    'for m in /lib/modules/"$running"/kernel/net/bridge/bridge.ko*; do '
    '[ -e "$m" ] && has_running=yes; done; '
    "target=; "
    'if [ "$has_running" = no ]; then '
    "for m in /lib/modules/*/kernel/net/bridge/bridge.ko*; do "
    '[ -e "$m" ] || continue; '
    'd=$(dirname "$m"); k=${d#/lib/modules/}; '
    "k=${k%/kernel/net/bridge}; "
    'if [ "$k" != "$running" ]; then target=$k; break; fi; done; fi; '
    "printf %s \"$target\"'"
)


async def bridge_blocked(inventory: list[dict[str, Any]]) -> dict[str, str]:
    """``{host: reason}`` for supported hosts that cannot create bridge networks.

    An ``incus network create`` of the default bridge type -- and the
    ``incusbr0`` a bridge-attached NIC needs -- is impossible on a kernel that
    refuses bridge devices, so examples that manage one would fail there for
    host reasons rather than example ones. Each family's probe rides its own
    escalator exactly like the provisioning shell steps, and a non-zero exit
    becomes the skip reason, carrying the probe's first stderr line.
    """
    blocked: dict[str, str] = {}
    for family in PROVISIONERS:
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        hosts = [Host.from_inventory(entry) for entry in entries]
        try:
            results = await gather_action(
                hosts, Shell, command=BRIDGE_PROBE_COMMAND, **ESCALATORS[family]
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for entry in entries:
            result = results[entry["host"]]
            if result["exit_status"] != 0:
                first = (result["stderr"] or "").strip().splitlines()
                detail = first[0] if first else f"exit {result['exit_status']}"
                blocked[entry["host"]] = f"no bridge support in the kernel ({detail})"
    return blocked


async def _wait_for_new_boot(
    entries: list[dict[str, Any]], old_boot_ids: dict[str, str]
) -> None:
    """Wait until every rebooted host reports a different boot ID."""
    remaining = set(old_boot_ids)
    async with asyncio.timeout(REBOOT_TIMEOUT):
        while remaining:
            pending = [entry for entry in entries if entry["host"] in remaining]
            hosts = [Host.from_inventory(entry) for entry in pending]
            try:
                results = await gather_action(hosts, Shell, command=BOOT_ID_COMMAND)
            except HostConnectionError:
                await asyncio.sleep(REBOOT_RETRY)
                continue
            finally:
                await asyncio.gather(*(host.aclose() for host in hosts))
            for entry in pending:
                name = entry["host"]
                result = results.get(name)
                if (
                    result is not None
                    and result["exit_status"] == 0
                    and result["stdout"].strip() != old_boot_ids[name]
                ):
                    remaining.discard(name)
            if remaining:
                await asyncio.sleep(REBOOT_RETRY)


async def _reboot_alpine_if_needed(entries: list[dict[str, Any]]) -> None:
    """Reboot Alpine hosts whose running kernel lacks a bridge module it has installed.

    Capability-gated at two points: the host must already have failed the
    bridge probe, and a different installed ``/lib/modules`` tree must carry
    ``bridge.ko*`` while the running tree does not (see
    :data:`BRIDGE_REBOOT_KERNEL_COMMAND`). Only then is the installed kernel's
    initramfs regenerated explicitly -- bare ``mkinitfs`` would target the old
    running kernel -- before the reboot, after which the helper waits for SSH
    and a changed boot ID and loads ``modprobe bridge``. A host that simply has
    no bridge module anywhere is left for the bridge-less provisioning lane.
    """
    if not entries:
        return
    blocked = await bridge_blocked(entries)
    candidates = [entry for entry in entries if entry["host"] in blocked]
    if not candidates:
        return
    escalate = ESCALATORS["Alpine"]
    hosts = [Host.from_inventory(entry) for entry in candidates]
    try:
        probes = await gather_action(
            hosts, Shell, command=BRIDGE_REBOOT_KERNEL_COMMAND, **escalate
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    kernels: dict[str, str] = {}
    for entry in candidates:
        result = probes[entry["host"]]
        kernel = result["stdout"].strip()
        if result["exit_status"] == 0 and kernel:
            kernels[entry["host"]] = kernel
    reboot_entries = [entry for entry in candidates if entry["host"] in kernels]
    if not reboot_entries:
        return
    by_kernel: dict[str, list[dict[str, Any]]] = {}
    for entry in reboot_entries:
        by_kernel.setdefault(kernels[entry["host"]], []).append(entry)
    for kernel, group in by_kernel.items():
        await _run_shell(group, f"mkinitfs {shlex.quote(kernel)}", escalate)
    boot_hosts = [Host.from_inventory(entry) for entry in reboot_entries]
    try:
        ids = await gather_action(boot_hosts, Shell, command=BOOT_ID_COMMAND)
    finally:
        await asyncio.gather(*(host.aclose() for host in boot_hosts))
    old_boot_ids = {
        entry["host"]: ids[entry["host"]]["stdout"].strip()
        for entry in reboot_entries
    }
    reboot_hosts = [Host.from_inventory(entry) for entry in reboot_entries]
    try:
        try:
            results = await gather_action(
                reboot_hosts, Shell, command=REBOOT_COMMAND, **escalate
            )
        except HostConnectionError:
            results = {}
        for name, result in results.items():
            if result["exit_status"] not in (0, None):
                raise CommandError(
                    name, REBOOT_COMMAND, result["exit_status"], result["stderr"]
                )
    finally:
        await asyncio.gather(*(host.aclose() for host in reboot_hosts))
    wait_hosts = [Host.from_inventory(entry) for entry in reboot_entries]
    try:
        await gather_action(
            wait_hosts,
            WaitForConnection,
            timeout=REBOOT_TIMEOUT,
            retry=REBOOT_RETRY,
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in wait_hosts))
    await _wait_for_new_boot(reboot_entries, old_boot_ids)
    await _run_shell(reboot_entries, "modprobe bridge", escalate)


def drop_blocked(
    inventory: list[dict[str, Any]], blocked: dict[str, str]
) -> list[dict[str, Any]]:
    """Print one ``== Skipped`` line per blocked host and return the survivors.

    The corpus's capability-gate report shape: a blocked host is announced, not
    failed, and the run proceeds on the hosts that can carry it.
    """
    survivors: list[dict[str, Any]] = []
    for entry in inventory:
        reason = blocked.get(entry["host"])
        if reason is None:
            survivors.append(entry)
        else:
            print(f"== Skipped ({entry['host']}): {reason} ==")
    return survivors


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether incus should be present (True) or absent (False)",
    )
    parser.add_argument(
        "--reboot-if-needed",
        action="store_true",
        help=(
            "reboot Alpine hosts whose running kernel lacks a bridge module"
            " present in another installed kernel module tree"
        ),
    )
    args = parser.parse_args(argv)
    if args.reboot_if_needed and not args.present:
        parser.error("--reboot-if-needed requires --present True")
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} incus on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_incus(inventory, reboot_if_needed=args.reboot_if_needed)
        else:
            await deprovision_incus(inventory)
    except (
        CommandError,
        ConnectionTimeoutError,
        HostConnectionError,
        PrivilegeError,
        TimeoutError,
    ) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== Incus ready (the daemon is up, initialized and socket-accessible) ==")
    else:
        print("== incus removed (Incus packages, configuration and state cleaned) ==")


if __name__ == "__main__":
    asyncio.run(main())
