# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the per-host escalation tool choice (issue #78).

Every fact that re-reads a path or a daemon state the login user cannot see
used to elevate that fallback with a literal ``sudo=True``. A stock Alpine
image ships no sudo at all -- only ``doas``, and there a ``permit nopass`` rule
is the only credential-free option -- so such a host converged on the first
pass and then died in the fallback read on the second with ``exit 127 / sh:
sudo: not found``, aborting the run before any tree was printed.

The fix selects the tool once per host instead of once per call site: an
explicit ``privilege.method`` from the inventory wins outright, otherwise
``Host.privilege_tool_probe`` asks the target which of sudo, doas and su it can
actually elevate with and ``run_shell_privileged_auto`` renders from that
answer. Selection is only half of it -- the other half is degradation, and both
halves are pinned here:

* the selection itself, including the preference order, the once-per-host
  caching of a positive *and* a negative answer, and the two cases that skip
  the probe because it would answer wrongly (a configured ``sudo_password``,
  and ``su``, which has no non-interactive form);
* the rendered prefix -- a sudo-less host elevates through ``doas -n ...`` and
  never through ``sudo ...``, which is the exact string the live Alpine run
  choked on;
* a host with *nothing* to elevate with, where every fallback answers the
  "unobservable" reading its callers already handle -- ``None`` for a file,
  ``{}``/``[]`` for a firewall or a database listing -- rather than raising
  ``CommandError`` from the probe;
* a host whose sudo is merely installed but wants a password, which must keep
  reporting ``PrivilegeError`` rather than being mistaken for a host with no
  escalation at all;
* the probe tier's own ``|| sudo -n`` retry failing on a sudo-less host, which
  must read as a missing *escalation tool* and still leave a missing *target*
  binary raising ``CommandNotFoundError``;
* the ``SimulatedHost`` ``privilege_tools`` seam, which pins all of the above
  offline without the simulation running a probe shell it has no answer for.
"""

from types import SimpleNamespace

import pytest

from reemote.hosts import (
    CommandNotFoundError,
    Host,
    InventoryError,
    PrivilegeError,
    PrivilegeToolState,
    PrivilegeUnavailableError,
)
from reemote.modules.files.files import FileContents
from reemote.modules.firewalld.firewalld import FirewalldZones
from reemote.modules.iptables.iptables import IptablesChains
from reemote.modules.mysql.mysql import MysqlTables
from reemote.modules.postgresql.postgresql import PostgresqlTables
from reemote.modules.ufw.ufw import UfwStatus
from tests.simulated_host import SimulatedHost

#: The two availability probes ``Host.privilege_tool_probe`` renders. ``su`` is
#: absent from the pair because it has no non-interactive form at all.
PROBES = ("sudo -n true", "doas -n true")

#: The prefixes an escalated shell carries, so the fake below can tell a fact's
#: login-tier read from its elevated re-read.
ESCALATED = ("sudo ", "doas ", "su ")

#: What a stock Alpine image prints for the sudo it does not ship.
SUDO_MISSING = "sh: sudo: not found"

#: The mysql/psql authentication refusals that trigger the elevated re-read.
ACCESS_DENIED = "ERROR 1045 (28000): Access denied for user 'kim'@'localhost'"
PEER_AUTH_DENIED = 'FATAL:  no pg_hba.conf entry for host "[local]", user "kim"'

#: A one-chain ``iptables-save -t mangle`` listing, the elevated answer the
#: convergence test below parses.
MANGLE_SAVE = "*mangle\n:INPUT ACCEPT [0:0]\nCOMMIT\n"
MANGLE_CHAINS = {"INPUT": "ACCEPT"}


class ToolProbeHost(Host):
    """A ``Host`` modelling which escalation tools the target ships.

    Stands in for the real transport so the tool an elevated read picks can be
    pinned offline. ``_run_shell`` records every shell verbatim and answers:

    * one of the two availability probes exits zero for a ``"usable"`` tool,
      exits 127 with the shell's own ``not found`` text for an ``"absent"``
      one, and exits 1 with the tool's password refusal for a ``"present"``
      one;
    * any other escalated shell answers ``elevated_stdout`` when one is set,
      modelling a successful root read;
    * everything else -- a fact's login-tier read -- answers
      ``stdout``/``exit_status``/``stderr``.

    A tool absent from ``tools`` reads as ``"absent"``, so ``tools={}`` models
    the host with nothing to elevate with that the degradation tests need.
    """

    def __init__(
        self,
        name: str,
        *,
        tools: dict[str, PrivilegeToolState] | None = None,
        privilege: dict | None = None,
        stdout: str = "",
        exit_status: int = 0,
        stderr: str = "",
        elevated_stdout: str | None = None,
    ):
        super().__init__(
            name=name,
            connection={"address": "10.0.0.1"},
            privilege=privilege or {},
        )
        self.tools = {"sudo": "usable"} if tools is None else dict(tools)
        self._stdout = stdout
        self._exit_status = exit_status
        self._stderr = stderr
        self._elevated_stdout = elevated_stdout
        self.shells: list[str] = []

    async def _run_shell(self, shell: str):
        self.shells.append(shell)
        if shell in PROBES:
            return self._probe(shell.split()[0])
        if self._elevated_stdout is not None and shell.startswith(ESCALATED):
            return SimpleNamespace(
                exit_status=0, stdout=self._elevated_stdout, stderr=""
            )
        return SimpleNamespace(
            exit_status=self._exit_status, stdout=self._stdout, stderr=self._stderr
        )

    def _probe(self, tool: str):
        state = self.tools.get(tool, "absent")
        if state == "usable":
            return SimpleNamespace(exit_status=0, stdout="", stderr="")
        if state == "absent":
            return SimpleNamespace(
                exit_status=127, stdout="", stderr=f"sh: {tool}: not found"
            )
        return SimpleNamespace(
            exit_status=1, stdout="", stderr=f"{tool}: a password is required"
        )


def sudoless(**overrides) -> ToolProbeHost:
    """The issue's target: ``doas`` (nopass) present, ``sudo`` not installed."""
    tools = {"sudo": "absent", "doas": "usable"}
    tools.update(overrides.pop("tools", {}))
    return ToolProbeHost("alpine", tools=tools, **overrides)


