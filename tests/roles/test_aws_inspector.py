# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``aws_inspector`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, aws_inspector(v), host_factory=...)``. The load-bearing
assertion is the corpus standard: run the role, then run it *again* against the
same persistent hosts, and the second pass reports no change anywhere -- with
the installer act absent entirely (the ``creates:`` gate closed), which only the
in-stream barriers can prove.

Two simulation limits are bridged explicitly, because the in-memory host models
no real subsystem (each is a *simulation* limit, not a library bug):

* the vendor installer's *effect*: the real ``bash <installer>`` writes
  ``/etc/init.d/awsagent`` and registers the unit; an ``act`` barrier mutates
  nothing. The ``installer_effect`` fixture wraps ``SimulatedHost._run_shell``
  so a *successful* run of exactly that shell plants the init script -- inside
  the same drain, because ``run_waves`` has no between-pass gap for the next
  wave's ``FileExists`` read and service request to see.
* the control-side fetch: ``files.download`` reads the URL through
  ``files._fetch_url_bytes`` (the same seam ``test_repo_epel`` patches), so the
  canned body needs no network. The installer body is valid UTF-8, so it rides
  download's text (``FileContents``) idempotence path.

The act barrier's shell key is the verbatim ``sudo`` rendering -- the literal
``"sudo "`` prefix ``_build_sudo_command`` prepends -- and an unseeded shell
raises ``UnseededShellResult``, so every target host seeds the installer
command up front.

The inventory carries three witnesses: the ``ubuntu`` host the role acts on
with the test's overrides, a ``web1`` RedHat host on bare defaults (family
parity -- the same stream must run there), and an ``alpine`` host the role
never touches (D1).
"""

from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.modules.files import files as files_module
from reemote.roles import AwsInspectorVars, aws_inspector
from reemote.roles.aws_inspector import ENV_PATH, INIT_SCRIPT, render_agent_env
from reemote.rolevars import RoleVarsError, resolve_vars
from tests.simulated_host import SimulatedHost

INSTALLER_URL = "https://inspector-agent.amazonaws.com/linux/latest/install"
INSTALLER = "/tmp/aws_inspector_agent_installer"
# The verbatim sudo rendering of the installer act (D4): the literal prefix
# ``_build_sudo_command`` prepends.
INSTALLER_SHELL = f"sudo bash {INSTALLER}"

# A valid-UTF-8 installer body: files.download decodes it and rides install's
# text (FileContents) idempotence path.
FAKE_INSTALLER = b"#!/bin/sh\necho 'AWS Inspector agent installer'\n"

DOWNLOAD_NAME = "Download AWS Inspector agent installer."
PROXY_NAME = "Configure proxy if necessary"
INSTALL_NAME = "Ensure AWS Inspector agent is installed."
SERVICE_NAME = "Ensure awsagent service is running."
HANDLER_NAME = "Restart awsagent (handler)"

ENV_TEXT = (
    "export https_proxy=127.0.0.1:8080\n"
    "export http_proxy=127.0.0.1:8080\n"
    "export no_proxy=169.254.169.254\n"
)


@pytest.fixture
def canned_fetch(monkeypatch):
    """Replace the control-side installer fetch with a canned-body stub.

    ``files.download`` looks ``_fetch_url_bytes`` up as a module global at call
    time, so patching the module attribute redirects it. Returns the list of
    URLs the stub was called with, so a test can prove the dry pass fetches
    nothing -- and that a converged host re-fetches to compare content while
    installing nothing (D2).
    """
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        if url in (INSTALLER_URL, "https://example.test/install"):
            return FAKE_INSTALLER
        raise AssertionError(f"unexpected fetch URL: {url}")

    monkeypatch.setattr(files_module, "_fetch_url_bytes", fake_fetch)
    return fetched


@pytest.fixture
def installer_effect(monkeypatch):
    """Model the file an installer run leaves behind.

    The real ``bash <installer>`` writes ``/etc/init.d/awsagent``; an act
    barrier's ``Result`` is data and the simulation mutates nothing. The
    wrapper plants the init script at the moment the shell runs -- inside the
    same drain, which is where the next wave's ``FileExists`` read looks -- and
    only on a zero exit, exactly like the vendor script.
    """
    original = SimulatedHost._run_shell

    async def run_shell(self: SimulatedHost, shell: str) -> Any:
        result = await original(self, shell)
        if shell == INSTALLER_SHELL and result.exit_status == 0:
            _regular_file(self, INIT_SCRIPT, b"#!/bin/sh\n# awsagent\n", 755)
        return result

    monkeypatch.setattr(SimulatedHost, "_run_shell", run_shell)


def _regular_file(host: SimulatedHost, path: str, data: bytes, mode: int) -> None:
    """Seed an existing regular file: content, existence and stat metadata."""
    host.remote_files[path] = data
    host.existing_files.add(path)
    host.file_stats[path] = {
        "user": "root",
        "group": "root",
        "mode": mode,
        "size": len(data),
    }


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A three-host inventory: the Ubuntu target, a RedHat twin, an Alpine witness.

    The role variables ride on the ``ubuntu`` entry's ``roles`` mapping under
    ``aws_inspector``, written with the model's bare field names, which is what
    ``resolve_vars(AwsInspectorVars, "aws_inspector", inventory)`` binds, so a
    test changes a variable exactly the way an operator does. ``web1`` keeps the
    bare defaults (the family-parity witness), ``alpine`` has no mapping at all.
    """
    entry: dict[str, Any] = {
        "host": "ubuntu",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.11",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
        "group": "ubuntu",
        "roles": {
            "aws_inspector": {
            },
        },
    }
    entry["roles"]["aws_inspector"].update(overrides)
    return [
        entry,
        {
            "host": "web1",
            "family": "RedHat",
            "connection": {"address": "192.0.2.10", "username": "supervisor"},
            "group": "centos",
        },
        {
            "host": "alpine",
            "family": "Alpine",
            "connection": {"address": "192.0.2.12", "username": "alpine"},
            "group": "alpine",
        },
    ]


