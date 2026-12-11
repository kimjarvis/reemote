# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The netplan role (migrated from ``mrlesmithjr/ansible-netplan``).
#
# Writes ``/etc/netplan/ansible-config.yaml`` from a typed configuration mapping,
# installs netplan first when asked, and applies the result through the role's
# ``netplan generate`` → ``netplan apply`` handler chain -- optionally wrapped in
# the upstream role's connectivity-recovery block that backs up the cloud-init
# netplan file, rolls back to it when an apply fails, and cleans it up when one
# succeeds. :func:`netplan` is the whole task list, and :class:`NetplanVars` is
# ``defaults/main.yml``, bound from the inventory entry's ``netplan`` role
# mapping by :func:`~reemote.rolevars.resolve_vars`.
#
# The role is named for the module it drives, and ``reemote.netplan`` is already
# the operation-module namespace (``postgresql`` and ``git`` are the earlier
# cases of the same collision), so this role is reached only as
# ``reemote.roles.netplan`` and aliases the module inside as ``netplan_mod``.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families. Ubuntu gets
# the role's own ``netplan.io`` apt install; RedHat gets the ``netplan`` RPM
# through its EPEL carrier -- the ``epel-release`` transaction first, then the
# install with ``update=True`` -- exactly as ``provision_netplan`` does.
#
# The stream (design doc section 5.7). With the default recovery path a host
# runs:
#
# 0. :func:`install` -- the package requests (skipped when ``check_install``
#    is false), closed by the recovery backup's ``fact(FileExists)`` barrier.
# 1. the backup copy (only when ``/etc/netplan/50-cloud-init.yaml`` exists),
#    the config write, and the tunnel ``sysctl`` request -- closed by
#    ``checkpoint("configure done")``.
# 2. on a notifying host only: the ``netplan generate`` and ``netplan apply``
#    command barriers (the handler chain), or the rollback deploy followed by
#    the role's ``ValueError``.
# 3. on a host that survived: the 60-second connectivity wait, then the
#    backup cleanup -- one more wave each.
#
# Without recovery the shape collapses to the plain handler idiom: install and
# the content-idempotent ``netplan.config`` write share a wave (its inline
# ``netplan generate`` runs inside the request, after the packages applied), the
# checkpoint closes it, and the gated ``netplan.apply`` request opens the next.
# The wave count is host-dependent in both modes: an empty configuration, a
# missing cloud-init file or an unchanged config each drop their wave.
#
# Deviations from the Ansible role, all deliberate:
#
# * **D1** the family guard and the ``netplan_enabled`` switch are the body's
#   opening ``if``: an off-target or disabled host returns before its first
#   ``yield`` and emits no requests, no barriers and no log lines.
# * **D2** ``block``/``rescue`` has no reemote analogue, and a *request* whose
#   command fails raises ``CommandError`` out of ``run_waves`` -- the body
#   cannot catch it. Recovery mode therefore writes the config with
#   ``validate=False`` and runs the generate/apply handler chain as ``act``
#   barriers, whose non-zero exit is data the body can branch on; the rollback
#   is the branch. In no-recovery mode there is nothing to catch, so generate
#   stays inline in ``netplan.config(validate=True)`` and apply is a gated
#   ``netplan.apply`` request.
# * **D3** the ``failed_when: false`` tasks become ordinary requests behind the
#   ``fact(FileExists)`` gate (the backup runs only when cloud-init exists). A
#   hard request failure the upstream block also rescued -- say the config
#   write itself erroring -- still aborts the run here, before the handler
#   wave: only the *command* failures (generate/apply exits) roll back.
# * **D4** ``wait_for_connection: ignore_errors`` has no analogue: the rollback
#   wait is an ``act(WaitForConnection)`` barrier whose expiry raises
#   ``ConnectionTimeoutError`` naming the host -- the "console access
#   required" outcome, as the driver's error rather than the role's fail
#   message. A completed wait returns and the body raises the "rollback
#   successful" ``ValueError``, the upstream ``fail`` task's text.
# * **D5** the ``assert`` task is pydantic validation on
#   :attr:`NetplanVars.configuration` (with the same message), so a bad mapping
#   fails at ``resolve_vars`` time before any host is contacted;
#   ``netplan_config_file`` must name a ``.yaml`` path for the same reason.
# * **D6** ``register``/``until`` retry loops are dropped (fail-fast: a failed
#   package transaction aborts the run instead of retrying), the copy's
#   ``backup: true`` is dropped (recovery mode keeps its own explicit
#   cloud-init backup; the config file itself is content-converged), and the
#   two ``debug`` report tasks need nothing -- the wave tree is the report.
# * **D7** ``combine(recursive=True) | to_nice_yaml`` is the pure
#   :func:`render_configuration` below: a recursive deep-merge of the frozen
#   default document (``network.version`` 2 plus ``renderer`` when set) with
#   :attr:`NetplanVars.configuration`, dumped through the ``reemote[templates]``
#   YAML seam with Ansible's ``to_nice_yaml`` defaults.
# * **D8** the opt-in branches are out of scope by agreement:
#   ``remove_existing``/``backup_existing`` (``tasks/existing.yml``) and
#   ``blacklist_e1000e``/``enable_nic_watchdog`` (``tasks/watchdog.yml``, with
#   its ``update initramfs`` handler) are carried as inert variables and
#   documented, emitting no request; ``pri_domain`` only feeds the role's
#   commented-out example.
# """

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from ..actions import Shell, WaitForConnection
from ..core import op
from ..handlers import changed_hosts
from ..hosts import Host
from ..modules import apt, dnf, files, sysctl
from ..modules import netplan as netplan_mod
from ..modules.files import FileExists
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, act, checkpoint, fact

