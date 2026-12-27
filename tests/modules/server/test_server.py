# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the server module beyond the YAML fixtures.

The fixture cases under ``tests/fixtures/modules/server/`` cover the fact
parsers and command shapes, operation planning (including no-op and validation
error branches) and the fixture-expressible shadow/BusyBox dispatch. This
module keeps the behaviour the fixture harness cannot model:

- host seams: ``SimulatedHost`` state reads and copy semantics, the
  ``send_command`` mutators, ``gather_fact`` fan-out, the
  ``TieredShellHost``/``UntraversableHomeHost`` elevated traversal re-probes and
  the real-transport fact probes (including the two-tier traversal gate);
- structural contracts: command descriptor rendering and hashability, wait
  predicates, the ``_BusyboxApplets`` probe and the pure private transform
  helpers (``_add_keys``, ``_rewrite_keys``, ``_hosts_content``,
  ``_fstab_content``, ``_locale_edit``, ``_security_limit_edit``,
  ``_ancestor_dirs``/``_hidden_parent_clause``);
- fact-level exceptions the fact harness cannot express (parse rejections,
  unsafe username/name validation and a missing tool); and
- multi-step run/prepare/apply convergence, dry-run, lockstep and wait polling
  evaluation through ``SimulatedHost``, plus unknown keyword absorption.
"""

import hashlib
import shlex
from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from reemote.commands import WaitCommand, WaitTimeoutError
from reemote.core import (
    FactCache,
    OpContext,
    OperationError,
    OperationRequest,
    UnhashableArgumentError,
    op,
)
from reemote.drivers import (
    DeterminismError,
    command_shell,
    format_log,
    format_plan,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import CommandError, CommandNotFoundError, Host, PrivilegeToolState
from reemote.modules import server
from reemote.modules.files.files import File, FileContents
from reemote.modules.server.server import (
    Arch,
    AuthorizedKeys,
    AuthorizedKeysFile,
    AuthorizedKeysInstallCommand,
    AuthorizedKeysUploadCommand,
    ChPasswdCommand,
    Date,
    EndpointReady,
    Env,
    EtcHosts,
    EtcHostsInstallCommand,
    EtcHostsUploadCommand,
    FipsEnabled,
    Fqdn,
    Fstab,
    FstabInstallCommand,
    FstabUploadCommand,
    GroupAddCommand,
    GroupDelCommand,
    GroupDetails,
    GroupMemberAddCommand,
    GroupMemberDelCommand,
    GroupModCommand,
    Groups,
    HasGui,
    Home,
    Hostname,
    HttpEndpoint,
    HttpEndpointInfo,
    InitSystem,
    Kernel,
    KernelModules,
    KernelVersion,
    KillCommand,
    Last,
    LinuxDistribution,
    LinuxGui,
    LinuxName,
    LocaleGenCommand,
    LocaleInstallCommand,
    Locales,
    LocaleUploadCommand,
    LsbRelease,
    ModprobeCommand,
    MountCommand,
    Mounts,
    Port,
    PortInfo,
    Processes,
    PythonVersion,
    SecurityLimitInstallCommand,
    SecurityLimitUploadCommand,
    SetHostnameCommand,
    SetTimezoneCommand,
    SshKeyPair,
    SshKeyPairGenerateCommand,
    SystemdServiceEnabled,
    SystemdServiceState,
    TcpEndpoint,
    TcpEndpointInfo,
    Timezone,
    Uptime,
    User,
    UserAddCommand,
    UserDelCommand,
    UserModCommand,
    Users,
    WaitForFactCommand,
    Which,
    _add_keys,
    _ancestor_dirs,
    _answer_hidden,
    _BusyboxApplets,
    _fstab_content,
    _fstab_spool_path,
    _hidden_parent_clause,
    _HomeChownCommand,
    _HomeDirectory,
    _HomeIsLink,
    _HomeMkdirCommand,
    _hosts_content,
    _hosts_spool_path,
    _keys_spool_path,
    _KeysChmodCommand,
    _KeysPathStat,
    _KeysTouchCommand,
    _locale_edit,
    _locale_spool_path,
    _rewrite_keys,
    _security_limit_edit,
    _security_limit_spool_path,
    is_active,
    is_down,
    is_inactive,
    is_listening,
    is_reachable,
)
from tests.simulated_host import SimulatedHost

INVENTORY = [
    {"host": "web1", "family": "Ubuntu", "connection": {"key_path": "~/.ssh/id_ed25519"}},
    {"host": "web2", "family": "Ubuntu", "connection": {"key_path": "~/.ssh/id_ed25519"}},
]


class CannedShellHost(Host):
    """Returns fixed stdout from ``run_shell`` instead of connecting."""

    def __init__(self, stdout: str):
        super().__init__(name="canned")
        self._stdout = stdout
        self.shells: list[str] = []

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        self.shells.append(shell)
        return self._stdout


class CannedProcessesHost(CannedShellHost):
    """A CannedShellHost that also answers the BusyBox probe.

    ``Processes`` probes ``command -v busybox`` through the ``Which`` fact
    and then runs the ps listing that answer selects, so the canned host
    must answer two different shells: the probe's path-or-empty answer and
    the ps output.
    """

    def __init__(self, busybox: str, stdout: str):
        super().__init__(stdout)
        self._busybox = busybox

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        if shell == Which.command("busybox"):
            self.shells.append(shell)
            return self._busybox
        return await super().run_shell(shell)


class CannedPortHost(CannedShellHost):
    """A CannedShellHost that also answers the ``ss`` probe.

    ``Port`` probes ``command -v ss`` through the ``Which`` fact and then
    runs the socket listing that answer selects, so the canned host must
    answer two different shells: the probe's path-or-empty answer and the
    ``ss``/``netstat`` output.
    """

    def __init__(self, ss: str, stdout: str):
        super().__init__(stdout)
        self._ss = ss

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        if shell == Which.command("ss"):
            self.shells.append(shell)
            return self._ss
        return await super().run_shell(shell)


async def materialize(host: Host, request: OperationRequest):
    """Run an operation against a fresh cache; return ``(ctx, commands)``."""
    ctx = OpContext(host=host, facts=FactCache(host, phase="test"))
    commands = [cmd async for cmd in request.func(ctx, **request.kwargs)]
    return ctx, commands


# --- Issue #71: the traversal gate -------------------------------------------
#
# Ubuntu's ``login.defs`` ``HOME_MODE 0750`` hides a fresh home, and everything
# under it, from a login that is neither the owner nor a member of the private
# group: ``test -e`` answers "no such file" for the whole subtree, so a fact that
# trusts that answer reports a real file as absent and the operation behind it
# plans its write again on every pass. Each probe therefore carries its own gate:
# when its guard finds nothing, it asks whether a directory above the path
# withheld its ``x`` bit and prints this marker if it did. Only the marker buys
# the elevated re-probe -- emptiness stays genuine absence.

#: The marker the facts' traversal gate prints; mirrors ``_PATH_HIDDEN``.
HIDDEN = "#reemote-path-hidden"


def hidden_gate(*directories: str) -> str:
    """The traversal shell expected for a path under ``directories``.

    Restated here rather than imported from the module, so a change of shape --
    the ``if``/``elif`` chain, the ``-e`` before the ``-x``, the quoted marker --
    fails these tests. The nearest directory comes first: the chain stops at the
    first one the login user can name.
    """
    branches = []
    for index, directory in enumerate(directories):
        opener = "if" if index == 0 else "elif"
        branches.append(
            f'{opener} [ -e {directory} ]; then [ -x {directory} ] '
            f'|| printf "{HIDDEN}\\n";'
        )
    return " ".join(branches) + " fi"


def probe(guard: str, answer: str, *directories: str) -> str:
    """One #71 probe as a whole: its guard, its answer, and the gate behind it.

    Assumes none of the three parts needs single-quote escaping, which holds for
    every tilde form and every space-free path; the quoting cases recover the
    inner script with ``shlex.split`` instead.
    """
    inner = f"if {guard}; then {answer}; else {hidden_gate(*directories)}; fi"
    return f"sh -c '{inner}'"


class TieredShellHost(Host):
    """Answers the unprivileged shell one way and every elevated shell another.

    The ``files`` suite's stand-in for the ``FileContents`` two-tier read,
    generalised to every #71 fact: it records each unprivileged shell, and each
    privileged shell with its ``sudo`` flag, so a test can say exactly which tier
    ran -- including that a plainly absent path never triggers the elevated one.
    ``privilege_tool_probe`` models an ordinary sudo fleet, so the elevated
    tier's tool choice (issue #78) needs no transport of its own.
    """

    def __init__(self, unprivileged: str, privileged: str):
        super().__init__(name="tiered")
        self._unprivileged = unprivileged
        self._privileged = privileged
        self.shells: list[str] = []
        self.privileged_calls: list[tuple[str, bool]] = []

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        self.shells.append(shell)
        return self._unprivileged

    async def run_shell_privileged(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> str:
        self.privileged_calls.append((shell, sudo))
        return self._privileged

    async def privilege_tool_probe(self, tool: str) -> PrivilegeToolState:
        return "usable" if tool == "sudo" else "absent"


@dataclass
class UntraversableHomeHost(SimulatedHost):
    """A simulated machine that hides path prefixes from its own login user.

    The #71 facts ask the host ``login_path_visible(path)`` before trusting an
    absent answer. This double supplies that model itself instead of depending on
    the shared one: a path under one of ``hidden_paths`` cannot even be named, so
    the unprivileged read refuses it, while the elevated read falls through to the
    seeded state -- which is exactly the Ubuntu ``0750`` home of the issue.
    """

    hidden_paths: tuple[str, ...] = ()

    def login_path_visible(self, path: str) -> bool:
        return not any(
            path == hidden or path.startswith(f"{hidden}/")
            for hidden in self.hidden_paths
        )


def test_ancestor_dirs_walks_to_the_anchor():
    # Nearest first, and the walk stops at the root: nothing above ``/`` is ever
    # asked about, and a bare relative name has nothing above it to blame.
    assert _ancestor_dirs("/srv/k/id_ed25519.pub") == ["/srv/k", "/srv", "/"]
    assert _ancestor_dirs("/srv") == ["/"]
    assert _ancestor_dirs("Makefile") == []
    # A ``~user`` word is its own anchor -- the home is what the shell expands to,
    # and the probe has no round-trip with which to ask what sits above it.
    assert _ancestor_dirs("~alice/.ssh/authorized_keys") == ["~alice/.ssh", "~alice"]
    assert _ancestor_dirs("~alice") == []


def test_hidden_parent_clause_chains_nearest_first():
    assert _hidden_parent_clause("/srv/k") == hidden_gate("/srv", "/")
    assert _hidden_parent_clause("/srv/k").startswith("if [ -e /srv ]; then")
    # The tilde head stays unquoted so the remote shell expands it into the home
    # the probe was addressed to, while a later segment is quoted normally.
    assert _hidden_parent_clause("~alice/My Docs/key") == hidden_gate(
        "~alice/'My Docs'", "~alice"
    )
    # Nothing above a bare name: the clause is a no-op, never a wrong answer.
    assert _hidden_parent_clause("Makefile") == "true"


def test_hidden_parent_clause_only_asks_the_search_bit():
    clause = _hidden_parent_clause("/home/alice/.ssh/id_rsa.pub")
    # On a directory the execute bit *is* the search permission, so each of the
    # four ancestors is named and then searched, never read.
    assert clause.count("[ -e ") == clause.count("[ -x ") == 4
    assert "-r " not in clause
    # The chain stops at the first nameable directory, so its last branch is an
    # ``elif`` -- and every branch ends in a successful ``[ -x ]`` or ``printf``,
    # because the elevated tier turns any non-zero exit into ``CommandError``.
    assert clause.count("elif") == 3
    assert " else " not in clause
    assert clause.endswith("fi")


def test_answer_hidden_matches_a_whole_line():
    assert _answer_hidden(f"{HIDDEN}\n")
    assert _answer_hidden(f"4096 SHA256:abc a@h (RSA)\n{HIDDEN}\n")
    # Text that merely mentions the marker -- a key comment, a file's own content
    # -- is an answer and not a refusal, and cannot buy a sudo round-trip.
    assert not _answer_hidden(f"ssh-rsa {HIDDEN} bob\n")
    assert not _answer_hidden("")


# --- Arch --------------------------------------------------------------------


async def test_arch_reads_the_simulated_seam():
    host = SimulatedHost(name="h", arch="aarch64")
    assert await Arch.process(host) == "aarch64"
    # The seam defaults to x86_64: a simulated machine always answers uname.
    assert await Arch.process(SimulatedHost(name="h")) == "x86_64"


# --- AuthorizedKeys ----------------------------------------------------------

# The baseline's documented example keys (tests/facts/server.AuthorizedKeys/
# default_path.json), reused verbatim for parity.
KEY1 = "ssh-ed25519 AAAAC3Nz...key1 user@host"
KEY2 = "ssh-rsa AAAAB3Nz...key2 other@host"


async def test_authorized_keys_rejects_unsafe_tilde_usernames():
    # ``~user`` cannot be quoted without disabling the expansion, so an
    # unsafe username must raise instead of reaching the shell -- on both
    # the real-transport and the simulated path.
    for user in ("bad;rm", "a b", "$(whoami)", "-x"):
        with pytest.raises(ValueError, match="Unsafe username"):
            await AuthorizedKeys.process(CannedShellHost(""), user)
        with pytest.raises(ValueError, match="Unsafe username"):
            await AuthorizedKeys.process(SimulatedHost(name="h"), user)
    # An explicit path never uses tilde expansion, so the username is not
    # consulted (the baseline only validates in the tilde branch).
    host = CannedShellHost("")
    assert await AuthorizedKeys.process(host, "bad;rm", path="/keys") == []
    assert host.shells == [AuthorizedKeys.command("bad;rm", path="/keys")]


async def test_authorized_keys_reads_the_simulated_seam():
    host = SimulatedHost(
        name="h",
        authorized_keys={"alice": [KEY1, KEY2], "/etc/ssh/keys/alice": [KEY2]},
    )
    assert await AuthorizedKeys.process(host, "alice") == [KEY1, KEY2]
    assert await AuthorizedKeys.process(host, "alice", path="/etc/ssh/keys/alice") == [
        KEY2
    ]
    # An unknown user (or path) reads as [], like a missing file.
    assert await AuthorizedKeys.process(host, "bob") == []


async def test_authorized_keys_seam_returns_a_copy():
    host = SimulatedHost(name="h", authorized_keys={"alice": [KEY1]})
    keys = await AuthorizedKeys.process(host, "alice")
    keys.append(KEY2)
    assert host.authorized_keys["alice"] == [KEY1]


async def test_authorized_keys_gather_fact_forwards_the_user():
    hosts = [
        SimulatedHost(name="web1", authorized_keys={"admin": [KEY1]}),
        SimulatedHost(name="web2", authorized_keys={"admin": [KEY2]}),
    ]
    assert await gather_fact(hosts, AuthorizedKeys, "admin") == {
        "web1": [KEY1],
        "web2": [KEY2],
    }


async def test_authorized_keys_reprobes_elevated_when_hidden():
    # The issue, over the real transport: a home that denies traversal hides a
    # file full of keys, and the marker -- not the empty stdout -- is what says the
    # file was never looked at. It buys exactly one elevated retry of the shell.
    command = AuthorizedKeys.command("alice")
    host = TieredShellHost(unprivileged=f"{HIDDEN}\n", privileged=f"{KEY1}\n{KEY2}\n")
    assert await AuthorizedKeys.process(host, "alice") == [KEY1, KEY2]
    assert host.shells == [command]
    assert host.privileged_calls == [(command, True)]


async def test_authorized_keys_absent_file_never_elevates():
    # The guard failed and every directory above answered for itself: that is
    # genuine absence, which reads as no keys without spending a sudo -- a host
    # whose login has none at all must keep working.
    host = TieredShellHost(unprivileged="", privileged=f"{KEY1}\n")
    assert await AuthorizedKeys.process(host, "alice") == []
    assert host.shells == [AuthorizedKeys.command("alice")]
    assert host.privileged_calls == []


async def test_authorized_keys_hidden_when_elevated_reports_no_keys():
    # Elevated, the same marker means the run-as user is not root and was refused
    # the identical lookup. The fact's contract is a key list, so a file nobody was
    # allowed to see reports as one with no keys: the operation plans its write and
    # fails loudly at apply rather than the fact guessing at content.
    host = TieredShellHost(unprivileged=f"{HIDDEN}\n", privileged=f"{HIDDEN}\n")
    assert await AuthorizedKeys.process(host, "alice") == []
    assert len(host.privileged_calls) == 1


async def test_authorized_keys_seam_answers_from_the_state_behind_a_denied_home():
    # The offline version of the issue: the seeded home withholds its ``x`` bit,
    # so the unprivileged seam refuses the path as the real guard would, and the
    # elevated tier falls through to the state instead of reporting no keys.
    host = UntraversableHomeHost(
        name="h",
        hidden_paths=("/home/alice",),
        home_directories={"alice": "/home/alice"},
        authorized_keys={"alice": [KEY1, KEY2]},
    )
    assert await AuthorizedKeys.process(host, "alice") == [KEY1, KEY2]


async def test_authorized_keys_seam_stays_single_tier_when_the_home_is_visible():
    # The other half of the seam contract: nothing hidden means nothing re-probed,
    # so the gate costs a simulated run nothing.
    host = UntraversableHomeHost(
        name="h",
        hidden_paths=("/home/bob",),
        home_directories={"alice": "/home/alice"},
        authorized_keys={"alice": [KEY1]},
    )
    assert await AuthorizedKeys.process(host, "alice") == [KEY1]


# --- Date --------------------------------------------------------------------


def test_date_parse_rejects_a_non_timestamp():
    with pytest.raises(ValueError):
        Date.parse(["date: invalid option"])


async def test_date_reads_the_simulated_seam():
    clock = datetime(2026, 10, 30, 9, 0, tzinfo=UTC)
    host = SimulatedHost(name="h", date=clock)
    assert await Date.process(host) == clock
    # The seam defaults to the baseline's fixture timestamp: a simulated machine
    # always answers `date`, deterministically.
    assert await Date.process(SimulatedHost(name="h")) == datetime(
        2019, 1, 1, tzinfo=UTC
    )


async def test_date_gather_fact_across_hosts():
    clock1 = datetime(2026, 10, 30, 9, 0, tzinfo=UTC)
    clock2 = datetime(2026, 10, 30, 9, 5, tzinfo=timezone(timedelta(hours=-5)))
    hosts = [
        SimulatedHost(name="web1", date=clock1),
        SimulatedHost(name="web2", date=clock2),
    ]
    assert await gather_fact(hosts, Date) == {"web1": clock1, "web2": clock2}


# --- Env -----------------------------------------------------------------------


async def test_env_rejects_unsafe_names_on_both_transports():
    # $<name> must stay an unquoted bare word for the shell to expand it, so
    # a name that is not a plain shell identifier never reaches the shell --
    # identically on the canned and the simulated transport.
    for name in ("", "1BAD", "BAD-NAME", "PATH; rm -rf /", "$(id)", "A B"):
        with pytest.raises(ValueError):
            await Env.process(CannedShellHost(""), name)
        with pytest.raises(ValueError):
            await Env.process(SimulatedHost(name="h"), name)


async def test_env_reads_the_simulated_seam():
    host = SimulatedHost(
        name="h", os_env={"PATH": "/custom/bin:/usr/bin", "HOME": "/root"}
    )
    assert await Env.process(host, "PATH") == "/custom/bin:/usr/bin"
    assert await Env.process(host, "HOME") == "/root"
    # An unlisted variable reads as "", like an unset one on a real machine.
    assert await Env.process(host, "LANG") == ""
    # The seam defaults to a standard Linux PATH: a simulated machine
    # always answers echo $PATH.
    assert await Env.process(SimulatedHost(name="h"), "PATH") == (
        "/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin"
    )


async def test_env_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", os_env={"PATH": "/custom/bin:/usr/bin"}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, Env, "PATH") == {
        "web1": "/custom/bin:/usr/bin",
        "web2": "/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin",
    }


# --- FipsEnabled -----------------------------------------------------------------


async def test_fips_enabled_reads_the_simulated_seam():
    assert await FipsEnabled.process(SimulatedHost(name="h", fips_enabled=True)) is True
    # The seam defaults to False: a simulated server boots with FIPS off.
    assert await FipsEnabled.process(SimulatedHost(name="h")) is False


async def test_fips_enabled_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", fips_enabled=True),
        SimulatedHost(name="web2", fips_enabled=False),
    ]
    assert await gather_fact(hosts, FipsEnabled) == {"web1": True, "web2": False}


async def test_fips_enabled_resolves_the_postgresql_auth_method_ternary():
    # The issue's motivating recipe: geerlingguy.postgresql's
    # ansible_facts.fips | ternary('scram-sha-256', 'md5') resolves from the
    # gathered snapshot in the program's gather-then-plan step.
    hosts = [
        SimulatedHost(name="web1", fips_enabled=True),
        SimulatedHost(name="web2"),
    ]
    fips = await gather_fact(hosts, FipsEnabled)
    auth_methods = {
        name: "scram-sha-256" if enabled else "md5" for name, enabled in fips.items()
    }
    assert auth_methods == {"web1": "scram-sha-256", "web2": "md5"}


# --- Fqdn ---------------------------------------------------------------------


async def test_fqdn_reads_the_simulated_seam():
    host = SimulatedHost(name="h", os_fqdn="db1.example.net")
    assert await Fqdn.process(host) == "db1.example.net"
    # The seam defaults to the same fixture name as `os_hostname`: a
    # simulated machine always answers `hostname -f`, deterministically.
    assert await Fqdn.process(SimulatedHost(name="h")) == "my-host.net"


async def test_fqdn_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", os_fqdn="web1.example.net"),
        SimulatedHost(name="web2", os_fqdn="web2.example.net"),
    ]
    assert await gather_fact(hosts, Fqdn) == {
        "web1": "web1.example.net",
        "web2": "web2.example.net",
    }


# --- Groups --------------------------------------------------------------------


async def test_groups_reads_the_simulated_seam():
    host = SimulatedHost(name="h", os_groups=["wheel", "admin"])
    assert await Groups.process(host) == ["wheel", "admin"]
    # The seam defaults to []: a simulated machine with no groups listed.
    assert await Groups.process(SimulatedHost(name="h")) == []


async def test_groups_seam_returns_a_copy():
    host = SimulatedHost(name="h", os_groups=["wheel"])
    groups = await Groups.process(host)
    groups.append("admin")
    assert host.os_groups == ["wheel"]


async def test_groups_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", os_groups=["wheel", "admin"]),
        SimulatedHost(name="web2", os_groups=["admin"]),
    ]
    assert await gather_fact(hosts, Groups) == {
        "web1": ["wheel", "admin"],
        "web2": ["admin"],
    }


# --- GroupDetails ----------------------------------------------------------------


async def test_group_details_reads_the_simulated_seams():
    host = SimulatedHost(
        name="h",
        os_groups=["wheel", "developers"],
        os_group_details={"developers": {"gid": 10000, "members": ("alice",)}},
    )
    # ``os_groups`` keys the result (file order); ``os_group_details`` fills
    # in what it carries, and a name it does not carry reads as unknown --
    # exactly like a test that seeded only ``os_groups`` before the gid
    # dimension existed.
    assert await GroupDetails.process(host) == {
        "wheel": {"gid": None, "members": ()},
        "developers": {"gid": 10000, "members": ("alice",)},
    }


async def test_group_details_seam_defaults_to_unknown_when_only_groups_seeded():
    # The additive design: seeding only ``os_groups`` (every existing test's
    # style) keeps ``Groups`` working unchanged, and ``GroupDetails`` simply
    # reports no known gid for those names.
    host = SimulatedHost(name="h", os_groups=["wheel"])
    assert await GroupDetails.process(host) == {"wheel": {"gid": None, "members": ()}}
    assert await GroupDetails.process(SimulatedHost(name="h")) == {}


async def test_group_details_seam_returns_copies():
    host = SimulatedHost(
        name="h",
        os_groups=["developers"],
        os_group_details={"developers": {"gid": 10000, "members": ("alice",)}},
    )
    details = await GroupDetails.process(host)
    details["developers"]["gid"] = 999
    details["developers"]["members"] = ()
    assert host.os_group_details == {
        "developers": {"gid": 10000, "members": ("alice",)}
    }


async def test_group_details_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(
            name="web1",
            os_groups=["developers"],
            os_group_details={"developers": {"gid": 10000, "members": ()}},
        ),
        SimulatedHost(name="web2", os_groups=["wheel"]),
    ]
    assert await gather_fact(hosts, GroupDetails) == {
        "web1": {"developers": {"gid": 10000, "members": ()}},
        "web2": {"wheel": {"gid": None, "members": ()}},
    }


# --- HasGui --------------------------------------------------------------------


async def test_has_gui_reads_the_simulated_seam():
    assert await HasGui.process(SimulatedHost(name="h", has_gui=True)) is True
    # The seam defaults to False: a simulated server is headless.
    assert await HasGui.process(SimulatedHost(name="h")) is False


async def test_has_gui_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", has_gui=True),
        SimulatedHost(name="web2", has_gui=False),
    ]
    assert await gather_fact(hosts, HasGui) == {"web1": True, "web2": False}


# --- Home ----------------------------------------------------------------------


async def test_home_rejects_unsafe_tilde_usernames():
    # ``~user`` cannot be quoted without disabling the expansion, so an
    # unsafe username must raise instead of reaching the shell -- on both
    # the real-transport and the simulated path.
    for user in ("bad;rm", "a b", "$(whoami)", "-x"):
        with pytest.raises(ValueError, match="Unsafe username"):
            await Home.process(CannedShellHost(""), user)
        with pytest.raises(ValueError, match="Unsafe username"):
            await Home.process(SimulatedHost(name="h"), user)


async def test_home_reads_the_simulated_seam():
    host = SimulatedHost(
        name="h", home_directories={"": "/home/admin", "root": "/root"}
    )
    assert await Home.process(host) == "/home/admin"
    assert await Home.process(host, "root") == "/root"
    # An unknown user reads as None, like an unexpanded tilde.
    assert await Home.process(host, "bob") is None


async def test_home_gather_fact_forwards_the_user():
    hosts = [
        SimulatedHost(name="web1", home_directories={"admin": "/home/admin"}),
        SimulatedHost(name="web2", home_directories={"admin": "/Users/admin"}),
    ]
    assert await gather_fact(hosts, Home, "admin") == {
        "web1": "/home/admin",
        "web2": "/Users/admin",
    }


# --- Hostname --------------------------------------------------------------------


async def test_hostname_reads_the_simulated_seam():
    host = SimulatedHost(name="h", os_hostname="db1.example.net")
    assert await Hostname.process(host) == "db1.example.net"
    # The seam defaults to the baseline's fixture hostname: a simulated machine
    # always answers `uname -n`, deterministically.
    assert await Hostname.process(SimulatedHost(name="h")) == "my-host.net"


async def test_hostname_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", os_hostname="web1.example.net"),
        SimulatedHost(name="web2", os_hostname="web2.example.net"),
    ]
    assert await gather_fact(hosts, Hostname) == {
        "web1": "web1.example.net",
        "web2": "web2.example.net",
    }


# --- InitSystem ----------------------------------------------------------------


async def test_init_system_reads_the_simulated_seam():
    assert (
        await InitSystem.process(SimulatedHost(name="h", init_system="openrc"))
        == "openrc"
    )
    assert (
        await InitSystem.process(SimulatedHost(name="h", init_system="sysvinit"))
        == "sysvinit"
    )
    # The seam defaults to systemd: the simulated fleet is modern Linux.
    assert await InitSystem.process(SimulatedHost(name="h")) == "systemd"


async def test_init_system_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", init_system="systemd"),
        SimulatedHost(name="web2", init_system="openrc"),
    ]
    assert await gather_fact(hosts, InitSystem) == {
        "web1": "systemd",
        "web2": "openrc",
    }


async def test_init_system_selects_the_firewall_service_branch():
    # The issue's motivating recipe: geerlingguy.firewall's mutually
    # exclusive service_mgr branches resolve from the gathered snapshot --
    # a unit file on systemd, an init script otherwise.
    hosts = [
        SimulatedHost(name="web1", init_system="systemd"),
        SimulatedHost(name="web2", init_system="sysvinit"),
    ]
    init = await gather_fact(hosts, InitSystem)
    dest = {
        name: (
            "/etc/systemd/system/firewall.service"
            if mgr == "systemd"
            else "/etc/init.d/firewall"
        )
        for name, mgr in init.items()
    }
    assert dest == {
        "web1": "/etc/systemd/system/firewall.service",
        "web2": "/etc/init.d/firewall",
    }


# --- Kernel ------------------------------------------------------------------


async def test_kernel_reads_the_simulated_seam():
    host = SimulatedHost(name="h", os_kernel="FreeBSD")
    assert await Kernel.process(host) == "FreeBSD"
    # The seam defaults to Linux: a simulated machine always answers
    # `uname -s`, deterministically.
    assert await Kernel.process(SimulatedHost(name="h")) == "Linux"


async def test_kernel_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", os_kernel="Linux"),
        SimulatedHost(name="web2", os_kernel="Darwin"),
    ]
    assert await gather_fact(hosts, Kernel) == {
        "web1": "Linux",
        "web2": "Darwin",
    }


# --- KernelVersion -------------------------------------------------------------


async def test_kernel_version_reads_the_simulated_seam():
    host = SimulatedHost(name="h", os_kernel_version="6.1.0-26-amd64")
    assert await KernelVersion.process(host) == "6.1.0-26-amd64"
    # The seam defaults to a real Fedora kernel release: a simulated machine
    # always answers `uname -r`, deterministically.
    assert (
        await KernelVersion.process(SimulatedHost(name="h"))
        == "6.11.4-301.fc41.x86_64"
    )


async def test_kernel_version_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", os_kernel_version="6.11.4-301.fc41.x86_64"),
        SimulatedHost(name="web2", os_kernel_version="6.1.0-26-amd64"),
    ]
    assert await gather_fact(hosts, KernelVersion) == {
        "web1": "6.11.4-301.fc41.x86_64",
        "web2": "6.1.0-26-amd64",
    }


# --- KernelModules -----------------------------------------------------------


async def test_kernel_modules_reads_the_simulated_seam():
    modules = {"e1000": {"size": "143360", "instances": 0, "state": "Live"}}
    host = SimulatedHost(name="h", kernel_modules=modules)
    assert await KernelModules.process(host) == modules
    # The seam defaults to {}: a simulated machine with no modules listed.
    assert await KernelModules.process(SimulatedHost(name="h")) == {}


async def test_kernel_modules_seam_returns_a_copy():
    host = SimulatedHost(
        name="h",
        kernel_modules={
            "libahci": {
                "size": "32768",
                "instances": 1,
                "state": "Live",
                "depends": ["ahci"],
            }
        },
    )
    modules = await KernelModules.process(host)
    modules["libahci"]["depends"].append("extra")
    modules["libahci"]["state"] = "Unloading"
    modules["video"] = {"size": "45056", "instances": 0, "state": "Live"}
    assert host.kernel_modules == {
        "libahci": {
            "size": "32768",
            "instances": 1,
            "state": "Live",
            "depends": ["ahci"],
        }
    }


async def test_kernel_modules_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(
            name="web1",
            kernel_modules={"e1000": {"size": "143360", "instances": 0, "state": "Live"}},
        ),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, KernelModules) == {
        "web1": {"e1000": {"size": "143360", "instances": 0, "state": "Live"}},
        "web2": {},
    }


# --- Last ----------------------------------------------------------------------


async def test_last_reads_the_simulated_seam():
    records = [
        {
            "user": "alice",
            "tty": "pts/0",
            "host": "192.168.1.5",
            "time": "Thu Apr 17 14:00 still logged in",
        }
    ]
    host = SimulatedHost(name="h", login_records=records)
    assert await Last.process(host) == records
    # The seam defaults to []: a simulated machine with no recorded logins.
    assert await Last.process(SimulatedHost(name="h")) == []


async def test_last_seam_returns_a_copy():
    host = SimulatedHost(
        name="h",
        login_records=[
            {"user": "root", "tty": "pts/1", "host": "10.0.0.12", "time": "Fri 11:56"}
        ],
    )
    records = await Last.process(host)
    records[0]["user"] = "mallory"
    records.append({"user": "bob", "tty": "pts/2", "host": "", "time": ""})
    assert host.login_records == [
        {"user": "root", "tty": "pts/1", "host": "10.0.0.12", "time": "Fri 11:56"}
    ]


async def test_last_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(
            name="web1",
            login_records=[
                {"user": "root", "tty": "pts/1", "host": "10.0.0.12", "time": "Fri 11:56"}
            ],
        ),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, Last) == {
        "web1": [
            {"user": "root", "tty": "pts/1", "host": "10.0.0.12", "time": "Fri 11:56"}
        ],
        "web2": [],
    }


# --- LinuxDistribution ---------------------------------------------------------

# The baseline's own fact fixtures (tests/facts/server.LinuxDistribution/*.json),
# reused verbatim for parity: each entry is the canned shell output (the
# ---separated /etc/*-release dump) and the fact the baseline expects from it.
async def test_linux_distribution_reads_the_simulated_seam():
    info = {
        "name": "Fedora",
        "family": "RedHat",
        "major": 40,
        "minor": None,
        "release_meta": {"ID": "fedora", "VERSION_ID": "40"},
    }
    host = SimulatedHost(name="h", linux_distribution=info)
    assert await LinuxDistribution.process(host) == info
    # The seam defaults to the baseline's default(): no distro claim until set.
    assert await LinuxDistribution.process(SimulatedHost(name="h")) == {
        "name": None,
        "family": None,
        "major": None,
        "minor": None,
        "release_meta": {},
    }


async def test_linux_distribution_seam_returns_a_copy():
    host = SimulatedHost(
        name="h",
        linux_distribution={
            "name": "CentOS",
            "family": "RedHat",
            "major": 9,
            "minor": None,
            "release_meta": {"ID": "centos"},
        },
    )
    info = await LinuxDistribution.process(host)
    info["name"] = "MalloryOS"
    info["release_meta"]["ID"] = "mallory"
    assert host.linux_distribution == {
        "name": "CentOS",
        "family": "RedHat",
        "major": 9,
        "minor": None,
        "release_meta": {"ID": "centos"},
    }


async def test_linux_distribution_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(
            name="web1",
            linux_distribution={
                "name": "Fedora",
                "family": "RedHat",
                "major": 40,
                "minor": None,
                "release_meta": {},
            },
        ),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, LinuxDistribution) == {
        "web1": {
            "name": "Fedora",
            "family": "RedHat",
            "major": 40,
            "minor": None,
            "release_meta": {},
        },
        "web2": {
            "name": None,
            "family": None,
            "major": None,
            "minor": None,
            "release_meta": {},
        },
    }


# --- LinuxGui ------------------------------------------------------------------


def test_linux_gui_command_and_binaries_match_has_gui():
    # The two facts share the shell and the known-binary map: HasGui is the
    # boolean projection of LinuxGui's list.
    assert LinuxGui.COMMAND == HasGui.COMMAND == "ls /usr/bin/*session || true"
    assert frozenset(LinuxGui.KNOWN_GUI_BINARIES) == HasGui.GUI_SESSION_BINARIES


async def test_linux_gui_agrees_with_has_gui_over_the_same_output():
    present = "/usr/bin/xfce4-session\n"
    assert await LinuxGui.process(CannedShellHost(present)) == ["XFCE 4"]
    assert await HasGui.process(CannedShellHost(present)) is True
    assert await LinuxGui.process(CannedShellHost("")) == []
    assert await HasGui.process(CannedShellHost("")) is False


async def test_linux_gui_reads_the_simulated_seam():
    host = SimulatedHost(name="h", linux_gui=["GNOME", "MATE"])
    assert await LinuxGui.process(host) == ["GNOME", "MATE"]
    # The seam defaults to []: a simulated server is headless.
    assert await LinuxGui.process(SimulatedHost(name="h")) == []


async def test_linux_gui_seam_returns_a_copy():
    host = SimulatedHost(name="h", linux_gui=["GNOME"])
    guis = await LinuxGui.process(host)
    guis.append("MATE")
    assert host.linux_gui == ["GNOME"]


async def test_linux_gui_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", linux_gui=["KDE Plasma"], has_gui=True),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, LinuxGui) == {
        "web1": ["KDE Plasma"],
        "web2": [],
    }


# --- LinuxName -----------------------------------------------------------------


async def test_linux_name_agrees_with_linux_distribution():
    for output in ('/etc/os-release\nNAME="Ubuntu"\n', ""):
        info = await LinuxDistribution.process(CannedShellHost(output))
        assert await LinuxName.process(CannedShellHost(output)) == info["name"]


async def test_linux_name_reads_the_simulated_seam():
    # The delegation shares LinuxDistribution's linux_distribution seam:
    # there is no separate name field to keep consistent.
    host = SimulatedHost(
        name="h",
        linux_distribution={
            "name": "Fedora",
            "major": 40,
            "minor": None,
            "release_meta": {},
        },
    )
    assert await LinuxName.process(host) == "Fedora"
    # The seam defaults to the baseline's default(): no distro claim until set.
    assert await LinuxName.process(SimulatedHost(name="h")) is None


async def test_linux_name_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(
            name="web1",
            linux_distribution={
                "name": "Fedora",
                "family": "RedHat",
                "major": 40,
                "minor": None,
                "release_meta": {},
            },
        ),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, LinuxName) == {"web1": "Fedora", "web2": None}


# --- Locales -------------------------------------------------------------------


async def test_locales_reads_the_simulated_seam():
    host = SimulatedHost(name="h", locales=["C.UTF-8", "en_US.UTF-8"])
    assert await Locales.process(host) == ["C.UTF-8", "en_US.UTF-8"]
    # The seam defaults to []: no locales listed until a test sets them.
    assert await Locales.process(SimulatedHost(name="h")) == []


async def test_locales_seam_returns_a_copy():
    host = SimulatedHost(name="h", locales=["C.UTF-8"])
    locales = await Locales.process(host)
    locales.append("en_US.UTF-8")
    assert host.locales == ["C.UTF-8"]


async def test_locales_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", locales=["C.UTF-8", "en_US.UTF-8"]),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, Locales) == {
        "web1": ["C.UTF-8", "en_US.UTF-8"],
        "web2": [],
    }


# --- LsbRelease ----------------------------------------------------------------


class MissingLsbReleaseHost(Host):
    """Answers the shell with exit 127: lsb_release is not installed."""

    async def _run_shell(self, shell: str):
        return SimpleNamespace(
            exit_status=127,
            stdout="",
            stderr="-bash: lsb_release: command not found",
        )


async def test_lsb_release_raises_when_the_command_is_not_installed():
    # lsb_release missing (e.g. a minimal CentOS install): the shell exits
    # 127, which run_shell reports as CommandNotFoundError instead of the
    # fact silently reading as {}.
    host = MissingLsbReleaseHost(name="web1")
    with pytest.raises(CommandNotFoundError) as excinfo:
        await LsbRelease.process(host)
    assert excinfo.value.command == "lsb_release -ca"
    assert "command not found on web1" in str(excinfo.value)


async def test_lsb_release_gather_fact_propagates_the_missing_command_error():
    # gather_fact lets the typed error through, and it IS a CommandError --
    # the guard the example scripts already carry catches it and prints the
    # message without a traceback.
    with pytest.raises(CommandError):
        await gather_fact([MissingLsbReleaseHost(name="web1")], LsbRelease)


async def test_lsb_release_gather_fact_names_every_host_missing_the_command():
    # Both hosts lack lsb_release: the aggregate names them both (in input
    # order), not just the first to fail, and keeps the first per-host error
    # reachable as __cause__.
    hosts = [MissingLsbReleaseHost(name="web1"), MissingLsbReleaseHost(name="web2")]
    with pytest.raises(CommandNotFoundError) as excinfo:
        await gather_fact(hosts, LsbRelease)
    assert "command not found on web1, web2 (exit 127)" in str(excinfo.value)
    assert excinfo.value.command == "lsb_release -ca"
    assert isinstance(excinfo.value.__cause__, CommandNotFoundError)
    assert excinfo.value.__cause__.host == "web1"


async def test_lsb_release_gather_fact_single_missing_host_among_healthy_ones():
    # One healthy host does not mask the other's missing command, and a lone
    # error passes through unchanged (no aggregate wrapper, no partial map).
    hosts = [
        SimulatedHost(name="web1", lsb_release={"id": "Ubuntu"}),
        MissingLsbReleaseHost(name="web2"),
    ]
    with pytest.raises(CommandNotFoundError) as excinfo:
        await gather_fact(hosts, LsbRelease)
    assert excinfo.value.host == "web2"
    assert "command not found on web2 (exit 127)" in str(excinfo.value)


async def test_lsb_release_gather_fact_other_exceptions_propagate_unchanged():
    # A genuine error is not swallowed by the missing-command aggregation,
    # even when another host is missing the command in the same fan-out.
    class BrokenShellHost(Host):
        async def _run_shell(self, shell: str):
            raise ValueError("transport bug")

    hosts = [MissingLsbReleaseHost(name="web1"), BrokenShellHost(name="web2")]
    with pytest.raises(ValueError, match="transport bug"):
        await gather_fact(hosts, LsbRelease)


async def test_lsb_release_reads_the_simulated_seam():
    host = SimulatedHost(name="h", lsb_release={"id": "Ubuntu", "release": "18.04"})
    assert await LsbRelease.process(host) == {"id": "Ubuntu", "release": "18.04"}
    # The seam defaults to {}: no LSB claim until a test sets one.
    assert await LsbRelease.process(SimulatedHost(name="h")) == {}


async def test_lsb_release_seam_returns_a_copy():
    host = SimulatedHost(name="h", lsb_release={"id": "Ubuntu"})
    release = await LsbRelease.process(host)
    release["codename"] = "bionic"
    assert host.lsb_release == {"id": "Ubuntu"}


async def test_lsb_release_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", lsb_release={"id": "Ubuntu", "release": "18.04"}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, LsbRelease) == {
        "web1": {"id": "Ubuntu", "release": "18.04"},
        "web2": {},
    }


# --- Mounts --------------------------------------------------------------------


async def test_mounts_reads_the_simulated_seam():
    mounts = {"/": {"device": "/dev/sdb1", "type": "ext4", "options": ["rw"]}}
    host = SimulatedHost(name="h", mounts=mounts)
    assert await Mounts.process(host) == mounts
    # The seam defaults to {}: a simulated machine with no mounts listed.
    assert await Mounts.process(SimulatedHost(name="h")) == {}


async def test_mounts_seam_returns_a_copy():
    host = SimulatedHost(
        name="h",
        mounts={"/": {"device": "/dev/sdb1", "type": "ext4", "options": ["rw"]}},
    )
    mounts = await Mounts.process(host)
    mounts["/"]["options"].append("noatime")
    mounts["/"]["device"] = "/dev/sdc1"
    mounts["/boot"] = {"device": "/dev/sda1", "type": "vfat", "options": ["rw"]}
    assert host.mounts == {
        "/": {"device": "/dev/sdb1", "type": "ext4", "options": ["rw"]}
    }


async def test_mounts_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(
            name="web1",
            mounts={"/": {"device": "/dev/sdb1", "type": "ext4", "options": ["rw"]}},
        ),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, Mounts) == {
        "web1": {"/": {"device": "/dev/sdb1", "type": "ext4", "options": ["rw"]}},
        "web2": {},
    }


# --- Port ----------------------------------------------------------------------

# The not-listening answer: what every tool reports when its port filter
# matches no row, and what an unseeded ``listening_ports`` seam reads as.
NOT_LISTENING = PortInfo(listening=False, process=None, pid=None)


def _listening(process: str | None, pid: int | None) -> PortInfo:
    """A listening record, with (or without, as ``None``) an owner."""
    return PortInfo(listening=True, process=process, pid=pid)


# The baseline's own fact fixtures (tests/facts/server.Port/*.json), captured
# verbatim: the ``command -v ss`` answer its ``facts`` block seeds, the port
# and protocol arguments, the command string the fixture records, its raw
# output lines and the record reemote derives. The last column is where
# reemote deliberately departs from the baseline's ``(process, pid)`` tuple:
# the ``ss_no_process_info`` rows are a listening port with no owner to name,
# where the baseline answers ``(None, None)`` and its ``server.wait`` would
# keep looping.
PORT_FIXTURES: list[tuple[str, str, int, str, str, list[str], PortInfo]] = [
    ("ss_empty", "/usr/sbin/ss", 53, "tcp", "ss -lptn | grep ':53 ' || true", [], NOT_LISTENING),
    (
        "ss_one_process",
        "/usr/sbin/ss",
        10025,
        "tcp",
        "ss -lptn | grep ':10025 ' || true",
        [
            'LISTEN 0      100        127.0.0.1:10025      0.0.0.0:*    users:(("smtpd",pid=3927036,fd=6),("master",pid=1997758,fd=97))'
        ],
        _listening("smtpd", 3927036),
    ),
    (
        "ss_two_processes",
        "/usr/sbin/ss",
        443,
        "tcp",
        "ss -lptn | grep ':443 ' || true",
        [
            'LISTEN 0      511          0.0.0.0:443       0.0.0.0:*    users:(("nginx",pid=3759498,fd=3),("nginx",pid=3759496,fd=3),("nginx",pid=2274336,fd=3))',
            'LISTEN 0      511             [::]:443          [::]:*    users:(("nginx",pid=3759498,fd=4),("nginx",pid=3759496,fd=4),("nginx",pid=2274336,fd=4))',
        ],
        _listening("nginx", 3759498),
    ),
    (
        "ss_no_process_info",
        "/usr/sbin/ss",
        22,
        "tcp",
        "ss -lptn | grep ':22 ' || true",
        [
            "LISTEN 0      128          0.0.0.0:22        0.0.0.0:*",
            "LISTEN 0      128             [::]:22           [::]:*",
        ],
        _listening(None, None),
    ),
    ("ss_udp_empty", "/usr/sbin/ss", 53, "udp", "ss -lpun | grep ':53 ' || true", [], NOT_LISTENING),
    (
        "ss_udp_one_process",
        "/usr/sbin/ss",
        53,
        "udp",
        "ss -lpun | grep ':53 ' || true",
        ['UNCONN 0      0          0.0.0.0:53        0.0.0.0:*    users:(("named",pid=1234,fd=512))'],
        _listening("named", 1234),
    ),
    (
        "netstat_tcp_empty",
        "",
        80,
        "tcp",
        "netstat -tlnp 2>/dev/null | awk '$4 ~ /:80$/'",
        [],
        NOT_LISTENING,
    ),
    (
        "netstat_tcp_one_process",
        "",
        80,
        "tcp",
        "netstat -tlnp 2>/dev/null | awk '$4 ~ /:80$/'",
        ["tcp        0      0 0.0.0.0:80              0.0.0.0:*               LISTEN      1234/nginx"],
        _listening("nginx", 1234),
    ),
    (
        "netstat_tcp_truncated_name",
        "",
        22,
        "tcp",
        "netstat -tlnp 2>/dev/null | awk '$4 ~ /:22$/'",
        ["tcp        0      0 0.0.0.0:22              0.0.0.0:*               LISTEN      2316/sshd [listener"],
        _listening("sshd", 2316),
    ),
    (
        "netstat_udp_one_process",
        "",
        53,
        "udp",
        "netstat -ulnp 2>/dev/null | awk '$4 ~ /:53$/'",
        ["udp        0      0 0.0.0.0:53              0.0.0.0:*                           1234/named"],
        _listening("named", 1234),
    ),
]


def test_port_tool_prefers_ss_then_netstat():
    assert Port._tool(has_ss=True) == "ss"
    # No ``ss`` on the box falls back to netstat, like the baseline.
    assert Port._tool(has_ss=False) == "netstat"


async def test_port_rejects_a_bad_port_or_protocol():
    # Both values are interpolated into a grep pattern or awk program, so a
    # bad one is rejected identically on both transports and from command().
    for host in (CannedPortHost("/usr/sbin/ss", ""), SimulatedHost(name="h")):
        with pytest.raises(TypeError, match="port must be an int"):
            await Port.process(host, "80 || 1")
    with pytest.raises(ValueError, match="protocol must be one of"):
        await Port.process(SimulatedHost(name="h"), 80, "sctp")
    with pytest.raises(ValueError, match="port must be between 1 and 65535"):
        Port.command("ss", 70000)
    with pytest.raises(ValueError, match="protocol must be one of"):
        Port.command("ss", 80, "sctp")


async def test_port_reads_the_simulated_seam():
    record = _listening("nginx", 1234)
    host = SimulatedHost(name="h", listening_ports={("tcp", 80): record})
    assert await Port.process(host, 80) == record
    # The other protocol and an unlisted port read as nothing listening.
    assert await Port.process(host, 80, "udp") == NOT_LISTENING
    assert await Port.process(host, 443) == NOT_LISTENING
    # An owner-less entry is still a listening port (the unprivileged answer).
    host = SimulatedHost(name="h", listening_ports={("tcp", 22): _listening(None, None)})
    assert await Port.process(host, 22) == _listening(None, None)
    # The seam defaults to {} -- a simulated machine with no sockets listed.
    assert await Port.process(SimulatedHost(name="h"), 80) == NOT_LISTENING


async def test_port_seam_returns_a_copy():
    host = SimulatedHost(name="h", listening_ports={("tcp", 80): _listening("nginx", 1234)})
    info = await Port.process(host, 80)
    info["listening"] = False
    info["process"] = "mutated"
    assert host.listening_ports == {("tcp", 80): _listening("nginx", 1234)}


async def test_port_gather_fact_across_hosts():
    record = _listening("nginx", 1234)
    hosts = [
        SimulatedHost(name="web1", listening_ports={("tcp", 80): record}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, Port, 80) == {"web1": record, "web2": NOT_LISTENING}
    # The protocol argument is forwarded to process verbatim.
    assert await gather_fact(hosts, Port, 80, protocol="udp") == {
        "web1": NOT_LISTENING,
        "web2": NOT_LISTENING,
    }


# --- Processes -----------------------------------------------------------------


async def test_processes_rejects_a_non_int_pid():
    # The BusyBox branch interpolates the pid into an awk program, so a
    # non-int pid is rejected identically on both transports.
    for host in (CannedProcessesHost("", ""), SimulatedHost(name="h")):
        with pytest.raises(TypeError, match="pid must be an int"):
            await Processes.process(host, pid="1")
    with pytest.raises(TypeError, match="pid must be an int"):
        Processes.command(busybox=True, pid="1 || 1")


async def test_processes_reads_the_simulated_seam():
    record = {
        "user": "root",
        "state": "Ss",
        "cpu_percent": 0.0,
        "mem_percent": 0.1,
        "command": "init",
        "args": "/sbin/init",
    }
    host = SimulatedHost(name="h", processes={1: record})
    assert await Processes.process(host) == {1: record}
    # A pid filter selects the single record; an absent PID reads as {}.
    assert await Processes.process(host, pid=1) == {1: record}
    assert await Processes.process(host, pid=999) == {}
    # The seam defaults to {} -- a simulated machine lists no processes.
    assert await Processes.process(SimulatedHost(name="h")) == {}


async def test_processes_seam_returns_a_copy():
    host = SimulatedHost(
        name="h",
        processes={
            1: {
                "user": "root",
                "state": "Ss",
                "cpu_percent": 0.0,
                "mem_percent": 0.1,
                "command": "init",
                "args": "/sbin/init",
            },
        },
    )
    result = await Processes.process(host)
    result[1]["args"] = "mutated"
    result[2] = {}
    single = await Processes.process(host, pid=1)
    single[1]["user"] = "nobody"
    assert host.processes == {
        1: {
            "user": "root",
            "state": "Ss",
            "cpu_percent": 0.0,
            "mem_percent": 0.1,
            "command": "init",
            "args": "/sbin/init",
        },
    }


async def test_processes_gather_fact_across_hosts():
    record = {
        "user": "root",
        "state": "Ss",
        "cpu_percent": 0.0,
        "mem_percent": 0.1,
        "command": "init",
        "args": "/sbin/init",
    }
    hosts = [
        SimulatedHost(name="web1", processes={1: record}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, Processes) == {"web1": {1: record}, "web2": {}}
    # The pid argument is forwarded to process verbatim.
    assert await gather_fact(hosts, Processes, pid=1) == {
        "web1": {1: record},
        "web2": {},
    }


# The Sysctl fact's tests were relocated to tests/modules/sysctl/test_sysctl.py
# alongside the class itself (the sysctl namespace is the canonical home for
# everything sysctl; server no longer exports the fact).


# --- PythonVersion -------------------------------------------------------------


def test_python_version_parse_rejects_anything_else():
    # An interpreter that got this far printed something; anything
    # unparsable is a broken interpreter or a broken snippet, never a
    # state to guess at.
    for output in ([], [""], ["3.12"], ["3.12.1.0"], ["oops"], ["3.x.1"]):
        with pytest.raises(ValueError):
            PythonVersion.parse(output)


async def test_python_version_reads_the_simulated_seam():
    entry = {"major": 3, "minor": 12, "micro": 1}
    host = SimulatedHost(name="h", python_versions={"python3.12": entry})
    assert await PythonVersion.process(host, "python3.12") == entry
    # The key is exactly how the caller names the interpreter.
    with pytest.raises(KeyError):
        await PythonVersion.process(host)


async def test_python_version_seam_returns_a_copy():
    entry = {"major": 3, "minor": 12, "micro": 1}
    host = SimulatedHost(name="h", python_versions={"python3": entry})
    answer = await PythonVersion.process(host, "python3")
    answer["micro"] = 99
    assert host.python_versions["python3"] == {"major": 3, "minor": 12, "micro": 1}


async def test_python_version_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(
            name="web1", python_versions={"python3": {"major": 3, "minor": 12, "micro": 1}}
        ),
        SimulatedHost(
            name="web2", python_versions={"python3": {"major": 3, "minor": 11, "micro": 2}}
        ),
    ]
    assert await gather_fact(hosts, PythonVersion, "python3") == {
        "web1": {"major": 3, "minor": 12, "micro": 1},
        "web2": {"major": 3, "minor": 11, "micro": 2},
    }


# --- Timezone ----------------------------------------------------------------


async def test_timezone_reads_the_simulated_seam():
    host = SimulatedHost(name="h", os_timezone="Australia/Sydney")
    assert await Timezone.process(host) == "Australia/Sydney"
    # The seam defaults to the baseline's fixture timezone: a simulated machine
    # always resolves /etc/localtime, deterministically.
    assert await Timezone.process(SimulatedHost(name="h")) == "Europe/Amsterdam"


async def test_timezone_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", os_timezone="Europe/London"),
        SimulatedHost(name="web2", os_timezone="America/New_York"),
    ]
    assert await gather_fact(hosts, Timezone) == {
        "web1": "Europe/London",
        "web2": "America/New_York",
    }


# --- Uptime --------------------------------------------------------------------


def test_uptime_parse_rejects_bad_rows_like_baseline():
    # A non-integer line raises ValueError -- the baseline's parser does no
    # guard, so int() surfaces the failure.
    with pytest.raises(ValueError):
        Uptime.parse(["oops"])


async def test_uptime_reads_the_simulated_seam():
    host = SimulatedHost(name="h", uptime_seconds=123)
    assert await Uptime.process(host) == 123
    # The seam defaults to the baseline's fixture uptime: a simulated machine
    # always answers with an uptime, deterministically.
    assert await Uptime.process(SimulatedHost(name="h")) == 86400


async def test_uptime_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", uptime_seconds=60),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, Uptime) == {"web1": 60, "web2": 86400}


# --- User ----------------------------------------------------------------------


async def test_user_reads_the_simulated_seam():
    host = SimulatedHost(name="h", os_user="alice")
    assert await User.process(host) == "alice"
    # The seam defaults to root: a simulated machine always answers
    # echo $USER.
    assert await User.process(SimulatedHost(name="h")) == "root"


async def test_user_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", os_user="alice"),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, User) == {"web1": "alice", "web2": "root"}


# --- Users ---------------------------------------------------------------------

# The fixture's expected fact, with the JSON login_time strings read as
# datetimes (the baseline's parser returns datetime objects; its test harness
# serializes them to ISO strings).
USERS_MIXED_FACT = {
    "root": {
        "home": "/root",
        "comment": "root",
        "shell": "/bin/ks",
        "group": "wheel",
        "groups": ["kmem", "sys", "tty", "operator", "staff", "guest"],
        "uid": 0,
        "gid": 0,
        "lastlog": "Sat Jun 5 12:03:23 -0600 2021",
        "login_time": datetime.fromisoformat("2021-06-05T12:03:23-06:00"),
        "password": "$rootpw$",
    },
    "_tesTy.test": {
        "home": "/home/_tesTy.test",
        "comment": None,
        "shell": "/bin/ksh",
        "group": "_tesTy.test",
        "groups": ["reemote"],
        "uid": 1004,
        "gid": 1004,
        "lastlog": "Sat Jun 12 13:43:42 -0600 2021",
        "login_time": datetime.fromisoformat("2021-06-12T13:43:42-06:00"),
        "password": "$testpw$",
    },
    "test.testy": {
        "home": "/home/test.testy",
        "comment": "Testy,,,",
        "shell": "/bin/ksh",
        "group": "test.testy",
        "groups": [],
        "uid": 1003,
        "gid": 1003,
        "lastlog": "Fri Jun 11 22:26:04 -0600 2021",
        "login_time": datetime.fromisoformat("2021-06-11T22:26:04-06:00"),
        "password": "$testpw$",
    },
    "noshell": {
        "home": "/home/noshell",
        "comment": "noshell comment with spaces",
        "shell": None,
        "group": "noshell",
        "groups": [],
        "uid": 1002,
        "gid": 1002,
        "lastlog": None,
        "login_time": None,
        "password": "",
    },
    "nohome": {
        "home": None,
        "comment": "nohome comment",
        "shell": "/bin/bash",
        "group": "nohome",
        "groups": [],
        "uid": 1002,
        "gid": 1002,
        "lastlog": None,
        "login_time": None,
        "password": "",
    },
    "freebsd": {
        "home": "/home/freebsd",
        "comment": "FreeBSD",
        "shell": "/bin/sh",
        "group": "freebsd",
        "groups": [],
        "uid": 1001,
        "gid": 1001,
        "lastlog": "Thu Aug 31 05:37:58 2023",
        "login_time": datetime.fromisoformat("2023-08-31T05:37:58"),
        "password": "$bsdpw$",
    },
    "freebsdnologin": {
        "home": "/home/freebsdnologin",
        "comment": "FreeBSD NoLogin",
        "shell": "/bin/sh",
        "group": "freebsdnologin",
        "groups": [],
        "uid": 1001,
        "gid": 1001,
        "lastlog": None,
        "login_time": None,
        "password": "",
    },
}


def test_users_parse_rejects_malformed_rows():
    # A row without the four ``|`` separators cannot be unpacked, exactly
    # like the baseline's rsplit.
    with pytest.raises(ValueError, match="not enough values to unpack"):
        Users.parse(["root:x:0:0:root:/root:/bin/bash"])


async def test_users_reads_the_simulated_seam():
    host = SimulatedHost(name="h", os_users={"alice": USERS_MIXED_FACT["_tesTy.test"]})
    assert await Users.process(host) == {"alice": USERS_MIXED_FACT["_tesTy.test"]}
    # The seam defaults to {}: a simulated machine lists no users until a
    # test sets one.
    assert await Users.process(SimulatedHost(name="h")) == {}


async def test_users_seam_returns_a_copy():
    host = SimulatedHost(name="h", os_users={"root": USERS_MIXED_FACT["root"]})
    users = await Users.process(host)
    users["root"]["groups"].append("intruder")
    users["root"]["shell"] = "/bin/zsh"
    users["mallory"] = {}
    assert host.os_users == {"root": USERS_MIXED_FACT["root"]}
    assert "intruder" not in host.os_users["root"]["groups"]


async def test_users_gather_fact_across_hosts():
    hosts = [
        SimulatedHost(name="web1", os_users={"root": USERS_MIXED_FACT["root"]}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, Users) == {
        "web1": {"root": USERS_MIXED_FACT["root"]},
        "web2": {},
    }


# --- Which ---------------------------------------------------------------------


async def test_which_reads_the_simulated_seam():
    host = SimulatedHost(name="h", command_paths={"python": "/usr/bin/python"})
    assert await Which.process(host, "python") == "/usr/bin/python"
    # An unknown command reads as None, and the seam is never shelled out to.
    assert await Which.process(host, "nosuchcommand") is None
    # The seam defaults to {}: a simulated machine resolves no commands
    # until a test names them.
    assert await Which.process(SimulatedHost(name="h"), "python") is None


async def test_which_gather_fact_forwards_the_command():
    hosts = [
        SimulatedHost(name="web1", command_paths={"python3": "/usr/bin/python3"}),
        SimulatedHost(name="web2", command_paths={"python3": "/usr/local/bin/python3"}),
    ]
    assert await gather_fact(hosts, Which, "python3") == {
        "web1": "/usr/bin/python3",
        "web2": "/usr/local/bin/python3",
    }


# --- server.group ------------------------------------------------------------


def test_group_add_command_shell_rendering():
    assert GroupAddCommand(group="docker").shell() == "groupadd docker"
    assert GroupAddCommand(group="docker", system=True).shell() == "groupadd -r docker"
    assert (
        GroupAddCommand(group="somegroup", system=True, gid=1000).shell()
        == "groupadd -r somegroup --gid 1000"
    )
    assert (
        GroupAddCommand(group="my group; whoami").shell()
        == "groupadd 'my group; whoami'"
    )
    assert command_shell(GroupAddCommand(group="docker"), sudo=True) == (
        "sudo groupadd docker"
    )


def test_group_del_command_shell_rendering():
    assert GroupDelCommand(group="docker").shell() == "groupdel docker"
    assert (
        GroupDelCommand(group="my group; whoami").shell()
        == "groupdel 'my group; whoami'"
    )
    assert command_shell(GroupDelCommand(group="docker"), sudo=True) == (
        "sudo groupdel docker"
    )


def test_group_mod_command_shell_rendering():
    assert GroupModCommand(group="developers", gid=10000).shell() == (
        "groupmod -g 10000 developers"
    )
    # ``gid`` renders the same way whether it arrives as an int or a string.
    assert GroupModCommand(group="developers", gid="10000").shell() == (
        "groupmod -g 10000 developers"
    )
    assert (
        GroupModCommand(group="my group; whoami", gid=10000).shell()
        == "groupmod -g 10000 'my group; whoami'"
    )
    assert command_shell(GroupModCommand(group="developers", gid=10000), sudo=True) == (
        "sudo groupmod -g 10000 developers"
    )


async def test_group_absorbs_unknown_keyword_arguments():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host, op(server.group, group="docker", _extra_global=True)
    )
    assert commands == [GroupAddCommand(group="docker")]


async def test_group_commands_mutate_the_simulated_host():
    host = SimulatedHost(name="h", os_groups=["wheel"])
    await send_command(host, GroupAddCommand(group="docker"))
    assert host.os_groups == ["wheel", "docker"]
    # An add carrying a gid records it in the parallel details seam; an add
    # carrying none records an unknown gid rather than guessing one.
    assert host.os_group_details["docker"] == {"gid": None, "members": ()}
    await send_command(host, GroupAddCommand(group="lusers", gid=1500))
    assert host.os_group_details["lusers"] == {"gid": 1500, "members": ()}
    # A repeat add leaves the list alone (the operation's fact check would
    # not yield it, but the seam stays safe regardless).
    await send_command(host, GroupAddCommand(group="docker"))
    assert host.os_groups == ["wheel", "docker", "lusers"]
    # A mod rewrites just the gid, leaving members and the name list alone.
    await send_command(host, GroupModCommand(group="lusers", gid=1600))
    assert host.os_group_details["lusers"] == {"gid": 1600, "members": ()}
    assert host.os_groups == ["wheel", "docker", "lusers"]
    # A del drops the name from both seams.
    await send_command(host, GroupDelCommand(group="docker"))
    assert host.os_groups == ["wheel", "lusers"]
    assert "docker" not in host.os_group_details


def ensure_groups(host: Host) -> Generator[OperationRequest]:
    """The example deploy: create the docker group, then a system group."""
    yield op(server.group, name="Create docker group", group="docker", sudo=True)
    yield op(
        server.group,
        name="Create lusers system group",
        group="lusers",
        system=True,
        gid=1500,
        sudo=True,
    )


def wheel_only_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts whose only group is wheel."""
    host = SimulatedHost.from_inventory(entry)
    host.os_groups = ["wheel"]  # fresh list per host
    return host