def make_hosts(
    inventory: list[dict[str, Any]],
    *,
    installed: bool = False,
    env_text: str | None = None,
    installer_exit: int = 0,
) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded targets.

    Only the two target-family hosts get the seeding: the Alpine entry keeps its
    stock simulated state, so a role that reached it would be caught by the
    untouched-store assertions. ``installed`` pre-creates the init script (the
    converged ``creates:`` gate), ``env_text`` pre-seeds the proxy fragment, and
    ``installer_exit`` is the canned installer exit status the act barrier
    reads.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") in ("Ubuntu", "RedHat"):
            host.shell_results[INSTALLER_SHELL] = {
                "exit_status": installer_exit,
                "stdout": "",
                "stderr": "" if installer_exit == 0 else "network unreachable",
            }
            if installed:
                _regular_file(host, INIT_SCRIPT, b"#!/bin/sh\n# awsagent\n", 755)
            if env_text is not None:
                _regular_file(host, ENV_PATH, env_text.encode("utf-8"), 644)
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve the role's variables and run one wave pass against persistent hosts.

    The same ``Host`` objects come back for every entry, so state survives from
    one pass to the next -- which is the whole point of the second run.
    """
    v = resolve_vars(AwsInspectorVars, "aws_inspector", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, aws_inspector(v), host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def entry_named(report: Any, name: str, host: str = "ubuntu") -> Any:
    """The one log entry with *name* on *host*."""
    return next(
        entry
        for entry in report.merged().log
        if entry.name == name and entry.host == host
    )


def host_records(report: Any, host: str) -> list[Any]:
    """Every record (request step or barrier) attributed to *host*."""
    return [record for record in report.records if record.host == host]


def barriers_of(report: Any, host: str) -> list[Any]:
    """Just the barrier records of *host*, in wave order."""
    return [record.barrier for record in host_records(report, host) if record.barrier]


# --- the first pass really installs the agent ---------------------------------


async def test_first_pass_installs_agent(canned_fetch, installer_effect):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # The download and the service state ran and reported a change.
    assert entry_named(report, DOWNLOAD_NAME).changed
    assert entry_named(report, SERVICE_NAME).changed

    # The installer act ran exactly once, through the sudo rendering, and its
    # simulated effect planted the init script the gate reads.
    assert host.ran_shells == [INSTALLER_SHELL]
    assert host.remote_files[INSTALLER] == FAKE_INSTALLER
    assert INIT_SCRIPT in host.existing_files

    # The unit ended running and enabled.
    assert host.services["awsagent.service"] == "active"
    assert "awsagent.service" in host.enabled_services

    # The default path never notifies: no proxy request, no handler entry.
    assert PROXY_NAME not in [e.name for e in report.merged().log]
    assert HANDLER_NAME not in [e.name for e in report.merged().log]
    # One control-side fetch per target host (the Alpine witness fetched nothing).
    assert canned_fetch == [INSTALLER_URL, INSTALLER_URL]


async def test_barrier_layout_is_checkpoint_then_gate_then_act(
    canned_fetch, installer_effect
):
    """One checkpoint, one fact gate, one act -- in that order, not requests.

    The ``act`` barrier is neither a planned request nor a changed-log entry,
    so the stream's shape is asserted on the barrier records themselves.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    barriers = barriers_of(report, "ubuntu")
    assert [type(b).__name__ for b in barriers] == [
        "CheckpointRequest",
        "FactRequest",
        "ActionRequest",
    ]
    assert [b.name for b in barriers] == ["configure done", "", INSTALL_NAME]
    # The wave number rides the record, not the barrier: the checkpoint closes
    # wave 0, the gate wave 1, the act wave 2.
    assert [r.wave for r in host_records(report, "ubuntu") if r.barrier] == [0, 1, 2]

    # The two requests of the default path: the download, then the service.
    assert [e.name for e in report.merged().log if e.host == "ubuntu"] == [
        DOWNLOAD_NAME,
        SERVICE_NAME,
    ]