# --- the selection -----------------------------------------------------------


async def test_a_usable_sudo_short_circuits_the_probe():
    """sudo stays the preference: the ordinary fleet never probes doas."""
    host = ToolProbeHost("web1", tools={"sudo": "usable", "doas": "usable"})
    assert await host.privilege_method() == "sudo"
    assert host.shells == ["sudo -n true"]


async def test_a_sudo_less_host_falls_back_to_doas():
    host = sudoless()
    assert await host.privilege_method() == "doas"
    assert host.shells == ["sudo -n true", "doas -n true"]


async def test_a_host_with_only_an_su_password_falls_back_to_su():
    """``su`` is last, and is reachable at all only with a password to pipe in
    -- it has no non-interactive form, so probing it would hang."""
    host = ToolProbeHost(
        "legacy", tools={}, privilege={"su_password": "s3cret"}
    )
    assert await host.privilege_method() == "su"
    assert host.shells == ["sudo -n true", "doas -n true"]


async def test_an_explicit_inventory_method_is_never_probed():
    """Naming a tool is an instruction: it wins outright, and a host that
    cannot honour it says so when the command runs rather than being silently
    second-guessed by a probe."""
    host = ToolProbeHost("web1", privilege={"method": "doas"}, tools={})
    assert await host.privilege_method() == "doas"
    assert host.shells == []


async def test_an_unknown_inventory_method_is_an_inventory_error():
    host = ToolProbeHost("web1", privilege={"method": "pkexec"})
    with pytest.raises(InventoryError):
        await host.privilege_method()


async def test_a_configured_sudo_password_skips_the_probe():
    """``sudo -n true`` reports the passwordless refusal of a sudo that works
    fine through the askpass path, so a configured password is taken as usable
    without spending a round trip on a probe that would answer wrongly."""
    host = ToolProbeHost("web1", privilege={"sudo_password": "s3cret"}, tools={})
    assert await host.privilege_method() == "sudo"
    assert host.shells == []


