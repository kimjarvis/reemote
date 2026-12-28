# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Residual pytest coverage for the selinux module.

The fact command/parse behavior for all thirteen facts and every operation
branch for all twelve operations (``boolean``, ``file_context``,
``file_context_mapping``, ``port``, ``mode``, ``kernel_enabled``, ``login``,
``module``, ``permissive_domain``, ``restorecon``, ``autorelabel`` and
``config``) are covered by the YAML fixtures under
``tests/fixtures/modules/selinux/``. These tests keep the behavior the fixture
harness cannot model: ``SimulatedHost`` seam projections/copy semantics and
descriptor dispatch, the denial-escalation transport hosts, ``gather_fact``
fan-outs, the private ``_Which``/``_AutorelabelPending`` probes, ``config``
pure transforms/spool determinism/descriptor structure/seam/end-to-end
convergence, end-to-end ``run_prepare`` + ``run_apply`` and dry-run flows,
unknown ``**kwargs`` absorption and public exports.

``asyncio_mode = "auto"`` lets the async tests below run without decorators.
"""

import shlex
from types import SimpleNamespace

import pytest

from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    command_shell,
    format_log,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import CommandNotFoundError, Host
from reemote.modules import selinux
from reemote.modules.selinux.selinux import (
    AUTORELABEL_PATH,
    AutorelabelCommand,
    Booleans,
    ChconCommand,
    FileContext,
    FileContextMapping,
    GrubbyCommand,
    KernelEnabled,
    Mode,
    ModeInfo,
    Module,
    Modules,
    PermissiveDomains,
    RestoreconCommand,
    SEBoolean,
    SeContext,
    SelinuxConfigFile,
    SelinuxConfigInstallCommand,
    SelinuxConfigUploadCommand,
    SELogin,
    SeLogin,
    SemanageFcontextCommand,
    SemanageLoginCommand,
    SemanagePermissiveCommand,
    SemanagePortCommand,
    SemoduleEnableCommand,
    SemoduleInstallCommand,
    SemoduleRemoveCommand,
    SEPort,
    SEPorts,
    SetenforceCommand,
    SetseboolCommand,
    SEUser,
    SeUser,
    _AutorelabelPending,
    _config_spool_path,
    _set_config_value,
    _Which,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Returns fixed stdout from ``run_shell`` instead of connecting."""

    def __init__(self, stdout: str):
        super().__init__(name="canned")
        self._stdout = stdout
        self.last_shell: str | None = None

    async def run_shell(self, shell: str) -> str:
        self.last_shell = shell
        return self._stdout

    async def run_shell_result(
        self, shell: str, *, tolerated_exit: bool = False
    ) -> SimpleNamespace:
        # The store facts' _store_stdout rides this seam: the canned host
        # reports the fixed stdout under a plain success exit, so the
        # denial escalation below never fires on an ordinary read.
        self.last_shell = shell
        return SimpleNamespace(exit_status=0, stdout=self._stdout, stderr="")


class DenialShellHost(Host):
    """A policy store that denies the unprivileged read but answers root.

    Models the live enforcing-host shape the store facts must survive:
    every unprivileged ``semanage``/``semodule`` listing exits 1 with its
    denial diagnostic, and only the elevated re-read prints rows. The
    library escalates through ``run_shell_privileged_auto``, which selects
    the tool from ``privilege_method`` (seeded via the constructor's
    ``privilege`` mapping) and then funnels the wrapped shell here.
    ``elevated_shells`` records exactly what the escalation layer was
    handed -- ``run_shell_privileged`` is what the real transport builds
    the ``sudo`` wire from, so recording its argument proves the
    ``sh -c`` wrap survives to it.
    """

    def __init__(self, denial_stderr: str = "", denial_stdout: str = ""):
        super().__init__(name="denier", privilege={"method": "sudo"})
        self.denial_stderr = denial_stderr
        self.denial_stdout = denial_stdout
        self.plain_shells: list[str] = []
        self.elevated_shells: list[str] = []

    async def run_shell_result(
        self, shell: str, *, tolerated_exit: bool = False
    ) -> SimpleNamespace:
        assert tolerated_exit is True
        self.plain_shells.append(shell)
        return SimpleNamespace(
            exit_status=1, stdout=self.denial_stdout, stderr=self.denial_stderr
        )

    async def run_shell_privileged(self, shell, *, sudo=False, su=False, doas=False):
        self.elevated_shells.append(shell)
        return SEMANAGE_PORT_OUTPUT


# --- SEBoolean: the baseline's fixture ------------------------------------------------


async def test_se_boolean_seam_projects_one_name():
    """The ``selinux_booleans`` bool map projects the one requested name to
    its value word; an absent name reads as ""."""
    host = SimulatedHost(name="h", selinux_booleans={"a_bool": True, "b_bool": False})
    assert await SEBoolean.process(host, "a_bool") == "on"
    assert await SEBoolean.process(host, "b_bool") == "off"
    assert await SEBoolean.process(host, "nosuch_bool") == ""


# --- Booleans: canned getsebool -a ------------------------------------------------

GETSEBOOL_ALL_OUTPUT = """\
abrt_anon_write --> off
httpd_can_network_connect --> on
selinuxuser_ping --> on
virt_use_nfs --> off
"""

BOOLEANS_FACT = {
    "abrt_anon_write": False,
    "httpd_can_network_connect": True,
    "selinuxuser_ping": True,
    "virt_use_nfs": False,
}


async def test_booleans_seam_is_copied_on_read():
    """Mutating the returned dict never mutates the simulated state."""
    host = SimulatedHost(name="h", selinux_booleans={"a_bool": True})
    result = await Booleans.process(host)
    result["a_bool"] = False
    assert host.selinux_booleans == {"a_bool": True}


# --- FileContext: the baseline's fixtures ----------------------------------------------

# The ``fact`` field shared by the baseline's FileContext fixtures: the
# four-component split of ``stat -c %C`` output.
NET_CONF_CONTEXT = SeContext(
    user="system_u", role="object_r", type="net_conf_t", level="s0"
)


async def test_file_context_seam_is_copied_on_read():
    """The seam reads the path's entry (None when absent) and copies it, so
    a caller's mutation never reaches the simulated state."""
    host = SimulatedHost(
        name="h", selinux_file_contexts={"/etc/hosts": dict(NET_CONF_CONTEXT)}
    )
    result = await FileContext.process(host, "/etc/hosts")
    assert result == NET_CONF_CONTEXT
    result["type"] = "var_t"
    assert host.selinux_file_contexts["/etc/hosts"]["type"] == "net_conf_t"
    assert await FileContext.process(host, "/nope") is None


# --- FileContextMapping: the baseline's fixtures ---------------------------------------


