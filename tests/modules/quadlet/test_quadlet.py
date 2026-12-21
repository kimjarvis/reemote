# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Parser, descriptor, operation, simulated-seam and export tests for Quadlet."""

import shlex
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import reemote
from reemote.core import FactCache, OpContext, OperationError, op
from reemote.drivers import (
    command_shell,
    format_log,
    format_plan,
    run,
    run_apply,
    run_prepare,
)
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
    _QuadletDirectory,
    _render_quadlet_ini,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Return fixed stdout and record the shell instead of connecting."""

    def __init__(self, stdout: str):
        super().__init__(name="canned")
        self._stdout = stdout
        self.shells: list[str] = []

    async def run_shell(self, shell: str) -> str:
        self.shells.append(shell)
        return self._stdout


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


# --- Export parity ------------------------------------------------------------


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


# --- Fact commands and parsers --------------------------------------------------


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


async def test_generator_path_parses_shell_probe():
    host = CannedShellHost("/usr/libexec/podman/quadlet\n")
    assert await QuadletGeneratorPath.process(host) == "/usr/libexec/podman/quadlet"
    assert QuadletGeneratorPath.COMMAND in host.shells
    # An empty probe (no generator installed) parses to None.
    assert QuadletGeneratorPath.parse(["", "  "]) is None


async def test_quadlet_units_parses_name_type_mtime_rows():
    lines = [
        "web.container\tcontainer\t1700000000",
        "data.volume\tvolume\t1700000500.5",
        "",
        "malformed",
    ]
    assert QuadletUnits.parse(lines) == {
        "web.container": {"type": "container", "mtime": 1700000000.0},
        "data.volume": {"type": "volume", "mtime": 1700000500.5},
    }


async def test_quadlet_units_reads_and_copies_seam():
    seeded = {"web.container": {"type": "container", "mtime": 1.0}}
    host = SimulatedHost(name="h", quadlet_units=seeded)
    result = await QuadletUnits.process(host, "/etc/containers/systemd")
    assert result == seeded
    result["web.container"]["mtime"] = 99.0  # mutating the copy cannot leak
    assert host.quadlet_units["web.container"]["mtime"] == 1.0
    assert host.ran_shells == []


async def test_quadlet_generated_units_parses_blocks():
    stdout = (
        "Id=web.service\nLoadState=loaded\nActiveState=active\n\n"
        "Id=db-pod.service\nLoadState=loaded\nActiveState=inactive\n"
        "UnitFileState=enabled\n"
    )
    assert QuadletGeneratedUnits.parse(stdout.splitlines()) == {
        "web.service": {"load": "loaded", "active": "active", "enabled": ""},
        "db-pod.service": {
            "load": "loaded",
            "active": "inactive",
            "enabled": "enabled",
        },
    }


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


async def test_quadlet_lint_and_linger_facts():
    assert QuadletLint.parse(["bad option X", "  ", "oops"]) == [
        {"message": "bad option X"},
        {"message": "oops"},
    ]
    lint_host = SimulatedHost(name="h", quadlet_lint=[{"message": "boom"}])
    assert await QuadletLint.process(lint_host) == [{"message": "boom"}]

    assert UserLingerEnabled.parse(["yes"]) is True
    assert UserLingerEnabled.parse(["no"]) is False
    linger_host = SimulatedHost(name="h", quadlet_linger={"kim"})
    assert await UserLingerEnabled.process(linger_host, "kim") is True
    assert await UserLingerEnabled.process(linger_host, "root") is False


# --- QuadletLint privilege (issue #117) ----------------------------------------

DENIAL = "open /run/containers/systemd: permission denied"


def test_quadlet_lint_command_self_wraps_in_sh_c():
    """The dry-run is a compound script, so it has to reach ``sudo`` as one
    token: the fact wraps itself in ``sh -c`` rather than the transport."""
    rendered = QuadletLint.command()
    assert rendered.startswith("sh -c ")
    argv = shlex.split(rendered)
    assert argv[:2] == ["sh", "-c"]
    inner = argv[2]
    assert inner.startswith("gen=$(")
    assert inner.endswith('rm -rf "$out"; exit $rc')
    assert inner.count('"$out"') == 4  # three generator args plus the cleanup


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


async def test_quadlet_lint_elevated_read_renders_sudo_sh_c():
    """A flagged read escalates the wrapped script as a single payload."""
    host = CannedTransportHost("")
    assert await QuadletLint.process(host, sudo=True) == []
    assert host.shells == [f"sudo {QuadletLint.command()}"]
    assert host.shells[0].startswith("sudo sh -c ")


async def test_quadlet_lint_login_read_stays_unprivileged():
    """An unflagged read keeps the login tier -- and reports its denials, which
    is exactly why the elevated answer is the one a caller wants."""
    host = CannedTransportHost(f"{DENIAL}\n")
    assert await QuadletLint.process(host) == [{"message": DENIAL}]
    assert host.shells == [QuadletLint.command()]
    assert not host.shells[0].startswith("sudo ")


async def test_quadlet_lint_elevated_exit_status_is_data_not_failure():
    """A generator that exits 1 having printed a diagnostic answered correctly;
    only sudo's own rejection may raise on an elevated read."""
    host = CannedTransportHost("bad option X\n", exit_status=1)
    assert await QuadletLint.process(host, sudo=True) == [{"message": "bad option X"}]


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