async def test_redhat_host_runs_the_same_stream(canned_fetch, installer_effect):
    """Family parity (D1): the RedHat twin on bare defaults installs identically."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["web1"]

    assert entry_named(report, DOWNLOAD_NAME, host="web1").changed
    assert entry_named(report, SERVICE_NAME, host="web1").changed
    assert host.ran_shells == [INSTALLER_SHELL]
    assert INIT_SCRIPT in host.existing_files
    assert host.services["awsagent.service"] == "active"


async def test_off_family_host_emits_nothing(canned_fetch, installer_effect):
    """The family guard is the body's opening ``if``, not a ``when`` on each op."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    skipped = hosts["alpine"]
    assert host_records(report, "alpine") == []
    assert [e for e in report.merged().log if e.host == "alpine"] == []
    assert skipped.remote_files == {}
    assert skipped.existing_files == set()
    assert skipped.ran_shells == []
    # Only the two target hosts fetched, so two bodies, not three.
    assert canned_fetch == [INSTALLER_URL, INSTALLER_URL]


# --- the proxy branch and its handler ------------------------------------------


async def test_proxy_enabled_writes_env_and_fires_handler(canned_fetch, installer_effect):
    inventory = make_inventory(proxy_enabled=True)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert entry_named(report, PROXY_NAME).changed
    # Byte-identical to an Ansible render of templates/awsagent.env.j2 (D3).
    assert host.remote_files[ENV_PATH] == ENV_TEXT.encode("utf-8")
    assert host.file_stats[ENV_PATH]["mode"] == 644
    assert host.file_stats[ENV_PATH]["user"] == "root"

    # The notification fired: the handler shares the service wave, after it.
    assert entry_named(report, HANDLER_NAME).changed
    ordered = [e.name for e in report.merged().log if e.host == "ubuntu"]
    assert ordered == [DOWNLOAD_NAME, PROXY_NAME, SERVICE_NAME, HANDLER_NAME]
    # The handler shares the service wave: no barrier separates them, which is
    # what keeps the notification readable by the earlier checkpoint.
    wave_of = {
        record.log.name: record.wave
        for record in report.records
        if record.log is not None and record.host == "ubuntu"
    }
    assert wave_of[SERVICE_NAME] == wave_of[HANDLER_NAME]


async def test_proxy_rerun_converges_and_the_handler_wave_disappears(
    canned_fetch, installer_effect
):
    """The second pass rewrites nothing, so ``NOTIFYING`` matches no change (D7)."""
    inventory = make_inventory(proxy_enabled=True)
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert entry_named(first, HANDLER_NAME).changed

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert HANDLER_NAME not in [e.name for e in second.merged().log]
    assert [e.name for e in second.merged().log if e.host == "ubuntu"] == [
        DOWNLOAD_NAME,
        PROXY_NAME,
        SERVICE_NAME,
    ]


