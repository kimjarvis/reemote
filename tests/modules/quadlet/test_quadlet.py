# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remaining Class C pytests for Quadlet (fixture-inexpressible behaviors).

Native YAML fixtures under ``tests/fixtures/modules/quadlet/`` cover all five
public facts, both private idempotence facts (``_QuadletConfFile`` and
``_QuadletDirectory`` via explicit submodule ``target``s) and all five operations
(``unit``, ``directory``, ``validate``, ``service``, ``prune``): shell command
strings, stdout parsers, INI rendering, idempotent command lists and exact
``ctx.reason`` strings, op-body ``ValueError``/``OperationError`` raises and
sudo/su/doas elevation. Pytests stay here for public export and descriptor
hashability contracts, ``bash -n`` shell grammar checks, transport exception
classification (exit 127 ``CommandNotFoundError``, ``PrivilegeError``) that the
fact harness cannot assert, ``SimulatedHost`` seam reads/copy semantics and
private-fact seam shapes, run-as identity (``sudo_user``/``su_user``/``doas_user``)
in ``_QuadletDirectory``'s real transport read, ``QuadletFileUploadCommand``
``transfer()`` and ``__str__``, unknown ``**kwargs`` absorption, and multi-step
``run``/``run_prepare``+``run_apply`` SimulatedHost convergence.
"""


import shlex
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import reemote
from reemote.core import FactCache, OpContext, op
from reemote.drivers import format_log, format_plan, run, run_apply, run_prepare
from reemote.hosts import CommandNotFoundError, Host, PrivilegeError
from reemote.modules import quadlet
from reemote.modules.quadlet.quadlet import (
    QUADLET_SUFFIXES,
    QuadletDirectoryCommand,
    QuadletFileInstallCommand,
    QuadletFileRemoveCommand,
    QuadletFileUploadCommand,
    QuadletGeneratedUnits,
    QuadletGeneratorPath,
    QuadletLint,
    QuadletRemoveTreeCommand,
    QuadletSystemctlCommand,
    QuadletUnits,
    QuadletValidateCommand,
    UserLingerEnabled,
    _QuadletConfFile,
    _QuadletDirectory,
    _render_quadlet_ini,
)
from tests.simulated_host import SimulatedHost


class CannedTransportHost(Host):
    """Record the shells the real transport renders, answering them cannedly.

    Overrides ``_run_shell`` -- the one seam both ``run_shell`` and
    ``run_shell_privileged_result`` build on -- so a flagged read is checked
    against the command ``Host`` actually escalates (``sudo sh -c '...'``) and
    against its own 127/privilege classification, not a stub's guess at either.
    """

    def __init__(
        self,
        stdout: str = "",
        *,
        exit_status: int = 0,
        stderr: str = "",
        privilege: dict | None = None,
    ):
        super().__init__(name="canned", privilege=privilege or {})
        self._stdout = stdout
        self._exit_status = exit_status
        self._stderr = stderr
        self.shells: list[str] = []

    async def _run_shell(self, shell: str) -> SimpleNamespace:
        self.shells.append(shell)
        return SimpleNamespace(
            exit_status=self._exit_status, stdout=self._stdout, stderr=self._stderr
        )


DENIAL = "open /run/containers/systemd: permission denied"


# The nested-tuple spelling ``quadlet.unit`` stores (a ``dict`` cannot key an
# ``OperationRequest``). Rendered it is the INI text ``_render_quadlet_ini`` emits.
SECTIONS = (
    (
        "Container",
        (
            ("Image", "docker.io/library/nginx:alpine"),
            ("PublishPort", ("8080:80", "9090:90")),
        ),
    ),
    ("Service", (("Restart", "always"),)),
)


async def materialize(host, operation, **kwargs):
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [command async for command in operation(ctx, **kwargs)]
    return ctx, commands


async def test_quadlet_lint_and_linger_seams():
    lint_host = SimulatedHost(name="h", quadlet_lint=[{"message": "boom"}])
    assert await QuadletLint.process(lint_host) == [{"message": "boom"}]

    linger_host = SimulatedHost(name="h", quadlet_linger={"kim"})
    assert await UserLingerEnabled.process(linger_host, "kim") is True
    assert await UserLingerEnabled.process(linger_host, "root") is False


async def test_quadlet_private_facts_simulated_seams():
    path = "/etc/containers/systemd/web.container"
    host = SimulatedHost(name="h", remote_files={path: b"[Container]\nImage=x\n"})
    assert await _QuadletConfFile.process(host, path) == "[Container]\nImage=x\n"
    assert await _QuadletConfFile.process(host, "/absent") is None
    assert host.ran_shells == []

    dir_host = SimulatedHost(
        name="h",
        directory_stats={
            "/a": {"mode": 755, "user": "root", "group": "root"},
            "/b": False,
            "/c": True,
        },
    )
    assert await _QuadletDirectory.process(dir_host, "/a") == {
        "mode": "755",
        "owner": "root",
        "group": "root",
    }
    assert await _QuadletDirectory.process(dir_host, "/b") is None
    assert await _QuadletDirectory.process(dir_host, "/c") == {
        "mode": "",
        "owner": "",
        "group": "",
    }
    assert await _QuadletDirectory.process(dir_host, "/absent") is None


async def test_quadlet_file_upload_str_and_transfer():
    class UploadHost(Host):
        def __init__(self):
            super().__init__(name="upload")
            self.shells: list[str] = []
            self.uploads: list[tuple[bytes, str]] = []

        async def run_shell(self, shell: str, *, check: bool = False) -> str:
            self.shells.append(shell)
            return ""

        async def upload_file(self, src, dest: str) -> None:
            self.uploads.append((src.read(), dest))

    upload = QuadletFileUploadCommand(
        content="[Container]\n", dest="/tmp/sp dir/quadlet.conf"
    )
    assert str(upload) == "scp <quadlet unit> -> /tmp/sp dir/quadlet.conf"
    host = UploadHost()
    await upload.transfer(host)
    assert host.shells == ["mkdir -p '/tmp/sp dir'"]
    assert host.uploads == [(b"[Container]\n", "/tmp/sp dir/quadlet.conf")]


@pytest.mark.parametrize(
    ("flag", "privilege", "render"),
    (
        (
            "sudo",
            {"sudo_user": "admin"},
            lambda command: f"sudo -u admin {command}",
        ),
        (
            "su",
            {"su_user": "admin"},
            lambda command: f"su admin -c {shlex.quote(command)}",
        ),
        (
            "doas",
            {"doas_user": "admin"},
            lambda command: f"doas -n -u admin {command}",
        ),
    ),
)
async def test_quadlet_directory_run_as_identity(flag, privilege, render):
    """A flagged probe runs as ``host.privilege``'s run-as user and parses its stat."""
    path = "/home/admin/.config/containers/systemd"
    host = CannedTransportHost(
        "exists\n755 admin admin\n", privilege=privilege
    )
    assert await _QuadletDirectory.process(host, path, **{flag: True}) == {
        "mode": "755",
        "owner": "admin",
        "group": "admin",
    }
    elevated = _QuadletDirectory.command(path, elevated=True)
    assert host.shells == [render(elevated)]


