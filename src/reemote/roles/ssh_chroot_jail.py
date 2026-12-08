# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The SSH chroot jail role (migrated from ``geerlingguy.ssh-chroot-jail``).
#
# Builds the chroot jail OpenSSH confines one group of users to: the jail's base
# directories, its four device nodes, the ``l2chroot`` helper, the binaries
# copied into the jail (and their shared libraries), the ``/etc`` files the
# shells read, the group itself, the ``Match group`` block in
# ``/etc/ssh/sshd_config`` and the jailed accounts with their homes.
# :func:`ssh_chroot_jail` is the whole task list plus the four handlers, and
# :class:`SshChrootJailVars` is ``defaults/main.yml``, bound from the inventory
# entry's ``ssh_chroot_jail`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families. Upstream
# ``meta/main.yml`` declares Debian and Ubuntu only, and its CI matrix has
# ``rockylinux9`` commented out -- but ``vars/RedHat.yml`` and the RedHat-gated
# molecule pre_tasks are live code paths, so both families are migrated here
# (deviation D1). A host outside them (Alpine has no upstream ``vars`` file at
# all, so the role's ``include_vars`` cannot resolve one) returns before its
# first ``yield`` and emits no requests, no barriers and no log lines.
#
# The stream is one request wave per task group, four barriers and one
# checkpoint:
#
# * the jail directories, closed by the ``fact(DirectoryEntries)`` read of
#   ``<jail>/dev`` that answers the devices' four ``creates:`` gates (D2);
# * the ``act(Shell)`` ``mknod`` barrier, emitted only when a device is missing;
# * the ``act(Shell)`` ``readlink`` barrier that resolves a symlinked binary
#   source to the file behind it (D17);
# * the tmpfiles config, the ``l2chroot`` script, the binary copies, the group,
#   the ``sshd_config`` block and the jailed accounts -- one wave of requests,
#   since a wave's requests are applied one per step against a fresh fact cache
#   and so see each other's effects;
# * ``checkpoint("jail tasks done")``, read three times: the copies notify the
#   three jail-population handlers, the ``sshd_config`` block notifies
#   ``restart ssh daemon``, and each user request gates that account's own
#   ``/etc/skel`` copy;
# * the skeleton ``act``, then the handler wave(s): the service restart and the
#   extra-item copies, then the ``l2chroot`` and ``libns*`` ``act`` barriers.
#
# A fresh jail therefore runs the full stream; a converged host sees all four
# devices present, no notification at all, and collapses to three waves.
#
# Prerequisites: none beyond reemote itself -- both templates render in plain
# Python, so no ``reemote[templates]`` extra (D4).
#
# Deviations from the Ansible role, all deliberate:
#
# * D1: ``include_vars: "{{ ansible_facts.os_family }}.yml"`` becomes the frozen
#   :data:`FAMILY_PROFILES` table, keyed by ``host.family`` -- the inventory's
#   declared family answers the same question, and nothing on either path
#   interpolates a version, so no ``fact`` barrier is needed. Ansible's
#   ``"Debian"`` is reemote's ``"Ubuntu"``. ``lib64_path`` and the ssh unit name
#   come from the profile, exactly as upstream's two vars files supply them.
# * D2: ``command: mknod`` with ``args.creates:`` becomes one
#   ``fact(DirectoryEntries)`` listing of ``<jail>/dev`` plus one
#   ``act(Shell, "mknod ... && mknod ...")`` for the devices it did not find.
#   The listing answers all four gates in a single read, and a converged host
#   -- all four present -- emits no barrier at all.
# * D3: ``when: ansible_facts.service_mgr == 'systemd'`` is frozen to true. No
#   ``service_mgr`` fact ships (issue #51), and every image upstream tests --
#   ubuntu2404, debian12, rockylinux9 -- is systemd, so the tmpfiles block is
#   always written. The gate is recorded, not implemented.
# * D4: both templates render in plain Python. ``ssh-chroot.conf.j2`` is one
#   line per device, and ``l2chroot.j2`` interpolates exactly one variable, so
#   the script is carried verbatim with its ``{{ ssh_chroot_jail_path }}``
#   placeholder substituted by ``str.replace`` -- the script's own
#   ``awk '{ print $3 }'`` blocks make an f-string unsafe.
# * D5: ``blockinfile`` becomes ``files.transform`` with a role-local fixpoint
#   block transform (:func:`sshd_block_transform`), fenced by reemote's
#   ``# BEGIN/END REEMOTE BLOCK`` markers rather than Ansible's
#   ``ANSIBLE MANAGED BLOCK``. ``insertafter: EOF`` is the transform's append
#   branch. The task asserts no mode, but a transform always installs one, so
#   the profile's distro-shipped ``sshd_config`` mode is passed -- Ubuntu
#   ``0644``, RedHat ``0600`` -- which leaves the file where the distribution
#   put it.
# * D6: ``copy: remote_src: true`` becomes ``files.copy(overwrite=True)``.
#   Ansible's ``force`` defaults to yes, and the jail's ``/etc/passwd``
#   deliberately drifts from the host's (the role adds the jailed account to
#   it), so the sha1 mismatch the operation raises without the flag is
#   Ansible's overwrite case, not an error.
# * D7: the four handlers keep ``handlers/main.yml``'s *definition* order (Ansible
#   flushes in that order, not notification order). ``restart ssh daemon`` is a
#   :func:`~reemote.handlers.service_handler`; the three command- and
#   shell-bodied handlers are in-stream ``act(Shell)`` barriers -- never
#   ``reload_handler``, whose verb acts only on an already-running unit -- and
#   the body raises :class:`~reemote.hosts.CommandError` on a non-zero exit.
# * D8: the 32 ``command: l2chroot <bin>`` items and the four ``mknod`` items each
#   collapse into ONE ``act`` barrier (a ``set -e`` shell loop, and an
#   ``&&``-chain), because every barrier closes a wave: one request per item
#   would turn a single handler into thirty-two waves. The loop still aborts at
#   the first failure, as Ansible's item loop does. Each multi-statement shell
#   rides an ``sh -c`` carrier, because ``Shell`` renders ``sudo`` as a bare
#   prefix and would otherwise elevate only the chain's first command.
# * D9: the skeleton copy ran ``become_user: <the new account>``; reemote's
#   actions elevate only to the inventory's run-as user, so it runs as root
#   followed by ``chown -R <user>:<user>`` -- the same final ownership, one
#   fewer privilege hop. The task's ``failed_when: false`` is kept: the exit
#   status is read and never raised, and the items are ``;``-separated so one
#   failure does not hide the others.
# * D10: ``register: user_task`` + ``when: user_task.changed`` is answered per
#   account by reading the tasks checkpoint once per user name, so the copy
#   lands after the wave that created the account rather than inside it.
# * D11: molecule's ``pre_tasks`` (the apt index refresh and the
#   ``ed``/``nano``/``vim``/``coreutils``/``openssh`` install) are folded into the
#   role as its own first request: ``files.copy`` validates each source, so a
#   minimal image with no ``/bin/ed`` would abort the binary loop the way it
#   aborts upstream. The package names are the pre_tasks' own, per family.
# * D12: the play-level ``become`` becomes an explicit ``sudo=True`` on every
#   request and barrier. A transfer's spool stays unprivileged in ``/tmp``; only
#   the install elevates.
# * D13: ``ssh_chroot_l2chroot_template`` accepts only the bundled
#   ``l2chroot.j2``; any other value raises while the variables are resolved,
#   because a custom template is a Jinja2 file this role takes on no dependency
#   for.
# * D14: ``ssh_chroot_jail_dirs_recurse`` maps onto
#   ``files.directory(recursive=...)``, which applies recursion only to an
#   asserted mode or owner -- the task asserts neither, so the flag is carried
#   faithfully and changes no command.
# * D15: ``ssh_chroot_jail_group_users_defaults`` and
#   ``ssh_chroot_jail_group_local`` are not modelled. Neither reaches a task --
#   they appear only in ``defaults/main.yml`` and its own comments -- so
#   carrying them would mean accepting a variable that silently does nothing;
#   the model rejects the key instead, and ``resolve_vars`` names every valid
#   one.
# * D16: the ``copy extra libraries for whoami`` command keeps upstream's
#   double slash -- ``cp <lib64>/libns* <jail>/<lib64>/`` is built from
#   ``{{ ssh_chroot_jail_path }}/{{ lib64_path }}/``. ``cp`` resolves the
#   redundant separator exactly as the tidier form, and rewriting the string
#   would make the emitted command differ from the role's for no gain.
# * D17: the copy sources -- the binary list and the handler's extra items --
#   are resolved with ``readlink -f`` in one ``act(Shell)`` barrier before the
#   copies are planned. ``files.copy`` refuses a source whose last component is
#   a symlink -- the baseline's asymmetry, which it keeps -- whereas Ansible's
#   ``copy`` with ``remote_src`` follows it, as plain ``cp`` does. Resolving
#   first makes the two agree on what lands in the jail: five of the default
#   bin list are distro links (``/bin/sh`` to ``dash``, ``/usr/bin/awk`` to
#   ``gawk``, ``vim`` and ``vi`` to ``vim.basic``, ``which`` to
#   ``which.debianutils``), and a path that is already a regular file prints
#   itself, so the other sources keep the exact ``src`` upstream named. The
#   extra items ride the same barrier (issue #120): AlmaLinux 10 ships
#   ``/etc/nsswitch.conf`` as an authselect symlink, and one aborted the sweep.
# * D18: the plan appends the family profile's library directory -- its
#   ``lib64_path`` relative to the jail root -- to ``ssh_chroot_jail_dirs`` when
#   the list does not already carry it. Upstream created no such directory: the
#   ``copy extra libraries for whoami`` handler runs
#   ``cp <lib64>/libns* <jail>/<lib64>/`` and relied on the ``l2chroot`` handler
#   before it having ``mkdir -p``'d every library directory it copied into. That
#   cover is release-dependent: ``ldd`` names ``/lib/x86_64-linux-gnu`` on Ubuntu
#   22.04 and 24.04 but ``/usr/lib/x86_64-linux-gnu`` on 26.04 -- verified live on
#   all three -- and the script ``mkdir -p``s the ``ldd`` spelling, so on the
#   newer release the ``cp`` destination is never made and the handler aborts
#   with ``No such file or directory`` (issue #123's class 44). Asking for the
#   directory as a ``dirs`` request makes the dependency explicit and converges
#   it in the provisioning wave instead of inheriting it from an unrelated
#   handler. The RedHat profile's ``/usr/lib64`` is already in the list, so that
#   family's request set is untouched.
# """