ZEBRA_CONTEXT = SeContext(
    user="system_u", role="object_r", type="zebra_conf_t", level="s0"
)


async def test_file_context_mapping_seam_is_copied_on_read():
    """The seam reads the target's entry (None when absent) and copies it."""
    host = SimulatedHost(
        name="h",
        selinux_fcontext_mappings={"/etc/zebra(/.*)?": dict(ZEBRA_CONTEXT)},
    )
    result = await FileContextMapping.process(host, "/etc/zebra(/.*)?")
    assert result == ZEBRA_CONTEXT
    result["type"] = "var_t"
    assert host.selinux_fcontext_mappings["/etc/zebra(/.*)?"]["type"] == "zebra_conf_t"
    assert await FileContextMapping.process(host, "/nope") is None


# --- SEPorts: the baseline's fixtures ---------------------------------------------------


async def test_se_ports_seam_filters_by_protocol_and_type():
    """The ``selinux_ports`` seam applies the protocol and type filters."""
    seam_host = SimulatedHost(
        name="h",
        selinux_ports={
            "tcp": {80: "http_port_t", 443: "http_port_t"},
            "udp": {53: "dns_port_t", 8080: "http_port_t"},
        },
    )
    assert await SEPorts.process(seam_host, se_type="dns_port_t") == {
        "udp": {53: "dns_port_t"}
    }


async def test_se_ports_seam_is_deep_copied_on_read():
    """Mutating the returned map or its inner dicts never mutates the
    simulated state."""
    host = SimulatedHost(name="h", selinux_ports={"tcp": {80: "http_port_t"}})
    result = await SEPorts.process(host)
    result["tcp"][80] = "var_t"
    result["udp"] = {}
    assert host.selinux_ports == {"tcp": {80: "http_port_t"}}


# --- SEPort: the baseline's fixtures ----------------------------------------------------


async def test_se_port_seam_projects_one_pair():
    """The ``selinux_ports`` seam projects the one protocol/port pair; an
    unlabelled pair and a non-numeric port both read as ""."""
    host = SimulatedHost(name="h", selinux_ports={"tcp": {22: "ssh_port_t"}})
    assert await SEPort.process(host, "tcp", 22) == "ssh_port_t"
    assert await SEPort.process(host, "tcp", 9997) == ""
    assert await SEPort.process(host, "udp", 22) == ""
    assert await SEPort.process(host, "tcp", "portname") == ""


# --- Mode: canned sestatus ----------------------------------------------------------


async def test_mode_seam_is_copied_on_read():
    """The seam defaults to an enforcing/targeted host and is copied."""
    host = SimulatedHost(name="h")
    result = await Mode.process(host)
    assert result == ModeInfo(
        mode="enforcing", config_mode="enforcing", policy="targeted"
    )
    result["mode"] = "permissive"
    assert host.selinux_mode["mode"] == "enforcing"


# --- SELogin: canned semanage login -ln --------------------------------------------


async def test_se_login_seam_entries_are_copied_on_read():
    """Mutating a returned entry never mutates the simulated state."""
    host = SimulatedHost(
        name="h",
        selinux_logins={"deploy": SeLogin(seuser="staff_u", mls_range="s0", service="*")},
    )
    result = await SELogin.process(host)
    result["deploy"]["seuser"] = "sysadm_u"
    assert host.selinux_logins["deploy"]["seuser"] == "staff_u"


# --- SEUser: canned semanage user -ln ----------------------------------------------


async def test_se_user_seam_copies_entries_and_roles():
    """Mutating a returned entry or its roles list never mutates the
    simulated state."""
    host = SimulatedHost(
        name="h",
        selinux_users={
            "staff_u": SeUser(
                prefix="staff",
                mls_level="s0",
                mls_range="s0-s0:c0.c1023",
                roles=["staff_r", "sysadm_r"],
            )
        },
    )
    result = await SEUser.process(host)
    result["staff_u"]["roles"].append("guest_r")
    result["staff_u"]["prefix"] = "user"
    assert host.selinux_users["staff_u"]["roles"] == ["staff_r", "sysadm_r"]
    assert host.selinux_users["staff_u"]["prefix"] == "staff"


# --- Modules: canned semodule -lfull ------------------------------------------------


async def test_modules_seam_entries_are_copied_on_read():
    """Mutating a returned instance never mutates the simulated state."""
    host = SimulatedHost(
        name="h",
        selinux_modules=[Module(name="myhttpd", priority=400, format="pp", enabled=True)],
    )
    result = await Modules.process(host)
    result[0]["enabled"] = False
    assert host.selinux_modules[0]["enabled"] is True


# --- PermissiveDomains: canned semanage permissive -l -------------------------------


async def test_permissive_domains_seam_is_copied_on_read():
    """Mutating the returned list never mutates the simulated state."""
    host = SimulatedHost(name="h", selinux_permissive_domains=["cupsd_t"])
    result = await PermissiveDomains.process(host)
    result.append("my_daemon_t")
    assert host.selinux_permissive_domains == ["cupsd_t"]


# --- Store-read escalation: _store_stdout on a denying host ---------------------------

SEMANAGE_PORT_OUTPUT = """\
http_port_t                    tcp      80, 81, 443, 488, 8080, 8008, 8009, 8443, 9000
ssh_port_t                     tcp      22
"""

SEMANAGE_SEMANTIC_ERROR = (
    "ValueError: SELinux policy is not managed or store cannot be accessed.\n"
)
SEMODULE_DENIED_ERROR = (
    "libsemanage.semanage_create_store: Could not read from module store, "
    "active modules subdirectory at /var/lib/selinux/targeted/active/modules. "
    "(Permission denied).\n"
)


async def test_seports_denied_unprivileged_re_reads_elevated():
    """The live enforcing-host shape: the unprivileged listing exits 1 with
    semanage's ``store cannot be accessed`` ValueError, and the fact
    re-reads the same command elevated instead of parsing empty stdout."""
    host = DenialShellHost(denial_stderr=SEMANAGE_SEMANTIC_ERROR)
    ports = await SEPorts.process(host)
    assert ports == {
        "tcp": {
            80: "http_port_t", 81: "http_port_t", 443: "http_port_t",
            488: "http_port_t", 8080: "http_port_t", 8008: "http_port_t",
            8009: "http_port_t", 8443: "http_port_t", 9000: "http_port_t",
            22: "ssh_port_t",
        }
    }
    assert host.plain_shells == [SEPorts.COMMAND]
    # The elevated re-read runs the *same* listing, wrapped whole in
    # ``sh -c`` so sudo elevates the compound read, not its first token.
    assert host.elevated_shells == [f"sh -c {shlex.quote(SEPorts.COMMAND)}"]