async def test_group_runs_across_hosts_in_lockstep():
    plans, report, hosts = await run(
        INVENTORY, ensure_groups, host_factory=wheel_only_factory
    )
    assert format_plan(plans).splitlines() == [
        "web1: Create docker group      [changed: group docker absent, will create]",
        "web1: Create lusers system group [changed: group lusers absent, will create]",
        "web2: Create docker group      [changed: group docker absent, will create]",
        "web2: Create lusers system group [changed: group lusers absent, will create]",
    ]
    assert report is not None
    # Lockstep: every host finishes the docker step before either creates
    # lusers, and the elevated shells land in the log.
    assert [e.name for e in report.log] == [
        "Create docker group",
        "Create docker group",
        "Create lusers system group",
        "Create lusers system group",
    ]
    log = format_log(report, show_commands=True)
    assert "$ sudo groupadd docker" in log
    assert "$ sudo groupadd -r lusers --gid 1500" in log
    for host in hosts:
        assert host.os_groups == ["wheel", "docker", "lusers"]


async def test_group_second_prepare_plans_no_change():
    host = SimulatedHost(name="h", os_groups=["wheel"])
    runtimes, plans = await run_prepare([host], ensure_groups)
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    assert [e.changed for e in report.log] == [True, True]
    assert host.os_groups == ["wheel", "docker", "lusers"]
    # The apply mutated the seam, so a fresh prepare sees both groups and
    # plans no change -- the operation is idempotent across runs.
    runtimes, plans = await run_prepare([host], ensure_groups)
    assert [p.changed for p in plans["h"]] == [False, False]
    assert [p.reason for p in plans["h"]] == [
        "group docker already present",
        "group lusers already present with gid 1500",
    ]


async def test_group_duplicate_requests_no_op_only_in_apply():
    def twice(host: Host) -> Generator[OperationRequest]:
        yield op(server.group, name="Create docker group", group="docker", sudo=True)
        yield op(
            server.group, name="Create docker group again", group="docker", sudo=True
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], twice)
    # The prepare cache persists across a host's requests and prepare never
    # sends, so both identical requests plan a change...
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    # ...while the per-step cache recreation makes the second a no-op.
    assert [e.changed for e in report.log] == [True, False]
    assert host.os_groups == ["docker"]


async def test_group_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, ensure_groups, host_factory=wheel_only_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert host.os_groups == ["wheel"]


# --- server.group: BusyBox backend (issue #77) --------------------------------


def test_group_busybox_command_rendering():
    assert GroupAddCommand(group="docker", busybox=True).shell() == "addgroup docker"
    assert (
        GroupAddCommand(group="lusers", system=True, gid=1500, busybox=True).shell()
        == "addgroup -S -g 1500 lusers"
    )
    # The same gid truthiness skip as the shadow rendering: 0 renders no flag.
    assert GroupAddCommand(group="docker", gid=0, busybox=True).shell() == (
        "addgroup docker"
    )
    assert (
        GroupAddCommand(group="my group; whoami", busybox=True).shell()
        == "addgroup 'my group; whoami'"
    )
    assert GroupDelCommand(group="docker", busybox=True).shell() == "delgroup docker"
    assert command_shell(GroupAddCommand(group="docker", busybox=True), sudo=True) == (
        "sudo addgroup docker"
    )
    assert command_shell(GroupDelCommand(group="docker", busybox=True), sudo=True) == (
        "sudo delgroup docker"
    )


# --- The BusyBox backend probe (issue #89) ------------------------------------
#
# Ubuntu 24.04 and Debian 12 ship /usr/bin/busybox from busybox-static while
# /usr/sbin/addgroup stays the adduser package's Perl script, so the binary's
# presence is not applet dispatch: the probe has to ask whether addgroup
# *resolves to* the busybox binary.


def test_busybox_applets_probe_command_shape():
    # Both names are resolved to their final targets, and the answer is
    # printed only when they are the same file and the applet exists at all.
    command = _BusyboxApplets.COMMAND
    assert 'readlink -f "$(command -v addgroup 2>/dev/null)"' in command
    assert 'readlink -f "$(command -v busybox 2>/dev/null)"' in command
    assert '[ -n "$a" ] && [ "$a" = "$b" ] && echo busybox' in command
    # The sbin directories are added to PATH inside the probe: a non-login SSH
    # session does not carry them, and both applet layouts live in one.
    assert "/usr/local/sbin:/usr/sbin:/sbin" in command
    # A miss is an empty answer, never a failed command.
    assert command.endswith("|| true")


def test_busybox_applets_parse():
    assert _BusyboxApplets.parse(["busybox\n"]) is True
    # Anything else -- empty (no applet, no binary, or two different files),
    # a stray path, or a readlink error line -- is not a BusyBox layout.
    assert _BusyboxApplets.parse([]) is False
    assert _BusyboxApplets.parse(["\n"]) is False
    assert _BusyboxApplets.parse(["/usr/sbin/adduser\n"]) is False


async def test_busybox_applets_real_transport():
    # The Alpine layout: addgroup resolves to the busybox binary.
    assert await _BusyboxApplets.process(CannedShellHost("busybox\n")) is True
    # The Debian/Ubuntu layout (a busybox binary, a Perl adduser behind
    # addgroup) and the stock RHEL one (neither name) both answer no.
    ubuntu = CannedShellHost("")
    assert await _BusyboxApplets.process(ubuntu) is False
    assert ubuntu.shells == [_BusyboxApplets.COMMAND]


