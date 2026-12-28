# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``server.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apk, apt, dnf, files, openrc, systemd
from reemote.provision.server import ServerProvisionVars
from reemote.provision.server import provision as provision_wave
from reemote.stages import ActionRequest, FactRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.server.provision")

PROVISION_ROLE = "server.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
MARKER_PATH = provision_module.MARKER_PATH
LOCALE_GEN_PATH = provision_module.LOCALE_GEN_PATH
BACKING_IMAGE = provision_module.BACKING_IMAGE
DEVICE_LINK = provision_module.DEVICE_LINK
MOUNT_POINTS = provision_module.MOUNT_POINTS
MOUNT_TEARDOWN_COMMAND = provision_module.MOUNT_TEARDOWN_COMMAND
LSB_PROBE_COMMAND = provision_module.LSB_PROBE_COMMAND
FAMILY_PACKAGES = provision_module.FAMILY_PACKAGES
UBUNTU_SERVER_PACKAGES = provision_module.UBUNTU_SERVER_PACKAGES
REDHAT_TOOL_TAIL = provision_module.REDHAT_TOOL_TAIL
LSB_PACKAGE_CANDIDATES = provision_module.LSB_PACKAGE_CANDIDATES
LSB_DEFAULT_PACKAGE = provision_module.LSB_DEFAULT_PACKAGE
EPEL_PACKAGES = provision_module.EPEL_PACKAGES
ALPINE_SERVER_PACKAGES = provision_module.ALPINE_SERVER_PACKAGES
ALPINE_LOOP_PACKAGES = provision_module.ALPINE_LOOP_PACKAGES
KMOD_PACKAGES = provision_module.KMOD_PACKAGES
UBUNTU_WEB_PACKAGES = provision_module.UBUNTU_WEB_PACKAGES
REDHAT_WEB_PACKAGES = provision_module.REDHAT_WEB_PACKAGES
ALPINE_WEB_PACKAGES = provision_module.ALPINE_WEB_PACKAGES
IMAGE_SIZE = provision_module.IMAGE_SIZE
MOUNT_FILESYSTEMS = provision_module.MOUNT_FILESYSTEMS
MKFS_COMMANDS = provision_module.MKFS_COMMANDS

OK = {"exit_status": 0, "stdout": "", "stderr": ""}

FAMILIES = {
    "Ubuntu": {
        "package_func": apt.packages,
        "fact_cls": apt.AptPackages,
        "fact_name": "Read installed APT packages",
        "state": "apt_packages",
        "tool": "sudo",
    },
    "RedHat": {
        "package_func": dnf.packages,
        "fact_cls": dnf.DnfPackages,
        "fact_name": "Read installed DNF packages",
        "state": "packages",
        "tool": "sudo",
    },
    "Alpine": {
        "package_func": apk.packages,
        "fact_cls": apk.ApkInstalledPackages,
        "fact_name": "Read installed APK packages",
        "state": "apk_packages",
        "tool": "doas",
    },
}

ELEVATION_PREFIX = {"Ubuntu": "sudo ", "RedHat": "sudo ", "Alpine": "doas -n "}


def elevated_command(family: str, command: str) -> str:
    """The exact shell ``SimulatedHost`` records once elevation wraps *command*."""
    return f"{ELEVATION_PREFIX[family]}{command}"


