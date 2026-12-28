# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Incus on supported Linux families.

This is the wave form of ``examples/modules/incus/provision_incus.py``. Each
host streams its own install/deprovision sequence, so ``run_waves`` applies the
family's package and repository requests before pulling the follow-up shell
actions that initialize the daemon, complete the default profile, grant the
admin socket group and add root's subordinate-ID range. The release-dependent
lanes (Ubuntu pre-24.04's Zabbly repository and RedHat's EL9/EL10 Copr chroot)
open with a ``server.LinuxDistribution`` fact barrier, because ``host.family``
reads the same value on every release within a family.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``. A host outside those
families returns before its first yield and is never contacted.

``reboot_if_needed`` (install only, Alpine only) opts into the
capability-gated kernel recovery: only a host whose bridge probe fails while a
different installed kernel module tree carries ``bridge.ko*`` is rebooted,
after regenerating that installed kernel's initramfs with ``mkinitfs
<release>``.
"""

import asyncio
import shlex
import time
from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell, WaitForConnection
from reemote.core import op
from reemote.hosts import CommandError, Host, HostConnectionError
from reemote.modules import apk, apt, dnf, openrc, server, systemd
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act, control, fact
from reemote.utilities import epel_repo_configured

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: The daemon and the client, spelled identically in the Ubuntu archive, the
#: Copr repository Enterprise Linux uses and Alpine's community repository.
INCUS_PACKAGES = ("incus", "incus-client")

#: Alpine additionally needs the package that ships ``/etc/init.d/incusd``.
ALPINE_PACKAGES = ("incus", "incus-client", "incus-openrc")

#: First Ubuntu release whose archive carries the ``incus`` debs.
UBUNTU_ARCHIVE_MAJOR = 24

#: The Incus project's documented route for Ubuntu releases the archive does
#: not cover; a URL ``signed_by`` is fetched control-side as an armored keyring.
ZABBLY_FILENAME = "zabbly-incus-stable"
ZABBLY_URI = "https://pkgs.zabbly.com/incus/stable"
ZABBLY_COMPONENTS = ("main",)
ZABBLY_KEY_URL = "https://pkgs.zabbly.com/key.asc"

#: EPEL supplies the dependencies the Incus RPMs rely on.
EPEL_PACKAGES = ("epel-release",)

#: The Copr Incus maintains for Enterprise Linux, published under two chroot
#: names: ``epel-9`` and ``rhel+epel-10``.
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

#: The service names per init system -- systemd for Ubuntu and RedHat, OpenRC
#: for Alpine, whose ``incus-openrc`` package ships ``/etc/init.d/incusd``.
SERVICE_NAME = "incus"
OPENRC_SERVICE_NAME = "incusd"

#: The systemd families' admin socket group; Alpine binds the socket to
#: ``incus`` instead, so the grant resolves the group from the socket itself
#: and this name is only the teardown fallback once no socket survives.
ADMIN_GROUP = "incus-admin"

#: The admin socket locations per packaging, tried in order.
ADMIN_SOCKETS = ("/run/incus/unix.socket", "/var/lib/incus/unix.socket")

#: The init probe retries because ``rc-service incusd start`` answers before
#: the daemon has built its state directory.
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

#: The pool-only stand-in for ``--minimal`` on a kernel that refuses bridge
#: devices: ``--minimal`` creates the pool first and dies at the bridge.
POOL_CREATE_COMMAND = "incus storage create default dir"

#: The completion step for a half-seeded daemon: adds the ``default`` profile's
#: root disk device only where the profile has none and a ``default`` pool
#: exists.
PROFILE_SHOW_COMMAND = "incus profile show default"
POOL_INFO_COMMAND = "incus storage info default"
PROFILE_ROOT_ADD_COMMAND = (
    "incus profile device add default root disk pool=default path=/"
)

#: The subordinate-ID range the root-run Incus daemon needs for container user
#: namespaces; the marker records which shadow files the helper appended to so
#: teardown removes only its own lines.
IDMAP_USER = "root"
IDMAP_RANGE = "100000:65536"
IDMAP_MARKER = "/var/lib/reemote-incus-idmap"
IDMAP_RESTARTERS: dict[str, str] = {
    "Ubuntu": f"systemctl restart {SERVICE_NAME}",
    "RedHat": f"systemctl restart {SERVICE_NAME}",
    "Alpine": f"rc-service {OPENRC_SERVICE_NAME} restart",
}

#: Each supported family's shell escalator; Alpine ships no sudo.
ESCALATORS: dict[str, dict[str, bool]] = {
    "Ubuntu": {"sudo": True},
    "RedHat": {"sudo": True},
    "Alpine": {"doas": True},
}

#: Asked the way Incus will ask it later: can this kernel create a bridge
#: netdev at all? The probe makes one and deletes it again.
BRIDGE_PROBE_COMMAND = (
    "sh -c 'ip link add reemote-brprobe type bridge"
    " && ip link delete reemote-brprobe'"
)

#: Teardown of the daemon's state tree and leftover ``incusbr*`` bridge links.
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

#: Reboot sequencing for the optional Alpine kernel recovery. ``mkinitfs``
#: without a kernel argument targets ``uname -r`` (the old running kernel), so
#: the helper first reads the installed kernel release whose module tree
#: carries ``bridge.ko*`` and passes that release explicitly.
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


class IncusProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["incus.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether Incus should be installed (``True``) or removed (``False``).
    present: bool = True

    #: Alpine install only: reboot a bridge-blocked host whose installed
    #: kernel module tree carries the bridge module the running kernel lacks.
    reboot_if_needed: bool = False


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def _login_user(host: Host) -> str:
    """The SSH login user from the host's inventory connection -- the one to grant."""
    connection = host.connection or {}
    username = connection.get("username") or connection.get("user")
    if not username:
        raise ValueError(
            f"{host.name}: no connection username in the inventory entry"
        )
    return str(username)