async def test_group_busybox_applet_probe_skips_a_debian_host_with_busybox():
    # The issue #89 regression: Ubuntu's busybox-static answers Which("busybox")
    # while addgroup is the Perl script, so `sudo addgroup -S www` used to fail
    # with exit 51 "Option s is ambiguous". The applet probe keeps this host on
    # the shadow tools.
    host = SimulatedHost(
        name="h",
        command_paths={"busybox": "/usr/bin/busybox", "addgroup": "/usr/sbin/addgroup"},
    )
    ctx, commands = await materialize(
        host, op(server.group, group="www", system=True)
    )
    assert ctx.changed
    assert commands == [GroupAddCommand(group="www", system=True, busybox=False)]
    assert commands[0].shell() == "groupadd -r www"
    assert command_shell(commands[0], sudo=True) == "sudo groupadd -r www"


async def test_user_busybox_applet_probe_skips_a_debian_host_with_busybox():
    # The silent half of issue #89: `adduser -D` on Debian's Perl adduser
    # printed "Option d is ambiguous", exited 0 and created no user at all, so
    # a systemd unit carrying User=<name> died with status=217/USER far away.
    host = SimulatedHost(
        name="h",
        command_paths={"busybox": "/usr/bin/busybox", "adduser": "/usr/sbin/adduser"},
    )
    ctx, commands = await materialize(
        host, op(server.user, user="deploy", ensure_home=False)
    )
    assert ctx.changed
    assert commands[0] == UserAddCommand(
        user="deploy", home="/home/deploy", busybox=False
    )
    assert command_shell(commands[0], sudo=True).startswith("sudo useradd")


async def test_group_busybox_applies_then_idempotent():
    def ensure(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.group,
            name="Create developers system group",
            group="developers",
            system=True,
            gid=1500,
            sudo=True,
        )
        yield op(
            server.group,
            name="Remove wheel",
            group="wheel",
            present=False,
            sudo=True,
        )

    host = SimulatedHost(
        name="h",
        busybox_applets=True,
        os_groups=["wheel"],
    )
    runtimes, plans = await run_prepare([host], ensure)
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert "$ sudo addgroup -S -g 1500 developers" in log
    assert "$ sudo delgroup wheel" in log
    assert host.os_groups == ["developers"]
    assert host.os_group_details["developers"]["gid"] == 1500
    # The apply mutated the seams, so a fresh prepare sees both requests
    # satisfied -- BusyBox convergence, no shadow tools planned.
    runtimes, plans = await run_prepare([host], ensure)
    assert [p.changed for p in plans["h"]] == [False, False]


# --- server.user ------------------------------------------------------------


def test_user_add_command_shell_rendering():
    assert UserAddCommand(user="someuser").shell() == "useradd -M someuser"
    # The baseline's add.json argument order, verbatim.
    assert (
        UserAddCommand(
            user="someuser",
            home="homedir",
            shell_path="shellbin",
            group="mygroup",
            groups=("secondary_group", "another"),
            system=True,
            uid=1000,
            comment="Full Name",
            create_home=True,
            password="$somecryptedpassword$",
        ).shell()
        == "useradd -d homedir -s shellbin -g mygroup"
        " -G secondary_group,another -r --uid 1000 -c 'Full Name' -m"
        " -p '$somecryptedpassword$' someuser"
    )
    # unique=False renders -o; a uid of 0 is skipped (the baseline's `if uid:`).
    assert (
        UserAddCommand(user="someuser", uid=0, unique=False).shell()
        == "useradd -o -M someuser"
    )
    assert (
        UserAddCommand(user="someuser", home="/home/someuser", uid=0, unique=False).shell()
        == "useradd -d /home/someuser -o -M someuser"
    )
    # shlex leaves a safe name alone and quotes an unsafe one.
    assert (
        UserAddCommand(user="some user; whoami", comment="Full Name; rm -rf /").shell()
        == "useradd -c 'Full Name; rm -rf /' -M 'some user; whoami'"
    )
    assert command_shell(UserAddCommand(user="someuser"), sudo=True) == (
        "sudo useradd -M someuser"
    )


def test_user_mod_command_shell_rendering():
    assert UserModCommand(user="someuser", shell_path="/bin/false").shell() == (
        "usermod -s /bin/false someuser"
    )
    assert (
        UserModCommand(
            user="someuser",
            home="/home/someotheruser",
            shell_path="/bin/false",
            group="somegroup",
            groups=("group1", "group2", "group3"),
            comment="New Full Name",
        ).shell()
        == "usermod -d /home/someotheruser -s /bin/false -g somegroup"
        " -G group1,group2,group3 -c 'New Full Name' someuser"
    )
    # append=True is the -a -G pair (the baseline's append_secondary_groups).
    assert (
        UserModCommand(user="someuser", groups=("group3", "group4"), append=True).shell()
        == "usermod -a -G group3,group4 someuser"
    )
    # Group names are quoted individually, so a separator never merges them.
    assert (
        UserModCommand(user="someuser", groups=("group one", "group; two")).shell()
        == "usermod -G 'group one','group; two' someuser"
    )
    assert (
        UserModCommand(user="someuser", password="$pw$").shell()
        == "usermod -p '$pw$' someuser"
    )
    # Explicit empty values are states, not "leave alone": () clears every
    # secondary membership (-G '', never -a -- appending nothing must not
    # clear) and "" clears the GECOS field (-c ''); None renders neither.
    assert UserModCommand(user="someuser", groups=()).shell() == "usermod -G '' someuser"
    assert (
        UserModCommand(user="someuser", groups=(), append=True).shell()
        == "usermod -G '' someuser"
    )
    assert (
        UserModCommand(user="someuser", comment="").shell() == "usermod -c '' someuser"
    )
    assert (
        UserModCommand(user="someuser", groups=None, comment=None).shell()
        == "usermod someuser"
    )
    assert command_shell(UserModCommand(user="someuser"), sudo=True) == (
        "sudo usermod someuser"
    )


def test_user_del_command_shell_rendering():
    assert UserDelCommand(user="someuser").shell() == "userdel someuser"
    assert UserDelCommand(user="evil; rm -rf /").shell() == "userdel 'evil; rm -rf /'"
    assert command_shell(UserDelCommand(user="someuser"), sudo=True) == (
        "sudo userdel someuser"
    )
    # remove_home renders -r, force renders -f; both combine into one
    # short-option cluster in userdel(8) order (-rf, never -fr).
    assert UserDelCommand(user="someuser", remove_home=True).shell() == (
        "userdel -r someuser"
    )
    assert UserDelCommand(user="someuser", force=True).shell() == (
        "userdel -f someuser"
    )
    assert UserDelCommand(user="someuser", remove_home=True, force=True).shell() == (
        "userdel -rf someuser"
    )
    assert command_shell(
        UserDelCommand(user="someuser", remove_home=True, force=True), sudo=True
    ) == "sudo userdel -rf someuser"
    # A metacharacter username still lands quoted after the flags.
    assert UserDelCommand(user="evil; rm", remove_home=True).shell() == (
        "userdel -r 'evil; rm'"
    )


def test_home_descriptor_shell_rendering():
    assert _HomeMkdirCommand(path="/srv/deploy").shell() == "mkdir -p /srv/deploy"
    assert _HomeMkdirCommand(path="/home/evil $(id)").shell() == (
        "mkdir -p '/home/evil $(id)'"
    )
    assert _HomeChownCommand(path="homedir", user="someuser", group="mygroup").shell() == (
        "chown someuser:mygroup homedir"
    )
    assert _HomeChownCommand(path="homedir", user="some user", group="grp").shell() == (
        "chown 'some user':grp homedir"
    )
    assert command_shell(_HomeChownCommand(path="homedir", user="u", group="g"), sudo=True) == (
        "sudo chown u:g homedir"
    )


async def test_userdel_r_purges_the_simulated_home_subtree():
    # userdel -r (remove_home=True) clears the whole home and the mail spool
    # from the filesystem seams -- the #18 removal-purge rule, so File and
    # FileContents stop answering for the removed paths.
    home = "/home/legacy"
    host = SimulatedHost(
        name="h",
        os_users={"legacy": {"home": home}},
        directory_stats={home: {"user": "legacy", "group": "legacy", "mode": 755}},
        file_stats={
            f"{home}/.ssh/authorized_keys": {"mode": 600},
            "/var/spool/mail/legacy": {"mode": 644},
        },
        remote_files={f"{home}/.ssh/authorized_keys": b"ssh-rsa AAAA key\n"},
        existing_files={home, f"{home}/.ssh/authorized_keys", "/var/spool/mail/legacy"},
    )
    host.remove_user("legacy", remove_home=True)
    assert "legacy" not in host.os_users
    assert home not in host.directory_stats
    assert f"{home}/.ssh/authorized_keys" not in host.remote_files
    assert f"{home}/.ssh/authorized_keys" not in host.file_stats
    assert "/var/spool/mail/legacy" not in host.file_stats
    assert home not in host.existing_files
    # The facts stop answering for the purged paths.
    assert await FileContents.process(host, f"{home}/.ssh/authorized_keys") is None
    assert await File.process(host, home) is None


async def test_userdel_plain_leaves_the_home_in_place():
    # Without remove_home the account row drops but the home directory stays
    # (baseline parity -- plain userdel removes no files).
    home = "/home/legacy"
    host = SimulatedHost(
        name="h",
        os_users={"legacy": {"home": home}},
        directory_stats={home: {"user": "legacy", "group": "legacy", "mode": 755}},
        remote_files={f"{home}/note": b"keep me\n"},
    )
    host.remove_user("legacy")
    assert "legacy" not in host.os_users
    assert home in host.directory_stats
    assert host.remote_files[f"{home}/note"] == b"keep me\n"


def remove_home_deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        server.user,
        name="Remove legacy with home",
        user="legacy",
        present=False,
        remove_home=True,
        sudo=True,
    )


async def test_userdel_r_applies_then_idempotent():
    host = SimulatedHost(
        name="h",
        os_users={"legacy": {"home": "/home/legacy"}},
        directory_stats={"/home/legacy": {"user": "legacy", "mode": 755}},
        remote_files={"/home/legacy/.bashrc": b"export FOO=1\n"},
        os_groups=["web"],
    )
    runtimes, plans = await run_prepare([host], remove_home_deploy)
    assert [p.changed for p in plans["h"]] == [True]
    report = await run_apply(runtimes, plans=plans)
    assert [e.changed for e in report.log] == [True]
    assert "$ sudo userdel -r legacy" in format_log(report, show_commands=True)
    assert "legacy" not in host.os_users
    assert "/home/legacy" not in host.directory_stats
    assert "/home/legacy/.bashrc" not in host.remote_files
    # The apply purged the seam, so a fresh prepare sees the user gone and
    # plans no change -- idempotent across runs.
    runtimes, plans = await run_prepare([host], remove_home_deploy)
    assert [p.changed for p in plans["h"]] == [False]


def clear_deploy_memberships(host: Host) -> Generator[OperationRequest]:
    """The users-role normalization: no secondary groups, no GECOS comment."""
    yield op(
        server.user,
        name="Normalize the deploy account",
        user="deploy",
        groups=(),
        comment="",
        ensure_home=False,
        sudo=True,
    )


async def test_user_empty_values_apply_then_idempotent():
    host = SimulatedHost(
        name="h",
        os_users={
            "deploy": {
                "home": "/home/deploy",
                "groups": ["wheel", "web"],
                "comment": "Deploy User",
            }
        },
    )
    runtimes, plans = await run_prepare([host], clear_deploy_memberships)
    assert [p.changed for p in plans["h"]] == [True]
    report = await run_apply(runtimes, plans=plans)
    assert [e.changed for e in report.log] == [True]
    assert "$ sudo usermod -G '' -c '' deploy" in format_log(report, show_commands=True)
    assert host.os_users["deploy"]["groups"] == []
    assert host.os_users["deploy"]["comment"] is None
    # The apply cleared both fields, so a fresh prepare sees the account
    # already as requested and plans no change -- idempotent across runs.
    runtimes, plans = await run_prepare([host], clear_deploy_memberships)
    assert [p.changed for p in plans["h"]] == [False]


async def test_user_mod_empty_values_mutate_the_simulated_host():
    host = SimulatedHost(
        name="h",
        os_users={"deploy": {"groups": ["wheel"], "comment": "Deploy User"}},
    )
    await send_command(host, UserModCommand(user="deploy", groups=(), comment=""))
    assert host.os_users["deploy"]["groups"] == []
    assert host.os_users["deploy"]["comment"] is None
    # None carries no write: an unrelated field update leaves both alone.
    await send_command(host, UserModCommand(user="deploy", shell_path="/bin/sh"))
    assert host.os_users["deploy"]["shell"] == "/bin/sh"
    assert host.os_users["deploy"]["groups"] == []
    assert host.os_users["deploy"]["comment"] is None


async def test_user_absorbs_unknown_keyword_arguments():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host, op(server.user, user="deploy", _extra_global=True, ensure_home=False)
    )
    assert commands == [UserAddCommand(user="deploy", home="/home/deploy", groups=())]


async def test_user_groups_kwarg_must_stay_hashable():
    # op() hashes every argument for compose(dedupe=True), so a list is
    # rejected at request construction -- the option is tuple-only.
    with pytest.raises(UnhashableArgumentError):
        op(server.user, user="deploy", groups=["wheel", "web"])
    request = op(server.user, user="deploy", groups=("wheel", "web"), ensure_home=False)
    assert request.kwargs["groups"] == ("wheel", "web")


async def test_user_commands_mutate_the_simulated_host():
    host = SimulatedHost(name="h", os_groups=["web", "wheel", "admins"])
    await send_command(
        host,
        UserAddCommand(
            user="deploy",
            home="/srv/deploy",
            shell_path="/bin/bash",
            group="web",
            groups=("wheel",),
            comment="Deploy User",
        ),
    )
    row = host.os_users["deploy"]
    assert row["home"] == "/srv/deploy"
    assert row["shell"] == "/bin/bash"
    assert row["group"] == "web"
    assert row["groups"] == ["wheel"]
    assert row["comment"] == "Deploy User"
    # The home pair rides the files.directory seams: mkdir then chown.
    await send_command(host, _HomeMkdirCommand(path="/srv/deploy"))
    assert host.directory_stats["/srv/deploy"] == {
        "mode": 755,
        "user": "root",
        "group": "root",
    }
    await send_command(
        host, _HomeChownCommand(path="/srv/deploy", user="deploy", group="web")
    )
    assert host.directory_stats["/srv/deploy"] == {
        "mode": 755,
        "user": "deploy",
        "group": "web",
    }
    # A modify writes only the fields the descriptor carries, and -a unions.
    await send_command(
        host, UserModCommand(user="deploy", shell_path="/bin/sh", groups=("admins",), append=True)
    )
    assert host.os_users["deploy"]["shell"] == "/bin/sh"
    assert host.os_users["deploy"]["groups"] == ["wheel", "admins"]
    await send_command(host, UserModCommand(user="deploy", groups=("web",)))
    assert host.os_users["deploy"]["groups"] == ["web"]
    # userdel leaves the home directory alone (no -r is ever emitted).
    await send_command(host, UserDelCommand(user="deploy"))
    assert "deploy" not in host.os_users
    assert "/srv/deploy" in host.directory_stats


def ensure_deploy_users(host: Host) -> Generator[OperationRequest]:
    """The example deploy: create the deploy user, then drop the legacy one."""
    yield op(
        server.user,
        name="Create the deploy user",
        user="deploy",
        home="/srv/deploy",
        shell="/bin/bash",
        group="web",
        groups=("wheel",),
        sudo=True,
    )
    yield op(
        server.user,
        name="Remove the legacy user",
        user="legacy",
        present=False,
        sudo=True,
    )


def users_only_factory(entry: dict) -> Host:
    """``host_factory`` building hosts whose only user is the legacy one."""
    host = SimulatedHost.from_inventory(entry)
    host.os_users = {"legacy": {"home": "/home/legacy", "group": "legacy"}}
    host.os_groups = ["web", "wheel"]
    return host


async def test_user_runs_across_hosts_in_lockstep():
    plans, report, hosts = await run(
        INVENTORY, ensure_deploy_users, host_factory=users_only_factory
    )
    assert [[p.request.name, p.changed] for p in plans["web1"]] == [
        ["Create the deploy user", True],
        ["Remove the legacy user", True],
    ]
    assert report is not None
    # Lockstep: every host creates the user before either removes one.
    assert [e.name for e in report.log] == [
        "Create the deploy user",
        "Create the deploy user",
        "Remove the legacy user",
        "Remove the legacy user",
    ]
    log = format_log(report, show_commands=True)
    assert "$ sudo useradd -d /srv/deploy -s /bin/bash -g web -G wheel -M deploy" in log
    assert "$ sudo mkdir -p /srv/deploy" in log
    assert "$ sudo chown deploy:web /srv/deploy" in log
    assert "$ sudo userdel legacy" in log
    for host in hosts:
        assert sorted(host.os_users) == ["deploy"]
        assert host.directory_stats["/srv/deploy"]["user"] == "deploy"


async def test_user_second_prepare_plans_no_change():
    host = SimulatedHost(name="h", os_groups=["web", "wheel"])
    host.os_users = {"legacy": {"home": "/home/legacy", "group": "legacy"}}
    runtimes, plans = await run_prepare([host], ensure_deploy_users)
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    assert [e.changed for e in report.log] == [True, True]
    # The apply mutated the seams, so a fresh prepare sees the requested
    # state and plans no change -- the operation is idempotent across runs.
    runtimes, plans = await run_prepare([host], ensure_deploy_users)
    assert [p.changed for p in plans["h"]] == [False, False]
    assert [p.reason for p in plans["h"]] == [
        "user deploy already as requested; directory /srv/deploy already exists",
        "user legacy already absent",
    ]


async def test_user_duplicate_requests_no_op_only_in_apply():
    def twice(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.user, name="Create deploy", user="deploy", ensure_home=False, sudo=True
        )
        yield op(
            server.user,
            name="Create deploy again",
            user="deploy",
            ensure_home=False,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], twice)
    # The prepare cache persists across a host's requests and prepare never
    # sends, so both identical requests plan a change...
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    # ...while the per-step cache recreation makes the second a no-op.
    assert [e.changed for e in report.log] == [True, False]
    assert sorted(host.os_users) == ["deploy"]


async def test_user_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, ensure_deploy_users, host_factory=users_only_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert sorted(host.os_users) == ["legacy"]
        assert host.directory_stats == {}


async def test_user_never_branches_on_the_home_state():
    # The ensure_home probes are awaited on every pass, so the request
    # sequence cannot depend on what they return: an owned directory, a
    # symlinked path and an absent one all take the same fact reads and
    # plan the identical (empty) command list for an up-to-date user.
    for directories, links in (
        ({"homedir": {"user": "someuser", "group": "someuser"}}, {}),
        ({"homedir": False}, {"homedir": {"mode": 777}}),
    ):
        host = SimulatedHost(
            name="h",
            os_users={"someuser": {"home": "homedir", "group": "someuser"}},
            directory_stats=directories,
            link_stats=links,
        )
        ctx, commands = await materialize(
            host, op(server.user, user="someuser", home="homedir")
        )
        assert not ctx.changed
        assert commands == []


async def test_user_home_probe_facts_are_the_server_local_stand_ins():
    # The zero-cross-module-import invariant keeps the home probes private
    # to the server namespace, but they must read exactly the seams the
    # files facts use and shell out the same guarded forms.
    assert _HomeDirectory.command("/srv/deploy").startswith("test -d /srv/deploy && ")
    assert "stat -c 'user=%U group=%G'" in _HomeDirectory.command("/srv/deploy")
    assert _HomeIsLink.command("/srv/deploy") == "test -L /srv/deploy && echo yes"
    host = CannedShellHost("")
    assert await _HomeDirectory.process(host, "/srv/deploy") is None
    assert host.shells == [_HomeDirectory.command("/srv/deploy")]
    host = CannedShellHost("user=someuser group=mygroup")
    assert await _HomeDirectory.process(host, "homedir") == {
        "user": "someuser",
        "group": "mygroup",
    }
    host = CannedShellHost("/srv/deploy: not a directory")
    assert await _HomeDirectory.process(host, "/srv/deploy") is False
    assert await _HomeIsLink.process(CannedShellHost("yes"), "homedir") is True


# --- server.user: BusyBox backend (issue #77) ---------------------------------


def test_user_busybox_command_rendering():
    # The defaults: ``-D`` (never a password prompt) and ``-H`` (the
    # create_home=False default); the shadow -M/-d pair is not rendered.
    assert UserAddCommand(user="someuser", busybox=True).shell() == (
        "adduser -D -H someuser"
    )
    assert (
        UserAddCommand(
            user="deploy",
            home="/srv/deploy",
            shell_path="/bin/sh",
            group="web",
            groups=("wheel",),
            system=True,
            uid=1500,
            comment="Deploy User",
            create_home=True,
            password="$6$ignored",
            busybox=True,
        ).shell()
        == "adduser -D -u 1500 -G web -g 'Deploy User' -h /srv/deploy "
        "-s /bin/sh -S deploy"
    )
    assert UserDelCommand(user="legacy", busybox=True).shell() == "deluser legacy"
    assert (
        UserDelCommand(user="legacy", remove_home=True, busybox=True).shell()
        == "deluser --remove-home legacy"
    )
    assert (
        GroupMemberAddCommand(user="deploy", group="wheel").shell()
        == "adduser deploy wheel"
    )
    assert (
        GroupMemberDelCommand(user="deploy", group="wheel").shell()
        == "delgroup deploy wheel"
    )
    assert ChPasswdCommand(user="deploy", password="x").shell() == (
        "sh -c 'echo deploy:x | chpasswd -e'"
    )
    # A metacharacter-carrying hash is quoted at both layers, and the
    # compound chain rides sh -c so elevation covers the whole pipeline.
    assert ChPasswdCommand(user="deploy", password="$6$abc").shell() == (
        "sh -c 'echo '\"'\"'deploy:$6$abc'\"'\"' | chpasswd -e'"
    )
    assert command_shell(
        UserAddCommand(user="someuser", busybox=True), sudo=True
    ) == "sudo adduser -D -H someuser"
    assert command_shell(
        GroupMemberAddCommand(user="deploy", group="wheel"), sudo=True
    ) == "sudo adduser deploy wheel"


async def test_busybox_membership_commands_mutate_the_simulated_host():
    host = SimulatedHost(
        name="h",
        os_groups=["wheel"],
        os_users={"deploy": {"home": "/home/deploy", "groups": []}},
    )
    await send_command(host, GroupMemberAddCommand(user="deploy", group="wheel"))
    assert host.os_users["deploy"]["groups"] == ["wheel"]
    assert host.os_group_details["wheel"]["members"] == ("deploy",)
    await send_command(host, ChPasswdCommand(user="deploy", password="$6$abc"))
    assert host.os_users["deploy"]["password"] == "$6$abc"
    await send_command(host, GroupMemberDelCommand(user="deploy", group="wheel"))
    assert host.os_users["deploy"]["groups"] == []
    assert host.os_group_details["wheel"]["members"] == ()
    # The group itself survives a membership delgroup.
    assert "wheel" in host.os_groups


async def test_user_busybox_applies_then_idempotent():
    def ensure(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.user,
            name="Ensure deploy",
            user="deploy",
            shell="/bin/sh",
            groups=("wheel",),
            password="$6$abc",
            sudo=True,
        )
        yield op(
            server.user,
            name="Remove legacy with home",
            user="legacy",
            present=False,
            remove_home=True,
            sudo=True,
        )

    host = SimulatedHost(
        name="h",
        busybox_applets=True,
        os_users={"legacy": {"home": "/home/legacy"}},
        os_groups=["wheel"],
        directory_stats={"/home/legacy": {"user": "legacy", "mode": 755}},
        remote_files={"/home/legacy/.bashrc": b"export FOO=1\n"},
    )
    runtimes, plans = await run_prepare([host], ensure)
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    # create_home defaults to False, so the applet carries -H (the shadow
    # path's -M equivalent); ensure_home then mkdirs/chowns the home.
    assert "$ sudo adduser -D -h /home/deploy -s /bin/sh -H deploy" in log
    assert "$ sudo sh -c 'echo '\"'\"'deploy:$6$abc'\"'\"' | chpasswd -e'" in log
    assert "$ sudo adduser deploy wheel" in log
    assert "$ sudo deluser --remove-home legacy" in log
    # Not one shadow tool was planned.
    assert "useradd" not in log
    assert "userdel" not in log
    row = host.os_users["deploy"]
    assert row["shell"] == "/bin/sh"
    assert row["groups"] == ["wheel"]
    assert row["password"] == "$6$abc"
    assert "legacy" not in host.os_users
    assert "/home/legacy" not in host.remote_files
    # The apply mutated the seams, so a fresh prepare sees both requests
    # already satisfied -- BusyBox convergence without the shadow tools.
    runtimes, plans = await run_prepare([host], ensure)
    assert [p.changed for p in plans["h"]] == [False, False]


# --- hostname operation -------------------------------------------------------


def test_set_hostname_command_shell_rendering():
    assert (
        SetHostnameCommand(hostname="web1.example.com").shell()
        == "hostname web1.example.com"
    )
    assert (
        SetHostnameCommand(hostname="web1.example.com", hostnamectl=True).shell()
        == "hostnamectl set-hostname web1.example.com"
    )
    # The baseline's QuoteString: a name carrying shell metacharacters is quoted.
    assert (
        SetHostnameCommand(hostname="my host; whoami", hostnamectl=True).shell()
        == "hostnamectl set-hostname 'my host; whoami'"
    )
    assert (
        SetHostnameCommand(hostname="my host; whoami").shell()
        == "hostname 'my host; whoami'"
    )
    assert command_shell(SetHostnameCommand(hostname="web1"), sudo=True) == (
        "sudo hostname web1"
    )
    assert command_shell(
        SetHostnameCommand(hostname="web1", hostnamectl=True), sudo=True
    ) == "sudo hostnamectl set-hostname web1"
    assert command_shell(
        SetHostnameCommand(hostname="web1", hostnamectl=True), su=True
    ) == "su -c 'hostnamectl set-hostname web1'"


async def test_hostname_absorbs_unknown_keyword_arguments():
    host = SimulatedHost(name="h", os_hostname="old-host.net")
    _ctx, commands = await materialize(
        host, op(server.hostname, hostname="web1.example.com", _extra_global=True)
    )
    assert commands == [SetHostnameCommand(hostname="web1.example.com")]


async def test_hostname_command_mutates_the_simulated_host():
    host = SimulatedHost(name="h")
    await send_command(
        host, SetHostnameCommand(hostname="web1.example.com", hostnamectl=True)
    )
    assert host.os_hostname == "web1.example.com"
    # Both command forms set the same running hostname in the simulation.
    await send_command(host, SetHostnameCommand(hostname="web2.example.com"))
    assert host.os_hostname == "web2.example.com"


def set_hostnames(host: Host) -> Generator[OperationRequest]:
    """The example deploy: name each host after its inventory label."""
    yield op(
        server.hostname,
        name="Set hostname",
        hostname=f"{host.name}.example.com",
        sudo=True,
    )


def old_hostname_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts with hostnamectl available."""
    host = SimulatedHost.from_inventory(entry)
    host.os_hostname = "old-host.net"
    host.command_paths = {"hostnamectl": "/usr/bin/hostnamectl"}
    return host


async def test_hostname_runs_across_hosts_in_lockstep():
    plans, report, hosts = await run(
        INVENTORY, set_hostnames, host_factory=old_hostname_factory
    )
    assert format_plan(plans).splitlines() == [
        (
            "web1: Set hostname             [changed: hostname is 'old-host.net', "
            "will set 'web1.example.com']"
        ),
        (
            "web2: Set hostname             [changed: hostname is 'old-host.net', "
            "will set 'web2.example.com']"
        ),
    ]
    assert report is not None
    assert [e.name for e in report.log] == ["Set hostname", "Set hostname"]
    log = format_log(report, show_commands=True)
    # The elevated shells land in the log, one per host.
    assert "$ sudo hostnamectl set-hostname web1.example.com" in log
    assert "$ sudo hostnamectl set-hostname web2.example.com" in log
    for host in hosts:
        assert host.os_hostname == f"{host.name}.example.com"


async def test_hostname_without_hostnamectl_runs_the_bare_command():
    def legacy_factory(entry: dict) -> Host:
        host = SimulatedHost.from_inventory(entry)
        host.os_hostname = "old-host.net"
        return host

    _plans, report, hosts = await run(
        INVENTORY, set_hostnames, host_factory=legacy_factory
    )
    assert report is not None
    log = format_log(report, show_commands=True)
    assert "$ sudo hostname web1.example.com" in log
    assert "$ sudo hostname web2.example.com" in log
    for host in hosts:
        assert host.os_hostname == f"{host.name}.example.com"


async def test_hostname_second_prepare_plans_no_change():
    host = old_hostname_factory({"host": "h", "family": "Ubuntu", "connection": {}})
    runtimes, plans = await run_prepare([host], set_hostnames)
    assert [p.changed for p in plans["h"]] == [True]
    report = await run_apply(runtimes, plans=plans)
    assert [e.changed for e in report.log] == [True]
    assert host.os_hostname == "h.example.com"
    # The apply mutated the seam, so a fresh prepare sees the new name and
    # plans no change -- the operation is idempotent across runs.
    runtimes, plans = await run_prepare([host], set_hostnames)
    assert [p.changed for p in plans["h"]] == [False]
    assert [p.reason for p in plans["h"]] == ["hostname is set"]


async def test_hostname_duplicate_requests_no_op_only_in_apply():
    def twice(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.hostname, name="Set hostname", hostname="web1.example.com",
            sudo=True,
        )
        yield op(
            server.hostname, name="Set hostname again", hostname="web1.example.com",
            sudo=True,
        )

    host = SimulatedHost(name="h", os_hostname="old-host.net")
    runtimes, plans = await run_prepare([host], twice)
    # The prepare cache persists across a host's requests and prepare never
    # sends, so both identical requests plan a change...
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    # ...while the per-step cache recreation makes the second a no-op.
    assert [e.changed for e in report.log] == [True, False]
    assert host.os_hostname == "web1.example.com"


async def test_hostname_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, set_hostnames, host_factory=old_hostname_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert host.os_hostname == "old-host.net"


# --- kill operation -----------------------------------------------------------


NGINX_RECORD = {
    "user": "root",
    "state": "Ss",
    "cpu_percent": 0.0,
    "mem_percent": 0.1,
    "command": "nginx",
    "args": "nginx: master process /usr/sbin/nginx",
}
SSHD_RECORD = {
    "user": "root",
    "state": "Ss",
    "cpu_percent": 0.0,
    "mem_percent": 0.0,
    "command": "sshd",
    "args": "/usr/sbin/sshd -D",
}


def test_kill_command_shell_rendering():
    assert KillCommand(pid=1234).shell() == "kill -TERM 1234"
    assert KillCommand(pid=5678, signal="KILL").shell() == "kill -KILL 5678"
    # The baseline's QuoteString: a signal carrying shell metacharacters is
    # quoted, so it reaches kill literally instead of being executed.
    assert (
        KillCommand(pid=1234, signal="9; rm -rf /").shell()
        == "kill '-9; rm -rf /' 1234"
    )
    assert command_shell(KillCommand(pid=1234), sudo=True) == "sudo kill -TERM 1234"
    assert command_shell(KillCommand(pid=1234), su=True) == "su -c 'kill -TERM 1234'"


async def test_kill_is_stateless_and_sets_the_reason():
    # No processes seeded at all: the operation reads no fact and still
    # plans the kill (the baseline's non-idempotent behaviour).
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(host, op(server.kill, pid=1234))
    assert ctx.changed
    assert ctx.reason == "kill process 1234 with signal TERM"
    assert commands == [KillCommand(pid=1234)]


async def test_kill_reads_no_fact():
    host = CannedShellHost("")
    _ctx, commands = await materialize(host, op(server.kill, pid=1234))
    assert commands == [KillCommand(pid=1234)]
    # Not a single shell was gathered -- the PID is the caller's input.
    assert host.shells == []


async def test_kill_absorbs_unknown_keyword_arguments():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host, op(server.kill, pid=1234, _extra_global=True)
    )
    assert commands == [KillCommand(pid=1234)]


async def test_kill_command_mutates_the_simulated_host():
    host = SimulatedHost(
        name="h", processes={1234: dict(NGINX_RECORD), 5678: dict(SSHD_RECORD)}
    )
    await send_command(host, KillCommand(pid=1234))
    assert 1234 not in host.processes
    # The Processes fact's next read no longer lists the killed PID.
    assert await Processes.process(host) == {5678: SSHD_RECORD}
    # An absent PID is tolerated by the simulation (the real kill would
    # exit non-zero and fail the apply step).
    await send_command(host, KillCommand(pid=9999))
    assert 5678 in host.processes


def kill_workers(host: Host) -> Generator[OperationRequest]:
    """The example deploy: kill one known PID, elevated."""
    yield op(server.kill, name="Kill worker", pid=1234, sudo=True)


def worker_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts running one nginx PID."""
    host = SimulatedHost.from_inventory(entry)
    host.processes = {1234: dict(NGINX_RECORD)}
    return host


async def test_kill_runs_across_hosts_in_lockstep():
    plans, report, hosts = await run(
        INVENTORY, kill_workers, host_factory=worker_factory
    )
    assert format_plan(plans).splitlines() == [
        f"web1: {'Kill worker':<24} [changed: kill process 1234 with signal TERM]",
        f"web2: {'Kill worker':<24} [changed: kill process 1234 with signal TERM]",
    ]
    assert report is not None
    assert [e.name for e in report.log] == ["Kill worker", "Kill worker"]
    log = format_log(report, show_commands=True)
    # The elevated shells land in the log, one per host.
    assert log.count("$ sudo kill -TERM 1234") == 2
    for host in hosts:
        assert host.processes == {}


async def test_kill_is_not_idempotent_across_runs():
    host = worker_factory({"host": "h", "family": "Ubuntu", "connection": {}})
    runtimes, plans = await run_prepare([host], kill_workers)
    assert [p.changed for p in plans["h"]] == [True]
    report = await run_apply(runtimes, plans=plans)
    assert [e.changed for e in report.log] == [True]
    assert host.processes == {}
    # Stateless: even with the PID gone a fresh prepare still plans the
    # kill -- unlike server.hostname, there is no fact to compare against.
    _runtimes, plans = await run_prepare([host], kill_workers)
    assert [p.changed for p in plans["h"]] == [True]


async def test_kill_duplicate_requests_both_change_in_apply():
    def twice(host: Host) -> Generator[OperationRequest]:
        yield op(server.kill, name="Kill worker", pid=1234, sudo=True)
        yield op(server.kill, name="Kill worker again", pid=1234, sudo=True)

    host = worker_factory({"host": "h", "family": "Ubuntu", "connection": {}})
    runtimes, plans = await run_prepare([host], twice)
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    # No fact check makes the second a no-op: both steps report a change.
    # On a real host the second kill of the dead PID would exit non-zero
    # (CommandError); the simulation tolerates the absent PID.
    assert [e.changed for e in report.log] == [True, True]


