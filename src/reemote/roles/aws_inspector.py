# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The AWS Inspector role (migrated from ``geerlingguy.aws-inspector``).
#
# Installs the AWS Inspector agent (``awsagent``) on Ubuntu and RHEL hosts:
# download the vendor installer, optionally write the ``/etc/init.d/awsagent.env``
# proxy fragment (the role's only notifying task, and its one handler), run the
# installer behind its ``creates:`` gate, and manage the unit's running and
# enabled state. :func:`aws_inspector` is the whole task list, and
# :class:`AwsInspectorVars` is ``defaults/main.yml``, bound from the inventory
# entry's ``aws_inspector`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families -- the families
# the upstream role really supports. Its ``meta/main.yml`` declares only
# Debian/Ubuntu, but the README opens "RedHat/CentOS or Debian/Ubuntu" and the
# CI matrix tests ``centos7`` beside ``ubuntu1804``; the installer is one
# self-detecting vendor script with no per-family branch to freeze. Alpine is
# out: upstream has no path for it (D1).
#
# The stream carries four waves on a fresh host, three once converged -- one per
# barrier, then the requests (design doc section 5.7):
#
# 0. :func:`install` -- the installer ``files.download_url``, plus the proxy
#    ``files.install`` when ``proxy_enabled`` -- closed by
#    ``checkpoint("configure done")``, the ``notify`` read.
# 1. ``fact(FileExists, path=/etc/init.d/awsagent)`` -- the ``creates:`` gate.
# 2. ``act(Shell, "bash <installer>")`` -- only while the gate is open; the
#    exit status is data and the body raises on a failure.
# 3. :func:`service_task` then :func:`handler` -- the unit's state, and
#    ``Restart awsagent (handler)`` on the notified hosts only; a host that
#    notified nobody (the default path, a converged proxy fragment) contributes
#    no handler request, and a wave with no records is not appended.
#
# Under ``role_test_mode`` tasks 3 and 4 are skipped entirely -- waves 1 and 2
# never open, and the run collapses to the download, the checkpoint and (if the
# proxy fragment changed) the handler.
#
# Deviations from the Ansible role, all deliberate:
#
# * D1: the family parity set is ``("Ubuntu", "RedHat")`` and the guard is the
#   body's opening ``if``, not a ``when=`` on every request: a host outside it
#   returns before its first ``yield`` and emits no requests, no barriers and no
#   log lines at all. Debian hosts map onto the ``"Ubuntu"`` selector (the
#   inventory family field has three values); an Ansible host that reports
#   ``Debian`` is declared ``Ubuntu`` here.
# * D2: ``get_url`` downloads **control-side** (``files.download_url`` fetches with
#   the controller's ``urllib`` and spools the body to the host); Ansible fetches
#   on the target. The control machine needs egress to
#   ``inspector-agent.amazonaws.com``; the host downloads nothing. The install
#   is pinned to mode ``0644`` (``get_url`` leaves the umask default) because
#   every shipped run of this role executes it via ``bash`` as root anyway.
#   The "latest" URL has no checksum to pin, so a rerun re-fetches it to
#   compare content -- a converged host installs nothing.
# * D3: ``template: awsagent.env.j2`` is an f-string render -- three ``export``
#   lines, byte-identical to the upstream template -- landing via
#   ``files.install(content=…)``; the role needs no ``reemote[templates]``
#   extra (the ``php``/``mailhog`` case).
# * D4: ``command:`` + ``creates:`` becomes a ``fact(FileExists)`` barrier
#   gating an ``act(Shell)`` barrier: reemote has no command *operation*. A
#   barrier never raises -- the ``Result`` is data -- so the body checks
#   ``exit_status`` itself and raises ``ValueError``, the fail-the-play behavior
#   of the Ansible task.
# * D5: the two ``when: not aws_inspector_role_test_mode`` gates and the
#   ``when: aws_inspector_proxy_enabled`` gate are plain ``if`` statements in
#   the body: a skipped task emits nothing at all, where an Ansible run prints
#   ``skipping: [host]``.
# * D6: the upstream service task hardcodes ``enabled: true`` and ignores its
#   own ``awsagent_enabled`` default. The role honors :attr:`AwsInspectorVars.enabled`
#   -- default ``True``, so the default path is unchanged, and an operator who
#   sets it to ``false`` now gets what the variable always promised.
# * D7: the handler is the in-stream checkpoint pattern:
#   ``changed_hosts(yield checkpoint("configure done"), NOTIFYING)`` then
#   ``service_handler(notified, (SERVICE,), action="restarted")``. Only the
#   proxy task notifies, so the default path runs no handler wave; ``restarted``
#   on a stopped unit starts it, faithful to Ansible's ``service`` module.
# * D8: the role's value gates become pydantic validation: ``state`` is a
#   ``Literal``, the URLs and paths are non-empty/absolute-checked, and a bad
#   value raises ``ValidationError`` (a ``ValueError``) in ``resolve_vars``
#   before any host is contacted.
# """