def make_inventory(family: str = "Ubuntu", host: str = "host1") -> list[dict]:
    return [
        {
            "host": host,
            "family": family,
            "connection": {
                "address": "192.0.2.10",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
        }
    ]


def provision_vars(inventory: list[dict], present: bool = True):
    """Resolve the wave's role variables with an optional call-site override."""
    return resolve_vars(
        ServerProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    apt_packages: dict | None = None,
    packages: dict | None = None,
    apk_packages: dict | None = None,
    shell_results: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
    host.apk_packages = apk_packages or {}
    host.shell_results = shell_results or {}
    return host


def install_shell_results(family: str, extra: dict | None = None) -> dict:
    """The seeded shell answers a fresh install needs on one family."""
    results = {
        elevated_command(family, provision_module.loop_command(family)): dict(OK)
    }
    if family == "RedHat":
        results[elevated_command("RedHat", LSB_PROBE_COMMAND)] = {
            "exit_status": 0,
            "stdout": "lsb_release\n",
            "stderr": "",
        }
    if extra:
        results.update(extra)
    return results


def expected_delta(family: str) -> set[str]:
    """The marker lines a fresh host of *family* records."""
    lines = {f"package:{package}" for package in FAMILY_PACKAGES[family]}
    if family != "Ubuntu":
        lines.add("locale-gen")
    lines.update(f"mount-point:{point}" for point in MOUNT_POINTS)
    lines.update({"backing-image", "device-link"})
    return lines


def expected_marker_content(family: str) -> str:
    return provision_module._marker_content(expected_delta(family))


def expected_installed(family: str) -> set[str]:
    if family == "Ubuntu":
        return (
            set(UBUNTU_SERVER_PACKAGES)
            | set(KMOD_PACKAGES)
            | set(UBUNTU_WEB_PACKAGES)
        )
    if family == "RedHat":
        return {
            "epel-release",
            LSB_DEFAULT_PACKAGE,
            *REDHAT_TOOL_TAIL,
            *KMOD_PACKAGES,
            *REDHAT_WEB_PACKAGES,
        }
    return (
        set(ALPINE_LOOP_PACKAGES)
        | set(ALPINE_SERVER_PACKAGES)
        | set(KMOD_PACKAGES)
        | set(ALPINE_WEB_PACKAGES)
    )


def expected_install_request_names(family: str) -> list[str]:
    names = [
        "Record the server provisioning delta",
        "Ensure mount point /data",
        "Ensure mount point /scratch",
    ]
    if family == "Ubuntu":
        names += [
            "Install lsb-release, locales and curl",
            "Install kmod",
            "Install nginx",
            "Start and enable nginx",
        ]
    elif family == "RedHat":
        names += [
            "Install EPEL repository",
            "Install lsb_release, glibc-langpack-fr and curl",
            "Install kmod",
            "Seed /etc/locale.gen",
            "Install httpd",
            "Start and enable httpd",
        ]
    else:
        names += [
            "Install losetup",
            "Install lsb-release-minimal, musl-locales and curl",
            "Install kmod",
            "Seed /etc/locale.gen",
            "Install nginx, nginx-openrc and curl",
            "Start and enable nginx",
        ]
    return names


def seed_marker_text(host: SimulatedHost, content: str) -> None:
    """Seed the provisioning marker file with raw text on the host."""
    host.remote_files[MARKER_PATH] = content.encode()
    host.existing_files.add(MARKER_PATH)
    host.file_stats[MARKER_PATH] = {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(content),
    }


def request_names(report, hostname: str) -> list[str]:
    return [entry.name for entry in report.merged().log if entry.host == hostname]


def host_records(report, hostname: str = "host1") -> list:
    return [record for record in report.records if record.host == hostname]


def planned_requests(report, hostname: str = "host1") -> list:
    return [
        record.planned.request
        for record in host_records(report, hostname)
        if record.planned
    ]


def barrier_records(report, hostname: str = "host1") -> list:
    return [record for record in host_records(report, hostname) if record.barrier]


def assert_elevated_by(request, tool: str) -> None:
    """Exactly one escalation tool is set on the request."""
    for name in ("sudo", "doas", "su"):
        elevation = getattr(request, name)
        assert elevation.elevates() is (name == tool)


def assert_shell_barrier_elevated_by(barrier, tool: str) -> None:
    assert barrier.action_cls is Shell
    for name in ("sudo", "doas", "su"):
        assert barrier.kwargs.get(name, False) is (name == tool)


def test_constants_match_the_module_example():
    assert SUPPORTED_FAMILIES == ("Ubuntu", "RedHat", "Alpine")
    assert UBUNTU_SERVER_PACKAGES == ("lsb-release", "locales", "curl")
    assert REDHAT_TOOL_TAIL == ("glibc-langpack-fr", "curl")
    assert LSB_PACKAGE_CANDIDATES == ("lsb_release", "redhat-lsb-core")
    assert LSB_DEFAULT_PACKAGE == "lsb_release"
    assert EPEL_PACKAGES == ("epel-release",)
    assert ALPINE_SERVER_PACKAGES == ("lsb-release-minimal", "musl-locales", "curl")
    assert ALPINE_LOOP_PACKAGES == ("losetup",)
    assert KMOD_PACKAGES == ("kmod",)
    assert provision_module.ALPINE_LOCALE_GEN == "fr_FR UTF-8\n"
    assert provision_module.REDHAT_LOCALE_GEN == "fr_FR.UTF-8 UTF-8\n"
    assert LOCALE_GEN_PATH == "/etc/locale.gen"
    assert UBUNTU_WEB_PACKAGES == ("nginx",)
    assert REDHAT_WEB_PACKAGES == ("httpd",)
    assert ALPINE_WEB_PACKAGES == ("nginx", "nginx-openrc", "curl")
    assert MOUNT_POINTS == ("/data", "/scratch")
    assert BACKING_IMAGE == "/var/lib/reemote-data.img"
    assert DEVICE_LINK == "/dev/reemote-data"
    assert IMAGE_SIZE == "512M"
    assert MOUNT_FILESYSTEMS == {"Alpine": "ext4", "Ubuntu": "ext4", "RedHat": "xfs"}
    assert MKFS_COMMANDS == {
        "ext4": "mkfs.ext4 -q -F",
        "xfs": "mkfs.xfs -q -f",
    }
    assert MARKER_PATH == "/var/lib/reemote-server-provisioned"
    assert FAMILY_PACKAGES["Ubuntu"] == (
        "lsb-release",
        "locales",
        "curl",
        "kmod",
        "nginx",
    )
    assert FAMILY_PACKAGES["RedHat"] == (
        "epel-release",
        "lsb_release",
        "redhat-lsb-core",
        "glibc-langpack-fr",
        "curl",
        "kmod",
        "httpd",
    )
    assert FAMILY_PACKAGES["Alpine"] == (
        "losetup",
        "lsb-release-minimal",
        "musl-locales",
        "curl",
        "kmod",
        "nginx",
        "nginx-openrc",
    )


def test_loop_and_teardown_commands_carry_the_family_filesystem_and_marker():
    assert provision_module.filesystem_of("RedHat") == "xfs"
    assert provision_module.filesystem_of("Ubuntu") == "ext4"
    assert provision_module.filesystem_of("Alpine") == "ext4"
    assert provision_module.filesystem_of("Other") == "ext4"
    for family, expected_fs in (
        ("Ubuntu", "mkfs.ext4 -q -F"),
        ("RedHat", "mkfs.xfs -q -f"),
        ("Alpine", "mkfs.ext4 -q -F"),
    ):
        command = provision_module.loop_command(family)
        assert command.startswith("sh -c ")
        assert expected_fs in command
        assert IMAGE_SIZE in command
        assert BACKING_IMAGE in command
        assert DEVICE_LINK in command
    assert MOUNT_TEARDOWN_COMMAND.startswith("sh -c ")
    assert BACKING_IMAGE in MOUNT_TEARDOWN_COMMAND
    assert DEVICE_LINK in MOUNT_TEARDOWN_COMMAND
    assert MARKER_PATH in MOUNT_TEARDOWN_COMMAND


def test_pick_lsb_package_prefers_candidate_order_and_ignores_blank_lines():
    assert provision_module.pick_lsb_package("lsb_release\n") == "lsb_release"
    assert provision_module.pick_lsb_package("redhat-lsb-core\n") == "redhat-lsb-core"
    assert (
        provision_module.pick_lsb_package("\nredhat-lsb-core\nlsb_release\n\n")
        == "lsb_release"
    )
    assert provision_module.pick_lsb_package("") is None
    assert provision_module.pick_lsb_package("something-else\n") is None


def test_marker_helpers_round_trip_and_recognise_provided_packages():
    content = provision_module._marker_content(
        ("package:curl", "mount-point:/data", "backing-image")
    )
    assert content == "backing-image\nmount-point:/data\npackage:curl\n"
    assert provision_module._parse_marker(content) == (
        "backing-image",
        "mount-point:/data",
        "package:curl",
    )
    assert provision_module._parse_marker("package:curl\n\n package:kmod \n") == (
        "package:curl",
        "package:kmod",
    )
    assert provision_module._parse_marker(None) == ()
    assert provision_module._parse_marker("") == ()
    assert provision_module._recorded_packages(("backing-image", "package:curl")) == (
        "curl",
    )
    assert provision_module._package_present({"curl"}, "curl") is True
    assert provision_module._package_present({"cron"}, "curl") is False
    assert (
        provision_module._package_present({"epel-release-10-1.el10"}, "epel-release")
        is True
    )


def test_model_defaults_to_present_and_is_frozen_with_no_extra_keys():
    model = ServerProvisionVars()
    assert model.present is True
    assert hash(model) == hash(ServerProvisionVars(present=True))
    with pytest.raises(ValidationError):
        ServerProvisionVars(unknown=True)
    with pytest.raises(ValidationError):
        model.present = False


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat", "Alpine"])
async def test_fresh_install_packages_files_and_records_marker_delta(family):
    config = FAMILIES[family]
    inventory = make_inventory(family)
    host = make_host(inventory[0], shell_results=install_shell_results(family))

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(getattr(host, config["state"])) == expected_installed(family)
    expected_marker = expected_marker_content(family)
    assert host.remote_files[MARKER_PATH] == expected_marker.encode()
    assert MARKER_PATH in host.existing_files
    assert MARKER_PATH in host.file_stats
    assert set(MOUNT_POINTS) <= set(host.directory_stats)
    loop_shell = elevated_command(family, provision_module.loop_command(family))
    if family == "Ubuntu":
        assert LOCALE_GEN_PATH not in host.remote_files
        assert host.ran_shells == [loop_shell]
    else:
        locale_content = (
            provision_module.ALPINE_LOCALE_GEN
            if family == "Alpine"
            else provision_module.REDHAT_LOCALE_GEN
        )
        assert host.remote_files[LOCALE_GEN_PATH] == locale_content.encode()
        assert LOCALE_GEN_PATH in host.existing_files
        assert LOCALE_GEN_PATH in host.file_stats
        if family == "RedHat":
            assert host.ran_shells == [
                loop_shell,
                elevated_command("RedHat", LSB_PROBE_COMMAND),
            ]
        else:
            assert host.ran_shells == [loop_shell]

    assert request_names(report, "host1") == expected_install_request_names(family)
    requests = planned_requests(report)
    assert all("present" not in request.kwargs for request in requests)
    for request in requests:
        assert_elevated_by(request, config["tool"])

    marker_request = requests[0]
    assert marker_request.func is files.install
    assert marker_request.kwargs["dest"] == MARKER_PATH
    assert marker_request.kwargs["content"] == expected_marker
    assert marker_request.kwargs["mode"] == "0644"

    directory_requests = [request for request in requests if request.func is files.directory]
    assert [request.kwargs["path"] for request in directory_requests] == list(MOUNT_POINTS)

    package_requests = [
        request
        for request in requests
        if request.func is config["package_func"]
    ]
    if family == "Ubuntu":
        assert [request.kwargs["packages"] for request in package_requests] == [
            UBUNTU_SERVER_PACKAGES,
            KMOD_PACKAGES,
            UBUNTU_WEB_PACKAGES,
        ]
    elif family == "RedHat":
        assert [request.kwargs["packages"] for request in package_requests] == [
            EPEL_PACKAGES,
            (LSB_DEFAULT_PACKAGE, *REDHAT_TOOL_TAIL),
            KMOD_PACKAGES,
            REDHAT_WEB_PACKAGES,
        ]
    else:
        assert [request.kwargs["packages"] for request in package_requests] == [
            ALPINE_LOOP_PACKAGES,
            ALPINE_SERVER_PACKAGES,
            KMOD_PACKAGES,
            ALPINE_WEB_PACKAGES,
        ]


    service_requests = [
        request for request in requests if request.func in (systemd.service, openrc.service)
    ]
    assert len(service_requests) == 1
    service_request = service_requests[0]
    assert service_request.kwargs["running"] is True
    assert service_request.kwargs["enabled"] is True
    if family == "Alpine":
        assert service_request.func is openrc.service
        assert service_request.kwargs["service"] == "nginx"
        assert host.openrc_service_states["default"]["nginx"] == "started"
        assert "nginx" in host.openrc_runlevels["default"]
    else:
        assert service_request.func is systemd.service
        name = "nginx" if family == "Ubuntu" else "httpd"
        unit = f"{name}.service"
        assert service_request.kwargs["service"] == name
        assert host.services[unit] == "active"
        assert unit in host.enabled_services

    barriers = barrier_records(report)
    expected_facts = [
        (config["fact_cls"], (), config["fact_name"]),
        (
            files.FileContents,
            (MARKER_PATH,),
            "Read the server provisioning marker",
        ),
        (files.File, (LOCALE_GEN_PATH,), "Read /etc/locale.gen"),
        (files.File, ("/data",), "Read mount point /data"),
        (files.File, ("/scratch",), "Read mount point /scratch"),
        (files.File, (BACKING_IMAGE,), "Read the mount backing image"),
        (files.File, (DEVICE_LINK,), "Read the mount device link"),
    ]
    assert len(barriers) == len(expected_facts) + (3 if family == "RedHat" else 1)
    for record, (fact_cls, args, name) in zip(barriers, expected_facts):
        assert isinstance(record.barrier, FactRequest)
        assert record.barrier.fact_cls is fact_cls
        assert record.barrier.args == args
        assert record.barrier.name == name
    loop_record = barriers[len(expected_facts)]
    assert isinstance(loop_record.barrier, ActionRequest)
    assert_shell_barrier_elevated_by(loop_record.barrier, config["tool"])
    assert loop_record.barrier.kwargs["command"] == provision_module.loop_command(family)
    assert loop_record.barrier.name == "Provision the loop-backed mount storage"
    if family == "RedHat":
        epel_repo_record = barriers[-2]
        assert isinstance(epel_repo_record.barrier, FactRequest)
        assert epel_repo_record.barrier.fact_cls is dnf.DnfRepositories
        assert epel_repo_record.barrier.name == "Read configured DNF repositories"
        probe_record = barriers[-1]
        assert isinstance(probe_record.barrier, ActionRequest)
        assert_shell_barrier_elevated_by(probe_record.barrier, "sudo")
        assert probe_record.barrier.kwargs["command"] == LSB_PROBE_COMMAND
        assert probe_record.barrier.name == "Probe the EPEL lsb package name"


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        ("lsb_release\n", "lsb_release"),
        ("redhat-lsb-core\n", "redhat-lsb-core"),
        ("\nredhat-lsb-core\n\nlsb_release\n", "lsb_release"),
        ("", "lsb_release"),
    ],
)
async def test_redhat_probe_selects_the_repository_candidate(stdout, expected):
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            elevated_command("RedHat", provision_module.loop_command("RedHat")): dict(
                OK
            ),
            elevated_command("RedHat", LSB_PROBE_COMMAND): {
                "exit_status": 0,
                "stdout": stdout,
                "stderr": "",
            },
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert expected in host.packages
    requests = planned_requests(report)
    tool_request = next(
        request
        for request in requests
        if request.func is dnf.packages
        and request.kwargs["packages"] != EPEL_PACKAGES
        and request.kwargs["packages"] != KMOD_PACKAGES
        and request.kwargs["packages"] != REDHAT_WEB_PACKAGES
    )
    assert tool_request.kwargs["packages"] == (expected, *REDHAT_TOOL_TAIL)
    assert tool_request.name == f"Install {expected}, glibc-langpack-fr and curl"
    assert host.ran_shells == [
        elevated_command("RedHat", provision_module.loop_command("RedHat")),
        elevated_command("RedHat", LSB_PROBE_COMMAND),
    ]