# --- role constants (defaults/main.yml + vars/main.yml, both target families) ---

#: The families the role runs on; anything else returns before its first
#: ``yield`` and emits nothing at all (D1).
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: ``netplan_config_file`` / ``netplan_config_file_mode``.
DEFAULT_CONFIG_FILE = "/etc/netplan/ansible-config.yaml"
DEFAULT_CONFIG_MODE = "0600"

#: The recovery block's fixed pair: the cloud-init file it snapshots and the
#: ``.backup`` sibling, both at the role's own ``0600``.
CLOUD_INIT_FILE = "/etc/netplan/50-cloud-init.yaml"
CLOUD_INIT_BACKUP = CLOUD_INIT_FILE + ".backup"
CLOUD_INIT_MODE = "0600"

#: The two handler commands. In recovery mode they are ``act`` barriers
#: verbatim; in no-recovery mode the first is what the config request's
#: inline ``validate`` runs.
GENERATE_COMMAND = "netplan generate"
APPLY_COMMAND = "netplan apply"

#: ``wait_for_connection`` timeouts: 60s on the success path, 120s after a
#: rollback.
RECOVERY_WAIT_SECONDS = 60
ROLLBACK_WAIT_SECONDS = 120

#: ``netplan_packages`` (defaults), Ubuntu's only source. The RedHat default
#: is the ``netplan`` RPM behind its ``epel-release`` carrier (D2 of the
#: RedHat extension, per the ``provision_netplan`` precedent);
#: :attr:`NetplanVars.packages` overrides either family.
UBUNTU_NETPLAN_PACKAGES = ("netplan.io",)
REDHAT_NETPLAN_PACKAGES = ("netplan",)
EPEL_PACKAGES = ("epel-release",)

#: ``netplan_networkmanager_pkt`` (vars/main.yml) on Ubuntu; the RedHat
#: spelling of the same daemon.
UBUNTU_NM_PACKAGE = "network-manager"
REDHAT_NM_PACKAGE = "NetworkManager"

#: The one notifying request: upstream's ``Configure netplan`` copy with
#: ``notify: netplan generate config``.
CONFIG_NAME = "Configure netplan"

#: Request/barrier labels carried over from the upstream task names.
BACKUP_NAME = "Backup existing cloud-init netplan config"
GENERATE_NAME = "Generating Netplan Configuration (handler)"
APPLY_NAME = "Applying Netplan Configuration (handler)"
WAIT_NAME = "Wait for SSH availability after netplan apply"
CLEANUP_NAME = "Clean up backup file after successful apply"
RESTORE_NAME = "Restore backup cloud-init netplan config"
REMOVE_FAILED_NAME = "Remove failed netplan configuration"
ROLLBACK_APPLY_NAME = "Apply rollback configuration"
ROLLBACK_WAIT_NAME = "Wait for connection after rollback"


