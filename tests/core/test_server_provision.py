# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the Enterprise Linux half of the server tool provisioning example.

issue #107, class B: the ``server`` examples install the ``lsb_release`` command
through ``dnf.packages``, and a bare Enterprise Linux host of *either* major
fails that request with "Unable to find a match" -- the RPM lives in EPEL, which
the base image does not enable, and the package's *name* is the part a script
cannot safely assume (EPEL spells it ``lsb_release`` on EL9 and EL10, verified
live on CentOS Stream 9 and AlmaLinux 10.3, while ``redhat-lsb-core`` is the
older Fedora spelling). ``examples/modules/server/provision_server.py`` answers
that with an ``epel-release`` request of its own, a read-only ``dnf repoquery``
probe between the deploys, and a tool request that names whichever candidate the
host really offers.

These tests import that example module by path -- demo content never enters
``src/`` -- and cover the pure parts of the recipe offline: the probe parser over
both majors' real answers, the probe command (read-only, candidate-complete,
preference-ordered), the per-host name table's default and its use in the request,
the two-request split, request hashability and prepare/apply stability, which
hosts the fan-out keeps, the ordering of the three awaited steps, and the family
routing that keeps RedHat out of the one-deploy table. No connection is opened:
``run``, ``gather_action`` and the sibling helpers are replaced by recording
fakes, so the deploy factories are exercised as far as building their requests.
"""

import importlib.util
from pathlib import Path

import pytest

from reemote import Host, OperationRequest, Privilege

# Import the example module by path: the recipe under test lives in examples/
# (demo content never enters src/), and the example is not a package on sys.path.
_example_path = (
    Path(__file__).resolve().parents[2]
    / "examples"
    / "modules"
    / "server"
    / "provision_server.py"
)
_spec = importlib.util.spec_from_file_location("provision_server_example", _example_path)
provision_server = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(provision_server)

pick_lsb_package = provision_server.pick_lsb_package
redhat_server_packages = provision_server.redhat_server_packages
install_epel_dnf = provision_server.install_epel_dnf
install_tools_dnf = provision_server.install_tools_dnf

# The two demo Enterprise Linux hosts' real, live answers to the probe command:
# one name per line, and (dnf5, EL10) a trailing blank line.
EL9_PROBE_ANSWER = "lsb_release\n"
EL10_PROBE_ANSWER = "lsb_release\n\n"

# An entry of the shape ``Host.from_inventory`` accepts, and the matching plain
# host -- the deploy factories only read ``host.name``.
REDHAT_ENTRY = {
    "host": "web1",
    "family": "RedHat",
    "connection": {"key_path": "~/.ssh/id_ed25519"},
}


def redhat_host(name: str = "web1") -> Host:
    """The provisioning deploys' argument: a RedHat host of inventory ``name``."""
    return Host.from_inventory({**REDHAT_ENTRY, "host": name})


# --- The probe parser: candidate preference over both majors' answers -----------


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        # The two verified live answers: EL9 (dnf4) and EL10 (dnf5, padded).
        (EL9_PROBE_ANSWER, "lsb_release"),
        (EL10_PROBE_ANSWER, "lsb_release"),
        # The older Fedora spelling, for a repository that carries only it.
        ("redhat-lsb-core\n", "redhat-lsb-core"),
        # Both offered: the EPEL name is preferred, whatever the order printed.
        ("lsb_release\nredhat-lsb-core\n", "lsb_release"),
        ("redhat-lsb-core\nlsb_release\n", "lsb_release"),
        # Repository noise around the candidate is not a name; whitespace is.
        ("bash-completion\n  lsb_release  \n", "lsb_release"),
        # No candidate offered: dnf answers an unavailable name with nothing.
        ("", None),
        ("\n", None),
        ("no match\n", None),
    ],
)
def test_pick_lsb_package_prefers_the_candidates_in_order(stdout, expected):
    assert pick_lsb_package(stdout) == expected


def test_probe_command_reads_the_candidates_it_prefers():
    """The command asked of the host matches the candidate table it feeds.

    It is read-only (``repoquery``, never ``install``/``remove``), names every
    candidate in preference order and asks for bare ``%{name}`` output, so the
    parser never has to strip a NEVRA.
    """
    command = provision_server.LSB_PROBE_COMMAND

    assert command.startswith("dnf -q repoquery")
    assert "%{name}" in command
    for mutation in ("install", "remove", "upgrade", "makecache"):
        assert mutation not in command
    positions = [command.index(name) for name in provision_server.LSB_PACKAGE_CANDIDATES]
    assert positions == sorted(positions)


