# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Pytest coverage for the pnpm module beyond the fixture cases.

Fact commands and parsing, operation command rendering, reasons, pin
translation, ``latest``, removal, quoting, validation errors and elevated
reads live in ``tests/fixtures/modules/pnpm``. These tests keep what the
fixture harness does not model: pure private helpers, public exports, the
``SimulatedHost`` seams and copy/fan-out semantics, command descriptor
rendering and elevation, unknown ``**kwargs`` absorption, the real-shell
``pnpm outdated`` exit-code wrapper, and end-to-end convergence through
``run_prepare`` + ``run_apply`` and ``run`` (including dry runs).

``asyncio_mode = "auto"`` lets the async tests run without decorators.
"""

import shlex
import subprocess
from copy import deepcopy

import pytest

import reemote
from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    command_shell,
    format_log,
    gather_fact,
    run,
    send_command,
)
from reemote.hosts import Host
from reemote.modules import pnpm
from reemote.modules.pnpm.pnpm import (
    PnpmInstallCommand,
    PnpmModulesUpToDate,
    PnpmOutdated,
    PnpmOutdatedInfo,
    PnpmPackageInfo,
    PnpmPackages,
    PnpmProjectInstallCommand,
    PnpmProjectUpdateCommand,
    PnpmRemoveCommand,
    PnpmRunCommand,
    PnpmUpdateCommand,
    PnpmVersion,
    _pnpm_package_spec,
    _pnpm_split_spec,
    _split_version,
)
from tests.simulated_host import SimulatedHost


def _entry(name: str, version: str) -> PnpmPackageInfo:
    return {"name": name, "version": version}


def _outdated_entry(
    name: str,
    current: str,
    wanted: str,
    latest: str,
    dependency_type: str = "dependencies",
    is_deprecated: bool = False,
) -> PnpmOutdatedInfo:
    return {
        "name": name,
        "current": current,
        "wanted": wanted,
        "latest": latest,
        "dependency_type": dependency_type,
        "is_deprecated": is_deprecated,
    }


# --- Facts: seams and gather_fact ----------------------------------------------


async def test_pnpm_packages_simulated_seam_is_scoped_sorted_and_copied():
    host = SimulatedHost(
        name="h",
        pnpm_packages={
            "global": {"react": ["18.2.0", "18.2.0"]},
            "directory=/srv/app": {"local": ["link:../local"]},
        },
    )
    assert await PnpmPackages.process(host) == [_entry("react", "18.2.0")]
    assert await PnpmPackages.process(host, directory="/srv/app") == [
        _entry("local", "link:../local")
    ]
    assert await PnpmPackages.process(host, directory="/srv/other") == []
    entries = await PnpmPackages.process(host)
    entries[0]["version"] = "tampered"
    assert await PnpmPackages.process(host) == [_entry("react", "18.2.0")]
    assert await PnpmPackages.process(SimulatedHost(name="empty")) == []


async def test_pnpm_packages_simulated_seam_separates_login_and_elevated_trees():
    host = SimulatedHost(
        name="h",
        pnpm_packages={"global": {"typescript": ["5.0.0"]}},
        elevated_pnpm_packages={
            "global": {"typescript": ["5.4.5"]},
            "directory=/opt/app": {"react": ["18.2.0"]},
        },
    )
    assert await PnpmPackages.process(host) == [_entry("typescript", "5.0.0")]
    assert await PnpmPackages.process(host, sudo=True) == [
        _entry("typescript", "5.4.5")
    ]
    assert await PnpmPackages.process(host, directory="/opt/app", doas=True) == [
        _entry("react", "18.2.0")
    ]
    assert await PnpmPackages.process(SimulatedHost(name="empty"), su=True) == []


async def test_pnpm_fact_cache_separates_login_and_elevated_reads():
    host = SimulatedHost(
        name="h",
        pnpm_packages={"global": {"typescript": ["5.0.0"]}},
        elevated_pnpm_packages={"global": {"typescript": ["5.4.5"]}},
    )
    cache = FactCache(host, phase="test")
    assert await cache.get(PnpmPackages) == [_entry("typescript", "5.0.0")]
    assert await cache.get(PnpmPackages, sudo=True) == [_entry("typescript", "5.4.5")]
    assert await cache.get(PnpmPackages) == [_entry("typescript", "5.0.0")]


async def test_gather_fact_pnpm_packages_fans_out():
    host1 = SimulatedHost(name="web1", pnpm_packages={"global": {"react": ["18.2.0"]}})
    host2 = SimulatedHost(name="web2")
    assert await gather_fact([host1, host2], PnpmPackages) == {
        "web1": [_entry("react", "18.2.0")],
        "web2": [],
    }


@pytest.mark.parametrize(("status", "expected"), [(0, 0), (1, 0), (2, 2), (127, 127)])
def test_pnpm_outdated_command_preserves_only_unexpected_exit_codes(status, expected):
    shell = "pnpm() { printf '{}'; return \"$PNPM_STATUS\"; }; " + PnpmOutdated.command(
        "/"
    )
    result = subprocess.run(
        ["sh", "-c", shell],
        env={"PNPM_STATUS": str(status)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == expected


async def test_pnpm_outdated_seam_is_copied():
    simulated = SimulatedHost(
        name="h",
        pnpm_outdated={
            "/srv/app": {
                "typescript": ("5.3.3", "5.7.2", "5.8.3", "devDependencies", False)
            }
        },
    )
    entries = await PnpmOutdated.process(simulated, "/srv/app")
    assert entries == [
        _outdated_entry("typescript", "5.3.3", "5.7.2", "5.8.3", "devDependencies")
    ]
    entries[0]["latest"] = "tampered"
    assert (await PnpmOutdated.process(simulated, "/srv/app"))[0]["latest"] == "5.8.3"
    assert await PnpmOutdated.process(simulated, "/srv/other") == []
    assert await PnpmOutdated.process(SimulatedHost(name="empty"), "/srv/app") == []


async def test_pnpm_outdated_seam_and_cache_separate_login_and_elevated_state():
    host = SimulatedHost(
        name="h",
        pnpm_outdated={
            "/opt/app": {"react": ("18.2.0", "18.2.0", "19.0.0", "dependencies", False)}
        },
        elevated_pnpm_outdated={
            "/opt/app": {"react": ("19.0.0", "19.0.0", "19.0.0", "dependencies", False)}
        },
    )
    cache = FactCache(host, phase="test")
    assert (await cache.get(PnpmOutdated, directory="/opt/app"))[0][
        "current"
    ] == "18.2.0"
    assert (await cache.get(PnpmOutdated, directory="/opt/app", sudo=True))[0][
        "latest"
    ] == "19.0.0"
    assert (await cache.get(PnpmOutdated, directory="/opt/app"))[0][
        "current"
    ] == "18.2.0"
    assert await PnpmOutdated.process(host, "/opt/app", doas=True) == [
        _outdated_entry("react", "19.0.0", "19.0.0", "19.0.0")
    ]


async def test_gather_fact_pnpm_outdated_fans_out():
    host1 = SimulatedHost(
        name="web1",
        pnpm_outdated={
            "/app": {"react": ("18.2.0", "18.2.0", "19.0.0", "dependencies", False)}
        },
    )
    host2 = SimulatedHost(name="web2")
    assert await gather_fact([host1, host2], PnpmOutdated, directory="/app") == {
        "web1": [_outdated_entry("react", "18.2.0", "18.2.0", "19.0.0")],
        "web2": [],
    }


async def test_pnpm_modules_up_to_date_seam_reads_state():
    simulated = SimulatedHost(name="h", pnpm_modules_up_to_date={"/srv/app": True})
    assert await PnpmModulesUpToDate.process(simulated, "/srv/app") is True
    assert await PnpmModulesUpToDate.process(simulated, "/srv/other") is False
    assert (
        await PnpmModulesUpToDate.process(SimulatedHost(name="empty"), "/srv/app")
        is False
    )


async def test_pnpm_modules_up_to_date_seam_separates_login_and_elevated_trees():
    host = SimulatedHost(
        name="h",
        pnpm_modules_up_to_date={"/opt/app": False},
        elevated_pnpm_modules_up_to_date={"/opt/app": True, "/root/app": True},
    )
    assert await PnpmModulesUpToDate.process(host, "/opt/app") is False
    assert await PnpmModulesUpToDate.process(host, "/opt/app", sudo=True) is True
    assert await PnpmModulesUpToDate.process(host, "/root/app", doas=True) is True
    assert (
        await PnpmModulesUpToDate.process(
            SimulatedHost(name="empty"), "/opt/app", su=True
        )
        is False
    )


async def test_pnpm_version_seam_reads_state():
    assert (
        await PnpmVersion.process(SimulatedHost(name="h", pnpm_version="10.15.1"))
        == "10.15.1"
    )
    assert await PnpmVersion.process(SimulatedHost(name="empty")) == ""


async def test_gather_fact_pnpm_version_fans_out():
    hosts = [
        SimulatedHost(name="web1", pnpm_version="10.15.1"),
        SimulatedHost(name="web2", pnpm_version="9.15.0"),
    ]
    assert await gather_fact(hosts, PnpmVersion) == {
        "web1": "10.15.1",
        "web2": "9.15.0",
    }


def test_pnpm_public_exports():
    for name in (
        "PnpmInstallCommand",
        "PnpmModulesUpToDate",
        "PnpmOutdated",
        "PnpmOutdatedInfo",
        "PnpmPackageInfo",
        "PnpmPackages",
        "PnpmProjectInstallCommand",
        "PnpmProjectUpdateCommand",
        "PnpmRemoveCommand",
        "PnpmRunCommand",
        "PnpmUpdateCommand",
        "PnpmVersion",
    ):
        assert name in reemote.__all__
        assert getattr(reemote, name) is getattr(pnpm, name)
        assert name in pnpm.__all__
    for name in ("install", "packages", "run", "update"):
        assert name in pnpm.__all__
        assert getattr(pnpm, name) is getattr(pnpm.pnpm, name)
        assert getattr(reemote, name, None) is not getattr(pnpm, name)
    assert pnpm.pnpm.PnpmPackages is PnpmPackages


# --- Operations: helpers and descriptors ---------------------------------------


def test_pnpm_pin_helpers_translate_reemote_spelling():
    assert _split_version("typescript") == ("typescript", None)
    assert _split_version("typescript=5.4.5") == ("typescript", "5.4.5")
    assert _split_version("@scope/name=1.2.3") == ("@scope/name", "1.2.3")
    assert _split_version("odd=1=2") == ("odd=1", "2")
    assert _pnpm_package_spec("typescript=5.4.5") == "typescript@5.4.5"
    assert _pnpm_package_spec("@scope/name=1.2.3") == "@scope/name@1.2.3"
    assert _pnpm_package_spec("typescript=latest") == "typescript"
    assert _pnpm_package_spec("@scope/name") == "@scope/name"
    assert _pnpm_split_spec("typescript@5.4.5") == ("typescript", "5.4.5")
    assert _pnpm_split_spec("@scope/name") == ("@scope/name", None)
    assert _pnpm_split_spec("@scope/name@1.2.3") == ("@scope/name", "1.2.3")


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (
            PnpmInstallCommand(packages=("typescript@5.4.5", "cowsay")),
            "pnpm --global add typescript@5.4.5 cowsay",
        ),
        (
            PnpmInstallCommand(
                packages=("typescript@5.4.5",), directory="/opt/app", dev=True
            ),
            "sh -c 'cd /opt/app && pnpm add --save-dev typescript@5.4.5'",
        ),
        (
            PnpmUpdateCommand(packages=("typescript",)),
            "pnpm --global update --latest typescript",
        ),
        (
            PnpmRemoveCommand(packages=("typescript", "@types/node")),
            "pnpm --global remove typescript @types/node",
        ),
        (
            PnpmProjectInstallCommand(
                directory="/opt/app",
                frozen_lockfile=True,
                ignore_scripts=True,
                package_import_method="copy",
            ),
            (
                "sh -c 'cd /opt/app && pnpm install --frozen-lockfile --ignore-scripts "
                "--package-import-method copy'"
            ),
        ),
        (
            PnpmProjectInstallCommand(
                directory="/opt/app",
                frozen_lockfile=False,
                package_import_method="hardlink",
            ),
            (
                "sh -c 'cd /opt/app && pnpm install --no-frozen-lockfile "
                "--package-import-method hardlink'"
            ),
        ),
        (
            PnpmProjectUpdateCommand(directory="/opt/app"),
            "sh -c 'cd /opt/app && pnpm update --latest'",
        ),
        (
            PnpmRunCommand(
                script="build", directory="/opt/app", args=("--mode", "prod")
            ),
            "sh -c 'cd /opt/app && pnpm run build --mode prod'",
        ),
        (
            PnpmRunCommand(
                script="test", directory="/opt/app", args=("--watch",), if_present=True
            ),
            "sh -c 'cd /opt/app && pnpm run --if-present test --watch'",
        ),
    ],
)
def test_pnpm_descriptors_render_expected_commands(command, expected):
    assert command.shell() == expected
    assert command_shell(command) == expected
    assert hash(command)


def test_pnpm_descriptors_quote_user_data_and_support_elevation():
    hostile = "/app dir; rm -rf /"
    package = "odd package; echo unsafe"
    command = PnpmInstallCommand(packages=(package,), directory=hostile)
    payload = f"cd {shlex.quote(hostile)} && pnpm add {shlex.quote(package)}"
    assert command.shell() == f"sh -c {shlex.quote(payload)}"
    assert command_shell(command, sudo=True) == f"sudo sh -c {shlex.quote(payload)}"
    assert command_shell(command, doas=True) == f"doas -n sh -c {shlex.quote(payload)}"
    run_command = PnpmRunCommand(
        script="build; echo unsafe", directory=hostile, args=("a b",)
    )
    assert command_shell(run_command, su=True) == (
        f"su -c {shlex.quote(run_command.shell())}"
    )


@pytest.mark.parametrize(
    "command",
    [
        PnpmInstallCommand(packages=("react@18.2.0",), directory="/root/app"),
        PnpmUpdateCommand(packages=("react",), directory="/root/app"),
        PnpmRemoveCommand(packages=("react",), directory="/root/app"),
        PnpmProjectInstallCommand(directory="/root/app"),
        PnpmProjectUpdateCommand(directory="/root/app"),
        PnpmRunCommand(script="build", directory="/root/app"),
    ],
)
def test_every_project_descriptor_wraps_its_compound_shell(command):
    # sudo/doas exec directly: both the cd and pnpm must live inside one shell.
    assert command.shell().startswith("sh -c 'cd /root/app && pnpm ")
    assert command_shell(command, sudo=True) == f"sudo {command.shell()}"
    assert command_shell(command, doas=True) == f"doas -n {command.shell()}"


def _ctx(host: SimulatedHost) -> OpContext:
    return OpContext(host=host, facts=FactCache(host, phase="prepare"))


async def _materialize(host: Host, request):
    ctx = OpContext(
        host=host,
        facts=FactCache(host, phase="test"),
        sudo=request.sudo.elevates(),
        su=request.su.elevates(),
        doas=request.doas.elevates(),
    )
    return ctx, [command async for command in request.func(ctx, **request.kwargs)]


# --- Operations: packages -------------------------------------------------------


async def test_pnpm_packages_absorbs_unknown_kwargs():
    ctx = _ctx(SimulatedHost(name="h"))
    assert [
        command
        async for command in pnpm.packages(
            ctx, packages="react", unknown_pyinfra_option=True
        )
    ] == [PnpmInstallCommand(packages=("react",))]


# --- Operations: install and run ------------------------------------------------


async def test_pnpm_install_absorbs_unknown_kwargs():
    ctx = _ctx(SimulatedHost(name="h", pnpm_modules_up_to_date={"/opt/app": False}))
    commands = [
        command
        async for command in pnpm.install(
            ctx,
            "/opt/app",
            unknown_pyinfra_option=True,
        )
    ]
    assert ctx.changed
    assert ctx.reason == "node_modules in /opt/app is not up to date"
    assert commands == [PnpmProjectInstallCommand(directory="/opt/app")]


async def test_pnpm_update_absorbs_unknown_kwargs():
    host = SimulatedHost(
        name="h",
        pnpm_outdated={
            "/opt/app": {
                "react": ("18.2.0", "18.3.0", "19.0.0", "dependencies", False),
                "legacy": (
                    "1.0.0",
                    "1.0.0",
                    "1.0.0",
                    "dependencies",
                    True,
                ),
            }
        },
    )
    ctx = _ctx(host)
    commands = [
        command
        async for command in pnpm.update(ctx, "/opt/app", unknown_pyinfra_option=True)
    ]
    assert ctx.changed
    assert ctx.reason == "update 1 outdated package(s)"
    assert commands == [PnpmProjectUpdateCommand(directory="/opt/app")]


async def test_pnpm_run_absorbs_unknown_kwargs_and_tuple_args():
    ctx = _ctx(SimulatedHost(name="h"))
    commands = [
        command
        async for command in pnpm.run(
            ctx,
            "build",
            "/opt/app",
            args=("--mode", "production"),
            if_present=True,
            unknown_pyinfra_option=True,
        )
    ]
    assert commands == [
        PnpmRunCommand(
            script="build",
            directory="/opt/app",
            args=("--mode", "production"),
            if_present=True,
        )
    ]
    assert ctx.changed
    assert ctx.reason == "run script build"


# --- Operations: SimulatedHost seams and end to end -----------------------------


async def test_pnpm_command_seams_mutate_only_the_addressed_state():
    host = SimulatedHost(
        name="h",
        pnpm_packages={"global": {"old": ["1"]}, "directory=/app": {"keep": ["2"]}},
    )
    await send_command(
        host,
        PnpmInstallCommand(packages=("new@3", "@scope/name@4"), directory="/app"),
    )
    assert host.pnpm_packages["directory=/app"] == {
        "keep": ["2"],
        "new": ["3"],
        "@scope/name": ["4"],
    }
    assert host.pnpm_packages["global"] == {"old": ["1"]}
    await send_command(host, PnpmUpdateCommand(packages=("new",), directory="/app"))
    assert host.pnpm_packages["directory=/app"]["new"] == ["3"]
    await send_command(host, PnpmRemoveCommand(packages=("new",), directory="/app"))
    assert "new" not in host.pnpm_packages["directory=/app"]
    await send_command(host, PnpmProjectInstallCommand(directory="/app"))
    assert host.pnpm_modules_up_to_date["/app"] is True
    await send_command(host, PnpmRunCommand(script="build", directory="/app"))


INVENTORY = [
    {
        "host": "h",
        "family": "Ubuntu",
        "connection": {
            "host": "127.0.0.1",
            "user": "admin",
            "key_filename": "id_ed25519",
        },
    }
]


async def test_pnpm_packages_end_to_end_dry_run_install_and_second_pass_noop():
    host = SimulatedHost(name="h")

    def factory(entry: dict) -> SimulatedHost:
        return host

    def deploy(host):
        yield op(
            pnpm.packages,
            name="Install packages",
            packages=("typescript=5.4.5", "cowsay"),
            sudo=True,
        )

    plans, dry_report, _hosts = await run(
        INVENTORY, deploy, host_factory=factory, dry=True
    )
    assert dry_report is None
    assert plans["h"][0].changed
    assert host.pnpm_packages == {}
    assert host.elevated_pnpm_packages == {}

    _plans, report, _hosts = await run(INVENTORY, deploy, host_factory=factory)
    log = format_log(report, show_commands=True)
    assert "$ sudo pnpm --global add typescript@5.4.5 cowsay" in log
    assert host.pnpm_packages == {}
    assert host.elevated_pnpm_packages == {
        "global": {"typescript": ["5.4.5"], "cowsay": [""]}
    }

    # A login-user read still sees its own (empty) tree, never root's install.
    assert await PnpmPackages.process(host) == []

    plans2, report2, _hosts = await run(INVENTORY, deploy, host_factory=factory)
    assert not plans2["h"][0].changed
    log2 = format_log(report2, show_commands=True)
    assert "[no change: packages already in requested state]" in log2
    assert "$ " not in log2


async def test_pnpm_install_and_run_end_to_end_use_fresh_fact_caches():
    host = SimulatedHost(name="h")

    def deploy(host):
        yield op(pnpm.install, name="Install dependencies", directory="/opt/app")
        yield op(pnpm.install, name="Install again", directory="/opt/app")
        yield op(pnpm.run, name="Build", script="build", directory="/opt/app")

    plans, report, _hosts = await run(
        INVENTORY, deploy, host_factory=lambda entry: host
    )
    assert plans["h"][0].changed
    assert plans["h"][1].changed  # prepare reuses its pre-deployment fact cache
    assert plans["h"][2].changed  # run is stateless
    log = format_log(report, show_commands=True)
    assert log.count("$ sh -c 'cd /opt/app && pnpm install'") == 1
    assert "$ sh -c 'cd /opt/app && pnpm run build'" in log
    assert host.pnpm_modules_up_to_date["/opt/app"] is True
    assert host.elevated_pnpm_modules_up_to_date == {}


async def test_pnpm_project_update_seam_converges_only_the_selected_identity():
    login = {
        "/opt/app": {
            "react": ("18.2.0", "18.3.0", "19.0.0", "dependencies", False),
            "legacy": ("1.0.0", "1.0.0", "1.0.0", "dependencies", True),
        },
        "/other": {"vue": ("2.0.0", "2.0.0", "3.0.0", "dependencies", False)},
    }
    elevated = {
        "/opt/app": {"react": ("17.0.0", "18.0.0", "19.0.0", "dependencies", False)}
    }
    for is_elevated in (False, True):
        host = SimulatedHost(
            name="h",
            pnpm_packages={"directory=/opt/app": {"react": ["18.2.0"]}},
            pnpm_outdated=deepcopy(login),
            elevated_pnpm_packages={"directory=/opt/app": {"react": ["17.0.0"]}},
            elevated_pnpm_outdated=deepcopy(elevated),
        )
        selected_outdated = (
            host.elevated_pnpm_outdated if is_elevated else host.pnpm_outdated
        )
        other_outdated = (
            host.pnpm_outdated if is_elevated else host.elevated_pnpm_outdated
        )
        selected_other = deepcopy(
            selected_outdated["/other"] if not is_elevated else {}
        )
        other_original = deepcopy(other_outdated)
        await send_command(
            host,
            PnpmProjectUpdateCommand(directory="/opt/app"),
            sudo=is_elevated,
        )
        packages = host.elevated_pnpm_packages if is_elevated else host.pnpm_packages
        modules = (
            host.elevated_pnpm_modules_up_to_date
            if is_elevated
            else host.pnpm_modules_up_to_date
        )
        assert packages["directory=/opt/app"]["react"] == ["19.0.0"]
        assert modules == {"/opt/app": True}
        assert "react" not in selected_outdated["/opt/app"]
        assert other_outdated == other_original
        if is_elevated:
            assert selected_other == {}
            assert host.pnpm_modules_up_to_date == {}
        else:
            assert selected_outdated["/opt/app"]["legacy"][-1] is True
            assert selected_outdated["/other"] == selected_other
            assert host.elevated_pnpm_modules_up_to_date == {}


async def test_pnpm_update_end_to_end_dry_run_and_second_pass_noop():
    host = SimulatedHost(
        name="h",
        pnpm_packages={"directory=/opt/app": {"react": ["18.2.0"]}},
        pnpm_outdated={
            "/opt/app": {"react": ("18.2.0", "18.3.0", "19.0.0", "dependencies", False)}
        },
    )

    def deploy(host):
        yield op(pnpm.update, name="Update project", directory="/opt/app")
        yield op(pnpm.update, name="Update again", directory="/opt/app")

    plans, dry_report, _hosts = await run(
        INVENTORY, deploy, host_factory=lambda entry: host, dry=True
    )
    assert dry_report is None
    assert plans["h"][0].changed
    assert plans["h"][1].changed
    assert host.pnpm_outdated["/opt/app"]["react"][0] == "18.2.0"

    plans, report, _hosts = await run(
        INVENTORY, deploy, host_factory=lambda entry: host
    )
    assert plans["h"][0].changed
    assert plans["h"][1].changed  # prepare shares the pre-deployment fact cache
    log = format_log(report, show_commands=True)
    assert log.count("$ sh -c 'cd /opt/app && pnpm update --latest'") == 1
    assert "[no change: packages in /opt/app are up to date]" in log
    assert host.pnpm_packages["directory=/opt/app"]["react"] == ["19.0.0"]
    assert host.pnpm_outdated["/opt/app"] == {}
    assert host.pnpm_modules_up_to_date["/opt/app"] is True


async def test_elevated_project_commands_end_to_end_render_complete_shell():
    host = SimulatedHost(
        name="h",
        elevated_pnpm_outdated={
            "/root/app": {
                "react": ("18.2.0", "18.2.0", "19.0.0", "dependencies", False)
            }
        },
    )

    def deploy(host):
        yield op(pnpm.install, name="Install", directory="/root/app", sudo=True)
        yield op(
            pnpm.run, name="Build", script="build", directory="/root/app", sudo=True
        )
        yield op(pnpm.update, name="Update", directory="/root/app", sudo=True)

    _plans, report, _hosts = await run(
        INVENTORY, deploy, host_factory=lambda entry: host
    )
    log = format_log(report, show_commands=True)
    assert "$ sudo sh -c 'cd /root/app && pnpm install'" in log
    assert "$ sudo sh -c 'cd /root/app && pnpm run build'" in log
    assert "$ sudo sh -c 'cd /root/app && pnpm update --latest'" in log
    assert "$ sudo cd " not in log
    assert host.elevated_pnpm_modules_up_to_date == {"/root/app": True}


async def test_elevated_packages_install_converges_without_touching_login_tree():
    host = SimulatedHost(name="h", pnpm_packages={"global": {"typescript": ["5.0.0"]}})

    async def install_elevated():
        request = op(pnpm.packages, packages="typescript=5.4.5", sudo=True)
        ctx, commands = await _materialize(host, request)
        assert ctx.changed
        for command in commands:
            await send_command(host, command, sudo=True)

    await install_elevated()
    assert host.elevated_pnpm_packages == {"global": {"typescript": ["5.4.5"]}}
    assert host.pnpm_packages == {"global": {"typescript": ["5.0.0"]}}
    ctx, commands = await _materialize(
        host, op(pnpm.packages, packages="typescript=5.4.5", sudo=True)
    )
    assert not ctx.changed
    assert commands == []
    # Conversely, the login user still needs its own requested version.
    ctx, commands = await _materialize(
        host, op(pnpm.packages, packages="typescript=5.4.5")
    )
    assert ctx.changed
    assert commands == [PnpmInstallCommand(packages=("typescript@5.4.5",))]


async def test_elevated_project_install_converges_without_touching_login_state():
    host = SimulatedHost(name="h", pnpm_modules_up_to_date={"/root/app": False})
    request = op(pnpm.install, directory="/root/app", doas=True)
    for expected_changed in (True, False):
        ctx, commands = await _materialize(host, request)
        assert ctx.changed is expected_changed
        for command in commands:
            assert command.shell() == "sh -c 'cd /root/app && pnpm install'"
            assert command_shell(command, doas=True) == (
                "doas -n sh -c 'cd /root/app && pnpm install'"
            )
            await send_command(host, command, doas=True)
    assert host.elevated_pnpm_modules_up_to_date == {"/root/app": True}
    assert host.pnpm_modules_up_to_date == {"/root/app": False}


@pytest.mark.parametrize("elevated", [False, True])
async def test_pnpm_send_command_targets_the_requested_package_tree(elevated):
    host = SimulatedHost(
        name="h",
        pnpm_packages={"global": {"old": ["1"]}},
        elevated_pnpm_packages={"global": {"root-old": ["2"]}},
    )
    selected = host.elevated_pnpm_packages if elevated else host.pnpm_packages
    other = host.pnpm_packages if elevated else host.elevated_pnpm_packages
    original = deepcopy(selected["global"])
    other_original = deepcopy(other["global"])
    await send_command(host, PnpmUpdateCommand(packages=("new",)), sudo=elevated)
    assert selected["global"] == {**original, "new": [""]}
    assert other["global"] == other_original
    await send_command(host, PnpmInstallCommand(packages=("new@3",)), sudo=elevated)
    assert selected["global"] == {**original, "new": ["3"]}
    assert other["global"] == other_original
    await send_command(host, PnpmRemoveCommand(packages=("new",)), sudo=elevated)
    assert selected["global"] == original
    assert other["global"] == other_original
