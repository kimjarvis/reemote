# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Non-fixture Podman coverage: raw parse ordering, SimulatedHost seams and
mutations, gather_fact fan-out, exported descriptors, tuple-argv container_exec,
unknown-kwarg absorption, and end-to-end planning/apply convergence.

Fixture-covered fact parsing, shell quoting, reconciliation and validation live
in tests/fixtures/modules/podman/.
"""

import json
from types import SimpleNamespace

import pytest

import reemote
from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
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


async def test_podman_container_exec_descriptor_supports_argv():
    ctx, commands = await materialize(
        SimulatedHost(name="h"),
        podman.container_exec,
        container="app",
        command=("echo", "hello world"),
        user="appuser",
        workdir="/srv",
        env=(("STAGE", "prod"),),
        detach=True,
        privileged=True,
        tty=True,
    )
    assert ctx.changed
    assert ctx.reason == "execute command in container app"
    assert commands == [
        PodmanContainerExecCommand(
            container="app",
            command=("echo", "hello world"),
            user="appuser",
            workdir="/srv",
            env=(("STAGE", "prod"),),
            detach=True,
            privileged=True,
            tty=True,
        )
    ]
    assert commands[0].shell() == (
        "podman exec --detach --privileged --tty --user appuser --workdir /srv "
        "--env STAGE=prod app echo 'hello world'"
    )


# --- Container reconciliation --------------------------------------------------


async def test_podman_container_absorbs_unknown_kwargs():
    host = SimulatedHost(
        name="h",
        podman_containers=[{"Id": "abc123def", "Names": ["app"], "State": "running"}],
    )
    ctx, commands = await materialize(
        host, podman.container, container="app", future_flag=True
    )
    assert not ctx.changed
    assert commands == []


# --- Image and build reconciliation -------------------------------------------


async def test_podman_build_absorbs_unknown_kwargs():
    ctx, commands = await materialize(
        SimulatedHost(name="h"), podman.build, path="/srv/app", future_flag=True
    )
    assert ctx.changed
    assert commands == [PodmanBuildCommand(path="/srv/app")]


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