# --- The per-host name table: probed name, documented default -------------------


def test_unprobed_host_falls_back_to_the_documented_default():
    """A host the probe did not answer for keeps the EPEL spelling.

    The fallback tuple is :data:`REDHAT_SERVER_PACKAGES`, so the request a
    failed probe produces is exactly the one the module documents -- the
    failure then lands in dnf's own report instead of a silently skipped tool.
    """
    assert provision_server.LSB_DEFAULT_PACKAGE in provision_server.LSB_PACKAGE_CANDIDATES
    unprobed = redhat_server_packages(redhat_host("unprobed"))
    assert unprobed == provision_server.REDHAT_SERVER_PACKAGES


def test_probed_host_gets_its_own_spelling(monkeypatch):
    """The probe's answer replaces only the head; the base-repository tail holds.

    ``glibc-langpack-fr`` and ``curl`` resolve from BaseOS/AppStream on both
    majors, so they ride along unchanged and in order.
    """
    monkeypatch.setitem(provision_server.LSB_PACKAGE_BY_HOST, "web1", "redhat-lsb-core")

    packages = redhat_server_packages(redhat_host())

    assert packages == ("redhat-lsb-core", *provision_server.REDHAT_TOOL_TAIL)
    assert packages[1:] == provision_server.REDHAT_TOOL_TAIL


# --- The two requests: EPEL first, its own deploy -------------------------------


def test_epel_is_a_request_of_its_own():
    """The repository release is not merged into the tool transaction.

    One dnf transaction cannot resolve against the repository file that same
    transaction installs, so ``install_epel_dnf`` yields only the EPEL request
    and ``install_tools_dnf`` never repeats it.
    """
    host = redhat_host()
    (epel,) = list(install_epel_dnf(host))
    (tools,) = list(install_tools_dnf(host))

    assert epel.name == "Install EPEL repository"
    assert epel.kwargs["packages"] == provision_server.EPEL_PACKAGES
    assert provision_server.EPEL_PACKAGES[0] not in tools.kwargs["packages"]


def test_tool_request_names_the_probed_package_and_elevates():
    host = redhat_host()
    (tools,) = list(install_tools_dnf(host))

    assert tools.kwargs["packages"][0] == provision_server.LSB_DEFAULT_PACKAGE
    assert tools.name == f"Install {tools.kwargs['packages'][0]}, glibc-langpack-fr and curl"
    # The RPM database and /etc/yum.repos.d are root-owned.
    assert tools.sudo is Privilege.ON
    assert tools.doas is Privilege.UNSET


def test_requests_are_hashable_and_identical_across_the_two_phases():
    """Prepare and apply build the same request from the frozen table.

    ``op()`` enforces hashability at construction, and the determinism guard
    compares the two phases by value -- both hold here because the name comes
    from a table filled before the deploy runs, never from live state.
    """
    host = redhat_host()

    for deploy in (install_epel_dnf, install_tools_dnf):
        first = list(deploy(host))
        second = list(deploy(host))
        assert first == second
        assert all(isinstance(request, OperationRequest) for request in first)
        assert {hash(request) for request in first} == {hash(request) for request in second}


# --- The probe fan-out: keep only usable answers --------------------------------


async def test_probe_keeps_only_usable_answers(monkeypatch):
    """A failed probe or an empty answer leaves the host out of the table.

    An action's exit status is data, not an exception, so the host falls back to
    the default spelling; the working hosts still get their own answer. The
    probe itself is the module's read-only command, elevated (an unprivileged
    dnf can stall on a GPG-import prompt for the freshly added repository).
    """
    recorded: dict[str, object] = {}

    async def fake_gather(hosts, action, *, command, sudo):
        recorded["command"] = command
        recorded["sudo"] = sudo
        return {
            host.name: {
                "exit_status": status,
                "stdout": stdout,
            }
            for host, (status, stdout) in zip(
                hosts,
                [
                    (0, EL10_PROBE_ANSWER),  # EL10, dnf5's padded answer
                    (0, "redhat-lsb-core\n"),  # a host offering only the old name
                    (0, ""),  # repositories offer neither candidate
                    (1, "lsb_release\n"),  # the probe itself failed
                ],
                strict=True,
            )
        }

    monkeypatch.setattr(provision_server, "gather_action", fake_gather)
    entries = [{**REDHAT_ENTRY, "host": name} for name in ("alma10", "old", "neither", "broken")]

    picked = await provision_server.probe_redhat_lsb_packages(entries)

    assert picked == {"alma10": "lsb_release", "old": "redhat-lsb-core"}
    assert recorded["command"] == provision_server.LSB_PROBE_COMMAND
    assert recorded["sudo"] is True