def test_fact_commands_render_expected_shell():
    listing = QuadletUnits.command("/etc/containers/systemd")
    assert listing.startswith("for f in /etc/containers/systemd/*.container ")
    assert "/etc/containers/systemd/*.build" in listing
    assert QuadletGeneratedUnits.command(("web.service",)) == (
        "systemctl show -p Id -p LoadState -p ActiveState -p UnitFileState "
        "-- web.service"
    )
    assert QuadletGeneratedUnits.command(("web.service",), user_mode=True).startswith(
        "systemctl --user show"
    )
    assert UserLingerEnabled.command("kim") == (
        "loginctl show-user kim -p Linger --value"
    )


# --- Descriptor rendering -------------------------------------------------------


def test_quadlet_file_install_and_upload_descriptors():
    upload = QuadletFileUploadCommand(content="[Container]\n", dest="/tmp/sp/quadlet.conf")
    assert str(upload) == "scp <quadlet unit> -> /tmp/sp/quadlet.conf"
    install = QuadletFileInstallCommand(
        spool="/tmp/sp/quadlet.conf", dest="/etc/containers/systemd/web.container"
    )
    assert install.shell() == (
        "sh -c 'mkdir -p /etc/containers/systemd && cp /tmp/sp/quadlet.conf "
        "/etc/containers/systemd/web.container && chmod 0644 "
        "/etc/containers/systemd/web.container && rm -rf /tmp/sp'"
    )


def test_quadlet_file_remove_and_tree_descriptors():
    assert QuadletFileRemoveCommand(
        path="/etc/containers/systemd/web.container"
    ).shell() == "rm -f /etc/containers/systemd/web.container"
    assert QuadletRemoveTreeCommand(path="/etc/containers/systemd").shell() == (
        "rm -rf /etc/containers/systemd"
    )


def test_quadlet_directory_descriptor_appends_only_requested_steps():
    assert QuadletDirectoryCommand(path="/x", mode="0755", owner="kim", group="kim").shell() == (
        "sh -c 'mkdir -p /x && chmod 0755 /x && chown kim:kim /x'"
    )
    # Only the mode needs re-applying.
    assert QuadletDirectoryCommand(path="/x", mode="0750").shell() == (
        "sh -c 'mkdir -p /x && chmod 0750 /x'"
    )
    # Owner without a group.
    assert QuadletDirectoryCommand(path="/x", owner="kim").shell() == (
        "sh -c 'mkdir -p /x && chown kim /x'"
    )


def test_quadlet_systemctl_descriptor_scopes_and_verbs():
    assert QuadletSystemctlCommand(action="daemon-reload").shell() == (
        "systemctl daemon-reload"
    )
    assert QuadletSystemctlCommand(
        action="daemon-reload", user_mode=True
    ).shell() == "systemctl --user daemon-reload"
    assert QuadletSystemctlCommand(action="start", unit="web.service").shell() == (
        "systemctl start web.service"
    )
    assert QuadletSystemctlCommand(
        action="enable", unit="db-pod.service", user_mode=True, no_block=True
    ).shell() == "systemctl --user --no-block enable db-pod.service"