async def test_proxy_drift_rewrites_and_notifies_again(canned_fetch, installer_effect):
    inventory = make_inventory(proxy_enabled=True, https_proxy="proxy.internal:3128")
    drifted = ENV_TEXT.replace("127.0.0.1:8080", "old-proxy:3128", 1)
    hosts = make_hosts(inventory, installed=True, env_text=drifted)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert entry_named(report, PROXY_NAME).changed
    assert entry_named(report, HANDLER_NAME).changed
    assert host.remote_files[ENV_PATH].decode("utf-8") == render_agent_env(
        AwsInspectorVars(proxy_enabled=True, https_proxy="proxy.internal:3128")
    )
    # The gate was already closed, so the installer act never ran.
    assert host.ran_shells == []


# --- convergence -----------------------------------------------------------------


async def test_second_pass_changes_nothing(canned_fetch, installer_effect):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    # The installer never runs again (gate closed), but the URL is re-fetched
    # to compare content -- the "latest" rolling URL has no checksum (D2).
    assert hosts["ubuntu"].ran_shells == [INSTALLER_SHELL]
    assert hosts["web1"].ran_shells == [INSTALLER_SHELL]
    assert canned_fetch == [INSTALLER_URL] * 4
    assert (
        entry_named(second, DOWNLOAD_NAME).reason
        == f"content already up to date ({INSTALLER})"
    )


async def test_installed_host_skips_the_act(canned_fetch, installer_effect):
    """The ``creates:`` gate: an installed host emits no installer act at all."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, installed=True)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert [type(b).__name__ for b in barriers_of(report, "ubuntu")] == [
        "CheckpointRequest",
        "FactRequest",
    ]
    assert host.ran_shells == []
    assert INSTALL_NAME not in [b.name for b in barriers_of(report, "ubuntu") if b.name]
    # The download and the service task still run (they are idempotent, not gated).
    assert [e.name for e in report.merged().log if e.host == "ubuntu"] == [
        DOWNLOAD_NAME,
        SERVICE_NAME,
    ]


async def test_dry_preview_parks_at_the_checkpoint(canned_fetch, installer_effect):
    """``dry`` plans the download wave and stops at the first barrier.

    The role's first item is a request, so the preview plans wave 0 -- fetching
    nothing control-side, applying nothing -- then parks on the checkpoint.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]

    report = await run_role(inventory, hosts, dry=True)

    assert changed_entries(report) == []
    assert host.remote_files == {}
    assert host.existing_files == set()
    assert host.services == {}
    assert host.ran_shells == []


# --- the opt-in gates --------------------------------------------------------------


async def test_role_test_mode_skips_install_and_service(canned_fetch, installer_effect):
    """``aws_inspector_role_test_mode`` skips tasks 3 and 4 entirely (D5)."""
    inventory = make_inventory(role_test_mode=True)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert [e.name for e in report.merged().log if e.host == "ubuntu"] == [
        DOWNLOAD_NAME
    ]
    assert [type(b).__name__ for b in barriers_of(report, "ubuntu")] == [
        "CheckpointRequest"
    ]
    assert host.ran_shells == []
    assert INIT_SCRIPT not in host.existing_files
    assert host.services == {}


async def test_role_test_mode_proxy_still_notifies(canned_fetch, installer_effect):
    """Upstream runs handlers at the end of the play even in test mode: the
    proxy fragment still writes and still queues the restart, while the
    installer and the service task stay skipped."""
    inventory = make_inventory(role_test_mode=True, proxy_enabled=True)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert [e.name for e in report.merged().log if e.host == "ubuntu"] == [
        DOWNLOAD_NAME,
        PROXY_NAME,
        HANDLER_NAME,
    ]
    assert host.remote_files[ENV_PATH] == ENV_TEXT.encode("utf-8")
    assert host.ran_shells == []


async def test_state_stopped_stops_the_unit(canned_fetch, installer_effect):
    inventory = make_inventory(state="stopped")
    hosts = make_hosts(inventory, installed=True)
    host = hosts["ubuntu"]
    host.services["awsagent.service"] = "active"

    report = await run_role(inventory, hosts)
    assert entry_named(report, SERVICE_NAME).changed
    assert host.services["awsagent.service"] == "inactive"