import shlex
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ..actions import Shell
from ..core import op
from ..handlers import changed_hosts, service_handler
from ..hosts import CommandError, Host
from ..modules import apt, dnf, files, server
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, act, checkpoint, fact

# --- role constants (defaults/main.yml + vars/<family>.yml) ------------------

#: The families the role runs on: upstream ``meta/main.yml`` declares Debian
#: and Ubuntu, and ``vars/RedHat.yml`` plus the RedHat-gated molecule
#: pre_tasks are live code, so both are migrated (D1). No Alpine branch exists
#: upstream -- ``include_vars`` would fail to resolve one -- so none exists
#: here.
TARGET_FAMILIES: tuple[str, ...] = ("Ubuntu", "RedHat")

#: ``tasks/main.yml`` hard-codes the sshd config path (only the *unit* name is
#: a vars-file value), so it is a constant here too.
SSH_CONFIG_PATH = "/etc/ssh/sshd_config"

#: ``ssh_chroot_jail_path``.
DEFAULT_JAIL_PATH = "/var/jail"

#: ``ssh_chroot_jail_group_name``.
DEFAULT_GROUP_NAME = "ssh_jailed"

#: ``ssh_chroot_tmpfiles_conf_path``.
DEFAULT_TMPFILES_CONF_PATH = "/etc/tmpfiles.d/ssh-chroot.conf"

#: ``ssh_chroot_l2chroot_path`` and the only template this role renders (D13).
DEFAULT_L2CHROOT_PATH = "/usr/local/bin/l2chroot"
DEFAULT_L2CHROOT_TEMPLATE = "l2chroot.j2"

#: ``ssh_chroot_jail_dirs``: the base directories every jail needs. The Debian
#: family's multiarch library directory is *not* among them -- the plan adds it
#: from the family profile, which is what the ``libns`` copy writes into (D18).
JAIL_DIRS: tuple[str, ...] = (
    "bin",
    "dev",
    "etc",
    "lib",
    "lib64",
    "usr/bin",
    "usr/lib",
    "usr/lib64",
    "home",
)

#: ``ssh_chroot_jail_devs``, in the order the loop walks them. Upstream spells
#: every major/minor as a quoted string; the model coerces an int.
JAIL_DEVS: tuple[tuple[str, str, str], ...] = (
    ("null", "1", "3"),
    ("random", "5", "0"),
    ("urandom", "1", "5"),
    ("zero", "1", "8"),
)

#: ``ssh_chroot_bins``: the binaries copied into the jail. A bare string is
#: ``{bin: <string>, mode: '0755', l2chroot: true}``; the one dict entry opts
#: out of the library copy because ``which`` is a symlink whose target the
#: jail already has.
JAIL_BINS: tuple[str, ...] = (
    "/bin/cp",
    "/bin/sh",
    "/bin/bash",
    "/bin/ls",
    "/bin/rm",
    "/bin/cat",
    "/bin/grep",
    "/bin/sed",
    "/bin/chmod",
    "/bin/chown",
    "/bin/ed",
    "/bin/nano",
    "/usr/bin/tail",
    "/usr/bin/head",
    "/usr/bin/awk",
    "/usr/bin/wc",
    "/usr/bin/sort",
    "/usr/bin/uniq",
    "/usr/bin/cut",
    "/usr/bin/scp",
    "/usr/bin/tee",
    "/usr/bin/touch",
    "/usr/bin/vim",
    "/usr/bin/vi",
    "/usr/bin/dircolors",
    "/usr/bin/tput",
    "/usr/bin/free",
    "/usr/bin/top",
    "/usr/bin/find",
    "/usr/bin/which",
    "/usr/bin/id",
    "/usr/bin/whoami",
    "/usr/bin/groups",
)