from collections.abc import Generator
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ..actions import Shell
from ..core import op
from ..handlers import changed_hosts, service_handler
from ..hosts import Host
from ..modules import files, systemd
from ..modules.files import FileExists
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, act, checkpoint, fact

# --- role constants (defaults/main.yml, both target families) -----------------

#: ``aws_inspector_url`` -- the vendor's rolling "latest" installer URL. It has
#: no checksum to pin (D2), so :func:`~reemote.modules.files.download_url` fetches
#: it control-side and compares content on every pass.
AGENT_URL = "https://inspector-agent.amazonaws.com/linux/latest/install"

#: ``aws_inspector_installer_dest`` -- where the installer lands before the
#: gated ``bash`` run.
INSTALLER_DEST = "/tmp/aws_inspector_agent_installer"

#: The unit the service task and the ``restart awsagent`` handler manage.
SERVICE = "awsagent"

#: The init script the installer leaves behind -- upstream's ``creates:`` gate,
#: and the marker the installer really installed the agent.
INIT_SCRIPT = "/etc/init.d/awsagent"

#: The proxy fragment the ``awsagent.env.j2`` template writes.
ENV_PATH = "/etc/init.d/awsagent.env"

#: The families the role runs on (D1); anything else returns before its first
#: ``yield`` and emits no requests, no barriers and no log lines.
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: The request names that queue the handler -- exactly the upstream task name,
#: the only task carrying ``notify: restart awsagent``.
NOTIFYING = frozenset({"Configure proxy if necessary"})


class AwsInspectorVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``aws_inspector`` role mapping, so
    ``aws_inspector_proxy_enabled`` there sets :attr:`proxy_enabled`.

    The model is frozen, so it stays hashable through the deploy body
    (:class:`~reemote.rolevars.VarsSet` is closed over by the factory).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    url: str = AGENT_URL
    installer_dest: str = INSTALLER_DEST
    state: Literal["started", "stopped", "restarted", "reloaded"] = "started"
    enabled: bool = True
    role_test_mode: bool = False
    proxy_enabled: bool = False
    https_proxy: str = "127.0.0.1:8080"
    http_proxy: str = "127.0.0.1:8080"
    no_proxy: str = "169.254.169.254"

    @field_validator("url")
    @classmethod
    def _url_supported(cls, value: str) -> str:
        """Fail before any host read: ``files.download_url`` takes http(s) only."""
        if not value.startswith(("http://", "https://")):
            raise ValueError(f"url must be an http(s) URL, got {value!r}")
        return value

    @field_validator("installer_dest")
    @classmethod
    def _must_be_absolute(cls, value: str) -> str:
        """Reject a relative installer path: it would run from $PWD elsewhere."""
        if not value.startswith("/"):
            raise ValueError(
                f"installer_dest must be an absolute path, got {value!r}"
            )
        return value

    @field_validator("https_proxy", "http_proxy", "no_proxy")
    @classmethod
    def _proxy_non_empty(cls, value: str) -> str:
        """An empty proxy line would render an invalid ``export`` statement."""
        if not value:
            raise ValueError("must be a non-empty string")
        return value


def render_agent_env(hv: AwsInspectorVars) -> str:
    """Render ``templates/awsagent.env.j2`` -- three ``export`` lines.

    Pure, control-side f-string: the template is plain substitution, so the
    render needs no Jinja2 (D3) and is byte-identical to an Ansible render of
    the upstream file (three lines, one trailing newline).
    """
    return (
        f"export https_proxy={hv.https_proxy}\n"
        f"export http_proxy={hv.http_proxy}\n"
        f"export no_proxy={hv.no_proxy}\n"
    )