async def test_enabled_false_is_honored(canned_fetch, installer_effect):
    """D6: upstream's task hardcodes ``enabled: true``; the role honors the var."""
    inventory = make_inventory(enabled=False)
    hosts = make_hosts(inventory, installed=True)
    host = hosts["ubuntu"]

    report = await run_role(inventory, hosts)
    assert entry_named(report, SERVICE_NAME).changed
    assert host.services["awsagent.service"] == "active"
    assert "awsagent.service" not in host.enabled_services


# --- the fail-fast gate -------------------------------------------------------------


async def test_installer_failure_raises_before_the_service_wave(
    canned_fetch, installer_effect
):
    """A non-zero installer exit is data the body fail-checks (D4): the play
    fails exactly like the unguarded Ansible ``command`` task, and the unit is
    never touched."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, installer_exit=1)

    with pytest.raises(ValueError, match="installer failed"):
        await run_role(inventory, hosts)

    host = hosts["ubuntu"]
    assert host.ran_shells == [INSTALLER_SHELL]
    assert INIT_SCRIPT not in host.existing_files
    assert host.services == {}


# --- custom variables -----------------------------------------------------------------


async def test_custom_url_and_dest_are_used_verbatim(canned_fetch, installer_effect):
    inventory = make_inventory(
        url="https://example.test/install",
        installer_dest="/var/tmp/aws-installer",
    )
    hosts = make_hosts(inventory)
    # The custom shell key tracks the custom dest.
    hosts["ubuntu"].shell_results["sudo bash /var/tmp/aws-installer"] = {
        "exit_status": 0,
        "stdout": "",
        "stderr": "",
    }

    report = await run_role(inventory, hosts)
    entry = entry_named(report, DOWNLOAD_NAME)
    assert entry.changed
    assert hosts["ubuntu"].remote_files["/var/tmp/aws-installer"] == FAKE_INSTALLER
    assert hosts["ubuntu"].ran_shells == ["sudo bash /var/tmp/aws-installer"]
    assert "/tmp/aws_inspector_agent_installer" not in hosts["ubuntu"].remote_files


# --- the pure half, unit-tested directly -----------------------------------------------


def test_render_agent_env_is_byte_identical_to_the_template():
    """The f-string render equals an Ansible render of awsagent.env.j2 (D3)."""
    assert render_agent_env(AwsInspectorVars()) == ENV_TEXT


def test_vars_defaults():
    v = AwsInspectorVars()

    assert v.url == INSTALLER_URL
    assert v.installer_dest == INSTALLER
    assert v.state == "started"
    assert v.enabled is True
    assert v.role_test_mode is False
    assert v.proxy_enabled is False
    assert (v.https_proxy, v.http_proxy, v.no_proxy) == (
        "127.0.0.1:8080",
        "127.0.0.1:8080",
        "169.254.169.254",
    )


def test_vars_reject_bad_values():
    with pytest.raises(ValidationError, match="http"):
        AwsInspectorVars(url="ftp://mirror.example/install")
    with pytest.raises(ValidationError, match="absolute"):
        AwsInspectorVars(installer_dest="relative/installer")
    with pytest.raises(ValidationError, match="non-empty"):
        AwsInspectorVars(https_proxy="")
    with pytest.raises(ValidationError, match="state"):
        AwsInspectorVars(state="enabled")


def test_vars_are_frozen_and_reject_unknown_fields():
    v = AwsInspectorVars()
    with pytest.raises(ValidationError):
        v.proxy_enabled = True  # type: ignore[misc]
    with pytest.raises(ValidationError):
        AwsInspectorVars(aws_inspector_proxy_enabled=True)  # the Ansible name


def test_inventory_binds_the_prefixed_variables():
    inventory = make_inventory(proxy_enabled="yes")
    v = resolve_vars(AwsInspectorVars, "aws_inspector", inventory)

    assert v["ubuntu"].proxy_enabled is True
    # The other hosts' entries carry no mapping: the defaults apply.
    assert v["web1"] == AwsInspectorVars()


def test_typoed_role_variable_is_reported_not_ignored():
    inventory = make_inventory(proxy_enbled=True)

    with pytest.raises(RoleVarsError, match="proxy_enbled"):
        resolve_vars(AwsInspectorVars, "aws_inspector", inventory)


# --- the wave tree (§7.2) -------------------------------------------------------

# Pinned from a real simulated run over the default path (two target hosts, the
# Alpine witness appearing nowhere). The ``configure done`` line reports the
# wave's *changed-host* count -- the raw checkpoint outcome; the NOTIFYING
# filter is the body's own ``changed_hosts`` read, visible here only through
# the handler's absence. The two ``scp`` spool directories are content-
# addressed, identical across the hosts because the bodies are.
FIRST_PASS_TREE = """(root)
  wave 0
    ubuntu: Download AWS Inspector agent installer. [changed: content /tmp/aws_inspector_agent_installer is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-65953a3c4c25c709/content
        $ sudo sh -c 'mkdir -p /tmp && cp /tmp/reemote-install-65953a3c4c25c709/content /tmp/aws_inspector_agent_installer && chmod 644 /tmp/aws_inspector_agent_installer && rm -rf /tmp/reemote-install-65953a3c4c25c709'
    web1: Download AWS Inspector agent installer. [changed: content /tmp/aws_inspector_agent_installer is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-65953a3c4c25c709/content
        $ sudo sh -c 'mkdir -p /tmp && cp /tmp/reemote-install-65953a3c4c25c709/content /tmp/aws_inspector_agent_installer && chmod 644 /tmp/aws_inspector_agent_installer && rm -rf /tmp/reemote-install-65953a3c4c25c709'
    barrier: configure done → 2 hosts notified
    barrier: configure done → 2 hosts notified
  wave 1
    barrier: FileExists → False
    barrier: FileExists → False
  wave 2
    barrier: Ensure AWS Inspector agent is installed. → {'exit_status': 0, 'stdout': '', 'stderr': ''}
    barrier: Ensure AWS Inspector agent is installed. → {'exit_status': 0, 'stdout': '', 'stderr': ''}
  wave 3
    ubuntu: Ensure awsagent service is running. [changed: awsagent.service not running (None), will start; awsagent.service not enabled, will enable]
        $ sudo systemctl start awsagent.service
        $ sudo systemctl enable awsagent.service
    web1: Ensure awsagent service is running. [changed: awsagent.service not running (None), will start; awsagent.service not enabled, will enable]
        $ sudo systemctl start awsagent.service
        $ sudo systemctl enable awsagent.service"""

CONVERGED_TREE = """(root)
  wave 0
    ubuntu: Download AWS Inspector agent installer. [no change: content already up to date (/tmp/aws_inspector_agent_installer)]
    web1: Download AWS Inspector agent installer. [no change: content already up to date (/tmp/aws_inspector_agent_installer)]
    barrier: configure done → 0 hosts notified
    barrier: configure done → 0 hosts notified
  wave 1
    barrier: FileExists → True
    barrier: FileExists → True
  wave 2
    ubuntu: Ensure awsagent service is running. [no change: awsagent.service already running; awsagent.service already enabled]
    web1: Ensure awsagent service is running. [no change: awsagent.service already running; awsagent.service already enabled]"""


async def test_tree_snapshot(canned_fetch, installer_effect):
    """The whole run as one tree: four waves fresh, three converged (§7.2).

    The second tree is what a rerun prints -- the installer act is gone (the
    gate closed), and the download no-ops on content while still re-fetching
    it (D2). It is also the preview ``dry`` deliberately refuses to fake.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)

    assert first.tree() == FIRST_PASS_TREE

    second = await run_role(inventory, hosts)
    assert second.tree() == CONVERGED_TREE


PROXY_HANDLER_TAIL = """    ubuntu: Restart awsagent (handler) [changed: awsagent.service already running; awsagent.service will restart]
        $ sudo systemctl restart awsagent.service"""


async def test_proxy_tree_shares_the_service_wave(canned_fetch, installer_effect):
    """The notified host's handler rides the service wave, not a fifth one.

    Full-wave equality is already pinned for the default path; this asserts
    the proxy branch's tail -- service then handler in wave 3 -- by suffix.
    """
    inventory = make_inventory(proxy_enabled=True)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    tree = report.tree()
    assert tree.endswith(PROXY_HANDLER_TAIL)
    # The wave the handler sits in is the last one opened -- wave 3, the
    # service's -- and no fifth wave exists.
    head = tree.split(PROXY_HANDLER_TAIL)[0]
    assert head.rsplit("wave", 1)[-1].lstrip().startswith("3")
    assert "wave 4" not in tree
    # The rerun: env converged, no notification, the handler line is gone.
    second = await run_role(inventory, hosts)
    assert HANDLER_NAME not in [e.name for e in second.merged().log]