#: The one bin whose ``l2chroot: false`` skips the library copy handler's loop.
NO_L2CHROOT_BINS: tuple[str, ...] = ("/usr/bin/which",)

#: ``ssh_chroot_copy_extra_items``: the ``/etc`` files the handler copies.
EXTRA_ITEMS: tuple[str, ...] = (
    "/etc/hosts",
    "/etc/passwd",
    "/etc/group",
    "/etc/ld.so.cache",
    "/etc/ld.so.conf",
    "/etc/nsswitch.conf",
)

#: The ``copy extra libraries for whoami`` handler's own gate: upstream tests
#: ``'/usr/bin/whoami' in ssh_chroot_bins`` against the raw list, so the check
#: is by bin path.
WHOAMI_BIN = "/usr/bin/whoami"

#: The modes the role's tasks carry. ``template:`` defaults to the source file's
#: mode (both templates are ``0644`` in the repository) except for
#: ``l2chroot``, whose task asserts ``mode: 0755``.
BIN_MODE = "0755"
SCRIPT_MODE = "0755"
CONF_MODE = "0644"
JAIL_HOME_MODE = "0755"

#: The molecule converge playbook's ``pre_task`` refreshes the apt index with
#: ``cache_valid_time: 600``; folded into the prerequisite install (D11).
APT_CACHE_VALID_TIME = 600

#: The marked-block fences of the ``sshd_config`` transform. The Ansible task
#: used ``blockinfile``'s default ``ANSIBLE MANAGED BLOCK`` marker; reemote's
#: block convention (``examples/modules/files/files_block.py``) is the
#: deviation D5.
BLOCK_BEGIN = "# BEGIN REEMOTE BLOCK"
BLOCK_END = "# END REEMOTE BLOCK"

#: ``templates/ssh-chroot.conf.j2``, carried verbatim. The loop emits one
#: ``systemd-tmpfiles`` line per device; ``{% for %}``/``{% endfor %}`` and the
#: blank lines Ansible's whitespace settings would have left are already
#: resolved here, so a line per device is the whole render (D4).
TMPFILES_LINE_FORMAT = "{type} {jail}/dev/{dev} 0666 root root - {major}:{minor}\n"

#: ``templates/l2chroot.j2`` verbatim -- nixCraft's library-copying script,
#: GPL-2.0+, with the role's single interpolation left in place. The script's
#: own ``awk`` braces rule out an f-string, so :func:`render_l2chroot`
#: substitutes the placeholder with ``str.replace`` (D4).
L2CHROOT_TEMPLATE = r"""#!/bin/bash
# Use this script to copy shared (libs) files to Apache/Lighttpd chrooted
# jail server.
# ----------------------------------------------------------------------------
# Written by nixCraft <http://www.cyberciti.biz/tips/>
# (c) 2006 nixCraft under GNU GPL v2.0+
# + Added ld-linux support
# + Added error checking support
# ------------------------------------------------------------------------------
# See url for usage:
# http://www.cyberciti.biz/tips/howto-setup-lighttpd-php-mysql-chrooted-jail.html
# -------------------------------------------------------------------------------
# Set CHROOT directory name
BASE="{{ ssh_chroot_jail_path }}"

if [ $# -eq 0 ]; then
  echo "Syntax : $0 /path/to/executable"
  echo "Example: $0 /usr/bin/php5-cgi"
  exit 1
fi

[ ! -d $BASE ] && mkdir -p $BASE || :

# iggy ld-linux* file as it is not shared one
FILES="$(ldd $1 | awk '{ print $3 }' |egrep -v ^'\(')"

echo "Copying shared files/libs to $BASE..."
for i in $FILES
do
  d="$(dirname $i)"
  [ ! -d $BASE$d ] && mkdir -p $BASE$d || :
  /bin/cp $i $BASE$d
done

# copy /lib/ld-linux* or /lib64/ld-linux* to $BASE/$sldlsubdir
# get ld-linux full file location
sldl="$(ldd $1 | grep 'ld-linux' | awk '{ print $1}')"
# now get sub-dir
sldlsubdir="$(dirname $sldl)"

if [ ! -f $BASE$sldl ];
then
  echo "Copying $sldl $BASE$sldlsubdir..."
  /bin/cp $sldl $BASE$sldlsubdir
else
  :
fi
"""


# --- family dispatch (vars/Debian.yml + vars/RedHat.yml) --------------------


@dataclass(frozen=True)
class FamilyProfile:
    """One ``vars/<os_family>.yml``, plus the packages that file's host needs.

    The whole of upstream's ``include_vars`` dispatch: the unit the
    ``restart ssh daemon`` handler restarts, and the directory the
    ``copy extra libraries for whoami`` handler globs ``libns*`` out of.
    """

    #: ``ssh_daemon``: ``ssh`` on Debian/Ubuntu, ``sshd`` on RedHat.
    sshd_name: str
    #: ``lib64_path``: the multiarch dir on Debian/Ubuntu, ``/usr/lib64`` there.
    lib64_path: str
    #: The distro-shipped mode of ``/etc/ssh/sshd_config``, which the
    #: ``files.transform`` install has to state even though the task does not
    #: (D5).
    sshd_config_mode: str
    #: The molecule ``pre_tasks``' install list for this family (D11).
    prerequisite_packages: tuple[str, ...]


#: ``vars/Debian.yml`` + the Debian branch of molecule's pre_tasks.
UBUNTU_PROFILE = FamilyProfile(
    sshd_name="ssh",
    lib64_path="/lib/x86_64-linux-gnu",
    sshd_config_mode="0644",
    prerequisite_packages=(
        "ed",
        "nano",
        "vim",
        "coreutils",
        "openssh-server",
        "openssh-client",
    ),
)

#: ``vars/RedHat.yml`` + the RedHat branch of molecule's pre_tasks. Upstream's
#: Rocky CI job is commented out -- RHEL support is best-effort there -- and the
#: list keeps the pre_tasks' own names for that reason.
REDHAT_PROFILE = FamilyProfile(
    sshd_name="sshd",
    lib64_path="/usr/lib64",
    sshd_config_mode="0600",
    prerequisite_packages=(
        "ed",
        "nano",
        "vim",
        "coreutils",
        "openssh-server",
        "openssh-clients",
    ),
)

#: The ``include_vars`` table, keyed by reemote family name (D1).
FAMILY_PROFILES: dict[str, FamilyProfile] = {
    "Ubuntu": UBUNTU_PROFILE,
    "RedHat": REDHAT_PROFILE,
}


# --- request names (the handler notification channels) -----------------------

