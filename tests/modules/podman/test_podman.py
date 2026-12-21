# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Parity, parser, operation, simulated-seam and export tests for Podman."""

import json
from types import SimpleNamespace

import pytest

import reemote
from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    command_shell,
    format_log,
    format_plan,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import Host
from reemote.modules import podman
from reemote.modules.podman.podman import (
    PodmanBuildCommand,
    PodmanComposeCommand,
    PodmanContainerCommand,
    PodmanContainerExecCommand,
    PodmanContainerInspect,
    PodmanImageCommand,
    PodmanImageInspect,
    PodmanImages,
    PodmanNetworkCommand,
    PodmanNetworks,
    PodmanPods,
    PodmanPruneCommand,
    PodmanPs,
    PodmanQuadlets,
    PodmanSystemInfo,
    PodmanVolumeCommand,
    PodmanVolumes,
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


class CannedPrivilegedHost(CannedShellHost):
    """Record elevated fact reads separately from login-user reads."""

    def __init__(self, stdout: str, *, exit_status: int = 0, stderr: str = ""):
        super().__init__(stdout)
        self.exit_status = exit_status
        self.stderr = stderr
        self.privileged_shells: list[tuple[str, bool, bool, bool]] = []

    async def run_shell_privileged_result(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> SimpleNamespace:
        self.privileged_shells.append((shell, sudo, su, doas))
        return SimpleNamespace(
            stdout=self._stdout, stderr=self.stderr, exit_status=self.exit_status
        )

    async def run_shell_privileged(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> str:
        result = await self.run_shell_privileged_result(
            shell, sudo=sudo, su=su, doas=doas
        )
        return result.stdout


FACTS = [
    (PodmanSystemInfo, "podman_system_info", {}, "podman system info --format=json"),
    (PodmanPs, "podman_containers", [], "podman ps --format=json --all"),
    (PodmanImages, "podman_images", [], "podman image ls --format=json --all"),
    (PodmanVolumes, "podman_volumes", [], "podman volume ls --format=json"),
    (PodmanPods, "podman_pods", [], "podman pod ps --format=json"),
    (PodmanQuadlets, "podman_quadlets", [], "podman quadlet list --format=json"),
    (PodmanNetworks, "podman_networks", [], "podman network ls --format=json"),
]

# The non-empty outputs below preserve pyinfra's tests/facts/podman.* fixture
# values (JSON formatting is compacted). Pyinfra's expected fact is exactly the
# decoded JSON document for every one of these raw-passthrough facts.
SYSTEM_INFO_OUTPUT = """\
{
    "host": {
      "arch": "amd64",
      "buildahVersion": "1.28.2",
      "cgroupManager": "systemd",
      "cgroupVersion": "v2",
      "cgroupControllers": ["cpu", "memory", "pids"],
      "conmon": {
        "package": "conmon_2.1.6+ds1-1_amd64",
        "path": "/usr/bin/conmon",
        "version": "conmon version 2.1.6, commit: unknown"
      },
      "cpus": 6,
      "cpuUtilization": {"userPercent": 4.87, "systemPercent": 5.66, "idlePercent": 89.47},
      "distribution": {"distribution": "debian", "version": "12", "codename": "bookworm"},
      "eventLogger": "journald",
      "hostname": "mcc011",
      "idMappings": {
        "gidmap": [
          {"container_id": 0, "host_id": 1000, "size": 1},
          {"container_id": 1, "host_id": 100000, "size": 65536}
        ],
        "uidmap": [
          {"container_id": 0, "host_id": 1000, "size": 1},
          {"container_id": 1, "host_id": 100000, "size": 65536}
        ]
      },
      "kernel": "6.1.0-26-amd64",
      "logDriver": "journald",
      "memFree": 11634356224,
      "memTotal": 16606085120,
      "networkBackend": "cni",
      "ociRuntime": {
        "name": "crun",
        "package": "crun_1.8.1-1+deb12u1_amd64",
        "path": "/usr/bin/crun",
        "version": "crun version 1.8.1\\ncommit: f8a096be060b22ccd3d5f3ebe44108517fbf6c30\\nrundir: /run/user/1000/crun\\nspec: 1.0.0\\n+SYSTEMD +SELINUX +APPARMOR +CAP +SECCOMP +EBPF +YAJL"
      },
      "os": "linux",
      "remoteSocket": {"path": "/run/user/1000/podman/podman.sock"},
      "serviceIsRemote": false,
      "security": {
        "apparmorEnabled": false,
        "capabilities": "CAP_CHOWN,CAP_DAC_OVERRIDE,CAP_FOWNER,CAP_FSETID,CAP_KILL,CAP_NET_BIND_SERVICE,CAP_SETFCAP,CAP_SETGID,CAP_SETPCAP,CAP_SETUID,CAP_SYS_CHROOT",
        "rootless": true,
        "seccompEnabled": true,
        "seccompProfilePath": "/usr/share/containers/seccomp.json",
        "selinuxEnabled": false
      },
      "slirp4netns": {
        "executable": "/usr/bin/slirp4netns",
        "package": "slirp4netns_1.2.0-1_amd64",
        "version": "slirp4netns version 1.2.0\\ncommit: 656041d45cfca7a4176f6b7eed9e4fe6c11e8383\\nlibslirp: 4.7.0\\nSLIRP_CONFIG_VERSION_MAX=4\\nlibseccomp: 2.5.4"
      },
      "swapFree": 7998533632,
      "swapTotal": 7998533632,
      "uptime": "502h 36m 25.00s (Approximately 20.92 days)",
      "linkmode": "dynamic"
    },
    "store": {
      "configFile": "/home/sysadmin/.config/containers/storage.conf",
      "containerStore": {"number": 0, "paused": 0, "running": 0, "stopped": 0},
      "graphDriverName": "vfs",
      "graphOptions": {},
      "graphRoot": "/home/sysadmin/.local/share/containers/storage",
      "graphRootAllocated": 116060811264,
      "graphRootUsed": 11818217472,
      "graphStatus": {},
      "imageCopyTmpDir": "/var/tmp",
      "imageStore": {"number": 0},
      "runRoot": "/run/user/1000/containers",
      "volumePath": "/home/sysadmin/.local/share/containers/storage/volumes"
    },
    "registries": {},
    "plugins": {
      "volume": ["local"],
      "network": ["bridge", "macvlan", "ipvlan"],
      "log": ["k8s-file", "none", "passthrough", "journald"],
      "authorization": null
    },
    "version": {
      "APIVersion": "4.3.1",
      "Version": "4.3.1",
      "GoVersion": "go1.19.8",
      "GitCommit": "",
      "BuiltTime": "Thu Jan  1 01:00:00 1970",
      "Built": 0,
      "OsArch": "linux/amd64",
      "Os": "linux"
    }
}
"""

PS_OUTPUT = """\
[
  {
    "AutoRemove": true,
    "Command": ["bash"],
    "CreatedAt": "3 seconds ago",
    "Exited": false,
    "ExitedAt": -62135596800,
    "ExitCode": 0,
    "Id": "a0319f34c9948123e217e0d145f35ad4903517f96d7c096145169dc70ed6badf",
    "Image": "docker.io/library/debian:unstable",
    "ImageID": "e1234e51d050c2c0e7d2517cc5d6e6db6b91de08124e56246bdd8acd01f4af92",
    "IsInfra": false,
    "Labels": null,
    "Mounts": [],
    "Names": ["blissful_cerf"],
    "Namespaces": {},
    "Networks": [],
    "Pid": 74195,
    "Pod": "",
    "PodName": "",
    "Ports": null,
    "Size": null,
    "StartedAt": 1730384087,
    "State": "running",
    "Status": "Up 3 seconds ago",
    "Created": 1730384086
  }
]
"""

IMAGES_OUTPUT = """\
[
  {
    "Id": "c9c1077449dead9e30ac230b376e761345deceab3fba17e74eeb71fcdb385845",
    "ParentId": "",
    "RepoTags": null,
    "RepoDigests": [
      "gcr.io/distroless/static-debian13@sha256:963fa6c544fe5ce420f1f54fb88b6fb01479f054c8056d0f74cc2c6000df5240",
      "gcr.io/distroless/static-debian13@sha256:dfadf31470f770fcabd48903762dce126958e98d1ce320acf1216bbfaa42d79c"
    ],
    "Size": 3255272,
    "SharedSize": 0,
    "VirtualSize": 3255272,
    "Labels": null,
    "Containers": 0,
    "Digest": "sha256:963fa6c544fe5ce420f1f54fb88b6fb01479f054c8056d0f74cc2c6000df5240",
    "History": ["gcr.io/distroless/static-debian13:nonroot"],
    "Names": ["gcr.io/distroless/static-debian13:nonroot"],
    "Created": 0,
    "CreatedAt": "1970-01-01T00:00:00Z"
  },
  {
    "Id": "16dc3bf48e82d960a688b7cd6fc92155cf11043535a9770f0f37d97667386787",
    "ParentId": "",
    "RepoTags": null,
    "RepoDigests": [
      "gcr.io/distroless/python3-debian13@sha256:5e4f66494f35b29ac8356a0119a4e0545aedb64e5058264660fc43e6c84d74d2",
      "gcr.io/distroless/python3-debian13@sha256:886011e8c25a19ab38fa6d929e06b47d4fd3661d1dff61c6b4ebb4becd030c37"
    ],
    "Size": 62088759,
    "SharedSize": 0,
    "VirtualSize": 62088759,
    "Labels": null,
    "Containers": 0,
    "Digest": "sha256:886011e8c25a19ab38fa6d929e06b47d4fd3661d1dff61c6b4ebb4becd030c37",
    "History": ["gcr.io/distroless/python3-debian13:nonroot"],
    "Names": ["gcr.io/distroless/python3-debian13:nonroot"],
    "Created": 0,
    "CreatedAt": "1970-01-01T00:00:00Z"
  }
]
"""

VOLUMES_OUTPUT = """\
[
  {
    "Name": "testvol",
    "Driver": "local",
    "Mountpoint": "/home/user/.local/share/containers/storage/volumes/testvol/_data",
    "CreatedAt": "2026-07-25T19:56:02.661565428+02:00",
    "Labels": {"hello": ""},
    "Scope": "local",
    "Options": {},
    "MountCount": 0,
    "NeedsCopyUp": true,
    "NeedsChown": true,
    "LockNumber": 1
  }
]
"""

PODS_OUTPUT = """\
[
  {
    "Cgroup": "user.slice",
    "Containers": [],
    "Created": "2026-05-08T14:29:50.634923891+02:00",
    "Id": "1c8e9eccfbea565c5ad34d6f79e8abe482b6cf4a6ebcea63d20fc2b71bddecf5",
    "InfraId": "",
    "Name": "pod_test",
    "Namespace": "",
    "Networks": [],
    "Status": "Created",
    "Labels": {}
  }
]
"""

QUADLETS_OUTPUT = """\
[
  {
    "Name": "example.container",
    "UnitName": "example.service",
    "Path": "/home/user/.config/containers/systemd/example.container",
    "Status": "inactive/dead",
    "App": ""
  }
]
"""

NETWORKS_OUTPUT = """\
[
  {
    "name": "podman",
    "id": "2f259bab93aaaaa2542ba43ef33eb990d0999ee1b9924b557b7be53c0b7a1bb9",
    "driver": "bridge",
    "network_interface": "podman0",
    "created": "2026-07-25T20:07:46.543753153+02:00",
    "subnets": [{"subnet": "[IP_ADDRESS]/16", "gateway": "[IP_ADDRESS]"}],
    "ipv6_enabled": false,
    "internal": false,
    "dns_enabled": false,
    "ipam_options": {"driver": "host-local"}
  }
]
"""

NONEMPTY_CASES = [
    (PodmanSystemInfo, SYSTEM_INFO_OUTPUT),
    (PodmanPs, PS_OUTPUT),
    (PodmanImages, IMAGES_OUTPUT),
    (PodmanVolumes, VOLUMES_OUTPUT),
    (PodmanPods, PODS_OUTPUT),
    (PodmanQuadlets, QUADLETS_OUTPUT),
    (PodmanNetworks, NETWORKS_OUTPUT),
]

CONTAINER_INSPECT_OUTPUT = """\
[
  {
    "Id": "abc123def456",
    "Name": "web app",
    "State": {"Status": "running", "Running": true},
    "Config": {"Image": "docker.io/library/nginx:alpine", "Labels": {"tier": "frontend"}},
    "Mounts": [{"Type": "volume", "Source": "data", "Destination": "/data"}]
  }
]
"""

IMAGE_INSPECT_OUTPUT = """\
[
  {
    "Id": "sha256:abc123",
    "RepoTags": ["docker.io/library/nginx:alpine"],
    "RepoDigests": ["docker.io/library/nginx@sha256:def456"],
    "Config": {"Env": ["PATH=/usr/local/sbin:/usr/local/bin"]},
    "Size": 123456
  }
]
"""

INSPECT_CASES = [
    (PodmanContainerInspect, "web app", CONTAINER_INSPECT_OUTPUT),
    (PodmanImageInspect, "nginx:alpine", IMAGE_INSPECT_OUTPUT),
]


def test_commands_match_pyinfra():
    for fact, _seam, _empty, command in FACTS:
        assert fact.COMMAND == command


@pytest.mark.parametrize(("fact", "output"), NONEMPTY_CASES)
async def test_real_transport_matches_pyinfra_fixtures(fact, output):
    host = CannedShellHost(output)
    assert await fact.process(host) == json.loads(output)
    assert host.shells == [fact.COMMAND]


@pytest.mark.parametrize(("fact", "output"), NONEMPTY_CASES)
def test_parse_matches_pyinfra_expected_facts(fact, output):
    assert fact.parse(output.splitlines()) == json.loads(output)


@pytest.mark.parametrize(("fact", "_seam", "empty", "_command"), FACTS)
@pytest.mark.parametrize("output", ["", "\n \t", "not json", "{", "null", "42", '"text"'])
def test_empty_malformed_or_scalar_json_reads_as_empty(fact, _seam, empty, _command, output):
    assert fact.parse(output.splitlines()) == empty


@pytest.mark.parametrize(("fact", "_seam", "empty", "_command"), FACTS)
def test_wrong_top_level_type_reads_as_empty(fact, _seam, empty, _command):
    wrong_type = "[]" if isinstance(empty, dict) else "{}"
    assert fact.parse([wrong_type]) == empty


@pytest.mark.parametrize(("fact", "_seam", "empty", "_command"), FACTS)
async def test_empty_real_transport(fact, _seam, empty, _command):
    assert await fact.process(CannedShellHost("")) == empty


def test_raw_fields_order_null_and_escaped_newlines_are_preserved():
    info = PodmanSystemInfo.parse(SYSTEM_INFO_OUTPUT.splitlines())
    assert info["host"]["ociRuntime"]["version"].startswith("crun version 1.8.1\ncommit:")
    assert info["plugins"]["authorization"] is None
    assert list(info) == ["host", "store", "registries", "plugins", "version"]
    images = PodmanImages.parse(IMAGES_OUTPUT.splitlines())
    assert [image["Id"] for image in images] == [
        "c9c1077449dead9e30ac230b376e761345deceab3fba17e74eeb71fcdb385845",
        "16dc3bf48e82d960a688b7cd6fc92155cf11043535a9770f0f37d97667386787",
    ]
    assert images[0]["RepoTags"] is None


@pytest.mark.parametrize(("fact", "seam", "empty", "_command"), FACTS)
async def test_default_seams_are_empty_and_never_reach_the_shell(fact, seam, empty, _command):
    host = SimulatedHost(name="h")
    assert await fact.process(host) == empty
    assert host.ran_shells == []


@pytest.mark.parametrize(("fact", "output"), NONEMPTY_CASES)
async def test_seam_returns_a_deep_copy(fact, output):
    expected = json.loads(output)
    host = SimulatedHost(name="h", **{fact.SEAM: expected})
    result = await fact.process(host)
    assert result == expected
    assert result is not expected
    if isinstance(result, dict):
        result["host"]["hostname"] = "changed"
    else:
        result[0]["Name" if "Name" in result[0] else "name"] = "changed"
    assert await fact.process(host) == expected
    assert host.ran_shells == []


async def test_gather_fact_fans_out_over_inventory_order():
    first = SimulatedHost(name="first", podman_containers=json.loads(PS_OUTPUT))
    second = SimulatedHost(name="second")
    results = await gather_fact([first, second], PodmanPs)
    assert list(results) == ["first", "second"]
    assert results["first"] == json.loads(PS_OUTPUT)
    assert results["second"] == []
    assert first.ran_shells == second.ran_shells == []


async def test_gather_fact_uses_real_transport_per_host():
    first = CannedShellHost(PS_OUTPUT)
    first.name = "first"
    second = CannedShellHost("[]")
    second.name = "second"
    assert await gather_fact([first, second], PodmanPs) == {
        "first": json.loads(PS_OUTPUT),
        "second": [],
    }
    assert first.shells == second.shells == [PodmanPs.COMMAND]


@pytest.mark.parametrize(("fact", "reference", "_output"), INSPECT_CASES)
def test_inspect_commands_quote_references(fact, reference, _output):
    quoted = "'web app'" if reference == "web app" else reference
    assert fact.command(reference) == f"{fact.COMMAND_PREFIX} {quoted}"


@pytest.mark.parametrize(("fact", "reference", "output"), INSPECT_CASES)
async def test_inspect_real_transport_returns_first_object(fact, reference, output):
    host = CannedShellHost(output)
    assert await fact.process(host, reference) == json.loads(output)[0]
    assert host.shells == [fact.command(reference)]


@pytest.mark.parametrize(("fact", "_reference", "output"), INSPECT_CASES)
def test_inspect_parser_preserves_raw_fields_and_uses_first_object(fact, _reference, output):
    parsed = json.loads(output)
    result = fact.parse(json.dumps([parsed[0], {"Id": "ignored"}]).splitlines())
    assert result == parsed[0]
    assert result is not parsed[0]
    if fact is PodmanContainerInspect:
        assert result["State"] == {"Status": "running", "Running": True}
        assert result["Mounts"][0]["Destination"] == "/data"
    else:
        assert result["RepoTags"] == ["docker.io/library/nginx:alpine"]
        assert result["Config"]["Env"][0].startswith("PATH=")


@pytest.mark.parametrize(("fact", "_reference", "_output"), INSPECT_CASES)
@pytest.mark.parametrize(
    "output",
    ["", "\n \t", "not json", "{", "null", "42", '"text"', "{}", "[]", "[null]", "[1]"],
)
def test_inspect_parser_returns_none_for_empty_or_wrong_shapes(
    fact, _reference, _output, output
):
    assert fact.parse(output.splitlines()) is None


@pytest.mark.parametrize(("fact", "reference", "_output"), INSPECT_CASES)
async def test_inspect_empty_real_transport_returns_none(fact, reference, _output):
    assert await fact.process(CannedShellHost(""), reference) is None


@pytest.mark.parametrize(("fact", "reference", "_output"), INSPECT_CASES)
async def test_inspect_default_and_missing_seams_never_reach_the_shell(fact, reference, _output):
    host = SimulatedHost(name="h")
    assert await fact.process(host, reference) is None
    assert await fact.process(host, "missing") is None
    assert host.ran_shells == []


@pytest.mark.parametrize(("fact", "reference", "output"), INSPECT_CASES)
async def test_inspect_seam_returns_a_deep_copy(fact, reference, output):
    expected = json.loads(output)[0]
    host = SimulatedHost(name="h", **{fact.SEAM: {reference: expected}})
    result = await fact.process(host, reference)
    assert result == expected
    assert result is not expected
    result["Config"]["changed"] = True
    assert await fact.process(host, reference) == expected
    assert host.ran_shells == []


@pytest.mark.parametrize(("fact", "reference", "output"), INSPECT_CASES)
async def test_inspect_elevated_seams_are_independent(fact, reference, output):
    rootless = json.loads(output)[0]
    elevated = {**rootless, "Id": "rootful-id"}
    host = SimulatedHost(
        name="h",
        **{
            fact.SEAM: {reference: rootless},
            f"elevated_{fact.SEAM}": {reference: elevated},
        },
    )
    assert await fact.process(host, reference) == rootless
    assert await fact.process(host, reference, sudo=True) == elevated
    assert host.ran_shells == []

    rootless_only = SimulatedHost(name="h", **{fact.SEAM: {reference: rootless}})
    assert await fact.process(rootless_only, reference, doas=True) is None
    assert rootless_only.ran_shells == []


@pytest.mark.parametrize(("fact", "reference", "output"), INSPECT_CASES)
async def test_inspect_privileged_transport_forwards_every_flag(fact, reference, output):
    host = CannedPrivilegedHost(output)
    assert await fact.process(host, reference, sudo=True, su=True, doas=True) == json.loads(output)[0]
    assert host.shells == []
    assert host.privileged_shells == [(fact.command(reference), True, True, True)]


@pytest.mark.parametrize(("fact", "reference", "_output"), INSPECT_CASES)
async def test_inspect_privileged_missing_reference_returns_none(fact, reference, _output):
    host = CannedPrivilegedHost("", exit_status=1, stderr="no such object")
    assert await fact.process(host, reference, sudo=True) is None
    assert host.privileged_shells == [(fact.command(reference), True, False, False)]


@pytest.mark.parametrize(("fact", "reference", "_output"), INSPECT_CASES)
async def test_inspect_privileged_command_not_found_still_raises(fact, reference, _output):
    host = CannedPrivilegedHost("", exit_status=127, stderr="podman: not found")
    with pytest.raises(reemote.CommandNotFoundError) as raised:
        await fact.process(host, reference, sudo=True)
    assert raised.value.exit_status == 127
    assert host.privileged_shells == [(fact.command(reference), True, False, False)]


@pytest.mark.parametrize(("fact", "reference", "output"), INSPECT_CASES)
@pytest.mark.parametrize("elevated", [False, True])
async def test_inspect_transport_preserves_unicode_json_separators(
    fact, reference, output, elevated
):
    payload = json.loads(output)[0]
    value = "a\u0085b\u2028c\u2029d"
    payload["Config"]["Unicode"] = value
    stdout = json.dumps([payload], ensure_ascii=False)
    host = CannedPrivilegedHost(stdout) if elevated else CannedShellHost(stdout)
    kwargs = {"sudo": True} if elevated else {}
    result = await fact.process(host, reference, **kwargs)
    assert result["Config"]["Unicode"] == value


async def test_gather_fact_passes_inspect_reference_in_inventory_order():
    first = SimulatedHost(
        name="first",
        podman_container_inspect={"app": {"Id": "first-id", "Config": {}}},
    )
    second = SimulatedHost(name="second")
    results = await gather_fact([first, second], PodmanContainerInspect, "app")
    assert list(results) == ["first", "second"]
    assert results["first"] == {"Id": "first-id", "Config": {}}
    assert results["second"] is None
    assert first.ran_shells == second.ran_shells == []


@pytest.mark.parametrize(
    ("operation", "options", "command"),
    [
        (podman.container, {"container": "app", "image": "nginx"}, PodmanPs.COMMAND),
        (podman.image, {"image": "nginx:1"}, PodmanImages.COMMAND),
        (podman.build, {"path": "/srv/app", "tags": ("app:1",)}, PodmanImages.COMMAND),
        (podman.volume, {"volume": "data"}, PodmanVolumes.COMMAND),
        (podman.network, {"network": "app"}, PodmanNetworks.COMMAND),
    ],
)
async def test_fact_backed_operations_read_as_the_request_identity(
    operation, options, command
):
    host = CannedPrivilegedHost("[]")
    ctx = OpContext(
        host=host,
        facts=FactCache(host, phase="prepare"),
        sudo=True,
        su=True,
        doas=True,
    )
    assert [item async for item in operation(ctx, **options)]
    assert host.shells == []
    assert host.privileged_shells == [(command, True, True, True)]


@pytest.mark.parametrize(("fact", "output"), NONEMPTY_CASES)
async def test_elevated_fact_seams_are_independent(fact, output):
    host = SimulatedHost(name="h", **{fact.SEAM: json.loads(output)})
    assert await fact.process(host, sudo=True) == fact.EXPECTED()
    assert host.ran_shells == []


def test_public_exports_are_identical_at_every_level():
    for name in (
        "PodmanSystemInfo",
        "PodmanPs",
        "PodmanImages",
        "PodmanVolumes",
        "PodmanPods",
        "PodmanQuadlets",
        "PodmanNetworks",
        "PodmanContainerInspect",
        "PodmanImageInspect",
    ):
        assert getattr(reemote, name) is getattr(podman, name)
        assert getattr(podman, name) is getattr(podman.podman, name)
        assert name in reemote.__all__
        assert name in podman.__all__
        assert name in podman.podman.__all__
    assert reemote.podman is podman
    assert "podman" in reemote.modules.__all__


async def materialize(host, operation, **kwargs):
    """Materialize one operation against a simulated host's fresh fact cache."""
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [command async for command in operation(ctx, **kwargs)]
    return ctx, commands


# --- Descriptor rendering -----------------------------------------------------


def test_podman_container_descriptor_renders_every_create_option():
    command = PodmanContainerCommand(
        action="create",
        container="web app",
        image="nginx:alpine",
        ports=("8080:80",),
        networks=("proxy",),
        volumes=("data:/data",),
        env_vars=("MODE=prod",),
        env_files=("/etc/app.env",),
        labels=("tier=frontend",),
        pull_always=True,
        restart_policy="unless-stopped",
        auto_remove=True,
        mounts=("type=bind,source=/src,target=/app",),
        privileged=True,
        hostname="web",
        entrypoint="/bin/sh",
        user="1000:1000",
        cpus=1.5,
        memory="512m",
        extra_args=("--cap-add", "NET_ADMIN"),
        dns=("1.1.1.1",),
        command="sh -c 'echo ready'",
    )
    assert command.shell() == (
        "podman container create --name 'web app' --network proxy -p 8080:80 "
        "-v data:/data --mount type=bind,source=/src,target=/app -e MODE=prod "
        "--env-file /etc/app.env --label tier=frontend --pull always "
        "--restart unless-stopped --rm --privileged --hostname web "
        "--entrypoint /bin/sh --user 1000:1000 --cpus 1.5 --memory 512m "
        "--cap-add NET_ADMIN --dns 1.1.1.1 nginx:alpine sh -c 'echo ready'"
    )
    assert command_shell(PodmanContainerCommand(action="start", container="web app"), sudo=True) == (
        "sudo podman container start 'web app'"
    )
    assert PodmanContainerCommand(action="stop", container="web").shell() == "podman container stop web"
    assert PodmanContainerCommand(action="remove", container="web").shell() == "podman container rm -f web"


def test_podman_image_build_and_volume_descriptors_render_options():
    assert PodmanImageCommand(action="pull", image="nginx:alpine").shell() == (
        "podman image pull nginx:alpine"
    )
    assert PodmanImageCommand(action="remove", image="nginx:alpine").shell() == (
        "podman image rm nginx:alpine"
    )
    build = PodmanBuildCommand(
        path="/srv/my app",
        tags=("app:1", "registry.local/app:latest"),
        dockerfile="docker/Containerfile",
        build_args=(("VERSION", "1"),),
        labels=(("org.opencontainers.image.source", "https://example.test/app"),),
        target="runtime",
        platform="linux/arm64",
        network="host",
        cache_from=("type=registry,ref=registry.local/app:cache",),
        cache_to=("type=local,dest=/tmp/cache",),
        secrets=("id=token,src=/run/token",),
        pull=True,
        no_cache=True,
        builder="multiarch",
    )
    assert build.shell() == (
        "podman build --builder multiarch -t app:1 -t registry.local/app:latest "
        "-f docker/Containerfile --build-arg VERSION=1 "
        "--label org.opencontainers.image.source=https://example.test/app "
        "--target runtime --platform linux/arm64 --network host "
        "--cache-from type=registry,ref=registry.local/app:cache "
        "--cache-to type=local,dest=/tmp/cache "
        "--secret id=token,src=/run/token --pull --no-cache '/srv/my app'"
    )
    assert PodmanVolumeCommand(
        action="create", volume="data", driver="local", labels=("env=test",), options=("type=tmpfs",)
    ).shell() == "podman volume create data -d local --label env=test --opt type=tmpfs"
    assert PodmanVolumeCommand(action="remove", volume="data").shell() == "podman volume rm data"


def test_podman_network_prune_and_compose_descriptors_render_options():
    assert PodmanNetworkCommand(
        action="create", network="app", driver="bridge", gateway="10.0.0.1",
        ip_range="10.0.0.128/25", ipam_driver="host-local", subnet="10.0.0.0/24",
        opts=("mtu=1400",), ipam_opts=("route=10.1.0.0/16",), labels=("env=test",),
    ).shell() == (
        "podman network create app -d bridge --gateway 10.0.0.1 "
        "--ip-range 10.0.0.128/25 --ipam-driver host-local --subnet 10.0.0.0/24 "
        "--opt mtu=1400 --ipam-opt route=10.1.0.0/16 --label env=test"
    )
    assert PodmanNetworkCommand(action="remove", network="app").shell() == "podman network rm app"
    assert PodmanPruneCommand(all=True, volumes=True, filter="until=24h").shell() == (
        "podman system prune -a --filter=until=24h --volumes -f"
    )
    assert PodmanComposeCommand(
        project_directory="/srv/app", files=("compose.yml", "compose.prod.yml"),
        project_name="app", pull="always", build=True, force_recreate=True,
    ).shell() == (
        "podman compose --project-directory /srv/app --project-name app "
        "-f compose.yml -f compose.prod.yml up -d --pull always --build "
        "--force-recreate --remove-orphans"
    )
    assert PodmanComposeCommand(
        project_directory="/srv/app", present=False, remove_volumes=True,
    ).shell() == "podman compose --project-directory /srv/app down -v --remove-orphans"


def test_podman_container_exec_descriptor_supports_shell_and_argv():
    options = {
        "container": "app",
        "user": "appuser",
        "workdir": "/srv",
        "env": (("STAGE", "prod"),),
        "detach": True,
        "privileged": True,
        "tty": True,
    }
    assert PodmanContainerExecCommand(command="echo ready > /tmp/ready", **options).shell() == (
        "podman exec --detach --privileged --tty --user appuser --workdir /srv "
        "--env STAGE=prod app sh -c 'echo ready > /tmp/ready'"
    )
    assert PodmanContainerExecCommand(command=("echo", "hello world"), **options).shell().endswith(
        "app echo 'hello world'"
    )


# --- Container reconciliation --------------------------------------------------


@pytest.mark.parametrize("start", [True, False])
async def test_podman_container_create_and_optional_start(start):
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host, podman.container, container="app", image="nginx:alpine", start=start,
    )
    assert ctx.changed
    assert ctx.reason == "container app absent, will create"
    expected = [PodmanContainerCommand(action="create", container="app", image="nginx:alpine")]
    if start:
        expected.append(PodmanContainerCommand(action="start", container="app"))
    assert commands == expected


@pytest.mark.parametrize(
    ("state", "start", "action", "reason"),
    [
        ("running", True, None, "container app already in requested state"),
        ("exited", True, "start", "container app stopped, will start"),
        ("running", False, "stop", "container app running, will stop"),
        ("exited", False, None, "container app already in requested state"),
    ],
)
async def test_podman_container_reconciles_running_state(state, start, action, reason):
    host = SimulatedHost(name="h", podman_containers=[{"Id": "abc123", "Names": ["app"], "State": state}])
    ctx, commands = await materialize(host, podman.container, container="app", start=start)
    assert ctx.reason == reason
    assert ctx.changed is (action is not None)
    assert commands == ([] if action is None else [PodmanContainerCommand(action=action, container="app")])


async def test_podman_container_force_recreates_in_order():
    host = SimulatedHost(name="h", podman_containers=[{"Id": "abc123", "Names": ["app"], "State": "running"}])
    ctx, commands = await materialize(
        host, podman.container, container="app", image="nginx:alpine", force=True,
    )
    assert ctx.changed
    assert ctx.reason == "container app present, will recreate"
    assert commands == [
        PodmanContainerCommand(action="remove", container="app"),
        PodmanContainerCommand(action="create", container="app", image="nginx:alpine"),
        PodmanContainerCommand(action="start", container="app"),
    ]


@pytest.mark.parametrize("exists", [True, False])
async def test_podman_container_removal_is_idempotent(exists):
    rows = [{"Id": "abc123", "Names": ["app"], "State": "running"}] if exists else []
    host = SimulatedHost(name="h", podman_containers=rows)
    ctx, commands = await materialize(host, podman.container, container="app", present=False)
    assert ctx.changed is exists
    assert ctx.reason == ("container app present, will remove" if exists else "container app already absent")
    assert commands == ([PodmanContainerCommand(action="remove", container="app")] if exists else [])


async def test_podman_container_creation_requires_an_image():
    with pytest.raises(reemote.OperationError, match="requires an image"):
        await materialize(SimulatedHost(name="h"), podman.container, container="app")


async def test_podman_container_matches_id_prefixes_and_absorbs_kwargs():
    host = SimulatedHost(name="h", podman_containers=[{"Id": "abc123def", "Names": [], "State": "running"}])
    ctx, commands = await materialize(host, podman.container, container="abc123", future_flag=True)
    assert not ctx.changed
    assert commands == []


# --- Image and build reconciliation -------------------------------------------


@pytest.mark.parametrize(
    ("reference", "present", "force", "exists", "action"),
    [
        ("nginx:alpine", True, False, True, None),
        ("nginx:alpine", True, False, False, "pull"),
        ("nginx:latest", True, False, True, "pull"),
        ("nginx", True, False, True, "pull"),
        ("registry.local:5000/app:1", True, False, True, None),
        ("nginx@sha256:abc", True, False, True, None),
        ("nginx@sha256:abc", True, False, False, "pull"),
        ("nginx:alpine", True, True, True, "pull"),
        ("nginx:alpine", False, False, True, "remove"),
        ("nginx:alpine", False, False, False, None),
    ],
)
async def test_podman_image_idempotence(reference, present, force, exists, action):
    rows = [{"Id": "img-id", "Names": [reference], "RepoTags": [reference]}] if exists else []
    ctx, commands = await materialize(
        SimulatedHost(name="h", podman_images=rows), podman.image,
        image=reference, present=present, force=force,
    )
    assert ctx.changed is (action is not None)
    assert commands == ([] if action is None else [PodmanImageCommand(action=action, image=reference)])


async def test_podman_build_is_tag_idempotent_and_force_rebuilds():
    rows = [{"Names": ["app:1", "app:2"], "RepoTags": ["app:1", "app:2"]}]
    host = SimulatedHost(name="h", podman_images=rows)
    ctx, commands = await materialize(host, podman.build, path="/srv/app", tags=("app:1", "app:2"))
    assert not ctx.changed
    assert commands == []
    ctx, commands = await materialize(host, podman.build, path="/srv/app", tags="app:1", force=True)
    assert ctx.changed
    assert commands == [PodmanBuildCommand(path="/srv/app", tags=("app:1",))]


@pytest.mark.parametrize(
    ("reference", "names", "repo_digests", "present", "action"),
    [
        ("nginx:alpine", ["docker.io/library/nginx:alpine"], [], True, None),
        ("nginx", ["docker.io/library/nginx:latest"], [], False, "remove"),
        ("localhost/app:1", ["localhost/app:1"], [], True, None),
        (
            "registry.local:5000/app:1",
            ["registry.local:5000/app:1"],
            [],
            True,
            None,
        ),
        (
            "nginx@sha256:abc",
            [],
            ["docker.io/library/nginx@sha256:abc"],
            True,
            None,
        ),
        (
            "nginx:alpine@sha256:" + "a" * 64,
            [],
            ["docker.io/library/nginx@sha256:" + "a" * 64],
            True,
            None,
        ),
        (
            "nginx:alpine@sha256:" + "b" * 64,
            [],
            ["docker.io/library/nginx@sha256:" + "a" * 64],
            True,
            "pull",
        ),
    ],
)
async def test_podman_image_matches_normalized_listing_references(
    reference, names, repo_digests, present, action
):
    rows = [
        {
            "Id": "abc123def456",
            "Names": names,
            "RepoTags": None,
            "RepoDigests": repo_digests,
        }
    ]
    ctx, commands = await materialize(
        SimulatedHost(name="h", podman_images=rows),
        podman.image,
        image=reference,
        present=present,
    )
    assert ctx.changed is (action is not None)
    assert commands == (
        [] if action is None else [PodmanImageCommand(action=action, image=reference)]
    )


async def test_podman_image_matches_id_prefixes():
    host = SimulatedHost(
        name="h", podman_images=[{"Id": "abc123def456", "Names": ["app:1"]}]
    )
    ctx, commands = await materialize(
        host, podman.image, image="abc123", present=False
    )
    assert ctx.changed
    assert commands == [PodmanImageCommand(action="remove", image="abc123")]


async def test_podman_build_matches_normalized_listing_tags():
    host = SimulatedHost(
        name="h",
        podman_images=[
            {"Names": ["docker.io/library/app:1"], "RepoTags": None}
        ],
    )
    ctx, commands = await materialize(
        host, podman.build, path="/srv/app", tags="app:1"
    )
    assert not ctx.changed
    assert commands == []


async def test_podman_build_without_tags_always_runs_and_forwards_options():
    ctx, commands = await materialize(
        SimulatedHost(name="h"), podman.build, path="/srv/app", build_args=(("A", "1"),),
        labels=(("b", "2"),), cache_from="type=local,src=/tmp", cache_to=("type=local,dest=/tmp",),
        secrets=("id=x,src=/x",), future_flag=True,
    )
    assert ctx.changed
    assert commands == [PodmanBuildCommand(
        path="/srv/app", build_args=(("A", "1"),), labels=(("b", "2"),),
        cache_from=("type=local,src=/tmp",), cache_to=("type=local,dest=/tmp",),
        secrets=("id=x,src=/x",),
    )]


async def test_podman_build_requires_a_context_path():
    with pytest.raises(reemote.OperationError, match="requires a context path"):
        await materialize(SimulatedHost(name="h"), podman.build, path="")


# --- Volume and network reconciliation ----------------------------------------


@pytest.mark.parametrize("resource", ["volume", "network"])
@pytest.mark.parametrize("present", [True, False])
async def test_podman_resource_create_and_remove_are_idempotent(resource, present):
    if resource == "volume":
        rows = [{"Name": "data"}]
        host = SimulatedHost(name="h", podman_volumes=rows)
        operation = podman.volume
        command_type = PodmanVolumeCommand
    else:
        rows = [{"name": "data"}]
        host = SimulatedHost(name="h", podman_networks=rows)
        operation = podman.network
        command_type = PodmanNetworkCommand
    ctx, commands = await materialize(host, operation, **{resource: "data"}, present=present)
    assert ctx.changed is (not present)
    assert commands == ([] if present else [command_type(action="remove", **{resource: "data"})])


async def test_podman_volume_create_forwards_driver_labels_and_options():
    ctx, commands = await materialize(
        SimulatedHost(name="h"), podman.volume, volume="data", driver="local",
        labels=("env=test",), options=("type=tmpfs",),
    )
    assert ctx.changed
    assert commands == [PodmanVolumeCommand(
        action="create", volume="data", driver="local", labels=("env=test",), options=("type=tmpfs",)
    )]


async def test_podman_network_create_forwards_supported_options():
    ctx, commands = await materialize(
        SimulatedHost(name="h"), podman.network, network="app", driver="bridge",
        gateway="10.0.0.1", ip_range="10.0.0.128/25", ipam_driver="host-local",
        subnet="10.0.0.0/24", opts=("mtu=1400",), ipam_opts=("x=y",), labels=("env=test",),
    )
    assert ctx.changed
    assert commands == [PodmanNetworkCommand(
        action="create", network="app", driver="bridge", gateway="10.0.0.1",
        ip_range="10.0.0.128/25", ipam_driver="host-local", subnet="10.0.0.0/24",
        opts=("mtu=1400",), ipam_opts=("x=y",), labels=("env=test",),
    )]


@pytest.mark.parametrize(
    "options",
    [{"scope": "local"}, {"ingress": True}, {"attachable": True}, {"aux_addresses": (("host", "10.0.0.2"),)}],
)
async def test_podman_network_rejects_unsupported_options_before_reading_facts(options):
    host = CannedShellHost("[]")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    with pytest.raises(reemote.OperationError, match="does not support"):
        _ = [command async for command in podman.network(ctx, network="app", **options)]
    assert host.shells == []


# --- Stateless operations ------------------------------------------------------


async def test_podman_prune_always_yields_and_forwards_options():
    ctx, commands = await materialize(SimulatedHost(name="h"), podman.prune, all=True, volumes=True, filter="until=24h")
    assert ctx.changed
    assert commands == [PodmanPruneCommand(all=True, volumes=True, filter="until=24h")]


@pytest.mark.parametrize("present", [True, False])
async def test_podman_compose_always_yields_and_forwards_options(present):
    ctx, commands = await materialize(
        SimulatedHost(name="h"), podman.compose, project_directory="/srv/app",
        files=("compose.yml", "compose.prod.yml"), project_name="app", present=present,
        pull="missing" if present else None, build=present, force_recreate=present,
        remove_volumes=not present,
    )
    assert ctx.changed
    assert commands == [PodmanComposeCommand(
        project_directory="/srv/app", files=("compose.yml", "compose.prod.yml"),
        project_name="app", present=present, pull="missing" if present else None,
        build=present, force_recreate=present, remove_volumes=not present,
    )]


@pytest.mark.parametrize("options", [{"project_directory": ""}, {"project_directory": "/srv/app", "pull": "sometimes"}])
async def test_podman_compose_validates_inputs(options):
    with pytest.raises(reemote.OperationError):
        await materialize(SimulatedHost(name="h"), podman.compose, **options)


@pytest.mark.parametrize("command", ["echo ready", ("echo", "ready")])
async def test_podman_container_exec_always_yields_and_forwards_options(command):
    ctx, commands = await materialize(
        SimulatedHost(name="h"), podman.container_exec, container="app", command=command,
        user="appuser", workdir="/srv", env=(("A", "1"),), detach=True, privileged=True, tty=True,
    )
    assert ctx.changed
    assert commands == [PodmanContainerExecCommand(
        container="app", command=command, user="appuser", workdir="/srv",
        env=(("A", "1"),), detach=True, privileged=True, tty=True,
    )]


@pytest.mark.parametrize("options", [{"container": "", "command": "true"}, {"container": "app", "command": ()}])
async def test_podman_container_exec_validates_inputs(options):
    with pytest.raises(reemote.OperationError):
        await materialize(SimulatedHost(name="h"), podman.container_exec, **options)


# --- SimulatedHost mutations ---------------------------------------------------


async def test_podman_container_seam_converges_lifecycle_state():
    host = SimulatedHost(name="h")
    await send_command(host, PodmanContainerCommand(action="create", container="app", image="nginx", labels=("env=test",)))
    assert host.podman_containers[0]["Labels"] == {"env": "test"}
    await send_command(host, PodmanContainerCommand(action="start", container="app"))
    assert host.podman_containers[0]["State"] == "running"
    await send_command(host, PodmanContainerCommand(action="stop", container="app"))
    assert host.podman_containers[0]["State"] == "exited"
    await send_command(host, PodmanContainerCommand(action="remove", container="app"))
    assert host.podman_containers == []


async def test_podman_image_build_and_volume_seams_update_facts():
    host = SimulatedHost(name="h")
    await send_command(host, PodmanImageCommand(action="pull", image="nginx:alpine"))
    await send_command(host, PodmanBuildCommand(path="/srv/app", tags=("app:1", "app:2")))
    await send_command(host, PodmanVolumeCommand(action="create", volume="data", labels=("env=test",)))
    assert await PodmanImages.process(host) == host.podman_images
    assert len(host.podman_images) == 3
    assert host.podman_volumes[0]["Labels"] == {"env": "test"}
    await send_command(host, PodmanImageCommand(action="remove", image="nginx:alpine"))
    await send_command(host, PodmanVolumeCommand(action="remove", volume="data"))
    assert len(host.podman_images) == 2
    assert host.podman_volumes == []


async def test_podman_network_and_prune_seams_update_facts():
    host = SimulatedHost(name="h")
    await send_command(host, PodmanNetworkCommand(action="create", network="app", labels=("env=test",)))
    assert host.podman_networks[0]["labels"] == {"env": "test"}
    await send_command(host, PodmanImageCommand(action="pull", image="unused:1"))
    host.podman_images[0]["Containers"] = 0
    host.podman_volumes.append({"Name": "unused", "MountCount": 0})
    await send_command(host, PodmanPruneCommand(all=True, volumes=True))
    assert host.podman_images == []
    assert host.podman_volumes == []
    await send_command(host, PodmanNetworkCommand(action="remove", network="app"))
    assert host.podman_networks == []


async def test_podman_prune_preserves_tagged_images_in_real_json_shape():
    tagged = json.loads(IMAGES_OUTPUT)
    dangling = {"Id": "dangling", "Names": [], "RepoTags": None, "Containers": 0}
    host = SimulatedHost(name="h", podman_images=[*tagged, dangling])
    await send_command(host, PodmanPruneCommand())
    assert host.podman_images == tagged


@pytest.mark.parametrize("dangling", [False, None])
async def test_podman_prune_preserves_digest_only_images(dangling):
    digest_only = {
        "Id": "digest-only",
        "Names": None,
        "RepoTags": None,
        "RepoDigests": ["docker.io/library/nginx@sha256:" + "a" * 64],
        "Dangling": dangling,
        "Containers": 0,
    }
    dangling_image = {
        "Id": "dangling",
        "Names": None,
        "RepoTags": None,
        "RepoDigests": [],
        "Dangling": True,
        "Containers": 0,
    }
    host = SimulatedHost(
        name="h", podman_images=[digest_only, dangling_image]
    )
    await send_command(host, PodmanPruneCommand())
    assert host.podman_images == [digest_only]


async def test_podman_simulated_digest_pull_survives_default_prune():
    host = SimulatedHost(name="h")
    await send_command(
        host,
        PodmanImageCommand(
            action="pull", image="nginx@sha256:" + "a" * 64
        ),
    )
    await send_command(host, PodmanPruneCommand())
    assert len(host.podman_images) == 1


async def test_podman_simulated_rootful_and_rootless_stores_are_independent():
    rootless = [{"Id": "rootless-id", "Names": ["app"], "State": "running"}]
    host = SimulatedHost(name="h", podman_containers=rootless)
    ctx = OpContext(
        host=host, facts=FactCache(host, phase="prepare"), sudo=True
    )
    commands = [
        command
        async for command in podman.container(
            ctx, container="app", image="nginx:alpine"
        )
    ]
    assert ctx.changed
    for command in commands:
        await send_command(host, command, sudo=True)
    assert host.podman_containers == rootless
    assert host.elevated_podman_containers[0]["State"] == "running"

    ctx = OpContext(
        host=host, facts=FactCache(host, phase="prepare"), sudo=True
    )
    assert [command async for command in podman.container(ctx, container="app")] == []
    assert not ctx.changed


async def test_podman_simulated_image_pull_stores_a_normalized_reference():
    host = SimulatedHost(name="h")
    await send_command(host, PodmanImageCommand(action="pull", image="nginx:alpine"))
    assert host.podman_images[0]["Names"] == ["docker.io/library/nginx:alpine"]
    ctx, commands = await materialize(host, podman.image, image="nginx:alpine")
    assert not ctx.changed
    assert commands == []


async def test_podman_simulated_tagged_digest_pull_is_idempotent():
    digest = "sha256:" + "a" * 64
    reference = f"nginx:alpine@{digest}"
    host = SimulatedHost(name="h")
    await send_command(host, PodmanImageCommand(action="pull", image=reference))
    assert host.podman_images[0]["RepoDigests"] == [
        f"docker.io/library/nginx@{digest}"
    ]
    ctx, commands = await materialize(host, podman.image, image=reference)
    assert not ctx.changed
    assert commands == []


# --- End to end ---------------------------------------------------------------


async def test_podman_container_end_to_end_dry_run_plan_apply_and_noop():
    def deploy(host):
        yield op(podman.container, name="Deploy app", container="app", image="nginx:alpine", sudo=True)

    inventory = [{"host": "h", "family": "Ubuntu", "connection": {}}]
    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(inventory, deploy, host_factory=lambda entry: host, dry=True)
    assert report is None
    assert host.podman_containers == []
    assert host.elevated_podman_containers == []
    (planned,) = plans["h"]
    assert planned.changed
    assert format_plan(plans).count("Deploy app") == 1

    runtimes, plans = await run_prepare([host], deploy)
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        PodmanContainerCommand(action="create", container="app", image="nginx:alpine"),
        PodmanContainerCommand(action="start", container="app"),
    )
    log = format_log(report, show_commands=True)
    assert "$ sudo podman container create --name app nginx:alpine" in log
    assert "$ sudo podman container start app" in log
    assert host.elevated_podman_containers[0]["State"] == "running"
    _runtimes, plans2 = await run_prepare([host], deploy)
    assert not plans2["h"][0].changed


async def test_podman_repeated_operation_is_noop_during_apply_not_prepare():
    def deploy(host):
        for _ in range(2):
            yield op(podman.volume, name="Ensure data", volume="data", sudo=True)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], deploy)
    assert [plan.changed for plan in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    assert [entry.changed for entry in report.log] == [True, False]
    assert len(host.elevated_podman_volumes) == 1


async def test_podman_stateless_operations_execute_in_lockstep_order():
    def deploy(host):
        yield op(podman.prune, name="Prune", all=True)
        yield op(podman.container_exec, name="Exec", container="app", command=("true",))

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], deploy)
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert log.index("$ podman system prune") < log.index("$ podman exec app true")


def test_podman_operation_descriptors_are_hashable_and_exported():
    descriptors = (
        PodmanBuildCommand(path="/srv/app"), PodmanComposeCommand(project_directory="/srv/app"),
        PodmanContainerCommand(action="start", container="app"),
        PodmanContainerExecCommand(container="app", command=("true",)),
        PodmanImageCommand(action="pull", image="nginx"), PodmanNetworkCommand(action="remove", network="app"),
        PodmanPruneCommand(), PodmanVolumeCommand(action="remove", volume="data"),
    )
    for descriptor in descriptors:
        name = type(descriptor).__name__
        assert hash(descriptor)
        assert getattr(reemote, name) is type(descriptor)
        assert getattr(podman, name) is type(descriptor)
        assert name in reemote.__all__
        assert name in podman.__all__
        assert name in podman.podman.__all__


def test_podman_operations_are_namespace_only():
    for name in ("container", "image", "build", "volume", "network", "prune", "compose", "container_exec"):
        assert getattr(podman, name) is getattr(podman.podman, name)
        assert getattr(reemote, name, None) is not getattr(podman, name)