def test_quadlet_validate_descriptor_wraps_probe():
    strict = QuadletValidateCommand(strict=True).shell()
    relaxed = QuadletValidateCommand(strict=False).shell()
    assert strict.startswith("sh -c ")
    assert "generator not found" in strict
    # Strict aborts on any diagnostic; relaxed always exits 0.
    assert "exit 1; fi" in strict
    assert "exit 0" in relaxed


# --- INI rendering --------------------------------------------------------------


def test_render_quadlet_ini_repeated_keys_and_trailing_newline():
    text = _render_quadlet_ini(SECTIONS)
    assert text == (
        "[Container]\n"
        "Image=docker.io/library/nginx:alpine\n"
        "PublishPort=8080:80\n"
        "PublishPort=9090:90\n"
        "\n"
        "[Service]\n"
        "Restart=always\n"
    )


# --- unit operation -------------------------------------------------------------


async def materialize(host, operation, **kwargs):
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [command async for command in operation(ctx, **kwargs)]
    return ctx, commands


async def test_unit_write_yields_spool_install_and_reload():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host, quadlet.unit, filename="web.container", sections=SECTIONS, sudo=True
    )
    assert ctx.changed
    target = "/etc/containers/systemd/web.container"
    upload, install, reload = commands
    assert upload == QuadletFileUploadCommand(
        content=_render_quadlet_ini(SECTIONS), dest=upload.dest
    )
    assert upload.dest.startswith("/tmp/reemote-quadlet-")
    assert upload.dest.endswith("/quadlet.conf")
    assert install == QuadletFileInstallCommand(spool=upload.dest, dest=target)
    assert reload == QuadletSystemctlCommand(action="daemon-reload", user_mode=False)


async def test_unit_is_noop_when_content_matches():
    target = "/etc/containers/systemd/web.container"
    host = SimulatedHost(name="h", remote_files={target: _render_quadlet_ini(SECTIONS).encode()})
    ctx, commands = await materialize(
        host, quadlet.unit, filename="web.container", sections=SECTIONS
    )
    assert commands == []
    assert not ctx.changed
    assert "already up to date" in ctx.reason


async def test_unit_remove_yields_removal_and_reload():
    target = "/etc/containers/systemd/web.container"
    host = SimulatedHost(name="h", remote_files={target: b"[Container]\n"})
    ctx, commands = await materialize(
        host, quadlet.unit, filename="web.container", present=False, sudo=True
    )
    assert ctx.changed
    assert commands == [
        QuadletFileRemoveCommand(path=target),
        QuadletSystemctlCommand(action="daemon-reload", user_mode=False),
    ]


async def test_unit_remove_absent_is_noop():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host, quadlet.unit, filename="web.container", present=False
    )
    assert commands == []
    assert "already absent" in ctx.reason


async def test_unit_requires_sections_when_present():
    host = SimulatedHost(name="h")
    with pytest.raises(ValueError, match="sections"):
        await materialize(host, quadlet.unit, filename="web.container")


async def test_unit_rejects_bad_suffix():
    host = SimulatedHost(name="h")
    with pytest.raises(ValueError, match="must end with"):
        await materialize(host, quadlet.unit, filename="web.txt", sections=SECTIONS)


async def test_unit_user_mode_reloads_user_manager():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host,
        quadlet.unit,
        filename="syncthing.container",
        sections=(("Container", (("Image", "syncthing/syncthing"),)),),
        path="/home/kim/.config/containers/systemd",
        user_mode=True,
    )
    assert commands[-1] == QuadletSystemctlCommand(
        action="daemon-reload", user_mode=True
    )


# --- directory operation --------------------------------------------------------


async def test_directory_creates_when_absent():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host, quadlet.directory, path="/etc/containers/systemd", sudo=True
    )
    assert ctx.changed
    assert commands == [
        QuadletDirectoryCommand(
            path="/etc/containers/systemd", mode="0755", owner=None, group=None
        )
    ]


async def test_directory_noop_when_converged():
    host = SimulatedHost(
        name="h",
        directory_stats={"/x": {"mode": 755, "user": "root", "group": "root"}},
    )
    ctx, commands = await materialize(host, quadlet.directory, path="/x", mode="0755")
    assert commands == []
    assert not ctx.changed
    assert "already up to date" in ctx.reason