async def test_kill_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, kill_workers, host_factory=worker_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert host.processes == {1234: NGINX_RECORD}


def build_kill_nginx(
    snapshot: dict[str, dict[int, dict]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """The example factory: close over a frozen Processes snapshot.

    The returned deploy branches only on the snapshot taken BEFORE either
    phase, so both phases yield the identical request sequence -- the
    determinism-safe way to turn "find the PID" into "kill it" in one run.
    """

    def deploy(host: Host) -> Generator[OperationRequest]:
        for pid, info in sorted(snapshot[host.name].items()):
            if info["command"] == "nginx":
                yield op(
                    server.kill, name=f"Kill nginx ({pid})", pid=pid, sudo=True
                )

    return deploy


async def test_kill_snapshot_factory_runs_deterministically():
    def factory(entry: dict) -> Host:
        host = SimulatedHost.from_inventory(entry)
        host.processes = {1234: dict(NGINX_RECORD), 5678: dict(SSHD_RECORD)}
        return host

    # The snapshot half of the pattern: one concurrent Processes read
    # across the fleet, keyed by host name, before any deploy runs.
    snapshot = await gather_fact([factory(e) for e in INVENTORY], Processes)
    deploy = build_kill_nginx(snapshot)

    plans, report, _hosts = await run(INVENTORY, deploy, host_factory=factory, dry=True)
    assert report is None
    assert [p.request.name for p in plans["web1"]] == ["Kill nginx (1234)"]

    plans, report, hosts = await run(INVENTORY, deploy, host_factory=factory)
    assert report is not None
    # Same plan from the same frozen snapshot -- no DeterminismError.
    assert [p.request.name for p in plans["web2"]] == ["Kill nginx (1234)"]
    for host in hosts:
        assert host.processes == {5678: SSHD_RECORD}


async def test_kill_branching_on_live_state_raises_determinism_error():
    def live_branch(host: Host) -> Generator[OperationRequest]:
        yield op(server.kill, name="Kill parent", pid=1234, sudo=True)
        # The illegal branch: consult live state the first kill mutates.
        # Prepare sees the parent alive and plans one request; apply's
        # second pull sees it dead and yields a second -- divergence.
        if 1234 not in host.processes:
            yield op(server.kill, name="Kill child", pid=5678, sudo=True)

    host = SimulatedHost(
        name="h", processes={1234: dict(NGINX_RECORD), 5678: dict(SSHD_RECORD)}
    )
    runtimes, plans = await run_prepare([host], live_branch)
    assert [p.request.name for p in plans["h"]] == ["Kill parent"]
    with pytest.raises(DeterminismError):
        await run_apply(runtimes, plans=plans)


# --- server.modprobe ---------------------------------------------------------


def test_modprobe_command_shell_rendering():
    assert ModprobeCommand(modules=("floppy",)).shell() == "modprobe -a floppy"
    assert (
        ModprobeCommand(modules=("floppy",), force=True).shell()
        == "modprobe -f -a floppy"
    )
    assert (
        ModprobeCommand(modules=("floppy",), present=False).shell()
        == "modprobe -r -a floppy"
    )
    assert (
        ModprobeCommand(modules=("floppy",), present=False, force=True).shell()
        == "modprobe -f -r -a floppy"
    )
    assert ModprobeCommand(modules=("mod1", "mod3")).shell() == "modprobe -a mod1 mod3"
    assert (
        ModprobeCommand(modules=("evil; rm -rf /",)).shell()
        == "modprobe -a 'evil; rm -rf /'"
    )
    assert command_shell(ModprobeCommand(modules=("floppy",)), sudo=True) == (
        "sudo modprobe -a floppy"
    )


async def test_modprobe_absorbs_unknown_keyword_arguments():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host, op(server.modprobe, module="floppy", _extra_global=True)
    )
    assert commands == [ModprobeCommand(modules=("floppy",))]


async def test_modprobe_commands_mutate_the_simulated_host():
    host = SimulatedHost(name="h")
    await send_command(host, ModprobeCommand(modules=("floppy", "loop")))
    assert set(host.kernel_modules) == {"floppy", "loop"}
    assert host.kernel_modules["floppy"]["state"] == "Live"
    # A repeat load leaves an existing info dict alone (the operation's fact
    # check would not yield it, but the seam stays safe regardless).
    host.kernel_modules["floppy"]["instances"] = 3
    await send_command(host, ModprobeCommand(modules=("floppy",)))
    assert host.kernel_modules["floppy"]["instances"] == 3
    await send_command(host, ModprobeCommand(modules=("floppy",), present=False))
    assert set(host.kernel_modules) == {"loop"}
    # An absent name is tolerated on unload.
    await send_command(host, ModprobeCommand(modules=("nosuch",), present=False))
    assert set(host.kernel_modules) == {"loop"}


def ensure_modules(host: Host) -> Generator[OperationRequest]:
    """The example deploy: load floppy, then ensure loop and brd are loaded."""
    yield op(server.modprobe, name="Load floppy module", module="floppy", sudo=True)
    yield op(
        server.modprobe,
        name="Load loop and brd modules",
        module=("loop", "brd"),
        sudo=True,
    )


def loop_only_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts whose only module is loop."""
    host = SimulatedHost.from_inventory(entry)
    host.kernel_modules = {"loop": {"size": "28672", "instances": 0, "state": "Live"}}
    return host


async def test_modprobe_runs_across_hosts_in_lockstep():
    plans, report, hosts = await run(
        INVENTORY, ensure_modules, host_factory=loop_only_factory
    )
    assert format_plan(plans).splitlines() == [
        "web1: Load floppy module       [changed: module floppy not loaded, will load]",
        "web1: Load loop and brd modules [changed: module brd not loaded, will load]",
        "web2: Load floppy module       [changed: module floppy not loaded, will load]",
        "web2: Load loop and brd modules [changed: module brd not loaded, will load]",
    ]
    assert report is not None
    # Lockstep: every host finishes the floppy step before either loads brd,
    # and the elevated shells land in the log -- loop is never re-loaded.
    assert [e.name for e in report.log] == [
        "Load floppy module",
        "Load floppy module",
        "Load loop and brd modules",
        "Load loop and brd modules",
    ]
    log = format_log(report, show_commands=True)
    assert "$ sudo modprobe -a floppy" in log
    assert "$ sudo modprobe -a brd" in log
    assert "modprobe -a loop" not in log  # the loaded module is never re-loaded
    for host in hosts:
        assert set(host.kernel_modules) == {"loop", "floppy", "brd"}


async def test_modprobe_second_prepare_plans_no_change():
    host = SimulatedHost(
        name="h", kernel_modules={"loop": {"size": "28672", "instances": 0, "state": "Live"}}
    )
    runtimes, plans = await run_prepare([host], ensure_modules)
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    assert [e.changed for e in report.log] == [True, True]
    assert set(host.kernel_modules) == {"loop", "floppy", "brd"}
    # The apply mutated the seam, so a fresh prepare sees every module and
    # plans no change -- the operation is idempotent across runs.
    runtimes, plans = await run_prepare([host], ensure_modules)
    assert [p.changed for p in plans["h"]] == [False, False]
    assert [p.reason for p in plans["h"]] == [
        "module floppy is loaded",
        "modules loop/brd are loaded",
    ]


async def test_modprobe_duplicate_requests_no_op_only_in_apply():
    def twice(host: Host) -> Generator[OperationRequest]:
        yield op(server.modprobe, name="Load floppy module", module="floppy", sudo=True)
        yield op(
            server.modprobe, name="Load floppy module again", module="floppy", sudo=True
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], twice)
    # The prepare cache persists across a host's requests and prepare never
    # sends, so both identical requests plan a change...
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    # ...while the per-step cache recreation makes the second a no-op.
    assert [e.changed for e in report.log] == [True, False]
    assert set(host.kernel_modules) == {"floppy"}


async def test_modprobe_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, ensure_modules, host_factory=loop_only_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert set(host.kernel_modules) == {"loop"}


async def test_modprobe_branching_on_live_state_raises_determinism_error():
    def live_branch(host: Host) -> Generator[OperationRequest]:
        yield op(server.modprobe, name="Load floppy module", module="floppy", sudo=True)
        # The illegal branch: consult live state the first load mutates.
        # Prepare sees floppy absent and plans one request; apply's second
        # pull sees it loaded and yields a second -- divergence.
        if "floppy" in host.kernel_modules:
            yield op(
                server.modprobe,
                name="Unload floppy module",
                module="floppy",
                present=False,
                sudo=True,
            )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], live_branch)
    assert [p.request.name for p in plans["h"]] == ["Load floppy module"]
    with pytest.raises(DeterminismError):
        await run_apply(runtimes, plans=plans)


# --- server.mount ------------------------------------------------------------


def test_mount_command_shell_rendering():
    assert MountCommand(path="/data").shell() == "mount /data"
    assert (
        MountCommand(path="/data", device="/dev/sdb1").shell()
        == "mount /dev/sdb1 /data"
    )
    assert (
        MountCommand(path="/data", device="/dev/sdc3", fs_type="xfs").shell()
        == "mount -t xfs /dev/sdc3 /data"
    )
    assert (
        MountCommand(path="/data", options=("rw", "noatime")).shell()
        == "mount -o rw,noatime /data"
    )
    assert MountCommand(path="/data", mounted=False).shell() == "umount /data"
    assert (
        MountCommand(path="/data", options=("rw", "noatime"), remount=True).shell()
        == "mount -o remount,rw,noatime /data"
    )
    assert (
        MountCommand(path="/data dir; rm -rf /", mounted=False).shell()
        == "umount '/data dir; rm -rf /'"
    )
    assert (
        MountCommand(path="/data dir; rm -rf /", options=("rw",), remount=True).shell()
        == "mount -o remount,rw '/data dir; rm -rf /'"
    )
    assert command_shell(MountCommand(path="/data"), sudo=True) == "sudo mount /data"


async def test_mount_absorbs_unknown_keyword_arguments():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host, op(server.mount, path="/data", _extra_global=True)
    )
    assert commands == [MountCommand(path="/data")]


async def test_mount_commands_mutate_the_simulated_host():
    host = SimulatedHost(name="h")
    await send_command(
        host,
        MountCommand(path="/data", device="/dev/sdb1", fs_type="ext4", options=("rw",)),
    )
    assert host.mounts["/data"] == {
        "device": "/dev/sdb1",
        "type": "ext4",
        "options": ["rw"],
    }
    # A remount merges the requested options into the entry, keeping order.
    await send_command(
        host, MountCommand(path="/data", options=("rw", "noatime"), remount=True)
    )
    assert host.mounts["/data"]["options"] == ["rw", "noatime"]
    await send_command(host, MountCommand(path="/data", mounted=False))
    assert "/data" not in host.mounts
    # An absent mount point is tolerated on unmount, and a remount of one
    # gains a minimal entry (the seam stays safe regardless).
    await send_command(host, MountCommand(path="/nosuch", mounted=False))
    await send_command(host, MountCommand(path="/nosuch", options=("rw",), remount=True))
    assert host.mounts["/nosuch"]["options"] == ["rw"]


def ensure_mounts(host: Host) -> Generator[OperationRequest]:
    """The example deploy: mount /data, then unmount the scratch filesystem."""
    yield op(
        server.mount,
        name="Mount data filesystem",
        path="/data",
        device="/dev/sdb1",
        fs_type="ext4",
        options=("rw",),
        sudo=True,
    )
    yield op(
        server.mount,
        name="Unmount scratch filesystem",
        path="/scratch",
        mounted=False,
        sudo=True,
    )


def scratch_only_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts whose only mount is /scratch."""
    host = SimulatedHost.from_inventory(entry)
    host.mounts = {
        "/scratch": {"device": "/dev/sdb2", "type": "ext4", "options": ["rw"]}
    }
    return host


async def test_mount_runs_across_hosts_in_lockstep():
    plans, report, hosts = await run(
        INVENTORY, ensure_mounts, host_factory=scratch_only_factory
    )
    assert format_plan(plans).splitlines() == [
        "web1: Mount data filesystem    [changed: filesystem /data is not mounted, will mount]",
        "web1: Unmount scratch filesystem [changed: filesystem /scratch is mounted, will unmount]",
        "web2: Mount data filesystem    [changed: filesystem /data is not mounted, will mount]",
        "web2: Unmount scratch filesystem [changed: filesystem /scratch is mounted, will unmount]",
    ]
    assert report is not None
    # Lockstep: every host finishes the mount step before either unmounts,
    # and the elevated shells land in the log.
    assert [e.name for e in report.log] == [
        "Mount data filesystem",
        "Mount data filesystem",
        "Unmount scratch filesystem",
        "Unmount scratch filesystem",
    ]
    log = format_log(report, show_commands=True)
    assert "$ sudo mount -t ext4 -o rw /dev/sdb1 /data" in log
    assert "$ sudo umount /scratch" in log
    for host in hosts:
        assert set(host.mounts) == {"/data"}
        assert host.mounts["/data"]["device"] == "/dev/sdb1"


async def test_mount_second_prepare_plans_no_change():
    host = SimulatedHost(
        name="h",
        mounts={"/scratch": {"device": "/dev/sdb2", "type": "ext4", "options": ["rw"]}},
    )
    runtimes, plans = await run_prepare([host], ensure_mounts)
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    assert [e.changed for e in report.log] == [True, True]
    assert set(host.mounts) == {"/data"}
    # The apply mutated the seam, so a fresh prepare sees /data mounted and
    # /scratch gone -- the operation is idempotent across runs.
    runtimes, plans = await run_prepare([host], ensure_mounts)
    assert [p.changed for p in plans["h"]] == [False, False]
    assert [p.reason for p in plans["h"]] == [
        "filesystem /data is mounted",
        "filesystem /scratch is not mounted",
    ]


async def test_mount_then_remount_sees_the_fresh_per_step_cache():
    def mount_then_tighten(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.mount,
            name="Mount data filesystem",
            path="/data",
            device="/dev/sdb1",
            fs_type="ext4",
            options=("rw",),
            sudo=True,
        )
        yield op(
            server.mount,
            name="Tighten data options",
            path="/data",
            options=("rw", "noatime"),
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], mount_then_tighten)
    # The prepare cache persists across a host's requests and prepare never
    # sends, so the second request also plans a fresh mount against the
    # pre-deployment state.
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert "$ sudo mount -t ext4 -o rw /dev/sdb1 /data" in log
    # Apply's per-step cache sees the first mount, so the second request
    # remounts with the missing option instead of mounting again.
    assert "$ sudo mount -o remount,rw,noatime /data" in log
    assert host.mounts["/data"]["options"] == ["rw", "noatime"]


async def test_mount_duplicate_requests_no_op_only_in_apply():
    def twice(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.mount, name="Mount data filesystem", path="/data", sudo=True
        )
        yield op(
            server.mount, name="Mount data filesystem again", path="/data", sudo=True
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], twice)
    # The prepare cache persists across a host's requests and prepare never
    # sends, so both identical requests plan a change...
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    # ...while the per-step cache recreation makes the second a no-op.
    assert [e.changed for e in report.log] == [True, False]
    assert set(host.mounts) == {"/data"}


async def test_mount_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, ensure_mounts, host_factory=scratch_only_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert set(host.mounts) == {"/scratch"}


async def test_mount_branching_on_live_state_raises_determinism_error():
    def live_branch(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.mount,
            name="Mount data filesystem",
            path="/data",
            device="/dev/sdb1",
            sudo=True,
        )
        # The illegal branch: consult live state the mount mutates. Prepare
        # sees /data absent and plans one request; apply's second pull sees
        # it mounted and yields a second -- divergence.
        if "/data" in host.mounts:
            yield op(
                server.mount,
                name="Unmount data filesystem",
                path="/data",
                mounted=False,
                sudo=True,
            )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], live_branch)
    assert [p.request.name for p in plans["h"]] == ["Mount data filesystem"]
    with pytest.raises(DeterminismError):
        await run_apply(runtimes, plans=plans)


# --- timezone operation -------------------------------------------------------


def test_set_timezone_command_shell_rendering():
    assert (
        SetTimezoneCommand(timezone="Europe/Amsterdam").shell()
        == "timedatectl set-timezone Europe/Amsterdam"
    )
    # The baseline's QuoteString: a name carrying shell metacharacters is quoted
    # (the argument of the baseline's own set_quotes_injection.json fixture).
    assert (
        SetTimezoneCommand(timezone="x; reboot").shell()
        == "timedatectl set-timezone 'x; reboot'"
    )
    assert command_shell(SetTimezoneCommand(timezone="UTC"), sudo=True) == (
        "sudo timedatectl set-timezone UTC"
    )
    assert command_shell(SetTimezoneCommand(timezone="UTC"), su=True) == (
        "su -c 'timedatectl set-timezone UTC'"
    )


async def test_timezone_absorbs_unknown_keyword_arguments():
    host = SimulatedHost(
        name="h",
        os_timezone="UTC",
        command_paths={"timedatectl": "/usr/bin/timedatectl"},
    )
    _ctx, commands = await materialize(
        host, op(server.timezone, timezone="Europe/Amsterdam", _extra_global=True)
    )
    assert commands == [SetTimezoneCommand(timezone="Europe/Amsterdam")]


async def test_timezone_command_mutates_the_simulated_host():
    host = SimulatedHost(name="h")
    await send_command(host, SetTimezoneCommand(timezone="UTC"))
    assert host.os_timezone == "UTC"
    await send_command(host, SetTimezoneCommand(timezone="Europe/Amsterdam"))
    assert host.os_timezone == "Europe/Amsterdam"


def set_timezones(host: Host) -> Generator[OperationRequest]:
    """The example deploy: every host keeps Europe/Amsterdam."""
    yield op(
        server.timezone,
        name="Set timezone",
        timezone="Europe/Amsterdam",
        sudo=True,
    )


def utc_timezone_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts on UTC with timedatectl."""
    host = SimulatedHost.from_inventory(entry)
    host.os_timezone = "UTC"
    host.command_paths = {"timedatectl": "/usr/bin/timedatectl"}
    return host


async def test_timezone_runs_across_hosts_in_lockstep():
    plans, report, hosts = await run(
        INVENTORY, set_timezones, host_factory=utc_timezone_factory
    )
    assert format_plan(plans).splitlines() == [
        (
            "web1: Set timezone             [changed: timezone is 'UTC', "
            "will set 'Europe/Amsterdam']"
        ),
        (
            "web2: Set timezone             [changed: timezone is 'UTC', "
            "will set 'Europe/Amsterdam']"
        ),
    ]
    assert report is not None
    assert [e.name for e in report.log] == ["Set timezone", "Set timezone"]
    log = format_log(report, show_commands=True)
    # The elevated shell lands in the log, one per host.
    assert "$ sudo timedatectl set-timezone Europe/Amsterdam" in log
    for host in hosts:
        assert host.os_timezone == "Europe/Amsterdam"


async def test_timezone_without_timedatectl_aborts_the_prepare():
    # The Which probe raises while materializing, which in a deploy run is
    # the prepare phase -- before anything is sent (fail-fast, no fallback).
    host = SimulatedHost(name="h", os_timezone="UTC")
    with pytest.raises(OperationError, match="not found on h"):
        await run_prepare([host], set_timezones)
    assert host.os_timezone == "UTC"


async def test_timezone_second_prepare_plans_no_change():
    host = utc_timezone_factory({"host": "h", "family": "Ubuntu", "connection": {}})
    runtimes, plans = await run_prepare([host], set_timezones)
    assert [p.changed for p in plans["h"]] == [True]
    report = await run_apply(runtimes, plans=plans)
    assert [e.changed for e in report.log] == [True]
    assert host.os_timezone == "Europe/Amsterdam"
    # The apply mutated the seam, so a fresh prepare sees the new zone and
    # plans no change -- the operation is idempotent across runs.
    runtimes, plans = await run_prepare([host], set_timezones)
    assert [p.changed for p in plans["h"]] == [False]
    assert [p.reason for p in plans["h"]] == ["timezone is set"]


async def test_timezone_duplicate_requests_no_op_only_in_apply():
    def twice(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.timezone, name="Set timezone", timezone="Europe/Amsterdam",
            sudo=True,
        )
        yield op(
            server.timezone, name="Set timezone again", timezone="Europe/Amsterdam",
            sudo=True,
        )

    host = SimulatedHost(
        name="h",
        os_timezone="UTC",
        command_paths={"timedatectl": "/usr/bin/timedatectl"},
    )
    runtimes, plans = await run_prepare([host], twice)
    # The prepare cache persists across a host's requests and prepare never
    # sends, so both identical requests plan a change...
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    # ...while the per-step cache recreation makes the second a no-op.
    assert [e.changed for e in report.log] == [True, False]
    assert host.os_timezone == "Europe/Amsterdam"


async def test_timezone_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, set_timezones, host_factory=utc_timezone_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert host.os_timezone == "UTC"


# --- WaitCommand / WaitForFactCommand ----------------------------------------


class FlippingHost(Host):
    """A host whose simulated unit becomes active after ``flip_after`` reads.

    Drives the real poll loop without a real transport: ``SystemdServiceState``
    reads the ``services`` seam, and each read is counted so the test can
    assert how many polls the loop made.
    """

    def __init__(self, flip_after: int):
        super().__init__(name="flipping")
        self.flip_after = flip_after
        self.reads = 0

    @property
    def services(self) -> dict[str, str]:
        self.reads += 1
        state = "active" if self.reads >= self.flip_after else "activating"
        return {"httpd.service": state}


def wait_cmd(timeout: float = 0.0, interval: float = 0.0) -> WaitForFactCommand:
    return WaitForFactCommand(
        fact_cls=SystemdServiceState,
        args=("httpd.service",),
        predicate=is_active,
        timeout=timeout,
        interval=interval,
    )


async def test_wait_command_base_is_abstract():
    with pytest.raises(NotImplementedError, match="wait()"):
        await WaitCommand().wait(Host(name="h"))


def test_wait_for_fact_command_renders_without_shell():
    cmd = wait_cmd(timeout=60.0, interval=2.0)
    assert not hasattr(cmd, "shell")
    assert (
        command_shell(cmd)
        == "wait for SystemdServiceState('httpd.service') <is_active> every 2.0s up to 60.0s"
    )


def test_wait_for_fact_command_is_hashable_and_value_equal():
    assert wait_cmd() == wait_cmd()
    assert hash(wait_cmd()) == hash(wait_cmd())


async def test_wait_returns_on_the_first_poll_when_already_met():
    host = FlippingHost(flip_after=1)
    assert await wait_cmd().wait(host) == "condition met after 1 poll(s)"
    assert host.reads == 1


async def test_wait_polls_until_the_condition_is_met():
    # A generous deadline with a zero interval: the loop yields to the event
    # loop between polls but never actually sleeps.
    host = FlippingHost(flip_after=3)
    assert await wait_cmd(timeout=60.0).wait(host) == "condition met after 3 poll(s)"
    assert host.reads == 3


async def test_wait_times_out_with_the_last_value():
    # A zero timeout still polls once (an already-met condition would pass),
    # then the deadline has passed and the loop raises instead of sleeping.
    host = FlippingHost(flip_after=99)
    with pytest.raises(WaitTimeoutError, match=r"not met within 0.0s.*'activating'"):
        await wait_cmd().wait(host)
    assert host.reads == 1


async def test_wait_bypasses_the_fact_cache():
    # Reading through a FactCache would pin the first value; the poll loop
    # must observe the flip even though a cache holding 'activating' exists.
    host = FlippingHost(flip_after=2)
    cache = FactCache(host, phase="apply")
    assert await cache.get(SystemdServiceState, "httpd.service") == "activating"
    await wait_cmd(timeout=60.0).wait(host)
    assert await cache.get(SystemdServiceState, "httpd.service") == "activating"


@dataclass(frozen=True)
class RecordingWait(WaitCommand):
    """A WaitCommand recording the host ``send_command`` hands it."""

    calls: list = None  # type: ignore[assignment]

    async def wait(self, host: Host) -> str:
        self.calls.append(host)
        return "recorded"


async def test_send_command_dispatches_wait_commands_on_the_real_path():
    # A plain Host has no execute_command seam, so send_command takes the
    # real-transport branch; a WaitCommand must reach ``wait`` and never a
    # shell, even when the request is flagged sudo/su.
    host = Host(name="real")
    calls: list = []
    await send_command(host, RecordingWait(calls=calls), sudo=True, su=True)
    assert calls == [host]


async def test_simulated_host_evaluates_a_wait_once():
    met = SimulatedHost(name="h", services={"httpd.service": "active"})
    await send_command(met, wait_cmd(timeout=60.0))

    unmet = SimulatedHost(name="h", services={"httpd.service": "inactive"})
    with pytest.raises(WaitTimeoutError, match="'inactive'"):
        await send_command(unmet, wait_cmd(timeout=60.0))


async def test_simulated_host_rejects_a_wait_on_an_unmodelled_fact():
    host = SimulatedHost(name="h")
    with pytest.raises(TypeError, match="unsupported simulated wait fact"):
        await send_command(
            host, WaitForFactCommand(fact_cls=SystemdServiceEnabled, args=("x",))
        )


# --- server.wait_service end to end ------------------------------------------


def start_and_wait(host: Host) -> Generator[OperationRequest]:
    """The example deploy: start httpd (elevated), then wait for it."""
    yield op(
        server.service,
        name="Start httpd",
        service="httpd",
        running=True,
        enabled=True,
        sudo=True,
    )
    yield op(
        server.wait_service,
        name="Wait for httpd to become active",
        service="httpd",
        timeout=60.0,
        interval=2.0,
    )


def stopped_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts whose httpd is stopped."""
    host = SimulatedHost.from_inventory(entry)
    host.services = {"httpd.service": "inactive"}  # fresh dict per host
    return host


async def test_wait_service_runs_after_start_across_hosts():
    plans, report, hosts = await run(
        INVENTORY, start_and_wait, host_factory=stopped_factory
    )
    # The plan always shows the wait as a change, on every host.
    assert format_plan(plans).splitlines() == [
        "web1: Start httpd              [changed: httpd.service not running (inactive), will start; httpd.service not enabled, will enable]",
        "web1: Wait for httpd to become active [changed: wait for httpd.service to be active]",
        "web2: Start httpd              [changed: httpd.service not running (inactive), will start; httpd.service not enabled, will enable]",
        "web2: Wait for httpd to become active [changed: wait for httpd.service to be active]",
    ]
    # The apply phase started the unit on both hosts, then the wait passed.
    assert report is not None
    for host in hosts:
        assert host.services == {"httpd.service": "active"}
    log = format_log(report, show_commands=True)
    assert "$ sudo systemctl start httpd.service" in log
    assert (
        "$ wait for SystemdServiceState('httpd.service') <is_active> "
        "every 2.0s up to 60.0s"
    ) in log
    assert [e.name for e in report.log] == [
        "Start httpd",
        "Start httpd",
        "Wait for httpd to become active",
        "Wait for httpd to become active",
    ]


async def test_wait_service_is_deterministic_across_phases():
    # The wait is planned unconditionally, so even when the unit is already
    # active (and the service op is a no-op) the apply-phase request sequence
    # matches the plan and the determinism guard stays quiet.
    host = SimulatedHost(
        name="h",
        services={"httpd.service": "active"},
        enabled_services={"httpd.service"},
    )
    runtimes, plans = await run_prepare([host], start_and_wait)
    assert [p.changed for p in plans["h"]] == [False, True]
    report = await run_apply(runtimes, plans=plans)
    assert [e.changed for e in report.log] == [False, True]


async def test_wait_service_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, start_and_wait, host_factory=stopped_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert host.services == {"httpd.service": "inactive"}


async def test_wait_service_times_out_and_aborts_the_run():
    def wait_only(host: Host) -> Generator[OperationRequest]:
        yield op(server.wait_service, name="Wait", service="httpd", timeout=1.0)

    with pytest.raises(WaitTimeoutError, match=r"host web1: .*'inactive'"):
        await run(INVENTORY, wait_only, host_factory=stopped_factory)


# --- server.wait_service inactive direction (issue #118) ----------------------


def test_is_inactive_predicate():
    # The stop direction is only satisfied by a unit that is down: an unknown
    # unit (``None`` from the seam, ``inactive`` on a real systemd host) and an
    # explicitly inactive one, but never a unit mid-transition or a failed one.
    assert is_inactive("inactive")
    assert is_inactive(None)
    assert not is_inactive("active")
    assert not is_inactive("activating")
    assert not is_inactive("deactivating")
    assert not is_inactive("failed")


def inactive_wait_cmd(timeout: float = 0.0, interval: float = 0.0) -> WaitForFactCommand:
    """The descriptor ``wait_service(state="inactive")`` must build."""
    return WaitForFactCommand(
        fact_cls=SystemdServiceState,
        args=("httpd.service",),
        predicate=is_inactive,
        timeout=timeout,
        interval=interval,
    )


def test_wait_service_inactive_renders_the_other_predicate():
    cmd = inactive_wait_cmd(timeout=120.0, interval=2.0)
    assert (
        command_shell(cmd)
        == "wait for SystemdServiceState('httpd.service') <is_inactive> "
        "every 2.0s up to 120.0s"
    )


def stop_and_wait(host: Host) -> Generator[OperationRequest]:
    """The undo-shape deploy: enqueue the stop, then bound the wait for it."""
    yield op(
        server.service,
        name="Stop httpd",
        service="httpd",
        running=False,
        enabled=False,
        no_block=True,
        sudo=True,
    )
    yield op(
        server.wait_service,
        name="Wait for httpd to stop",
        service="httpd",
        state="inactive",
        timeout=60.0,
        interval=2.0,
    )


def running_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts whose httpd runs and is enabled."""
    host = SimulatedHost.from_inventory(entry)
    host.services = {"httpd.service": "active"}  # fresh dict per host
    host.enabled_services = {"httpd.service"}
    return host


async def test_wait_service_inactive_runs_after_a_nonblocking_stop():
    plans, report, hosts = await run(
        INVENTORY, stop_and_wait, host_factory=running_factory
    )
    # The wait is a change on every host, like every wait.
    assert format_plan(plans).splitlines() == [
        "web1: Stop httpd               [changed: httpd.service running, will stop; httpd.service enabled, will disable]",
        "web1: Wait for httpd to stop   [changed: wait for httpd.service to be inactive]",
        "web2: Stop httpd               [changed: httpd.service running, will stop; httpd.service enabled, will disable]",
        "web2: Wait for httpd to stop   [changed: wait for httpd.service to be inactive]",
    ]
    assert report is not None
    # The simulated stop drove the unit down before the wait ran its one poll.
    for host in hosts:
        assert host.services == {"httpd.service": "inactive"}
    log = format_log(report, show_commands=True)
    assert "$ sudo systemctl --no-block stop httpd.service" in log
    assert "$ sudo systemctl --no-block disable httpd.service" in log
    assert (
        "$ wait for SystemdServiceState('httpd.service') <is_inactive> "
        "every 2.0s up to 60.0s"
    ) in log


async def test_wait_service_inactive_times_out_on_a_running_unit():
    # A unit that never goes down bounds the undo the way no_block bounds the
    # systemctl call itself: the wait raises at its deadline instead of
    # waiting forever on the job (issue #118).
    def wait_inactive(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.wait_service,
            name="Wait",
            service="httpd",
            state="inactive",
            timeout=1.0,
        )

    with pytest.raises(WaitTimeoutError, match=r"host web1: .*'active'"):
        await run(INVENTORY, wait_inactive, host_factory=running_factory)


# --- server.wait_service down direction (issue #135) --------------------------


def test_is_down_predicate():
    # The relaxed stop direction: both terminal non-running states satisfy it
    # -- a stop systemd books as a failure is still a stop (logstash's SIGTERM
    # exit 143 lands in ``failed`` because the packaged unit declares no
    # ``SuccessExitStatus``) -- but a unit mid-transition never does.
    assert is_down("inactive")
    assert is_down("failed")
    assert is_down(None)
    assert not is_down("active")
    assert not is_down("activating")
    assert not is_down("deactivating")


def down_wait_cmd(timeout: float = 0.0, interval: float = 0.0) -> WaitForFactCommand:
    """The descriptor ``wait_service(state="down")`` must build."""
    return WaitForFactCommand(
        fact_cls=SystemdServiceState,
        args=("httpd.service",),
        predicate=is_down,
        timeout=timeout,
        interval=interval,
    )


def test_wait_service_down_renders_the_relaxed_predicate():
    cmd = down_wait_cmd(timeout=120.0, interval=2.0)
    assert (
        command_shell(cmd)
        == "wait for SystemdServiceState('httpd.service') <is_down> "
        "every 2.0s up to 120.0s"
    )


def failed_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts whose httpd stopped as failed."""
    host = SimulatedHost.from_inventory(entry)
    host.services = {"httpd.service": "failed"}  # fresh dict per host
    return host


async def test_wait_service_down_passes_on_a_failed_unit():
    # The logstash shape: a stop that books the unit ``failed`` (its SIGTERM
    # exit 143 is not a declared success) is down, so the wait passes on its
    # first poll instead of polling a terminal state until the timeout.
    def wait_only(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.wait_service,
            name="Wait for httpd to stop",
            service="httpd",
            state="down",
            timeout=60.0,
            interval=2.0,
        )

    _plans, report, hosts = await run(INVENTORY, wait_only, host_factory=failed_factory)
    assert report is not None
    for host in hosts:
        assert host.services == {"httpd.service": "failed"}
    assert [e.name for e in report.log] == ["Wait for httpd to stop"] * 2


async def test_wait_service_inactive_still_rejects_a_failed_unit():
    # The strict direction keeps its contract: a unit booked ``failed`` is not
    # ``inactive``, so only ``state="down"`` accepts the logstash stop shape.
    def wait_only(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.wait_service,
            name="Wait",
            service="httpd",
            state="inactive",
            timeout=1.0,
            interval=0.1,
        )

    with pytest.raises(WaitTimeoutError, match=r"last value: 'failed'"):
        await run(INVENTORY, wait_only, host_factory=failed_factory)


# --- server.wait (port) -------------------------------------------------------

# The seam record every port-wait test seeds: an owned listener on :8080.
_LISTENING_8080 = PortInfo(listening=True, process="nginx", pid=4242)


class FlippingPortHost(Host):
    """A host whose simulated port opens after ``flip_after`` reads.

    Drives the real poll loop over the ``Port`` fact without a transport:
    ``Port`` reads the ``listening_ports`` seam, and each read is counted so
    the test can assert how many polls the loop made.
    """

    def __init__(self, flip_after: int):
        super().__init__(name="flipping-port")
        self.flip_after = flip_after
        self.reads = 0

    @property
    def listening_ports(self) -> dict[tuple[str, int], PortInfo]:
        self.reads += 1
        if self.reads < self.flip_after:
            return {}
        return {("tcp", 8080): _LISTENING_8080}