def _ubuntu_codename(info: dict[str, Any], host_name: str) -> str:
    """The Ubuntu release codename a host's ``LinuxDistribution`` read reports."""
    codename = (info.get("release_meta") or {}).get("VERSION_CODENAME")
    if not codename:
        raise ValueError(
            f"{host_name}: no VERSION_CODENAME in the distribution facts "
            f"(release_meta={info.get('release_meta')!r}); the Incus repository for "
            "pre-24.04 Ubuntu is keyed by Ubuntu release codename"
        )
    return str(codename)


def _is_pre_noble(info: dict[str, Any]) -> bool:
    """Whether a ``LinuxDistribution`` read is Ubuntu older than 24.04."""
    major = info.get("major")
    try:
        return major is not None and int(major) < UBUNTU_ARCHIVE_MAJOR
    except (TypeError, ValueError):
        return False


def _is_el10(info: dict[str, Any]) -> bool:
    """Whether a ``LinuxDistribution`` read is Enterprise Linux 10 or newer."""
    major = info.get("major")
    try:
        return major is not None and int(major) >= 10
    except (TypeError, ValueError):
        return False


def _default_profile_command() -> str:
    """One elevated ``sh -c`` body that completes a half-run ``admin init``."""
    body = (
        f"if ! ({PROFILE_SHOW_COMMAND} 2>/dev/null | grep -q 'type: disk'); then "
        f"if {POOL_INFO_COMMAND} >/dev/null 2>&1; then "
        f"{PROFILE_ROOT_ADD_COMMAND}; fi; fi"
    )
    return f"sh -c {shlex.quote(body)}"


def _grant_group_command(username: str) -> str:
    """One elevated ``sh -c`` body appending the admin socket's group to ``username``."""
    quoted = shlex.quote(username)
    body = (
        f"for s in {' '.join(ADMIN_SOCKETS)}; do "
        'if [ -S "$s" ]; then '
        f'usermod -aG "$(stat -c %G "$s")" {quoted}; exit $?; '
        "fi; "
        "done; "
        'echo "incus: no admin socket to resolve the group from" >&2; exit 1'
    )
    return f"sh -c {shlex.quote(body)}"


def _revoke_group_command(username: str) -> str:
    """One elevated ``sh -c`` body dropping ``username`` from the admin group again."""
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
    return f"sh -c {shlex.quote(body)}"


def _idmap_command(family: str) -> str:
    """One elevated ``sh -c`` body that gives ``root`` a subid range, then restarts."""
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


def _unmap_command() -> str:
    """One elevated ``sh -c`` body that drops the root subid lines again."""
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


async def _reboot_host(host: Host, family: str) -> Result | None:
    """Run the reboot; a dropped connection is the expected outcome, not an error."""
    try:
        return await Shell.process(host, command=REBOOT_COMMAND, **ESCALATORS[family])
    except HostConnectionError:
        return None


def _now() -> float:
    """Monotonic clock used by the boot-ID poll (patchable in tests)."""
    return time.monotonic()


async def _sleep(seconds: float) -> None:
    """Pause between boot-ID polls (patchable in tests)."""
    await asyncio.sleep(seconds)


