# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``ssh_chroot_jail`` role.

The role is library code now, so it is imported (``from reemote.roles import
ssh_chroot_jail``) and replayed against ``SimulatedHost`` through the real wave
driver: ``run_waves(inventory, ssh_chroot_jail(v), host_factory=...)``. Ansible's
run -- a play of five task groups, four ``mknod`` items, a 33-item binary loop,
two templates, an ``include_tasks`` of one account and four handlers -- is one
per-host generator here, and the reads that play took between tasks are barriers
inside it.

Five assertions carry the migration's claims:

* **convergence** -- run the role, then run it again against the same persistent
  hosts, and the second pass reports no change anywhere, notifies no handler and
  asks for no shell at all. The four ``creates:`` gates converge because
  :class:`~reemote.modules.files.DirectoryEntries` sees the planted device nodes
  (deviation D2), the copies because ``files.copy`` sha1-compares source and
  target (D6), the ``sshd_config`` block because the transform is a fixpoint
  (D5).
* **the ``creates:`` gate** -- a host whose ``<jail>/dev`` already lists the four
  devices emits no ``mknod`` barrier, which is the whole point of replacing four
  ``args.creates:`` tasks with one listing (D2).
* **handler gating** -- the three binary-notified handlers run only on the pass
  whose ``checkpoint("jail tasks done")`` found a changed copy, and each channel
  is independent: an ``sshd_config``-only change restarts sshd and asks for no
  ``l2chroot`` shell, a removed account copies its skeleton and notifies nobody
  else (D7, D10).
* **the stream shape** -- one fact barrier, then the command barriers, one
  checkpoint read three times. The fresh run is seven waves, the converged run
  three.