async def test_semodule_denial_marker_detected_in_stdout():
    """``semodule -lfull`` prints its ``Could not read`` libsemanage
    diagnostic to stdout on the demo hosts: the marker is searched in
    both streams, so a stdout-only denial still escalates. The canned
    elevated answer carries no valid module rows, which the total parser
    reads as the empty list -- the escalated shell itself is the proof."""
    host = DenialShellHost(denial_stdout=SEMODULE_DENIED_ERROR)
    modules = await Modules.process(host)
    assert modules == []
    assert host.elevated_shells == [f"sh -c {shlex.quote(Modules.COMMAND)}"]


async def test_file_context_mapping_denial_escalates_keeping_the_pipeline():
    """The fcontext read is a compound ``set -o pipefail && ... | grep``
    pipeline: the elevated re-read wraps it in ``sh -c`` verbatim."""
    host = DenialShellHost(denial_stderr=SEMANAGE_SEMANTIC_ERROR)
    await FileContextMapping.process(host, "/web(/.*)?")
    assert host.plain_shells == [FileContextMapping.command("/web(/.*)?")]
    command = FileContextMapping.command("/web(/.*)?")
    assert host.elevated_shells == [f"sh -c {shlex.quote(command)}"]


async def test_store_denial_in_stderr_only_still_escalates():
    """A denial carried only in stderr escalates the same way (the
    combined-stream search covers either stream)."""
    host = DenialShellHost(denial_stderr="semanage: Policy store cannot be accessed.\n")
    await SELogin.process(host)
    assert host.elevated_shells == [f"sh -c {shlex.quote(SELogin.COMMAND)}"]


async def test_store_read_success_never_escalates():
    """When the unprivileged read succeeds (a permissive or disabled
    host), no elevated shell is ever requested."""
    host = CannedShellHost(SEMANAGE_PORT_OUTPUT)
    await SEPorts.process(host)
    assert host.last_shell == SEPorts.COMMAND


async def test_store_read_other_failure_does_not_escalate():
    """A non-zero exit carrying no denial marker keeps its plain stdout --
    unrelated failures are not swept into the escalation path."""
    host = DenialShellHost(denial_stderr="some other failure\n")
    assert await SEPorts.process(host) == {}
    assert host.elevated_shells == []


async def test_store_read_missing_command_still_raises_not_found():
    """Exit 127 on a store read keeps the documented contract: a missing
    semanage raises ``CommandNotFoundError`` instead of escalating."""

    class AbsentSemanageHost(Host):
        def __init__(self):
            super().__init__(name="plain")

        async def run_shell_result(self, shell, *, tolerated_exit=False):
            assert tolerated_exit is True
            return SimpleNamespace(
                exit_status=127, stdout="", stderr="semanage: command not found"
            )

    with pytest.raises(CommandNotFoundError):
        await SEPorts.process(AbsentSemanageHost())


async def test_store_denial_without_privilege_degrades_to_empty():
    """A host with no escalation tool cannot make the store observable:
    the fact degrades to its empty answer instead of failing the gather."""

    class NoPrivilegeHost(DenialShellHost):
        def __init__(self):
            super().__init__(denial_stderr=SEMANAGE_SEMANTIC_ERROR)
            self.name = "nopriv"
            self.privilege = {}

        async def privilege_tool_probe(self, tool):
            return "absent"

    assert await SEPorts.process(NoPrivilegeHost()) == {}


# --- Facts: gather_fact fan-out ------------------------------------------------------


async def test_gather_fact_mode_reads_simulated_seams():
    """Across a simulated fleet each host answers from its own seam state,
    keyed by host name."""
    host1 = SimulatedHost(
        name="web1",
        selinux_mode=ModeInfo(mode="permissive", config_mode="enforcing", policy="mls"),
    )
    host2 = SimulatedHost(name="web2")
    modes = await gather_fact([host1, host2], Mode)
    assert modes == {
        "web1": ModeInfo(mode="permissive", config_mode="enforcing", policy="mls"),
        "web2": ModeInfo(mode="enforcing", config_mode="enforcing", policy="targeted"),
    }


async def test_gather_fact_booleans_over_canned_shells():
    """The fan-out drives every host's real-transport path with the same
    COMMAND and keys the parsed results by host name."""
    host1 = CannedShellHost(GETSEBOOL_ALL_OUTPUT)
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    booleans = await gather_fact([host1, host2], Booleans)
    assert booleans == {"web1": BOOLEANS_FACT, "web2": {}}
    assert host1.last_shell == Booleans.COMMAND
    assert host2.last_shell == Booleans.COMMAND


async def test_gather_fact_se_ports_fans_out_the_filters():
    """The protocol/type filters fan out to every host's seam read."""
    host1 = SimulatedHost(
        name="web1", selinux_ports={"tcp": {80: "http_port_t"}, "udp": {53: "dns_port_t"}}
    )
    host2 = SimulatedHost(name="web2")
    ports = await gather_fact([host1, host2], SEPorts, "tcp")
    assert ports == {"web1": {"tcp": {80: "http_port_t"}}, "web2": {}}


async def test_gather_fact_modules_reads_simulated_seams():
    host1 = SimulatedHost(
        name="web1",
        selinux_modules=[Module(name="myhttpd", priority=400, format="pp", enabled=True)],
    )
    host2 = SimulatedHost(name="web2")
    modules = await gather_fact([host1, host2], Modules)
    assert modules == {
        "web1": [Module(name="myhttpd", priority=400, format="pp", enabled=True)],
        "web2": [],
    }


# --- Private probes: _Which and _AutorelabelPending ----------------------------------


async def test_which_probe_reads_the_command_paths_seam():
    """The selinux-local ``server.Which`` stand-in reads the same
    ``command_paths`` seam: a named command resolves, an absent one None."""
    host = SimulatedHost(name="h", command_paths={"sepolicy": "/usr/bin/sepolicy"})
    assert await _Which.process(host, "sepolicy") == "/usr/bin/sepolicy"
    assert await _Which.process(host, "nosuchcommand") is None
    assert await _Which.process(SimulatedHost(name="h"), "sepolicy") is None


async def test_which_probe_over_the_real_transport():
    """On a real host the probe is ``command -v <name> || true``; the
    swallowed failure reads as None."""
    host = CannedShellHost("/usr/bin/sepolicy\n")
    assert await _Which.process(host, "sepolicy") == "/usr/bin/sepolicy"
    assert host.last_shell == "command -v sepolicy || true"
    assert await _Which.process(CannedShellHost(""), "sepolicy") is None


async def test_autorelabel_pending_reads_the_existing_files_seam():
    """The selinux-local ``files.FileExists`` stand-in reads the same
    ``existing_files`` seam: the flag's presence is membership."""
    assert await _AutorelabelPending.process(SimulatedHost(name="h")) is False
    host = SimulatedHost(name="h", existing_files={AUTORELABEL_PATH})
    assert await _AutorelabelPending.process(host) is True