def port_wait_cmd(
    port: int = 8080,
    protocol: str = "tcp",
    timeout: float = 0.0,
    interval: float = 0.0,
) -> WaitForFactCommand:
    return WaitForFactCommand(
        fact_cls=Port,
        args=(port, protocol),
        predicate=is_listening,
        timeout=timeout,
        interval=interval,
    )


def test_port_wait_descriptor_renders_without_shell():
    cmd = port_wait_cmd(protocol="udp", timeout=30.0, interval=0.5)
    assert not hasattr(cmd, "shell")
    assert (
        command_shell(cmd)
        == "wait for Port(8080, 'udp') <is_listening> every 0.5s up to 30.0s"
    )


def test_port_wait_descriptor_is_hashable_and_value_equal():
    assert port_wait_cmd() == port_wait_cmd()
    assert hash(port_wait_cmd()) == hash(port_wait_cmd())


async def test_port_wait_polls_until_the_port_opens():
    # A generous deadline with a zero interval: the loop yields to the event
    # loop between polls but never actually sleeps.
    host = FlippingPortHost(flip_after=3)
    assert await port_wait_cmd(timeout=60.0).wait(host) == "condition met after 3 poll(s)"
    assert host.reads == 3


async def test_port_wait_times_out_with_the_last_record():
    # The deadline is checked after the first poll, so the message carries the
    # record that failed -- listening False, owner and all.
    host = FlippingPortHost(flip_after=99)
    with pytest.raises(WaitTimeoutError, match=r"not met within 0.0s.*'listening': False"):
        await port_wait_cmd().wait(host)
    assert host.reads == 1


async def test_simulated_host_evaluates_a_port_wait_once():
    met = SimulatedHost(name="h", listening_ports={("tcp", 8080): _LISTENING_8080})
    await send_command(met, port_wait_cmd(timeout=60.0))

    unmet = SimulatedHost(name="h")
    with pytest.raises(WaitTimeoutError, match="'listening': False"):
        await send_command(unmet, port_wait_cmd(timeout=60.0))


async def test_wait_defaults_to_tcp_and_a_one_second_interval():
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="test"))
    request = op(server.wait, port=8080)
    (cmd,) = [cmd async for cmd in request.func(ctx, **request.kwargs)]
    assert cmd.args == (8080, "tcp")
    assert cmd.predicate is is_listening
    assert cmd.timeout == 300.0
    assert cmd.interval == 1.0


async def test_wait_absorbs_unknown_keyword_arguments():
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="test"))
    request = op(server.wait, port=8080, ignore_errors=True)
    commands = [cmd async for cmd in request.func(ctx, **request.kwargs)]
    assert commands == [port_wait_cmd(timeout=300.0, interval=1.0)]


def wait_for_port(host: Host) -> Generator[OperationRequest]:
    """The example deploy: wait for the service port to start listening."""
    yield op(server.wait, name="Wait for :8080", port=8080, timeout=5.0, interval=1.0)


def listening_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts whose :8080 is listening."""
    host = SimulatedHost.from_inventory(entry)
    host.listening_ports = {("tcp", 8080): _LISTENING_8080}  # fresh dict per host
    return host


def closed_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts with nothing listening."""
    host = SimulatedHost.from_inventory(entry)
    host.listening_ports = {}  # fresh dict per host
    return host


async def test_wait_runs_across_hosts_in_lockstep():
    plans, report, _hosts = await run(
        INVENTORY, wait_for_port, host_factory=listening_factory
    )
    # The wait is always a change, on every host, and it passed on both.
    assert [p.changed for p in plans["web1"]] == [True]
    assert [p.changed for p in plans["web2"]] == [True]
    assert report is not None
    assert [e.name for e in report.log] == ["Wait for :8080", "Wait for :8080"]
    assert (
        "$ wait for Port(8080, 'tcp') <is_listening> every 1.0s up to 5.0s"
        in format_log(report, show_commands=True)
    )


async def test_wait_is_deterministic_across_phases():
    # The wait is planned unconditionally, so even with the port already
    # listening the apply-phase request sequence matches the plan and the
    # determinism guard stays quiet.
    host = SimulatedHost(name="h", listening_ports={("tcp", 8080): _LISTENING_8080})
    runtimes, plans = await run_prepare([host], wait_for_port)
    assert [p.changed for p in plans["h"]] == [True]
    report = await run_apply(runtimes, plans=plans)
    assert [e.changed for e in report.log] == [True]


async def test_wait_never_converges():
    # Unlike a state operation, a wait plans as a change every time: the port
    # is discovered at apply time, so a second prepare is no less a change.
    hosts = [SimulatedHost(name="h", listening_ports={("tcp", 8080): _LISTENING_8080})]
    for _ in range(2):
        _runtimes, plans = await run_prepare(hosts, wait_for_port)
        assert [p.changed for p in plans["h"]] == [True]


async def test_wait_dry_run_sends_nothing():
    # These hosts' port is closed, so a clean dry run proves the plan never
    # evaluates the predicate -- a real run below aborts on it.
    _plans, report, hosts = await run(
        INVENTORY, wait_for_port, host_factory=closed_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert host.listening_ports == {}


async def test_wait_times_out_and_aborts_the_run():
    with pytest.raises(WaitTimeoutError, match=r"host web1: .*'listening': False"):
        await run(INVENTORY, wait_for_port, host_factory=closed_factory)


# --- server.user_authorized_keys --------------------------------------------

# The baseline's own operation fixtures (tests/operations/server.user_authorized_
# keys/) use these two keys; reused verbatim here for parity.
UA_KEY_A = "ssh-ed25519 AAAAkey1 alice"
UA_KEY_B = "ssh-rsa AAAAkey2 bob"
UA_USER = "someuser"
UA_HOME = "/home/someuser"
UA_SSH_DIR = "/home/someuser/.ssh"
UA_KEYS_FILE = "/home/someuser/.ssh/authorized_keys"
# The dest-derived spool and the install inner script -- the text inside the
# ``sh -c '...'`` wrapper the install descriptor emits.
UA_SPOOL = _keys_spool_path(UA_KEYS_FILE)
UA_SPOOL_DIR = UA_SPOOL.rsplit("/", 1)[0]
UA_INSTALL_INNER = (
    f"mkdir -p {UA_SSH_DIR} && cp {UA_SPOOL} {UA_KEYS_FILE} && "
    f"chmod 600 {UA_KEYS_FILE} && rm -rf {UA_SPOOL_DIR}"
)


def test_keys_chmod_touch_shell_rendering():
    # Fixed-mode chmod and the plain touch mirror the baseline's own chmod/touch
    # helper shape: unquoted mode digit string, shell-quoted path.
    assert _KeysChmodCommand(path=UA_SSH_DIR, mode=700).shell() == f"chmod 700 {UA_SSH_DIR}"
    assert _KeysChmodCommand(path="/home/evil $(id)", mode=600).shell() == (
        "chmod 600 '/home/evil $(id)'"
    )
    assert _KeysTouchCommand(path=UA_KEYS_FILE).shell() == f"touch {UA_KEYS_FILE}"
    # Elevation prepends sudo to the whole shell (unprivileged touch/chmod
    # would otherwise fail on another user's ~/.ssh).
    assert command_shell(_KeysChmodCommand(path=UA_SSH_DIR, mode=700), sudo=True) == (
        f"sudo chmod 700 {UA_SSH_DIR}"
    )
    assert command_shell(_KeysTouchCommand(path=UA_KEYS_FILE), sudo=True) == (
        f"sudo touch {UA_KEYS_FILE}"
    )


def test_authorized_keys_upload_command_rendering():
    upload = AuthorizedKeysUploadCommand(content=f"{UA_KEY_A}\n", dest=UA_SPOOL)
    # The transfer is a non-shell descriptor: its loggable form is __str__,
    # and command_shell never prefixes it with sudo/su -- transfers ride the
    # login user's scp channel regardless of the request's elevation.
    assert str(upload) == f"scp <authorized keys> -> {UA_SPOOL}"
    assert command_shell(upload, sudo=True) == f"scp <authorized keys> -> {UA_SPOOL}"
    assert command_shell(upload, su=True) == f"scp <authorized keys> -> {UA_SPOOL}"
    # The content field is a plain str: hashable and value-equal across the
    # prepare/apply phases (the determinism guard compares descriptors).
    assert hash(upload) == hash(
        AuthorizedKeysUploadCommand(content=f"{UA_KEY_A}\n", dest=UA_SPOOL)
    )


def test_authorized_keys_install_command_shell_rendering():
    # No owner on the descriptor -> no owner step, the historical rendering
    # byte for byte (every seam-level and descriptor-level construction here
    # relies on it).
    install = AuthorizedKeysInstallCommand(spool=UA_SPOOL, dest=UA_KEYS_FILE)
    assert install.shell() == f"sh -c {shlex.quote(UA_INSTALL_INNER)}"
    # Sudo elevates the whole sh -c, so every step of the && chain -- cp,
    # chown, chmod and the spool cleanup -- runs as the elevated shell.
    assert command_shell(install, sudo=True) == f"sudo {install.shell()}"
    assert command_shell(install, su=True) == f"su -c {shlex.quote(install.shell())}"
    # Quoting proof: a space in the DIRECTORY (shlex.quote leaves space-free
    # paths bare). Recover the inner script with shlex.split, never a raw
    # substring of the quoted text.
    path = "/home/some user/.s sh/authorized_keys"
    spool = _keys_spool_path(path)
    spool_dir = spool.rsplit("/", 1)[0]
    inner = shlex.split(
        AuthorizedKeysInstallCommand(spool=spool, dest=path).shell()
    )[2]
    assert inner.startswith("mkdir -p '/home/some user/.s sh' && ")
    assert inner.endswith(f"&& rm -rf {spool_dir}")


def test_authorized_keys_install_command_chowns_after_the_cp():
    # The BusyBox ``cp`` fix. Alpine's ``/bin/cp`` (measured on BusyBox
    # v1.37.0) replaces the destination inode instead of truncating it, so
    # the ``_HomeChownCommand`` the state block rendered earlier in the same
    # request does not survive the copy and the key file lands on whoever ran
    # the chain -- root, under sudo/doas. GNU coreutils ``cp`` (9.4) truncates
    # in place and preserves the owner, which is why the drift never showed
    # on the Debian/Ubuntu demo hosts. The install therefore re-applies the
    # owner itself, *after* the ``cp`` (the ``files.InstallCommand`` shape)
    # and before the ``chmod``, which a chown would strip of setuid/setgid
    # bits.
    inner = shlex.split(
        AuthorizedKeysInstallCommand(
            spool=UA_SPOOL, dest=UA_KEYS_FILE, user=UA_USER, group="sshusers"
        ).shell()
    )[2]
    assert inner == (
        f"mkdir -p {UA_SSH_DIR} && cp {UA_SPOOL} {UA_KEYS_FILE} && "
        f"chown {UA_USER}:sshusers {UA_KEYS_FILE} && "
        f"chmod 600 {UA_KEYS_FILE} && rm -rf {UA_SPOOL_DIR}"
    )
    # The InstallCommand/ChownCommand three-way: a user alone renders chown, a
    # group alone switches to chgrp.
    user_only = shlex.split(
        AuthorizedKeysInstallCommand(spool=UA_SPOOL, dest=UA_KEYS_FILE, user=UA_USER).shell()
    )[2]
    assert f"chown {UA_USER} {UA_KEYS_FILE}" in user_only
    group_only = shlex.split(
        AuthorizedKeysInstallCommand(
            spool=UA_SPOOL, dest=UA_KEYS_FILE, group="sshusers"
        ).shell()
    )[2]
    assert f"chgrp sshusers {UA_KEYS_FILE}" in group_only
    # Ordering proof, not just membership: the owner step sits between the cp
    # and the chmod, so it can neither be undone by the copy nor strip the
    # mode.
    assert user_only.index(f"cp {UA_SPOOL}") < user_only.index("chown ")
    assert user_only.index("chown ") < user_only.index("chmod 600")


def test_authorized_keys_install_command_quotes_the_owner_spec():
    # The ``user:group`` pair is quoted as one word, so a name with a space
    # (or a shell metacharacter) can never split into two chown arguments.
    inner = shlex.split(
        AuthorizedKeysInstallCommand(
            spool=UA_SPOOL, dest=UA_KEYS_FILE, user="some user", group="a group"
        ).shell()
    )[2]
    assert f"chown 'some user:a group' {UA_KEYS_FILE}" in inner


def test_keys_spool_path_is_dest_derived_and_deterministic():
    # Same dest -> same spool in both phases; different dest -> different
    # spool, so two requests never clobber one another's upload.
    assert _keys_spool_path(UA_KEYS_FILE) == UA_SPOOL
    assert _keys_spool_path(UA_KEYS_FILE) == _keys_spool_path(UA_KEYS_FILE)
    assert _keys_spool_path("/etc/ssh/keys/alice") != UA_SPOOL
    digest = hashlib.sha1(UA_KEYS_FILE.encode()).hexdigest()[:16]
    assert UA_SPOOL == f"/tmp/reemote-server-user-authorized-keys-{digest}/authorized_keys"


async def test_authorized_keys_file_reads_the_simulated_seam():
    host = SimulatedHost(
        name="h",
        remote_files={
            UA_KEYS_FILE: f"# comment\n{UA_KEY_A}\n".encode(),
            "/etc/ssh/keys/empty": b"",
        },
    )
    # Raw text, comments intact -- never the parsed key list.
    assert (
        await AuthorizedKeysFile.process(host, UA_KEYS_FILE)
        == f"# comment\n{UA_KEY_A}\n"
    )
    # Absent path -> None; present but empty -> "" (never collapsed).
    assert await AuthorizedKeysFile.process(host, "/etc/ssh/keys/empty") == ""
    assert await AuthorizedKeysFile.process(host, "/no/such/file") is None


async def test_authorized_keys_file_parses_the_marker_over_real_transport():
    host = CannedShellHost(f"#reemote-authorizedkeysfile\n{UA_KEY_A}\n")
    assert await AuthorizedKeysFile.process(host, UA_KEYS_FILE) == f"{UA_KEY_A}\n"
    assert host.shells == [AuthorizedKeysFile.command(UA_KEYS_FILE)]
    # Marker only: an existing empty file reads "", not None.
    assert (
        await AuthorizedKeysFile.process(
            CannedShellHost("#reemote-authorizedkeysfile\n"), UA_KEYS_FILE
        )
        == ""
    )
    # No marker (the test -e guard failed): a missing file reads None.
    assert (
        await AuthorizedKeysFile.process(CannedShellHost(""), UA_KEYS_FILE) is None
    )


async def test_authorized_keys_file_reprobes_elevated_when_hidden():
    # The issue #71 shape for the raw-content read: a file that exists behind a
    # directory the login user may not search answers "no such file", and only the
    # gate's marker says the guard was never allowed to answer. One elevated retry
    # of the same shell gets the real content.
    command = AuthorizedKeysFile.command(UA_KEYS_FILE)
    host = TieredShellHost(
        unprivileged=f"{HIDDEN}\n",
        privileged=f"{AuthorizedKeysFile.MARKER}\n{UA_KEY_A}\n",
    )
    assert await AuthorizedKeysFile.process(host, UA_KEYS_FILE) == f"{UA_KEY_A}\n"
    assert host.shells == [command]
    assert host.privileged_calls == [(command, True)]


async def test_authorized_keys_file_absent_never_elevates():
    # No marker and no gate line is genuine absence, which must not cost a sudo on
    # a host whose login has none -- the ordinary first run of every operation that
    # reads this fact.
    host = TieredShellHost(
        unprivileged="", privileged=f"{AuthorizedKeysFile.MARKER}\n{UA_KEY_A}\n"
    )
    assert await AuthorizedKeysFile.process(host, UA_KEYS_FILE) is None
    assert host.privileged_calls == []


async def test_authorized_keys_file_hidden_when_elevated_reads_absent():
    # Elevated, the marker means the run-as user was refused the same lookup: the
    # fact's contract is content or None, so an unseen file reports as an absent
    # one and the operation's own write fails loudly at apply rather than the fact
    # guessing at text nobody was allowed to read.
    host = TieredShellHost(unprivileged=f"{HIDDEN}\n", privileged=f"{HIDDEN}\n")
    assert await AuthorizedKeysFile.process(host, UA_KEYS_FILE) is None
    assert len(host.privileged_calls) == 1


async def test_authorized_keys_file_seam_reports_content_behind_a_denied_home():
    # Offline: the seeded home mode shuts the login out, so the unprivileged seam
    # refuses the path exactly as the real guard would, and the elevated tier falls
    # through to the seeded content instead of reporting an absent file.
    host = UntraversableHomeHost(
        name="h",
        hidden_paths=(UA_HOME,),
        remote_files={UA_KEYS_FILE: f"{UA_KEY_A}\n".encode()},
    )
    assert await AuthorizedKeysFile.process(host, UA_KEYS_FILE) == f"{UA_KEY_A}\n"


# --- _KeysPathStat: the ``user_authorized_keys`` path probe -------------------


def test_keys_path_stat_command_places_the_gate_behind_the_guard():
    # The gate runs only when the type guard failed *and* the path is not so much
    # as nameable: a wrong-typed path is an answer the guard already gave, and a
    # bare ``test`` cannot report the refusal a directory above the path caused.
    assert shlex.split(_KeysPathStat.command(UA_SSH_DIR, True))[2] == (
        f'if test -d {UA_SSH_DIR}; then stat -c "user=%U group=%G mode=%a" '
        f"{UA_SSH_DIR}; elif ! test -e {UA_SSH_DIR}; then "
        f"{hidden_gate(UA_HOME, '/home', '/')}; fi"
    )
    # ``directory=False`` is the file twin, guarding with ``-f``.
    assert shlex.split(_KeysPathStat.command(UA_KEYS_FILE, False))[2].startswith(
        f"if test -f {UA_KEYS_FILE}; then "
    )


async def test_keys_path_stat_reprobes_elevated_when_hidden():
    command = _KeysPathStat.command(UA_SSH_DIR, True)
    host = TieredShellHost(
        unprivileged=f"{HIDDEN}\n",
        privileged=f"user={UA_USER} group={UA_USER} mode=700\n",
    )
    assert await _KeysPathStat.process(host, UA_SSH_DIR, True) == {
        "user": UA_USER,
        "group": UA_USER,
        "mode": 700,
    }
    assert host.shells == [command]
    assert host.privileged_calls == [(command, True)]


async def test_keys_path_stat_absent_never_elevates():
    # A missing ``.ssh`` on the first run is the ordinary case, and it must stay a
    # single shell: an elevated probe would raise on a host whose login has no sudo.
    host = TieredShellHost(
        unprivileged="", privileged=f"user={UA_USER} group={UA_USER} mode=700\n"
    )
    assert await _KeysPathStat.process(host, UA_SSH_DIR, True) is None
    assert host.shells == [_KeysPathStat.command(UA_SSH_DIR, True)]
    assert host.privileged_calls == []


async def test_keys_path_stat_hidden_when_elevated_reads_absent():
    # Elevated the marker means the run-as user is not root. Reporting the path as
    # absent is the honest answer of a probe nobody was allowed to make: the
    # operation's own mkdir/chmod then fails loudly at apply instead of the fact
    # guessing a mode it never saw -- and never churns on a path it cannot see.
    host = TieredShellHost(unprivileged=f"{HIDDEN}\n", privileged=f"{HIDDEN}\n")
    assert await _KeysPathStat.process(host, UA_SSH_DIR, True) is None
    assert len(host.privileged_calls) == 1


def test_add_keys_transform_purity_and_fixpoint():
    # Absent file becomes just the keys; a repeat application is a fixpoint.
    once = _add_keys(None, (UA_KEY_A, UA_KEY_B))
    assert once == f"{UA_KEY_A}\n{UA_KEY_B}\n"
    assert _add_keys(once, (UA_KEY_A, UA_KEY_B)) == once
    # Comments, blank lines, ordering and the trailing newline survive.
    content = f"# managed\n\n{UA_KEY_A}\n"
    assert _add_keys(content, (UA_KEY_B,)) == f"{content}{UA_KEY_B}\n"
    # A newline-less last line gets its separator functionally (the old
    # tail -c1 shell guard, now controller-side).
    assert _add_keys("trailing", (UA_KEY_A,)) == f"trailing\n{UA_KEY_A}\n"
    # Presence is the parser's stripped whole-line comparison: surrounding
    # whitespace counts as present, a commented-out key does NOT.
    assert _add_keys(f"  {UA_KEY_A}  \n", (UA_KEY_A,)) == f"  {UA_KEY_A}  \n"
    assert _add_keys(f"# {UA_KEY_A}\n", (UA_KEY_A,)) == (
        f"# {UA_KEY_A}\n{UA_KEY_A}\n"
    )
    # Repeated requested keys land once, in the caller's own order.
    assert _add_keys("", (UA_KEY_B, UA_KEY_A, UA_KEY_B)) == (
        f"{UA_KEY_B}\n{UA_KEY_A}\n"
    )
    # No keys to add: the content comes back verbatim ("" for None).
    assert _add_keys(content, ()) == content
    assert _add_keys(None, ()) == ""


def test_rewrite_keys_transform_is_baseline_whole_file_semantics():
    # Exactly the requested keys, caller order, trailing newline -- current
    # text is not an input, everything else is discarded.
    assert _rewrite_keys((UA_KEY_B, UA_KEY_A)) == f"{UA_KEY_B}\n{UA_KEY_A}\n"
    # The baseline's "{}\n".format quirk: an empty key list writes a lone newline.
    assert _rewrite_keys(()) == "\n"


async def test_user_authorized_keys_converges_behind_an_untraversable_home():
    # Issue #71's symptom, offline: everything is already correct, but the login
    # user may not search the home, so every unprivileged read answers "no such
    # file". Trusting that answer planned the mkdir, both chmods, both chowns and a
    # whole-file rewrite on every pass; the elevated re-probe sees the real state
    # and plans nothing -- which is what let the ``users`` role fail to converge.
    host = UntraversableHomeHost(
        name="h",
        hidden_paths=(UA_HOME,),
        home_directories={UA_USER: UA_HOME},
        directory_stats={UA_SSH_DIR: {"user": UA_USER, "group": UA_USER, "mode": 700}},
        file_stats={UA_KEYS_FILE: {"user": UA_USER, "group": UA_USER, "mode": 600}},
        authorized_keys={UA_KEYS_FILE: [UA_KEY_A, UA_KEY_B]},
        remote_files={UA_KEYS_FILE: f"{UA_KEY_A}\n{UA_KEY_B}\n".encode()},
    )
    ctx, commands = await materialize(
        host,
        op(
            server.user_authorized_keys,
            user=UA_USER,
            public_keys=(UA_KEY_A, UA_KEY_B),
        ),
    )
    assert commands == []
    assert not ctx.changed


async def test_user_authorized_keys_absorbs_unknown_kwargs():
    # ``**kwargs`` mirrors the baseline's global-arguments slot; op() already
    # strips name/sudo/su, the rest is ignored.
    host = SimulatedHost(
        name="h",
        home_directories={UA_USER: UA_HOME},
        directory_stats={UA_SSH_DIR: {"user": UA_USER, "group": UA_USER, "mode": 700}},
        file_stats={UA_KEYS_FILE: {"user": UA_USER, "group": UA_USER, "mode": 600}},
        authorized_keys={UA_KEYS_FILE: [UA_KEY_A]},
    )
    ctx, commands = await materialize(
        host,
        op(
            server.user_authorized_keys,
            user=UA_USER,
            public_keys=(UA_KEY_A,),
            future_flag=True,
        ),
    )
    assert commands == []
    assert not ctx.changed


async def test_keys_upload_seam_writes_only_the_spool():
    # The transfer half stores bytes at the spool and touches nothing else.
    host = SimulatedHost(name="h")
    await send_command(
        host, AuthorizedKeysUploadCommand(content=f"{UA_KEY_A}\n", dest=UA_SPOOL)
    )
    assert host.remote_files == {UA_SPOOL: f"{UA_KEY_A}\n".encode()}
    assert UA_KEYS_FILE not in host.existing_files
    assert host.file_stats == {}
    assert host.authorized_keys == {}


async def test_keys_install_seam_updates_every_store():
    # send_command must keep remote_files, existing_files, file_stats and
    # the authorized_keys path-keyed seam in lockstep so the next step's
    # fact cache sees the installed text and the operation becomes a no-op.
    host = SimulatedHost(
        name="h",
        file_stats={UA_KEYS_FILE: {"user": UA_USER, "group": UA_USER, "mode": 644}},
        remote_files={UA_KEYS_FILE: f"# old\n{UA_KEY_B}\n".encode()},
        authorized_keys={UA_KEYS_FILE: [UA_KEY_B]},
    )
    await send_command(
        host, AuthorizedKeysUploadCommand(content=f"{UA_KEY_A}\n", dest=UA_SPOOL)
    )
    await send_command(
        host, AuthorizedKeysInstallCommand(spool=UA_SPOOL, dest=UA_KEYS_FILE)
    )
    # The spool is consumed; the dest holds the new bytes.
    assert host.remote_files == {UA_KEYS_FILE: f"{UA_KEY_A}\n".encode()}
    assert UA_KEYS_FILE in host.existing_files
    # The install re-applies the owner after the cp (a BusyBox cp replaces the
    # destination inode), so the row keeps the account's user/group; the mode
    # resets to 600 and the size refreshes.
    assert host.file_stats[UA_KEYS_FILE] == {
        "user": UA_USER,
        "group": UA_USER,
        "mode": 600,
        "size": len(f"{UA_KEY_A}\n"),
    }
    # The parsed store is recomputed from the installed content, so a
    # delete_keys rewrite drops the unrequested key.
    assert host.authorized_keys[UA_KEYS_FILE] == [UA_KEY_A]
    # Install without its spool changes nothing (the tolerance arm).
    await send_command(
        host, AuthorizedKeysInstallCommand(spool=UA_SPOOL, dest=UA_KEYS_FILE)
    )
    assert host.remote_files == {UA_KEYS_FILE: f"{UA_KEY_A}\n".encode()}
    assert host.authorized_keys[UA_KEYS_FILE] == [UA_KEY_A]


async def test_keys_install_seam_without_prior_stats_seeds_root_row():
    # Descriptor-only install (the paired _KeysTouchCommand never ran): a
    # minimal root-owned mode-600 row, content-based so a repeat install
    # never duplicates an entry.
    host = SimulatedHost(name="h")
    await send_command(
        host, AuthorizedKeysUploadCommand(content=f"{UA_KEY_A}\n", dest=UA_SPOOL)
    )
    await send_command(
        host, AuthorizedKeysInstallCommand(spool=UA_SPOOL, dest=UA_KEYS_FILE)
    )
    assert host.file_stats[UA_KEYS_FILE] == {
        "user": "root",
        "group": "root",
        "mode": 600,
        "size": len(f"{UA_KEY_A}\n"),
    }
    assert host.authorized_keys[UA_KEYS_FILE] == [UA_KEY_A]


async def test_keys_install_seam_applies_the_descriptor_owner():
    # The BusyBox-cp drift at the seam level: a key file the elevated install
    # left root-owned is re-owned by the descriptor's owner step, so the next
    # pass's ``_KeysPathStat`` read matches instead of re-planning a chown
    # that the next cp would undo again.
    host = SimulatedHost(
        name="h",
        file_stats={UA_KEYS_FILE: {"user": "root", "group": "root", "mode": 600}},
        remote_files={UA_KEYS_FILE: f"{UA_KEY_B}\n".encode()},
        authorized_keys={UA_KEYS_FILE: [UA_KEY_B]},
    )
    await send_command(
        host, AuthorizedKeysUploadCommand(content=f"{UA_KEY_A}\n", dest=UA_SPOOL)
    )
    await send_command(
        host,
        AuthorizedKeysInstallCommand(
            spool=UA_SPOOL, dest=UA_KEYS_FILE, user=UA_USER, group="sshusers"
        ),
    )
    assert host.file_stats[UA_KEYS_FILE] == {
        "user": UA_USER,
        "group": "sshusers",
        "mode": 600,
        "size": len(f"{UA_KEY_A}\n"),
    }
    # A descriptor with no owner leaves the row's user/group alone -- the
    # descriptor-only construction keeps its historical behaviour.
    bare = SimulatedHost(
        name="h",
        file_stats={UA_KEYS_FILE: {"user": "root", "group": "root", "mode": 644}},
    )
    await send_command(
        bare, AuthorizedKeysUploadCommand(content=f"{UA_KEY_A}\n", dest=UA_SPOOL)
    )
    await send_command(
        bare, AuthorizedKeysInstallCommand(spool=UA_SPOOL, dest=UA_KEYS_FILE)
    )
    assert bare.file_stats[UA_KEYS_FILE]["user"] == "root"
    assert bare.file_stats[UA_KEYS_FILE]["group"] == "root"


async def test_keys_chmod_and_touch_seam_rides_files_mutators():
    # _KeysChmodCommand/_KeysTouchCommand dispatch to the same chmod_path/
    # create_file mutators files.ChmodCommand/FileCommand use, so an
    # existing 644 row flips to 600 and a fresh touch seeds one.
    host = SimulatedHost(name="h", file_stats={UA_KEYS_FILE: {"mode": 644, "user": "root", "group": "root"}})
    await send_command(host, _KeysChmodCommand(path=UA_KEYS_FILE, mode=600))
    assert host.file_stats[UA_KEYS_FILE]["mode"] == 600
    host2 = SimulatedHost(name="h")
    await send_command(host2, _KeysTouchCommand(path=UA_KEYS_FILE))
    assert host2.file_stats[UA_KEYS_FILE] == {
        "mode": 644,
        "user": "root",
        "group": "root",
    }
    assert UA_KEYS_FILE in host2.existing_files


def keys_deploy(host: Host) -> Generator[OperationRequest]:
    """The example deploy: attach one key to someuser (elevated)."""
    yield op(
        server.user_authorized_keys,
        name=f"Authorise {UA_USER}",
        user=UA_USER,
        public_keys=(UA_KEY_A,),
        sudo=True,
    )


def ua_seed_factory(entry: dict) -> Host:
    """A SimulatedHost whose user has a home but no .ssh yet."""
    host = SimulatedHost.from_inventory(entry)
    host.home_directories = {UA_USER: UA_HOME}
    return host


async def test_user_authorized_keys_end_to_end_creates_then_noops():
    plans, report, hosts = await run(
        INVENTORY, keys_deploy, host_factory=ua_seed_factory
    )
    # Both hosts planned the whole state block plus the spool-and-install
    # pair.
    assert [p.changed for p in plans["web1"]] == [True]
    (entry,) = report.log[0:1]
    assert entry.changed
    log = format_log(report, show_commands=True)
    assert "$ sudo mkdir -p /home/someuser/.ssh" in log
    assert "$ sudo chmod 700 /home/someuser/.ssh" in log
    assert f"sudo chown {UA_USER}:{UA_USER} /home/someuser/.ssh" in log
    assert "$ sudo touch /home/someuser/.ssh/authorized_keys" in log
    assert "$ sudo chmod 600 /home/someuser/.ssh/authorized_keys" in log
    # Two privilege levels in one request: the scp half stays unprivileged
    # even under sudo=True, only the install shell elevates. The key text
    # rides the scp payload, so it never appears in the shell log.
    assert f"    $ scp <authorized keys> -> {UA_SPOOL}" in log
    install = AuthorizedKeysInstallCommand(
        spool=UA_SPOOL, dest=UA_KEYS_FILE, user=UA_USER, group=UA_USER
    )
    assert f"    $ sudo {install.shell()}" in log
    assert UA_KEY_A not in log
    for host in hosts:
        assert host.authorized_keys[UA_KEYS_FILE] == [UA_KEY_A]
    # The apply mutated the seams; a second run is a no-op.
    plans2, _report2, _hosts2 = await run(
        INVENTORY, keys_deploy, host_factory=ua_seed_factory
    )
    # Fresh host_factory -> fresh seams, so this second run creates again.
    assert [p.changed for p in plans2["web1"]] == [True]


async def test_user_authorized_keys_second_run_on_same_hosts_is_noop():
    # Reusing the mutated hosts (not a fresh factory) proves the install
    # left every seam coherent: the second run plans nothing.
    hosts_by_name: dict[str, Host] = {}

    def factory(entry: dict) -> Host:
        host = ua_seed_factory(entry)
        hosts_by_name[entry["host"]] = host
        return host

    await run(INVENTORY, keys_deploy, host_factory=factory)
    plans2, _report2, _hosts2 = await run(
        INVENTORY,
        keys_deploy,
        host_factory=lambda entry: hosts_by_name[entry["host"]],
    )
    assert [p.changed for p in plans2["web1"]] == [False]


async def test_user_authorized_keys_leaves_the_key_file_account_owned():
    # The regression the live Alpine run caught: the install used to run the
    # cp last, so on a BusyBox target the key file came out root:root while
    # the account was uid 1002, and every later pass re-planned a chown the
    # next cp undid again. The install now carries the owner itself, so the
    # installed file is account-owned and the host stays converged.
    host = SimulatedHost(name="h", home_directories={UA_USER: UA_HOME})
    runtimes, plans = await run_prepare([host], keys_deploy)
    await run_apply(runtimes, plans=plans)
    assert host.file_stats[UA_KEYS_FILE]["user"] == UA_USER
    assert host.file_stats[UA_KEYS_FILE]["group"] == UA_USER
    assert host.file_stats[UA_KEYS_FILE]["mode"] == 600
    # Ownership is part of convergence, not just content: a second pass over
    # the same host plans nothing at all.
    _runtimes2, plans2 = await run_prepare([host], keys_deploy)
    assert [p.changed for p in plans2["h"]] == [False]


async def test_user_authorized_keys_repeat_request_is_noop_in_apply():
    def twice(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.user_authorized_keys,
            name="Authorise first",
            user=UA_USER,
            public_keys=(UA_KEY_A,),
            sudo=True,
        )
        yield op(
            server.user_authorized_keys,
            name="Authorise again",
            user=UA_USER,
            public_keys=(UA_KEY_A,),
            sudo=True,
        )

    host = SimulatedHost(name="h", home_directories={UA_USER: UA_HOME})
    runtimes, plans = await run_prepare([host], twice)
    # Prepare shares one cache across the two requests and never sends, so
    # both identical requests plan a change...
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    # ...while the per-step cache recreation makes the second a no-op.
    assert [e.changed for e in report.log] == [True, False]
    assert host.authorized_keys[UA_KEYS_FILE] == [UA_KEY_A]


async def test_user_authorized_keys_delete_keys_end_to_end():
    # Append both keys, then rewrite to just one in the same deploy: the
    # apply-phase per-step cache sees the first install, so the rewrite
    # drops the unrequested key and the spool is consumed.
    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.user_authorized_keys,
            name="Authorise both keys",
            user=UA_USER,
            public_keys=(UA_KEY_A, UA_KEY_B),
            sudo=True,
        )
        yield op(
            server.user_authorized_keys,
            name="Keep only the first key",
            user=UA_USER,
            public_keys=(UA_KEY_A,),
            delete_keys=True,
            sudo=True,
        )

    host = SimulatedHost(name="h", home_directories={UA_USER: UA_HOME})
    runtimes, plans = await run_prepare([host], deploy)
    # Prepare shares one cache, so both requests plan a change...
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    # ...and apply really rewrites: only the requested key survives.
    assert [e.changed for e in report.log] == [True, True]
    assert host.authorized_keys[UA_KEYS_FILE] == [UA_KEY_A]
    assert host.remote_files[UA_KEYS_FILE] == f"{UA_KEY_A}\n".encode()
    assert UA_SPOOL not in host.remote_files