async def _wait_for_new_boot(host: Host, old_boot_id: str) -> None:
    """Poll the host's boot ID until it differs from the pre-reboot value."""
    deadline = _now() + REBOOT_TIMEOUT
    while True:
        try:
            result = await Shell.process(host, command=BOOT_ID_COMMAND)
        except HostConnectionError:
            result = None
        if (
            result is not None
            and result["exit_status"] == 0
            and result["stdout"].strip() != old_boot_id
        ):
            return
        if _now() >= deadline:
            raise TimeoutError(
                f"{host.name}: boot ID did not change within "
                f"{REBOOT_TIMEOUT} seconds of reboot"
            )
        await _sleep(REBOOT_RETRY)


def _reboot_alpine_if_needed(host: Host) -> Generator[StageItem, Any]:
    """Reboot an Alpine host whose running kernel lacks a bridge module it has installed.

    Capability-gated at two points: the host must already have failed the
    bridge probe, and a different installed ``/lib/modules`` tree must carry
    ``bridge.ko*`` while the running tree does not. Only then is the installed
    kernel's initramfs regenerated explicitly before the reboot, after which
    the stream waits for SSH and a changed boot ID and loads ``modprobe
    bridge``. A host that simply has no bridge module anywhere is left for the
    bridge-less provisioning lane.
    """
    escalate = ESCALATORS["Alpine"]
    bridge = yield act(
        Shell,
        command=BRIDGE_PROBE_COMMAND,
        name="Probe bridge support before reboot",
        **escalate,
    )
    if bridge["exit_status"] == 0:
        return
    probe = yield act(
        Shell,
        command=BRIDGE_REBOOT_KERNEL_COMMAND,
        name="Find an installed kernel with the bridge module",
        **escalate,
    )
    kernel = probe["stdout"].strip()
    if probe["exit_status"] != 0 or not kernel:
        return
    mkinitfs = f"mkinitfs {shlex.quote(kernel)}"
    result = yield act(
        Shell,
        command=mkinitfs,
        name="Rebuild the installed kernel initramfs",
        **escalate,
    )
    _check(host, mkinitfs, result)
    boot = yield act(Shell, command=BOOT_ID_COMMAND, name="Read the current boot ID")
    old_boot_id = boot["stdout"].strip()
    reboot = yield control(_reboot_host, host, "Alpine", name="Reboot the host")
    if reboot is not None and reboot["exit_status"] not in (0, None):
        raise CommandError(
            host.name, REBOOT_COMMAND, reboot["exit_status"], reboot["stderr"]
        )
    yield act(
        WaitForConnection,
        timeout=REBOOT_TIMEOUT,
        retry=REBOOT_RETRY,
        name="Wait for the host to reconnect",
    )
    yield control(
        _wait_for_new_boot,
        host,
        old_boot_id,
        name="Wait for a new boot ID",
    )
    modprobe = "modprobe bridge"
    result = yield act(
        Shell,
        command=modprobe,
        name="Load the bridge module",
        **escalate,
    )
    _check(host, modprobe, result)


