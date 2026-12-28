# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision fail2ban on supported Linux families.

This is the wave form of ``examples/modules/fail2ban/provision_fail2ban.py``.
The wave reads its per-host ``present`` flag from the resolved
:class:`Fail2banProvisionVars` role variables and yields each family's
package requests, the suite's own ``jail.d`` fragment through
``files.install``, and the service bring-up (systemd on Ubuntu and RedHat,
OpenRC on Alpine). ``run_waves`` applies each request before pulling the
next, so the package lands before the service request plans its facts.

The jail write is followed by a ``checkpoint`` barrier so the next wave can
read the report through :func:`~reemote.handlers.changed_hosts` and yield
``fail2ban.reload_config`` only on the hosts whose fragment actually changed.
``fail2ban.reload_config`` is stateless and always reports changed, so the
caller owns that gate; a converged host yields no reload at all.

Deprovisioning reverses the same steps in dependency order: stop and disable
the service, remove the jail fragment, then remove the packages. The shared
``epel-release`` repository package on RedHat is deliberately left in place.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``. A host outside
those families returns before its first yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.core import op
from reemote.handlers import changed_hosts
from reemote.hosts import Host
from reemote.modules import apk, apt, dnf, fail2ban, files, openrc, systemd
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, checkpoint, fact
from reemote.utilities import epel_repo_configured

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: The escalation tool per OS family: Ubuntu and RedHat ship passwordless
#: sudo, while a stock Alpine image ships only passwordless doas and no sudo.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

#: Ubuntu's deb: fail2ban alone, because Debian's package already carries the
#: action and jail defaults the examples rely on.
FAIL2BAN_PACKAGES = ("fail2ban",)

#: Alpine's apk: fail2ban in the main repository; its dependencies pull
#: ``fail2ban-openrc`` (the init script openrc.service manages) and iptables.
ALPINE_PACKAGES = ("fail2ban",)

#: Enterprise Linux's set: the engine plus the subpackage that redirects its
#: ban actions from the absent ``iptables`` binary to the running firewalld.
#: Both arrive from EPEL, which the deploy enables first.
EL_PACKAGES = ("fail2ban", "fail2ban-firewalld")

#: The complete Enterprise Linux removal set: installing the ``fail2ban``
#: metapackage pulls ``fail2ban-server``, ``fail2ban-sendmail`` and
#: ``fail2ban-selinux`` as dependents. ``dnf.packages(present=False)`` filters
#: the tuple against installed packages, so absent names are skipped.
EL_REMOVE_PACKAGES = (
    "fail2ban",
    "fail2ban-firewalld",
    "fail2ban-server",
    "fail2ban-sendmail",
    "fail2ban-selinux",
)

#: The EPEL repository-release package, enabled on Enterprise Linux before the
#: fail2ban transaction so both packages resolve on a bare EL host.
EPEL_PACKAGES = ("epel-release",)

#: The jail fragment the suite owns. ``.conf`` under ``jail.d`` is merged over
#: ``jail.conf`` by fail2ban itself; Alpine also pins the polling backend over
#: its newer ``paths-debian.conf``, which selects systemd where Alpine has none.
JAIL_PATH = "/etc/fail2ban/jail.d/reemote-demo.conf"
JAIL_CONTENT = "[sshd]\nenabled = true\n"
ALPINE_JAIL_CONTENT = "[sshd]\nenabled = true\nbackend = polling\n"

#: The notifying request name, so the reload wave can select exactly the hosts
#: whose jail file changed. ``changed_hosts`` matches on the request name.
CONFIG_NAMES = ("Enable the sshd jail",)

#: The unit both init systems' packages install under this name.
SERVICE_NAME = "fail2ban"


class Fail2banProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["fail2ban.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether fail2ban should be installed and running (``True``) or removed
    #: (``False``).
    present: bool = True


def jail_content(family: str) -> str:
    """The drop-in content for one family: Alpine pins polling, the rest default."""
    return ALPINE_JAIL_CONTENT if family == "Alpine" else JAIL_CONTENT


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def provision(v: VarsSet[Fail2banProvisionVars]) -> Deploy:
    """Install or remove fail2ban on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`Fail2banProvisionVars` per
            host (``resolve_vars(Fail2banProvisionVars, "fail2ban.provision",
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
            if family == "Ubuntu":
                yield op(
                    apt.packages,
                    name="Install fail2ban",
                    packages=FAIL2BAN_PACKAGES,
                    sudo=True,
                )
            elif family == "RedHat":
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
                    name="Install fail2ban",
                    packages=EL_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install fail2ban",
                    packages=ALPINE_PACKAGES,
                    doas=True,
                )

            yield op(
                files.install,
                name="Enable the sshd jail",
                content=jail_content(family),
                dest=JAIL_PATH,
                user="root",
                group="root",
                mode="0644",
                **privilege_kwargs(family),
            )

            if family == "Alpine":
                yield op(
                    openrc.service,
                    name="Start and enable fail2ban",
                    service=SERVICE_NAME,
                    running=True,
                    enabled=True,
                    doas=True,
                )
            else:
                yield op(
                    systemd.service,
                    name="Start and enable fail2ban",
                    service=SERVICE_NAME,
                    running=True,
                    enabled=True,
                    sudo=True,
                )

            wave_report = yield checkpoint("fail2ban configured")
            if host.name in changed_hosts(wave_report, CONFIG_NAMES):
                yield op(
                    fail2ban.reload_config,
                    name="Reload the jail policy",
                    **privilege_kwargs(family),
                )
            return

        if family == "Alpine":
            yield op(
                openrc.service,
                name="Stop and disable fail2ban",
                service=SERVICE_NAME,
                running=False,
                enabled=False,
                doas=True,
            )
        else:
            yield op(
                systemd.service,
                name="Stop and disable fail2ban",
                service=SERVICE_NAME,
                running=False,
                enabled=False,
                sudo=True,
            )

        yield op(
            files.file,
            name="Remove the sshd jail fragment",
            path=JAIL_PATH,
            present=False,
            **privilege_kwargs(family),
        )

        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove fail2ban",
                packages=FAIL2BAN_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        elif family == "RedHat":
            yield op(
                dnf.packages,
                name="Remove fail2ban packages",
                packages=EL_REMOVE_PACKAGES,
                present=False,
                extra_uninstall_args="--setopt=clean_requirements_on_remove=False",
                sudo=True,
            )
        else:
            yield op(
                apk.packages,
                name="Remove fail2ban",
                packages=ALPINE_PACKAGES,
                present=False,
                doas=True,
            )

    return deploy


__all__ = ["Fail2banProvisionVars", "provision"]