async def test_user_authorized_keys_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, keys_deploy, host_factory=ua_seed_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert host.authorized_keys == {}
        assert host.remote_files == {}
        assert UA_SSH_DIR not in host.directory_stats
        assert UA_KEYS_FILE not in host.file_stats


# --- server.ssh_keypair -------------------------------------------------------

# The Ansible ``user`` module's ``generate_ssh_key`` parity (issue #60) replayed
# over the ``SimulatedHost`` seams: the user whose pair is managed, both key
# paths, and the passphrase that is refused rather than carried into a command.
# ``KP_FINGERPRINT`` is exactly what
# ``SimulatedHost.generate_ssh_keypair`` records for ``KP_PUB``.
KP_USER = "someuser"
KP_HOME = "/home/someuser"
KP_DIR = "/home/someuser/.ssh"
KP_PRIV = "/home/someuser/.ssh/id_rsa"
KP_PUB = f"{KP_PRIV}.pub"
KP_PASSPHRASE = "hunter2"
KP_FINGERPRINT = f"SHA256:{hashlib.sha1(KP_PUB.encode()).hexdigest()[:43]}"
# The three nested layers of the generation command: the bare keygen, the
# run-as-user wrapper it rides, and the whole chain the descriptor emits.
KP_KEYGEN = f"ssh-keygen -q -t rsa -b 4096 -f {KP_PRIV} -N ''"
KP_RUN_AS = f"su -s /bin/sh {KP_USER} -c {shlex.quote(KP_KEYGEN)}"
KP_INNER = KP_RUN_AS
# The plain generation the operation plans for the default arguments.
KP_GEN = SshKeyPairGenerateCommand(
    user=KP_USER,
    private_path=KP_PRIV,
    public_path=KP_PUB,
    key_type="rsa",
    size=4096,
)


def test_ssh_keypair_command_forms():
    # The default path rides tilde expansion of the conventional id_rsa.pub,
    # so the username is validated rather than quoted; an explicit path (what
    # the operation always passes, since it knows the key type) is quoted
    # normally. Both print the existence MARKER first, turn a failing read into
    # the UNREADABLE line, and carry the issue #71 traversal gate behind the
    # guard -- the tilde ancestors unquoted, so they expand like the target.
    marker = SshKeyPair.MARKER
    unreadable = SshKeyPair.UNREADABLE
    tilde = f"~{KP_USER}/.ssh/id_rsa.pub"
    assert SshKeyPair.command(KP_USER) == probe(
        f"test -e {tilde}",
        f'printf "{marker}\\n"; ssh-keygen -lf {tilde} 2>/dev/null '
        f'|| printf "{unreadable}\\n"',
        f"~{KP_USER}/.ssh",
        f"~{KP_USER}",
    )
    assert SshKeyPair.command(KP_USER, path=KP_PUB) == probe(
        f"test -e {KP_PUB}",
        f'printf "{marker}\\n"; ssh-keygen -lf {KP_PUB} 2>/dev/null '
        f'|| printf "{unreadable}\\n"',
        KP_DIR,
        KP_HOME,
        "/home",
        "/",
    )
    # Quoting proof, for a path that needs it: the inner script comes back out
    # through shlex.split.
    path = "/srv/keys/my key.pub"
    quoted = shlex.quote(path)
    inner = shlex.split(SshKeyPair.command(KP_USER, path=path))[2]
    assert inner.startswith(
        f'if test -e {quoted}; then printf "{marker}\\n"; '
        f'ssh-keygen -lf {quoted} 2>/dev/null || printf "{unreadable}\\n"; else '
    )
    assert inner.endswith(f"{hidden_gate('/srv/keys', '/srv', '/')}; fi")
    # The stderr redirect is what keeps a missing ssh-keygen (exit 127 lands on
    # the UNREADABLE arm) from raising CommandNotFoundError through the fact.
    assert "2>/dev/null" in SshKeyPair.command(KP_USER)


async def test_ssh_keypair_rejects_unsafe_tilde_usernames():
    # ``~user`` cannot be quoted without disabling the expansion, so an unsafe
    # username raises on both transports -- the shell is built before the seam
    # is consulted, so a simulated host rejects it identically.
    for user in ("bad;rm", "a b", "$(whoami)", "-x"):
        with pytest.raises(ValueError, match="Unsafe username"):
            await SshKeyPair.process(CannedShellHost(""), user)
        with pytest.raises(ValueError, match="Unsafe username"):
            await SshKeyPair.process(SimulatedHost(name="h"), user)
    # An explicit path never uses tilde expansion, so the username is not
    # consulted at all.
    host = CannedShellHost("")
    assert await SshKeyPair.process(host, "bad;rm", path="/keys/id_rsa.pub") is None
    assert host.shells == [SshKeyPair.command("bad;rm", path="/keys/id_rsa.pub")]


def test_ssh_keypair_parse_reads_the_fingerprint_column():
    # The row is ``<bits> <fingerprint> <comment> (<type>)``; the second token
    # is the answer, verbatim.
    assert SshKeyPair.parse([f"4096 {KP_FINGERPRINT} {KP_USER}@host (RSA)"]) == (
        KP_FINGERPRINT
    )
    # The legacy colon-separated MD5 digest parses the same way, blank and
    # whitespace-only lines are skipped and anything after the first row goes.
    assert SshKeyPair.parse(
        ["", "   ", "256 MD5:11:22:33 a@b (DSA)", "ignored"]
    ) == "MD5:11:22:33"
    assert SshKeyPair.parse([]) is None
    assert SshKeyPair.parse(["", "   "]) is None
    # A row this parser does not know is a tool format change, never a state to
    # guess at.
    with pytest.raises(ValueError, match="unparsable ssh-keygen output"):
        SshKeyPair.parse(["Please pass a key file."])
    with pytest.raises(ValueError, match="unparsable ssh-keygen output"):
        SshKeyPair.parse(["4096"])


async def test_ssh_keypair_reads_the_simulated_seam():
    # Keyed by username for the default path and by the explicit public path,
    # the ``AuthorizedKeys`` convention; an absent pair reads as None.
    host = SimulatedHost(
        name="h",
        ssh_key_pairs={"alice": "SHA256:aaa", "/etc/ssh/keys/alice.pub": "SHA256:bbb"},
    )
    assert await SshKeyPair.process(host, "alice") == "SHA256:aaa"
    assert (
        await SshKeyPair.process(host, "alice", path="/etc/ssh/keys/alice.pub")
        == "SHA256:bbb"
    )
    assert await SshKeyPair.process(host, "bob") is None


async def test_ssh_keypair_gather_fact_across_hosts():
    # The issue's offline acceptance criterion, straight through the public
    # namespace: one read per host, results keyed by host name.
    hosts = [
        SimulatedHost(name="web1", ssh_key_pairs={"foo": "SHA256:one"}),
        SimulatedHost(name="web2", ssh_key_pairs={"foo": "SHA256:two"}),
    ]
    assert await gather_fact(hosts, server.SshKeyPair, "foo") == {
        "web1": "SHA256:one",
        "web2": "SHA256:two",
    }
    # A host that has no pair for that user answers None, not an error.
    hosts.append(SimulatedHost(name="web3"))
    assert await gather_fact(hosts, server.SshKeyPair, "foo") == {
        "web1": "SHA256:one",
        "web2": "SHA256:two",
        "web3": None,
    }


async def test_ssh_keypair_rereads_elevated_when_unreadable():
    # A present key the login user cannot read -- another user's 700 ``.ssh``,
    # the normal case under sudo -- is the FileContents two-tier read: one
    # unprivileged shell, then exactly one elevated retry.
    command = SshKeyPair.command(KP_USER, path=KP_PUB)
    host = TieredShellHost(
        unprivileged=f"{SshKeyPair.MARKER}\n{SshKeyPair.UNREADABLE}\n",
        privileged=f"{SshKeyPair.MARKER}\n4096 {KP_FINGERPRINT} {KP_USER}@h (RSA)\n",
    )
    assert await SshKeyPair.process(host, KP_USER, path=KP_PUB) == KP_FINGERPRINT
    assert host.shells == [command]
    assert host.privileged_calls == [(command, True)]


async def test_ssh_keypair_absent_file_never_elevates():
    # No MARKER line: the ``test -e`` guard failed, so the pair is simply
    # absent and there is nothing to re-read elevated.
    host = TieredShellHost(unprivileged="", privileged="")
    assert await SshKeyPair.process(host, KP_USER, path=KP_PUB) is None
    assert host.shells == [SshKeyPair.command(KP_USER, path=KP_PUB)]
    assert host.privileged_calls == []


async def test_ssh_keypair_unreadable_when_elevated_reads_absent():
    # Even elevated the row did not read -- in practice no ``ssh-keygen`` on
    # the host, which the guarded shell masks into the UNREADABLE arm. The fact
    # reports None rather than guessing: an operation can only plan a
    # generation, which then fails loudly at apply.
    host = TieredShellHost(
        unprivileged=f"{SshKeyPair.MARKER}\n{SshKeyPair.UNREADABLE}\n",
        privileged=f"{SshKeyPair.MARKER}\n{SshKeyPair.UNREADABLE}\n",
    )
    assert await SshKeyPair.process(host, KP_USER, path=KP_PUB) is None
    assert len(host.privileged_calls) == 1


async def test_ssh_keypair_reprobes_elevated_when_hidden():
    # The issue's own shape, over the real transport: an Ubuntu ``0750`` home hid
    # the whole ``.ssh`` subtree, so the guard answered "no such file" for a pair
    # that was there. The gate's marker -- not the empty stdout -- is what says the
    # lookup was never allowed, and one elevated retry gets the real fingerprint.
    command = SshKeyPair.command(KP_USER, path=KP_PUB)
    host = TieredShellHost(
        unprivileged=f"{HIDDEN}\n",
        privileged=f"{SshKeyPair.MARKER}\n4096 {KP_FINGERPRINT} {KP_USER}@h (RSA)\n",
    )
    assert await SshKeyPair.process(host, KP_USER, path=KP_PUB) == KP_FINGERPRINT
    assert host.shells == [command]
    assert host.privileged_calls == [(command, True)]


async def test_ssh_keypair_hidden_when_elevated_reads_absent():
    # Elevated, the same marker means the run-as user is not root. The pair reads
    # as absent, so the operation can only plan a generation -- which fails loudly
    # at apply rather than the fact inventing a fingerprint nobody was shown.
    host = TieredShellHost(unprivileged=f"{HIDDEN}\n", privileged=f"{HIDDEN}\n")
    assert await SshKeyPair.process(host, KP_USER, path=KP_PUB) is None
    assert len(host.privileged_calls) == 1


async def test_ssh_keypair_seam_reports_the_pair_behind_a_denied_home():
    # Offline: the seeded home withholds traversal, the unprivileged seam refuses the
    # path as the real guard would, and the elevated tier answers from the state.
    host = UntraversableHomeHost(
        name="h",
        hidden_paths=(KP_HOME,),
        home_directories={KP_USER: KP_HOME},
        ssh_key_pairs={KP_USER: KP_FINGERPRINT},
    )
    assert await SshKeyPair.process(host, KP_USER) == KP_FINGERPRINT


def test_ssh_keypair_generate_command_shell_rendering():
    # The whole chain rides ``sh -c``, so one sudo elevates every step, and the
    # keygen drops to the target user through ``su -s /bin/sh`` -- the pair is
    # born owned correctly, so no chown follow-up is needed for the keys.
    assert KP_GEN.shell() == f"sh -c {shlex.quote(KP_INNER)}"
    assert shlex.split(KP_GEN.shell())[2] == KP_INNER
    run_as = shlex.split(KP_INNER)
    assert run_as[:5] == ["su", "-s", "/bin/sh", KP_USER, "-c"]
    assert run_as[5] == KP_KEYGEN
    # Sudo elevates the wrapped chain, su routes through its own wrapper.
    assert command_shell(KP_GEN, sudo=True) == f"sudo {KP_GEN.shell()}"
    assert command_shell(KP_GEN, su=True) == f"su -c {shlex.quote(KP_GEN.shell())}"
    # -t and -b carry the type and size, -f the *private* path (-q the banner
    # suppression), and no passphrase means an unprotected -N ''.
    assert "-t rsa" in KP_KEYGEN
    assert "-b 4096" in KP_KEYGEN
    assert KP_KEYGEN.endswith(f"-f {KP_PRIV} -N ''")


def test_ssh_keypair_generate_command_option_rendering():
    # -C carries the comment and force prepends the rm -f of both halves; -N
    # stays the empty string, because ssh_keypair refuses a passphrase instead
    # of spooling or quoting one, so no secret can reach the planned text.
    comment = f"{KP_USER}@web01.example.com"
    keygen = f"ssh-keygen -q -t rsa -b 4096 -f {KP_PRIV} -N '' -C {comment}"
    inner = (
        f"rm -f {KP_PRIV} {KP_PUB} && su -s /bin/sh {KP_USER} -c "
        f"{shlex.quote(keygen)}"
    )
    gen = SshKeyPairGenerateCommand(
        user=KP_USER,
        private_path=KP_PRIV,
        public_path=KP_PUB,
        key_type="rsa",
        size=4096,
        comment=comment,
        force=True,
    )
    assert gen.shell() == f"sh -c {shlex.quote(inner)}"
    assert shlex.split(gen.shell())[2] == inner
    # The equality above already pins the empty -N; nothing is read back from a
    # spool file, so the chain carries no /tmp path and no command substitution.
    assert "/tmp" not in gen.shell()
    assert "cat " not in gen.shell()


def test_ssh_keypair_generate_command_quotes_everything():
    # A hostile username, key paths and comment stay data: recovering the
    # nested scripts with shlex.split (never a raw substring of the quoted
    # text) shows the keygen reaches su as one argument and the username as
    # one word.
    private = "/home/evil $(id)/.ssh/id_rsa"
    comment = "a b' c"
    gen = SshKeyPairGenerateCommand(
        user="evil;id",
        private_path=private,
        public_path=f"{private}.pub",
        key_type="rsa",
        size=4096,
        comment=comment,
    )
    run_as = shlex.split(gen.shell())[2]
    argv = shlex.split(run_as)
    assert argv[:4] == ["su", "-s", "/bin/sh", "evil;id"]
    assert argv[4] == "-c"
    assert argv[5].startswith(f"ssh-keygen -q -t rsa -b 4096 -f {shlex.quote(private)}")
    assert argv[5].endswith(f"-N '' -C {shlex.quote(comment)}")


def test_ssh_keypair_generate_command_is_hashable():
    # Plain str/int/bool fields: hashable and value-equal across the
    # prepare/apply phases (the determinism guard compares descriptors, and
    # compose(dedupe=True) hashes the request that carries it).
    assert hash(KP_GEN) == hash(
        SshKeyPairGenerateCommand(
            user=KP_USER,
            private_path=KP_PRIV,
            public_path=KP_PUB,
            key_type="rsa",
            size=4096,
        )
    )
    assert KP_GEN != SshKeyPairGenerateCommand(
        user=KP_USER,
        private_path=KP_PRIV,
        public_path=KP_PUB,
        key_type="rsa",
        size=2048,
    )


# The ``.ssh`` directory row the ensure block considers already correct.
KP_DIR_OK = {KP_DIR: {"user": KP_USER, "group": KP_USER, "mode": 700}}


async def test_ssh_keypair_converges_behind_an_untraversable_home():
    # The issue's second symptom, offline: the hidden ``.ssh`` and pair read as
    # absent, so the operation planned a directory it already had and a generation
    # whose ``ssh-keygen`` would hit the real key, prompt for an overwrite, take the
    # EOF on stdin and exit 1. Seeing past the home's mode leaves the plan empty.
    host = UntraversableHomeHost(
        name="h",
        hidden_paths=(KP_HOME,),
        home_directories={KP_USER: KP_HOME},
        directory_stats=KP_DIR_OK,
        ssh_key_pairs={KP_PUB: KP_FINGERPRINT},
    )
    ctx, commands = await materialize(host, op(server.ssh_keypair, user=KP_USER))
    assert commands == []
    assert not ctx.changed


async def test_ssh_keypair_absorbs_unknown_kwargs():
    # ``**kwargs`` mirrors the baseline's global-arguments slot; op() already
    # strips name/sudo/su, the rest is ignored.
    host = SimulatedHost(
        name="h",
        home_directories={KP_USER: KP_HOME},
        directory_stats=KP_DIR_OK,
        ssh_key_pairs={KP_PUB: KP_FINGERPRINT},
    )
    ctx, commands = await materialize(
        host, op(server.ssh_keypair, user=KP_USER, future_flag=True)
    )
    assert commands == []
    assert not ctx.changed


async def test_generate_seam_writes_the_pair():
    # The mutation keeps every store coherent so the next step's fresh fact
    # cache reads the pair back: both halves land owned by the target user
    # (ssh-keygen ran as them) and the fingerprint joins ssh_key_pairs under
    # the public path.
    host = SimulatedHost(name="h")
    await send_command(
        host,
        SshKeyPairGenerateCommand(
            user=KP_USER,
            private_path=KP_PRIV,
            public_path=KP_PUB,
            key_type="rsa",
            size=4096,
        ),
    )
    assert host.ssh_key_pairs == {KP_PUB: KP_FINGERPRINT}
    assert host.file_stats[KP_PRIV] == {
        "user": KP_USER,
        "group": KP_USER,
        "mode": 600,
        "size": len(b"-----BEGIN OPENSSH PRIVATE KEY-----\n"),
    }
    assert host.file_stats[KP_PUB]["mode"] == 644
    assert host.remote_files[KP_PUB].startswith(b"rsa AAAADEMO")
    # No spool is ever written, because there is no passphrase to spool.
    assert not [path for path in host.remote_files if path.startswith("/tmp")]
    # And the fact now reads the pair back, which is what makes a repeat run a
    # no-op.
    assert await SshKeyPair.process(host, KP_USER, path=KP_PUB) == KP_FINGERPRINT


async def test_generate_seam_regenerates_in_place():
    # force over an existing pair simply rewrites the rows (the real command
    # rm -f's both halves first), so no stale seam survives the mutation.
    host = SimulatedHost(
        name="h",
        directory_stats=KP_DIR_OK,
        ssh_key_pairs={KP_PUB: "SHA256:stale"},
    )
    await send_command(host, KP_GEN)
    assert host.ssh_key_pairs == {KP_PUB: KP_FINGERPRINT}
    assert host.remote_files[KP_PRIV] == b"-----BEGIN OPENSSH PRIVATE KEY-----\n"


def keypair_deploy(host: Host) -> Generator[OperationRequest]:
    """The example deploy: give someuser an SSH key pair (elevated)."""
    yield op(
        server.ssh_keypair,
        name=f"Generate {KP_USER}'s key pair",
        user=KP_USER,
        sudo=True,
    )


def kp_seed_factory(entry: dict) -> Host:
    """A SimulatedHost whose user has a home but no .ssh yet."""
    host = SimulatedHost.from_inventory(entry)
    host.home_directories = {KP_USER: KP_HOME}
    return host


async def test_ssh_keypair_end_to_end_creates_then_noops():
    plans, report, hosts = await run(
        INVENTORY, keypair_deploy, host_factory=kp_seed_factory
    )
    assert [p.changed for p in plans["web1"]] == [True]
    (entry,) = report.log[0:1]
    assert entry.changed
    log = format_log(report, show_commands=True)
    assert "$ sudo mkdir -p /home/someuser/.ssh" in log
    assert "$ sudo chmod 700 /home/someuser/.ssh" in log
    assert f"sudo chown {KP_USER}:{KP_USER} /home/someuser/.ssh" in log
    # One elevated ssh-keygen chain, run as the target user through su.
    assert f"    $ sudo {KP_GEN.shell()}" in log
    assert "ssh-keygen -q -t rsa -b 4096" in log
    assert "su -s /bin/sh someuser" in log
    for host in hosts:
        assert host.ssh_key_pairs[KP_PUB] == KP_FINGERPRINT
        assert host.directory_stats[KP_DIR]["mode"] == 700
        assert host.file_stats[KP_PRIV]["user"] == KP_USER


async def test_ssh_keypair_second_run_on_same_hosts_is_zero_commands():
    # Reusing the mutated hosts (not a fresh factory) proves the generation left
    # every seam coherent: the second run plans nothing and sends nothing.
    hosts_by_name: dict[str, Host] = {}

    def factory(entry: dict) -> Host:
        host = kp_seed_factory(entry)
        hosts_by_name[entry["host"]] = host
        return host

    await run(INVENTORY, keypair_deploy, host_factory=factory)
    plans2, report2, _hosts2 = await run(
        INVENTORY,
        keypair_deploy,
        host_factory=lambda entry: hosts_by_name[entry["host"]],
    )
    assert [p.changed for p in plans2["web1"]] == [False]
    assert [e.changed for e in report2.log] == [False, False]
    assert all(not e.commands for e in report2.log)


async def test_ssh_keypair_repeat_request_is_noop_in_apply():
    def twice(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.ssh_keypair,
            name="Generate first",
            user=KP_USER,
            sudo=True,
        )
        yield op(
            server.ssh_keypair,
            name="Generate again",
            user=KP_USER,
            sudo=True,
        )

    host = SimulatedHost(name="h", home_directories={KP_USER: KP_HOME})
    runtimes, plans = await run_prepare([host], twice)
    # Prepare shares one cache across the two requests and never sends, so both
    # identical requests plan a change...
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    # ...while the per-step cache recreation makes the second a no-op.
    assert [e.changed for e in report.log] == [True, False]
    assert host.ssh_key_pairs[KP_PUB] == KP_FINGERPRINT


async def test_ssh_keypair_passphrase_aborts_the_run_before_anything_is_sent():
    def protected(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.ssh_keypair,
            name="Generate a protected key pair",
            user=KP_USER,
            passphrase=KP_PASSPHRASE,
            sudo=True,
        )

    hosts: list[Host] = []

    def factory(entry: dict) -> Host:
        host = kp_seed_factory(entry)
        hosts.append(host)
        return host

    # The prepare phase aborts, so no directory is created and no key is
    # generated anywhere -- and the secret never reaches the raised message.
    with pytest.raises(ValueError, match="out of scope") as excinfo:
        await run(INVENTORY, protected, host_factory=factory)
    assert KP_PASSPHRASE not in str(excinfo.value)
    assert hosts
    for host in hosts:
        assert host.ssh_key_pairs == {}
        assert host.remote_files == {}
        assert KP_DIR not in host.directory_stats


async def test_ssh_keypair_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, keypair_deploy, host_factory=kp_seed_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert host.ssh_key_pairs == {}
        assert host.remote_files == {}
        assert KP_DIR not in host.directory_stats
        assert KP_PUB not in host.file_stats


# --- server.etc_hosts --------------------------------------------------------

# The baseline's own operation fixtures (tests/operations/server.etc_hosts/) key
# their entries by this IP; reused verbatim here for parity.
EH_IP = "192.168.1.10"
EH_NAMES = ("db.internal", "db")
EH_PATH = "/etc/hosts"
# The dest-derived spool and the install inner script -- the text inside the
# ``sh -c '...'`` wrapper the install descriptor emits.
EH_SPOOL = _hosts_spool_path(EH_PATH)
EH_SPOOL_DIR = EH_SPOOL.rsplit("/", 1)[0]
EH_INSTALL_INNER = (
    f"mkdir -p /etc && cp {EH_SPOOL} {EH_PATH} && "
    f"chmod 0644 {EH_PATH} && rm -rf {EH_SPOOL_DIR}"
)
# The baseline's own fact fixture (tests/facts/server.EtcHosts/etc_hosts.json):
# comments, tabs, a duplicate IP and a one-token line, reused verbatim.
EH_FIXTURE_OUTPUT = (
    "# This is /etc/hosts\n"
    "\n"
    "127.0.0.1\tlocalhost localhost.localdomain\n"
    "::1\t\tlocalhost # IPv6 loopback\n"
    "192.168.1.10  db.internal\n"
    "192.168.1.10  db   # duplicate IP, extra alias\n"
    "nohostname\n"
    "   \n"
)
EH_FIXTURE_FACT = {
    "127.0.0.1": ["localhost", "localhost.localdomain"],
    "::1": ["localhost"],
    "192.168.1.10": ["db.internal", "db"],
}


async def test_etc_hosts_reads_the_simulated_seam():
    # The seam parses the shared remote_files store directly (the
    # sysctl.SysctlConf pattern), so a simulated install reads back through
    # this fact with no second parsed store to keep in sync.
    host = SimulatedHost(
        name="h",
        remote_files={EH_PATH: EH_FIXTURE_OUTPUT.encode(), "/etc/empty-hosts": b""},
    )
    assert await EtcHosts.process(host) == EH_FIXTURE_FACT
    assert await EtcHosts.process(host, "/etc/empty-hosts") == {}
    assert await EtcHosts.process(host, "/no/such/hosts") == {}


async def test_etc_hosts_gather_fact_forwards_the_path():
    hosts = [
        SimulatedHost(name="web1", remote_files={"/custom/hosts": b"10.0.0.5 db\n"}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, EtcHosts, "/custom/hosts") == {
        "web1": {"10.0.0.5": ["db"]},
        "web2": {},
    }


def test_hosts_content_transform_purity_and_fixpoint():
    # Absent file becomes just the entry; a repeat application is a fixpoint.
    once = _hosts_content(None, EH_IP, EH_NAMES, True)
    assert once == "192.168.1.10 db.internal db\n"
    assert _hosts_content(once, EH_IP, EH_NAMES, True) == once
    # Untouched lines, comments, blank lines and their order survive; the
    # edited line keeps its position mid-file (the baseline's update_entry).
    current = "127.0.0.1 localhost\n192.168.1.10 old.name\n::1 localhost\n"
    updated = _hosts_content(current, EH_IP, EH_NAMES, True)
    assert updated == "127.0.0.1 localhost\n192.168.1.10 db.internal db\n::1 localhost\n"
    assert _hosts_content(updated, EH_IP, EH_NAMES, True) == updated
    content = "# managed\n\n127.0.0.1 localhost\n"
    assert _hosts_content(content, EH_IP, EH_NAMES, True) == (
        f"{content}192.168.1.10 db.internal db\n"
    )
    # A comment on the edited line is dropped (baseline parity); a comment
    # on any other line survives verbatim.
    assert _hosts_content(f"{EH_IP} old # note\n", EH_IP, EH_NAMES, True) == (
        "192.168.1.10 db.internal db\n"
    )
    # CRLF is normalised and a missing trailing newline is restored.
    assert _hosts_content("127.0.0.1 localhost", EH_IP, EH_NAMES, True) == (
        "127.0.0.1 localhost\n192.168.1.10 db.internal db\n"
    )
    assert _hosts_content("127.0.0.1 localhost\r\n", EH_IP, EH_NAMES, True) == (
        "127.0.0.1 localhost\n192.168.1.10 db.internal db\n"
    )


def test_hosts_content_removal_directions():
    current = "127.0.0.1 localhost\n192.168.1.10 db.internal db\n::1 localhost\n"
    # No hostnames: every line for the IP goes, the others stay in order.
    removed = _hosts_content(current, EH_IP, (), False)
    assert removed == "127.0.0.1 localhost\n::1 localhost\n"
    assert _hosts_content(removed, EH_IP, (), False) == removed
    # Named hostnames: only those names drop; the line survives with the rest.
    assert _hosts_content(current, EH_IP, ("db",), False) == (
        "127.0.0.1 localhost\n192.168.1.10 db.internal\n::1 localhost\n"
    )
    # Removing every name on the line removes the line entirely...
    assert _hosts_content(current, EH_IP, EH_NAMES, False) == removed
    # ...and a removal that empties the file yields "" (a legitimate payload).
    assert _hosts_content("192.168.1.10 db.internal db\n", EH_IP, (), False) == ""
    assert _hosts_content(None, EH_IP, (), False) == ""


def test_etc_hosts_upload_command_rendering():
    upload = EtcHostsUploadCommand(content="192.168.1.10 db.internal db\n", dest=EH_SPOOL)
    # The transfer is a non-shell descriptor: its loggable form is __str__,
    # and command_shell never prefixes it with sudo/su -- transfers ride the
    # login user's scp channel regardless of the request's elevation.
    assert str(upload) == f"scp <hosts file> -> {EH_SPOOL}"
    assert command_shell(upload, sudo=True) == f"scp <hosts file> -> {EH_SPOOL}"
    assert command_shell(upload, su=True) == f"scp <hosts file> -> {EH_SPOOL}"
    # The content field is a plain str: hashable and value-equal across the
    # prepare/apply phases (the determinism guard compares descriptors). An
    # empty payload (a removal that empties the file) is legitimate too.
    assert hash(upload) == hash(
        EtcHostsUploadCommand(content="192.168.1.10 db.internal db\n", dest=EH_SPOOL)
    )
    assert str(EtcHostsUploadCommand(content="", dest=EH_SPOOL)) == (
        f"scp <hosts file> -> {EH_SPOOL}"
    )


def test_etc_hosts_install_command_shell_rendering():
    install = EtcHostsInstallCommand(spool=EH_SPOOL, dest=EH_PATH)
    assert install.shell() == f"sh -c {shlex.quote(EH_INSTALL_INNER)}"
    # Sudo elevates the whole sh -c, so every step of the && chain -- cp,
    # chmod and the spool cleanup -- runs as the elevated shell.
    assert command_shell(install, sudo=True) == f"sudo {install.shell()}"
    assert command_shell(install, su=True) == f"su -c {shlex.quote(install.shell())}"
    # Quoting proof: a space in the DIRECTORY (shlex.quote leaves space-free
    # paths bare). Recover the inner script with shlex.split, never a raw
    # substring of the quoted text.
    path = "/etc dir/hosts file"
    spool = _hosts_spool_path(path)
    spool_dir = spool.rsplit("/", 1)[0]
    inner = shlex.split(EtcHostsInstallCommand(spool=spool, dest=path).shell())[2]
    assert inner.startswith("mkdir -p '/etc dir' && ")
    assert inner.endswith(f"&& rm -rf {spool_dir}")


def test_hosts_spool_path_is_dest_derived_and_deterministic():
    # Same dest -> same spool in both phases; different dest -> different
    # spool, so two path-scoped requests never clobber one another's upload.
    assert _hosts_spool_path(EH_PATH) == EH_SPOOL
    assert _hosts_spool_path(EH_PATH) == _hosts_spool_path(EH_PATH)
    assert _hosts_spool_path("/etc/hosts.custom") != EH_SPOOL
    digest = hashlib.sha1(EH_PATH.encode()).hexdigest()[:16]
    assert EH_SPOOL == f"/tmp/reemote-server-etc-hosts-{digest}/hosts"


async def test_etc_hosts_absorbs_unknown_kwargs():
    # ``**kwargs`` mirrors the baseline's global-arguments slot; op() already
    # strips name/sudo/su, the rest is ignored.
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host, op(server.etc_hosts, ip=EH_IP, hostnames=EH_NAMES, future_flag=True)
    )
    assert ctx.changed
    assert commands[0] == EtcHostsUploadCommand(
        content="192.168.1.10 db.internal db\n", dest=EH_SPOOL
    )


async def test_etc_hosts_removal_can_empty_the_file():
    # The only entry goes -> the spool carries "" (a legitimate payload the
    # descriptors never special-case) and the installed file is empty.
    host = SimulatedHost(
        name="h", remote_files={EH_PATH: b"192.168.1.10 db.internal db\n"}
    )
    ctx, commands = await materialize(
        host, op(server.etc_hosts, ip=EH_IP, present=False)
    )
    assert ctx.changed
    assert commands == [
        EtcHostsUploadCommand(content="", dest=EH_SPOOL),
        EtcHostsInstallCommand(spool=EH_SPOOL, dest=EH_PATH),
    ]
    for cmd in commands:
        await send_command(host, cmd)
    assert host.remote_files == {EH_PATH: b""}


async def test_hosts_upload_seam_writes_only_the_spool():
    # The transfer half stores bytes at the spool and touches nothing else.
    host = SimulatedHost(name="h")
    await send_command(
        host,
        EtcHostsUploadCommand(content="192.168.1.10 db.internal db\n", dest=EH_SPOOL),
    )
    assert host.remote_files == {EH_SPOOL: b"192.168.1.10 db.internal db\n"}
    assert EH_PATH not in host.existing_files
    assert host.file_stats == {}


async def test_hosts_install_seam_updates_every_store():
    # send_command must keep remote_files, existing_files and file_stats in
    # lockstep; EtcHosts parses remote_files directly, so no separate parsed
    # store exists to refresh.
    host = SimulatedHost(
        name="h",
        file_stats={EH_PATH: {"user": "root", "group": "root", "mode": 600}},
        remote_files={EH_PATH: b"192.168.1.10 old.name\n"},
    )
    await send_command(
        host,
        EtcHostsUploadCommand(content="192.168.1.10 db.internal db\n", dest=EH_SPOOL),
    )
    await send_command(host, EtcHostsInstallCommand(spool=EH_SPOOL, dest=EH_PATH))
    # The spool is consumed; the dest holds the new bytes.
    assert host.remote_files == {EH_PATH: b"192.168.1.10 db.internal db\n"}
    assert EH_PATH in host.existing_files
    # The chain runs elevated over a root-owned file, so a BusyBox cp that
    # replaces the destination inode and a GNU cp that truncates it in place
    # both leave it root:root; chmod 0644 + size refresh.
    assert host.file_stats[EH_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len("192.168.1.10 db.internal db\n"),
    }
    # The parsed fact reads the installed bytes back -- content-based, so a
    # repeat upload+install never duplicates the entry.
    assert await EtcHosts.process(host) == {EH_IP: ["db.internal", "db"]}
    await send_command(
        host,
        EtcHostsUploadCommand(content="192.168.1.10 db.internal db\n", dest=EH_SPOOL),
    )
    await send_command(host, EtcHostsInstallCommand(spool=EH_SPOOL, dest=EH_PATH))
    assert host.remote_files == {EH_PATH: b"192.168.1.10 db.internal db\n"}
    # Install without its spool changes nothing (the tolerance arm).
    await send_command(host, EtcHostsInstallCommand(spool=EH_SPOOL, dest=EH_PATH))
    assert host.remote_files == {EH_PATH: b"192.168.1.10 db.internal db\n"}


async def test_hosts_install_seam_without_prior_stats_seeds_root_row():
    # Descriptor-only install against a fresh host: a minimal root-owned
    # mode-644 row (the file the elevated cp created).
    host = SimulatedHost(name="h")
    await send_command(
        host,
        EtcHostsUploadCommand(content="192.168.1.10 db.internal db\n", dest=EH_SPOOL),
    )
    await send_command(host, EtcHostsInstallCommand(spool=EH_SPOOL, dest=EH_PATH))
    assert host.file_stats[EH_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len("192.168.1.10 db.internal db\n"),
    }
    assert EH_PATH in host.existing_files