@pytest.mark.parametrize(
    ("exit_status", "stdout", "expected"),
    [
        (1, "redhat-lsb-core\n", "lsb_release"),
        (2, "", "lsb_release"),
    ],
)
async def test_redhat_failed_probe_falls_back_to_default_without_error(
    exit_status, stdout, expected
):
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            elevated_command("RedHat", provision_module.loop_command("RedHat")): dict(
                OK
            ),
            elevated_command("RedHat", LSB_PROBE_COMMAND): {
                "exit_status": exit_status,
                "stdout": stdout,
                "stderr": "repoquery failed",
            },
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert expected in host.packages
    tool_request = next(
        request
        for request in planned_requests(report)
        if request.func is dnf.packages
        and request.kwargs["packages"] == (expected, *REDHAT_TOOL_TAIL)
    )
    assert tool_request.name == f"Install {expected}, glibc-langpack-fr and curl"


async def test_install_delta_excludes_preexisting_packages_and_paths():
    inventory = make_inventory("Ubuntu")
    host = make_host(
        inventory[0],
        apt_packages={"curl": ["8.0"]},
        shell_results=install_shell_results("Ubuntu"),
    )
    # A pre-existing directory reads as False (exists, not a regular file).
    host.file_stats["/data"] = False

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    expected_lines = expected_delta("Ubuntu") - {
        "package:curl",
        "mount-point:/data",
    }
    assert host.remote_files[MARKER_PATH] == provision_module._marker_content(
        expected_lines
    ).encode()
    assert request_names(report, "host1") == expected_install_request_names("Ubuntu")