# --- The awaited sequence: deploy, probe, deploy --------------------------------


async def test_redhat_sequence_probes_between_the_two_deploys(monkeypatch):
    """The three steps order, and the second deploy sees the probe's answer.

    An action cannot run inside a deploy (prepare must never send), so the
    probe is a barrier between the two ``run`` calls -- and it has to come after
    the EPEL install, whose repository it is querying. Freezing the table
    before the tool deploy is what makes the per-host name legal.
    """
    seen: list[str] = []
    built: dict[str, list] = {}

    async def fake_run(entries, deploy):
        seen.append(deploy.__name__)
        built[deploy.__name__] = [
            request for entry in entries for request in deploy(Host.from_inventory(entry))
        ]

    async def fake_probe(entries):
        assert seen == ["install_epel_dnf"], "the probe needs the repository EPEL installs"
        seen.append("probe")
        return {entry["host"]: "redhat-lsb-core" for entry in entries}

    monkeypatch.setattr(provision_server, "run", fake_run)
    monkeypatch.setattr(provision_server, "probe_redhat_lsb_packages", fake_probe)
    monkeypatch.setattr(provision_server, "LSB_PACKAGE_BY_HOST", {})

    await provision_server.provision_redhat_tools([REDHAT_ENTRY])

    assert seen == ["install_epel_dnf", "probe", "install_tools_dnf"]
    assert built["install_epel_dnf"][0].kwargs["packages"] == provision_server.EPEL_PACKAGES
    assert built["install_tools_dnf"][0].kwargs["packages"][0] == "redhat-lsb-core"


# --- The family routing ---------------------------------------------------------


def test_redhat_is_absent_from_the_one_deploy_table():
    """RedHat needs an action between its deploys, so it is not table material.

    ``TOOL_PROVISIONERS`` maps a family to a *single* branch-free deploy; the
    Enterprise Linux sequence is three awaited steps and runs through
    :func:`provision_redhat_tools`. ``TOOL_FAMILIES`` still reports all three.
    """
    assert set(provision_server.TOOL_PROVISIONERS) == {"Ubuntu", "Alpine"}
    assert provision_server.TOOL_FAMILIES == ("Ubuntu", "RedHat", "Alpine")


async def test_tools_entry_point_routes_each_family(monkeypatch):
    """The one-deploy table gets every non-RedHat host; RedHat goes separately.

    A RedHat host must never be handed to ``apt``/``apk``, and with no RedHat
    host in the inventory the three-step sequence is not run at all.
    """
    calls: list[tuple[str, object]] = []

    async def fake_provision(inventory, provisioners):
        calls.append(("table", sorted(provisioners)))

    async def fake_redhat(entries):
        calls.append(("redhat", sorted(entry["host"] for entry in entries)))

    monkeypatch.setattr(provision_server, "_provision", fake_provision)
    monkeypatch.setattr(provision_server, "provision_redhat_tools", fake_redhat)

    await provision_server.provision_server_tools(
        [
            REDHAT_ENTRY,
            {**REDHAT_ENTRY, "host": "web2"},
            {"host": "alpine", "family": "Alpine"},
        ]
    )
    assert calls == [("table", ["Alpine", "Ubuntu"]), ("redhat", ["web1", "web2"])]

    calls.clear()
    await provision_server.provision_server_tools([{"host": "ubuntu", "family": "Ubuntu"}])
    assert calls == [("table", ["Alpine", "Ubuntu"])]


# --- The provisioning marker: teardown reverses only the recorded delta ---------


def test_marker_round_trip_and_recorded_packages():
    """The marker writes sorted unique lines and reads them back."""
    lines = ["package:httpd", "mount-point:/data", "package:httpd", "locale-gen"]
    content = provision_server._marker_content(lines)

    assert content == "locale-gen\nmount-point:/data\npackage:httpd\n"
    assert provision_server._parse_marker(content) == (
        "locale-gen",
        "mount-point:/data",
        "package:httpd",
    )
    assert provision_server._recorded_packages(
        provision_server._parse_marker(content)
    ) == ("httpd",)