class NetplanVars(BaseModel):
    """``defaults/main.yml``, one frozen instance per host.

    The inventory's ``netplan`` role mapping binds these bare names via
    ``resolve_vars(NetplanVars, "netplan", inventory)``; the YAML document is
    written with the model's own (unprefixed) key ``configuration`` rather
    than ``netplan_configuration``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``netplan_enabled``: the role-wide switch (D1).
    enabled: bool = True
    #: ``netplan_check_install``: skip :func:`install` when false.
    check_install: bool = True
    #: ``netplan_apply``: gates the apply handler (the generate half runs
    #: whenever the config changed, upstream-exact).
    apply: bool = True
    #: ``netplan_enable_recovery``: the default backup/rollback wrapper (D2).
    enable_recovery: bool = True
    #: ``netplan_renderer``: ``None`` leaves the field off the default
    #: document; ``"NetworkManager"`` also installs the NM package.
    renderer: str | None = None
    #: ``netplan_config_file``; ``netplan.config`` writes only ``.yaml`` paths
    #: (D5).
    config_file: str = DEFAULT_CONFIG_FILE
    #: ``netplan_config_file_mode``.
    config_file_mode: str = DEFAULT_CONFIG_MODE
    #: ``netplan_packages``; ``None`` selects the family's frozen default.
    packages: tuple[str, ...] | None = None
    #: ``netplan_configuration``: the free-form netplan mapping deep-merged
    #: over the default document (D7). A non-empty mapping without a
    #: ``network`` root key is rejected up front (D5).
    configuration: dict[str, Any] = {}

    # --- inert (D8): carried so an existing inventory still binds ---
    remove_existing: bool = False
    backup_existing: bool = False
    blacklist_e1000e: bool = False
    enable_nic_watchdog: bool = False
    pri_domain: str = "example.org"

    @field_validator("configuration")
    @classmethod
    def _has_network_root(cls, value: dict[str, Any]) -> dict[str, Any]:
        """``tasks/configure.yml``'s assert, as validation (D5)."""
        if value and "network" not in value:
            raise ValueError(
                "netplan_configuration must have 'network' as root key"
            )
        return value

    @field_validator("config_file")
    @classmethod
    def _is_yaml(cls, value: str) -> str:
        """The ``netplan.config`` ``.yaml`` requirement, moved up front (D5)."""
        if not value.endswith(".yaml"):
            raise ValueError(f"netplan_config_file must end in .yaml, got {value!r}")
        return value


# --- pure helpers ------------------------------------------------------------


def default_configuration(renderer: str | None) -> dict[str, Any]:
    """``netplan_default_configuration_raw`` rendered with its own Jinja gate.

    ``network.version: 2`` always; ``network.renderer`` only when the
    variable is set.
    """
    network: dict[str, Any] = {"version": 2}
    if renderer is not None:
        network["renderer"] = renderer
    return {"network": network}


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Ansible's ``combine(..., recursive=True)`` over plain dicts.

    Mapping values merge in place; anything else (scalars *and* lists --
    recursive combine does not merge lists) replaces. Inputs are untouched.
    """
    merged = dict(base)
    for key, value in override.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = deep_merge(current, value)
        else:
            merged[key] = value
    return merged


def render_configuration(hv: NetplanVars) -> str | None:
    """The ``copy: content=`` string, or ``None`` when there is no config.

    ``netplan_configuration == {}`` means the role's two ``network is
    defined`` gates both fail: no file is written and nothing notifies.
    Otherwise the deep-merged document is dumped with Ansible's
    ``to_nice_yaml`` defaults (D7). The YAML import rides the
    ``reemote[templates]`` seam *inside* the function, the datadog pattern,
    so ``import reemote.roles`` stays clean without the extra.
    """
    if not hv.configuration:
        return None
    from ._render import yaml

    merged = deep_merge(default_configuration(hv.renderer), hv.configuration)
    return yaml.safe_dump(
        merged,
        default_flow_style=False,
        allow_unicode=True,
        indent=4,
        sort_keys=True,
        width=80,
    )


def has_tunnels(hv: NetplanVars) -> bool:
    """``netplan_configuration.network.tunnels is defined`` (the sysctl gate).

    Tested on the *user* mapping, as upstream does -- ``tunnels`` can only
    come from it.
    """
    network = hv.configuration.get("network")
    return isinstance(network, dict) and "tunnels" in network


def netplan_packages(hv: NetplanVars, family: str) -> tuple[str, ...]:
    """The family's install set: the variable, or the frozen default (D2)."""
    if hv.packages is not None:
        return hv.packages
    return REDHAT_NETPLAN_PACKAGES if family == "RedHat" else UBUNTU_NETPLAN_PACKAGES