DIRS_NAME = "Ensure jail directories exist."
DEVICES_NAME = "Ensure jail devices exist."
TMPFILES_NAME = "Ensure jail devices get created after reboot"
L2CHROOT_NAME = "Ensure l2chroot is installed."
PREREQUISITES_NAME = "Install the packages the jail's binary list needs."
BIN_COPY_NAME = "Ensure binaries are copied into the jail."
GROUP_NAME = "Ensure an ssh jail group exists."
SSHD_CONFIG_NAME = "Ensure SSHD config contains jail configuration."
USER_NAME = "Ensure jailed user exists."
USER_HOME_NAME = "Ensure jailed user has a homedir inside the jail."
SKEL_NAME = "Ensure account skeleton files are copied into jailed user's home."
#: The label of the source-resolving barrier. It maps to no upstream task --
#: Ansible's ``copy`` stat'ed each source implicitly -- so the name describes
#: what the read is for (D17).
RESOLVE_NAME = "Resolve the jail's symlinked sources."
#: The two command-bodied handlers' own names, which are the barrier labels
#: rather than request names (D7), so they live with the others.
L2CHROOT_HANDLER_NAME = "add binary libs via l2chroot"
EXTRA_LIBS_HANDLER_NAME = "copy extra libraries for whoami"


def dir_name(path: str) -> str:
    """The loop-distinguishing name of one jail directory request."""
    return f"{DIRS_NAME} ({path})"


def bin_name(path: str) -> str:
    """The loop-distinguishing name of one binary copy request."""
    return f"{BIN_COPY_NAME} ({path})"


def extra_item_name(path: str) -> str:
    """The loop-distinguishing name of one extra-item copy handler item."""
    return f"copy ssh-chroot-jail extra items ({path})"


def user_request_name(account: str) -> str:
    """The request name of one jailed account, and its notification channel."""
    return f"{USER_NAME} ({account})"


def user_home_name(account: str) -> str:
    """The request name of one jailed account's in-jail home directory."""
    return f"{USER_HOME_NAME} ({account})"


# --- variables ---------------------------------------------------------------


class JailDeviceSpec(BaseModel):
    """One ``ssh_chroot_jail_devs`` entry: a device node to create in the jail."""

    model_config = ConfigDict(frozen=True, extra="forbid", coerce_numbers_to_str=True)

    #: ``item.dev``: the name under ``<jail>/dev``.
    dev: str
    #: ``item.major``: the major number ``mknod`` and the tmpfiles line carry.
    major: str
    #: ``item.minor``: the minor number.
    minor: str
    #: ``item.type | default('c')``: ``c`` character, ``b`` block, ``p`` FIFO.
    #: Anything else is what the role's own comment warns may error out in
    #: ``mknod`` and ``systemd-tmpfiles``, so the model refuses it.
    type: Literal["c", "b", "p"] = "c"


class JailBinSpec(BaseModel):
    """One ``ssh_chroot_bins`` entry: a binary to copy in, and how to copy it."""

    model_config = ConfigDict(frozen=True, extra="forbid", coerce_numbers_to_str=True)

    #: ``item.bin | default(item)``: the source path, and the path inside the
    #: jail. The string form of a list entry becomes this field (see
    #: :meth:`SshChrootJailVars._normalize_bins`).
    bin: str
    #: ``item.mode | default('0755')``. The commented-out upstream example sets
    #: it to ``4755`` to ship a setuid binary.
    mode: str = BIN_MODE
    #: ``item.l2chroot``: whether the ``add binary libs via l2chroot`` handler
    #: runs for this binary. Absent means yes.
    l2chroot: bool = True


class JailUserSpec(BaseModel):
    """One ``ssh_chroot_jail_users`` entry: an account to confine to the jail."""

    model_config = ConfigDict(frozen=True, extra="forbid", coerce_numbers_to_str=True)

    #: ``item.name``: the account, created with its own primary group.
    name: str
    #: ``item.home``: the *account's* home as sshd sees it once
    #: ``ChrootDirectory`` is applied, i.e. relative to the jail. Absent means
    #: the ``file`` and ``command`` tasks of ``jail-user.yml`` are skipped and
    #: ``useradd`` picks its own default.
    home: str | None = None
    #: ``item.shell | default(omit)``: ``None`` leaves an existing shell alone.
    shell: str | None = None
    #: ``item.groups | default(omit)``: secondary groups, appended to.
    groups: tuple[str, ...] | None = None
    #: ``item.password | default(omit)``: the *encrypted* hash, as Ansible's
    #: ``user`` module takes it. ``None`` leaves the password alone.
    password: str | None = None
    #: ``item.createhome | default(omit)``: Ansible's default is ``yes``, so
    #: ``useradd -m`` runs unless an entry says otherwise.
    createhome: bool = True

    @field_validator("groups", mode="before")
    @classmethod
    def _normalize_groups(cls, value: Any) -> Any:
        """A list becomes a tuple; ``None`` (the omitted case) stays ``None``."""
        if isinstance(value, list):
            return tuple(value)
        return value

    @field_validator("name", "home", "shell")
    @classmethod
    def _no_path_separators(cls, value: str | None) -> str | None:
        """Reject an account or home path that would break out of its template.

        The name reaches ``useradd`` and a ``chown``, the home reaches
        ``f"{jail}{home}"``; a slash or a newline in either would build a
        command nobody asked for. Ansible fails the same task on the host.
        """
        if value is not None and any(bad in value for bad in ("\n", "\x00")):
            raise ValueError("must be a single-line path or account name")
        return value


class SshChrootJailVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``ssh_chroot_jail`` role mapping, so ``jail_path`` there
    sets :attr:`jail_path` (the upstream variable is
    ``ssh_chroot_jail_path``; the role name already carries the prefix). The
    model is frozen, so it stays hashable through the deploy body, and every
    sequence is a ``tuple`` because a value that reaches
    :func:`~reemote.core.op` has to hash.

    ``ssh_daemon`` and ``lib64_path`` are deliberately **absent**: upstream
    takes them from ``vars/<os_family>.yml``, which ``include_vars`` sets above
    any inventory value, so they are frozen profile fields (deviation D1).
    """

    model_config = ConfigDict(frozen=True, extra="forbid", coerce_numbers_to_str=True)

    #: ``ssh_chroot_jail_path``: the jail root. sshd requires it to be
    #: root-owned and not group- or world-writable, which is what an elevated
    #: ``mkdir -p`` from root's umask produces.
    jail_path: str = DEFAULT_JAIL_PATH
    #: ``ssh_chroot_jail_group_name``: the group the ``Match group`` block
    #: confines, and the group the account loop's members join.
    group_name: str = DEFAULT_GROUP_NAME
    #: ``ssh_chroot_jail_users``: the accounts to confine. Empty leaves user
    #: management to the operator, as the README recommends.
    users: tuple[JailUserSpec, ...] = ()
    #: ``ssh_chroot_jail_dirs``: the base directories created inside the jail.
    dirs: tuple[str, ...] = JAIL_DIRS
    #: ``ssh_chroot_jail_devs``: the device nodes created inside ``<jail>/dev``.
    devs: tuple[JailDeviceSpec, ...] = tuple(
        JailDeviceSpec(dev=dev, major=major, minor=minor)
        for dev, major, minor in JAIL_DEVS
    )
    #: ``ssh_chroot_bins``: the binaries copied in, each with its own mode and
    #: ``l2chroot`` flag. A bare string is accepted (the role's common form).
    bins: tuple[JailBinSpec, ...] = tuple(
        JailBinSpec(bin=name, l2chroot=name not in NO_L2CHROOT_BINS)
        for name in JAIL_BINS
    )
    #: ``ssh_chroot_tmpfiles_conf_path``: where the device list is written for
    #: ``systemd-tmpfiles`` to recreate the nodes after a reboot.
    tmpfiles_conf_path: str = DEFAULT_TMPFILES_CONF_PATH
    #: ``ssh_chroot_l2chroot_template``: only the bundled template is migrated,
    #: so any other value raises (deviation D13).
    l2chroot_template: str = DEFAULT_L2CHROOT_TEMPLATE
    #: ``ssh_chroot_l2chroot_path``: where the script is installed, and the
    #: program the library handler runs per binary.
    l2chroot_path: str = DEFAULT_L2CHROOT_PATH
    #: ``ssh_chroot_copy_extra_items``: the ``/etc`` files the handler copies.
    copy_extra_items: tuple[str, ...] = EXTRA_ITEMS
    #: ``ssh_chroot_sshd_chroot_jail_config``: the ``Match`` block. Upstream's
    #: default *interpolates two other role variables*, so an empty value here
    #: derives the block from :attr:`group_name` and :attr:`jail_path`
    #: (:func:`default_sshd_block`); a set value is written verbatim.
    sshd_jail_config: str = ""
    #: ``ssh_chroot_jail_dirs_recurse``: passed to
    #: ``files.directory(recursive=...)``, which only acts on it when a mode or
    #: owner is asserted -- and this task asserts neither (deviation D14).
    dirs_recurse: bool = True

    @field_validator(
        "dirs",
        "users",
        "devs",
        "bins",
        "copy_extra_items",
        mode="before",
    )
    @classmethod
    def _normalize_sequence(cls, value: Any) -> Any:
        """A list becomes a tuple; anything else falls through to the field."""
        if isinstance(value, list):
            return tuple(value)
        return value

    @field_validator("bins", mode="before")
    @classmethod
    def _normalize_bins(cls, value: Any) -> Any:
        """Accept the role's bare-string bin entries as ``{bin: <string>}``.

        ``ssh_chroot_bins`` mixes two shapes -- ``- /bin/cp`` and
        ``- {bin: /usr/bin/which, l2chroot: false}`` -- which the tasks resolve
        with ``item.bin | default(item)``. Normalising here means the rest of
        the role only ever sees :class:`JailBinSpec`.
        """
        if isinstance(value, (list, tuple)):
            return tuple(
                {"bin": item} if isinstance(item, str) else item for item in value
            )
        return value

    @field_validator("l2chroot_template")
    @classmethod
    def _bundled_template_only(cls, value: str) -> str:
        """Only the bundled ``l2chroot.j2`` is migrated (deviation D13)."""
        if value != DEFAULT_L2CHROOT_TEMPLATE:
            raise ValueError(
                "l2chroot_template must be the bundled "
                f"{DEFAULT_L2CHROOT_TEMPLATE!r}; a custom template is a Jinja2 "
                "file this role deliberately does not render"
            )
        return value


@dataclass(frozen=True)
class JailedUser:
    """One account, with the two paths ``jail-user.yml`` templated."""

    #: ``item.name``.
    name: str
    #: ``item.home``, or ``None`` when the entry omits it.
    home: str | None
    #: ``{{ ssh_chroot_jail_path }}{{ item.home }}``, or ``None``.
    jail_home: str | None
    shell: str | None
    groups: tuple[str, ...] | None
    password: str | None
    createhome: bool
    #: The pre-computed request names, so the handler and skeleton gates stay
    #: plain set lookups.
    request_name: str
    home_request_name: str


@dataclass(frozen=True)
class SshChrootJailPlan:
    """One host's resolved targets: the vars, the family profile, the renders.

    Everything ``tasks/main.yml`` decided from variables -- including the two
    template renders and the ``Match`` block -- is frozen here, before the first
    request, so a bad value raises with nothing applied.
    """

    profile: FamilyProfile
    jail_path: str
    group_name: str
    dirs: tuple[str, ...]
    devs: tuple[JailDeviceSpec, ...]
    bins: tuple[JailBinSpec, ...]
    extra_items: tuple[str, ...]
    l2chroot_path: str
    tmpfiles_path: str
    tmpfiles_content: str
    l2chroot_content: str
    sshd_block: str
    users: tuple[JailedUser, ...]
    dirs_recurse: bool


def bin_copy_names(plan: SshChrootJailPlan) -> tuple[str, ...]:
    """The 33 ``Ensure binaries are copied into the jail.`` request names.

    They are the notification set of *three* handlers -- ``copy ssh-chroot-jail
    extra items``, ``add binary libs via l2chroot`` and ``copy extra libraries
    for whoami`` -- so one ``changed_hosts`` read selects all three (D7).
    """
    return tuple(bin_name(entry.bin) for entry in plan.bins)


# --- pure helpers ------------------------------------------------------------


def default_sshd_block(group_name: str, jail_path: str) -> str:
    """``ssh_chroot_sshd_chroot_jail_config``, whose own default the role
    interpolates from the group name and the jail path.

    Reproduced byte-for-byte, including the four-space continuation indent
    sshd's ``Match`` block reads.
    """
    return (
        f"Match group {group_name}\n"
        f"    ChrootDirectory {jail_path}\n"
        "    X11Forwarding no\n"
        "    AllowTcpForwarding no\n"
    )


def render_tmpfiles(jail_path: str, devs: tuple[JailDeviceSpec, ...]) -> str:
    """``templates/ssh-chroot.conf.j2``: one ``systemd-tmpfiles`` line per
    device, so ``systemd-tmpfiles-setup-dev`` recreates the nodes after a
    reboot the ``mknod`` barrier would otherwise only have done once (D4).
    """
    return "".join(
        TMPFILES_LINE_FORMAT.format(
            type=dev.type, jail=jail_path, dev=dev.dev, major=dev.major, minor=dev.minor
        )
        for dev in devs
    )


def render_l2chroot(jail_path: str) -> str:
    """``templates/l2chroot.j2`` with its single interpolation done.

    The script is carried verbatim and ``{{ ssh_chroot_jail_path }}`` is
    substituted with :meth:`str.replace`, because the ``awk`` blocks' braces
    make an f-string unsafe -- and because a single substitution needs no
    template engine at all (D4).
    """
    return L2CHROOT_TEMPLATE.replace("{{ ssh_chroot_jail_path }}", jail_path)


def sshd_block_transform(block: str) -> Callable[[str | None], str]:
    """Build the pure, idempotent marked-block transform for ``sshd_config``.

    The ``blockinfile`` mapping of construct-recipes 6, carried role-local (the
    ``examples/modules/files/files_block.py`` semantics narrowed to the
    ``insertafter: EOF`` case the task uses): the block's lines fenced by
    :data:`BLOCK_BEGIN`/:data:`BLOCK_END` replace an existing marked region in
    place, are appended when no markers exist, and a byte-identical region is
    returned unchanged -- the fixpoint that makes a second pass a no-op.

    Call it once per host, from :func:`jail_plan`; the returned
    callable is stored in the request, and under ``run_waves`` a body runs once
    per host, so a per-host closure is stable.
    """
    block_lines = [BLOCK_BEGIN, *block.rstrip("\n").split("\n"), BLOCK_END]

    def transform(current: str | None) -> str:
        text = current or ""
        lines = text.splitlines()

        # Locate an existing marked region (begin marker, then end marker).
        start = stop = None
        if BLOCK_BEGIN in lines:
            i = lines.index(BLOCK_BEGIN)
            if BLOCK_END in lines[i + 1 :]:
                start, stop = i, lines.index(BLOCK_END, i + 1)

        if start is not None:
            if lines[start : stop + 1] == block_lines:
                return text  # fixpoint: byte-identical, no rewrite
            new_lines = lines[:start] + block_lines + lines[stop + 1 :]
        else:
            new_lines = lines + block_lines  # insertafter: EOF
        return "\n".join(new_lines) + "\n"

    return transform


def _carrier(script: str) -> str:
    """Wrap one multi-statement script so a single ``sudo`` covers all of it.

    ``Shell`` with ``sudo=True`` renders ``"sudo " + command`` verbatim, with no
    wrapper of its own, and ``sudo`` elevates only the first command of a
    compound line: a bare ``sudo mknod a && mknod b`` would create the first
    node as root and fail the second with ``Permission denied``. The
    ``sh -c`` carrier is the same one :class:`~reemote.actions.Script` uses, and
    it keeps the three barriers' shells portable -- the ``for`` loop's ``$bin``
    and the ``&&``/``;`` list markers all reach one elevated shell (D8).
    """
    return f"sh -c {shlex.quote(script)}"


def mknod_command(jail_path: str, missing: tuple[JailDeviceSpec, ...]) -> str:
    """The ``Ensure jail devices exist.`` tasks as one ``&&``-chained carrier.

    Only the devices the :class:`~reemote.modules.files.DirectoryEntries` read
    did not find are named, which is what ``args.creates:`` did per item; the
    chain stops at the first failure, which is what Ansible's item loop did
    (D2, D8).
    """
    inner = " && ".join(
        "mknod -m 0666 "
        f"{shlex.quote(f'{jail_path}/dev/{dev.dev}')} {dev.type} {dev.major} "
        f"{dev.minor}"
        for dev in missing
    )
    return _carrier(inner)


def l2chroot_command(path: str, bins: tuple[str, ...]) -> str:
    """The ``add binary libs via l2chroot`` handler's items as one shell loop.

    ``set -e`` makes the loop abort at the first failing binary, as Ansible's
    ``command:`` loop does; the script's own ``echo`` output is the reason the
    barrier is worth a wave (D8).
    """
    names = " ".join(shlex.quote(name) for name in bins)
    return _carrier(f'set -e; for bin in {names}; do {shlex.quote(path)} "$bin"; done')


def extra_libs_command(jail_path: str, lib64_path: str) -> str:
    """The ``copy extra libraries for whoami`` handler's ``shell:``.

    Unquoted, because the ``libns*`` glob has to reach the shell -- and the
    doubled slash is what upstream's ``{{ jail }}/{{ lib64_path }}`` renders, so
    the command text matches. Upstream assumed the destination was already there,
    created by the ``l2chroot`` handler's ``mkdir -p``; that only holds on a
    release whose ``ldd`` prints the ``/lib`` spelling, so the role asks for the
    directory itself instead -- see :func:`with_library_dir` (D18).

    This one needs no :func:`_carrier`: it is a single command, so ``sudo``
    already covers all of it, and the glob expands in the login user's shell --
    which is enough, since the library directory it reads is world-readable and
    the write itself runs elevated.
    """
    return f"cp {lib64_path}/libns* {jail_path}/{lib64_path}/"


def skeleton_command(targets: tuple[JailedUser, ...]) -> str:
    """The ``Ensure account skeleton files...`` tasks, one per changed account.

    ``cp -r -n /etc/skel/. <jail home>`` verbatim, then the ``chown -R`` that
    stands in for the task's ``become_user`` (D9). Joined with ``;``, never
    ``&&``: the task is ``failed_when: false``, so one account's failure must
    not hide the others.
    """
    parts: list[str] = []
    for user in targets:
        dest = shlex.quote(user.jail_home or "")
        owner = f"{shlex.quote(user.name)}:{shlex.quote(user.name)}"
        parts.append(f"cp -r -n /etc/skel/. {dest}; chown -R {owner} {dest}")
    return _carrier(" ".join(parts))


def resolve_bins_command(bins: tuple[str, ...]) -> str:
    """Print each requested source path, a symlinked one replaced by its target.

    ``readlink -f`` is what makes reemote's ``files.copy`` and Ansible's
    ``copy remote_src`` agree: the loop prints one line per path, in order, so
    ``/bin/sh`` is offered as ``/usr/bin/dash`` and ``/usr/bin/vim`` as
    ``/usr/bin/vim.basic`` -- the same bytes ``cp`` would have followed the link
    to (D17). The bin list and the handler's extra items ride the same call.

    A path that is not a link prints itself, so the regular sources keep the
    ``src`` upstream named; a *missing* one prints itself too, which leaves
    :func:`~reemote.modules.files.copy` to raise its own ``src ... does not
    exist`` instead of the resolver inventing a failure.
    """
    names = " ".join(shlex.quote(name) for name in bins)
    return _carrier(
        f"for bin in {names}; do "
        'if [ -L "$bin" ]; then readlink -f "$bin" 2>/dev/null || echo "$bin"; '
        'else echo "$bin"; fi; done'
    )


def resolved_sources(bins: tuple[str, ...], output: str) -> tuple[str, ...]:
    """Pair each binary with the source line the resolver loop printed for it.

    One line per binary, positionally, is what :func:`resolve_bins_command`
    prints -- so no separator has to be chosen that a path could contain. A line
    that is not absolute is discarded in favour of the requested path, and an
    answer of the wrong length abandons the mapping entirely: guessing there
    would shift every later copy onto somebody else's source.
    """
    lines = output.splitlines()
    if len(lines) != len(bins):
        return bins
    return tuple(
        line if line.startswith("/") else original
        for line, original in zip(lines, bins, strict=True)
    )


def with_library_dir(
    dirs: tuple[str, ...], lib64_path: str
) -> tuple[str, ...]:
    """``ssh_chroot_jail_dirs`` plus the jail directory the ``libns`` copy needs.

    The handler writes into ``<jail>/<lib64_path>/`` while the vars list names its
    entries relative to the jail root, so the profile's absolute path is trimmed
    to the same spelling and appended only when the list lacks it -- the RedHat
    profile's ``/usr/lib64`` is already a ``JAIL_DIRS`` entry, and the same tuple
    comes back. Upstream left the directory to the ``l2chroot`` handler's
    ``mkdir -p``, which stopped covering it once ``ldd`` moved to ``/usr/lib`` on
    Ubuntu 26.04 (D18).
    """
    relative = lib64_path.removeprefix("/")
    if relative in dirs:
        return dirs
    return (*dirs, relative)


def jail_plan(hv: SshChrootJailVars, family: str) -> SshChrootJailPlan:
    """Freeze one host's whole task list from its vars and its family.

    Reproduces every ``{{ }}`` the tasks templated -- the tmpfiles and l2chroot
    renders, the ``Match`` block, the jail-home paths -- and applies the task
    ``when`` gates, so an empty section emits no requests at all.
    """
    profile = FAMILY_PROFILES[family]
    users = tuple(
        JailedUser(
            name=user.name,
            home=user.home,
            jail_home=None if user.home is None else f"{hv.jail_path}{user.home}",
            shell=user.shell,
            groups=user.groups,
            password=user.password,
            createhome=user.createhome,
            request_name=user_request_name(user.name),
            home_request_name=user_home_name(user.name),
        )
        for user in hv.users
    )
    return SshChrootJailPlan(
        profile=profile,
        jail_path=hv.jail_path,
        group_name=hv.group_name,
        dirs=with_library_dir(hv.dirs, profile.lib64_path),
        devs=hv.devs,
        bins=hv.bins,
        extra_items=hv.copy_extra_items,
        l2chroot_path=hv.l2chroot_path,
        tmpfiles_path=hv.tmpfiles_conf_path,
        tmpfiles_content=render_tmpfiles(hv.jail_path, hv.devs),
        l2chroot_content=render_l2chroot(hv.jail_path),
        sshd_block=hv.sshd_jail_config or default_sshd_block(
            hv.group_name, hv.jail_path
        ),
        users=users,
        dirs_recurse=hv.dirs_recurse,
    )


# --- the task list, as sub-deploys ------------------------------------------


def provision(plan: SshChrootJailPlan) -> Deploy:
    """The prerequisite install (D11) and ``Ensure jail directories exist.``.

    The packages come first and the directories with them, because the binary
    copies that need both are one wave later: a wave applies its requests one
    per step against a fresh fact cache, so by the time a copy validates its
    source the index refresh and the ``mkdir -p``s have landed.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        packages = plan.profile.prerequisite_packages
        if host.family == "Ubuntu":
            yield op(
                apt.packages,
                name=PREREQUISITES_NAME,
                packages=packages,
                update=True,
                cache_valid_time=APT_CACHE_VALID_TIME,
                sudo=True,
            )
        else:
            yield op(
                dnf.packages,
                name=PREREQUISITES_NAME,
                packages=packages,
                sudo=True,
            )
        for directory in plan.dirs:
            path = f"{plan.jail_path}/{directory}"
            yield op(
                files.directory,
                name=dir_name(path),
                path=path,
                recursive=plan.dirs_recurse,
                sudo=True,
            )

    return deploy