def test_deprovision_removes_only_recorded_packages_seed_and_marker(monkeypatch):
    """A marked host removes its recorded packages, seed and marker only."""
    host = redhat_host()
    monkeypatch.setitem(
        provision_server.MARKER_LINES,
        "web1",
        ("locale-gen", "package:glibc-langpack-fr", "package:httpd"),
    )

    requests = list(provision_server.deprovision_redhat(host))

    assert len(requests) == 3
    assert requests[0].kwargs["path"] == provision_server.LOCALE_GEN_PATH
    assert requests[0].kwargs["present"] is False
    assert requests[1].kwargs["packages"] == ("glibc-langpack-fr", "httpd")
    assert requests[1].kwargs["present"] is False
    assert requests[2].name == "Remove the server provisioning marker"
    assert requests[2].kwargs["path"] == provision_server.MARKER_PATH
    assert requests[2].kwargs["present"] is False


def test_deprovision_without_marker_yields_nothing(monkeypatch):
    """A host with no recorded delta gets no removal request at all."""
    host = redhat_host()
    monkeypatch.setattr(provision_server, "MARKER_LINES", {})

    for deploy in (
        provision_server.remove_mount_points,
        provision_server.unseed_locale_gen_dnf,
        provision_server.remove_packages_dnf,
        provision_server.deprovision_redhat,
    ):
        assert list(deploy(host)) == []


def test_mount_point_removal_is_marker_gated(monkeypatch):
    """Only mount points recorded in the marker are removed."""
    host = redhat_host()
    monkeypatch.setitem(
        provision_server.MARKER_LINES, "web1", ("mount-point:/data",)
    )

    requests = list(provision_server.remove_mount_points(host))

    assert [request.kwargs["path"] for request in requests] == ["/data"]


def test_mount_teardown_command_is_marker_gated():
    """The shell teardown touches storage only when the marker records it."""
    command = provision_server.MOUNT_TEARDOWN_COMMAND

    assert provision_server.MARKER_PATH in command
    assert "grep -qx" in command
    for token in (
        "mount-point:/data",
        "mount-point:/scratch",
        "backing-image",
        "device-link",
    ):
        assert token in command
    assert provision_server.BACKING_IMAGE in command
    assert provision_server.DEVICE_LINK in command


async def test_provision_mounts_installs_util_linux_losetup_before_loop(monkeypatch):
    """Alpine installs the ``losetup`` apk before the loop Shell fan-out."""
    seen: list[tuple[str, object]] = []

    async def fake_run(entries, deploy):
        if deploy is provision_server.install_loop_losetup_apk:
            assert [entry["family"] for entry in entries] == ["Alpine"]
        seen.append(("run", deploy.__name__))

    async def fake_gather(hosts, action, *, command, sudo, doas):
        seen.append(("shell", (command, sudo, doas)))
        return {host.name: {"exit_status": 0, "stdout": "", "stderr": ""} for host in hosts}

    monkeypatch.setattr(provision_server, "run", fake_run)
    monkeypatch.setattr(provision_server, "gather_action", fake_gather)

    await provision_server.provision_mounts(
        [
            {**REDHAT_ENTRY, "host": "alpine1", "family": "Alpine"},
            REDHAT_ENTRY,
        ]
    )

    assert seen[0] == ("run", "create_mount_points")
    assert seen[1] == ("run", "install_loop_losetup_apk")
    assert [kind for kind, _ in seen[2:]] == ["shell", "shell"]
    (request,) = list(provision_server.install_loop_losetup_apk(redhat_host()))
    assert request.kwargs["packages"] == ("losetup",)
    assert request.doas is Privilege.ON
    assert "losetup" in provision_server.FAMILY_PACKAGES["Alpine"]


async def test_deprovision_server_with_no_marker_contacts_no_host(monkeypatch):
    """No marker means no provisioning delta: deprovision runs no deploy."""
    calls: list[str] = []

    async def fake_record_markers(entries):
        provision_server.MARKER_LINES.clear()

    async def fake_run(entries, deploy):
        calls.append(deploy.__name__)

    async def fake_shell(entries, command, *, doas):
        calls.append("shell")

    monkeypatch.setattr(provision_server, "_record_markers", fake_record_markers)
    monkeypatch.setattr(provision_server, "run", fake_run)
    monkeypatch.setattr(provision_server, "_run_shell", fake_shell)

    await provision_server.deprovision_server([REDHAT_ENTRY])

    assert calls == []