# --- deploys -----------------------------------------------------------------


def install(hv: NetplanVars, family: str) -> Deploy:
    """``tasks/install.yml``, per family.

    Ubuntu is the role's own apt branch (``netplan.io`` plus, when the
    renderer asks for it, ``network-manager``). RedHat runs the
    ``provision_netplan`` ordering: an ``epel-release`` transaction first --
    netplan is not in the base repositories -- then the ``netplan`` install
    with ``update=True`` so dnf sees the new repo's metadata. The role's
    ``until: result is successful`` retries are dropped (D6); a failed
    transaction aborts the run.
    """
    packages = netplan_packages(hv, family)
    manager = apt.packages if family != "RedHat" else dnf.packages
    nm_package = REDHAT_NM_PACKAGE if family == "RedHat" else UBUNTU_NM_PACKAGE

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if family == "RedHat":
            yield op(
                dnf.packages,
                name="Install EPEL release",
                packages=EPEL_PACKAGES,
                sudo=True,
            )
        yield op(
            manager,
            name="Install netplan",
            packages=packages,
            update=family == "RedHat",
            sudo=True,
        )
        if hv.renderer == "NetworkManager":
            yield op(
                manager,
                name="Install network-manager when used as renderer",
                packages=(nm_package,),
                update=False,
                sudo=True,
            )

    return deploy


def configure(hv: NetplanVars, content: str | None, *, validate: bool) -> Deploy:
    """``tasks/configure.yml``: the copy (one notifying request) and the tunnel sysctl.

    ``netplan.config`` is content- *and* mode-idempotent and owns the
    ``0600`` write upstream used, so the copy's drift converges and a rerun
    no-ops. ``validate`` decides where the generate half of the handler
    chain runs: inline in this request (no-recovery mode) or as the body's
    ``act`` barrier after the checkpoint (recovery mode, D2). The sysctl
    request is the role's ``ansible.posix.sysctl`` defaults spelled out --
    runtime ``sysctl -w`` plus persistence into ``/etc/sysctl.conf`` with a
    reload.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if content is not None:
            yield op(
                netplan_mod.config,
                name=CONFIG_NAME,
                path=hv.config_file,
                content=content,
                mode=hv.config_file_mode,
                validate=validate,
                sudo=True,
            )
        if content is not None and has_tunnels(hv):
            yield op(
                sysctl.setting,
                name="Set ipv4_forward",
                key="net.ipv4.ip_forward",
                value=1,
                sudo=True,
            )

    return deploy


def rollback(hv: NetplanVars, restore_backup: bool) -> Deploy:
    """The ``rescue`` block, up to its ``fail`` task (which the body raises).

    The two restore tasks keep upstream's best-effort order -- restore the
    cloud-init backup, drop the failed config, re-apply -- then wait 120s
    for connectivity. The backup restore is gated on the same
    ``fact(FileExists)`` answer that gated the original copy (D3); the
    re-apply command is an ``act`` barrier because its failure is expected
    to be survivable (``failed_when: false``), and the wait raises past this
    deploy when connectivity never returns (D4).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if restore_backup:
            yield op(
                files.copy,
                name=RESTORE_NAME,
                src=CLOUD_INIT_BACKUP,
                dest=CLOUD_INIT_FILE,
                overwrite=True,
                mode=CLOUD_INIT_MODE,
                sudo=True,
            )
        yield op(
            netplan_mod.absent,
            name=REMOVE_FAILED_NAME,
            path=hv.config_file,
            sudo=True,
        )
        yield act(
            Shell,
            command=APPLY_COMMAND,
            name=ROLLBACK_APPLY_NAME,
            sudo=True,
        )
        yield act(
            WaitForConnection,
            timeout=ROLLBACK_WAIT_SECONDS,
            name=ROLLBACK_WAIT_NAME,
        )

    return deploy