async def test_validate_stays_unchanged():
    """``validate`` yields a non-empty command list yet never marks a change."""
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(host, quadlet.validate, strict=True)
    assert not ctx.changed
    assert len(commands) == 1


async def test_quadlet_operations_absorb_unknown_kwargs():
    host = SimulatedHost(name="h")
    calls = (
        (quadlet.unit, {"filename": "web.container", "sections": SECTIONS}),
        (quadlet.directory, {"path": "/x"}),
        (quadlet.validate, {}),
        (quadlet.service, {"unit": "web.container"}),
        (quadlet.prune, {}),
    )
    for operation, kwargs in calls:
        await materialize(host, operation, future_flag=True, **kwargs)


def test_public_exports_are_identical_at_every_level():
    # Facts, entry TypedDicts and command descriptors are re-exported at all
    # three levels; operations and module constants stay namespace-only.
    for name in (
        "QuadletGeneratorPath",
        "QuadletUnits",
        "QuadletGeneratedUnits",
        "QuadletLint",
        "UserLingerEnabled",
        "QuadletUnit",
        "QuadletGeneratedUnit",
        "QuadletLintEntry",
        "QuadletFileUploadCommand",
        "QuadletFileInstallCommand",
        "QuadletFileRemoveCommand",
        "QuadletDirectoryCommand",
        "QuadletRemoveTreeCommand",
        "QuadletSystemctlCommand",
        "QuadletValidateCommand",
    ):
        assert getattr(reemote, name) is getattr(quadlet, name)
        assert getattr(quadlet, name) is getattr(quadlet.quadlet, name)
        assert name in reemote.__all__
        assert name in quadlet.__all__
        assert name in quadlet.quadlet.__all__
    # Constants are exported at the module + subpackage level but never flattened
    # to the top namespace (they are module-qualified configuration).
    for name in ("DEFAULT_SOURCE_PATH", "QUADLET_SUFFIXES"):
        assert getattr(quadlet, name) is getattr(quadlet.quadlet, name)
        assert name in quadlet.__all__
        assert name in quadlet.quadlet.__all__
        assert not hasattr(reemote, name)
    assert reemote.quadlet is quadlet
    assert "quadlet" in reemote.modules.__all__