def install(hv: AwsInspectorVars) -> Deploy:
    """``tasks/main.yml`` 1-2: the installer download and the proxy fragment.

    The download is unconditional (upstream ``get_url`` has no gate) and
    content-idempotent: a converged host re-fetches control-side and installs
    nothing. The ``files.install`` carries the template task's
    ``owner: root group: root mode: '0644'``, and its request name is the
    :data:`NOTIFYING` entry -- the role's only ``notify``.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.download_url,
            name="Download AWS Inspector agent installer.",
            url=hv.url,
            dest=hv.installer_dest,
            mode="0644",
            sudo=True,
        )
        if hv.proxy_enabled:
            yield op(
                files.install,
                name="Configure proxy if necessary",
                content=render_agent_env(hv),
                dest=ENV_PATH,
                mode="0644",
                user="root",
                group="root",
                sudo=True,
            )

    return deploy


def service_task(hv: AwsInspectorVars) -> Deploy:
    """``tasks/main.yml`` 4: the ``awsagent`` running/enabled state.

    ``state={{ awsagent_state }}`` and ``enabled: true`` map onto the
    operation's keywords exactly as ``apache`` does; :attr:`AwsInspectorVars.enabled`
    replaces the upstream task's hardcoded ``enabled: true`` (D6).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            systemd.service,
            name="Ensure awsagent service is running.",
            service=SERVICE,
            running=hv.state != "stopped",
            restarted=hv.state == "restarted",
            reloaded=hv.state == "reloaded",
            enabled=hv.enabled,
            sudo=True,
        )

    return deploy


def handler(notified: frozenset[str]) -> Deploy:
    """``handlers/main.yml``: ``restart awsagent``.

    An empty ``notified`` set yields no request, which is the converged no-op
    Ansible's handler gives for free -- and, on the default path (proxy
    disabled), the every-pass no-op too. ``restarted`` on a stopped unit
    starts it (D7).
    """
    return service_handler(notified, (SERVICE,), action="restarted")


# --- the role ----------------------------------------------------------------


def aws_inspector(v: VarsSet[AwsInspectorVars]) -> Deploy:
    """Install and configure the AWS Inspector agent on Ubuntu and RedHat hosts.

    Args:
        v: The role's resolved variables, one :class:`AwsInspectorVars` per host
            (``resolve_vars(AwsInspectorVars, "aws_inspector", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. Publishes nothing, so the
        generator returns ``None``; a composing role sequences it with
        ``yield from scoped("aws_inspector", aws_inspector(v))(host)``.

    Raises:
        ValueError: The installer exited non-zero. It is raised inside the body,
            after the ``creates:`` gate found no init script and before the
            service wave is built, so a failed install never leaves a
            half-configured run that reports the unit healthy.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.family not in TARGET_FAMILIES:
            return
        hv = v.for_host(host)

        # Wave 0: the download and (opt-in) the proxy fragment, then read the
        # notification the wave just closed. The checkpoint must immediately
        # follow the notifying stage; one placed after the service wave would
        # read the service's entries instead and notify nobody (D7).
        yield from install(hv)(host)
        wave_report = yield checkpoint("configure done")
        notified = changed_hosts(wave_report, NOTIFYING)

        if not hv.role_test_mode:
            # Wave 1: the ``creates:`` register. An installed host never runs
            # the installer again, so the act below never joins its wave.
            installed = bool((yield fact(FileExists, path=INIT_SCRIPT)))
            if not installed:
                # Wave 2: the installer itself -- an act barrier whose Result
                # is data; the body fail-checks it (D4).
                result = yield act(
                    Shell,
                    command=f"bash {hv.installer_dest}",
                    name="Ensure AWS Inspector agent is installed.",
                    sudo=True,
                )
                if result["exit_status"] != 0:
                    raise ValueError(
                        f"{host.name}: the AWS Inspector installer failed "
                        f"(exit {result['exit_status']}): "
                        f"{result['stderr'].strip()}"
                    )
            # Wave 3: the unit state, handler included when it fired -- no
            # barrier between them, so both share the wave (Ansible runs
            # handlers after every task, and this is the last one).
            yield from service_task(hv)(host)

        yield from handler(notified)(host)

    return deploy


__all__ = [
    "AwsInspectorVars",
    "aws_inspector",
]