async def test_alpine_preexisting_losetup_is_not_recorded_but_still_installed():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        apk_packages={"losetup": ["2.42"]},
        shell_results=install_shell_results("Alpine"),
    )

    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    marker = host.remote_files[MARKER_PATH].decode()
    assert "package:losetup\n" not in marker
    assert "package:curl\n" in marker


async def test_redhat_epel_virtual_provider_satisfies_preexisting_record():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={"epel-release-10-1.el10": ["10"]},
        shell_results=install_shell_results("RedHat"),
    )

    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    marker = host.remote_files[MARKER_PATH].decode()
    assert "package:epel-release\n" not in marker
    assert "package:lsb_release\n" in marker


async def test_existing_marker_lines_are_preserved_in_the_delta():
    inventory = make_inventory("Ubuntu")
    host = make_host(
        inventory[0],
        shell_results=install_shell_results("Ubuntu"),
    )
    seed_marker_text(host, "locale-gen\n")

    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    marker = host.remote_files[MARKER_PATH].decode()
    assert "locale-gen\n" in marker
    assert "package:curl\n" in marker


async def test_loop_setup_failure_raises_command_error():
    inventory = make_inventory("Ubuntu")
    loop_command = provision_module.loop_command("Ubuntu")
    host = make_host(
        inventory[0],
        shell_results={
            elevated_command("Ubuntu", loop_command): {
                "exit_status": 1,
                "stdout": "",
                "stderr": "losetup failed",
            },
        },
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == loop_command
    assert error.exit_status == 1
    assert error.stderr == "losetup failed"
    assert host.apt_packages == {}
    assert host.ran_shells == [elevated_command("Ubuntu", loop_command)]


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat", "Alpine"])
async def test_install_then_deprovision_removes_delta_and_marker(family):
    config = FAMILIES[family]
    inventory = make_inventory(family)
    shell_results = install_shell_results(family)
    shell_results[elevated_command(family, MOUNT_TEARDOWN_COMMAND)] = dict(OK)
    host = make_host(inventory[0], shell_results=shell_results)

    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )
    assert host.remote_files[MARKER_PATH] == expected_marker_content(family).encode()

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert getattr(host, config["state"]) == {}
    assert MARKER_PATH not in host.remote_files
    assert MARKER_PATH not in host.existing_files
    assert MARKER_PATH not in host.file_stats
    assert LOCALE_GEN_PATH not in host.remote_files
    assert LOCALE_GEN_PATH not in host.file_stats
    for point in MOUNT_POINTS:
        assert point not in host.directory_stats
    expected_shells = [
        elevated_command(family, provision_module.loop_command(family))
    ]
    if family == "RedHat":
        expected_shells.append(elevated_command("RedHat", LSB_PROBE_COMMAND))
    expected_shells.append(elevated_command(family, MOUNT_TEARDOWN_COMMAND))
    assert host.ran_shells == expected_shells

    recorded = tuple(sorted(FAMILY_PACKAGES[family]))
    expected_names = ["Remove mount point /data", "Remove mount point /scratch"]
    if family != "Ubuntu":
        expected_names.append("Remove the /etc/locale.gen seed")
    expected_names += [
        f"Remove {', '.join(recorded)}",
        "Remove the server provisioning marker",
    ]
    assert request_names(report, "host1") == expected_names

    requests = planned_requests(report)
    expected_funcs = [files.directory, files.directory]
    if family != "Ubuntu":
        expected_funcs.append(files.file)
    expected_funcs += [config["package_func"], files.file]
    assert [request.func for request in requests] == expected_funcs
    for request in requests:
        assert_elevated_by(request, config["tool"])

    remove_request = next(
        request for request in requests if request.func is config["package_func"]
    )
    assert remove_request.kwargs["packages"] == recorded
    assert remove_request.kwargs["present"] is False
    assert remove_request.kwargs.get("purge", False) is (family == "Ubuntu")
    if family != "Ubuntu":
        locale_request = next(
            request
            for request in requests
            if request.func is files.file and request.kwargs["path"] == LOCALE_GEN_PATH
        )
        assert locale_request.kwargs["present"] is False
    marker_request = requests[-1]
    assert marker_request.kwargs["path"] == MARKER_PATH
    assert marker_request.kwargs["present"] is False

    barriers = barrier_records(report)
    assert len(barriers) == 2
    assert isinstance(barriers[0].barrier, FactRequest)
    assert barriers[0].barrier.fact_cls is files.FileContents
    assert barriers[0].barrier.args == (MARKER_PATH,)
    assert barriers[0].barrier.name == "Read the server provisioning marker"
    assert isinstance(barriers[1].barrier, ActionRequest)
    assert_shell_barrier_elevated_by(barriers[1].barrier, config["tool"])
    assert barriers[1].barrier.kwargs["command"] == MOUNT_TEARDOWN_COMMAND
    assert barriers[1].barrier.name == "Tear down the provisioned mount storage"


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat", "Alpine"])
async def test_deprovision_without_marker_preserves_host_state(family):
    config = FAMILIES[family]
    inventory = make_inventory(family)
    preexisting = {name: ["1.0"] for name in expected_installed(family)}
    state = {config["state"]: dict(preexisting)}
    host = make_host(inventory[0], **state)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert getattr(host, config["state"]) == preexisting
    assert host.ran_shells == []
    assert request_names(report, "host1") == []
    assert planned_requests(report) == []
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, FactRequest)
    assert barriers[0].barrier.fact_cls is files.FileContents
    assert barriers[0].barrier.args == (MARKER_PATH,)
    assert barriers[0].barrier.name == "Read the server provisioning marker"