async def test_autorelabel_pending_over_the_real_transport():
    """On a real host the probe is ``test -e /.autorelabel && echo yes``;
    a missing flag prints nothing and reads as False."""
    host = CannedShellHost("yes\n")
    assert await _AutorelabelPending.process(host) is True
    assert host.last_shell == "test -e /.autorelabel && echo yes"
    assert await _AutorelabelPending.process(CannedShellHost("")) is False


# --- Shared SimulatedHost fixtures ----------------------------------------------------

WEB_TARGET = "/web(/.*)?"


def _mapping_context(se_type: str) -> SeContext:
    return SeContext(user="system_u", role="object_r", type=se_type, level="s0")


# --- SimulatedHost: descriptor dispatch -----------------------------------------------


async def test_setsebool_seam_stores_the_bool():
    """The setsebool arm edits ``selinux_booleans``; ``persistent`` carries
    no separate simulated policy store."""
    host = SimulatedHost(name="h")
    await send_command(
        host, SetseboolCommand(boolean="some_boolean", value="on", persistent=True)
    )
    assert host.selinux_booleans == {"some_boolean": True}
    await send_command(host, SetseboolCommand(boolean="some_boolean", value="off"))
    assert host.selinux_booleans == {"some_boolean": False}


async def test_chcon_seam_seeds_and_edits_named_components():
    """An unlabelled path gains the stock context first; only the carried
    components change."""
    host = SimulatedHost(name="h")
    await send_command(host, ChconCommand(path="/web", se_type="httpd_sys_content_t"))
    assert host.selinux_file_contexts == {
        "/web": SeContext(
            user="system_u", role="object_r", type="httpd_sys_content_t", level="s0"
        )
    }
    await send_command(host, ChconCommand(path="/web", se_level="s0:c1"))
    assert host.selinux_file_contexts["/web"] == SeContext(
        user="system_u", role="object_r", type="httpd_sys_content_t", level="s0:c1"
    )


async def test_semanage_fcontext_seam_add_modify_delete():
    """Add seeds the stock context, modify changes the type only, delete
    drops the rule -- and existing file labels stay untouched throughout
    (the database-only write)."""
    host = SimulatedHost(
        name="h",
        selinux_file_contexts={"/web/index.html": dict(NET_CONF_CONTEXT)},
    )
    await send_command(
        host, SemanageFcontextCommand(target=WEB_TARGET, se_type="httpd_sys_content_t")
    )
    assert host.selinux_fcontext_mappings == {
        WEB_TARGET: _mapping_context("httpd_sys_content_t")
    }
    assert host.selinux_file_contexts["/web/index.html"] == NET_CONF_CONTEXT
    await send_command(
        host,
        SemanageFcontextCommand(target=WEB_TARGET, se_type="var_t", modify=True),
    )
    assert host.selinux_fcontext_mappings[WEB_TARGET]["type"] == "var_t"
    await send_command(
        host, SemanageFcontextCommand(target=WEB_TARGET, present=False)
    )
    assert host.selinux_fcontext_mappings == {}


async def test_semanage_port_seam_prunes_an_empty_protocol():
    """Add/modify store the pair; delete drops it and prunes a protocol
    left empty, so ``SEPorts`` never reports an empty dict."""
    host = SimulatedHost(name="h")
    await send_command(
        host, SemanagePortCommand(protocol="tcp", port=8080, se_type="http_port_t")
    )
    assert host.selinux_ports == {"tcp": {8080: "http_port_t"}}
    await send_command(
        host,
        SemanagePortCommand(
            protocol="tcp", port=8080, se_type="var_t", modify=True
        ),
    )
    assert host.selinux_ports == {"tcp": {8080: "var_t"}}
    await send_command(
        host, SemanagePortCommand(protocol="tcp", port=8080, present=False)
    )
    assert host.selinux_ports == {}


async def test_setenforce_seam_touches_the_runtime_mode_only():
    """The config-file mode and policy survive a runtime switch, exactly
    like the real setenforce."""
    host = SimulatedHost(name="h")
    await send_command(host, SetenforceCommand(mode="permissive"))
    assert host.selinux_mode == ModeInfo(
        mode="permissive", config_mode="enforcing", policy="targeted"
    )


async def test_semanage_login_seam_add_and_delete():
    """Add/modify store the universal ``*`` service; delete drops the
    login."""
    host = SimulatedHost(name="h")
    await send_command(
        host, SemanageLoginCommand(login="deploy", seuser="staff_u", mls_range="s0")
    )
    assert host.selinux_logins == {
        "deploy": SeLogin(seuser="staff_u", mls_range="s0", service="*")
    }
    await send_command(host, SemanageLoginCommand(login="deploy", present=False))
    assert host.selinux_logins == {}


async def test_semodule_seams_install_remove_and_enable():
    """Install derives the name from the package basename (``.cil`` format
    included), removal is priority-scoped, enable/disable flips every
    instance of the name."""
    host = SimulatedHost(name="h")
    await send_command(host, SemoduleInstallCommand(source="/root/myhttpd.pp"))
    await send_command(
        host, SemoduleInstallCommand(source="/root/zebra.cil", priority=200)
    )
    assert host.selinux_modules == [
        Module(name="myhttpd", priority=400, format="pp", enabled=True),
        Module(name="zebra", priority=200, format="cil", enabled=True),
    ]
    # A reinstall at the same name/priority replaces, never duplicates
    # (the replacement is appended, so the listing order changes).
    await send_command(host, SemoduleInstallCommand(source="/root/myhttpd.pp"))
    assert len(host.selinux_modules) == 2
    await send_command(host, SemoduleEnableCommand(name="myhttpd", present=False))
    myhttpd = next(e for e in host.selinux_modules if e["name"] == "myhttpd")
    assert myhttpd["enabled"] is False
    await send_command(host, SemoduleRemoveCommand(name="myhttpd", priority=200))
    assert len(host.selinux_modules) == 2  # no instance at that priority
    await send_command(host, SemoduleRemoveCommand(name="myhttpd", priority=400))
    assert host.selinux_modules == [
        Module(name="zebra", priority=200, format="cil", enabled=True)
    ]


async def test_semanage_permissive_seam_add_dedupes_and_delete():
    """Add appends without duplicates, delete removes."""
    host = SimulatedHost(name="h", selinux_permissive_domains=["cupsd_t"])
    await send_command(host, SemanagePermissiveCommand(domain="cupsd_t"))
    await send_command(host, SemanagePermissiveCommand(domain="my_daemon_t"))
    assert host.selinux_permissive_domains == ["cupsd_t", "my_daemon_t"]
    await send_command(
        host, SemanagePermissiveCommand(domain="cupsd_t", present=False)
    )
    assert host.selinux_permissive_domains == ["my_daemon_t"]