def test_quadlet_operation_descriptors_are_hashable():
    descriptors = (
        QuadletFileUploadCommand(content="x", dest="/tmp/s/quadlet.conf"),
        QuadletFileInstallCommand(spool="/tmp/s/quadlet.conf", dest="/etc/x.container"),
        QuadletFileRemoveCommand(path="/etc/x.container"),
        QuadletDirectoryCommand(path="/etc/containers/systemd", mode="0755"),
        QuadletRemoveTreeCommand(path="/etc/containers/systemd"),
        QuadletSystemctlCommand(action="daemon-reload"),
        QuadletValidateCommand(strict=True),
    )
    for descriptor in descriptors:
        assert hash(descriptor)


def test_quadlet_operations_are_namespace_only():
    for name in ("unit", "directory", "validate", "service", "prune"):
        assert getattr(quadlet, name) is getattr(quadlet.quadlet, name)
        # Operations never flatten to the top level (they collide across modules).
        assert getattr(reemote, name, None) is not getattr(quadlet, name)


def test_quadlet_suffixes_are_the_seven_generator_types():
    assert QUADLET_SUFFIXES == (
        ".container",
        ".volume",
        ".network",
        ".pod",
        ".kube",
        ".image",
        ".build",
    )


async def test_generator_path_fact_reads_seam_first():
    host = SimulatedHost(name="h")
    # The default seam is the canonical generator path (a host that has Quadlet).
    assert await QuadletGeneratorPath.process(host) == (
        "/usr/lib/systemd/system-generators/podman-system-generator"
    )
    assert host.ran_shells == []


async def test_generator_path_fact_empty_seam_is_none():
    host = SimulatedHost(name="h", quadlet_generator_path="")
    assert await QuadletGeneratorPath.process(host) is None


async def test_quadlet_units_reads_and_copies_seam():
    seeded = {"web.container": {"type": "container", "mtime": 1.0}}
    host = SimulatedHost(name="h", quadlet_units=seeded)
    result = await QuadletUnits.process(host, "/etc/containers/systemd")
    assert result == seeded
    result["web.container"]["mtime"] = 99.0  # mutating the copy cannot leak
    assert host.quadlet_units["web.container"]["mtime"] == 1.0
    assert host.ran_shells == []