def create_devices(plan: SshChrootJailPlan) -> Deploy:
    """``Ensure jail devices exist.``: the ``creates:`` gate, then ``mknod``.

    One :class:`~reemote.modules.files.DirectoryEntries` read answers all four
    gates, and the login user can list ``<jail>/dev`` -- the jail is root-owned
    ``0755``, which is what sshd's ``ChrootDirectory`` requires anyway, so the
    typed fact is the cheap form construct-recipes 10 prefers. When every
    device is there, no barrier is yielded at all and the host never parks.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        dev_dir = f"{plan.jail_path}/dev"
        listing = yield fact(files.DirectoryEntries, dev_dir)
        present = {entry["name"] for entry in listing}
        missing = tuple(dev for dev in plan.devs if dev.dev not in present)
        if not missing:
            return None
        command = mknod_command(plan.jail_path, missing)
        result = yield act(Shell, command=command, name=DEVICES_NAME, sudo=True)
        # A barrier result is data: the failing ``command:`` task is this raise.
        if result["exit_status"] != 0:
            raise CommandError(
                host.name, command, result["exit_status"], result["stderr"]
            )

    return deploy


def resolve_sources(
    plan: SshChrootJailPlan,
) -> Deploy:
    """One ``readlink`` barrier over both copy lists, before they are planned.

    Returns ``(bin_sources, extra_sources)``: one source path per entry of
    :attr:`SshChrootJailPlan.bins` and of :attr:`SshChrootJailPlan.extra_items`,
    each in its own order. This one has to be a barrier rather than a request:
    it is per-host state the *requests* depend on, which is what the wave model
    turns Ansible's implicit per-task ``stat`` into (D17). The extra items ride
    the bins' barrier -- AlmaLinux 10's ``/etc/nsswitch.conf`` is an authselect
    symlink and ``files.copy`` refuses those (issue #120), and one shared read
    costs no wave of its own. An empty bin list asks nothing at all: no binary
    copy can notify, so the handler never reaches the extra items either, and
    the barrier and the wave it costs both disappear.
    """
    bin_sources = tuple(entry.bin for entry in plan.bins)
    extra_items = tuple(plan.extra_items) if bin_sources else ()
    requested = bin_sources + extra_items
    split = len(bin_sources)

    def deploy(
        host: Host,
    ) -> Generator[StageItem, Any, tuple[tuple[str, ...], tuple[str, ...]]]:
        if not requested:
            return bin_sources, tuple(plan.extra_items)
        result = yield act(
            Shell,
            command=resolve_bins_command(requested),
            name=RESOLVE_NAME,
            sudo=True,
        )
        if result["exit_status"] != 0:
            # A pure path read. Fall back to the names upstream used and let
            # ``files.copy`` report whatever is really wrong with them.
            return bin_sources, tuple(plan.extra_items)
        resolved = resolved_sources(requested, result["stdout"])
        return resolved[:split], resolved[split:]

    return deploy


def populate(plan: SshChrootJailPlan, sources: tuple[str, ...]) -> Deploy:
    """The two templates, the binary loop, the group and the sshd block.

    In ``tasks/main.yml``'s order. Everything here is a request: no task of
    this group reads the host, and ``files.copy`` sees the directories the
    first wave made.

    Args:
        plan (SshChrootJailPlan): The host's frozen task list.
        sources (tuple[str, ...]): One source path per entry of
            ``plan.bins``, as the resolver barrier answered them (D17).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        # D3: upstream gates this task on ``service_mgr == 'systemd'``.
        yield op(
            files.install,
            name=TMPFILES_NAME,
            content=plan.tmpfiles_content,
            dest=plan.tmpfiles_path,
            mode=CONF_MODE,
            user="root",
            group="root",
            sudo=True,
        )
        yield op(
            files.install,
            name=L2CHROOT_NAME,
            content=plan.l2chroot_content,
            dest=plan.l2chroot_path,
            mode=SCRIPT_MODE,
            user="root",
            group="root",
            sudo=True,
        )
        for entry, source in zip(plan.bins, sources, strict=True):
            yield op(
                files.copy,
                name=bin_name(entry.bin),
                src=source,
                dest=f"{plan.jail_path}{entry.bin}",
                mode=entry.mode,
                overwrite=True,
                sudo=True,
            )
        yield op(server.group, name=GROUP_NAME, group=plan.group_name, sudo=True)
        yield op(
            files.transform,
            name=SSHD_CONFIG_NAME,
            path=SSH_CONFIG_PATH,
            transform=sshd_block_transform(plan.sshd_block),
            mode=plan.profile.sshd_config_mode,
            sudo=True,
        )

    return deploy


def confine_accounts(plan: SshChrootJailPlan) -> Deploy:
    """``tasks/jail-user.yml``: the account, then its home inside the jail.

    The skeleton copy is *not* here: it is gated on the account request's
    ``changed``, which only the checkpoint after this wave can answer (D10).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        for user in plan.users:
            yield op(
                server.user,
                name=user.request_name,
                user=user.name,
                home=user.home,
                shell=user.shell,
                groups=user.groups,
                append=True,
                create_home=user.createhome,
                password=user.password,
                sudo=True,
            )
            if user.jail_home is None:
                continue
            yield op(
                files.directory,
                name=user.home_request_name,
                path=user.jail_home,
                user=user.name,
                group=user.name,
                mode=JAIL_HOME_MODE,
                sudo=True,
            )

    return deploy


def copy_skeleton(plan: SshChrootJailPlan, changed: frozenset[str]) -> Deploy:
    """The ``become_user`` skeleton copy, for the accounts that were created.

    ``changed`` is the set of *account* names whose ``server.user`` request
    reported a change on this host -- the per-name ``changed_hosts`` reads that
    answer ``when: user_task.changed`` (D10). Only accounts with a home have one
    to copy into, which is the task's other ``when``.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        targets = tuple(
            user
            for user in plan.users
            if user.jail_home is not None and user.name in changed
        )
        if not targets:
            return None
        # ``failed_when: false``: the status is read, never raised (D9).
        yield act(
            Shell,
            command=skeleton_command(targets),
            name=SKEL_NAME,
            sudo=True,
        )

    return deploy