async def test_the_tool_choice_is_probed_once_per_host():
    """A run performs many elevated reads; the probe is paid for once."""
    host = sudoless()
    for _ in range(3):
        await host.run_shell_privileged_auto("sh -c 'true'")
    assert host.shells.count("sudo -n true") == 1
    assert host.shells.count("doas -n true") == 1
    assert host.shells.count("doas -n sh -c 'true'") == 3


async def test_a_negative_answer_is_cached_too():
    """A host with nothing to elevate with reports that consistently instead
    of re-probing on every fact it is asked about."""
    host = ToolProbeHost("alpine", tools={})
    for _ in range(2):
        with pytest.raises(PrivilegeUnavailableError):
            await host.privilege_method()
    assert host.shells == ["sudo -n true", "doas -n true"]


# --- the rendered prefix -----------------------------------------------------


async def test_a_sudo_less_host_renders_the_elevated_read_through_doas():
    """The acceptance criterion's pin: ``doas -n sh -c ...``, never
    ``sudo sh -c ...``. The probe still *asks* about sudo -- that is how the
    host learns sudo is missing -- but the read itself never rides it."""
    host = sudoless(stdout="web1\n")
    read = "sh -c 'cat /etc/hostname'"

    assert await host.run_shell_privileged_auto(read) == "web1\n"
    assert host.shells[-1] == f"doas -n {read}"
    assert not any(shell.startswith("sudo sh") for shell in host.shells)


async def test_an_explicit_doas_method_renders_the_doas_prefix():
    host = ToolProbeHost(
        "alpine", privilege={"method": "doas", "doas_user": "root"}, stdout=""
    )
    await host.run_shell_privileged_auto("sh -c 'true'")
    # ``doas_user="root"`` collapses to a bare ``doas -n``, the tool's default.
    assert host.shells == ["doas -n sh -c 'true'"]


async def test_a_password_sudo_host_still_reports_its_refusal():
    """An installed sudo that merely wants a password is a credential problem,
    not a host with nothing to elevate with: the elevated read runs and its
    refusal surfaces as ``PrivilegeError``, exactly as before the probe
    existed. Reading this as "unobservable" would silently degrade a host the
    inventory could still supply a password for."""
    host = ToolProbeHost(
        "web1",
        tools={"sudo": "present", "doas": "absent"},
        exit_status=1,
        stderr="sudo: a password is required",
    )
    with pytest.raises(PrivilegeError):
        await host.run_shell_privileged_auto("sh -c 'cat /etc/shadow'")


# --- degradation: nothing to elevate with reads as unobservable ---------------


async def test_a_host_with_nothing_to_elevate_with_says_so():
    host = ToolProbeHost("alpine", tools={})
    with pytest.raises(PrivilegeUnavailableError) as excinfo:
        await host.privilege_method()
    message = str(excinfo.value)
    assert "alpine" in message
    assert "sudo" in message and "doas" in message and "su" in message


async def test_an_unreadable_file_reads_as_absent_without_a_tool():
    """The ``FileContents`` fallback degrades to its documented answer: a file
    the login user cannot read and nothing can elevate for reports as absent
    (``None``) rather than raising ``CommandError`` from the probe."""
    host = ToolProbeHost(
        "alpine",
        tools={},
        stdout=f"{FileContents.MARKER}\n{FileContents.UNREADABLE}\n",
    )
    assert await FileContents.process(host, "/etc/shadow") is None


async def test_the_iptables_facts_read_as_unconfigured_without_a_tool():
    host = ToolProbeHost(
        "alpine", tools={}, exit_status=1, stderr="iptables-save: Permission denied"
    )
    assert await IptablesChains.process(host, "mangle") == {}


async def test_the_firewalld_facts_read_as_unconfigured_without_a_tool():
    host = ToolProbeHost(
        "alpine", tools={}, exit_status=1, stderr="firewall-cmd: Permission denied"
    )
    assert await FirewalldZones.process(host) == {}


