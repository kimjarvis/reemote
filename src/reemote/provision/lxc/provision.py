# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision classic LXC on supported Linux families.

This wave provisions classic LXC and its demo container, and reverses them on
request. It reads its per-host ``present`` flag from the resolved
:class:`LxcProvisionVars` role variables, then yields the family's package
requests, the ``lxc-net`` bridge service and bridge bring-up step, and the
shared ``web-01`` fixture container. ``run_waves`` applies each request before
pulling the next, so the packages land before the service request plans its
facts, the bridge is up before the container starts into it, and the
provisioning steps run in the same family group.

Enterprise Linux kernels may lack the ``iptable_nat`` and ``xt_MASQUERADE``
modules the bridge script needs. One read-only ``modprobe`` probe therefore
runs per RedHat host before anything is installed, and a host whose kernel
answers no returns before its first package request without being treated as
an error. The bridge probe on every host reruns the unit's own ``ExecStart``
only where ``lxcbr0`` is still missing.

Deprovisioning reverses the same steps in dependency order: with the tools
present, the fixture's snapshots are removed and the container destroyed (both
fact-gated so a host without the tools or the fixture sends nothing), then the
bridge is stopped and disabled, and finally the family's packages are removed
-- the Ubuntu pair purged, and on RedHat the install set together with the
EPEL release that made it resolvable.

Target families are ``Ubuntu`` and ``RedHat``. Alpine is deliberately absent:
its demo kernel has no ``bridge`` module, so ``lxcbr0`` cannot be created. A
host outside the supported families returns before its first yield and is
never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell
from reemote.core import op
from reemote.hosts import CommandError, Host
from reemote.modules import apt, dnf, lxc, systemd
from reemote.modules.lxc import LxcContainers, LxcSnapshots
from reemote.modules.server import Which
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act, fact
from reemote.utilities import epel_repo_configured

#: Families classic LXC reaches: both package liblxc and can build its bridge.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

#: Ubuntu's tools plus the legacy template package. ``lxc-download`` arrives
#: with ``liblxc-common``, which the ``lxc`` deb depends on.
UBUNTU_PACKAGES = ("lxc", "lxc-templates")

#: The EPEL release package, installed on Enterprise Linux first because
#: neither the EL base repositories nor AppStream carry liblxc at all.
EPEL_PACKAGES = ("epel-release",)

#: The tools, the templates and the bridge's DHCP server, from EPEL.
REDHAT_PACKAGES = ("lxc", "lxc-templates", "dnsmasq")

#: The unit both families ship; starting it creates ``lxcbr0`` and runs
#: dnsmasq on it.
BRIDGE_UNIT = "lxc-net"

#: The bridge the default container config names, and the two shell commands
#: that check for it and create it.
BRIDGE_NAME = "lxcbr0"
BRIDGE_PROBE_COMMAND = f"ip link show {BRIDGE_NAME}"
BRIDGE_SETUP_COMMAND = "/usr/libexec/lxc/lxc-net start"

#: The one question the EL10 kernel gap makes worth asking before anything is
#: installed: a bare ``modprobe`` per module, chained so the exit status *is*
#: the verdict.
LXC_NET_PROBE = "modprobe iptable_nat && modprobe xt_MASQUERADE"

#: The per-family capability probes, run before that family's install.
CAPABILITY_PROBES: dict[str, str] = {"RedHat": LXC_NET_PROBE}

#: Stand-in reason for a blocked host that printed none.
BLOCKED_REASON = (
    "the running kernel cannot load iptable_nat/xt_MASQUERADE, which lxc-net "
    f"needs to bring up the {BRIDGE_NAME} bridge containers attach to"
)

#: The demo container the examples share.
FIXTURE_CONTAINER = "web-01"
FIXTURE_TEMPLATE = "download"
FIXTURE_TEMPLATE_ARGS = ("-d", "debian", "-r", "bookworm", "-a", "amd64")


class LxcProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["lxc.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether classic LXC should be installed with its bridge and the fixture
    #: container (``True``) or removed (``False``).
    present: bool = True


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[LxcProvisionVars]) -> Deploy:
    """Install or remove classic LXC on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`LxcProvisionVars` per
            host (``resolve_vars(LxcProvisionVars, "lxc.provision",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        family = host.family
        if family not in SUPPORTED_FAMILIES:
            return

        hv = v.for_host(host)
        if hv.present:
            if family == "RedHat":
                # A kernel that cannot load the bridge modules takes the
                # packages happily and then fails to start the unit, so it is
                # asked before anything is installed. A non-zero exit is the
                # skip verdict, not an error.
                probe = yield act(
                    Shell,
                    command=CAPABILITY_PROBES[family],
                    name="Probe kernel LXC bridge support",
                    sudo=True,
                )
                if probe["exit_status"] != 0:
                    return
                repos = yield fact(
                    dnf.DnfRepositories,
                    name="Read configured DNF repositories",
                )
                if not epel_repo_configured(repos):
                    yield op(
                        dnf.packages,
                        name="Install EPEL repository",
                        packages=EPEL_PACKAGES,
                        sudo=True,
                    )
                yield op(
                    dnf.packages,
                    name="Install classic LXC",
                    packages=REDHAT_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    apt.packages,
                    name="Install classic LXC",
                    packages=UBUNTU_PACKAGES,
                    sudo=True,
                )

            yield op(
                systemd.service,
                name="Start the LXC bridge",
                service=BRIDGE_UNIT,
                running=True,
                enabled=True,
                sudo=True,
            )
            probe = yield act(
                Shell,
                command=BRIDGE_PROBE_COMMAND,
                name="Probe the LXC bridge",
                sudo=True,
            )
            if probe["exit_status"] != 0:
                result = yield act(
                    Shell,
                    command=BRIDGE_SETUP_COMMAND,
                    name="Start the LXC bridge script",
                    sudo=True,
                )
                _check(host, BRIDGE_SETUP_COMMAND, result)
            yield op(
                lxc.container,
                name=f"Ensure {FIXTURE_CONTAINER}",
                container_name=FIXTURE_CONTAINER,
                template=FIXTURE_TEMPLATE,
                template_args=FIXTURE_TEMPLATE_ARGS,
                running=True,
                sudo=True,
            )
            return

        # Deprovision: clear the fixture's snapshots before destroying the
        # container, stop the bridge unit, then remove the family's packages.
        found = yield fact(
            Which,
            "lxc-ls",
            name="Check whether the LXC tools are installed",
        )
        if found:
            containers = yield fact(
                LxcContainers,
                name="List LXC containers",
                sudo=True,
            )
            if FIXTURE_CONTAINER in containers:
                snapshots = yield fact(
                    LxcSnapshots,
                    FIXTURE_CONTAINER,
                    name=f"List the snapshots of {FIXTURE_CONTAINER}",
                    sudo=True,
                )
                for snapshot_name in snapshots:
                    yield op(
                        lxc.snapshot,
                        name=(
                            f"Remove the {snapshot_name} snapshot of "
                            f"{FIXTURE_CONTAINER}"
                        ),
                        container_name=FIXTURE_CONTAINER,
                        snapshot_name=snapshot_name,
                        present=False,
                        sudo=True,
                    )
            yield op(
                lxc.container,
                name=f"Destroy {FIXTURE_CONTAINER}",
                container_name=FIXTURE_CONTAINER,
                present=False,
                sudo=True,
            )
        yield op(
            systemd.service,
            name="Stop the LXC bridge",
            service=BRIDGE_UNIT,
            running=False,
            enabled=False,
            sudo=True,
        )
        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove classic LXC",
                packages=UBUNTU_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        else:
            yield op(
                dnf.packages,
                name="Remove classic LXC and EPEL",
                packages=REDHAT_PACKAGES + EPEL_PACKAGES,
                present=False,
                sudo=True,
            )

    return deploy


__all__ = ["LxcProvisionVars", "provision"]