def hosts_deploy(host: Host) -> Generator[OperationRequest]:
    """The example deploy: add the database entry to /etc/hosts (elevated)."""
    yield op(
        server.etc_hosts,
        name="Add the database host entry",
        ip=EH_IP,
        hostnames=EH_NAMES,
        sudo=True,
    )


async def test_etc_hosts_end_to_end_creates_then_noops():
    hosts_by_name: dict[str, Host] = {}

    def factory(entry: dict) -> Host:
        host = SimulatedHost.from_inventory(entry)
        hosts_by_name[entry["host"]] = host
        return host

    plans, report, hosts = await run(INVENTORY, hosts_deploy, host_factory=factory)
    assert [p.changed for p in plans["web1"]] == [True]
    (entry,) = report.log[0:1]
    assert entry.changed
    log = format_log(report, show_commands=True)
    # Two privilege levels in one request: the scp half stays unprivileged
    # even under sudo=True, only the install shell elevates. The hosts text
    # rides the scp payload, so it never appears as a shell command.
    assert f"    $ scp <hosts file> -> {EH_SPOOL}" in log
    install = EtcHostsInstallCommand(spool=EH_SPOOL, dest=EH_PATH)
    assert f"    $ sudo {install.shell()}" in log
    for host in hosts:
        assert host.remote_files[EH_PATH] == b"192.168.1.10 db.internal db\n"
        assert EH_SPOOL not in host.remote_files
    # Reusing the mutated hosts (not a fresh factory) proves the install
    # left every seam coherent: the second run plans nothing.
    plans2, _report2, _hosts2 = await run(
        INVENTORY,
        hosts_deploy,
        host_factory=lambda entry: hosts_by_name[entry["host"]],
    )
    assert [p.changed for p in plans2["web1"]] == [False]


async def test_etc_hosts_repeat_request_is_noop_in_apply():
    def twice(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.etc_hosts,
            name="Add entry first",
            ip=EH_IP,
            hostnames=EH_NAMES,
            sudo=True,
        )
        yield op(
            server.etc_hosts,
            name="Add entry again",
            ip=EH_IP,
            hostnames=EH_NAMES,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], twice)
    # Prepare shares one cache across the two requests and never sends, so
    # both identical requests plan a change...
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    # ...while the per-step cache recreation makes the second a no-op.
    assert [e.changed for e in report.log] == [True, False]
    assert host.remote_files[EH_PATH] == b"192.168.1.10 db.internal db\n"


async def test_etc_hosts_add_then_remove_in_one_deploy():
    # Rewrite the entry, then remove it in the same deploy: the apply-phase
    # per-step cache sees the first install, so the removal empties the
    # file (the "" spool payload) and the spool is consumed.
    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.etc_hosts, name="Add entry", ip=EH_IP, hostnames=EH_NAMES, sudo=True
        )
        yield op(
            server.etc_hosts, name="Remove entry", ip=EH_IP, present=False, sudo=True
        )

    host = SimulatedHost(name="h", remote_files={EH_PATH: b"192.168.1.10 old.name\n"})
    runtimes, plans = await run_prepare([host], deploy)
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    assert [e.changed for e in report.log] == [True, True]
    assert host.remote_files == {EH_PATH: b""}
    assert EH_PATH in host.existing_files


async def test_etc_hosts_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, hosts_deploy, host_factory=SimulatedHost.from_inventory, dry=True
    )
    assert report is None
    for host in hosts:
        assert host.remote_files == {}
        assert host.file_stats == {}


# --- server.fstab ------------------------------------------------------------

# The issue's acceptance call: geerlingguy.swap's central fstab entry,
# ``/swapfile none swap sw 0 0`` -- Ansible mount's ``name: none`` form,
# keyed by device.
FT_PATH = "/etc/fstab"
FT_SPOOL = _fstab_spool_path(FT_PATH)
FT_SPOOL_DIR = FT_SPOOL.rsplit("/", 1)[0]
FT_INSTALL_INNER = (
    f"mkdir -p /etc && cp {FT_SPOOL} {FT_PATH} && "
    f"chmod 0644 {FT_PATH} && rm -rf {FT_SPOOL_DIR}"
)
FT_SWAP_COLS = ("/swapfile", "none", "swap", "sw", "0", "0")
FT_SWAP_KWARGS = {
    "device": "/swapfile",
    "mountpoint": "none",
    "fs_type": "swap",
    "options": ("sw",),
    "dump": 0,
    "passno": 0,
}
FT_SWAP = {
    "device": "/swapfile",
    "mountpoint": "none",
    "fs_type": "swap",
    "options": ("sw",),
    "dump": 0,
    "passno": 0,
}
# A miniature fstab: header comment, the root entry, a tab-separated line,
# the swap entry in its ``none`` form, a commented-out entry (never an
# entry) and a malformed short line (fewer than six columns).
FT_FILE = (
    "# /etc/fstab: static file system information.\n"
    "/dev/mapper/root / ext4 errors=remount-ro 0 1\n"
    "/dev/sda2\t/data\text4\trw,noatime\t0\t2\n"
    "/swapfile none swap sw 0 0\n"
    "# /dev/sdb1 /mnt/usb vfat defaults 0 0\n"
    "malformed line\n"
)
FT_FIXTURE_FACT = {
    "/": {
        "device": "/dev/mapper/root",
        "mountpoint": "/",
        "fs_type": "ext4",
        "options": ("errors=remount-ro",),
        "dump": 0,
        "passno": 1,
    },
    "/data": {
        "device": "/dev/sda2",
        "mountpoint": "/data",
        "fs_type": "ext4",
        "options": ("rw", "noatime"),
        "dump": 0,
        "passno": 2,
    },
    "/swapfile": FT_SWAP,
}


async def test_fstab_reads_the_simulated_seam():
    # The seam parses the shared remote_files store directly (the EtcHosts
    # pattern), so a simulated install reads back through this fact with no
    # second parsed store to keep in sync.
    host = SimulatedHost(
        name="h",
        remote_files={
            FT_PATH: FT_FILE.encode(),
            "/etc/fstab.custom": b"/dev/sdz /z ext4 defaults 0 2\n",
        },
    )
    assert await Fstab.process(host) == FT_FIXTURE_FACT
    assert await Fstab.process(host, "/etc/fstab.custom") == {
        "/z": {
            "device": "/dev/sdz",
            "mountpoint": "/z",
            "fs_type": "ext4",
            "options": ("defaults",),
            "dump": 0,
            "passno": 2,
        }
    }
    assert await Fstab.process(host, "/no/such/fstab") == {}


async def test_fstab_gather_fact_forwards_the_path():
    hosts = [
        SimulatedHost(
            name="web1", remote_files={"/custom/fstab": b"/swapfile none swap sw 0 0\n"}
        ),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, Fstab, "/custom/fstab") == {
        "web1": {"/swapfile": FT_SWAP},
        "web2": {},
    }


def test_fstab_content_transform_purity_and_fixpoint():
    # Absent file becomes just the entry; a repeat application is a fixpoint.
    once = _fstab_content(None, "/swapfile", FT_SWAP_COLS, True)
    assert once == "/swapfile none swap sw 0 0\n"
    assert _fstab_content(once, "/swapfile", FT_SWAP_COLS, True) == once
    # Untouched lines survive verbatim; the edited line keeps its position
    # mid-file (the _hosts_content shape) and rewrites normalize spacing.
    current = (
        "/dev/mapper/root / ext4 errors=remount-ro 0 1\n"
        "/dev/sdb1 /data ext4 defaults 0 2\n"
    )
    updated = _fstab_content(
        current, "/data", ("/dev/sdb1", "/data", "ext4", "rw,noatime", "0", "2"), True
    )
    assert updated == (
        "/dev/mapper/root / ext4 errors=remount-ro 0 1\n"
        "/dev/sdb1 /data ext4 rw,noatime 0 2\n"
    )
    assert _fstab_content(
        updated, "/data", ("/dev/sdb1", "/data", "ext4", "rw,noatime", "0", "2"), True
    ) == updated
    # Appending to a file that ends in comments and blanks keeps them.
    content = "# managed\n\n/dev/mapper/root / ext4 defaults 0 1\n"
    assert _fstab_content(content, "/swapfile", FT_SWAP_COLS, True) == (
        f"{content}/swapfile none swap sw 0 0\n"
    )
    # A comment on the edited line is dropped (the _hosts_content parity),
    # CRLF is normalised and a missing trailing newline is restored.
    assert _fstab_content(
        "/dev/sdb1 /data ext4 defaults 0 2 # old\n",
        "/data",
        ("/dev/sdb1", "/data", "ext4", "rw", "0", "2"),
        True,
    ) == "/dev/sdb1 /data ext4 rw 0 2\n"
    assert _fstab_content("/dev/mapper/root / ext4 defaults 0 1", "/swapfile", FT_SWAP_COLS, True) == (
        "/dev/mapper/root / ext4 defaults 0 1\n/swapfile none swap sw 0 0\n"
    )
    assert _fstab_content("/dev/mapper/root / ext4 defaults 0 1\r\n", "/swapfile", FT_SWAP_COLS, True) == (
        "/dev/mapper/root / ext4 defaults 0 1\n/swapfile none swap sw 0 0\n"
    )
    # Duplicate lines for one key collapse into the single rewritten line.
    dup = "/a /m ext4 defaults 0 0\n/b /m ext4 rw 0 0\n"
    assert _fstab_content(
        dup, "/m", ("/c", "/m", "ext4", "defaults", "0", "0"), True
    ) == "/c /m ext4 defaults 0 0\n"


def test_fstab_content_removal_directions():
    current = (
        "/dev/mapper/root / ext4 errors=remount-ro 0 1\n"
        "/swapfile none swap sw 0 0\n"
    )
    removed = _fstab_content(current, "/swapfile", FT_SWAP_COLS, False)
    assert removed == "/dev/mapper/root / ext4 errors=remount-ro 0 1\n"
    assert _fstab_content(removed, "/swapfile", FT_SWAP_COLS, False) == removed
    # A mount-point key drops regular lines; a swap line is never keyed by
    # its ``none`` mountpoint, so that removal is a no-op on the text.
    assert _fstab_content(current, "/", FT_SWAP_COLS, False) == (
        "/swapfile none swap sw 0 0\n"
    )
    assert _fstab_content(current, "none", FT_SWAP_COLS, False) == current
    # A removal that empties the file yields "" (a legitimate payload).
    assert _fstab_content("/swapfile none swap sw 0 0\n", "/swapfile", FT_SWAP_COLS, False) == ""
    assert _fstab_content(None, "/swapfile", FT_SWAP_COLS, False) == ""


def test_fstab_upload_command_rendering():
    upload = FstabUploadCommand(content="/swapfile none swap sw 0 0\n", dest=FT_SPOOL)
    # The transfer is a non-shell descriptor: its loggable form is __str__,
    # and command_shell never prefixes it with sudo/su -- transfers ride the
    # login user's scp channel regardless of the request's elevation.
    assert str(upload) == f"scp <fstab file> -> {FT_SPOOL}"
    assert command_shell(upload, sudo=True) == f"scp <fstab file> -> {FT_SPOOL}"
    assert command_shell(upload, su=True) == f"scp <fstab file> -> {FT_SPOOL}"
    # The content field is a plain str: hashable and value-equal across the
    # prepare/apply phases. An empty payload (a removal that empties the
    # file) is legitimate too.
    assert hash(upload) == hash(
        FstabUploadCommand(content="/swapfile none swap sw 0 0\n", dest=FT_SPOOL)
    )
    assert str(FstabUploadCommand(content="", dest=FT_SPOOL)) == (
        f"scp <fstab file> -> {FT_SPOOL}"
    )


def test_fstab_install_command_shell_rendering():
    install = FstabInstallCommand(spool=FT_SPOOL, dest=FT_PATH)
    assert install.shell() == f"sh -c {shlex.quote(FT_INSTALL_INNER)}"
    # Sudo elevates the whole sh -c, so every step of the && chain -- cp,
    # chmod and the spool cleanup -- runs as the elevated shell.
    assert command_shell(install, sudo=True) == f"sudo {install.shell()}"
    assert command_shell(install, su=True) == f"su -c {shlex.quote(install.shell())}"
    # Quoting proof: a space in the DIRECTORY (shlex.quote leaves space-free
    # paths bare). Recover the inner script with shlex.split, never a raw
    # substring of the quoted text.
    path = "/etc dir/fstab file"
    spool = _fstab_spool_path(path)
    spool_dir = spool.rsplit("/", 1)[0]
    inner = shlex.split(FstabInstallCommand(spool=spool, dest=path).shell())[2]
    assert inner.startswith("mkdir -p '/etc dir' && ")
    assert inner.endswith(f"&& rm -rf {spool_dir}")


def test_fstab_spool_path_is_dest_derived_and_deterministic():
    # Same dest -> same spool in both phases; different dest -> different
    # spool, so two path-scoped requests never clobber one another's upload.
    assert _fstab_spool_path(FT_PATH) == FT_SPOOL
    assert _fstab_spool_path(FT_PATH) == _fstab_spool_path(FT_PATH)
    assert _fstab_spool_path("/etc/fstab.custom") != FT_SPOOL
    digest = hashlib.sha1(FT_PATH.encode()).hexdigest()[:16]
    assert FT_SPOOL == f"/tmp/reemote-server-fstab-{digest}/fstab"


async def test_fstab_content_noop_when_transform_is_a_fixpoint():
    # A negative passno column parses as None (the isdigit guard), so the
    # fact stage wants a change against a request spelling -1 -- but the
    # rendered line equals the file's own text, so the content guard no-ops
    # instead of spooling an identical file.
    host = SimulatedHost(
        name="h", remote_files={FT_PATH: b"/dev/x /x ext4 defaults 0 -1\n"}
    )
    ctx, commands = await materialize(
        host,
        op(
            server.fstab,
            device="/dev/x",
            mountpoint="/x",
            fs_type="ext4",
            options=("defaults",),
            dump=0,
            passno=-1,
        ),
    )
    assert not ctx.changed
    assert ctx.reason == "/x entry already written in /etc/fstab"
    assert commands == []


async def test_fstab_upload_seam_writes_only_the_spool():
    # The transfer half stores bytes at the spool and touches nothing else.
    host = SimulatedHost(name="h")
    await send_command(
        host,
        FstabUploadCommand(content="/swapfile none swap sw 0 0\n", dest=FT_SPOOL),
    )
    assert host.remote_files == {FT_SPOOL: b"/swapfile none swap sw 0 0\n"}
    assert FT_PATH not in host.existing_files
    assert host.file_stats == {}


async def test_fstab_install_seam_updates_every_store():
    # send_command must keep remote_files, existing_files and file_stats in
    # lockstep; Fstab parses remote_files directly, so no separate parsed
    # store exists to refresh.
    host = SimulatedHost(
        name="h",
        file_stats={FT_PATH: {"user": "root", "group": "root", "mode": 600}},
        remote_files={FT_PATH: b"/swapfile none swap sw,noauto 0 0\n"},
    )
    await send_command(
        host,
        FstabUploadCommand(content="/swapfile none swap sw 0 0\n", dest=FT_SPOOL),
    )
    await send_command(host, FstabInstallCommand(spool=FT_SPOOL, dest=FT_PATH))
    # The spool is consumed; the dest holds the new bytes.
    assert host.remote_files == {FT_PATH: b"/swapfile none swap sw 0 0\n"}
    assert FT_PATH in host.existing_files
    # The chain runs elevated over a root-owned file, so a BusyBox cp that
    # replaces the destination inode and a GNU cp that truncates it in place
    # both leave it root:root; chmod 0644 + size refresh.
    assert host.file_stats[FT_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len("/swapfile none swap sw 0 0\n"),
    }
    # The parsed fact reads the installed bytes back -- content-based, so a
    # repeat upload+install never duplicates the entry.
    assert await Fstab.process(host) == {"/swapfile": FT_SWAP}
    await send_command(
        host,
        FstabUploadCommand(content="/swapfile none swap sw 0 0\n", dest=FT_SPOOL),
    )
    await send_command(host, FstabInstallCommand(spool=FT_SPOOL, dest=FT_PATH))
    assert host.remote_files == {FT_PATH: b"/swapfile none swap sw 0 0\n"}
    # Install without its spool changes nothing (the tolerance arm).
    await send_command(host, FstabInstallCommand(spool=FT_SPOOL, dest=FT_PATH))
    assert host.remote_files == {FT_PATH: b"/swapfile none swap sw 0 0\n"}


async def test_fstab_install_seam_without_prior_stats_seeds_root_row():
    # Descriptor-only install against a fresh host: a minimal root-owned
    # mode-644 row (the file the elevated cp created).
    host = SimulatedHost(name="h")
    await send_command(
        host,
        FstabUploadCommand(content="/swapfile none swap sw 0 0\n", dest=FT_SPOOL),
    )
    await send_command(host, FstabInstallCommand(spool=FT_SPOOL, dest=FT_PATH))
    assert host.file_stats[FT_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len("/swapfile none swap sw 0 0\n"),
    }
    assert FT_PATH in host.existing_files


def fstab_deploy(host: Host) -> Generator[OperationRequest]:
    """The example deploy: persist the swap entry in /etc/fstab (elevated)."""
    yield op(
        server.fstab,
        name="Persist the swap file",
        sudo=True,
        **FT_SWAP_KWARGS,
    )


async def test_fstab_end_to_end_creates_then_noops():
    hosts_by_name: dict[str, Host] = {}

    def factory(entry: dict) -> Host:
        host = SimulatedHost.from_inventory(entry)
        hosts_by_name[entry["host"]] = host
        return host

    plans, report, hosts = await run(INVENTORY, fstab_deploy, host_factory=factory)
    assert [p.changed for p in plans["web1"]] == [True]
    (entry,) = report.log[0:1]
    assert entry.changed
    log = format_log(report, show_commands=True)
    # Two privilege levels in one request: the scp half stays unprivileged
    # even under sudo=True, only the install shell elevates. The fstab text
    # rides the scp payload, so it never appears as a shell command.
    assert f"    $ scp <fstab file> -> {FT_SPOOL}" in log
    install = FstabInstallCommand(spool=FT_SPOOL, dest=FT_PATH)
    assert f"    $ sudo {install.shell()}" in log
    for host in hosts:
        assert host.remote_files[FT_PATH] == b"/swapfile none swap sw 0 0\n"
        assert FT_SPOOL not in host.remote_files
    # Reusing the mutated hosts (not a fresh factory) proves the install
    # left every seam coherent: the second run plans nothing.
    plans2, _report2, _hosts2 = await run(
        INVENTORY,
        fstab_deploy,
        host_factory=lambda entry: hosts_by_name[entry["host"]],
    )
    assert [p.changed for p in plans2["web1"]] == [False]


async def test_fstab_repeat_request_is_noop_in_apply():
    def twice(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.fstab,
            name="Add entry first",
            sudo=True,
            **FT_SWAP_KWARGS,
        )
        yield op(
            server.fstab,
            name="Add entry again",
            sudo=True,
            **FT_SWAP_KWARGS,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], twice)
    # Prepare shares one cache across the two requests and never sends, so
    # both identical requests plan a change...
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    # ...while the per-step cache recreation makes the second a no-op.
    assert [e.changed for e in report.log] == [True, False]
    assert host.remote_files[FT_PATH] == b"/swapfile none swap sw 0 0\n"


async def test_fstab_add_then_remove_in_one_deploy():
    # Append the swap entry, then remove it in the same deploy: prepare
    # shares one fact cache, so against the pre-add snapshot the removal
    # plans nothing -- while the apply phase's per-step cache sees the
    # entry the first step wrote and removes it again, leaving the root
    # entry untouched.
    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.fstab, name="Add entry", sudo=True, **FT_SWAP_KWARGS
        )
        yield op(
            server.fstab,
            name="Remove entry",
            device="/swapfile",
            present=False,
            sudo=True,
        )

    host = SimulatedHost(
        name="h",
        remote_files={FT_PATH: b"/dev/mapper/root / ext4 errors=remount-ro 0 1\n"},
    )
    runtimes, plans = await run_prepare([host], deploy)
    assert [p.changed for p in plans["h"]] == [True, False]
    report = await run_apply(runtimes, plans=plans)
    assert [e.changed for e in report.log] == [True, True]
    assert host.remote_files == {
        FT_PATH: b"/dev/mapper/root / ext4 errors=remount-ro 0 1\n"
    }
    assert FT_SPOOL not in host.remote_files


async def test_fstab_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, fstab_deploy, host_factory=SimulatedHost.from_inventory, dry=True
    )
    assert report is None
    for host in hosts:
        assert host.remote_files == {}
        assert host.file_stats == {}


# --- server.locale -----------------------------------------------------------

LG_PATH = "/etc/locale.gen"
LG_LOCALE = "fr_FR.UTF-8"
LG_SPOOL = _locale_spool_path(LG_PATH)
LG_SPOOL_DIR = LG_SPOOL.rsplit("/", 1)[0]
LG_INSTALL_INNER = (
    f"mkdir -p /etc && cp {LG_SPOOL} {LG_PATH} && "
    f"chmod 0644 {LG_PATH} && rm -rf {LG_SPOOL_DIR}"
)
# A miniature locale.gen: header comment, an unrelated commented definition,
# an uncommented one, the commented target and a near-miss @euro variant the
# whitespace-anchored pattern must not match.
LG_FILE = (
    "# This file lists locales that you wish to have built.\n"
    "# en_US.UTF-8 UTF-8\n"
    "de_DE.UTF-8 UTF-8\n"
    "# fr_FR.UTF-8 UTF-8\n"
    "# fr_FR.UTF-8@euro UTF-8\n"
)
LG_ENABLED_FILE = LG_FILE.replace("# fr_FR.UTF-8 UTF-8", "fr_FR.UTF-8 UTF-8")


def test_locale_edit_enable_purity_and_fixpoint():
    new = _locale_edit(LG_FILE, LG_LOCALE, True)
    assert new == LG_ENABLED_FILE
    # Idempotent, and every other line (header, other definitions, the
    # @euro near-miss) survives in order with the trailing newline.
    assert _locale_edit(new, LG_LOCALE, True) == new


def test_locale_edit_enable_strips_every_comment_marker():
    # The baseline's str.replace verbatim: a doubly commented line is fully
    # enabled in one edit, not just unpeeled one layer.
    assert _locale_edit("# # fr_FR.UTF-8 UTF-8\n", LG_LOCALE, True) == (
        "fr_FR.UTF-8 UTF-8\n"
    )


def test_locale_edit_disable_and_fixpoint_guard():
    off = _locale_edit(LG_ENABLED_FILE, LG_LOCALE, False)
    assert off == LG_FILE
    # The guard the baseline's unconditional prepend lacks: an already commented
    # line is never double-commented, so the transform is a fixpoint.
    assert _locale_edit(off, LG_LOCALE, False) == off


def test_locale_edit_preserves_trailing_newline_state():
    assert _locale_edit("# fr_FR.UTF-8 UTF-8", LG_LOCALE, True) == "fr_FR.UTF-8 UTF-8"
    assert _locale_edit("# fr_FR.UTF-8 UTF-8\n", LG_LOCALE, True) == (
        "fr_FR.UTF-8 UTF-8\n"
    )


def test_locale_edit_raises_on_zero_and_multiple_matches():
    # The baseline's verbatim messages, including the absent file (None content
    # -- a RHEL-family host with no /etc/locale.gen at all).
    with pytest.raises(OperationError, match="not found in /etc/locale.gen"):
        _locale_edit("# en_US.UTF-8 UTF-8\n", LG_LOCALE, True)
    with pytest.raises(OperationError, match="not found in /etc/locale.gen"):
        _locale_edit(None, LG_LOCALE, True)
    with pytest.raises(OperationError, match="Multiple locales matches"):
        _locale_edit("# fr_FR.UTF-8 UTF-8\nfr_FR.UTF-8 UTF-8\n", LG_LOCALE, True)


def test_locale_edit_escapes_the_locale_literally():
    # The baseline interpolates the locale raw into its grep pattern, so the dot
    # in fr_FR.UTF-8 would match any character; re.escape hardens that.
    with pytest.raises(OperationError, match="not found"):
        _locale_edit("# fr_FRXUTF-8 UTF-8\n", LG_LOCALE, True)


def test_locale_upload_command_rendering():
    upload = LocaleUploadCommand(content=LG_ENABLED_FILE, dest=LG_SPOOL)
    # A transfer has no shell(): command_shell falls back to __str__ and
    # never prefixes it with sudo -- the scp rides the login user even
    # under sudo=True (the family's two privilege levels).
    assert str(upload) == f"scp <locale.gen> -> {LG_SPOOL}"
    assert command_shell(upload, sudo=True) == f"scp <locale.gen> -> {LG_SPOOL}"
    assert command_shell(upload, su=True) == f"scp <locale.gen> -> {LG_SPOOL}"
    # The content field is a plain str: hashable and value-equal across the
    # prepare/apply phases (the determinism guard compares descriptors).
    assert hash(upload) == hash(
        LocaleUploadCommand(content=LG_ENABLED_FILE, dest=LG_SPOOL)
    )


def test_locale_install_command_shell_rendering():
    install = LocaleInstallCommand(spool=LG_SPOOL, dest=LG_PATH)
    assert install.shell() == f"sh -c {shlex.quote(LG_INSTALL_INNER)}"
    # Sudo elevates the whole sh -c, so every step of the && chain -- cp,
    # chmod and the spool cleanup -- runs as the elevated shell.
    assert command_shell(install, sudo=True) == f"sudo {install.shell()}"
    assert command_shell(install, su=True) == f"su -c {shlex.quote(install.shell())}"
    # Quoting proof: a space in the DIRECTORY (shlex.quote leaves space-free
    # paths bare). Recover the inner script with shlex.split, never a raw
    # substring of the quoted text.
    path = "/etc dir/locale gen"
    spool = _locale_spool_path(path)
    spool_dir = spool.rsplit("/", 1)[0]
    inner = shlex.split(LocaleInstallCommand(spool=spool, dest=path).shell())[2]
    assert inner.startswith("mkdir -p '/etc dir' && ")
    assert inner.endswith(f"&& rm -rf {spool_dir}")


def test_locale_gen_command_rendering():
    gen = LocaleGenCommand(locale=LG_LOCALE, present=True)
    # The constant rendering: locale-gen rebuilds the archive from every
    # uncommented definition, so the fields never reach the shell.
    assert gen.shell() == "locale-gen"
    assert command_shell(gen, sudo=True) == "sudo locale-gen"
    assert command_shell(gen, su=True) == f"su -c {shlex.quote('locale-gen')}"
    assert hash(gen) == hash(LocaleGenCommand(locale=LG_LOCALE, present=True))


def test_locale_spool_path_is_dest_derived_and_deterministic():
    # Same dest -> same spool in both phases; different dest -> different
    # spool, and the name keeps the family prefix.
    assert _locale_spool_path(LG_PATH) == LG_SPOOL
    assert _locale_spool_path(LG_PATH) == _locale_spool_path(LG_PATH)
    assert _locale_spool_path("/etc/locale.gen.custom") != LG_SPOOL
    digest = hashlib.sha1(LG_PATH.encode()).hexdigest()[:16]
    assert LG_SPOOL == f"/tmp/reemote-server-locale-{digest}/locale"


async def test_locale_upload_seam_writes_only_the_spool():
    host = SimulatedHost(name="h")
    await send_command(host, LocaleUploadCommand(content=LG_ENABLED_FILE, dest=LG_SPOOL))
    assert host.remote_files == {LG_SPOOL: LG_ENABLED_FILE.encode()}
    assert LG_PATH not in host.existing_files
    assert LG_PATH not in host.file_stats


async def test_locale_install_seam_moves_spool_and_refreshes_stats():
    host = SimulatedHost(
        name="h",
        file_stats={LG_PATH: {"user": "root", "group": "root", "mode": 600}},
    )
    await send_command(host, LocaleUploadCommand(content=LG_FILE, dest=LG_SPOOL))
    await send_command(host, LocaleInstallCommand(spool=LG_SPOOL, dest=LG_PATH))
    # The spool is consumed; the dest holds the new bytes.
    assert host.remote_files == {LG_PATH: LG_FILE.encode()}
    assert LG_PATH in host.existing_files
    # The chain runs elevated over a root-owned file, so a BusyBox cp that
    # replaces the destination inode and a GNU cp that truncates it in place
    # both leave it root:root; chmod 0644 + size refresh.
    assert host.file_stats[LG_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(LG_FILE.encode()),
    }
    # Install without its spool changes nothing (the tolerance arm).
    await send_command(host, LocaleInstallCommand(spool=LG_SPOOL, dest=LG_PATH))
    assert host.remote_files == {LG_PATH: LG_FILE.encode()}


async def test_locale_gen_seam_flips_the_locales_listing():
    host = SimulatedHost(name="h", locales=["C.UTF-8"])
    await send_command(host, LocaleGenCommand(locale=LG_LOCALE, present=True))
    assert host.locales == ["C.UTF-8", LG_LOCALE]
    # Content-based: a repeat regeneration never duplicates the name.
    await send_command(host, LocaleGenCommand(locale=LG_LOCALE, present=True))
    assert host.locales == ["C.UTF-8", LG_LOCALE]
    await send_command(host, LocaleGenCommand(locale=LG_LOCALE, present=False))
    assert host.locales == ["C.UTF-8"]


def locale_deploy(host: Host) -> Generator[OperationRequest]:
    """The example deploy: enable one locale (elevated)."""
    yield op(server.locale, name="Enable French", locale=LG_LOCALE, sudo=True)


def locale_seed_factory(entry: dict) -> Host:
    """A SimulatedHost with a Debian-style locale.gen and no French yet."""
    host = SimulatedHost.from_inventory(entry)
    host.locales = ["C.UTF-8"]
    host.remote_files = {LG_PATH: LG_FILE.encode()}
    return host


async def test_locale_runs_across_hosts_in_lockstep():
    hosts_by_name: dict[str, Host] = {}

    def factory(entry: dict) -> Host:
        host = locale_seed_factory(entry)
        hosts_by_name[entry["host"]] = host
        return host

    plans, report, hosts = await run(INVENTORY, locale_deploy, host_factory=factory)
    assert [p.changed for p in plans["web1"]] == [True]
    assert [p.changed for p in plans["web2"]] == [True]
    assert report is not None
    assert [e.name for e in report.log] == ["Enable French", "Enable French"]
    log = format_log(report, show_commands=True)
    # Two privilege levels in one request, one of each per host: the scp
    # half stays unprivileged even under sudo=True, only the install shell
    # and the regeneration elevate. The file text rides the scp payload,
    # so it never appears in the shell log.
    assert log.count(f"    $ scp <locale.gen> -> {LG_SPOOL}") == 2
    install = LocaleInstallCommand(spool=LG_SPOOL, dest=LG_PATH)
    assert log.count(f"    $ sudo {install.shell()}") == 2
    assert log.count("$ sudo locale-gen") == 2
    for host in hosts:
        assert host.locales == ["C.UTF-8", LG_LOCALE]
        assert host.remote_files[LG_PATH] == LG_ENABLED_FILE.encode()
        assert LG_SPOOL not in host.remote_files
    # Reusing the mutated hosts (not a fresh factory) proves the install
    # left every seam coherent: the second run plans nothing.
    plans2, _report2, _hosts2 = await run(
        INVENTORY,
        locale_deploy,
        host_factory=lambda entry: hosts_by_name[entry["host"]],
    )
    assert [p.changed for p in plans2["web1"]] == [False]
    assert [p.changed for p in plans2["web2"]] == [False]


async def test_locale_repeat_request_is_noop_in_apply():
    def twice(host: Host) -> Generator[OperationRequest]:
        yield op(server.locale, name="Enable first", locale=LG_LOCALE, sudo=True)
        yield op(server.locale, name="Enable again", locale=LG_LOCALE, sudo=True)

    host = locale_seed_factory({"host": "h", "family": "Ubuntu", "connection": {}})
    runtimes, plans = await run_prepare([host], twice)
    # Prepare shares one cache across the two requests and never sends, so
    # both identical requests plan a change...
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    # ...while the per-step cache recreation makes the second a no-op.
    assert [e.changed for e in report.log] == [True, False]
    assert host.locales == ["C.UTF-8", LG_LOCALE]


async def test_locale_enable_then_disable_in_one_deploy():
    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(server.locale, name="Enable", locale=LG_LOCALE, sudo=True)
        yield op(
            server.locale, name="Disable", locale=LG_LOCALE, present=False, sudo=True
        )

    host = locale_seed_factory({"host": "h", "family": "Ubuntu", "connection": {}})
    runtimes, plans = await run_prepare([host], deploy)
    # Prepare shares one cache and never sends, so the disable still sees
    # the pre-enable Locales listing and plans "already disabled"...
    assert [p.changed for p in plans["h"]] == [True, False]
    report = await run_apply(runtimes, plans=plans)
    # ...while apply's per-step cache sees the enable's mutation and really
    # round-trips: the disable comments the line the enable just
    # uncommented, restoring the original text byte for byte.
    assert [e.changed for e in report.log] == [True, True]
    assert host.locales == ["C.UTF-8"]
    assert host.remote_files[LG_PATH] == LG_FILE.encode()
    assert LG_SPOOL not in host.remote_files


async def test_locale_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, locale_deploy, host_factory=locale_seed_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert host.locales == ["C.UTF-8"]
        assert host.remote_files == {LG_PATH: LG_FILE.encode()}
        assert LG_PATH not in host.file_stats


# --- server.security_limit ---------------------------------------------------

# The baseline's documented example ("Set nofile limit for all users") supplies
# these fields; its own operation fixture appends root/hard/memlock/unlimited.
SL_DOMAIN = "*"
SL_TYPE = "soft"
SL_ITEM = "nofile"
SL_VALUE = 1024
SL_PATH = "/etc/security/limits.conf"
# The dest-derived spool and the install inner script -- the text inside the
# ``sh -c '...'`` wrapper the install descriptor emits.
SL_SPOOL = _security_limit_spool_path(SL_PATH)
SL_SPOOL_DIR = SL_SPOOL.rsplit("/", 1)[0]
SL_INSTALL_INNER = (
    f"mkdir -p /etc/security && cp {SL_SPOOL} {SL_PATH} && "
    f"chmod 0644 {SL_PATH} && rm -rf {SL_SPOOL_DIR}"
)
# A stock limits.conf: header comment plus a hard limit that never matches
# the anchored soft/nofile/* pattern, so the desired line appends.
SL_FILE = "# /etc/security/limits.conf\nroot hard nofile 65535\n"
SL_LINE = "*\tsoft\tnofile\t1024\n"
SL_DESIRED = SL_FILE + SL_LINE


def test_security_limit_edit_matches_the_baseline_memlock_fixture():
    # The baseline's own operation fixture: domain root, type hard, item memlock,
    # value "unlimited" (a string, as in the fixture), no matching line ->
    # the tab-formatted append. An absent file (None) reads as empty too.
    assert _security_limit_edit("", "root", "hard", "memlock", "unlimited") == (
        "root\thard\tmemlock\tunlimited\n"
    )
    assert _security_limit_edit(None, SL_DOMAIN, SL_TYPE, SL_ITEM, SL_VALUE) == SL_LINE