async def test_the_ufw_facts_read_as_inactive_without_a_tool():
    host = ToolProbeHost(
        "alpine",
        tools={},
        exit_status=1,
        stderr="ERROR: You need to be root to perform this command.",
    )
    info = await UfwStatus.process(host)
    assert info["active"] is False
    assert info["default_incoming"] == ""


async def test_the_mysql_facts_read_as_empty_without_a_tool():
    host = ToolProbeHost(
        "alpine", tools={}, exit_status=1, stderr=ACCESS_DENIED, stdout=""
    )
    assert await MysqlTables.process(host, "shop") == []


async def test_the_postgresql_facts_read_as_empty_without_a_tool():
    host = ToolProbeHost(
        "alpine", tools={}, exit_status=2, stderr=PEER_AUTH_DENIED, stdout=""
    )
    assert await PostgresqlTables.process(host, psql_database="shop") == []


# --- the live Alpine shape: the probe tier's own sudo is missing --------------


async def test_a_sudo_less_host_still_re_probes_iptables_through_doas():
    """The failure the issue was filed on. The cheap probe tier renders
    ``<cmd> || sudo -n <cmd>``, so on a sudo-less host that tier dies with
    exit 127 before the elevated tier is ever reached. The 127 belongs to the
    *escalation tool*, not to ``iptables-save``, so it must read as a denial --
    which sends the fact on to the elevated tier, where doas answers and the
    second pass converges."""
    host = sudoless(exit_status=127, stderr=SUDO_MISSING, elevated_stdout=MANGLE_SAVE)

    assert await IptablesChains.process(host, "mangle") == MANGLE_CHAINS
    assert host.shells[0] == (
        "iptables-save -t mangle || sudo -n iptables-save -t mangle"
    )
    assert host.shells[-1] == "doas -n iptables-save -t mangle"


async def test_a_missing_target_binary_still_raises_on_a_sudo_less_host():
    """The other half of that classification: dropping the probe tool's own
    complaint must not swallow the target's. A host missing both ``sudo`` and
    ``iptables-save`` still reports the missing binary, because installing an
    escalation tool would not have made the fact readable."""
    host = sudoless(
        exit_status=127,
        stderr=f"sh: iptables-save: not found\n{SUDO_MISSING}",
    )
    with pytest.raises(CommandNotFoundError):
        await IptablesChains.process(host, "mangle")


# --- the SimulatedHost seam --------------------------------------------------


async def test_an_unseeded_simulated_host_models_the_ordinary_sudo_fleet():
    """The seam's default keeps every pre-issue-78 test's assumption: a
    simulated host elevates with passwordless sudo."""
    host = SimulatedHost(name="h")
    assert await host.privilege_method() == "sudo"
    assert host.ran_shells == []


async def test_the_simulated_seam_pins_a_sudo_less_host():
    host = SimulatedHost(name="alpine", privilege_tools={"doas": "usable"})
    assert await host.privilege_method() == "doas"
    assert host.ran_shells == []


async def test_a_sudo_less_simulated_host_renders_the_doas_prefix():
    """End to end through the simulation: the escalated read renders with the
    ``doas -n`` prefix and no sudo shell is ever asked for."""
    host = SimulatedHost(name="alpine", privilege_tools={"doas": "usable"})
    read = "sh -c 'cat /etc/hostname'"
    host.shell_results[f"doas -n {read}"] = {
        "exit_status": 0,
        "stdout": "web1\n",
        "stderr": "",
    }

    assert await host.run_shell_privileged_auto(read) == "web1\n"
    assert host.ran_shells == [f"doas -n {read}"]


async def test_a_simulated_host_with_nothing_to_elevate_with_says_so():
    host = SimulatedHost(name="alpine", privilege_tools={})
    with pytest.raises(PrivilegeUnavailableError):
        await host.run_shell_privileged_auto("sh -c 'true'")
    assert host.ran_shells == []


async def test_an_explicit_method_overrides_the_simulated_seam():
    """The inventory key wins even on a simulation whose seam models a
    different fleet -- naming a tool is an instruction, not a hint."""
    host = SimulatedHost(
        name="alpine",
        privilege={"method": "su", "su_password": "s3cret"},
        privilege_tools={"doas": "usable"},
    )
    assert await host.privilege_method() == "su"