async def test_directory_reapplies_only_mismatched_aspects():
    host = SimulatedHost(
        name="h",
        directory_stats={"/x": {"mode": 700, "user": "kim", "group": "kim"}},
    )
    ctx, commands = await materialize(
        host, quadlet.directory, path="/x", mode="0755", owner="kim", group="kim"
    )
    assert ctx.changed
    # Owner/group already match, only the mode is re-applied.
    assert commands == [
        QuadletDirectoryCommand(path="/x", mode="0755", owner=None, group=None)
    ]


async def test_directory_remove_when_present_false():
    host = SimulatedHost(name="h", directory_stats={"/x": {"mode": 755}})
    ctx, commands = await materialize(
        host, quadlet.directory, path="/x", present=False, sudo=True
    )
    assert ctx.changed
    assert commands == [QuadletRemoveTreeCommand(path="/x")]


def test_quadlet_directory_probe_wraps_only_when_elevated():
    """Unprivileged keeps the bare compound command; the elevated path wraps in
    ``sh -c`` so it reaches the transport's escalator as one token."""
    path = "/home/admin/.config/containers/systemd"
    bare = _QuadletDirectory.command(path)
    assert bare.startswith(f"if [ -d {path} ]; then ")
    assert not bare.startswith("sh -c ")
    elevated = _QuadletDirectory.command(path, elevated=True)
    assert elevated.startswith("sh -c ")
    argv = shlex.split(elevated)
    assert argv[:2] == ["sh", "-c"]
    assert argv[2] == bare


async def test_directory_elevated_read_uses_write_identity():
    """A flagged request probes the directory as ``sudo -u admin`` so the
    private home parent is traversable and the repeat converges."""
    path = "/home/admin/.config/containers/systemd"
    host = CannedTransportHost(
        "exists\n755 admin admin\n", privilege={"sudo_user": "admin"}
    )
    ctx = OpContext(
        host=host,
        facts=FactCache(host, phase="prepare"),
        sudo=True,
    )
    commands = [
        command
        async for command in quadlet.directory(
            ctx,
            path=path,
            mode="0755",
            owner="admin",
            group="admin",
            sudo=True,
        )
    ]
    assert commands == []
    assert not ctx.changed
    assert "already up to date" in ctx.reason
    elevated = _QuadletDirectory.command(path, elevated=True)
    assert host.shells == [f"sudo -u admin {elevated}"]
    assert host.shells[0].startswith("sudo -u admin sh -c ")