async def test_restorecon_seam_reapplies_the_database_to_the_tree():
    """The relabel arm matches covered paths against the fcontext rules
    with ``re.fullmatch``; an uncovered or unmatched path keeps its
    label."""
    host = SimulatedHost(
        name="h",
        selinux_file_contexts={
            "/web": dict(NET_CONF_CONTEXT),
            "/web/index.html": dict(NET_CONF_CONTEXT),
            "/other": dict(NET_CONF_CONTEXT),
        },
        selinux_fcontext_mappings={
            WEB_TARGET: _mapping_context("httpd_sys_content_t")
        },
    )
    await send_command(host, RestoreconCommand(path="/web"))
    relabelled = _mapping_context("httpd_sys_content_t")
    assert host.selinux_file_contexts == {
        "/web": relabelled,
        "/web/index.html": relabelled,
        "/other": NET_CONF_CONTEXT,
    }


async def test_restorecon_seam_without_recurse_covers_the_path_only():
    """``recurse=False`` relabels the exact path, not the tree under it."""
    host = SimulatedHost(
        name="h",
        selinux_file_contexts={
            "/web": dict(NET_CONF_CONTEXT),
            "/web/index.html": dict(NET_CONF_CONTEXT),
        },
        selinux_fcontext_mappings={
            WEB_TARGET: _mapping_context("httpd_sys_content_t")
        },
    )
    await send_command(host, RestoreconCommand(path="/web", recurse=False))
    assert host.selinux_file_contexts["/web"]["type"] == "httpd_sys_content_t"
    assert host.selinux_file_contexts["/web/index.html"] == NET_CONF_CONTEXT


async def test_autorelabel_seam_creates_the_flag():
    """The touch arm records the flag in ``existing_files``, which the
    ``_AutorelabelPending`` probe reads back."""
    host = SimulatedHost(name="h")
    await send_command(host, AutorelabelCommand())
    assert AUTORELABEL_PATH in host.existing_files
    assert await _AutorelabelPending.process(host) is True


# --- End to end: run_prepare + run_apply ----------------------------------------------