# --- the role ----------------------------------------------------------------


def netplan(v: VarsSet[NetplanVars]) -> Deploy:
    """Write, validate and apply netplan configuration, with optional recovery.

    Args:
        v: The role's resolved variables, one :class:`NetplanVars` per host
            (``resolve_vars(NetplanVars, "netplan", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. It publishes no outputs:
        nothing a composing role would read survives between its waves
        beyond the config file itself (read back through the
        :class:`~reemote.modules.netplan.NetplanFile` fact).

    Raises:
        ValueError: Recovery mode, and the generate/apply handler chain
            failed -- after :func:`rollback` ran the rescue block's restore.
            The message is the upstream ``fail`` task's text (D4).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES or not hv.enabled:
            return
        content = render_configuration(hv)
        recovery = hv.enable_recovery

        if hv.check_install:
            yield from install(hv, host.family)(host)

        # The recovery backup: upstream's copy ran unconditionally under
        # ``failed_when: false``, which for a missing source means exactly
        # "no backup to make" -- the fact gate (D3). It also closes the
        # install wave, so the config's command barriers below always run
        # against an installed netplan.
        backup_exists = False
        if recovery:
            cloud_init = yield fact(FileExists, path=CLOUD_INIT_FILE)
            backup_exists = bool(cloud_init)
            if backup_exists:
                yield op(
                    files.copy,
                    name=BACKUP_NAME,
                    src=CLOUD_INIT_FILE,
                    dest=CLOUD_INIT_BACKUP,
                    overwrite=True,
                    mode=CLOUD_INIT_MODE,
                    sudo=True,
                )

        # The configure wave, closed by the checkpoint that *is* the
        # ``flush_handlers``: the handler chain below runs only on the hosts
        # whose ``Configure netplan`` request actually changed something.
        yield from configure(hv, content, validate=not recovery)(host)
        wave_report = yield checkpoint("configure done")
        notified = host.name in changed_hosts(
            wave_report, {CONFIG_NAME} if content is not None else set()
        )

        if notified:
            if recovery:
                # D2: the handler chain as command barriers, so a non-zero
                # exit is data to branch on instead of an escaping error.
                # Generate failed -> the apply handler never ran, upstream
                # either; apply failed -> straight into the rescue deploy.
                failed = False
                generate = yield act(
                    Shell,
                    command=GENERATE_COMMAND,
                    name=GENERATE_NAME,
                    sudo=True,
                )
                failed = generate["exit_status"] != 0
                if not failed and hv.apply:
                    applied = yield act(
                        Shell,
                        command=APPLY_COMMAND,
                        name=APPLY_NAME,
                        sudo=True,
                    )
                    failed = applied["exit_status"] != 0
                if failed:
                    yield from rollback(hv, backup_exists)(host)
                    raise ValueError(
                        f"{host.name}: Network configuration failed. "
                        "Rollback successful but configuration needs review."
                    )
            elif hv.apply:
                # The plain handler idiom: a stateless request, but only on
                # the hosts the checkpoint selected. The generate half
                # already ran inline in the config request.
                yield op(
                    netplan_mod.apply,
                    name=APPLY_NAME,
                    sudo=True,
                )

        if recovery:
            # Upstream runs both tasks on every non-rescued pass, changed
            # or not; the barrier's reconnect is the ``wait_for_connection``
            # semantic, and a rollback above raised before reaching here.
            yield act(
                WaitForConnection,
                timeout=RECOVERY_WAIT_SECONDS,
                name=WAIT_NAME,
            )
            if backup_exists:
                yield op(
                    files.file,
                    name=CLEANUP_NAME,
                    path=CLOUD_INIT_BACKUP,
                    present=False,
                    sudo=True,
                )

    return deploy


__all__ = [
    "NetplanVars",
    "netplan",
]