async def test_deprovision_package_only_marker_skips_mount_teardown():
    inventory = make_inventory("Ubuntu")
    host = make_host(
        inventory[0],
        apt_packages={"nginx": ["1.0"], "curl": ["8.0"]},
    )
    seed_marker_text(host, "package:nginx\n")
    host.directory_stats["/data"] = {"mode": 755, "user": "root", "group": "root"}

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {"curl": ["8.0"]}
    assert host.directory_stats["/data"] == {
        "mode": 755,
        "user": "root",
        "group": "root",
    }
    assert host.ran_shells == []
    assert request_names(report, "host1") == [
        "Remove nginx",
        "Remove the server provisioning marker",
    ]
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, FactRequest)
    assert barriers[0].barrier.fact_cls is files.FileContents


async def test_deprovision_mount_only_marker_removes_only_marked_points():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        shell_results={
            elevated_command("Alpine", MOUNT_TEARDOWN_COMMAND): dict(OK)
        },
    )
    seed_marker_text(
        host,
        provision_module._marker_content(
            ("mount-point:/data", "backing-image", "device-link")
        ),
    )
    host.directory_stats["/data"] = {"mode": 755, "user": "root", "group": "root"}
    host.directory_stats["/scratch"] = {"mode": 755, "user": "root", "group": "root"}

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert "/data" not in host.directory_stats
    assert "/scratch" in host.directory_stats
    assert host.ran_shells == [elevated_command("Alpine", MOUNT_TEARDOWN_COMMAND)]
    assert request_names(report, "host1") == [
        "Remove mount point /data",
        "Remove the server provisioning marker",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [files.directory, files.file]
    for request in requests:
        assert_elevated_by(request, "doas")


async def test_deprovision_ubuntu_ignores_locale_gen_marker_line():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0], apt_packages={"nginx": ["1.0"]})
    seed_marker_text(host, "locale-gen\npackage:nginx\n")
    host.remote_files[LOCALE_GEN_PATH] = b"en_US.UTF-8 UTF-8\n"
    host.file_stats[LOCALE_GEN_PATH] = {
        "user": "root",
        "group": "root",
        "mode": 644,
    }

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.remote_files[LOCALE_GEN_PATH] == b"en_US.UTF-8 UTF-8\n"
    assert LOCALE_GEN_PATH in host.file_stats
    assert request_names(report, "host1") == [
        "Remove nginx",
        "Remove the server provisioning marker",
    ]