async def test_boolean_end_to_end_change_then_noop():
    """Through the driver: the setsebool executes under sudo and renders
    in the log; a second prepare sees the new value and plans no change."""

    def boolean_deploy(host):
        yield op(
            selinux.boolean,
            name="Allow httpd network connect",
            bool_name="httpd_can_network_connect",
            value="on",
            persistent=True,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], boolean_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        SetseboolCommand(
            boolean="httpd_can_network_connect", value="on", persistent=True
        ),
    )
    assert "$ sudo setsebool -P httpd_can_network_connect on" in format_log(report, show_commands=True)
    assert host.selinux_booleans == {"httpd_can_network_connect": True}
    _runtimes, plans2 = await run_prepare([host], boolean_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == (
        "boolean 'httpd_can_network_connect' already had the value 'on'"
    )


async def test_mode_end_to_end_switch_then_noop():
    """The runtime switch lands in the seam (config mode untouched) and a
    second prepare reads the host already permissive."""

    def permissive_deploy(host):
        yield op(selinux.mode, name="Troubleshoot permissive", mode="permissive", sudo=True)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], permissive_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.commands == (SetenforceCommand(mode="permissive"),)
    assert "$ sudo setenforce 0" in format_log(report, show_commands=True)
    assert host.selinux_mode == ModeInfo(
        mode="permissive", config_mode="enforcing", policy="targeted"
    )
    _runtimes, plans2 = await run_prepare([host], permissive_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "SELinux already in permissive mode"


async def test_port_end_to_end_add_then_noop():
    """The indirect (no sepolicy) dispatch through the driver: the label
    lands in the seam and a second prepare sees it set."""

    def port_deploy(host):
        yield op(
            selinux.port,
            name="Label 8080 as http",
            protocol="tcp",
            port_num=8080,
            se_type="http_port_t",
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], port_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.commands == (
        SemanagePortCommand(protocol="tcp", port=8080, se_type="http_port_t"),
    )
    assert "$ sudo semanage port -a -t http_port_t -p tcp 8080" in format_log(report, show_commands=True)
    assert host.selinux_ports == {"tcp": {8080: "http_port_t"}}
    _runtimes, plans2 = await run_prepare([host], port_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "setype for 'tcp/8080' is already 'http_port_t'"


async def test_login_end_to_end_map_then_noop():
    """The confined-user mapping lands in the seam and a second prepare
    reads it already mapped."""

    def login_deploy(host):
        yield op(
            selinux.login,
            name="Confine deploy",
            user="deploy",
            seuser="staff_u",
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], login_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.commands == (
        SemanageLoginCommand(login="deploy", seuser="staff_u", mls_range="s0"),
    )
    assert "$ sudo semanage login -a -s staff_u -r s0 deploy" in format_log(report, show_commands=True)
    assert host.selinux_logins == {
        "deploy": SeLogin(seuser="staff_u", mls_range="s0", service="*")
    }
    _runtimes, plans2 = await run_prepare([host], login_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == (
        "login 'deploy' already maps to 'staff_u' with range 's0'"
    )


async def test_module_end_to_end_install_then_disable_then_noop():
    """The module lifecycle through the driver: install lands enabled, a
    ``disabled`` request flips it, and a third prepare no-ops."""

    def install_deploy(host):
        yield op(
            selinux.module,
            name="Install myhttpd",
            module_name="myhttpd",
            source="/root/myhttpd.pp",
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], install_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.commands == (
        SemoduleInstallCommand(source="/root/myhttpd.pp", priority=400),
    )
    assert "$ sudo semodule -X 400 -i /root/myhttpd.pp" in format_log(report, show_commands=True)
    assert host.selinux_modules == [
        Module(name="myhttpd", priority=400, format="pp", enabled=True)
    ]
    _runtimes, plans2 = await run_prepare([host], install_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "module 'myhttpd' already present and enabled"

    def disable_deploy(host):
        yield op(
            selinux.module,
            name="Disable myhttpd",
            module_name="myhttpd",
            state="disabled",
            sudo=True,
        )

    runtimes, plans = await run_prepare([host], disable_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.commands == (SemoduleEnableCommand(name="myhttpd", present=False),)
    assert host.selinux_modules[0]["enabled"] is False
    _runtimes, plans2 = await run_prepare([host], disable_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "module 'myhttpd' already disabled"


async def test_mapping_then_restorecon_end_to_end_composition():
    """The documented pairing: the mapping writes the database, restorecon
    applies it to the tree, and the relabel is observable through
    ``FileContext``. A second prepare no-ops the mapping but restorecon
    stays changed -- its deliberate statelessness."""

    def web_deploy(host):
        yield op(
            selinux.file_context_mapping,
            name="Label /web persistently",
            target=WEB_TARGET,
            se_type="httpd_sys_content_t",
            sudo=True,
        )
        yield op(
            selinux.restorecon, name="Relabel /web", path="/web", sudo=True
        )

    host = SimulatedHost(
        name="h",
        selinux_file_contexts={"/web/index.html": dict(NET_CONF_CONTEXT)},
    )
    runtimes, plans = await run_prepare([host], web_deploy)
    assert plans["h"][0].changed
    assert plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    assert len(report.log) == 2
    log = format_log(report, show_commands=True)
    assert "$ sudo semanage fcontext -a -t httpd_sys_content_t '/web(/.*)?'" in log
    assert "$ sudo restorecon -R /web" in log
    assert host.selinux_file_contexts["/web/index.html"] == _mapping_context(
        "httpd_sys_content_t"
    )
    _runtimes, plans2 = await run_prepare([host], web_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == (
        "mapping for '/web(/.*)?' -> 'httpd_sys_content_t' already present"
    )
    assert plans2["h"][1].changed
    assert plans2["h"][1].reason == "restorecon will relabel '/web'"


async def test_permissive_domain_end_to_end_add_then_noop():
    """The exemption lands in the seam and a second prepare reads the
    domain already permissive."""

    def permissive_deploy(host):
        yield op(
            selinux.permissive_domain,
            name="Exempt cupsd",
            domain="cupsd_t",
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], permissive_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.commands == (SemanagePermissiveCommand(domain="cupsd_t", present=True),)
    assert "$ sudo semanage permissive -a cupsd_t" in format_log(report, show_commands=True)
    assert host.selinux_permissive_domains == ["cupsd_t"]
    _runtimes, plans2 = await run_prepare([host], permissive_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "domain 'cupsd_t' is already permissive"


async def test_autorelabel_end_to_end_flag_then_noop():
    """The boot flag lands in ``existing_files`` and a second prepare sees
    the relabel already pending."""

    def relabel_deploy(host):
        yield op(selinux.autorelabel, name="Relabel at next boot", sudo=True)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], relabel_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.commands == (AutorelabelCommand(),)
    assert "$ sudo touch /.autorelabel" in format_log(report, show_commands=True)
    assert AUTORELABEL_PATH in host.existing_files
    _runtimes, plans2 = await run_prepare([host], relabel_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == (
        "a full relabel is already pending (/.autorelabel exists)"
    )


async def test_boolean_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the change is planned but nothing
    runs, so the boolean store stays untouched."""

    def boolean_deploy(host):
        yield op(
            selinux.boolean,
            name="Allow httpd network connect",
            bool_name="httpd_can_network_connect",
            value="on",
            persistent=True,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}],
        boolean_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert planned.commands == (
        SetseboolCommand(
            boolean="httpd_can_network_connect", value="on", persistent=True
        ),
    )
    assert host.selinux_booleans == {}


# --- SelinuxConfigFile: the raw-content fact ------------------------------------------

# A stock-shaped /etc/selinux/config: the two active assignments plus the
# comment headers the distro ships (which the key pattern also matches --
# the recipe's replacement semantics clean them out with the assignments).
SELINUX_CONFIG_TEXT = """\
# This file controls the state of SELinux on the system.
# SELINUX= can take one of these three values:
SELINUX=enforcing
# SELINUXTYPE= can take one of these three values:
SELINUXTYPE=targeted
"""

CONFIG_PATH = "/etc/selinux/config"


async def test_selinux_config_file_seam_absent_reads_none():
    """The simulated seam reports an absent file as None, never \"\"."""
    host = SimulatedHost(name="h")
    assert await SelinuxConfigFile.process(host, CONFIG_PATH) is None


async def test_selinux_config_file_seam_empty_reads_empty_string():
    """An existing but empty file reads \"\" -- the marker distinction that
    keeps absence and emptiness apart."""
    host = SimulatedHost(name="h", remote_files={CONFIG_PATH: b""})
    assert await SelinuxConfigFile.process(host, CONFIG_PATH) == ""


async def test_selinux_config_file_seam_decodes_content():
    """The seam decodes the stored bytes verbatim -- comments, blank lines
    and ordering survive, because the fact never parses the text."""
    host = SimulatedHost(
        name="h", remote_files={CONFIG_PATH: SELINUX_CONFIG_TEXT.encode()}
    )
    assert await SelinuxConfigFile.process(host, CONFIG_PATH) == SELINUX_CONFIG_TEXT


async def test_selinux_config_file_gather_fact_forwards_the_path():
    """``gather_fact`` forwards the path argument to every host's read."""
    host1 = SimulatedHost(
        name="web1", remote_files={CONFIG_PATH: b"SELINUX=enforcing\n"}
    )
    host2 = SimulatedHost(name="web2")
    contents = await gather_fact([host1, host2], SelinuxConfigFile, CONFIG_PATH)
    assert contents == {"web1": "SELINUX=enforcing\n", "web2": None}


# --- selinux.config: the pure transform ------------------------------------------------


def test_set_config_value_absent_file_becomes_the_single_line():
    """None content gains just the unquoted assignment and a trailing newline."""
    assert _set_config_value(None, "SELINUX", "enforcing") == "SELINUX=enforcing\n"
    assert _set_config_value("", "SELINUX", "enforcing") == "SELINUX=enforcing\n"


def test_set_config_value_replaces_active_and_commented_assignments():
    """Every line the key pattern matches is dropped -- the active
    assignment and the commented ``# SELINUX=`` header alike, the recipe's
    replacement semantics -- and the wanted line appended; unrelated lines
    keep their order and text."""
    assert _set_config_value(SELINUX_CONFIG_TEXT, "SELINUX", "permissive") == (
        "# This file controls the state of SELinux on the system.\n"
        "# SELINUXTYPE= can take one of these three values:\n"
        "SELINUXTYPE=targeted\n"
        "SELINUX=permissive\n"
    )


def test_set_config_value_matches_whitespace_variants():
    """Leading whitespace, spaces around the ``=`` and a spaced comment
    marker all match the drop pattern."""
    content = "  SELINUX = enforcing\n#  SELINUX=disabled\nSELINUXTYPE=targeted\n"
    assert _set_config_value(content, "SELINUX", "permissive") == (
        "SELINUXTYPE=targeted\nSELINUX=permissive\n"
    )


def test_set_config_value_is_a_fixpoint():
    """The appended line matches the drop pattern, so a second pass
    reproduces the same content -- both phases derive the same bytes."""
    once = _set_config_value(SELINUX_CONFIG_TEXT, "SELINUX", "permissive")
    assert _set_config_value(once, "SELINUX", "permissive") == once


def test_set_config_value_keeps_a_matching_sole_assignment_byte_for_byte():
    """When the wanted line is the key's only assignment the content is
    returned unchanged -- position and trailing-newline state preserved,
    so a stock config whose value already matches is never rewritten."""
    content = "SELINUX=enforcing\nSELINUXTYPE=mls"
    assert _set_config_value(content, "SELINUX", "enforcing") == content
    # A commented sibling still counts as a second assignment: cleanup wins.
    content = "# SELINUX=disabled\nSELINUX=enforcing\n"
    assert _set_config_value(content, "SELINUX", "enforcing") == "SELINUX=enforcing\n"


def test_set_config_value_does_not_match_the_sibling_key():
    """The pattern is key-anchored: ``SELINUX`` never drops a
    ``SELINUXTYPE`` assignment or header."""
    content = "SELINUXTYPE=targeted\n# SELINUXTYPE= can take values\n"
    assert _set_config_value(content, "SELINUX", "enforcing") == (
        "SELINUXTYPE=targeted\n# SELINUXTYPE= can take values\nSELINUX=enforcing\n"
    )


# --- selinux.config: spool derivation and descriptors ----------------------------------


def test_config_spool_path_is_dest_derived_and_deterministic():
    """The same dest maps to the same spool in both phases, different dests
    never share one, and the name keeps the family prefix."""
    spool = _config_spool_path(CONFIG_PATH)
    assert spool == _config_spool_path(CONFIG_PATH)
    assert spool != _config_spool_path("/etc/selinux/other")
    assert spool.startswith("/tmp/reemote-selinux-config-")
    assert spool.endswith("/config")
    assert len(spool.rsplit("-", 1)[1].split("/")[0]) == 16


def test_selinux_config_upload_str_and_never_elevates():
    """The transfer has no ``shell()``; its loggable form is the ``__str__``
    rendering, and ``command_shell`` never prefixes it with an escalator."""
    spool = _config_spool_path(CONFIG_PATH)
    cmd = SelinuxConfigUploadCommand(content="SELINUX=enforcing\n", dest=spool)
    assert not hasattr(cmd, "shell")
    assert str(cmd) == f"scp <selinux config> -> {spool}"
    assert command_shell(cmd, sudo=True) == str(cmd)
    assert command_shell(cmd, su=True) == str(cmd)


def test_selinux_config_install_shell_and_elevation():
    """The install wraps the whole ``&&`` chain in ``sh -c`` so the
    escalator elevates every step, cleanup included."""
    spool = _config_spool_path(CONFIG_PATH)
    spool_dir = spool.rsplit("/", 1)[0]
    cmd = SelinuxConfigInstallCommand(spool=spool, dest=CONFIG_PATH)
    inner = (
        f"mkdir -p /etc/selinux && cp {spool} {CONFIG_PATH} && "
        f"chmod 0644 {CONFIG_PATH} && rm -rf {spool_dir}"
    )
    assert cmd.shell() == f"sh -c {shlex.quote(inner)}"
    assert command_shell(cmd, sudo=True) == f"sudo sh -c {shlex.quote(inner)}"
    assert command_shell(cmd, su=True) == f"su -c {shlex.quote(cmd.shell())}"


def test_selinux_config_install_quotes_paths_with_spaces():
    """A space-carrying directory proves the quoting (a space-free path is
    left unquoted by shlex.quote); assert through shlex.split, never a raw
    substring of the quoted wrapper."""
    cmd = SelinuxConfigInstallCommand(
        spool="/tmp/spool dir/config x", dest="/etc/seli nux/wei rd"
    )
    inner = shlex.split(cmd.shell())[2]
    assert "mkdir -p '/etc/seli nux'" in inner
    assert "cp '/tmp/spool dir/config x' '/etc/seli nux/wei rd'" in inner
    assert "chmod 0644 '/etc/seli nux/wei rd'" in inner
    assert "rm -rf '/tmp/spool dir'" in inner


# --- selinux.config: the operation ------------------------------------------------------


async def test_config_absorbs_global_kwargs():
    """The escalation flags op() normally strips are absorbed by
    ``**kwargs`` when the generator is driven directly."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in selinux.config(
            ctx, SELINUX="disabled", sudo=True, su=False, name="ignored"
        )
    ]
    assert ctx.changed
    assert commands[0].content == "SELINUX=disabled\n"


# --- selinux.config: the SimulatedHost seam ---------------------------------------------


async def test_config_upload_seam_writes_only_the_spool():
    """The upload arm stores the content at the spool path only -- the
    protected file is untouched until the install runs."""
    host = SimulatedHost(name="h")
    spool = _config_spool_path(CONFIG_PATH)
    await send_command(
        host,
        SelinuxConfigUploadCommand(content="SELINUX=permissive\n", dest=spool),
    )
    assert host.remote_files == {spool: b"SELINUX=permissive\n"}
    assert CONFIG_PATH not in host.existing_files


async def test_config_install_seam_moves_the_spool_and_refreshes_mode():
    """The install arm pops the spool, stores the bytes at the dest with
    existence/stats, and refreshes ``Mode``'s config_mode from the installed
    SELINUX assignment -- runtime mode and loaded policy survive."""
    host = SimulatedHost(name="h")
    spool = _config_spool_path(CONFIG_PATH)
    content = b"SELINUXTYPE=targeted\nSELINUX=permissive\n"
    host.remote_files[spool] = content
    await send_command(
        host, SelinuxConfigInstallCommand(spool=spool, dest=CONFIG_PATH)
    )
    assert spool not in host.remote_files
    assert host.remote_files[CONFIG_PATH] == content
    assert CONFIG_PATH in host.existing_files
    assert host.file_stats[CONFIG_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(content),
    }
    assert host.selinux_mode == ModeInfo(
        mode="enforcing", config_mode="permissive", policy="targeted"
    )


async def test_config_install_seam_tolerates_an_absent_spool():
    """An install without its upload changes nothing (the
    ``install_openrc_config_file`` tolerance)."""
    host = SimulatedHost(name="h")
    await send_command(
        host,
        SelinuxConfigInstallCommand(
            spool=_config_spool_path(CONFIG_PATH), dest=CONFIG_PATH
        ),
    )
    assert host.remote_files == {}
    assert host.existing_files == set()
    assert host.selinux_mode["config_mode"] == "enforcing"


async def test_config_install_seam_repeat_does_not_duplicate():
    """The refresh is content-based: installing the same spooled text again
    replaces the file verbatim, never appends a second assignment."""
    host = SimulatedHost(name="h")
    spool = _config_spool_path(CONFIG_PATH)
    content = b"SELINUX=permissive\n"
    for _ in range(2):
        host.remote_files[spool] = content
        await send_command(
            host, SelinuxConfigInstallCommand(spool=spool, dest=CONFIG_PATH)
        )
    assert host.remote_files[CONFIG_PATH] == content


async def test_config_install_seam_disabled_host_keeps_empty_config_mode():
    """A disabled subsystem's sestatus reports no config mode, so the
    install leaves the empty config_mode alone."""
    host = SimulatedHost(
        name="h",
        selinux_mode=ModeInfo(mode="disabled", config_mode="", policy=""),
    )
    spool = _config_spool_path(CONFIG_PATH)
    host.remote_files[spool] = b"SELINUX=enforcing\n"
    await send_command(
        host, SelinuxConfigInstallCommand(spool=spool, dest=CONFIG_PATH)
    )
    assert host.selinux_mode == ModeInfo(mode="disabled", config_mode="", policy="")


async def test_config_install_seam_without_selinux_line_keeps_config_mode():
    """A SELINUXTYPE-only install carries no SELINUX assignment, so the
    reported config mode survives (the loaded policy changes only at boot)."""
    host = SimulatedHost(name="h")
    spool = _config_spool_path(CONFIG_PATH)
    host.remote_files[spool] = b"SELINUXTYPE=mls\n"
    await send_command(
        host, SelinuxConfigInstallCommand(spool=spool, dest=CONFIG_PATH)
    )
    assert host.selinux_mode == ModeInfo(
        mode="enforcing", config_mode="enforcing", policy="targeted"
    )


# --- selinux.config: end to end ----------------------------------------------------------


async def test_config_end_to_end_change_then_noop():
    """Through the driver: the unprivileged scp spools the text, the
    elevated sh -c installs it, and a second prepare sees the fixpoint."""

    def config_deploy(host):
        yield op(
            selinux.config,
            name="Enforce targeted at boot",
            SELINUX="permissive",
            SELINUXTYPE="targeted",
            sudo=True,
        )

    host = SimulatedHost(
        name="h", remote_files={CONFIG_PATH: SELINUX_CONFIG_TEXT.encode()}
    )
    runtimes, plans = await run_prepare([host], config_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    spool = _config_spool_path(CONFIG_PATH)
    assert entry.commands == (
        SelinuxConfigUploadCommand(
            content=(
                "# This file controls the state of SELinux on the system.\n"
                "SELINUX=permissive\n"
                "SELINUXTYPE=targeted\n"
            ),
            dest=spool,
        ),
        SelinuxConfigInstallCommand(spool=spool, dest=CONFIG_PATH),
    )
    log = format_log(report, show_commands=True)
    assert f"$ scp <selinux config> -> {spool}" in log
    assert "$ sudo sh -c" in log
    assert host.remote_files[CONFIG_PATH] == entry.commands[0].content.encode()
    assert host.selinux_mode["config_mode"] == "permissive"
    _runtimes, plans2 = await run_prepare([host], config_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == (
        "/etc/selinux/config already sets SELINUX=permissive, SELINUXTYPE=targeted"
    )


async def test_config_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the pair is planned but nothing
    runs, so the file and the spool stay untouched."""

    def config_deploy(host):
        yield op(
            selinux.config,
            name="Enforce at boot",
            SELINUX="enforcing",
            sudo=True,
        )

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}],
        config_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert len(planned.commands) == 2
    assert host.remote_files == {}
    assert host.existing_files == set()


async def test_config_duplicate_requests_second_is_apply_phase_noop():
    """Two identical requests in one deploy: prepare plans both as changes
    (nothing is sent yet), apply's fresh per-step fact cache sees the first
    install and no-ops the second."""

    def config_deploy(host):
        yield op(selinux.config, name="First", SELINUX="permissive", sudo=True)
        yield op(selinux.config, name="Second", SELINUX="permissive", sudo=True)

    host = SimulatedHost(
        name="h", remote_files={CONFIG_PATH: b"SELINUX=enforcing\n"}
    )
    runtimes, plans = await run_prepare([host], config_deploy)
    assert plans["h"][0].changed
    assert plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert not second.changed
    assert second.reason == "/etc/selinux/config already sets SELINUX=permissive"
    assert host.remote_files[CONFIG_PATH] == b"SELINUX=permissive\n"


# --- KernelEnabled: grubby --info=ALL -------------------------------------------------


async def test_kernel_enabled_seam_defaults_and_projects_entry_states():
    assert await KernelEnabled.process(SimulatedHost(name="h")) is True
    assert (
        await KernelEnabled.process(
            SimulatedHost(name="h", selinux_kernel_entries=(True, True))
        )
        is True
    )
    assert (
        await KernelEnabled.process(
            SimulatedHost(name="h", selinux_kernel_entries=(False, False))
        )
        is False
    )
    assert (
        await KernelEnabled.process(
            SimulatedHost(name="h", selinux_kernel_entries=(True, False))
        )
        is None
    )
    assert (
        await KernelEnabled.process(
            SimulatedHost(name="h", selinux_kernel_entries=())
        )
        is None
    )


async def test_kernel_enabled_gather_fact_reads_the_seam():
    host = SimulatedHost(name="h", selinux_kernel_entries=(False,))
    assert await gather_fact([host], KernelEnabled) == {"h": False}


# --- selinux.kernel_enabled ---------------------------------------------------------


async def test_kernel_enabled_seam_updates_every_entry():
    host = SimulatedHost(name="h", selinux_kernel_entries=(True, False))
    await send_command(host, GrubbyCommand(enabled=False))
    assert host.selinux_kernel_entries == (False,)
    await send_command(host, GrubbyCommand(enabled=True))
    assert host.selinux_kernel_entries == (True,)


async def test_kernel_enabled_end_to_end_change_then_noop_and_restore():
    def deploy(host):
        yield op(selinux.kernel_enabled, name="Disable at boot", enabled=False, sudo=True)
        yield op(selinux.kernel_enabled, name="Disable again", enabled=False, sudo=True)

    host = SimulatedHost(name="h", selinux_kernel_entries=(True, True))
    runtimes, plans = await run_prepare([host], deploy)
    assert plans["h"][0].changed
    assert plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert first.commands == (GrubbyCommand(enabled=False),)
    assert not second.changed
    assert host.selinux_kernel_entries == (False,)

    # The example's restore contract: the captured original state converges
    # back through the same public operation and fact.
    await send_command(host, GrubbyCommand(enabled=True))
    assert await KernelEnabled.process(host) is True


async def test_kernel_enabled_exports_are_public():
    import reemote

    assert reemote.KernelEnabled is KernelEnabled
    assert reemote.GrubbyCommand is GrubbyCommand
    assert "KernelEnabled" in reemote.__all__
    assert "GrubbyCommand" in reemote.__all__
    assert selinux.KernelEnabled is KernelEnabled
    assert selinux.GrubbyCommand is GrubbyCommand
    assert "kernel_enabled" in selinux.__all__