* **the library copy's destination** -- ``copy extra libraries for whoami`` writes
  into ``<jail>/<lib64_path>/``, and the role asks for that directory in its own
  provisioning wave instead of inheriting it from the ``l2chroot`` handler's
  ``mkdir -p``, which stopped covering it on a merged-usr release whose ``ldd``
  names ``/usr/lib`` (D18, issue #123's class 44). RedHat needs nothing extra.

Seeding choices, none of them a bridge:

* The resolver barrier answers with *itself* per source by default -- no host
  link is simulated -- so the mainstream assertions see the sources Ansible
  named. Two tests swap in a real link table to prove the symlinked sources
  are copied from the file behind the link -- five default binaries (D17) and
  AlmaLinux 10's ``/etc/nsswitch.conf`` extra item (issue #120).
* Every binary and every ``/etc`` file the role copies is seeded with content and
  a ``0755``/``0644`` metadata row, because ``files.copy`` validates its source
  (an absent ``src`` raises in an applying phase) and then compares digests -- the
  stores are what make the second pass a no-op.
* ``/etc/ssh/sshd_config`` is seeded with a stock config that has no ``Match``
  block, so the transform takes its append branch, and at the *family's* own mode
  (Ubuntu ``0644``, RedHat ``0600``) to prove the transform preserves it (D5).
* The four ``shell_results`` records are the exact shells the barriers render --
  the ``mknod`` chain, the ``l2chroot`` loop, the ``libns*`` copy and the skeleton
  copy -- so an unmapped new command raises :class:`UnseededShellResult` instead
  of silently passing.
* Three of those shells are compound lines, so each rides an ``sh -c`` carrier:
  ``Shell`` prefixes ``sudo`` verbatim, and a bare ``sudo mknod a && mknod b``
  would elevate only the first ``mknod``. The harness peels the carrier before
  reading a command's arguments, the way the elevated shell does (D8).
* ``JailSimulatedHost`` plants only what the real commands would leave behind: the
  device nodes after a successful ``mknod``. A raw ``Shell`` action mutates no
  store, so without it the device gate could never converge (the sanctioned
  postgresql/composer/certbot precedent).
"""

import shlex
from collections.abc import Mapping
from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.hosts import CommandError
from reemote.roles import SshChrootJailVars, ssh_chroot_jail
from reemote.roles.ssh_chroot_jail import (
    BIN_COPY_NAME,
    BLOCK_BEGIN,
    BLOCK_END,
    DEVICES_NAME,
    DIRS_NAME,
    EXTRA_ITEMS,
    EXTRA_LIBS_HANDLER_NAME,
    FAMILY_PROFILES,
    JAIL_BINS,
    JAIL_DEVS,
    JAIL_DIRS,
    L2CHROOT_HANDLER_NAME,
    REDHAT_PROFILE,
    RESOLVE_NAME,
    SKEL_NAME,
    SSH_CONFIG_PATH,
    TARGET_FAMILIES,
    UBUNTU_PROFILE,
    USER_NAME,
    JailDeviceSpec,
    JailedUser,
    bin_copy_names,
    bin_name,
    default_sshd_block,
    dir_name,
    extra_item_name,
    extra_libs_command,
    jail_plan,
    l2chroot_command,
    mknod_command,
    render_l2chroot,
    render_tmpfiles,
    resolve_bins_command,
    resolved_sources,
    skeleton_command,
    sshd_block_transform,
    user_home_name,
    user_request_name,
    with_library_dir,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from tests.simulated_host import SimulatedHost

JAIL = "/var/jail"
DEV_DIR = f"{JAIL}/dev"
TMPFILES_PATH = "/etc/tmpfiles.d/ssh-chroot.conf"
L2CHROOT_PATH = "/usr/local/bin/l2chroot"
JAIL_HOME = f"{JAIL}/home/foo"

#: The defaults this test runs against: one jailed account, everything else at
#: ``defaults/main.yml``.
DEFAULTS = SshChrootJailVars()
BIN_SOURCES = tuple(entry.bin for entry in DEFAULTS.bins)
L2CHROOT_BINS = tuple(entry.bin for entry in DEFAULTS.bins if entry.l2chroot)

#: A stock ``sshd_config`` with no ``Match`` block, so the transform's append
#: branch is what runs.
STOCK_SSHD = (
    b"# Default sshd_config\n"
    b"PermitRootLogin prohibit-password\n"
    b"UseDNS yes\n"
)

OK: dict[str, Any] = {"exit_status": 0, "stdout": "", "stderr": ""}

# The exact shells the four ``act`` barriers render -- the ``shell_results`` seam
# keys. ``sudo`` is a bare prefix, since the inventory's run-as user is the sudo
# default (D12), so the three compound shells ride the ``sh -c`` carrier that
# brings every statement under it; the ``libns*`` copy is a single command and
# needs no carrier (D8).
MKNOD_SHELL = f"sudo {mknod_command(JAIL, DEFAULTS.devs)}"
L2CHROOT_SHELL = f"sudo {l2chroot_command(L2CHROOT_PATH, L2CHROOT_BINS)}"
UBUNTU_LIBS_SHELL = f"sudo {extra_libs_command(JAIL, UBUNTU_PROFILE.lib64_path)}"
REDHAT_LIBS_SHELL = f"sudo {extra_libs_command(JAIL, REDHAT_PROFILE.lib64_path)}"
#: The ``libns`` copy's destination, in the ``dirs`` spelling relative to the jail
#: root -- the directory the role now creates itself rather than inheriting from
#: the ``l2chroot`` handler's ``mkdir -p`` (D18).
UBUNTU_LIB_DIR = UBUNTU_PROFILE.lib64_path.removeprefix("/")
JAIL_LIB_DIR = f"{JAIL}/{UBUNTU_LIB_DIR}"
#: The bins and the extra items ride one resolver barrier (issue #120), so the
#: seam key covers both lists in the role's own concatenation order.
ALL_SOURCES = BIN_SOURCES + EXTRA_ITEMS
RESOLVE_SHELL = f"sudo {resolve_bins_command(ALL_SOURCES)}"

#: Five of the defaults are distro symlinks on a real Ubuntu host, and
#: ``files.copy`` refuses a symlinked source -- which is what the resolver
#: barrier exists for (D17).
LINKED_BINS = {
    "/bin/sh": "/usr/bin/dash",
    "/usr/bin/awk": "/usr/bin/gawk",
    "/usr/bin/vim": "/usr/bin/vim.basic",
    "/usr/bin/vi": "/usr/bin/vim.basic",
    "/usr/bin/which": "/usr/bin/which.debianutils",
}

#: AlmaLinux 10's shape for one extra item (issue #120): ``/etc/nsswitch.conf``
#: is an authselect symlink there, and the sweep's run aborted on it.
NSSWITCH = "/etc/nsswitch.conf"
NSSWITCH_TARGET = "/etc/authselect/nsswitch.conf"


def resolve_output(
    bins: tuple[str, ...], linked: Mapping[str, str] | None = None
) -> str:
    """What the resolver loop prints for *bins*: one source path per line.

    ``linked`` stands in for the host's symlinks; everything else prints itself.
    """
    table = linked or {}
    return "".join(f"{table.get(name, name)}\n" for name in bins)


SKELETON_TARGET = JailedUser(
    name="foo",
    home="/home/foo",
    jail_home=JAIL_HOME,
    shell="/bin/bash",
    groups=None,
    password=None,
    createhome=True,
    request_name="Ensure jailed user exists. (foo)",
    home_request_name="Ensure jailed user has a homedir inside the jail. (foo)",
)
SKELETON_SHELL = f"sudo {skeleton_command((SKELETON_TARGET,))}"

#: ``handlers/main.yml``'s definition order, as the report shows it: the service
#: handler is a request, the other three are barriers.
RESTART_HANDLER = "Restart ssh (handler)"
RESTART_HANDLER_RH = "Restart sshd (handler)"


def peel(shell: str) -> str:
    """Strip a barrier shell's ``sudo`` prefix and its ``sh -c`` carrier.

    What is left is the script the elevated shell runs, so an assertion can name
    a command's own arguments -- the device path is the third word after
    ``mknod`` -- without restating the carrier's quoting.
    """
    words = shlex.split(shell)
    if words[:1] == ["sudo"]:
        words = words[1:]
    if words[:2] == ["sh", "-c"]:
        return words[2]
    return " ".join(words)


class JailSimulatedHost(SimulatedHost):
    """``SimulatedHost`` with the ``mknod`` action's in-stream side effect.

    The *answer* still comes from ``shell_results`` through ``super()`` --
    nothing is faked; only the four device nodes a successful ``mknod`` leaves in
    ``<jail>/dev`` are planted, which is what lets the ``creates:`` gate converge
    on the second pass (D2).
    """

    async def _run_shell(self, shell: str) -> Any:
        result = await super()._run_shell(shell)
        if result.exit_status == 0 and "mknod" in shell:
            self._plant_devices(shell)
        return result

    def _plant_devices(self, shell: str) -> None:
        """Add every ``mknod -m 0666 <path>`` target to its directory listing.

        The carrier is peeled off first, so one wrapped ``&&``-chain plants all
        four nodes just as four separate elevated tasks would.
        """
        tokens = shlex.split(peel(shell))
        for index, token in enumerate(tokens):
            if token != "mknod":
                continue
            target = tokens[index + 3]
            rows = self.directory_entries.setdefault(
                target.rsplit("/", 1)[0], []
            )
            name = target.rsplit("/", 1)[1]
            if not any(row["name"] == name for row in rows):
                rows.append({"name": name, "type": "character"})


def make_inventory(
    *, drop: tuple[str, ...] = (), jail: dict[str, Any] | None = None, **overrides: Any
) -> list[dict[str, Any]]:
    """A three-host inventory: Ubuntu and RedHat targets, one Alpine skip.

    Both targets carry the *same* role mapping -- one jailed account, all other
    values at the defaults -- so the family paths run side by side, which is what
    the ``include_vars`` dispatch (D1) needs proving. The variables ride in each
    target entry's ``roles`` mapping under ``"ssh_chroot_jail"``, bound by
    ``resolve_vars`` with bare field names. ``drop`` removes entries (a
    single-family test passes ``drop=(...)``), ``jail`` replaces the mapping.
    """
    role_vars: dict[str, Any] = {
        "users": [{"name": "foo", "home": "/home/foo", "shell": "/bin/bash"}]
    }
    role_vars.update(jail or {})
    role_vars.update(overrides)
    entries: list[dict[str, Any]] = [
        {
            "host": "ubuntu",
            "family": "Ubuntu",
            "connection": {
                "address": "192.0.2.10",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
            "tags": ["ubuntu_host", "apt_package_manager"],
            "roles": {"ssh_chroot_jail": dict(role_vars)},
        },
        {
            "host": "rocky",
            "family": "RedHat",
            "connection": {"address": "192.0.2.11", "username": "admin"},
            "tags": ["rocky_host", "dnf_package_manager"],
            "roles": {"ssh_chroot_jail": dict(role_vars)},
        },
        {
            "host": "db1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.12", "username": "root"},
        },
    ]
    return [entry for entry in entries if entry["host"] not in drop]


def seed(host: JailSimulatedHost, family: str = "Ubuntu") -> None:
    """Pre-state: a stock machine of *family*, jail absent, sources present.

    Every path the role copies in is seeded with content and metadata -- the
    33 binaries at ``0755``, the six ``/etc`` files at ``0644` -- and
    ``sshd_config`` sits at the distribution's own mode, so the transform has to
    preserve it (D5). No jail path exists yet: the directories, devices, configs
    and accounts are all the role's to create.
    """
    sshd_mode = 644 if family == "Ubuntu" else 600
    host.remote_files = {SSH_CONFIG_PATH: STOCK_SSHD}
    host.file_stats = {
        SSH_CONFIG_PATH: {
            "user": "root",
            "group": "root",
            "mode": sshd_mode,
            "size": len(STOCK_SSHD),
        }
    }
    for path in BIN_SOURCES:
        host.remote_files[path] = b"\x7fELF fake binary\n"
        host.file_stats[path] = {"user": "root", "group": "root", "mode": 755, "size": 18}
    for path in EXTRA_ITEMS:
        host.remote_files[path] = f"seeded content of {path}\n".encode()
        host.file_stats[path] = {"user": "root", "group": "root", "mode": 644, "size": 9}
    host.existing_files = set(host.remote_files)
    host.directory_stats = {
        path: {"mode": 755, "user": "root", "group": "root"}
        for path in ("/etc", "/etc/ssh", "/usr/local/bin", "/usr/bin", "/bin")
    }
    host.directory_entries = {}
    host.apt_packages = {}
    host.packages = {}
    host.rpm_packages = {}
    host.os_users = {}
    host.os_groups = []
    host.services = {}
    host.enabled_services = set()
    libs_shell = UBUNTU_LIBS_SHELL if family == "Ubuntu" else REDHAT_LIBS_SHELL
    host.shell_results = {
        MKNOD_SHELL: dict(OK),
        RESOLVE_SHELL: {"exit_status": 0, "stdout": resolve_output(ALL_SOURCES), "stderr": ""},
        L2CHROOT_SHELL: dict(OK),
        libs_shell: dict(OK),
        SKELETON_SHELL: dict(OK),
    }
    host.ran_shells = []


def make_hosts(inventory: list[dict[str, Any]]) -> dict[str, JailSimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded targets."""
    hosts: dict[str, JailSimulatedHost] = {}
    for entry in inventory:
        host = JailSimulatedHost.from_inventory(entry)
        if entry.get("family") in ("Ubuntu", "RedHat"):
            seed(host, entry["family"])
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, JailSimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve the role's variables and run one wave pass against persistent hosts.

    The same ``Host`` objects come back for every entry, so state survives from
    one pass to the next -- which is the whole point of the second run.
    """
    v = resolve_vars(SshChrootJailVars, "ssh_chroot_jail", inventory)

    def factory(entry: dict[str, Any]) -> JailSimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, ssh_chroot_jail(v), host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any, host: str = "ubuntu") -> list[Any]:
    """Every changed log entry of one pass, on *host*."""
    return [
        entry
        for entry in report.merged().log
        if entry.changed and entry.host == host
    ]


def entry_named(report: Any, name: str, host: str = "ubuntu") -> Any:
    """The one log entry with *name* on *host*."""
    return next(
        entry
        for entry in report.merged().log
        if entry.name == name and entry.host == host
    )


def has_entry(report: Any, name: str, host: str = "ubuntu") -> bool:
    """Whether any log entry with *name* exists on *host*."""
    return any(
        entry.name == name and entry.host == host for entry in report.merged().log
    )


def host_records(report: Any, host: str) -> list[Any]:
    """Every record (request step or barrier) attributed to *host*."""
    return [record for record in report.records if record.host == host]


def barriers(report: Any, host: str = "ubuntu") -> list[Any]:
    """The barrier objects *host* parked on, in wave order."""
    return [record.barrier for record in host_records(report, host) if record.barrier]


def barrier_names(report: Any, host: str = "ubuntu") -> list[str]:
    """The ``name=`` labels of the barriers *host* parked on."""
    return [barrier.name for barrier in barriers(report, host)]


def waves(report: Any, host: str = "ubuntu") -> list[int]:
    """The distinct wave numbers *host* emitted records in."""
    return sorted({record.wave for record in host_records(report, host)})


def sshd_text(host: JailSimulatedHost) -> str:
    """What the role left in ``/etc/ssh/sshd_config``."""
    return host.remote_files[SSH_CONFIG_PATH].decode("utf-8")


def jail_dirs(host: JailSimulatedHost) -> list[str]:
    """The jail paths the simulation now has a directory row for."""
    return sorted(path for path in host.directory_stats if path.startswith(JAIL))


def directory_requests(report: Any, host: str = "ubuntu") -> list[str]:
    """The ``Ensure jail directories exist.`` entry names *host* ran, in log order."""
    return [
        entry.name
        for entry in report.merged().log
        if entry.host == host and entry.name.startswith(DIRS_NAME)
    ]


def copy_commands(report: Any, host: str = "ubuntu") -> dict[str, list[str]]:
    """One binary copy request's shell text, by request name.

    The descriptor text is what the host sees, so this is where a resolved
    source shows up -- the request *name* stays the path the role listed (D17).
    """
    return {
        entry.name: [command.shell() for command in entry.commands]
        for entry in report.merged().log
        if entry.host == host and entry.name.startswith(BIN_COPY_NAME)
    }


# --- the first pass builds the whole jail ------------------------------------


async def test_first_pass_builds_the_jail():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # D11: molecule's pre_task package list, with the index refresh it also ran.
    assert set(host.apt_packages) >= {
        "ed",
        "nano",
        "vim",
        "coreutils",
        "openssh-server",
        "openssh-client",
    }

    # ``ssh_chroot_jail_dirs``, each under the jail root.
    for directory in JAIL_DIRS:
        assert f"{JAIL}/{directory}" in jail_dirs(host), directory

    # D18: plus the directory the ``libns`` copy writes into, which the shipped
    # ``ssh_chroot_jail_dirs`` list does not name -- ten directory requests.
    assert JAIL_LIB_DIR in jail_dirs(host)
    assert len(directory_requests(report)) == len(JAIL_DIRS) + 1

    # D3/D4: the tmpfiles config, one systemd-tmpfiles line per device.
    assert host.remote_files[TMPFILES_PATH].decode() == render_tmpfiles(
        JAIL, DEFAULTS.devs
    )
    assert host.file_stats[TMPFILES_PATH]["mode"] == 644

    # D4: the l2chroot script, verbatim but for its one interpolation, at the
    # mode the ``template:`` task asserted.
    assert host.remote_files[L2CHROOT_PATH].decode() == render_l2chroot(JAIL)
    assert host.file_stats[L2CHROOT_PATH]["mode"] == 755

    # D6: every binary, at the path and mode its list entry carries.
    for entry in DEFAULTS.bins:
        target = f"{JAIL}{entry.bin}"
        assert target in host.remote_files, entry.bin
        assert host.file_stats[target]["mode"] == 755, entry.bin

    # The group, and the account with its in-jail home.
    assert "ssh_jailed" in host.os_groups
    assert host.os_users["foo"]["shell"] == "/bin/bash"
    assert f"{JAIL}/home/foo" in jail_dirs(host)
    # The in-jail home is owned by the account it holds (a directory row).
    assert host.directory_stats[f"{JAIL}/home/foo"]["user"] == "foo"

    # D5: the ``Match`` block, fenced by reemote's markers, after the stock lines.
    sshd = sshd_text(host)
    assert sshd.startswith("# Default sshd_config\n")
    assert "# BEGIN REEMOTE BLOCK" in sshd
    assert "Match group ssh_jailed" in sshd
    assert f"    ChrootDirectory {JAIL}" in sshd
    assert sshd.splitlines()[-1] == "# END REEMOTE BLOCK"
    assert sshd.count("Match group") == 1
    assert host.file_stats[SSH_CONFIG_PATH]["mode"] == 644

    # The handler fan-out: the extra ``/etc`` files landed inside the jail.
    for item in EXTRA_ITEMS:
        assert f"{JAIL}{item}" in host.remote_files, item


async def test_the_libns_destination_is_a_directory_the_role_creates():
    """D18 (issue #123's class 44): the copy's target is asked for, not inherited.

    Upstream's ``copy extra libraries for whoami`` handler only worked because the
    ``l2chroot`` handler before it happened to ``mkdir -p`` the same path -- which
    stopped being true on a release whose ``ldd`` prints ``/usr/lib`` instead of
    ``/lib``, where the ``cp`` destination was never made and the handler aborted.
    The provisioning wave creates it, so the dependency holds on every release.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert UBUNTU_LIB_DIR == "lib/x86_64-linux-gnu"
    assert dir_name(JAIL_LIB_DIR) in directory_requests(report)
    # A provisioning-wave request, i.e. applied with the other nine directories,
    # long before the handler that copies into it runs.
    request_waves = {
        record.log.name: record.wave
        for record in host_records(report, "ubuntu")
        if record.log is not None
    }
    assert request_waves[dir_name(JAIL_LIB_DIR)] == 0
    assert request_waves[dir_name(f"{JAIL}/lib")] == 0
    assert entry_named(report, dir_name(JAIL_LIB_DIR)).changed

    # Converges like the rest of the list: the rerun has nothing to add.
    second = await run_role(inventory, hosts)
    assert not entry_named(second, dir_name(JAIL_LIB_DIR)).changed


async def test_the_mknod_barrier_creates_exactly_the_missing_devices():
    """D2/D8: four ``creates:`` tasks become one listing and one ``&&``-chain."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert host.ran_shells.count(MKNOD_SHELL) == 1
    assert host.ran_shells[0] == MKNOD_SHELL
    # One chain, four devices, each with its mode, type and numbers -- under a
    # single ``sudo``, because the carrier holds the whole line (D8).
    assert MKNOD_SHELL == (
        "sudo sh -c 'mknod -m 0666 "
        f"{JAIL}/dev/null c 1 3"
        f" && mknod -m 0666 {JAIL}/dev/random c 5 0"
        f" && mknod -m 0666 {JAIL}/dev/urandom c 1 5"
        f" && mknod -m 0666 {JAIL}/dev/zero c 1 8'"
    )
    assert MKNOD_SHELL.count("sudo ") == 1
    assert [record["name"] for record in host.directory_entries[DEV_DIR]] == [
        "null",
        "random",
        "urandom",
        "zero",
    ]
    assert barrier_names(report) == [
        "",  # the DirectoryEntries listing, unlabeled like helm.py's gate read
        DEVICES_NAME,
        RESOLVE_NAME,
        "jail tasks done",
        SKEL_NAME,
        L2CHROOT_HANDLER_NAME,
        EXTRA_LIBS_HANDLER_NAME,
    ]


async def test_a_symlinked_source_is_copied_from_the_file_behind_the_link():
    """D17: ``files.copy`` refuses a symlink source, so the link is resolved first.

    Ansible's ``copy remote_src`` followed it -- which is why the role works
    upstream, where five of the 33 defaults are links -- so the barrier exists to
    hand the operation the regular file ``cp`` would have reached.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    for host in hosts.values():
        host.shell_results[RESOLVE_SHELL] = {
            "exit_status": 0,
            "stdout": resolve_output(ALL_SOURCES, LINKED_BINS),
            "stderr": "",
        }
        for path in set(LINKED_BINS.values()):
            host.remote_files[path] = b"\x7fELF fake binary\n"
            host.file_stats[path] = {
                "user": "root",
                "group": "root",
                "mode": 755,
                "size": 18,
            }
        host.existing_files = set(host.remote_files)

    report = await run_role(inventory, hosts)
    ubuntu = hosts["ubuntu"]

    # The request keeps the Ansible path as its name; only the source moves.
    assert copy_commands(report)[bin_name("/bin/sh")][0] == (
        f"cp -r -f /usr/bin/dash {JAIL}/bin/sh"
    )
    assert copy_commands(report)[bin_name("/usr/bin/vim")][0] == (
        f"cp -r -f /usr/bin/vim.basic {JAIL}/usr/bin/vim"
    )
    # A regular binary keeps the source upstream named.
    assert copy_commands(report)[bin_name("/bin/cp")][0] == (
        f"cp -r -f /bin/cp {JAIL}/bin/cp"
    )
    # The in-jail path is the entry's own, never the target's basename.
    assert f"{JAIL}/usr/bin/vim" in ubuntu.remote_files
    assert f"{JAIL}/usr/bin/vim.basic" not in ubuntu.remote_files


async def test_a_symlinked_extra_item_is_copied_from_behind_the_link():
    """Issue #120: the resolver barrier covers the extra items too.

    AlmaLinux 10 ships ``/etc/nsswitch.conf`` as an authselect symlink, and the
    sweep's abort came from the *handler's* copy refusing it. The item rides the
    bins' barrier now, so the handler gets the regular file behind the link --
    the bytes Ansible's follow-the-link ``copy remote_src`` delivered -- while
    the in-jail destination keeps the item path.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    linked = {**LINKED_BINS, NSSWITCH: NSSWITCH_TARGET}
    for host in hosts.values():
        host.shell_results[RESOLVE_SHELL] = {
            "exit_status": 0,
            "stdout": resolve_output(ALL_SOURCES, linked),
            "stderr": "",
        }
        for path in set(linked.values()):
            host.remote_files[path] = b"hosts: files sss\n"
            host.file_stats[path] = {
                "user": "root",
                "group": "root",
                "mode": 644,
                "size": 18,
            }
        host.existing_files = set(host.remote_files)

    report = await run_role(inventory, hosts)
    rocky = hosts["rocky"]

    entry = entry_named(report, extra_item_name(NSSWITCH), "rocky")
    assert [command.shell() for command in entry.commands] == [
        f"cp -r -f {NSSWITCH_TARGET} {JAIL}{NSSWITCH}"
    ]
    # The request name and the jail path keep the item Ansible named.
    assert f"{JAIL}{NSSWITCH}" in rocky.remote_files
    assert rocky.remote_files[f"{JAIL}{NSSWITCH}"] == b"hosts: files sss\n"


async def test_a_useless_resolver_answer_falls_back_to_the_named_sources():
    """The mapping is positional, so a truncated or failing read must not shift it."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    hosts["ubuntu"].shell_results[RESOLVE_SHELL] = {
        "exit_status": 0,
        "stdout": "/usr/bin/dash\n",
        "stderr": "",
    }
    hosts["rocky"].shell_results[RESOLVE_SHELL] = {
        "exit_status": 127,
        "stdout": "",
        "stderr": "sh: 1: readlink: not found",
    }

    report = await run_role(inventory, hosts)

    # One answer was the wrong length, the other a failure: both keep the source
    # as named, so ``files.copy`` reports whatever is really wrong with it.
    assert copy_commands(report)[bin_name("/bin/sh")][0] == (
        f"cp -r -f /bin/sh {JAIL}/bin/sh"
    )
    assert copy_commands(report, "rocky")[bin_name("/bin/sh")][0] == (
        f"cp -r -f /bin/sh {JAIL}/bin/sh"
    )


async def test_a_converged_host_skips_the_device_barrier_entirely():
    """All four devices present: the listing answers and no barrier is yielded."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.directory_entries[DEV_DIR] = [
        {"name": dev.dev, "type": "character"} for dev in DEFAULTS.devs
    ]

    report = await run_role(inventory, hosts)

    assert host.ran_shells.count(MKNOD_SHELL) == 0
    assert DEVICES_NAME not in barrier_names(report)
    # The gate read still happened -- that is the one wave it costs.
    assert type(barriers(report)[0]).__name__ == "FactRequest"


async def test_handlers_run_in_definition_order():
    """D7: ``restart ssh daemon`` first, then the three copy handlers."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert has_entry(report, RESTART_HANDLER)
    assert entry_named(report, RESTART_HANDLER).changed
    # The service handler is a request; the three command handlers follow it --
    # the extra-item copies as requests, the two shell handlers as barriers.
    restart_wave = next(
        record.wave
        for record in host_records(report, "ubuntu")
        if record.planned is not None
        and record.planned.request.name == RESTART_HANDLER
    )
    copies = [
        record.wave
        for record in host_records(report, "ubuntu")
        if record.planned is not None
        and record.planned.request.name.startswith("copy ssh-chroot-jail extra items")
    ]
    handler_barriers = [
        record.wave
        for record in host_records(report, "ubuntu")
        if record.barrier is not None
        and record.barrier.name in (L2CHROOT_HANDLER_NAME, EXTRA_LIBS_HANDLER_NAME)
    ]
    assert len(copies) == len(EXTRA_ITEMS)
    assert set(copies) == {restart_wave}
    assert handler_barriers == [restart_wave, restart_wave + 1]
    # The three jail-population handlers share the binary loop's notification set.
    assert host.ran_shells.count(L2CHROOT_SHELL) == 1
    assert host.ran_shells.count(UBUNTU_LIBS_SHELL) == 1


# --- the RedHat branch (vars/RedHat.yml, D1) ------------------------------------


async def test_the_redhat_branch_takes_the_redhat_profile():
    """The same variables, the other ``include_vars`` file: unit, glob and mode."""
    inventory = make_inventory(drop=("ubuntu", "db1"))
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    rocky = hosts["rocky"]

    # The molecule ``pre_tasks``' RedHat names -- ``openssh-clients``, plural.
    assert set(rocky.packages) >= {
        "ed",
        "nano",
        "vim",
        "coreutils",
        "openssh-server",
        "openssh-clients",
    }
    assert rocky.apt_packages == {}

    # ``ssh_daemon: sshd`` is the unit the handler restarts; Ubuntu's is ``ssh``.
    assert has_entry(report, RESTART_HANDLER_RH, "rocky")
    assert not has_entry(report, RESTART_HANDLER, "rocky")

    # ``lib64_path: /usr/lib64`` is the directory the ``libns*`` handler globs.
    assert rocky.ran_shells.count(REDHAT_LIBS_SHELL) == 1
    assert UBUNTU_LIBS_SHELL not in rocky.ran_shells
    # D18: that path is already an ``ssh_chroot_jail_dirs`` entry, so the RedHat
    # family gains no directory request -- only Ubuntu's multiarch half is added.
    assert REDHAT_PROFILE.lib64_path.removeprefix("/") in JAIL_DIRS
    assert len(directory_requests(report, "rocky")) == len(JAIL_DIRS)

    # The distro-shipped ``0600`` survives the transform's install (D5).
    assert sshd_text(rocky).count("Match group ssh_jailed") == 1
    assert rocky.file_stats[SSH_CONFIG_PATH]["mode"] == 600


# --- the family guard ------------------------------------------------------------


async def test_the_alpine_host_is_never_touched():
    """Upstream has no ``vars/Alpine.yml``, so the role has no Alpine branch (D1)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)

    report = await run_role(inventory, hosts)

    skipped = hosts["db1"]
    assert skipped.directory_stats == {}
    assert skipped.apt_packages == {}
    assert skipped.packages == {}
    assert skipped.ran_shells == []
    # The guard returns before the first yield: no record, no log line at all.
    assert host_records(report, "db1") == []
    assert not any(entry.host == "db1" for entry in report.merged().log)


def test_the_guard_precedes_the_variables_lookup():
    """Rule 7: an off-target host is answered before ``VarsSet.for_host`` is called.

    The Alpine entry is deliberately absent from the resolved set, so a body that
    read its variables first would raise :class:`KeyError` rather than return
    empty-handed.
    """
    entries = make_inventory()
    v = resolve_vars(SshChrootJailVars, "ssh_chroot_jail", [entries[0]])
    host = JailSimulatedHost.from_inventory(entries[2])

    assert list(ssh_chroot_jail(v)(host)) == []


# --- dry preview and convergence --------------------------------------------------


async def test_dry_preview_stops_at_the_device_listing():
    """``dry=True`` is one wave deep, so it parks on the gate read, unknowable."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    ubuntu = hosts["ubuntu"]
    files_before = {name: dict(host.remote_files) for name, host in hosts.items()}

    report = await run_role(inventory, hosts, dry=True)

    assert "unknown until run" in report.tree(show_commands=True)
    # Wave 0 was planned and never applied: no package, no directory, no write.
    assert jail_dirs(ubuntu) == []
    assert ubuntu.apt_packages == {}
    assert ubuntu.os_users == {}
    assert sshd_text(ubuntu) == STOCK_SSHD.decode()
    assert ubuntu.ran_shells == []
    assert hosts["rocky"].ran_shells == []
    assert {name: dict(h.remote_files) for name, h in hosts.items()} == files_before


async def test_both_families_converge():
    """The second pass reports no change anywhere, on either target family.

    A converged host sees all four devices present, no notification at all, and
    collapses to three waves: the listing that answers the gate, the resolver
    read the copies need, then the checkpoint that finds nothing to report.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first, "ubuntu")
    assert changed_entries(first, "rocky")
    shells = {name: list(host.ran_shells) for name, host in hosts.items()}

    second = await run_role(inventory, hosts)

    assert changed_entries(second, "ubuntu") == []
    assert changed_entries(second, "rocky") == []
    assert not has_entry(second, RESTART_HANDLER)
    assert not has_entry(second, RESTART_HANDLER_RH, "rocky")
    # Every barrier after the directories is gone: no ``mknod``, no skeleton
    # copy, no handler shell, on either host. The resolver read is the one shell
    # a converged host still runs, since the copy requests need their sources
    # before they can be planned (D17).
    for name in ("ubuntu", "rocky"):
        assert barrier_names(second, name) == [
            "",
            RESOLVE_NAME,
            "jail tasks done",
        ], name
    for name in ("ubuntu", "rocky"):
        assert hosts[name].ran_shells == shells[name] + [RESOLVE_SHELL], name
    # The off-target family still touched nothing, on either pass.
    assert hosts["db1"].ran_shells == shells["db1"] == []
    assert waves(first, "ubuntu") == [0, 1, 2, 3, 4, 5, 6]
    assert waves(second, "ubuntu") == [0, 1, 2]
    assert waves(second, "rocky") == [0, 1, 2]


# --- each notification channel is independent (D7, D10) -------------------------


async def test_an_sshd_only_change_restarts_and_nothing_else():
    """Drift ``sshd_config`` alone: the restart runs, the copy handlers do not."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    ubuntu = hosts["ubuntu"]
    # Forget the managed block, leaving every device, binary and account exactly
    # as the first pass left them.
    ubuntu.remote_files[SSH_CONFIG_PATH] = STOCK_SSHD
    shells = list(ubuntu.ran_shells)

    second = await run_role(inventory, hosts)

    assert entry_named(second, RESTART_HANDLER).changed
    assert "Match group ssh_jailed" in sshd_text(ubuntu)
    # The binary loop notified nobody, so neither its copies nor its shells.
    assert not has_entry(second, extra_item_name("/etc/passwd"))
    assert barrier_names(second) == ["", RESOLVE_NAME, "jail tasks done"]
    assert ubuntu.ran_shells == shells + [RESOLVE_SHELL]


async def test_a_changed_account_copies_only_its_skeleton():
    """D10: ``when: user_task.changed`` is answered per account, from the checkpoint."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    ubuntu = hosts["ubuntu"]
    del ubuntu.os_users["foo"]
    shells = list(ubuntu.ran_shells)

    second = await run_role(inventory, hosts)

    assert ubuntu.ran_shells == shells + [RESOLVE_SHELL, SKELETON_SHELL]
    assert SKEL_NAME in barrier_names(second)
    assert ubuntu.os_users["foo"]["shell"] == "/bin/bash"
    # Nothing else was notified: no restart, no library handlers.
    assert not has_entry(second, RESTART_HANDLER)
    assert L2CHROOT_HANDLER_NAME not in barrier_names(second)
    assert EXTRA_LIBS_HANDLER_NAME not in barrier_names(second)


async def test_two_accounts_share_one_skeleton_barrier():
    """Both changed accounts, one barrier -- carrying one ``cp``/``chown`` pair each."""
    accounts = [
        {"name": "foo", "home": "/home/foo", "shell": "/bin/bash"},
        {"name": "bar", "home": "/home/bar", "shell": "/bin/bash"},
    ]
    inventory = make_inventory(users=accounts)
    hosts = make_hosts(inventory)
    plan = jail_plan(SshChrootJailVars(users=accounts), "Ubuntu")
    shell = f"sudo {skeleton_command(plan.users)}"
    for host in hosts.values():
        host.shell_results[shell] = dict(OK)

    report = await run_role(inventory, hosts)
    ubuntu = hosts["ubuntu"]

    assert f"{JAIL}/home/bar" in shell
    assert barrier_names(report).count(SKEL_NAME) == 1
    assert ubuntu.ran_shells.count(shell) == 1
    assert set(ubuntu.os_users) == {"foo", "bar"}


# --- the shell barriers keep the play's failure semantics -----------------------


FAIL: dict[str, Any] = {"exit_status": 1, "stdout": "", "stderr": "denied"}


async def test_the_skeleton_failure_is_swallowed():
    """D9: ``failed_when: false`` -- the exit status is read, never raised."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    for host in hosts.values():
        host.shell_results[SKELETON_SHELL] = {
            "exit_status": 1,
            "stdout": "",
            "stderr": "cp: cannot stat '/etc/skel/.': No such file or directory",
        }

    report = await run_role(inventory, hosts)

    assert barrier_names(report).count(SKEL_NAME) == 1
    # The stream carried on to the handlers, which is what the raise-less status
    # buys upstream: the jail is still populated.
    assert entry_named(report, RESTART_HANDLER).changed
    assert L2CHROOT_HANDLER_NAME in barrier_names(report)
    assert "ssh_jailed" in hosts["ubuntu"].os_groups


async def test_a_failing_mknod_raises_command_error():
    """A non-zero ``command: mknod`` fails the deploy, as the task did."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    for host in hosts.values():
        host.shell_results[MKNOD_SHELL] = FAIL

    with pytest.raises(CommandError, match="mknod"):
        await run_role(inventory, hosts)
    # Everything after the gate never happened: no group, no sshd block.
    assert hosts["ubuntu"].os_groups == []
    assert "Match group ssh_jailed" not in sshd_text(hosts["ubuntu"])


async def test_a_failing_l2chroot_raises_command_error():
    """D8: one loop barrier, and it still aborts the run like Ansible's item loop."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    for host in hosts.values():
        host.shell_results[L2CHROOT_SHELL] = FAIL

    with pytest.raises(CommandError, match="l2chroot"):
        await run_role(inventory, hosts)


async def test_a_failing_libns_copy_raises_command_error():
    """``copy extra libraries for whoami`` is a failing ``shell:`` task too."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    hosts["ubuntu"].shell_results[UBUNTU_LIBS_SHELL] = FAIL
    hosts["rocky"].shell_results[REDHAT_LIBS_SHELL] = FAIL

    with pytest.raises(CommandError, match="libns"):
        await run_role(inventory, hosts)
    # The handlers flushed in definition order, so the restart and the
    # ``l2chroot`` loop had already run before this one raised.
    assert hosts["ubuntu"].ran_shells.count(L2CHROOT_SHELL) == 1


# --- sections the variables switch off -----------------------------------------


async def test_no_accounts_emits_no_account_requests():
    """``ssh_chroot_jail_users: []`` -- the README's recommendation -- stays silent."""
    inventory = make_inventory(users=[])
    hosts = make_hosts(inventory)

    report = await run_role(inventory, hosts)

    assert not [
        entry
        for entry in report.merged().log
        if entry.name.startswith(USER_NAME) and entry.host == "ubuntu"
    ]
    assert SKEL_NAME not in barrier_names(report)
    assert hosts["ubuntu"].os_users == {}
    # The jail itself is still built, which is the point of the empty list.
    assert f"{JAIL}/bin" in jail_dirs(hosts["ubuntu"])
    assert entry_named(report, RESTART_HANDLER).changed


async def test_an_account_without_a_home_skips_the_skeleton_copy():
    """The task's other ``when``: no ``home`` means there is nothing to copy into."""
    inventory = make_inventory(users=[{"name": "nohome"}])
    hosts = make_hosts(inventory)

    report = await run_role(inventory, hosts)

    assert "nohome" in hosts["ubuntu"].os_users
    assert SKEL_NAME not in barrier_names(report)
    assert not has_entry(report, user_home_name("nohome"))


async def test_an_empty_bin_list_leaves_the_population_handlers_quiet():
    """No copies, so no notification: only the sshd restart is flushed."""
    inventory = make_inventory(bins=[])
    hosts = make_hosts(inventory)

    report = await run_role(inventory, hosts)
    ubuntu = hosts["ubuntu"]

    assert not [
        entry
        for entry in report.merged().log
        if entry.name.startswith(BIN_COPY_NAME) and entry.host == "ubuntu"
    ]
    assert not has_entry(report, extra_item_name("/etc/passwd"))
    # The listing, the devices, the checkpoint and the account's skeleton copy --
    # but no handler barrier, since nothing in the loop changed, and no resolver
    # read, since there is no binary list to resolve (D17).
    assert barrier_names(report) == [
        "",
        DEVICES_NAME,
        "jail tasks done",
        SKEL_NAME,
    ]
    assert ubuntu.ran_shells == [MKNOD_SHELL, SKELETON_SHELL]
    assert entry_named(report, RESTART_HANDLER).changed


async def test_dirs_recurse_changes_no_command():
    """D14: the flag is carried faithfully, but the task asserts no mode or owner."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    flat_inventory = make_inventory(dirs_recurse=False)
    flat_hosts = make_hosts(flat_inventory)
    second = await run_role(flat_inventory, flat_hosts)

    def directory_commands(report: Any) -> dict[str, list[str]]:
        return {
            entry.name: [command.shell() for command in entry.commands]
            for entry in report.merged().log
            if entry.host == "ubuntu" and entry.name.startswith(DIRS_NAME)
        }

    assert directory_commands(first) == directory_commands(second)
    assert jail_dirs(flat_hosts["ubuntu"]) == jail_dirs(hosts["ubuntu"])
    assert dir_name(f"{JAIL}/bin") in directory_commands(first)
    assert not any(
        " -R " in shell for shells in directory_commands(first).values() for shell in shells
    )


async def test_a_custom_sshd_block_is_written_verbatim():
    """A set ``sshd_jail_config`` skips the default's interpolation entirely."""
    block = "Match group ssh_jailed\n    ChrootDirectory /srv/elsewhere\n"
    inventory = make_inventory(sshd_jail_config=block)
    hosts = make_hosts(inventory)

    await run_role(inventory, hosts)

    text = sshd_text(hosts["ubuntu"])
    assert "    ChrootDirectory /srv/elsewhere" in text
    assert f"ChrootDirectory {JAIL}" not in text


# --- the pure helpers, unit-tested directly ---------------------------------------


def test_the_target_families_are_the_upstream_pair():
    """Debian/Ubuntu plus the live RedHat vars file; no Alpine branch exists (D1)."""
    assert TARGET_FAMILIES == ("Ubuntu", "RedHat")
    assert set(FAMILY_PROFILES) == set(TARGET_FAMILIES)


def test_default_sshd_block_keeps_upstream_indentation():
    assert default_sshd_block("ssh_jailed", JAIL) == (
        "Match group ssh_jailed\n"
        f"    ChrootDirectory {JAIL}\n"
        "    X11Forwarding no\n"
        "    AllowTcpForwarding no\n"
    )


def test_render_tmpfiles_emits_one_line_per_device():
    assert render_tmpfiles(JAIL, DEFAULTS.devs).splitlines() == [
        f"c {JAIL}/dev/null 0666 root root - 1:3",
        f"c {JAIL}/dev/random 0666 root root - 5:0",
        f"c {JAIL}/dev/urandom 0666 root root - 1:5",
        f"c {JAIL}/dev/zero 0666 root root - 1:8",
    ]
    # The type and the numbers all reach the line, and an int is coerced.
    block_device = JailDeviceSpec(dev="tty", major=4, minor=1, type="b")
    assert render_tmpfiles("/srv/j", (block_device,)) == (
        "b /srv/j/dev/tty 0666 root root - 4:1\n"
    )


def test_render_l2chroot_substitutes_its_one_variable():
    script = render_l2chroot(JAIL)
    assert script.startswith("#!/bin/bash")
    assert f'BASE="{JAIL}"' in script
    assert "ssh_chroot_jail_path" not in script
    # The script's own braces survive untouched -- no template engine ran (D4).
    assert "awk '{ print $3 }'" in script


def test_sshd_transform_appends_then_replaces_then_fixes():
    block = default_sshd_block("ssh_jailed", JAIL)
    transform = sshd_block_transform(block)
    expected = f"{BLOCK_BEGIN}\n{block}{BLOCK_END}\n"

    # ``insertafter: EOF`` -- including the absent-file case.
    assert transform(None) == expected
    assert transform(STOCK_SSHD.decode()).startswith(STOCK_SSHD.decode())
    appended = transform(STOCK_SSHD.decode())
    assert appended.count(BLOCK_BEGIN) == 1

    # fixpoint: the second pass is byte-identical, so nothing is rewritten.
    assert transform(appended) == appended

    # a drifted block is replaced in place, keeping the rest of the file.
    drifted = appended.replace("X11Forwarding no", "X11Forwarding yes")
    assert transform(drifted) == appended

    # a second, unrelated block is left alone -- only this role's region is managed
    twice = STOCK_SSHD.decode() + "# BEGIN OTHER BLOCK\nx\n# END OTHER BLOCK\n"
    assert "OTHER BLOCK" in transform(twice)


def test_mknod_command_quotes_and_chains_only_what_is_missing():
    assert mknod_command(JAIL, DEFAULTS.devs[:1]) == (
        f"sh -c 'mknod -m 0666 {JAIL}/dev/null c 1 3'"
    )
    assert mknod_command(JAIL, DEFAULTS.devs).count(" && ") == len(DEFAULTS.devs) - 1
    assert (
        "'/var/my jail/dev/null'"
        in peel(mknod_command("/var/my jail", DEFAULTS.devs[:1]))
    )


def test_l2chroot_command_loops_over_the_flagged_bins():
    command = l2chroot_command(L2CHROOT_PATH, L2CHROOT_BINS)
    assert command.startswith("sh -c 'set -e; for bin in ")
    assert command.endswith('do /usr/local/bin/l2chroot "$bin"; done\'')
    for path in L2CHROOT_BINS:
        assert path in command
    # The one entry carrying ``l2chroot: false`` is out of the loop.
    assert "/usr/bin/which" not in command
    assert len(L2CHROOT_BINS) == len(JAIL_BINS) - 1


def test_extra_libs_command_keeps_upstreams_double_slash():
    command = extra_libs_command(JAIL, "/usr/lib64")
    # ``{{ jail }}/{{ lib64_path }}`` renders the doubled slash upstream has.
    assert command == f"cp /usr/lib64/libns* {JAIL}//usr/lib64/"


def test_resolve_bins_command_prints_one_line_per_binary():
    command = peel(resolve_bins_command(("/bin/sh", "/usr/bin/vim")))
    assert command.startswith("for bin in /bin/sh /usr/bin/vim; do ")
    assert command.endswith('; else echo "$bin"; fi; done')
    # One read for the whole list, not one barrier per binary (D17).
    assert command.count("readlink") == 1


def test_resolved_sources_pairs_positionally_and_refuses_to_guess():
    bins = ("/bin/sh", "/usr/bin/vim")
    assert resolved_sources(bins, "/usr/bin/dash\n/usr/bin/vim.basic\n") == (
        "/usr/bin/dash",
        "/usr/bin/vim.basic",
    )
    # A short answer would shift every later copy onto the wrong source.
    assert resolved_sources(bins, "/usr/bin/dash\n") == bins
    assert resolved_sources(bins, "") == bins
    # A stray warning line is not a resolved path; that binary keeps its name.
    assert resolved_sources(bins, "readlink: nope\n/usr/bin/vim.basic\n") == (
        "/bin/sh",
        "/usr/bin/vim.basic",
    )


def test_skeleton_command_pairs_each_copy_with_its_chown():
    single = skeleton_command((SKELETON_TARGET,))
    assert single == (
        f"sh -c 'cp -r -n /etc/skel/. {JAIL_HOME}; chown -R foo:foo {JAIL_HOME}'"
    )

    other = JailedUser(
        name="bar",
        home="/home/bar",
        jail_home=f"{JAIL}/home/bar",
        shell="/bin/bash",
        groups=None,
        password=None,
        createhome=True,
        request_name=user_request_name("bar"),
        home_request_name=user_home_name("bar"),
    )
    joined = skeleton_command((SKELETON_TARGET, other))
    # ``;``-joined, never ``&&``: one account's failure must not hide the other's.
    assert peel(joined) == f"{peel(single)} {peel(skeleton_command((other,)))}"
    assert "&&" not in joined


@pytest.mark.parametrize(
    "command",
    [
        mknod_command(JAIL, DEFAULTS.devs),
        resolve_bins_command(BIN_SOURCES),
        l2chroot_command(L2CHROOT_PATH, L2CHROOT_BINS),
        skeleton_command((SKELETON_TARGET,)),
    ],
    ids=["mknod", "resolve", "l2chroot", "skeleton"],
)
def test_a_compound_barrier_shell_rides_a_carrier(command: str) -> None:
    """D8: ``Shell`` prefixes ``sudo`` verbatim, so a bare chain elevates one part.

    The live Ubuntu host caught this -- ``sudo mknod a && mknod b`` creates the
    first node as root and fails the second with ``Permission denied``. Each of
    these shells is a compound line, so each must reach one elevated ``sh -c``
    instead: one carrier word, and every separator inside it.
    """
    assert command.startswith("sh -c ")
    inner = peel(command)
    assert any(marker in inner for marker in (" && ", "; "))
    # Nothing was left outside the carrier to run unprivileged.
    assert command.count(" && ") == inner.count(" && ")
    assert command.count("; ") >= inner.count("; ")
    assert f"sudo {command}".count("sh -c ") == 1


def test_with_library_dir_adds_only_the_directory_that_is_missing():
    """D18: the profile's absolute path joins the list in the list's own spelling."""
    assert with_library_dir(JAIL_DIRS, UBUNTU_PROFILE.lib64_path) == (
        *JAIL_DIRS,
        "lib/x86_64-linux-gnu",
    )
    # Appended, never inserted: the order the vars file shipped is untouched, so
    # every existing request keeps its place in the wave.
    ubuntu_dirs = with_library_dir(JAIL_DIRS, UBUNTU_PROFILE.lib64_path)
    assert ubuntu_dirs[: len(JAIL_DIRS)] == JAIL_DIRS
    # ``/usr/lib64`` is already a base entry, so RedHat gets the same tuple back
    # -- identical object, not a copy that would reorder or duplicate it.
    assert with_library_dir(JAIL_DIRS, REDHAT_PROFILE.lib64_path) is JAIL_DIRS


def test_jail_plan_freezes_every_interpolation():
    hv = SshChrootJailVars(
        jail_path="/srv/jail",
        group_name="jailed",
        users=[{"name": "nohome"}, {"name": "kim", "home": "/home/kim"}],
    )
    plan = jail_plan(hv, "Ubuntu")

    assert plan.profile is UBUNTU_PROFILE
    assert plan.tmpfiles_path == "/etc/tmpfiles.d/ssh-chroot.conf"
    assert plan.tmpfiles_content.startswith("c /srv/jail/dev/null")
    assert 'BASE="/srv/jail"' in plan.l2chroot_content
    assert plan.sshd_block == default_sshd_block("jailed", "/srv/jail")
    # D18: the plan closes the ``libns`` copy's gap with the profile's directory,
    # appended rather than replacing anything the vars list named.
    assert plan.dirs == (*hv.dirs, UBUNTU_LIB_DIR)
    assert plan.users[0].jail_home is None
    assert plan.users[1].jail_home == "/srv/jail/home/kim"
    assert plan.users[1].request_name == "Ensure jailed user exists. (kim)"
    assert plan.users[1].home_request_name == (
        "Ensure jailed user has a homedir inside the jail. (kim)"
    )


def test_jail_plan_selects_the_family_profile():
    hv = SshChrootJailVars()
    plan = jail_plan(hv, "RedHat")
    assert plan.profile is REDHAT_PROFILE
    assert plan.profile.sshd_config_mode == "0600"
    assert plan.profile.lib64_path == "/usr/lib64"
    # Everything the tasks templated from variables is family-independent.
    assert plan.dirs == JAIL_DIRS
    # D18: RedHat needs nothing extra, so the plan carries the vars' own tuple.
    assert plan.dirs is hv.dirs
    assert plan.devs == DEFAULTS.devs
    assert plan.bins == DEFAULTS.bins


def test_bin_copy_names_are_the_three_handlers_notification_set():
    plan = jail_plan(SshChrootJailVars(), "Ubuntu")
    names = bin_copy_names(plan)
    assert len(names) == len(JAIL_BINS) == 33
    assert all(name.startswith(BIN_COPY_NAME) for name in names)
    assert names[0] == bin_name(JAIL_BINS[0])
    assert names[-1] == bin_name(JAIL_BINS[-1])


# --- the variables model -------------------------------------------------------


def test_the_defaults_are_defaults_main_yml():
    hv = SshChrootJailVars()
    assert hv.jail_path == JAIL
    assert hv.group_name == "ssh_jailed"
    assert hv.dirs == JAIL_DIRS
    assert hv.copy_extra_items == EXTRA_ITEMS
    assert hv.tmpfiles_conf_path == TMPFILES_PATH
    assert hv.l2chroot_path == L2CHROOT_PATH
    assert hv.devs == tuple(
        JailDeviceSpec(dev=dev, major=major, minor=minor)
        for dev, major, minor in JAIL_DEVS
    )
    assert hv.bins[29].bin == "/usr/bin/which"
    assert len(hv.bins) == len(JAIL_BINS) == 33
    # The one entry opting out of the library loop, as upstream's dict form does.
    assert tuple(entry.bin for entry in hv.bins if not entry.l2chroot) == (
        "/usr/bin/which",
    )
    assert hv.sshd_jail_config == ""


def test_the_bare_string_bin_shape_is_accepted():
    hv = SshChrootJailVars(bins=["/bin/sh", {"bin": "/usr/bin/which", "l2chroot": False}])
    assert hv.bins[0].bin == "/bin/sh"
    assert hv.bins[0].mode == "0755"
    assert hv.bins[0].l2chroot is True
    assert hv.bins[1].l2chroot is False


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"l2chroot_template": "my-l2chroot.j2"}, "bundled"),
        (
            {"devs": [{"dev": "tty", "major": "4", "minor": "1", "type": "q"}]},
            "devs.0.type",
        ),
        ({"users": [{"name": "a\nb"}]}, "single-line"),
        ({"users": [{"name": "a", "unknown": 1}]}, "Extra inputs"),
        ({"bins": [{"path": "/bin/sh"}]}, "bins.0.bin"),
        ({"dirs_recurse": "maybe"}, "boolean"),
    ],
)
def test_vars_reject_invalid_values(kwargs: dict[str, Any], match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        SshChrootJailVars(**kwargs)


def test_an_unknown_inventory_key_is_named():
    """A typo in the inventory's role mapping is reported, not defaulted."""
    inventory = make_inventory(jail_paths=JAIL)
    with pytest.raises(RoleVarsError, match="not a variable of role"):
        resolve_vars(SshChrootJailVars, "ssh_chroot_jail", inventory)


def test_a_bad_value_reaches_the_deploy_as_a_value_error():
    """``resolve_vars`` validates per entry, so the example's ``except`` catches it."""
    inventory = make_inventory(l2chroot_template="/tmp/mine.j2")
    with pytest.raises(ValueError, match="bundled"):
        resolve_vars(SshChrootJailVars, "ssh_chroot_jail", inventory)