async def test_mount_teardown_failure_raises_command_error():
    inventory = make_inventory("Ubuntu")
    host = make_host(
        inventory[0],
        apt_packages={"nginx": ["1.0"]},
        shell_results={
            elevated_command("Ubuntu", MOUNT_TEARDOWN_COMMAND): {
                "exit_status": 3,
                "stdout": "",
                "stderr": "umount busy",
            },
        },
    )
    seed_marker_text(
        host,
        provision_module._marker_content(("mount-point:/data", "package:nginx")),
    )
    host.directory_stats["/data"] = {"mode": 755, "user": "root", "group": "root"}

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, False)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == MOUNT_TEARDOWN_COMMAND
    assert error.exit_status == 3
    assert error.stderr == "umount busy"
    assert MARKER_PATH in host.remote_files
    assert "/data" in host.directory_stats
    assert host.apt_packages == {"nginx": ["1.0"]}
    assert host.ran_shells == [elevated_command("Ubuntu", MOUNT_TEARDOWN_COMMAND)]


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(ServerProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True
    host = make_host(inventory[0], shell_results=install_shell_results("RedHat"))

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == expected_installed("RedHat")
    assert request_names(report, "host1") == expected_install_request_names("RedHat")


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(ServerProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False
    host = make_host(inventory[0], packages={"httpd": ["2.4"]})
    seed_marker_text(host, "package:httpd\n")

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert request_names(report, "host1") == [
        "Remove httpd",
        "Remove the server provisioning marker",
    ]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        ServerProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True
    host = make_host(inventory[0], shell_results=install_shell_results("RedHat"))

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == expected_installed("RedHat")
    assert request_names(report, "host1") == expected_install_request_names("RedHat")


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(ServerProvisionVars, PROVISION_ROLE, inventory)


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat", "Alpine"])
async def test_dry_preview_stops_at_first_install_fact_barrier(family):
    config = FAMILIES[family]
    inventory = make_inventory(family)
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert getattr(host, config["state"]) == {}
    assert MARKER_PATH not in host.remote_files
    assert host.ran_shells == []
    records = host_records(report)
    assert records
    assert all(record.planned is None for record in records)
    assert all(record.unknown for record in records)
    assert isinstance(records[0].barrier, FactRequest)
    assert records[0].barrier.fact_cls is config["fact_cls"]
    assert records[0].barrier.name == config["fact_name"]


async def test_dry_preview_resolves_install_facts_and_assumes_loop_action():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    fact_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, FactRequest)
    ]
    assert len(fact_records) == 7
    assert all(record.unknown is False for record in fact_records)
    assert fact_records[0].outcome == []
    assert fact_records[1].outcome is None
    planned = [record.planned for record in host_records(report) if record.planned]
    assert [plan.request.name for plan in planned] == [
        "Record the server provisioning delta",
        "Ensure mount point /data",
        "Ensure mount point /scratch",
        "Install lsb-release, locales and curl",
        "Install kmod",
        "Install nginx",
        "Start and enable nginx",
    ]
    assert [plan.request.func for plan in planned] == [
        files.install,
        files.directory,
        files.directory,
        apt.packages,
        apt.packages,
        apt.packages,
        systemd.service,
    ]
    assert [record.estimated for record in host_records(report) if record.planned] == [
        False,
        False,
        False,
        True,
        True,
        True,
        True,
    ]
    action_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, ActionRequest)
    ]
    assert len(action_records) == 1
    assert action_records[0].unknown is False
    assert action_records[0].assumed is True
    assert action_records[0].estimated is False
    assert action_records[0].outcome == {
        "exit_status": 0,
        "stdout": "",
        "stderr": "",
    }
    assert action_records[0].barrier.name == "Provision the loop-backed mount storage"
    assert (
        action_records[0].barrier.kwargs["command"]
        == provision_module.loop_command("Ubuntu")
    )
    assert host.apt_packages == {}
    assert MARKER_PATH not in host.remote_files
    assert host.ran_shells == []
    assert report.merged().log == []


async def test_dry_preview_deprovision_stops_at_marker_fact_barrier():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0], apt_packages={"nginx": ["1.0"]})
    seed_marker_text(host, "package:nginx\n")

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apt_packages == {"nginx": ["1.0"]}
    assert MARKER_PATH in host.file_stats
    records = host_records(report)
    assert records
    assert all(record.planned is None for record in records)
    assert all(record.unknown for record in records)
    assert isinstance(records[0].barrier, FactRequest)
    assert records[0].barrier.fact_cls is files.FileContents
    assert records[0].barrier.args == (MARKER_PATH,)
    assert planned_requests(report) == []


@pytest.mark.parametrize("present", [True, False])
def test_family_guard_returns_before_first_yield(present):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