@pytest.mark.parametrize(
    ("flag", "privilege", "render"),
    (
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
async def test_directory_elevated_read_forwards_su_doas_run_as(
    flag, privilege, render
):
    """The ``su`` and ``doas`` paths carry the run-as identity too."""
    path = "/home/admin/.config/containers/systemd"
    host = CannedTransportHost("exists\n755 admin admin\n", privilege=privilege)
    assert await _QuadletDirectory.process(host, path, **{flag: True}) == {
        "mode": "755",
        "owner": "admin",
        "group": "admin",
    }
    elevated = _QuadletDirectory.command(path, elevated=True)
    assert host.shells == [render(elevated)]


@pytest.mark.parametrize(
    ("flag", "privilege", "render"),
    (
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
async def test_directory_operation_forwards_su_doas_into_read(
    flag, privilege, render
):
    """``quadlet.directory`` forwards its escalation flags into the probe."""
    path = "/home/admin/.config/containers/systemd"
    host = CannedTransportHost("exists\n755 admin admin\n", privilege=privilege)
    ctx = OpContext(
        host=host,
        facts=FactCache(host, phase="prepare"),
        **{flag: True},
    )
    commands = [
        command
        async for command in quadlet.directory(
            ctx,
            path=path,
            mode="0755",
            owner="admin",
            group="admin",
            **{flag: True},
        )
    ]
    assert commands == []
    assert not ctx.changed
    assert "already up to date" in ctx.reason
    elevated = _QuadletDirectory.command(path, elevated=True)
    assert host.shells == [render(elevated)]


async def test_directory_unflagged_read_stays_unprivileged():
    host = CannedTransportHost("exists\n755 admin admin\n")
    assert await _QuadletDirectory.process(host, "/x") == {
        "mode": "755",
        "owner": "admin",
        "group": "admin",
    }
    assert host.shells == [_QuadletDirectory.command("/x")]
    assert host.shells[0].startswith("if [ -d /x ]; then ")
    assert not host.shells[0].startswith("sh -c ")


# --- validate operation ---------------------------------------------------------


async def test_validate_raises_without_generator():
    host = SimulatedHost(name="h", quadlet_generator_path="")
    with pytest.raises(OperationError, match="no Quadlet generator"):
        await materialize(host, quadlet.validate)


async def test_validate_yields_command_and_stays_unchanged():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host, quadlet.validate, path="/etc/containers/systemd", strict=True
    )
    assert not ctx.changed
    assert commands == [QuadletValidateCommand(strict=True)]


def test_validate_gate_elevates_as_one_payload():
    """The descriptor cannot elevate itself, so the request carries it: the
    driver prepends the escalation to the whole ``sh -c`` dry-run, which is what
    lets it read the root-only ``/run/containers`` runtime root (issue #117)."""
    for strict in (True, False):
        command = QuadletValidateCommand(strict=strict)
        assert command_shell(command, sudo=True) == f"sudo {command.shell()}"
        assert command_shell(command, sudo=True).startswith("sudo sh -c ")
        assert command_shell(command) == command.shell()


# --- service operation ----------------------------------------------------------


async def test_service_derives_generated_name_and_starts():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host, quadlet.service, unit="web.container", state="started", enabled=True, sudo=True
    )
    assert ctx.changed
    assert commands == [
        QuadletSystemctlCommand(action="start", unit="web.service", user_mode=False, no_block=False),
        QuadletSystemctlCommand(action="enable", unit="web.service", user_mode=False, no_block=False),
    ]


async def test_service_noop_when_converged():
    host = SimulatedHost(
        name="h",
        quadlet_generated_units={
            "web.service": {"load": "loaded", "active": "active", "enabled": "enabled"}
        },
    )
    ctx, commands = await materialize(
        host, quadlet.service, unit="web.container", state="started", enabled=True
    )
    assert commands == []
    assert not ctx.changed


async def test_service_pod_name_mapping_and_disable():
    host = SimulatedHost(
        name="h",
        quadlet_generated_units={
            "db-pod.service": {"load": "loaded", "active": "active", "enabled": "enabled"}
        },
    )
    _ctx, commands = await materialize(
        host, quadlet.service, unit="db.pod", state="started", enabled=False
    )
    # Already running so no start; enabled so a disable is issued.
    assert commands == [
        QuadletSystemctlCommand(
            action="disable", unit="db-pod.service", user_mode=False, no_block=False
        )
    ]


async def test_service_restart_always_runs():
    host = SimulatedHost(
        name="h",
        quadlet_generated_units={
            "web.service": {"load": "loaded", "active": "active", "enabled": "enabled"}
        },
    )
    ctx, commands = await materialize(
        host, quadlet.service, unit="web.service", state="restarted", user_mode=True
    )
    assert ctx.changed
    assert commands == [
        QuadletSystemctlCommand(
            action="restart", unit="web.service", user_mode=True, no_block=False
        )
    ]


# --- prune operation ------------------------------------------------------------


async def test_prune_removes_stale_in_order_then_reloads():
    host = SimulatedHost(
        name="h",
        quadlet_units={
            "keep.container": {"type": "container", "mtime": 1.0},
            "zeta.container": {"type": "container", "mtime": 2.0},
            "alpha.volume": {"type": "volume", "mtime": 3.0},
        },
    )
    ctx, commands = await materialize(
        host, quadlet.prune, keep_units=("keep.container",), sudo=True
    )
    assert ctx.changed
    assert commands == [
        QuadletFileRemoveCommand(path="/etc/containers/systemd/alpha.volume"),
        QuadletFileRemoveCommand(path="/etc/containers/systemd/zeta.container"),
        QuadletSystemctlCommand(action="daemon-reload", user_mode=False),
    ]


async def test_prune_noop_when_all_managed():
    host = SimulatedHost(
        name="h",
        quadlet_units={"keep.container": {"type": "container", "mtime": 1.0}},
    )
    ctx, commands = await materialize(
        host, quadlet.prune, keep_units=("keep.container",)
    )
    assert commands == []
    assert not ctx.changed
    assert "no unmanaged" in ctx.reason


# --- SimulatedHost seam convergence --------------------------------------------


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


# --- End to end -----------------------------------------------------------------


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