def provision(v: VarsSet[IncusProvisionVars]) -> Deploy:
    """Install or remove Incus on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`IncusProvisionVars` per
            host (``resolve_vars(IncusProvisionVars, "incus.provision",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        family = host.family
        if family not in SUPPORTED_FAMILIES:
            return
        hv = v.for_host(host)
        escalate = ESCALATORS[family]

        if hv.present:
            if family == "Ubuntu":
                info = yield fact(
                    server.LinuxDistribution,
                    name="Read Linux distribution",
                )
                if _is_pre_noble(info):
                    codename = _ubuntu_codename(info, host.name)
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
                    )
                yield op(
                    apt.packages,
                    name="Install Incus",
                    packages=INCUS_PACKAGES,
                    sudo=True,
                )
                yield op(
                    systemd.service,
                    name="Start the Incus service",
                    service=SERVICE_NAME,
                    running=True,
                    enabled=True,
                    sudo=True,
                )
            elif family == "RedHat":
                info = yield fact(
                    server.LinuxDistribution,
                    name="Read Linux distribution",
                )
                is_el10 = _is_el10(info)
                repos = yield fact(
                    dnf.DnfRepositories,
                    name="Read configured DNF repositories",
                )
                if not epel_repo_configured(repos):
                    yield op(
                        dnf.packages,
                        name="Install EPEL repository",
                        packages=EPEL_PACKAGES,
                        sudo=True,
                    )
                yield op(
                    dnf.repo,
                    name="Add the Incus Copr repository",
                    src=COPR_REPO_ID,
                    baseurl=(
                        COPR_REPO_BASEURL_EL10 if is_el10 else COPR_REPO_BASEURL_EL9
                    ),
                    description=(
                        "Incus for Enterprise Linux 10"
                        if is_el10
                        else "Incus for Enterprise Linux 9"
                    ),
                    gpgkey=COPR_REPO_GPGKEY,
                    gpgcheck=True,
                    repo_gpgcheck=False,
                    skip_if_unavailable=True,
                    sudo=True,
                )
                yield op(
                    dnf.packages,
                    name="Install Incus",
                    packages=INCUS_PACKAGES,
                    sudo=True,
                )
                yield op(
                    systemd.service,
                    name="Start the Incus service",
                    service=SERVICE_NAME,
                    running=True,
                    enabled=True,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install Incus",
                    packages=ALPINE_PACKAGES,
                    doas=True,
                )
                yield op(
                    openrc.service,
                    name="Start the Incus service",
                    service=OPENRC_SERVICE_NAME,
                    running=True,
                    enabled=True,
                    doas=True,
                )
                if hv.reboot_if_needed:
                    yield from _reboot_alpine_if_needed(host)

            # Seed an uninitialized daemon: admin init --minimal where the
            # kernel can create a bridge, or the pool-only stand-in where it
            # cannot. An initialized daemon (non-empty storage list) is skipped.
            probe = yield act(
                Shell,
                command=INIT_PROBE_COMMAND,
                name="Probe the Incus daemon",
                **escalate,
            )
            if probe["exit_status"] != 0 or probe["stdout"].strip() in ("", "[]"):
                bridge = yield act(
                    Shell,
                    command=BRIDGE_PROBE_COMMAND,
                    name="Probe bridge support",
                    **escalate,
                )
                if bridge["exit_status"] == 0:
                    command, name = INIT_COMMAND, "Initialize the Incus daemon"
                else:
                    command = POOL_CREATE_COMMAND
                    name = "Create the default storage pool"
                result = yield act(Shell, command=command, name=name, **escalate)
                _check(host, command, result)

            # Complete a half-seeded default profile (root disk device).
            command = _default_profile_command()
            result = yield act(
                Shell,
                command=command,
                name="Ensure the default profile root device",
                **escalate,
            )
            _check(host, command, result)

            # Grant the admin socket's own group to the inventory login user.
            username = _login_user(host)
            command = _grant_group_command(username)
            result = yield act(
                Shell,
                command=command,
                name="Grant the admin socket group to the login user",
                **escalate,
            )
            _check(host, command, result)

            # Give root a subordinate-ID range and restart the daemon only
            # when a line was actually appended.
            command = _idmap_command(family)
            result = yield act(
                Shell,
                command=command,
                name="Give root a subordinate-ID range",
                **escalate,
            )
            _check(host, command, result)
            return

        # Deprovision: revoke the group grant first, then stop and disable the
        # service, remove the family's packages and vendor repo file, drop the
        # recorded subid lines, and finally remove the state tree and any
        # leftover incusbr* bridge links.
        username = _login_user(host)
        command = _revoke_group_command(username)
        result = yield act(
            Shell,
            command=command,
            name="Revoke the admin socket group from the login user",
            **escalate,
        )
        _check(host, command, result)

        if family == "Ubuntu":
            yield op(
                systemd.service,
                name="Stop and disable Incus",
                service=SERVICE_NAME,
                running=False,
                enabled=False,
                sudo=True,
            )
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
        elif family == "RedHat":
            yield op(
                systemd.service,
                name="Stop and disable Incus",
                service=SERVICE_NAME,
                running=False,
                enabled=False,
                sudo=True,
            )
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
        else:
            yield op(
                openrc.service,
                name="Stop and disable Incus",
                service=OPENRC_SERVICE_NAME,
                running=False,
                enabled=False,
                doas=True,
            )
            yield op(
                apk.packages,
                name="Remove Incus",
                packages=ALPINE_PACKAGES,
                present=False,
                doas=True,
            )

        command = _unmap_command()
        result = yield act(
            Shell,
            command=command,
            name="Remove the root subordinate-ID range",
            **escalate,
        )
        _check(host, command, result)
        result = yield act(
            Shell,
            command=DATA_CLEANUP_COMMAND,
            name="Remove the Incus state and bridge links",
            **escalate,
        )
        _check(host, DATA_CLEANUP_COMMAND, result)

    return deploy


__all__ = ["IncusProvisionVars", "provision"]