async def test_quadlet_generated_units_seam_filters_requested():
    host = SimulatedHost(
        name="h",
        quadlet_generated_units={
            "web.service": {"load": "loaded", "active": "active", "enabled": "enabled"},
            "other.service": {"load": "loaded", "active": "inactive", "enabled": ""},
        },
    )
    result = await QuadletGeneratedUnits.process(host, ("web.service",))
    assert list(result) == ["web.service"]
    assert result["web.service"]["active"] == "active"


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash for -n")
def test_quadlet_lint_and_validate_shells_parse_as_posix_shell():
    """Both pipelines ship as literal shell text, so a quoting slip is a library
    bug: ``bash -n`` checks the grammar without running the generator."""
    for script in (
        QuadletLint.command(),
        f"sudo {QuadletLint.command()}",
        QuadletValidateCommand(strict=True).shell(),
        f"sudo {QuadletValidateCommand(strict=False).shell()}",
    ):
        completed = subprocess.run(
            ["bash", "-n", "-c", script], capture_output=True, text=True, check=False
        )
        assert completed.returncode == 0, completed.stderr


async def test_quadlet_lint_elevated_auth_rejection_raises():
    host = CannedTransportHost("", exit_status=1, stderr="sudo: a password is required")
    with pytest.raises(PrivilegeError):
        await QuadletLint.process(host, sudo=True)


@pytest.mark.parametrize("flags", [{}, {"sudo": True}])
async def test_quadlet_lint_absent_generator_raises_on_both_tiers(flags):
    """Exit 127 is the missing binary on either tier, never an empty list."""
    host = CannedTransportHost(
        "", exit_status=127, stderr="podman-system-generator: not found"
    )
    with pytest.raises(CommandNotFoundError):
        await QuadletLint.process(host, **flags)


async def test_quadlet_lint_seams_are_per_privilege_identity():
    """The RedHat shape: the login tree answers traversal denials, root answers
    nothing. A flagged read must take the elevated seam, never the login one."""
    host = SimulatedHost(
        name="h",
        quadlet_lint=[{"message": DENIAL}],
        elevated_quadlet_lint=[],
    )
    assert await QuadletLint.process(host) == [{"message": DENIAL}]
    assert await QuadletLint.process(host, sudo=True) == []
    assert host.ran_shells == []


async def test_unit_mutator_populates_seams():
    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare(
        [host],
        lambda _host: [
            op(
                quadlet.unit,
                name="Install web",
                filename="web.container",
                sections=SECTIONS,
                sudo=True,
            )
        ].__iter__(),
    )
    await run_apply(runtimes, plans=plans)
    target = "/etc/containers/systemd/web.container"
    assert host.remote_files[target] == _render_quadlet_ini(SECTIONS).encode()
    assert host.quadlet_units == {"web.container": {"type": "container", "mtime": 0.0}}
    # The daemon-reload arm regenerates the unit as loaded.
    assert host.quadlet_generated_units["web.service"]["load"] == "loaded"


async def test_service_mutator_updates_generated_state():
    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare(
        [host],
        lambda _host: iter(
            [op(quadlet.service, name="Start web", unit="web.container", enabled=True)]
        ),
    )
    await run_apply(runtimes, plans=plans)
    record = host.quadlet_generated_units["web.service"]
    assert record["active"] == "active"
    assert record["enabled"] == "enabled"


async def test_quadlet_unit_end_to_end_plan_apply_and_noop():
    def deploy(host):
        yield op(
            quadlet.unit,
            name="Install nginx quadlet",
            filename="nginx.container",
            sections=SECTIONS,
            sudo=True,
        )

    inventory = [{"host": "h", "family": "Ubuntu", "connection": {}}]
    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        inventory, deploy, host_factory=lambda entry: host, dry=True
    )
    assert report is None
    assert host.remote_files == {}
    (planned,) = plans["h"]
    assert planned.changed
    assert format_plan(plans).count("Install nginx quadlet") == 1

    runtimes, plans = await run_prepare([host], deploy)
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    log = format_log(report, show_commands=True)
    assert "$ sudo sh -c 'mkdir -p /etc/containers/systemd" in log
    assert "$ sudo systemctl daemon-reload" in log
    assert host.quadlet_units["nginx.container"]["type"] == "container"

    _runtimes, plans2 = await run_prepare([host], deploy)
    assert not plans2["h"][0].changed