def test_security_limit_edit_appends_when_nothing_matches():
    assert _security_limit_edit(SL_FILE, SL_DOMAIN, SL_TYPE, SL_ITEM, SL_VALUE) == (
        SL_DESIRED
    )
    # Untouched lines, comments and their order survive; a repeat
    # application is a fixpoint.
    assert _security_limit_edit(SL_DESIRED, SL_DOMAIN, SL_TYPE, SL_ITEM, SL_VALUE) == (
        SL_DESIRED
    )


def test_security_limit_edit_normalizes_stale_and_valueless_lines():
    # The value is NOT part of the pattern (baseline parity): a stale value
    # line MATCHES and is replaced wholesale, not kept beside an append...
    assert _security_limit_edit(
        "* soft nofile 65535\n", SL_DOMAIN, SL_TYPE, SL_ITEM, SL_VALUE
    ) == SL_LINE
    # ...and the ``.*$`` tail means a line without a value still matches.
    assert _security_limit_edit(
        "*   soft\tnofile\n", SL_DOMAIN, SL_TYPE, SL_ITEM, SL_VALUE
    ) == SL_LINE
    # The baseline's sed replaces ALL matching lines, not just the first.
    current = "* soft nofile 65535\n*\tsoft\tnofile\t999\n"
    assert _security_limit_edit(current, SL_DOMAIN, SL_TYPE, SL_ITEM, SL_VALUE) == (
        "*\tsoft\tnofile\t1024\n*\tsoft\tnofile\t1024\n"
    )


def test_security_limit_edit_anchor_and_escape_boundaries():
    # The anchored pattern does not match a commented-out line; the baseline
    # appends beside it.
    assert _security_limit_edit(
        "# * soft nofile 1024\n", SL_DOMAIN, SL_TYPE, SL_ITEM, SL_VALUE
    ) == ("# * soft nofile 1024\n" + SL_LINE)
    # The domain is part of the pattern: another domain's line survives.
    assert _security_limit_edit(
        "root\tsoft\tnofile\t1024\n", SL_DOMAIN, SL_TYPE, SL_ITEM, SL_VALUE
    ) == ("root\tsoft\tnofile\t1024\n" + SL_LINE)
    # The baseline's ``.*$`` tail: an item prefix (nofilex) matches too.
    assert _security_limit_edit(
        "* soft nofilex 5\n", SL_DOMAIN, SL_TYPE, SL_ITEM, SL_VALUE
    ) == SL_LINE
    # The documented hardening: re.escape keeps the ``*`` domain literal,
    # where the baseline's raw BRE interpolation makes it a quantifier -- the
    # near-miss line survives and the exact line appends.
    assert _security_limit_edit(
        ". soft nofile 5\n", SL_DOMAIN, SL_TYPE, SL_ITEM, SL_VALUE
    ) == (". soft nofile 5\n" + SL_LINE)


def test_security_limit_edit_fixpoint_and_trailing_newline():
    # The result always ends in one trailing newline, so a file missing its
    # final newline is rewritten once even when the line itself is correct.
    once = _security_limit_edit(
        SL_DESIRED.rstrip("\n"), SL_DOMAIN, SL_TYPE, SL_ITEM, SL_VALUE
    )
    assert once == SL_DESIRED
    assert _security_limit_edit(once, SL_DOMAIN, SL_TYPE, SL_ITEM, SL_VALUE) == once


def test_security_limit_upload_command_rendering():
    upload = SecurityLimitUploadCommand(content=SL_DESIRED, dest=SL_SPOOL)
    # The transfer is a non-shell descriptor: its loggable form is __str__,
    # and command_shell never prefixes it with sudo/su -- transfers ride the
    # login user's scp channel regardless of the request's elevation.
    assert str(upload) == f"scp <limits.conf> -> {SL_SPOOL}"
    assert command_shell(upload, sudo=True) == f"scp <limits.conf> -> {SL_SPOOL}"
    assert command_shell(upload, su=True) == f"scp <limits.conf> -> {SL_SPOOL}"
    # The content field is a plain str: hashable and value-equal across the
    # prepare/apply phases (the determinism guard compares descriptors).
    assert hash(upload) == hash(SecurityLimitUploadCommand(content=SL_DESIRED, dest=SL_SPOOL))


def test_security_limit_install_command_shell_rendering():
    install = SecurityLimitInstallCommand(spool=SL_SPOOL, dest=SL_PATH)
    assert install.shell() == f"sh -c {shlex.quote(SL_INSTALL_INNER)}"
    # Sudo elevates the whole sh -c, so every step of the && chain -- cp,
    # chmod and the spool cleanup -- runs as the elevated shell.
    assert command_shell(install, sudo=True) == f"sudo {install.shell()}"
    assert command_shell(install, su=True) == f"su -c {shlex.quote(install.shell())}"
    # Quoting proof: a space in the DIRECTORY (shlex.quote leaves space-free
    # paths bare). Recover the inner script with shlex.split, never a raw
    # substring of the quoted text.
    path = "/etc dir/limits conf"
    spool = _security_limit_spool_path(path)
    spool_dir = spool.rsplit("/", 1)[0]
    inner = shlex.split(SecurityLimitInstallCommand(spool=spool, dest=path).shell())[2]
    assert inner.startswith("mkdir -p '/etc dir' && ")
    assert inner.endswith(f"&& rm -rf {spool_dir}")


def test_security_limit_spool_path_is_dest_derived_and_deterministic():
    # Same dest -> same spool in both phases; different dest -> different
    # spool, and the name keeps the family prefix.
    assert _security_limit_spool_path(SL_PATH) == SL_SPOOL
    assert _security_limit_spool_path(SL_PATH) == _security_limit_spool_path(SL_PATH)
    assert _security_limit_spool_path("/etc/security/limits.conf.custom") != SL_SPOOL
    digest = hashlib.sha1(SL_PATH.encode()).hexdigest()[:16]
    assert SL_SPOOL == f"/tmp/reemote-server-security-limit-{digest}/security-limit"


async def test_security_limit_absorbs_unknown_kwargs():
    # ``**kwargs`` mirrors the baseline's global-arguments slot; op() already
    # strips name/sudo/su, the rest is ignored.
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host,
        op(
            server.security_limit,
            domain=SL_DOMAIN,
            limit_type=SL_TYPE,
            item=SL_ITEM,
            value=SL_VALUE,
            future_flag=True,
        ),
    )
    assert ctx.changed
    assert commands[0] == SecurityLimitUploadCommand(content=SL_LINE, dest=SL_SPOOL)


async def test_security_limit_reads_the_fact_over_the_real_transport():
    # The seam short-circuit means the rest of the suite never executes the
    # marker parse: feed the real test -e/marker/cat stdout through a canned
    # host and assert the operation reads exactly AuthorizedKeysFile's
    # command for the fixed limits path.
    host = CannedShellHost(f"{AuthorizedKeysFile.MARKER}\n{SL_FILE}")
    ctx, commands = await materialize(
        host,
        op(
            server.security_limit,
            domain=SL_DOMAIN,
            limit_type=SL_TYPE,
            item=SL_ITEM,
            value=SL_VALUE,
        ),
    )
    assert ctx.changed
    assert commands[0] == SecurityLimitUploadCommand(content=SL_DESIRED, dest=SL_SPOOL)
    assert host.shells == [AuthorizedKeysFile.command(SL_PATH)]
    # No marker on stdout: the file is absent (None), so the line is created.
    absent = CannedShellHost("")
    ctx2, commands2 = await materialize(
        absent,
        op(
            server.security_limit,
            domain=SL_DOMAIN,
            limit_type=SL_TYPE,
            item=SL_ITEM,
            value=SL_VALUE,
        ),
    )
    assert ctx2.changed
    assert commands2[0] == SecurityLimitUploadCommand(content=SL_LINE, dest=SL_SPOOL)


async def test_security_limit_upload_seam_writes_only_the_spool():
    host = SimulatedHost(name="h")
    await send_command(
        host, SecurityLimitUploadCommand(content=SL_DESIRED, dest=SL_SPOOL)
    )
    assert host.remote_files == {SL_SPOOL: SL_DESIRED.encode()}
    assert SL_PATH not in host.existing_files
    assert SL_PATH not in host.file_stats


async def test_security_limit_install_seam_moves_spool_and_refreshes_stats():
    host = SimulatedHost(
        name="h",
        file_stats={SL_PATH: {"user": "root", "group": "root", "mode": 600}},
        remote_files={SL_PATH: SL_FILE.encode()},
    )
    await send_command(
        host, SecurityLimitUploadCommand(content=SL_DESIRED, dest=SL_SPOOL)
    )
    await send_command(host, SecurityLimitInstallCommand(spool=SL_SPOOL, dest=SL_PATH))
    # The spool is consumed; the dest holds the new bytes.
    assert host.remote_files == {SL_PATH: SL_DESIRED.encode()}
    assert SL_PATH in host.existing_files
    # The chain runs elevated over a root-owned file, so a BusyBox cp that
    # replaces the destination inode and a GNU cp that truncates it in place
    # both leave it root:root; chmod 0644 + size refresh.
    assert host.file_stats[SL_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(SL_DESIRED.encode()),
    }
    # Content-based: a repeat upload+install never duplicates the line.
    await send_command(
        host, SecurityLimitUploadCommand(content=SL_DESIRED, dest=SL_SPOOL)
    )
    await send_command(host, SecurityLimitInstallCommand(spool=SL_SPOOL, dest=SL_PATH))
    assert host.remote_files == {SL_PATH: SL_DESIRED.encode()}
    # Install without its spool changes nothing (the tolerance arm).
    await send_command(host, SecurityLimitInstallCommand(spool=SL_SPOOL, dest=SL_PATH))
    assert host.remote_files == {SL_PATH: SL_DESIRED.encode()}


async def test_security_limit_install_seam_without_prior_stats_seeds_root_row():
    # Descriptor-only install against a fresh host: a minimal root-owned
    # mode-644 row (the file the elevated cp created).
    host = SimulatedHost(name="h")
    await send_command(host, SecurityLimitUploadCommand(content=SL_LINE, dest=SL_SPOOL))
    await send_command(host, SecurityLimitInstallCommand(spool=SL_SPOOL, dest=SL_PATH))
    assert host.file_stats[SL_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(SL_LINE.encode()),
    }
    assert SL_PATH in host.existing_files


def security_limit_deploy(host: Host) -> Generator[OperationRequest]:
    """The example deploy: set the nofile limit for all users (elevated)."""
    yield op(
        server.security_limit,
        name="Set nofile limit for all users",
        domain=SL_DOMAIN,
        limit_type=SL_TYPE,
        item=SL_ITEM,
        value=SL_VALUE,
        sudo=True,
    )


def security_limit_seed_factory(entry: dict) -> Host:
    """A SimulatedHost with a stock limits.conf and no wildcard limit yet."""
    host = SimulatedHost.from_inventory(entry)
    host.remote_files = {SL_PATH: SL_FILE.encode()}
    return host


async def test_security_limit_runs_across_hosts_in_lockstep():
    hosts_by_name: dict[str, Host] = {}

    def factory(entry: dict) -> Host:
        host = security_limit_seed_factory(entry)
        hosts_by_name[entry["host"]] = host
        return host

    plans, report, hosts = await run(
        INVENTORY, security_limit_deploy, host_factory=factory
    )
    assert [p.changed for p in plans["web1"]] == [True]
    assert [p.changed for p in plans["web2"]] == [True]
    assert report is not None
    assert [e.name for e in report.log] == [
        "Set nofile limit for all users",
        "Set nofile limit for all users",
    ]
    log = format_log(report, show_commands=True)
    # Two privilege levels in one request, one of each per host: the scp
    # half stays unprivileged even under sudo=True, only the install shell
    # elevates. The file text rides the scp payload, so it never appears in
    # the shell log.
    assert log.count(f"    $ scp <limits.conf> -> {SL_SPOOL}") == 2
    install = SecurityLimitInstallCommand(spool=SL_SPOOL, dest=SL_PATH)
    assert log.count(f"    $ sudo {install.shell()}") == 2
    for host in hosts:
        assert host.remote_files[SL_PATH] == SL_DESIRED.encode()
        assert SL_SPOOL not in host.remote_files
    # Reusing the mutated hosts (not a fresh factory) proves the install
    # left every seam coherent: the second run plans nothing.
    plans2, _report2, _hosts2 = await run(
        INVENTORY,
        security_limit_deploy,
        host_factory=lambda entry: hosts_by_name[entry["host"]],
    )
    assert [p.changed for p in plans2["web1"]] == [False]
    assert [p.changed for p in plans2["web2"]] == [False]


async def test_security_limit_repeat_request_is_noop_in_apply():
    def twice(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.security_limit,
            name="Set first",
            domain=SL_DOMAIN,
            limit_type=SL_TYPE,
            item=SL_ITEM,
            value=SL_VALUE,
            sudo=True,
        )
        yield op(
            server.security_limit,
            name="Set again",
            domain=SL_DOMAIN,
            limit_type=SL_TYPE,
            item=SL_ITEM,
            value=SL_VALUE,
            sudo=True,
        )

    host = security_limit_seed_factory({"host": "h", "family": "Ubuntu", "connection": {}})
    runtimes, plans = await run_prepare([host], twice)
    # Prepare shares one cache across the two requests and never sends, so
    # both identical requests plan a change...
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    # ...while the per-step cache recreation makes the second a no-op.
    assert [e.changed for e in report.log] == [True, False]
    assert host.remote_files[SL_PATH] == SL_DESIRED.encode()


async def test_security_limit_set_then_change_value_in_one_deploy():
    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(
            server.security_limit,
            name="Set 1024",
            domain=SL_DOMAIN,
            limit_type=SL_TYPE,
            item=SL_ITEM,
            value=SL_VALUE,
            sudo=True,
        )
        yield op(
            server.security_limit,
            name="Raise to 2048",
            domain=SL_DOMAIN,
            limit_type=SL_TYPE,
            item=SL_ITEM,
            value=2048,
            sudo=True,
        )

    host = security_limit_seed_factory({"host": "h", "family": "Ubuntu", "connection": {}})
    runtimes, plans = await run_prepare([host], deploy)
    # Prepare shares one cache and never sends, so both requests see the
    # stock file and plan a change...
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    # ...while apply's per-step cache sees the first install and really
    # normalizes the just-written line to the new value (the value is not
    # part of the match pattern).
    assert [e.changed for e in report.log] == [True, True]
    assert host.remote_files[SL_PATH] == (SL_FILE + "*\tsoft\tnofile\t2048\n").encode()
    assert SL_SPOOL not in host.remote_files


async def test_security_limit_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, security_limit_deploy, host_factory=security_limit_seed_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert host.remote_files == {SL_PATH: SL_FILE.encode()}
        assert SL_PATH not in host.file_stats


# --- HttpEndpoint fact -------------------------------------------------------

URL = "http://localhost:8080/cli/"
# The geerlingguy.jenkins ``uri`` + ``until`` task: accept 200 or 403, and keep
# polling while the upgrade page is served.
JENKINS_READY = EndpointReady(statuses=(200, 403), absent="Please wait while")


class FlippingEndpointHost(Host):
    """A host whose ``curl`` answer becomes ready after ``flip_after`` reads.

    Drives the real poll loop without a transport: ``HttpEndpoint.process``
    has no ``http_endpoints`` seam here (a plain ``Host``), so it falls through
    to ``run_shell``; each read is counted so the test can assert how many
    polls the loop made.
    """

    def __init__(self, flip_after: int):
        super().__init__(name="flipping")
        self.flip_after = flip_after
        self.reads = 0

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        self.reads += 1
        if self.reads >= self.flip_after:
            return "<html>Jenkins</html>\n200"
        return "Please wait while Jenkins upgrades\n200"


def test_http_endpoint_rejects_a_bad_url_scheme_and_type():
    # A readiness poll never reaches a local or other scheme, and a non-str is
    # rejected outright -- before anything is sent.
    for bad in ("ftp://host/x", "file:///etc/passwd", "localhost:8080", ""):
        with pytest.raises(ValueError, match="http or https"):
            HttpEndpoint.command(bad)
    with pytest.raises(TypeError):
        HttpEndpoint.command(8080)  # type: ignore[arg-type]


async def test_http_endpoint_rejects_a_bad_url_on_both_transports():
    for bad in ("ftp://host/x", "file:///etc/passwd", ""):
        with pytest.raises(ValueError, match="http or https"):
            await HttpEndpoint.process(CannedShellHost(""), bad)
        with pytest.raises(ValueError, match="http or https"):
            await HttpEndpoint.process(SimulatedHost(name="h"), bad)


async def test_http_endpoint_reads_the_simulated_seam():
    record = HttpEndpointInfo(status=403, body="Jenkins")
    host = SimulatedHost(name="h", http_endpoints={URL: record})
    assert await HttpEndpoint.process(host, URL) == record
    # An unlisted url reads as "no answer", like a curl that reached nothing.
    assert await HttpEndpoint.process(host, "http://other/") == HttpEndpointInfo(
        status=None, body=""
    )


async def test_http_endpoint_seam_returns_a_copy():
    host = SimulatedHost(
        name="h", http_endpoints={URL: HttpEndpointInfo(status=200, body="x")}
    )
    info = await HttpEndpoint.process(host, URL)
    info["body"] = "mutated"
    assert host.http_endpoints[URL] == HttpEndpointInfo(status=200, body="x")


# --- EndpointReady predicate -------------------------------------------------


def test_endpoint_ready_default_accepts_only_plain_success():
    ready = EndpointReady()
    assert ready(HttpEndpointInfo(status=200, body=""))
    assert not ready(HttpEndpointInfo(status=403, body=""))
    assert not ready(HttpEndpointInfo(status=503, body=""))


def test_endpoint_ready_jenkins_status_and_absent_marker():
    # 200/403 both accepted, but the upgrade page holds the wait open until it
    # is gone -- exactly the ``uri`` + ``until`` semantics.
    assert not JENKINS_READY(
        HttpEndpointInfo(status=200, body="Please wait while Jenkins upgrades")
    )
    assert JENKINS_READY(HttpEndpointInfo(status=200, body="<html>Jenkins</html>"))
    assert JENKINS_READY(HttpEndpointInfo(status=403, body=""))
    assert not JENKINS_READY(HttpEndpointInfo(status=503, body=""))


def test_endpoint_ready_requires_contains_and_rejects_unreachable():
    pred = EndpointReady(statuses=(200,), contains="OK")
    assert pred(HttpEndpointInfo(status=200, body="all OK"))
    assert not pred(HttpEndpointInfo(status=200, body="nope"))
    # A refused/unreachable endpoint (status None) is never ready, whatever the
    # body says.
    assert not EndpointReady(statuses=(200,))(HttpEndpointInfo(status=None, body="OK"))


def test_endpoint_ready_is_hashable_and_value_equal():
    assert hash(JENKINS_READY) == hash(
        EndpointReady(statuses=(200, 403), absent="Please wait while")
    )
    assert JENKINS_READY == EndpointReady(statuses=(200, 403), absent="Please wait while")
    assert JENKINS_READY != EndpointReady(statuses=(200,))


# --- server.wait_url end to end ----------------------------------------------


def wait_url_cmd(timeout: float = 0.0, interval: float = 0.0) -> WaitForFactCommand:
    return WaitForFactCommand(
        fact_cls=HttpEndpoint,
        args=(URL,),
        predicate=JENKINS_READY,
        timeout=timeout,
        interval=interval,
    )


def test_wait_url_renders_the_fact_and_predicate():
    assert command_shell(wait_url_cmd(timeout=60.0, interval=2.0)) == (
        f"wait for HttpEndpoint({URL!r}) <EndpointReady> every 2.0s up to 60.0s"
    )


async def test_wait_url_polls_until_the_endpoint_is_ready():
    # Upgrade page on the first two reads, ready on the third.
    host = FlippingEndpointHost(flip_after=3)
    assert (
        await wait_url_cmd(timeout=60.0).wait(host) == "condition met after 3 poll(s)"
    )
    assert host.reads == 3


async def test_wait_url_times_out_on_an_endpoint_that_never_answers():
    host = CannedShellHost("\n000")  # unreachable forever
    with pytest.raises(WaitTimeoutError, match="None"):
        await wait_url_cmd().wait(host)


async def test_simulated_host_evaluates_an_endpoint_wait_once():
    met = SimulatedHost(
        name="h", http_endpoints={URL: HttpEndpointInfo(status=200, body="Jenkins")}
    )
    await send_command(met, wait_url_cmd(timeout=60.0))

    upgrading = SimulatedHost(
        name="h",
        http_endpoints={
            URL: HttpEndpointInfo(status=200, body="Please wait while Jenkins upgrades")
        },
    )
    with pytest.raises(WaitTimeoutError, match="Please wait while"):
        await send_command(upgrading, wait_url_cmd(timeout=60.0))


def jenkins_ready_factory(entry: dict) -> Host:
    host = SimulatedHost.from_inventory(entry)
    host.http_endpoints = {URL: HttpEndpointInfo(status=403, body="<html>Jenkins</html>")}
    return host


def wait_url_deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        server.wait_url,
        name="Wait for Jenkins to finish upgrading",
        url=URL,
        status=(200, 403),
        absent="Please wait while",
        timeout=60.0,
        interval=2.0,
    )


async def test_wait_url_runs_end_to_end_across_hosts():
    plans, report, _hosts = await run(
        INVENTORY, wait_url_deploy, host_factory=jenkins_ready_factory
    )
    assert format_plan(plans).splitlines() == [
        (
            "web1: Wait for Jenkins to finish upgrading "
            f"[changed: wait for {URL} to be ready]"
        ),
        (
            "web2: Wait for Jenkins to finish upgrading "
            f"[changed: wait for {URL} to be ready]"
        ),
    ]
    assert report is not None
    log = format_log(report, show_commands=True)
    assert (
        f"$ wait for HttpEndpoint({URL!r}) <EndpointReady> every 2.0s up to 60.0s"
        in log
    )


# --- TcpEndpoint fact --------------------------------------------------------

# The address and port a multi-machine role names -- the LAN address of a peer
# node and the service port on it (the geerlingguy.elasticsearch shape).
PEER = "10.0.0.5"
PEER_PORT = 9200


class CannedProbeHost(CannedShellHost):
    """A CannedShellHost that also answers the ``bash``/``nc`` availability probes.

    ``TcpEndpoint.process`` picks its probe tool through the ``Which`` fact, so
    the canned host has to answer each ``command -v`` with the path the tool
    really has (empty for an absent one) and every other shell with the fixed
    answer line the probe prints.
    """

    def __init__(self, answer: str, *, bash: str = "/bin/bash", nc: str = "/bin/nc"):
        super().__init__(answer)
        self._paths = {"bash": bash, "nc": nc}

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        for name, path in self._paths.items():
            if shell == Which.command(name):
                self.shells.append(shell)
                return path
        return await super().run_shell(shell)


class FlippingTcpHost(Host):
    """A host whose probe answer turns ``open`` after ``flip_after`` polls.

    Drives the real poll loop without a transport: the host carries no
    ``tcp_endpoints`` seam, so ``TcpEndpoint.process`` picks its tool through
    ``Which`` and runs the probe shell. Only the probe reads are counted -- the
    tool choice happens once, before the loop, and is not a poll.
    """

    def __init__(self, flip_after: int, *, tool: str = "bash"):
        super().__init__(name="flipping")
        self.flip_after = flip_after
        self.tool = tool
        self.reads = 0

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        for name in ("bash", "nc"):
            if shell == Which.command(name):
                return f"/bin/{name}" if name == self.tool else ""
        self.reads += 1
        return "open\n" if self.reads >= self.flip_after else "closed\n"


def test_tcp_endpoint_rejects_a_bad_address_or_port():
    # The address reaches the probe twice over -- inside the quoted ``bash -c``
    # payload and as an ``nc`` argument -- so anything that is not a hostname or
    # IP literal, and anything a shell could read as an option, is refused.
    for bad in ("", "10.0.0.5; id", "$(id)", "/etc/passwd", "-z", "peer node"):
        with pytest.raises(ValueError, match="hostname or IP address"):
            TcpEndpoint.command(bad, PEER_PORT)
    with pytest.raises(TypeError, match="host must be a str"):
        TcpEndpoint.command(PEER_PORT, PEER_PORT)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="port must be between"):
        TcpEndpoint.command(PEER, 0)
    with pytest.raises(TypeError, match="port must be an int"):
        TcpEndpoint.command(PEER, "9200")  # type: ignore[arg-type]


async def test_tcp_endpoint_rejects_a_bad_address_on_both_transports():
    for bad in ("", "10.0.0.5; id", "/etc/passwd"):
        with pytest.raises(ValueError, match="hostname or IP address"):
            await TcpEndpoint.process(CannedProbeHost("open"), bad, PEER_PORT)
        with pytest.raises(ValueError, match="hostname or IP address"):
            await TcpEndpoint.process(SimulatedHost(name="h"), bad, PEER_PORT)


async def test_tcp_endpoint_reports_a_host_with_neither_tool():
    # The ``&& echo open || echo closed`` chain that turns the connect's exit
    # status into the answer line also swallows the shell's 127, so the absence
    # is checked here instead of reading as an endpoint that never opens.
    host = CannedProbeHost("closed\n", bash="", nc="")
    with pytest.raises(CommandNotFoundError, match="neither bash nor nc"):
        await TcpEndpoint.process(host, PEER, PEER_PORT)
    assert host.shells == [Which.command("bash"), Which.command("nc")]


async def test_tcp_endpoint_reads_the_simulated_seam():
    record = TcpEndpointInfo(reachable=True)
    host = SimulatedHost(name="h", tcp_endpoints={(PEER, PEER_PORT): record})
    assert await TcpEndpoint.process(host, PEER, PEER_PORT) == record
    # An unlisted endpoint reads as "not reachable", like a refused connect.
    assert await TcpEndpoint.process(host, PEER, 443) == TcpEndpointInfo(
        reachable=False
    )


async def test_tcp_endpoint_seam_returns_a_copy():
    host = SimulatedHost(
        name="h", tcp_endpoints={(PEER, PEER_PORT): TcpEndpointInfo(reachable=True)}
    )
    info = await TcpEndpoint.process(host, PEER, PEER_PORT)
    info["reachable"] = False
    assert host.tcp_endpoints[(PEER, PEER_PORT)] == TcpEndpointInfo(reachable=True)


# --- is_reachable predicate --------------------------------------------------


def test_is_reachable_reads_only_the_record():
    assert is_reachable(TcpEndpointInfo(reachable=True))
    assert not is_reachable(TcpEndpointInfo(reachable=False))


def test_is_reachable_names_itself_for_the_wait_rendering():
    # ``WaitForFactCommand.__str__`` prefers a predicate's ``__name__``, which is
    # why the wait predicates are module-level functions rather than objects.
    assert is_reachable.__name__ == "is_reachable"


# --- server.wait(host=...) ---------------------------------------------------


def host_wait_cmd(timeout: float = 0.0, interval: float = 0.0) -> WaitForFactCommand:
    return WaitForFactCommand(
        fact_cls=TcpEndpoint,
        args=(PEER, PEER_PORT),
        predicate=is_reachable,
        timeout=timeout,
        interval=interval,
    )


async def test_wait_with_host_polls_the_tcp_endpoint():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host,
        op(server.wait, port=PEER_PORT, host=PEER, timeout=60.0, interval=2.0),
    )
    assert ctx.changed
    assert (
        ctx.reason == f"wait for tcp endpoint {PEER}:{PEER_PORT} to accept connections"
    )
    assert commands == [host_wait_cmd(timeout=60.0, interval=2.0)]


async def test_wait_without_host_still_polls_the_port():
    # The documented default is untouched by the new option: same fact, same
    # predicate, same reason, so every existing plan renders exactly as before.
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(host, op(server.wait, port=PEER_PORT))
    (cmd,) = commands
    assert cmd.fact_cls is Port
    assert cmd.args == (PEER_PORT, "tcp")
    assert cmd.predicate is is_listening
    assert ctx.reason == f"wait for tcp port {PEER_PORT} to be listening"


async def test_wait_for_localhost_still_polls_the_port():
    # The role's own default address is the target's loopback, and its socket
    # table answers that more cheaply than a connect out to it.
    for value in (None, "localhost"):
        host = SimulatedHost(name="h")
        ctx, commands = await materialize(
            host, op(server.wait, port=PEER_PORT, host=value)
        )
        (cmd,) = commands
        assert cmd.fact_cls is Port
        assert ctx.reason == f"wait for tcp port {PEER_PORT} to be listening"


async def test_wait_for_a_loopback_address_polls_the_endpoint():
    # Only the ``localhost`` *name* is special-cased: an explicit loopback
    # literal is a real connect, which is what asks whether the address accepts
    # connections rather than whether something holds the port.
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host, op(server.wait, port=PEER_PORT, host="127.0.0.1")
    )
    (cmd,) = commands
    assert cmd.fact_cls is TcpEndpoint
    assert cmd.args == ("127.0.0.1", PEER_PORT)


def test_wait_with_host_renders_the_fact_and_predicate():
    assert command_shell(host_wait_cmd(timeout=300.0, interval=1.0)) == (
        f"wait for TcpEndpoint({PEER!r}, {PEER_PORT}) <is_reachable> "
        "every 1.0s up to 300.0s"
    )


def test_host_wait_descriptor_is_hashable_and_value_equal():
    assert host_wait_cmd() == host_wait_cmd()
    assert hash(host_wait_cmd()) == hash(host_wait_cmd())


async def test_wait_with_host_pins_the_protocol_to_tcp():
    # The probe is a TCP connect, so the socket table's family switch has no
    # meaning for it and a UDP "connect" would prove nothing -- refused at plan
    # time rather than silently ignored.
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="test"))
    with pytest.raises(ValueError, match="must be 'tcp'"):
        async for _ in server.wait(ctx, port=PEER_PORT, protocol="udp", host=PEER):
            pass


async def test_wait_with_host_polls_until_the_endpoint_answers():
    host = FlippingTcpHost(flip_after=3)
    assert (
        await host_wait_cmd(timeout=60.0).wait(host) == "condition met after 3 poll(s)"
    )
    assert host.reads == 3


async def test_wait_with_host_times_out_with_the_last_record():
    host = CannedProbeHost("closed\n")  # refused forever
    with pytest.raises(
        WaitTimeoutError, match=r"not met within 0.0s.*'reachable': False"
    ):
        await host_wait_cmd().wait(host)


async def test_simulated_host_evaluates_a_tcp_endpoint_wait_once():
    met = SimulatedHost(
        name="h", tcp_endpoints={(PEER, PEER_PORT): TcpEndpointInfo(reachable=True)}
    )
    await send_command(met, host_wait_cmd(timeout=60.0))

    closed = SimulatedHost(
        name="h", tcp_endpoints={(PEER, 443): TcpEndpointInfo(reachable=True)}
    )
    with pytest.raises(WaitTimeoutError, match="'reachable': False"):
        await send_command(closed, host_wait_cmd(timeout=60.0))


def wait_host_deploy(host: Host) -> Generator[OperationRequest]:
    """The example deploy: wait for an endpoint on another machine."""
    yield op(
        server.wait,
        name="Wait for the peer node",
        port=PEER_PORT,
        host=PEER,
        timeout=30.0,
        interval=1.0,
    )


def peer_open_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts that can reach the peer."""
    host = SimulatedHost.from_inventory(entry)
    host.tcp_endpoints = {(PEER, PEER_PORT): TcpEndpointInfo(reachable=True)}
    return host


def peer_closed_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts that cannot reach the peer."""
    host = SimulatedHost.from_inventory(entry)
    host.tcp_endpoints = {}  # fresh dict per host
    return host


async def test_wait_with_host_runs_end_to_end_across_hosts():
    plans, report, _hosts = await run(
        INVENTORY, wait_host_deploy, host_factory=peer_open_factory
    )
    reason = f"wait for tcp endpoint {PEER}:{PEER_PORT} to accept connections"
    label = "Wait for the peer node"
    assert format_plan(plans).splitlines() == [
        f"web1: {label:<24} [changed: {reason}]",
        f"web2: {label:<24} [changed: {reason}]",
    ]
    assert report is not None
    log = format_log(report, show_commands=True)
    assert (
        f"$ wait for TcpEndpoint({PEER!r}, {PEER_PORT}) <is_reachable> "
        "every 1.0s up to 30.0s" in log
    )


async def test_wait_with_host_is_deterministic_across_phases():
    # The endpoint address is an argument, not a fact read, so the apply-phase
    # request sequence matches the plan and the determinism guard stays quiet.
    hosts = [
        SimulatedHost(
            name="h", tcp_endpoints={(PEER, PEER_PORT): TcpEndpointInfo(reachable=True)}
        )
    ]
    runtimes, plans = await run_prepare(hosts, wait_host_deploy)
    assert [p.changed for p in plans["h"]] == [True]
    report = await run_apply(runtimes, plans=plans)
    assert [e.changed for e in report.log] == [True]


async def test_wait_with_host_dry_run_sends_nothing():
    # These hosts cannot reach the peer, so a clean dry run proves the plan
    # never runs a probe -- a real run below aborts on it.
    _plans, report, hosts = await run(
        INVENTORY, wait_host_deploy, host_factory=peer_closed_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert host.tcp_endpoints == {}


async def test_wait_with_host_times_out_and_aborts_the_run():
    with pytest.raises(WaitTimeoutError, match=r"host web1: .*'reachable': False"):
        await run(INVENTORY, wait_host_deploy, host_factory=peer_closed_factory)


async def test_wait_can_poll_a_port_on_one_host_and_an_endpoint_on_another():
    # The option only picks which fact the same descriptor polls, so the two
    # routings coexist in one deploy: the local wait still sees the port, the
    # peer wait still probes the endpoint.
    def mixed_deploy(host: Host) -> Generator[OperationRequest]:
        yield op(server.wait, name="Wait for :8080", port=8080, timeout=5.0)
        yield op(
            server.wait, name="Wait for the peer", port=PEER_PORT, host=PEER, timeout=5.0
        )

    def mixed_factory(entry: dict) -> Host:
        host = SimulatedHost.from_inventory(entry)
        host.listening_ports = {("tcp", 8080): _LISTENING_8080}
        host.tcp_endpoints = {(PEER, PEER_PORT): TcpEndpointInfo(reachable=True)}
        return host

    plans, report, _hosts = await run(
        INVENTORY, mixed_deploy, host_factory=mixed_factory
    )
    assert [p.changed for p in plans["web1"]] == [True, True]
    assert report is not None
    log = format_log(report, show_commands=True)
    assert "$ wait for Port(8080, 'tcp') <is_listening> every 1.0s up to 5.0s" in log
    assert (
        f"$ wait for TcpEndpoint({PEER!r}, {PEER_PORT}) <is_reachable> "
        "every 1.0s up to 5.0s" in log
    )