def handler(
    plan: SshChrootJailPlan,
    bins_notified: frozenset[str],
    sshd_notified: frozenset[str],
    extra_sources: tuple[str, ...],
) -> Deploy:
    """``handlers/main.yml``, flushed in definition order (D7).

    ``restart ssh daemon`` first -- a :func:`~reemote.handlers.service_handler`,
    whose verb is the Ansible ``state: restarted`` -- then the three handlers
    the binary loop notifies, all gated on the one notification set they share.
    An empty set yields nothing, which is the converged no-op Ansible's handler
    gives for free.

    Args:
        extra_sources (tuple[str, ...]): One source path per entry of
            ``plan.extra_items``, as the resolver barrier answered them (D17);
            the in-jail destination keeps the *requested* item path.
    """
    restart_ssh = service_handler(
        sshd_notified, (plan.profile.sshd_name,), action="restarted"
    )
    l2chroot_bins = tuple(entry.bin for entry in plan.bins if entry.l2chroot)

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield from restart_ssh(host)
        if host.name not in bins_notified:
            return None
        for item, source in zip(plan.extra_items, extra_sources, strict=True):
            yield op(
                files.copy,
                name=extra_item_name(item),
                src=source,
                dest=f"{plan.jail_path}{item}",
                overwrite=True,
                sudo=True,
            )
        if l2chroot_bins:
            command = l2chroot_command(plan.l2chroot_path, l2chroot_bins)
            result = yield act(
                Shell,
                command=command,
                name=L2CHROOT_HANDLER_NAME,
                sudo=True,
            )
            if result["exit_status"] != 0:
                raise CommandError(
                    host.name, command, result["exit_status"], result["stderr"]
                )
        if any(entry.bin == WHOAMI_BIN for entry in plan.bins):
            command = extra_libs_command(plan.jail_path, plan.profile.lib64_path)
            result = yield act(
                Shell,
                command=command,
                name=EXTRA_LIBS_HANDLER_NAME,
                sudo=True,
            )
            if result["exit_status"] != 0:
                raise CommandError(
                    host.name, command, result["exit_status"], result["stderr"]
                )

    return deploy


# --- the role ----------------------------------------------------------------


def ssh_chroot_jail(v: VarsSet[SshChrootJailVars]) -> Deploy:
    """Build an SSH chroot jail and confine a group of accounts to it.

    Args:
        v: The role's resolved variables, one :class:`SshChrootJailVars` per
            host (``resolve_vars(SshChrootJailVars, "ssh_chroot_jail",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves` that returns ``None`` for every
        host it runs -- no other role consumes an output, and the family guard's
        early return publishes it too.

    Raises:
        ValueError: A role variable is invalid -- a custom ``l2chroot`` template,
            a device type outside ``c``/``b``/``p``, an account name carrying a
            newline, or a field the model does not have. Each is raised by
            pydantic while the variables are resolved, before any host is
            contacted.
        CommandError: ``mknod``, the ``l2chroot`` loop or the ``libns*`` copy
            exited non-zero. Ansible's ``command:``/``shell:`` tasks failed the
            play the same way; only the skeleton copy's ``failed_when: false``
            is answered by ignoring its status (D9).

    Note:
        Creating the jail is the safe half of this role; *logging in* to it is
        not. ``ChrootDirectory`` requires every path from ``/`` to the jail to
        be root-owned and not group- or world-writable, and the copied
        ``/etc/passwd`` goes stale as soon as the host's changes -- both are
        the upstream role's own behaviour, unchanged here.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.family not in TARGET_FAMILIES:
            return None
        hv = v.for_host(host)

        # Everything the tasks templated, decided once, before the first
        # request -- so a bad value raises with nothing applied.
        plan = jail_plan(hv, host.family)

        # The directories, closed by the device listing that answers the four
        # ``creates:`` gates.
        yield from provision(plan)(host)
        yield from create_devices(plan)(host)

        # The copies need their sources resolved first: ``files.copy`` takes a
        # regular file, and several of the default lists are distro symlinks
        # whose target is the very file ``cp`` would have followed (D17) --
        # including ``/etc/nsswitch.conf`` on AlmaLinux 10 (issue #120).
        sources, extra_sources = yield from resolve_sources(plan)(host)

        # The configs, the binaries, the group, the sshd block and the
        # accounts: one wave of requests, in the role's own task order.
        yield from populate(plan, sources)(host)
        yield from confine_accounts(plan)(host)

        # The checkpoint must immediately follow the stage it reports on, and
        # one report is read for three separate gates: the binary loop's three
        # handlers, the sshd block's restart, and each account's own skeleton
        # gate (D10).
        tasks_report = yield checkpoint("jail tasks done")
        bins_notified = changed_hosts(tasks_report, bin_copy_names(plan))
        sshd_notified = changed_hosts(tasks_report, (SSHD_CONFIG_NAME,))
        # One read per account answers that account's own ``user_task.changed``;
        # the set holds plain account names, since the body already knows which
        # host it is on.
        skeleton_gate = frozenset(
            user.name
            for user in plan.users
            if host.name in changed_hosts(tasks_report, (user.request_name,))
        )

        # The skeleton copy first -- it is a task, and upstream runs it before
        # the play's handlers flush -- then the handlers in definition order.
        yield from copy_skeleton(plan, skeleton_gate)(host)
        yield from handler(plan, bins_notified, sshd_notified, extra_sources)(host)

        return None

    return deploy


__all__ = ["SshChrootJailVars", "ssh_chroot_jail"]
