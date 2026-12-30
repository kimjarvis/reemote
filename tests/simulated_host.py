# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Test-framework stand-in for a real machine.

``SimulatedHost`` is part of the *test framework*, not of the library, so it
lives here in ``tests/`` rather than in ``src/reemote/``. Tests and examples
inject it via ``run``'s ``host_factory`` argument (or hand it to
``run_prepare`` directly); the library never imports or constructs one.

The library relies only on the seams this class provides at the points where
a real asyncssh transport is missing:

- ``execute_command(cmd, *, sudo, su, doas)``: applies the simulated effect of
  a command descriptor to the in-memory state. ``reemote.drivers.send_command``
  forwards to it (with the request's resolved escalation flags, so a descriptor
  that acts on the invoking identity mutates that identity's store) when the
  host provides it. Without the seam the same call
  takes the real-transport path instead, dispatching on the descriptor kind:
  ``transfer`` for a ``TransferCommand``, ``wait`` for a ``WaitCommand``, and
  the rendered shell over asyncssh for anything else.
- ``_run_shell(shell)``: the action-transport seam ``gather_action``'s
  ``Shell``/``Script`` fan-out reaches through
  ``run_shell_result``/``run_shell_privileged_result``. The override below
  records every shell verbatim in ``ran_shells`` and answers from
  ``shell_results`` (the exact shell string -> a ``Result``-shaped record,
  the command-keyed convention of ``find_results``/``grep_files``); an
  unseeded command raises ``UnseededShellResult`` rather than silently
  succeeding. Without the override the same call reaches the real transport
  (``Host._run_shell`` -> ``connect()`` -> asyncssh).
- ``privilege_tool_probe(tool)``: the escalation-tool seam
  ``run_shell_privileged_auto`` reaches through ``privilege_method``. The
  override below answers from ``privilege_tools`` (tool name -> the
  ``PrivilegeToolState`` the probe would have observed over SSH), so a test
  pins which tool an elevated read picks -- a usable sudo, the sudo-less
  doas-only target issue #78 is about, or nothing at all -- without the
  simulation running a probe shell it has no answer for. Without the
  override the same call reaches the real transport (``sudo -n true`` /
  ``doas -n true`` over asyncssh).
- ``packages`` / ``links`` / ``existing_files`` / ``file_stats`` /
  ``file_flags`` / ``directory_stats`` / ``directory_entries`` /
  ``link_stats`` / ``socket_stats`` / ``same_files`` /
  ``find_results`` / ``found_files`` / ``grep_lines`` / ``grep_files`` /
  ``remote_files`` / ``archive_members`` /
  ``repositories`` / ``repo_list`` / ``enabled_modules`` / ``disabled_modules``
  / ``installed_modules`` / ``installed_groups`` / ``available_groups`` / ``group_packages``
  / ``rpm_files`` / ``rpm_packages`` / ``rpm_provides`` / ``rpm_gpg_keys`` / ``dnf_upgradable`` / ``services`` / ``enabled_services``
  / ``apk_autoremovable`` / ``apk_explicit_packages`` / ``apk_held_packages`` / ``apk_package_info`` / ``apk_packages`` / ``apk_upgradable`` / ``apk_repositories`` / ``apt_autoclean_pending`` / ``apt_autoremovable`` / ``apt_held_packages`` / ``apt_keys`` / ``apt_packages`` / ``apt_policy`` / ``apt_simulations`` / ``apt_sources`` / ``apt_update_stamp`` / ``apt_upgradable`` / ``arch`` / ``authorized_keys`` / ``block_devices`` / ``cargo_config`` / ``cargo_packages`` / ``cpu_info`` / ``cpus`` / ``crontab_text`` / ``deb_files``
  / ``date`` / ``default_ipv4_addr`` / ``disk_stats`` / ``dmi_info`` / ``elevated_crontab_text`` / ``os_env``
  / ``firewall_reads_denied`` / ``firewalld_default_zone``
  / ``firewalld_ipsets`` / ``firewalld_lockdown`` / ``firewalld_panic_mode``
  / ``firewalld_permanent_ipsets`` / ``firewalld_permanent_policies``
  / ``firewalld_permanent_zones`` / ``firewalld_policies``
  / ``firewalld_services`` / ``firewalld_status`` / ``firewalld_zones``
  / ``fail2ban_jails`` / ``fail2ban_banned_ips`` / ``fail2ban_jail_status``
  / ``elevated_fail2ban_jails`` / ``elevated_fail2ban_banned_ips`` /
  / ``elevated_fail2ban_jail_status``
  / ``fips_enabled`` / ``flatpak_package_info`` / ``gem_packages`` /
  ``gem_remote_versions`` / ``gem_user_install_dir`` / ``gem_home_dir`` /
  ``git_branches``
  / ``git_configs`` / ``git_head_detached`` / ``git_local_commits``
  / ``git_remote_commits`` / ``git_remote_urls`` / ``git_repos``
  / ``git_ssh_authenticated`` / ``git_statuses`` / ``git_submodules``
  / ``git_tags`` / ``git_tracking_branches`` / ``go_binaries`` / ``go_env``
  / ``go_modules`` / ``go_packages`` / ``go_sdks`` / ``go_version``
  / ``gpg_key``
  / ``gpg_key_details`` / ``gpg_keyrings``
  / ``gpg_keys`` / ``gpg_secret_keys`` / ``gpg_trust`` / ``gpg_verify``
  / ``os_group_details`` / ``os_groups`` / ``has_gui``
  / ``home_directories`` / ``os_fqdn`` / ``os_hostname`` / ``ip6tables_chains``
  / ``ip6tables_ordered_rules`` / ``ip6tables_persistence`` / ``ip6tables_rules``
  / ``ip6tables_tables`` / ``ip6tables_version`` / ``ipsets``
  / ``iptables_chains`` / ``iptables_modules`` / ``iptables_ordered_rules``
  / ``iptables_persistence`` / ``iptables_rules`` / ``iptables_tables``
  / ``iptables_version`` / ``ipv4_addrs`` / ``ipv6_addrs``
  / ``init_system``
  / ``incus_instances`` / ``incus_storage_pools`` / ``incus_networks``
  / ``incus_profiles`` / ``elevated_incus_instances``
  / ``elevated_incus_storage_pools`` / ``elevated_incus_networks``
  / ``elevated_incus_profiles``
  / ``os_kernel``
  / ``kernel_modules`` / ``os_kernel_version`` / ``login_records``
  / ``linux_distribution``
  / ``logrotate_version``
  / ``linux_gui`` / ``listening_ports`` / ``locales`` / ``lsb_release``
  / ``lsblk_devices`` / ``memory`` / ``swap_enabled``
  / ``lxd_containers`` / ``lxd_image_aliases`` / ``lxd_images``
  / ``lxd_instance_configs`` / ``lxd_instance_snapshots``
  / ``lxd_instance_states`` / ``lxd_instances`` / ``lxd_networks``
  / ``lxd_operations`` / ``lxd_profiles`` / ``lxd_project_configs``
  / ``lxd_projects`` / ``lxd_server_info`` / ``lxd_server_resources``
  / ``lxd_storage_pools`` / ``lxd_storage_volumes`` / ``mounts``
  / ``mysql_binary_logs`` / ``mysql_columns`` / ``mysql_connections``
  / ``mysql_databases`` / ``mysql_engines`` / ``mysql_indexes``
  / ``mysql_plugins`` / ``mysql_replication`` / ``mysql_status``
  / ``mysql_tables`` / ``mysql_user_grants`` / ``mysql_users``
  / ``mysql_variables``
  / ``netplan_config`` / ``network_devices`` / ``networkd_links`` / ``npm_packages`` / ``pnpm_packages``
  / ``elevated_pnpm_packages`` / ``elevated_pnpm_modules_up_to_date``
  / ``pnpm_modules_up_to_date`` / ``pnpm_outdated``
  / ``elevated_pnpm_outdated`` / ``pnpm_version`` / ``openrc_runlevels``
  / ``openrc_service_states``
  / ``openrc_version`` / ``pip_packages`` / ``pam_u2f_installed``
  / ``processes``
  / ``postgres_connections`` / ``postgres_databases``
  / ``postgres_default_privileges`` / ``postgres_extensions``
  / ``postgres_indexes`` / ``postgres_privileges`` / ``postgres_publications``
  / ``postgres_replication`` / ``postgres_role_memberships`` / ``postgres_roles``
  / ``postgres_schemas`` / ``postgres_settings`` / ``postgres_subscriptions``
  / ``postgres_tables`` / ``postgres_tablespaces`` / ``qemu_vms``
  / ``qemu_vm_status`` / ``qemu_vm_config`` / ``qemu_vm_snapshots``
  / ``qemu_vm_lock`` / ``qemu_next_vm_id`` / ``python_versions``
  / ``ruff_check_issues`` / ``ruff_format_diff`` / ``ruff_path`` / ``ruff_version``
  / ``rustup_components`` / ``rustup_targets`` / ``rustup_toolchains``
  / ``selinux_booleans`` / ``selinux_file_contexts``
  / ``selinux_fcontext_mappings`` / ``selinux_ports`` / ``selinux_mode``
  / ``selinux_logins`` / ``selinux_users`` / ``selinux_modules``
  / ``selinux_permissive_domains``
  / ``smbios_info`` / ``snap_package_info`` / ``ssh_key_pairs`` / ``sysctls`` /
  ``tailscale_status`` / ``tailscale_ips`` / ``tailscale_peer_count`` /
  ``tailscale_prefs`` (and their ``elevated_*`` counterparts) /
  ``systemd_dependencies`` / ``systemd_failed_units``
  / ``systemd_reload_pending`` / ``systemd_system_state`` / ``systemd_timers`` / ``systemd_unit_files``
  / ``systemd_unit_properties`` / ``systemd_version`` / ``http_endpoints``
  / ``journald_disk_usage`` / ``journald_verify_status``
  / ``tcp_endpoints`` / ``os_timezone`` / ``os_user`` / ``os_users``
  / ``ufw_applications`` / ``ufw_rules`` / ``ufw_status``
  / ``uptime_seconds`` / ``uv_install`` / ``uv_packages`` / ``uv_pythons``
  / ``uv_available_pythons``
  / ``uv_shell_configured`` / ``uv_tools`` / ``uv_venvs`` /
  ``wireguard_interfaces`` / ``wireguard_public_keys`` / ``wireguard_peers`` /
  ``wireguard_peer_config_checksums`` / ``wireguard_service_states`` /
  ``wireguard_installed`` / ``wireguard_ip_forward`` /
  / ``virtualenv_python_versions`` / ``zfs_pools`` / ``zfs_datasets``
  / ``step_versions`` / ``step_certs``
  / ``uv_shell_configured`` / ``uv_tools`` / ``uv_venvs``
  / ``docker_compose_projects`` / ``docker_compose_services`` /
  / ``docker_compose_rendered_configs`` / ``docker_compose_version`` and their
  ``elevated_*`` counterparts
  / ``crowdsec_version`` / ``crowdsec_decisions`` / ``crowdsec_collections`` /
  ``crowdsec_bouncers`` / ``crowdsec_machines`` / ``crowdsec_hub_status`` and their
  ``elevated_*`` counterparts
  / ``fluent_bit_version`` /
  ``fluent_bit_config_checks`` / ``fluent_bit_plugins`` /
  ``fluent_bit_buffer_stats``
  / ``virtualenv_python_versions`` / ``podman_system_info`` / ``podman_containers``
  / ``elevated_podman_system_info`` / ``elevated_podman_containers``
  / ``podman_images`` / ``podman_volumes`` / ``podman_pods`` / ``podman_quadlets``
  / ``elevated_podman_images`` / ``elevated_podman_volumes``
  / ``elevated_podman_pods`` / ``elevated_podman_quadlets``
  / ``podman_networks`` / ``elevated_podman_networks``
  / ``podman_container_inspect`` / ``podman_image_inspect``
  / ``elevated_podman_container_inspect`` / ``elevated_podman_image_inspect``
  / ``buildx_available`` / ``buildx_builders`` / ``buildx_active_builder``
  / ``buildx_disk_usage`` / ``docker_image_tags`` and their ``elevated_*`` stores
  / ``command_paths`` / ``caddy_version`` / ``caddy_config_validations``:
  the state the library's facts (``DnfPackages``, ``FileLink``, ``FileExists``,
  ``File``, ``Directory``, ``Link``, ``Socket``, ``SameFile``, ``FileFlags``,
  ``FindFiles``, ``FindDirectories``, ``FindLinks``, ``FindInFile``,
  ``FindInFiles``,
  ``FindFilesInfo``, ``DirectoryEntries``, ``RemoteFileSha1``, ``Sha256File``,
  ``Sha384File``, ``Md5File``, ``FileContents``, ``DnfRepoFile``, ``DnfRepositories``,
  ``DnfRepoList``,
  ``DnfEnabledModules``, ``DnfDisabledModules``, ``DnfInstalledModules``,
  ``DnfGroups``, ``DnfAvailableGroups``, ``DnfUpgradable``, ``RpmPackage``, ``RpmProvides``, ``RpmGpgKeys``,
  ``SystemdServiceState``, ``SystemdServiceEnabled``, ``SystemdNeedDaemonReload``, ``SystemdStatus``, ``SystemdEnabled``, ``SystemdUnitProperties``, ``SystemdFailedUnits``, ``SystemdTimers``, ``SystemdUnitFiles``, ``SystemdVersion``, ``SystemdSystemState``, ``SystemdDependencies``, ``ApkAutoremovablePackages``, ``ApkExplicitPackages``, ``ApkHeldPackages``, ``ApkInstalledPackages``, ``ApkPackage``, ``ApkRepositories``, ``ApkRepositoriesFile``, ``ApkUpgradable``, ``AptAutoremovable``, ``AptHeldPackages``, ``AptKeys``, ``AptPackages``, ``AptPolicy``, ``AptSources``, ``AptSourcesFile``, ``AptUpdateStamp``, ``AptUpgradable``, ``AptAutocleanPending``, ``Arch``,
  ``AuthorizedKeys``, ``AuthorizedKeysFile``, ``BlockDevices``, ``CaddyVersion``,
  ``CaddyConfigValidation``, ``CargoConfig``, ``CargoPackages``, ``CpuInfo``, ``Cpus``, ``Crontab`` (reads the whole-table ``crontab_text`` seam, or ``elevated_crontab_text`` for a flagged read), ``Date``, ``DebPackage``,
  ``DefaultIpv4Address``, ``DiskStats``, ``DmiInfo``, ``Env``, ``EtcHosts`` (parses the shared
  ``remote_files`` seam at the hosts-file path), ``FirewalldStatus``, ``FirewalldDefaultZone``,
  ``FirewalldZones``, ``FirewalldServices``, ``FirewalldIpSets``,
  ``Fail2banJails``, ``Fail2banBannedIps`` and ``Fail2banJailStatus``
  (each reads its ``fail2ban_*`` seam or elevated counterpart),
  ``FirewalldPolicies`` (the firewalld-local ``_FirewalldLockdown`` and
  ``_FirewalldPanicMode`` probes read the ``firewalld_lockdown`` and
  ``firewalld_panic_mode`` seams), ``FipsEnabled``, ``FlatpakPackage``, ``FlatpakPackages``,
  ``GemPackages``, ``GemRemoteVersions`` (reads ``gem_remote_versions``),
  ``GemUserInstallDir`` (reads ``gem_user_install_dir``),
  ``GemHome`` (reads ``gem_home_dir``),
  ``GitBranch``, ``GitConfig``,
  ``GitHeadDetached``, ``GitIsRepo``, ``GitLocalCommit``,
  ``GitRemoteBranchCommit``, ``GitRemoteUrl``, ``GitSshKeyConfigured``,
  ``GitStatus``, ``GitSubmodule``, ``GitTag``,
  ``GitTrackingBranch``, ``GoBinaryBuildInfo``, ``GoEnv``, ``GoInstalledSDKs``,
  ``GoModuleInfo``, ``GoPackages``, ``GoVersion``, ``GpgKey``, ``GpgKeyDetails``,
  ``GpgKeyrings``,
  ``GpgKeys``, ``GpgSecretKeys``, ``GpgTrust``, ``GpgVerify`` (the gpg-local
  ``_KeyringFileExists`` probe reads the shared ``existing_files`` seam),
  ``GroupDetails`` (which reads ``os_groups`` for the names and the parallel
  ``os_group_details`` seam for the gid/members, defaulting a name missing
  there to an unknown gid), ``Groups``,
  ``HasGui``, ``Home``, ``Hostname``, ``HttpEndpoint``, ``Info`` (the uv fact
  reads the ``uv_install`` seam), ``Ip6tablesChains``,
  ``Ip6tablesRules``, ``Ip6tablesRulesOrdered``, ``Ip6tablesTables``,
  ``Ip6tablesVersion``, ``IpSets``, ``IptablesChains``, ``IptablesRules``,
  ``IptablesRulesOrdered``, ``IptablesTables``, ``IptablesVersion``,
  ``IptablesModules``, ``IptablesPersistence``, ``Ip6tablesPersistence``,
  ``Ipv4Addrs``, ``Ipv6Addrs``, ``InitSystem``,
  ``IncusInstances``, ``IncusStoragePools``, ``IncusNetworks``,
  ``IncusProfiles`` (each reads its ``incus_*`` seam or elevated counterpart),
  ``Kernel``,
  ``KernelModules``, ``KernelVersion``, ``Last``,
  ``JournaldConfig``, ``JournaldDiskUsage``, ``JournaldStorageMode`` and
  ``JournaldVerifyStatus`` (configuration and directory state project the
  shared ``remote_files``/``directory_stats`` seams; usage and verification
  read their dedicated fields),
  ``LinuxDistribution``, ``LinuxGui``, ``LinuxName``, ``Locales``,
  ``LsbRelease``, ``LsBlk``, ``LxdContainers``, ``LxdImageAliases``,
  ``LxdImages``, ``LxdInstanceConfig``, ``LxdInstanceSnapshots``,
  ``LxdInstanceState``, ``LxdInstances``, ``LxdNetworks``,
  ``LxdOperations``, ``LxdProfiles``, ``LxdProjectConfig``,
  ``LxdProjects``, ``LxdServerInfo``, ``LxdServerResources``,
  ``LxdStoragePools``, ``LxdStorageVolumes``, ``LogrotateVersion`` (reads
  ``logrotate_version``), ``LogrotateConfig`` and ``LogrotateStatus`` (both
  project the shared ``remote_files`` seam onto the standard logrotate paths),
  ``Memory``, ``Mounts``, ``MysqlBinaryLogs``, ``MysqlColumns``,
  ``MysqlConnections``, ``MysqlDatabases``, ``MysqlEngines``, ``MysqlIndexes``,
  ``MysqlPlugins``, ``MysqlReplication``, ``MysqlStatus``, ``MysqlTables``,
  ``MysqlUserGrants``, ``MysqlUsers``, ``MysqlVariables``, ``NetworkDevices``,
  ``NetplanConfig``/``NetplanRenderer`` (both project the ``netplan_config``
  seam, the merged-YAML text ``netplan get`` prints, a keyed read walking the
  dotted path through the same helper) and ``NetplanFiles``/``NetplanFile``
  (which read the shared ``remote_files`` seam, the latter honouring
  ``login_can_read`` so the elevated re-read tier runs offline),
  ``NetworkdUnits`` / ``NetworkdUnitFile`` / ``NetworkdConfig`` (the unit and
  manager-config reads project the shared ``remote_files`` seam onto
  ``/etc/systemd/network`` and ``networkd.conf`` paths) and ``NetworkdLinks``
  (reads ``networkd_links``),
  ``NpmPackages``,
  ``OpenrcConfigFile``, ``OpenrcEnabled``,
  ``OpenrcRunlevels``, ``OpenrcServices``, ``OpenrcStatus``, ``OpenrcVersion``,
  ``PamU2fInstalled`` (reads ``pam_u2f_installed``), ``PamU2fConfig``,
  ``PamU2fMappings`` and ``PamServiceU2fRule`` (the three protected-file facts
  read the shared ``remote_files``/``file_stats`` seams),
  ``Packages`` (the uv-local fact reads the ``uv_packages`` seam, and the
  uv-local ``_VenvExists`` probe behind ``uv.venv`` and the ``_ToolDirConfigured``
  probe behind ``uv.tools_update_shell`` read the ``uv_venvs`` and
  ``uv_shell_configured`` seams),
  ``PipPackages`` (the pip-local ``_VirtualenvPython`` probe reads the
  ``virtualenv_python_versions`` seam), ``PnpmModulesUpToDate``,
  ``PnpmPackages`` (these two read ``pnpm_modules_up_to_date`` / ``pnpm_packages``
  for login requests, or their ``elevated_pnpm_*`` counterparts for flagged
  requests), ``PnpmOutdated`` (reads ``pnpm_outdated`` or
  ``elevated_pnpm_outdated``), ``PnpmVersion``, ``Port``, ``Processes``,
  ``PythonVersion``,
  ``Pythons`` (the uv fact reads the ``uv_pythons`` seam),
  ``AvailablePythons`` (reads ``uv_available_pythons``),
  ``PostgresqlConnections``, ``PostgresqlDatabases``,
  ``PostgresqlDefaultPrivileges``,
  ``PostgresqlExtensions``, ``PostgresqlIndexes``, ``PostgresqlPrivileges``,
  ``PostgresqlPublications``, ``PostgresqlReplication``,
  ``PostgresqlRoleMemberships``, ``PostgresqlRoles``, ``PostgresqlSchemas``,
  ``PostgresqlSettings``, ``PostgresqlSubscriptions``, ``PostgresqlTables``,
  ``PostgresqlTablespaces``, ``QemuVms`` (the cluster-wide inventory),
  ``QemuLocalNode`` (the node the simulated login sits on), ``QemuVmStatus``,
  ``QemuVmConfig``, ``QemuVmSnapshots``, ``QemuVmLock`` and ``QemuNextVmId``
  (each reads its ``qemu_*`` seam or ``elevated_qemu_*`` counterpart),
  ``RuffCheckIssues``, ``RuffFormatDiff``,
  ``RuffPath``, ``RuffVersion``, ``RustupComponents``, ``RustupDefaultToolchain``
  (which projects the ``rustup_toolchains`` store through
  ``RustupToolchains``), ``RustupTargets``, ``RustupToolchains`` (whose store
  is keyed by the qualified names ``rustup toolchain list`` prints, its
  mutators resolving a command's alias through the operation's own
  ``_toolchain_matches`` rule),
  ``SEBoolean``, ``Booleans``, ``FileContext``, ``FileContextMapping``,
  ``SEPorts``, ``SEPort``, ``Mode``, ``SELogin``, ``SEUser``, ``Modules``,
  ``PermissiveDomains``, ``SelinuxConfigFile`` (the selinux-local ``_Which``
  and ``_AutorelabelPending`` probes read the shared ``command_paths`` and
  ``existing_files`` seams),
  ``SnapPackage``, ``SnapPackages``, ``SnapOptions``,
  ``SmbiosInfo``, ``SimulateOperationWillChange``, ``SshKeyPair``, ``SwapEnabled``, ``Sysctl``, ``SysctlFile``,
  ``SysctlFiles`` (the two persistence reads project the shared
  ``remote_files`` seam onto the standard sysctl paths),
  ``SysctlDropInFiles``, ``SysctlDropInConfig`` and ``SysctlEffective`` (which
  project the shared ``remote_files``/``sysctls`` seams, with drop-in reads
  honoring ``login_can_read``/``login_path_visible`` and an elevated fallback),
  ``TailscaleStatus``,
  ``TailscaleIPs``, ``TailscalePeerCount`` and ``TailscalePrefs`` (each reads its
  ``tailscale_*`` seam or ``elevated_tailscale_*`` counterpart), ``TcpEndpoint``,
  ``Timezone``,
  ``Tools`` (the uv fact reads the ``uv_tools`` seam),
  ``WireguardInterfaces``, ``WireguardPublicKey``, ``WireguardPeers``,
  ``WireguardServiceState`` and ``WireguardConfig`` (the config and metadata
  facts read the shared ``remote_files``/``existing_files``/``file_stats`` seams),
  ``UfwApplications``, ``UfwRules``, ``UfwStatus``,
  ``PodmanSystemInfo``, ``PodmanPs``, ``PodmanImages``, ``PodmanVolumes``,
  ``PodmanPods``, ``PodmanQuadlets``, ``PodmanNetworks`` (each reads its
  ``podman_*`` seam for login requests or its ``elevated_podman_*`` counterpart
  for flagged requests), ``PodmanContainerInspect`` and ``PodmanImageInspect``
  (each reads a reference-keyed ``podman_*_inspect`` seam or its elevated
  counterpart, with an absent reference reading as None),
  ``ComposeProjects``, ``ComposeProjectServices``, ``ComposeRenderedConfig`` and
  ``ComposeVersion`` (each reads its ``docker_compose_*`` seam or
  ``elevated_docker_compose_*`` counterpart for flagged requests),
  ``BuildxAvailable``, ``BuildxBuilders``, ``BuildxActiveBuilder``,
  ``BuildxDiskUsage`` and the private ``_DockerImageTags`` (each reads its
  ``buildx_*``/``docker_image_tags`` seam or elevated counterpart),
  ``CrowdSecVersion``, ``CrowdSecDecisions``, ``CrowdSecCollections``,
  ``CrowdSecBouncers``, ``CrowdSecMachines`` and ``CrowdSecHubStatus`` (each reads
  its ``crowdsec_*`` seam or elevated counterpart for flagged requests),
  ``CrowdSecAcquisConfigFile`` (reads the shared ``remote_files`` seam),
  ``FluentBitVersion``, ``FluentBitConfigCheck``, ``FluentBitPlugins`` and
  ``FluentBitBufferStats`` (each reads its ``fluent_bit_*`` seam; the empty
  version string models an absent binary),
  ``Uptime``, ``User``, ``Users`` (the server-local ``_HomeDirectory`` and
  ``_HomeIsLink`` home probes read the shared ``directory_stats`` and
  ``link_stats`` seams), ``Which``, ``ZfsPools``, ``ZfsDatasets``,
  ``ZfsFilesystems``, ``ZfsSnapshots``, ``ZfsVolumes`` (the three projections read
  the shared ``zfs_datasets`` store), ``_BusyboxApplets`` (the account backend
  probe reads the dedicated ``busybox_applets`` seam, not ``command_paths``))
  read as a
  stand-in for gathering over SSH.

Holding this state is what makes the "fresh fact cache per lockstep step"
property observable in the tests and the demo: ``send_command`` mutates the
state when an operation is changed, and the next operation's fact reads see
the mutation.
"""

import base64
import hashlib
import io
import json
import posixpath
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from types import SimpleNamespace
from typing import Any, Literal

from reemote.actions import Result
from reemote.commands import Command, StringCommand, WaitTimeoutError
from reemote.hosts import CommandError, Host, PrivilegeToolState
from reemote.modules.apk.apk import (
    ApkHoldCommand,
    ApkInstallCommand,
    ApkPackageInfo,
    ApkPackageUpgrade,
    ApkPackageVersion,
    ApkPurgeCommand,
    ApkRemoveCommand,
    ApkRepoInstallCommand,
    ApkRepositories,
    ApkRepository,
    ApkRepoUploadCommand,
    ApkSystemUpgradeCommand,
    ApkUpdateCommand,
    ApkUpgradeCommand,
    ApkVirtualCommand,
    _split_constraint,
)
from reemote.modules.apk.apk import _is_version_glob as _is_apk_version_glob
from reemote.modules.apk.apk import _pin_satisfied_by as _apk_pin_satisfied_by
from reemote.modules.apt.apt import (
    AptAutoRemoveCommand,
    AptBrokenPackage,
    AptBuildDepCommand,
    AptCleanCommand,
    AptDistUpgradeCommand,
    AptInstallCommand,
    AptInstallFixCommand,
    AptKey,
    AptKeyInstallCommand,
    AptKeyUploadCommand,
    AptMarkHoldCommand,
    AptMarkUnholdCommand,
    AptPackageInfo,
    AptPackagePolicy,
    AptPackageUpgrade,
    AptPpaCommand,
    AptRemoveCommand,
    AptRepoInstallCommand,
    AptRepoUploadCommand,
    AptSimulationDict,
    AptSource,
    AptSources,
    AptSourcesFileInstallCommand,
    AptSourcesFileRemoveCommand,
    AptSourcesFileUploadCommand,
    AptUpdateCommand,
    AptUpgradeCommand,
    DebInstallCommand,
    DebPackageInfo,
    _is_version_glob,
    _pin_satisfied_by,
)
from reemote.modules.buildx.buildx import (
    BuildxBuildCommand,
    BuildxBuilderCommand,
    BuildxPruneCommand,
)
from reemote.modules.caddy.caddy import (
    CaddyConfigInstallCommand,
    CaddyConfigRemoveCommand,
    CaddyConfigUploadCommand,
    CaddyConfigValidateCommand,
    CaddyConfigValidation,
    CaddyPackageCommand,
    CaddyServiceCommand,
    CaddyUpdateCommand,
    CaddyValidateCommand,
)
from reemote.modules.cargo.cargo import (
    CargoCacheRemoveCommand,
    CargoCleanCommand,
    CargoInstallCommand,
    CargoRemoveCommand,
    _cargo_split_spec,
)
from reemote.modules.cargo.cargo import _is_version_glob as _is_cargo_version_glob
from reemote.modules.cargo.cargo import _pin_satisfied_by as _cargo_pin_satisfied_by
from reemote.modules.crontab.crontab import (
    CronFileInstallCommand,
    CronFileRemoveCommand,
    CronFileUploadCommand,
    CrontabInstallCommand,
    CrontabUploadCommand,
)
from reemote.modules.crowdsec.crowdsec import (
    CrowdSecAcquisInstallCommand,
    CrowdSecAcquisUploadCommand,
    CrowdSecBouncerCommand,
    CrowdSecCollectionCommand,
    CrowdSecDecisionCommand,
    CrowdSecHubCommand,
    CrowdSecMachineAddCommand,
    CrowdSecMachineCommand,
    CrowdSecMachinePasswordCommand,
    _KeyUploadCommand,
)
from reemote.modules.dnf.dnf import (
    DnfCleanCommand,
    DnfDowngradeCommand,
    DnfGroupInstallCommand,
    DnfGroupMarkRemoveCommand,
    DnfGroupRemoveCommand,
    DnfInstallCommand,
    DnfKeyImportCommand,
    DnfKeyRemoveCommand,
    DnfKeyUploadCommand,
    DnfMakecacheCommand,
    DnfModuleDisableCommand,
    DnfModuleEnableCommand,
    DnfPackageUpgrade,
    DnfRemoveCommand,
    DnfRepoInstallCommand,
    DnfRepoListEntry,
    DnfRepoRemoveCommand,
    DnfRepository,
    DnfRepoUploadCommand,
    DnfUpdateCommand,
    RpmGpgKey,
    RpmInstallCommand,
    RpmPackageInfo,
    RpmProvide,
)
from reemote.modules.dnf.dnf import _compare_rpm_versions as _compare_dnf_rpm_versions
from reemote.modules.dnf.dnf import _is_version_glob as _is_dnf_version_glob
from reemote.modules.dnf.dnf import _newest_rpm_version as _newest_dnf_rpm_version
from reemote.modules.dnf.dnf import _pin_satisfied_by as _dnf_pin_satisfied_by
from reemote.modules.docker_compose_v2.docker_compose_v2 import (
    ComposeCommand,
    ComposeServiceExecCommand,
    ComposeServicesReady,
    ComposeUpCheckCommand,
)
from reemote.modules.fail2ban.fail2ban import (
    Fail2banJailStatusInfo,
    Fail2banReloadCommand,
    Fail2banSetCommand,
)
from reemote.modules.files.files import (
    ChattrCommand,
    ChmodCommand,
    ChownCommand,
    CopyCommand,
    DirectoryEntry,
    DownloadChecksumCommand,
    FileCommand,
    FoundFile,
    GetCommand,
    HostDownloadCommand,
    InstallBinarySpoolCommand,
    InstallCommand,
    InstallSpoolCommand,
    InstallValidateCommand,
    LinkCommand,
    MkdirCommand,
    MoveCommand,
    PutCommand,
    RemoveTreeCommand,
    UnarchiveCommand,
    UnarchiveSpoolCommand,
    read_source_bytes,
    write_dest_bytes,
)
from reemote.modules.firewalld.firewalld import (
    _SERVICE_MEMBER_FIELDS,
    _ZONE_MEMBER_FIELDS,
    FirewalldDefaultZoneCommand,
    FirewalldForwardCommand,
    FirewalldIcmpBlockInversionCommand,
    FirewalldIpSet,
    FirewalldIpsetCommand,
    FirewalldIpsetEntryCommand,
    FirewalldLockdownCommand,
    FirewalldMasqueradeCommand,
    FirewalldPanicCommand,
    FirewalldPolicy,
    FirewalldReloadCommand,
    FirewalldService,
    FirewalldServiceCommand,
    FirewalldServiceEntryCommand,
    FirewalldServiceTextCommand,
    FirewalldStatusInfo,
    FirewalldZone,
    FirewalldZoneCommand,
    FirewalldZoneEntryCommand,
    FirewalldZoneTargetCommand,
    FirewalldZoneTextCommand,
    _copy_record,
)
from reemote.modules.flatpak.flatpak import (
    FlatpakInstallCommand,
    FlatpakPackageInfo,
    FlatpakRemoveCommand,
    FlatpakUpdateCommand,
)
from reemote.modules.fluent_bit.fluent_bit import FluentBitPackageCommand
from reemote.modules.gem.gem import (
    GemInstallCommand,
    GemRemoveCommand,
    GemUpdateCommand,
    _gem_split_spec,
    _scope_key,
)
from reemote.modules.gem.gem import _is_version_glob as _is_gem_version_glob
from reemote.modules.gem.gem import _pin_satisfied_by as _gem_pin_satisfied_by
from reemote.modules.git.git import (
    GitCheckoutCommand,
    GitCloneCommand,
    GitConfigCommand,
    GitFetchCommand,
    GitPullCommand,
    GitRemoteSetUrlCommand,
    GitRepoPullCommand,
    GitStatusSummary,
    GitSubmoduleStatus,
    GitSubmoduleUpdateCommand,
    GitTagInfo,
    GitWorktreeAddCommand,
    GitWorktreeRemoveCommand,
    _normalize_config_key,
)
from reemote.modules.go.go import (
    GoBuildCommand,
    GoBuildInfo,
    GoCleanCommand,
    GoEnvSetCommand,
    GoEnvUnsetCommand,
    GoInstallCommand,
    GoModInfo,
    GoRemoveCommand,
    GoVersionInfo,
    _go_split_spec,
)
from reemote.modules.go.go import _is_version_glob as _is_go_version_glob
from reemote.modules.go.go import _pin_satisfied_by as _go_pin_satisfied_by
from reemote.modules.gpg.gpg import (
    GpgDearmorCommand,
    GpgDeleteKeyCommand,
    GpgExportCommand,
    GpgGenKeyCommand,
    GpgImportCommand,
    GpgImportUploadCommand,
    GpgKeyDeleteKeysCommand,
    GpgKeyEmptyCleanupCommand,
    GpgKeyInfo,
    GpgKeyInstallCommand,
    GpgKeyMetadata,
    GpgKeyRemoveCommand,
    GpgKeyring,
    GpgKeyTrust,
    GpgKeyUploadCommand,
    GpgRefreshKeysCommand,
    GpgTrustCommand,
    GpgVerification,
)
from reemote.modules.hardware.hardware import (
    BlockDevice,
    DefaultIpv4AddressInfo,
    DiskStat,
    LsBlkNode,
    NetworkDevice,
)
from reemote.modules.incus.incus import (
    IncusInitCommand,
    IncusInstance,
    IncusLaunchCommand,
    IncusNetwork,
    IncusNetworkCreateCommand,
    IncusProfile,
    IncusProfileCreateCommand,
    IncusProfileDeviceAddCommand,
    IncusProfileDeviceSetCommand,
    IncusSetCommand,
    IncusStateCommand,
    IncusStorageCreateCommand,
    IncusStoragePool,
)
from reemote.modules.iptables.iptables import (
    _PROTOCOL_MATCH_MODULE,
    IpSet,
    IpsetCreateCommand,
    IpsetDestroyCommand,
    IpsetEntryCommand,
    IptablesChainCommand,
    IptablesFlushCommand,
    IptablesOrderedRule,
    IptablesPolicyCommand,
    IptablesRestoreCommand,
    IptablesRule,
    IptablesRuleCommand,
    IptablesSaveCommand,
    IptablesZeroCommand,
    _normalize_host,
    _parse_iptables_rule,
)
from reemote.modules.logrotate.logrotate import (
    LogrotateInstallCommand,
    LogrotateRemoveCommand,
    LogrotateRotateCommand,
    LogrotateServiceCommand,
    LogrotateUploadCommand,
    LogrotateValidateCommand,
)
from reemote.modules.lxc.lxc import (
    LxcCommand,
    LxcConfigInstallCommand,
    LxcConfigUploadCommand,
    _parse_config,
    _transform_config,
)
from reemote.modules.lxd.lxd import (
    LxdContainer,
    LxdCopyCommand,
    LxdDeleteCommand,
    LxdDeviceCommand,
    LxdImage,
    LxdImageAlias,
    LxdImageAliasCommand,
    LxdImageCommand,
    LxdInstance,
    LxdInstanceStateData,
    LxdLaunchCommand,
    LxdNetwork,
    LxdNetworkCommand,
    LxdOperation,
    LxdOperationCancelCommand,
    LxdOperationWaitCommand,
    LxdProfile,
    LxdProfileAssignCommand,
    LxdProfileCommand,
    LxdProject,
    LxdProjectCommand,
    LxdRestoreCommand,
    LxdServerInfoData,
    LxdServerResourcesData,
    LxdSetCommand,
    LxdSnapshot,
    LxdSnapshotCommand,
    LxdStateCommand,
    LxdStoragePool,
    LxdStoragePoolCommand,
    LxdStorageVolume,
    LxdStorageVolumeCommand,
    _config_pairs,
)
from reemote.modules.mysql.mysql import (
    MysqlBinaryLog,
    MysqlColumn,
    MysqlConnection,
    MysqlDatabase,
    MysqlDatabaseCommand,
    MysqlDumpCommand,
    MysqlEngine,
    MysqlIndex,
    MysqlIndexCommand,
    MysqlKillCommand,
    MysqlLoadCommand,
    MysqlOptimizeCommand,
    MysqlPlugin,
    MysqlPluginCommand,
    MysqlPrivilegesCommand,
    MysqlReplicaCommand,
    MysqlReplicaStatus,
    MysqlRoleCommand,
    MysqlSqlCommand,
    MysqlTable,
    MysqlTableCommand,
    MysqlUser,
    MysqlUserCommand,
    MysqlVariableCommand,
)
from reemote.modules.netplan.netplan import (
    NetplanApplyCommand,
    NetplanFileInstallCommand,
    NetplanFileRemoveCommand,
    NetplanFileUploadCommand,
    NetplanGenerateCommand,
)
from reemote.modules.nftables.nftables import (
    NftablesChainCommand,
    NftablesElementsCommand,
    NftablesRuleCommand,
    NftablesRulesetCommand,
    NftablesSetCommand,
    NftablesTableCommand,
    _empty_ruleset,
)
from reemote.modules.npm.npm import (
    NpmCiCommand,
    NpmInstallCommand,
    NpmPackageJsonCommand,
    NpmRemoveCommand,
    NpmUpdateCommand,
    _environment_key,
    _npm_split_spec,
)
from reemote.modules.npm.npm import _is_version_glob as _is_npm_version_glob
from reemote.modules.npm.npm import _pin_satisfied_by as _npm_pin_satisfied_by
from reemote.modules.openrc.openrc import (
    OpenrcConfigInstallCommand,
    OpenrcConfigUploadCommand,
    RcServiceCommand,
    RcUpdateCommand,
    RunlevelCommand,
)
from reemote.modules.pam_u2f.pam_u2f import (
    PamU2fFileInstallCommand,
    PamU2fFilePermissionsCommand,
    PamU2fFileUploadCommand,
    PamU2fInstallCommand,
)
from reemote.modules.pip.pip import (
    PipForceReinstallCommand,
    PipInstallCommand,
    PipRemoveCommand,
    PipRequirementsCommand,
    PipUpgradeCommand,
    PipVenvCreateCommand,
    PipVenvRemoveCommand,
    _normalize_name,
    _parse_requirement,
    _requirement_name,
    _requirement_satisfied_by,
    _split_pin,
)
from reemote.modules.pnpm.pnpm import (
    PnpmInstallCommand,
    PnpmProjectInstallCommand,
    PnpmProjectUpdateCommand,
    PnpmRemoveCommand,
    PnpmRunCommand,
    PnpmUpdateCommand,
    _pnpm_split_spec,
)
from reemote.modules.pnpm.pnpm import (
    _scope_key as _pnpm_scope_key,
)
from reemote.modules.podman.podman import (
    PodmanBuildCommand,
    PodmanComposeCommand,
    PodmanContainerCommand,
    PodmanContainerExecCommand,
    PodmanImageCommand,
    PodmanNetworkCommand,
    PodmanPruneCommand,
    PodmanVolumeCommand,
    _canonical_image_digest_reference,
    _canonical_image_reference,
    _image_exists,
)
from reemote.modules.postgresql.postgresql import (
    _PRIVILEGE_ALIASES,
    PostgresqlConnection,
    PostgresqlDatabase,
    PostgresqlDatabaseCommand,
    PostgresqlDefaultPrivilege,
    PostgresqlDefaultPrivilegeCommand,
    PostgresqlDumpCommand,
    PostgresqlExtension,
    PostgresqlExtensionCommand,
    PostgresqlIndex,
    PostgresqlIndexCommand,
    PostgresqlLoadCommand,
    PostgresqlMembershipCommand,
    PostgresqlPrivilege,
    PostgresqlPrivilegeCommand,
    PostgresqlPublication,
    PostgresqlPublicationCommand,
    PostgresqlReplicationClient,
    PostgresqlRole,
    PostgresqlRoleCommand,
    PostgresqlRoleMembership,
    PostgresqlSchema,
    PostgresqlSchemaCommand,
    PostgresqlSetting,
    PostgresqlSettingCommand,
    PostgresqlSqlCommand,
    PostgresqlSubscription,
    PostgresqlSubscriptionCommand,
    PostgresqlTable,
    PostgresqlTablespace,
    PostgresqlTablespaceCommand,
    _normalize_object,
)
from reemote.modules.qm.qm import (
    _DRIVE_NAME,
    QemuCommand,
    QemuVm,
    _drive_size,
    _drive_size_set,
    _format_size,
    _parse_size,
)
from reemote.modules.quadlet.quadlet import (
    QUADLET_SUFFIXES,
    QuadletDirectoryCommand,
    QuadletFileInstallCommand,
    QuadletFileRemoveCommand,
    QuadletFileUploadCommand,
    QuadletGeneratedUnit,
    QuadletRemoveTreeCommand,
    QuadletSystemctlCommand,
    QuadletValidateCommand,
    _ensure_mode_int,
    _generated_service_name,
)
from reemote.modules.ruff.ruff import (
    RuffFormatCommand,
    RuffInstallCommand,
    RuffLintCommand,
    _has_applicable_fix,
)
from reemote.modules.rustup.rustup import (
    RustupComponentAddCommand,
    RustupComponentRemoveCommand,
    RustupDefaultCommand,
    RustupTargetAddCommand,
    RustupTargetRemoveCommand,
    RustupToolchainInstallCommand,
    RustupToolchainRemoveCommand,
    _toolchain_matches,
)
from reemote.modules.selinux.selinux import (
    AUTORELABEL_PATH,
    AutorelabelCommand,
    ChconCommand,
    GrubbyCommand,
    ModeInfo,
    Module,
    RestoreconCommand,
    SeContext,
    SelinuxConfigInstallCommand,
    SelinuxConfigUploadCommand,
    SeLogin,
    SemanageFcontextCommand,
    SemanageLoginCommand,
    SemanagePermissiveCommand,
    SemanagePortCommand,
    SemoduleEnableCommand,
    SemoduleInstallCommand,
    SemoduleRemoveCommand,
    SetenforceCommand,
    SetseboolCommand,
    SeUser,
)
from reemote.modules.server.server import (
    AuthorizedKeys,
    AuthorizedKeysInstallCommand,
    AuthorizedKeysUploadCommand,
    ChPasswdCommand,
    EtcHostsInstallCommand,
    EtcHostsUploadCommand,
    FstabInstallCommand,
    FstabUploadCommand,
    GroupAddCommand,
    GroupDelCommand,
    GroupEntry,
    GroupMemberAddCommand,
    GroupMemberDelCommand,
    GroupModCommand,
    HttpEndpoint,
    HttpEndpointInfo,
    KillCommand,
    LocaleGenCommand,
    LocaleInstallCommand,
    LocaleUploadCommand,
    ModprobeCommand,
    MountCommand,
    Port,
    PortInfo,
    PythonVersionInfo,
    SecurityLimitInstallCommand,
    SecurityLimitUploadCommand,
    SetHostnameCommand,
    SetTimezoneCommand,
    SshKeyPairGenerateCommand,
    TcpEndpoint,
    TcpEndpointInfo,
    UserAddCommand,
    UserDelCommand,
    UserModCommand,
    WaitForFactCommand,
    _HomeChownCommand,
    _HomeMkdirCommand,
    _KeysChmodCommand,
    _KeysTouchCommand,
)
from reemote.modules.snap.snap import (
    SnapInstallCommand,
    SnapOptionsSetCommand,
    SnapPackageInfo,
    SnapRefreshCommand,
    SnapRemoveCommand,
)
from reemote.modules.step_ca.step_ca import (
    StepCaCertMetadata,
    StepCaInitCommand,
    StepDirectoryCommand,
    StepGroupAddCommand,
    StepInstallBinariesCommand,
    StepPasswordModeCommand,
    StepProvisionerAddCommand,
    StepServiceCommand,
    StepUnitInstallCommand,
    StepUserAddCommand,
    StepUserModifyCommand,
)
from reemote.modules.sysctl.sysctl import (
    Sysctl,
    SysctlFileInstallCommand,
    SysctlFileRemoveCommand,
    SysctlFileUploadCommand,
    SysctlReloadCommand,
    SysctlSetCommand,
    _parse_conf,
)
from reemote.modules.sysctl_d.sysctl_d import (
    SysctlDFileInstallCommand,
    SysctlDFileRemoveCommand,
    SysctlDFileUploadCommand,
    SysctlDReloadCommand,
)
from reemote.modules.sysctl_d.sysctl_d import (
    _parse_conf as _parse_sysctl_d_conf,
)
from reemote.modules.systemd.systemd import (
    _UNIT_LOAD_ROOTS,
    _UNIT_SUFFIXES,
    _USER_UNIT_LOAD_ROOTS,
    SystemctlCommand,
    SystemdFailedUnit,
    SystemdFileInstallCommand,
    SystemdFileRemoveCommand,
    SystemdFileUploadCommand,
    SystemdServiceState,
    SystemdSysusersCommand,
    SystemdTimer,
    SystemdTmpfilesCommand,
    SystemdUnitFile,
    _ReloadReport,
)
from reemote.modules.systemd_journald.systemd_journald import (
    JournaldConfigInstallCommand,
    JournaldConfigRemoveCommand,
    JournaldConfigUploadCommand,
    JournaldDirectoryCommand,
    JournaldMaintenanceCommand,
    JournaldRestartCommand,
)
from reemote.modules.systemd_networkd.systemd_networkd import (
    NetworkctlCommand,
    NetworkdFileInstallCommand,
    NetworkdFileRemoveCommand,
    NetworkdFileUploadCommand,
    NetworkdLinkInfo,
)
from reemote.modules.tailscale.tailscale import (
    TailscaleAuthenticateCommand,
    TailscaleAuthUploadCommand,
    TailscaleConnectionCommand,
    TailscaleSetCommand,
)
from reemote.modules.ufw.ufw import (
    UfwDefaultPolicyCommand,
    UfwLoggingCommand,
    UfwResetCommand,
    UfwRule,
    UfwRuleCommand,
    UfwStateCommand,
    UfwStatusInfo,
    _command_rule_key,
    _is_v6,
    _rule_key,
)
from reemote.modules.uv.uv import (
    AvailablePythonInfo,
    PythonInfo,
    ToolInfo,
    UvPipInstallCommand,
    UvPipRemoveCommand,
    UvPipRequirementsCommand,
    UvPipUpgradeCommand,
    UvPythonInstallCommand,
    UvPythonRemoveCommand,
    UvToolInstallCommand,
    UvToolRemoveCommand,
    UvToolUpdateShellCommand,
    UvToolUpgradeAllCommand,
    UvToolUpgradeCommand,
    UvVenvCreateCommand,
    UvVenvRemoveCommand,
    _version_requested_matches,
)
from reemote.modules.uv.uv import (
    # Aliased because ``_is_version_glob``/``_pin_satisfied_by`` are already
    # bound from ``pip`` above (the F811 collision the apk/dnf imports avoided).
    _is_version_glob as _is_uv_version_glob,
)
from reemote.modules.uv.uv import (
    _pin_satisfied_by as _uv_pin_satisfied_by,
)
from reemote.modules.wireguard.wireguard import (
    _PRIVATE_KEY_PLACEHOLDER,
    WireguardConfigInstallCommand,
    WireguardConfigRemoveCommand,
    WireguardConfigUploadCommand,
    WireguardForwardingCommand,
    WireguardInstallCommand,
    WireguardKeypairCommand,
    WireguardMetadataCommand,
    WireguardPeerInfo,
    WireguardServiceCommand,
    WireguardSyncPeersCommand,
    _config_path,
    _key_path,
    _parse_config_peers,
    _unit,
)
from reemote.modules.zfs.zfs import ZfsDatasetCommand, ZfsSnapshotCommand


class UnseededShellResult(Exception):
    """A simulated host was asked to run an action shell with no seeded answer.

    ``SimulatedHost._run_shell`` answers ``gather_action``'s ``Shell`` and
    ``Script`` gathers from ``shell_results``, keyed by the exact shell
    string. A command absent from that map raises this hard error -- never
    a silent success -- so a new action read cannot pass unseeded. The shell
    that reached the seam is in the message and recorded in ``ran_shells``;
    seeding ``host.shell_results[shell]`` with a
    ``{exit_status, stdout, stderr}`` record makes the gather pass.
    """


#: The host triple the simulation appends to an installed toolchain alias,
#: mirroring the fully-qualified name ``rustup toolchain list`` prints on a
#: real x86_64 machine (``rustup toolchain install stable`` creates
#: ``stable-x86_64-unknown-linux-gnu``), so the ``rustup_toolchains`` store
#: holds qualified keys and a ``rustup.toolchains`` deploy converges through
#: the same alias resolution the operation applies instead of masking it.
_RUSTUP_HOST_TRIPLE = "x86_64-unknown-linux-gnu"


def _qualify_rustup_toolchain(name: str) -> str:
    """Model rustup expanding a toolchain alias to its installed triple name.

    A bare or dated alias (``stable``, ``nightly-2026-05-01``) gains the
    simulated host triple; a name already carrying the triple stays whole.
    """
    if name.endswith("-" + _RUSTUP_HOST_TRIPLE):
        return name
    return f"{name}-{_RUSTUP_HOST_TRIPLE}"


def _select_rustup_toolchain(name: str, keys: Iterable[str]) -> str | None:
    """The store key a rustup alias selects, through the operation's own rule.

    Reuses ``rustup.rustup._toolchain_matches`` (the shared-lookup-table
    rule) so the install/default/removal mutators can never resolve an
    alias differently than ``rustup.toolchains`` compares it.
    """
    return next((key for key in keys if _toolchain_matches(name, key)), None)


#: The guest config keys a ``qm clone`` does not carry over. ``digest`` never
#: reaches ``qm config`` at all, ``parent``/``snaptime``/``vmstate`` describe the
#: source's snapshot tree (which a full clone leaves behind), ``lock`` records
#: the task running against the *source* and ``template`` is cleared because the
#: clone is an ordinary guest -- ``clone_vm`` drops exactly these, so a cloned
#: row converges like the real one.
_QEMU_CLONE_DROPPED = frozenset(
    {"digest", "lock", "parent", "snaptime", "template", "vmstate"}
)


@dataclass
class SimulatedHost(Host):
    """In-memory stand-in for a real machine.

    Inherits the inventory fields from ``Host`` and adds the state facts
    read and ``execute_command`` mutates, plus the ``_run_shell`` action
    transport ``gather_action``'s ``Shell``/``Script`` gathers ride
    (answered from ``shell_results``, recorded in ``ran_shells``). Only ever
    constructed by tests/examples (injected via ``run``'s ``host_factory``),
    never by the library itself. ``ZfsPools`` reads ``zfs_pools``;
    ``ZfsDatasets`` and its ``ZfsFilesystems``/``ZfsSnapshots``/``ZfsVolumes``
    projections share ``zfs_datasets``; ``zfs.dataset``/``snapshot``/``volume``/
    ``filesystem`` mutate that dataset store through their command descriptors,
    including clone origins and opt-in dependent destruction. The host-side
    downloader behind ``files.download`` reads ``url_bodies`` -- the bytes the
    target's own ``curl``/``wget`` would receive -- through
    ``download_to_path``/``verify_checksum``, the mutations its two descriptors
    drive.
    """

    # Installed dnf packages -- the state store the fact reads, kept as the
    # installed-name -> version list the mutators edit (e.g. ``nginx`` ->
    # ``[""]`` for an unpinned install, ``["1.24.0-1.el9"]`` for a pinned or
    # ``.rpm`` one), which ``DnfPackages.process`` projects into the sorted
    # ``DnfPackageInfo`` entries it returns (the ``apt_packages`` precedent).
    packages: dict[str, list[str]] = field(default_factory=dict)
    # Pending dnf upgrades (the ``DnfPackageUpgrade`` rows ``DnfUpgradable``
    # returns), kept separately because installed versions alone cannot name
    # the candidate side of a jump. Defaults to [] (fully up to date); package
    # installs and updates apply candidates and retire the matching rows so a
    # second apply observes the same convergence a real host would.
    dnf_upgradable: list[DnfPackageUpgrade] = field(default_factory=list)
    # Symlink path -> target: the store the cheap ``FileLink`` readlink
    # probe answers from, maintained by ``make_link``/``remove_link``.
    links: dict[str, str] = field(default_factory=dict)  # path -> target
    # Pairs of paths naming one and the same inode, backing ``SameFile``
    # (the hard-link half of ``files.link``'s idempotence): ``ln`` without
    # ``-s`` records the ``(link path, target)`` pair and a test can seed
    # pairs directly. The ``test -ef`` operator is symmetric, so the fact
    # looks a pair up in either order.
    same_files: set[tuple[str, str]] = field(default_factory=set)
    existing_files: set[str] = field(default_factory=set)
    # Remote path -> the content bytes the simulated remote filesystem holds
    # there. This single store backs both transfer directions: ``RemoteFileSha1``
    # derives its digest from it, ``FileContents`` decodes its text back out,
    # a simulated ``files.put`` writes the source
    # stream's bytes into it, and a simulated ``files.get`` reads them back out
    # into the destination stream. The ``dnf.key``/``dnf.repo``/``apt.key``/
    # ``apt.sources_file``/``gpg.key``/``gpg.import_key``/``files.install``/
    # ``server.user_authorized_keys``/``server.etc_hosts``/``server.fstab``/
    # ``server.locale``/
    # ``server.security_limit``/
    # ``openrc.config``/``selinux.config``
    # spool uploads land
    # here too:
    # ``import_key``/``install_repo_file``/``install_apt_key``/
    # ``install_apt_sources_file``/``install_gpg_key``/``import_gpg_key``/
    # ``install_file``/``install_authorized_keys_file``/``install_etc_hosts_file``/
    # ``install_fstab_file``/
    # ``install_locale_gen_file``/``install_security_limits_file``/
    # ``install_openrc_config_file``/
    # ``install_selinux_config_file`` pop
    # the spool entry, and
    # the install mutators store the content bytes back at their dest path
    # (``dearmor_gpg_key`` copies between two remote paths in the same store,
    # ``export_gpg_key`` writes a placeholder export file into it).
    # Storing content (not just a hash) is what
    # lets a put then a get of the same path round-trip, and what makes a repeat
    # transfer a no-op: execute_command mutates it, and the next step's fresh
    # fact cache sees the mutation.
    remote_files: dict[str, bytes] = field(default_factory=dict)
    # The invoking user's whole crontab table as raw text, backing the
    # ``crontab.Crontab`` fact (its default ``""`` is a user with no crontab,
    # like empty ``crontab -l`` output). ``crontab.crontab`` spools the edited
    # text into ``remote_files`` (a ``CrontabUploadCommand``) and its
    # ``CrontabInstallCommand`` mutator ``install_crontab`` pops that spool and
    # stores its text here (or in ``elevated_crontab_text`` for an elevated
    # request), so a repeat with the entry already in state is a
    # no-op -- the whole-table model of ``sysctl``'s content seams.
    crontab_text: str = ""
    # The table an *elevated* request manages (``crontab`` as root, or as the
    # inventory run-as user) -- the store ``Crontab.process`` reads when the
    # read carries a ``sudo``/``su``/``doas`` flag and ``install_crontab`` writes
    # when the install does (issue #86). The simulator models two identities, the
    # login user and the elevated target, because *which* user the escalation
    # names is inventory data the simulation does not resolve; a test that wants a
    # specific run-as table seeds this store. Its default ``""`` is root with no
    # crontab, the state a fresh host reports for ``sudo crontab -l``.
    elevated_crontab_text: str = ""
    # Archive path -> the member names a simulated extraction materializes,
    # backing the ``UnarchiveCommand`` seam of ``files.unarchive`` (no fact
    # reads it directly). A test seeds the archive's listing -- relative
    # member names, a trailing ``/`` marking a directory -- because the
    # simulation models no tar/zip parser; ``extract_archive`` then writes
    # each member into the shared filesystem seams (``existing_files`` plus
    # ``file_stats`` for a file, ``directory_stats`` plus ``existing_files``
    # for a directory), so a ``creates`` gate reading ``FileExists`` sees the
    # extracted tree and a second run is a no-op. An unseeded archive
    # extracts nothing.
    archive_members: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # URL -> the body the target's own ``curl``/``wget`` would receive, backing
    # the ``HostDownloadCommand`` seam of ``files.download`` (no fact reads it).
    # This is the *target's* egress store, not a file store: it describes what
    # the machine can reach over the network, which is what separates the
    # host-side download from ``files.download_url``'s control-side fetch.
    # Defaults to {} -- a simulated machine with no egress -- so a download of
    # an unseeded URL fails at apply exactly as a ``404`` does (``CommandError``
    # from ``send_command``'s fail-fast), and a test seeds only the URLs it
    # wants a body for. ``download_to_path`` writes the body into
    # ``remote_files`` at the spool path; ``verify_checksum`` hashes it there.
    url_bodies: dict[str, bytes] = field(default_factory=dict)
    # Spool paths whose ``files.install`` validation is simulated to fail: the
    # ``InstallValidateCommand`` case raises ``CommandError`` for a spool named
    # here, so a test can drive the abort path and prove a failed ``validate``
    # stops the install and leaves the destination untouched (the real
    # command's non-zero exit does the same through ``send_command``'s
    # fail-fast). Empty by default -- validation passes, as a correct config
    # would, and the simulation models no config parser to run for real.
    fail_validate: set[str] = field(default_factory=set)
    # Configured dnf repositories (the ``DnfRepository`` entries
    # ``DnfRepositories`` returns -- repoid/name, the source filename and the
    # open-ended config options in an ``options`` sub-dict).
    repositories: list[DnfRepository] = field(default_factory=list)
    # Runtime repository list (``dnf repolist --all``), backing ``DnfRepoList``:
    # each entry is a ``DnfRepoListEntry`` dict ({repoid, name, status}).
    repo_list: list[DnfRepoListEntry] = field(default_factory=list)
    # Enabled/installed dnf modules -- name -> stream state stores that
    # ``DnfEnabledModules``/``DnfInstalledModules`` project into sorted
    # ``DnfModule`` entries; ``enable_module`` mutates the enabled store.
    enabled_modules: dict[str, str] = field(default_factory=dict)  # name -> stream
    # Disabled dnf module names -- the state store ``DnfDisabledModules``
    # projects into ``DnfModule`` entries with stream "" (a simulated
    # ``dnf module disable`` names no stream; the real listing's [x] rows
    # always carry one). ``enable_module``/``disable_module`` mutate it.
    disabled_modules: list[str] = field(default_factory=list)  # disabled module names
    installed_modules: dict[str, str] = field(default_factory=dict)  # name -> stream
    # Installed/available package-group names (``dnf group list``), backing
    # ``DnfGroups``/``DnfAvailableGroups`` -- name stores the facts project
    # into sorted ``DnfGroup`` entries, and ``dnf.group`` mutates them:
    # ``install_dnf_group`` moves a name out of ``available_groups`` into
    # ``installed_groups``, ``remove_dnf_group``/``mark_remove_dnf_group`` move it
    # back, so a repeat request reads as already converged. Named with the
    # plural ``_groups`` suffix so the dnf package-group stores stay clear of
    # the host-side inventory classifiers.
    installed_groups: set[str] = field(default_factory=set)
    available_groups: set[str] = field(default_factory=set)
    # Which packages a group brings in (group name -> package names), the seam
    # that makes dnf 4's two removal verbs observable: ``remove_dnf_group`` erases
    # these names from ``packages`` the way ``dnf group remove`` does, while
    # ``mark_remove_dnf_group`` leaves them installed. Seed it next to
    # ``packages`` when a test needs the difference; unset means the group carries
    # no modelled members, and every group verb then only moves the record.
    group_packages: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # ``.rpm`` files present on the host (path -> ``RpmPackageInfo``) and the
    # packages installed from them (name -> version), backing ``RpmPackage``.
    # ``dnf.rpm`` installs the file's package: ``install_rpm`` copies the file's
    # name/version into ``rpm_packages`` (and the name/version into
    # ``packages``), so a repeat is a no-op and a removal (``present=False``)
    # clears both.
    rpm_files: dict[str, RpmPackageInfo] = field(default_factory=dict)
    rpm_packages: dict[str, str] = field(default_factory=dict)
    # Capability rows (the ``RpmProvide`` dicts -- capability, provider name
    # and ``VERSION-RELEASE`` -- that ``RpmProvides`` projects), backing
    # ``dnf.packages``' virtual-provides fallback (issue #76): a distro
    # subpackage that was renamed and survives only as a ``Provides:`` value
    # (EPEL9's ``clamav-update``, carried by ``clamav-freshclam``) never
    # appears in ``packages``, so only this store can settle such a request.
    # Defaults to [] -- nothing resolves, which keeps every existing test's
    # names-only behaviour. A test seeds rows whose provider IS in
    # ``packages``, because the fact drops a row whose provider is not
    # installed (``rpm --whatprovides`` only ever answers with an installed
    # package) -- the same rule that makes a virtual ``absent`` request
    # converge once ``remove_packages`` drops the provider.
    rpm_provides: list[RpmProvide] = field(default_factory=list)
    # GPG key content imported via ``dnf.key`` (the raw bytes of each imported
    # key). The import direction is non-idempotent and reads no fact, so
    # nothing in the library reads this back; it exists so a test can observe
    # that the simulated ``rpm --import`` ran. ``import_key`` fills it and
    # clears the ``/tmp`` spool entry the paired ``DnfKeyUploadCommand`` wrote
    # into ``remote_files``.
    imported_keys: set[bytes] = field(default_factory=set)
    # GPG keys imported into the rpm keyring (the ``RpmGpgKey`` entries --
    # keyid/release/summary of each ``gpg-pubkey`` pseudo-package --
    # ``RpmGpgKeys`` returns), backing ``dnf.key``'s ``present=False``
    # idempotence. Kept separate from ``imported_keys`` (raw key bytes, an
    # observation-only store) because the fact reports rpmdb metadata, not
    # key material. Defaults to [] -- a simulated machine with no imported
    # keys. A test seeds it directly with realistic keyids;
    # ``import_key`` also appends a stub entry derived from the content hash
    # (the ``import_gpg_key`` precedent -- the simulation models no OpenPGP
    # parsing, so the stub keyid is stable across phases but not the real
    # key's id), and ``remove_rpm_gpg_key`` (the simulated ``rpm -e``)
    # drops the named entry.
    rpm_gpg_keys: list[RpmGpgKey] = field(default_factory=list)
    caddy_version: str = ""
    # Validation results keyed by config path, backing CaddyConfigValidation.
    # The empty dict is non-None so simulated reads never reach real transport;
    # an unseeded path projects to a failed validation with a useful error.
    caddy_config_validations: dict[str, CaddyConfigValidation] = field(
        default_factory=dict
    )
    # Simulated systemd: full unit name (``httpd.service``) -> its ActiveState
    # string (``active``/``inactive``/...), backing ``SystemdServiceState``;
    # and the set of unit names enabled on boot, backing
    # ``SystemdServiceEnabled``. A unit absent from ``services`` reads as
    # None (as the fact reports when systemd answers nothing).
    services: dict[str, str] = field(default_factory=dict)
    enabled_services: set[str] = field(default_factory=set)
    # Simulated OpenRC: runlevel -> service -> raw state word
    # (``started``/``stopped``/``crashed``/...), backing ``OpenrcServices``
    # (the raw words) and ``OpenrcStatus`` (projected to the running bool,
    # only ``started`` reads True) -- one lossless store for both facts,
    # keyed by runlevel because ``rc-status <runlevel>`` lists the services
    # assigned to that runlevel. An unknown runlevel reads as {}.
    # ``set_openrc_service_state`` (the simulated ``rc-service``) and the
    # ``rc-update add``/``del`` mutators maintain it alongside
    # ``openrc_runlevels``.
    openrc_service_states: dict[str, dict[str, str]] = field(default_factory=dict)
    # Simulated OpenRC runlevel assignments: runlevel -> assigned names
    # (service names, plus stacked runlevel names -- a stacked runlevel is
    # a symlink inside its target's directory), backing ``OpenrcRunlevels``
    # (the raw mapping) and ``OpenrcEnabled`` (projected to per-runlevel
    # membership bools; a service assigned to no runlevel is absent from
    # the projection, so consumers read ``.get(service, False)``).
    # ``enable_openrc_service``/``disable_openrc_service`` (the simulated
    # ``rc-update add``/``del``), ``stack_openrc_runlevel``/
    # ``unstack_openrc_runlevel`` (``rc-update -s``) and
    # ``create_openrc_runlevel``/``remove_openrc_runlevel`` (the runlevel
    # directory commands) maintain it.
    openrc_runlevels: dict[str, list[str]] = field(default_factory=dict)
    # The installed OpenRC release (``OpenrcVersion``), e.g. ``"0.54.1"``.
    # The empty-string default projects to None -- a simulated host
    # without OpenRC -- because None itself is the seam-absent sentinel
    # the fact's getattr check relies on. A read-only seam: no operation
    # installs or upgrades OpenRC itself, so a test seeds it directly.
    openrc_version: str = ""
    # Orphan apk packages (the sorted, de-duplicated ``ApkPackageVersion``
    # dicts -- name and version-and-release -- ``ApkAutoremovablePackages`` returns,
    # the packages ``apk add --purge`` would drop because nothing in
    # ``/etc/apk/world`` reaches them any more), backing ``ApkAutoremovablePackages``.
    # Kept separate from ``apk_packages`` (the installed-name -> versions state
    # store) because the
    # ``apk list --installed`` rows that seam models cannot tell an orphan from
    # a package still reachable from the world, and from
    # ``apk_explicit_packages`` (the world entries) because a world entry is by
    # definition NOT an orphan. Named with the apk_ prefix (like
    # ``apk_packages``) so the apk-side state never mixes with the apt/dnf-
    # side stores -- in particular with ``apt_autoremovable``, the sibling
    # apt-side seam this one mirrors in role.
    # Defaults
    # to [] -- a simulated machine with nothing a purge would remove, like the
    # fact's answer for a simulation with no ``(N/M) Purging`` rows. A test
    # seeds it directly; ``autoremove_apk_packages`` (the simulated
    # ``apk.autoremove``) clears it and pops the names from ``apk_packages``.
    apk_autoremovable: list[ApkPackageVersion] = field(default_factory=list)
    # Explicitly installed (world) apk packages (the sorted, de-duplicated
    # ``ApkPackageVersion`` dicts -- the bare name plus each line's version
    # constraint as the ``version``, ``""`` for a bare name, with the
    # ``@tag`` selector already dropped -- that
    # ``ApkExplicitPackages`` returns), backing
    # ``ApkExplicitPackages``. Kept separate from ``apk_packages`` (the
    # installed-name -> versions state store) because the ``apk list
    # --installed`` rows that seam models
    # cannot tell a package the operator asked for from a dependency.
    # Named with the apk_ prefix (like ``apk_packages``) so the apk-side
    # state never mixes with the apt/dnf-side stores. Defaults to [] -- a
    # simulated machine whose ``/etc/apk/world`` holds nothing, like the
    # fact's answer for a missing or empty file. A test seeds it directly;
    # ``add_apk_virtual``/``remove_apk_virtual`` (the simulated
    # ``apk.virtual``) insert/drop the virtual group's tag as an
    # unconstrained entry, keeping the list sorted and de-duplicated as the
    # world file's parsed entries read.
    apk_explicit_packages: list[ApkPackageVersion] = field(default_factory=list)
    # Held (version-pinned) apk packages (the list of ``ApkPackageVersion``
    # entries ``ApkHeldPackages`` returns -- each the bare name and its
    # version constraint as the ``version`` (e.g. ``curl`` pinned
    # ``=8.14.0-r0``), the ``@tag`` selector dropped), backing
    # ``ApkHeldPackages``. Kept separate from ``apk_explicit_packages`` (the
    # world entries) because that list reports every world line, held or
    # not, and from ``apk_packages`` (the installed-name -> versions
    # state store)
    # because the ``apk list --installed`` rows that seam models never show
    # the world's version pins. Named with the apk_ prefix (like
    # ``apk_packages``) so the apk-side state never mixes with the apt/dnf-
    # side stores. Defaults to [] -- a simulated machine whose
    # ``/etc/apk/world`` pins nothing, like the fact's answer for a missing
    # or empty file. A test seeds it directly; ``hold_apk_packages``/
    # ``unhold_apk_packages`` (the simulated ``apk.hold``) append/remove the
    # entries as the corresponding apk commands would, the ``@tag`` selector
    # always dropped because the hold command the simulation models never
    # writes one.
    apk_held_packages: list[ApkPackageVersion] = field(default_factory=list)
    # Installed apk packages -- the state store the fact reads, kept as the
    # installed-name -> sorted version-and-release list the mutators edit
    # (e.g. ``musl`` -> ``["1.1.22-r3"]``), which ``ApkInstalledPackages.process``
    # projects into the sorted ``ApkPackageVersion`` entries it returns, one
    # per name-and-version pair. Named
    # distinctly from ``packages`` (the name -> versions store
    # ``DnfPackages`` reads) and ``apt_packages`` (name -> versions) so the
    # dnf-, apt- and apk-side state never mix. Defaults to {} -- a simulated
    # Alpine machine with no installed packages listed, so the fact answers
    # ``[]``. A test seeds it directly;
    # ``install_apk_packages`` and ``remove_apk_packages`` (the simulated
    # ``apk.packages``) mutate it as the corresponding apk commands would.
    apk_packages: dict[str, list[str]] = field(default_factory=dict)
    # Installed virtual ``p:`` provide rows (``_ApkProvide`` dicts with
    # ``capability``, provider ``name`` and provide ``version`` or ``""``),
    # backing ``apk.packages``' virtual-provides check. A read-only seam a test
    # seeds directly (like ``apt_provides``); defaults to ``[]`` (no virtual
    # capabilities beyond the real package names in ``apk_packages``).
    apk_provides: list[dict[str, str]] = field(default_factory=list)
    # Pending whole-system upgrade actions (the ``ApkPackageUpgrade`` entries
    # ``ApkUpgradable`` returns), backing the public fact and ``apk.upgrade``'s
    # gate. Defaults to [] -- a simulated machine with no pending work, like
    # the fact's answer for a complete simulation with no action rows. A test
    # seeds pending actions directly or None for an unparseable simulation;
    # ``system_upgrade_apk_packages`` applies the plan to ``apk_packages`` and
    # clears it after the command runs.
    apk_upgradable: list[ApkPackageUpgrade] | None = field(default_factory=list)
    # Configured apk repositories (the list of ``ApkRepository`` dicts
    # ``ApkRepositories`` returns -- a ``url`` and its ``tag``, the empty
    # string for an untagged line), backing ``ApkRepositories``. Named with
    # the apk_ prefix (like ``apk_packages``) to stay distinct from
    # ``repositories`` (the dnf-side ``DnfRepositories`` store) so the two
    # never mix. Defaults to [] -- a
    # simulated machine with no ``/etc/apk/repositories`` entries, like the
    # fact's answer for a missing or empty file. A test seeds it directly;
    # ``install_apk_repo_file`` (the simulated ``apk.repository`` install)
    # refreshes it from the installed file's content -- dropping the entries the
    # previous text parsed into and appending the new text's -- so a repeat is a
    # no-op, keeping the ``remote_files`` content at the path in sync.
    apk_repositories: list[ApkRepository] = field(default_factory=list)
    # Per-package detailed metadata (package name -> the ``ApkPackageInfo``
    # dict ``ApkPackage`` returns -- name, version, description, url, license,
    # size, depends, provides), backing ``ApkPackage``. A name absent from the
    # mapping reads as None, like an absent package printing no ``apk info``
    # field header. Kept separate from ``apk_packages`` (the installed-name ->
    # versions state store) because the ``apk list --installed`` rows that seam
    # models report only
    # installed versions, never a package's dependencies, size or description.
    # Named with the apk_ prefix (like ``apk_packages``) so the apk-side state
    # never mixes with the apt/dnf-side stores. Defaults to {} -- a simulated
    # machine whose packages' detail has not been seeded. A read-only seam:
    # the namespace has no operations yet, so no ``execute_command`` mutator
    # maintains it and a test seeds it directly.
    apk_package_info: dict[str, ApkPackageInfo] = field(default_factory=dict)
    # Whether ``apt-get autoclean`` would delete cached archives, backing
    # ``AptAutocleanPending`` and ``apt.autoclean``'s idempotence gate.
    # Independent of ``apt_packages``: cached archives are not installed
    # package state. Defaults to False -- an already-clean simulated cache.
    # Both ``AptCleanCommand`` modes clear it after a successful cleanup.
    apt_autoclean_pending: bool = False
    # No-longer-needed apt packages (the sorted, de-duplicated
    # ``AptPackageInfo`` dicts -- name plus the single bracketed Remv
    # version as a one-element ``versions`` list --
    # ``AptAutoremovable`` returns, architecture-suffixed names like
    # ``libc6:i386`` included), backing ``AptAutoremovable``. Kept separate
    # from ``apt_packages`` (name -> versions) because the installed rows
    # cannot tell a legacy dependency from one still in use. Defaults to
    # [] -- a simulated machine with nothing an autoremove would remove,
    # like the fact's answer for a simulation with no Remv rows. A test
    # seeds it directly; ``auto_remove_apt_packages`` (the simulated
    # ``apt.auto_remove``) clears it and pops the entry names from
    # ``apt_packages``.
    apt_autoremovable: list[AptPackageInfo] = field(default_factory=list)
    # Packages in incomplete or inconsistent dpkg states (the
    # ``AptBrokenPackage`` entries ``AptBrokenPackages`` returns), kept
    # separate from ``apt_packages`` because installed rows alone do not show
    # configuration state. Defaults to [] -- a healthy simulated database.
    # The ``AptInstallFixCommand`` arm clears this after a simulated repair.
    apt_broken_packages: list[AptBrokenPackage] = field(default_factory=list)
    # Whether apt's dependency graph is broken, backing
    # ``AptBrokenDependencies``. Independent of ``apt_broken_packages``:
    # dependencies can be unsatisfied while every package state looks
    # installed. Defaults to False; ``AptInstallFixCommand`` clears it.
    apt_broken_dependencies: bool = False
    # Held apt packages (the sorted, de-duplicated ``AptPackageInfo``
    # entries ``AptHeldPackages`` returns -- name plus an empty
    # ``versions`` list, since ``apt-mark showhold`` prints no version,
    # architecture-suffixed
    # names like ``libc6:i386`` included), backing ``AptHeldPackages``. Kept
    # separate
    # from ``apt_packages`` (name -> versions) because the hold state is
    # invisible in the ``apt list --installed`` rows that seam models.
    # Defaults to [] -- a simulated machine with nothing marked
    # ``apt-mark hold``, like the fact's answer for empty showhold output.
    # A test seeds it directly; ``hold_apt_packages``/``unhold_apt_packages``
    # (the simulated ``apt.mark``) add/drop entries, keeping the list sorted
    # and de-duplicated as ``apt-mark showhold`` output parses.
    apt_held_packages: list[AptPackageInfo] = field(default_factory=list)
    # The machine architecture (``uname -m``), backing ``Arch``. Defaults to
    # ``x86_64`` -- a real machine always answers ``uname -m`` with something.
    arch: str = "x86_64"
    # GPG keys available to APT (the list of ``AptKey`` dicts ``AptKeys``
    # returns -- id, validity, length, subkeys, fingerprint, uid_hash, uid),
    # backing ``AptKeys``. The seam holds the already-flattened answer the
    # fact produces after merging every keyring file, so the fact's
    # ``directories`` argument does not filter it. Defaults to [] -- a
    # simulated machine with no keyring files found, like the fact's
    # answer when the find sweep lists nothing. A read-only seam: no
    # ``execute_command`` mutator maintains it, so a test sets it directly.
    apt_keys: list[AptKey] = field(default_factory=list)
    # Installed apt packages -- the state store the fact reads, kept as the
    # name -> sorted version list the mutators edit (architecture-suffixed
    # names like ``libc6:i386`` included), which ``AptPackages.process``
    # projects into the sorted ``AptPackageInfo`` entries it returns. Named
    # distinctly
    # from ``packages`` (the name-only set ``DnfPackages`` reads) so the
    # dnf- and apt-side state never mix. Defaults to {} -- a simulated
    # machine with no installed packages listed, so the fact answers ``[]``.
    # A test seeds it directly;
    # ``install_deb``, ``install_apt_packages``, ``remove_apt_packages``,
    # ``upgrade_apt_packages``, ``dist_upgrade_apt_packages`` and
    # ``auto_remove_apt_packages`` mutate it as the corresponding
    # simulated apt commands would.
    apt_packages: dict[str, list[str]] = field(default_factory=dict)
    # Per-package ``apt-cache policy`` answers (package name -> the
    # ``AptPackagePolicy`` dict ``AptPolicy`` returns -- installed, candidate
    # and the parsed version table), backing ``AptPolicy``. A name absent
    # from the mapping reads as None, like an unknown package printing
    # nothing on stdout. Kept separate from ``apt_packages`` because the
    # candidate and repository origins are invisible in the ``apt list
    # --installed`` rows that seam models. Defaults to {} -- a simulated
    # machine where no package's policy has been seeded. A read-only seam:
    # no ``execute_command`` mutator maintains it, so a test sets it
    # directly.
    apt_policy: dict[str, AptPackagePolicy] = field(default_factory=dict)
    # Installed virtual ``Provides:`` rows (``_AptProvide`` dicts with
    # ``capability``, provider ``name`` and provide ``version`` or ``""``),
    # backing ``apt.packages``' virtual-provides check. A read-only seam a test
    # seeds directly (like ``apt_policy``); defaults to ``[]`` (no virtual
    # capabilities beyond the real package names in ``apt_packages``).
    apt_provides: list[dict[str, str]] = field(default_factory=list)
    # Simulated ``apt-get`` change counts (subcommand phrase -> the
    # ``AptSimulationDict`` dict ``SimulateOperationWillChange`` returns --
    # upgraded, newly_installed, removed, not_upgraded), backing
    # ``SimulateOperationWillChange``. A phrase absent from the mapping
    # reads as None, like a simulation printing no summary line (which
    # ``apt.dist_upgrade`` treats as "run the real command anyway").
    # Defaults to {} -- a simulated machine where no simulation has been
    # seeded. A test seeds it directly; ``dist_upgrade_apt_packages``,
    # ``upgrade_apt_packages`` and ``auto_remove_apt_packages`` zero the
    # matching entry as the real commands would leave nothing more to do.
    apt_simulations: dict[str, AptSimulationDict] = field(default_factory=dict)
    # Configured apt repositories (the list of ``AptSource`` dicts
    # ``AptSources`` returns -- type, url, distribution, components and
    # list-valued options, legacy .list and deb822 .sources entries already
    # merged and expanded), backing ``AptSources``. Defaults to [] -- a
    # simulated machine with no sources files, like the baseline's
    # ``default = list``. A test seeds it directly; ``add_ppa``/``remove_ppa``
    # (the simulated ``apt.ppa``) append/drop the PPA's Launchpad source and
    # ``install_apt_repo_file`` (the simulated ``apt.repo``) refreshes the
    # entries the installed file content parses into, so ``AptSources``
    # stays consistent across a simulated add/remove. The
    # ``apt.sources_file`` mutators (``install_apt_sources_file``/
    # ``remove_apt_sources_file``) replace/drop the entries their deb822
    # content parses into, keeping the seam consistent across a simulated
    # sources-file write/remove too.
    apt_sources: list[AptSource] = field(default_factory=list)
    # The mtime of apt's ``update-success-stamp`` file (a naive UTC
    # ``datetime``, the ``files.File`` convention), backing
    # ``AptUpdateStamp`` -- the freshness gate
    # ``apt.packages(update=True, cache_valid_time=N)`` and
    # ``apt.update(cache_valid_time=N)`` read. Kept separate from
    # ``file_stats`` (the generic ``files.File`` metadata store, keyed by
    # path) because reemote's apt namespace never reaches into another
    # module's fact seam -- the stamp lives here as its own single-value
    # field. Defaults to None -- a simulated machine that has never run
    # ``apt-get update``, like the fact's answer for a missing stamp file.
    # A test seeds it directly (typically ``datetime.now(UTC).replace
    # (tzinfo=None) - timedelta(seconds=N)`` to model an N-second-old
    # stamp); the ``AptUpdateCommand`` arm of ``execute_command`` refreshes
    # it to the *wall-clock* now, mirroring the real ``apt-get update``
    # touching the stamp on success so an end-to-end run's second apply
    # sees a fresh cache and skips.
    apt_update_stamp: datetime | None = None
    # Pending apt upgrades (the list of ``AptPackageUpgrade`` dicts
    # ``AptUpgradable`` returns -- name, installed and candidate versions,
    # architecture-suffixed names like ``libc6:i386`` included), backing
    # ``AptUpgradable``. Kept separate from ``apt_packages`` (name ->
    # installed versions) and ``apt_policy`` (one package's full policy)
    # because neither the installed rows nor a per-package policy query
    # names the whole set an upgrade would move. Defaults to [] -- a
    # simulated machine fully up to date, like the fact's answer for a
    # listing with no upgradable rows. A test seeds it directly;
    # ``dist_upgrade_apt_packages`` (the simulated ``apt.dist_upgrade``) and
    # ``upgrade_apt_packages`` (the simulated ``apt.upgrade`` /
    # ``apt.packages(upgrade=True)``) apply the candidates into
    # ``apt_packages`` and clear it.
    apt_upgradable: list[AptPackageUpgrade] = field(default_factory=list)
    # ``.deb`` files present on the host (path -> the ``DebPackageInfo``
    # dict -- name and version), backing
    # ``DebPackage``'s file query. ``apt.deb`` installs the file's package:
    # ``install_deb`` copies the file's version into ``apt_packages`` (the
    # name -> sorted version list ``AptPackages`` reads), so a repeat is a
    # no-op and a removal (``present=False``) clears it. Kept separate from
    # ``rpm_files`` (the dnf-side ``.rpm`` store) so apt and dnf never mix.
    deb_files: dict[str, DebPackageInfo] = field(default_factory=dict)
    # SSH public keys, backing ``AuthorizedKeys``: keyed by username for the
    # default ``~user/.ssh/authorized_keys`` path and by the explicit path
    # when the fact is given one; each value is the list of full key strings
    # the file lists (already stripped, no comments -- the parsed form).
    # ``server.user_authorized_keys`` always reads the fact with an explicit
    # path, so its ``install_authorized_keys_file`` mutator writes only the
    # path-keyed entries, recomputed from the installed text (so a repeat
    # install never duplicates a key and a ``delete_keys`` rewrite drops the
    # unrequested ones); a test seeding the username-keyed form exercises
    # the fact directly, not that operation.
    authorized_keys: dict[str, list[str]] = field(default_factory=dict)
    # Mounted block devices (device -> the ``BlockDevice`` entry the fact
    # returns -- {blocks, used, available, used_percent, mount}), backing
    # ``BlockDevices``. Each value is the parsed form the fact returns --
    # all five entries raw strings, as ``df`` prints them. Defaults to {}
    # -- a simulated machine with no devices listed, like the baseline's
    # ``default = dict`` for a failed read.
    block_devices: dict[str, BlockDevice] = field(default_factory=dict)
    # Globally installed ``cargo install`` crates -- the state store the fact
    # reads, kept as the crate name -> installed-version-list mapping (e.g.
    # ``cargo-edit`` -> ``["0.11.6"]``) which ``CargoPackages.process``
    # projects into the sorted, de-duplicated ``CargoPackageInfo`` entries it
    # returns (the ``go_packages``/``gem_packages`` version-list per name
    # precedent, keyed by the crate name). Names are stored verbatim --
    # ``cargo install --list`` prints the registry spelling and
    # ``CargoPackages.parse`` performs no normalization -- and the versions
    # carry no ``v`` prefix, the parsed form. Defaults to {} -- a simulated
    # machine with no globally installed crates, so the fact answers ``[]``.
    # The ``cargo.packages`` mutators ``install_cargo_packages``/
    # ``remove_cargo_packages`` maintain it through ``execute_command``, and
    # a test may seed it directly too.
    cargo_packages: dict[str, list[str]] = field(default_factory=dict)
    # Latest published crate versions, backing ``CargoAvailableVersion`` and
    # resolving bare simulated installs to the version a real cargo would pick.
    # An absent name reads as None; a test seeds this registry view directly.
    cargo_available_versions: dict[str, str] = field(default_factory=dict)
    # The cargo configuration (the parsed TOML of the simulated host's
    # ``config.toml``, or legacy ``config``, inside its default CARGO home) --
    # the state store ``CargoConfig`` reads. Defaults to {} -- a simulated
    # machine with no config file, the fact's own absent-file answer; the
    # store models the host's single config file, so the fact's
    # ``cargo_home`` argument does not filter it (the ``GoInstalledSDKs``
    # rule). A read-only seam: a test seeds it directly.
    cargo_config: dict[str, Any] = field(default_factory=dict)
    # CPU details (the parsed ``LANG=C lscpu`` rows), backing ``CpuInfo``:
    # each key maps to its stripped string value, except a ``flag``-bearing
    # key (e.g. ``Flags``) whose value is the list of whitespace-split tokens.
    # Defaults to {} -- a simulated machine reporting no lscpu rows; the real
    # transport reads None on a failed/empty read (the baseline's ``invalid``
    # fixture), but the seam stays a non-None dict so it never falls through
    # to the shell.
    cpu_info: dict[str, str | list[str]] = field(default_factory=dict)
    # The number of online CPUs (the parsed ``getconf NPROCESSORS_ONLN``
    # answer), backing ``Cpus``. Defaults to the baseline's own fact fixture value
    # (1) -- a real machine always answers ``getconf``, and a fixed default
    # keeps simulated reads deterministic.
    cpus: int = 1
    # The server's clock, backing ``Date``. Defaults to the baseline's own fact
    # fixture timestamp (2019-01-01T00:00:00+00:00) -- a real machine always
    # answers ``date``, so the seam never falls through to the shell, and a
    # fixed default keeps simulated reads deterministic.
    date: datetime = datetime(2019, 1, 1, tzinfo=UTC)
    # The default-route IPv4 record (the ``DefaultIpv4AddressInfo`` the
    # fact returns -- {address, interface, gateway} plus an optional
    # ``mask_bits``), backing ``DefaultIpv4Address``. Defaults to {} --
    # a simulated host whose routing table has not been seeded, which
    # the fact projects to None (the same empty-dict-means-absent
    # convention the ``iptables_version`` seam uses), like a machine
    # with no default route at all. ``network_devices`` answers the
    # same question through a different path: seeding ``network_devices``
    # alone does not populate this seam -- the fact reads this field
    # directly on a simulated host and only falls back to composing a
    # route read with a ``NetworkDevices`` gather on the real transport.
    default_ipv4_addr: DefaultIpv4AddressInfo = field(default_factory=dict)
    # Per-device IO counters (device -> the ``DiskStat`` int counter entry
    # the fact returns), backing ``DiskStats``. Each value holds whichever
    # counter groups the simulated kernel prints -- the eleven classic
    # counters, plus the discard/flush groups on a modern kernel. Defaults
    # to {} -- a simulated machine with no /proc/diskstats rows, like the
    # fact's {} fallback for a failed read.
    disk_stats: dict[str, DiskStat] = field(default_factory=dict)
    # DMI identity fields (the parsed /sys/class/dmi/id/ dump: sys_vendor,
    # product_name, bios_version, chassis_type, ...), backing ``DmiInfo``.
    # Each value is the raw string the sysfs file holds, with uevent/
    # modalias and empty values already absent. Defaults to {} -- a
    # simulated machine with no DMI identity (a container), like the
    # fact's {} fallback for a failed read.
    dmi_info: dict[str, str] = field(default_factory=dict)
    # The login shell's environment (variable name -> the raw ``echo $<name>``
    # value), backing ``Env``. Named ``os_env`` with the os_ prefix (like
    # ``os_kernel``) so it stays clear of any inventory field. An unlisted
    # variable reads as "", like the blank line echo prints for an unset one.
    # Defaults to a standard Linux PATH -- a real machine always answers
    # ``echo $PATH``, and a fixed default keeps simulated reads deterministic
    # (the replaced ``Path`` fact's seam default, now keyed by variable name).
    os_env: dict[str, str] = field(
        default_factory=lambda: {
            "PATH": "/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin"
        }
    )
    # One directory's immediate entries (path -> the ``DirectoryEntry``
    # rows ``DirectoryEntries`` returns -- name and type word), backing
    # ``DirectoryEntries``. Keys are the caller-supplied path strings
    # verbatim (the command has no filters, so the path alone identifies
    # the question); an absent key reads as [], like a missing or empty
    # directory the ``|| true`` guard masks. A read-only seam: a test
    # seeds the rows directly (no execute_command arm -- the fact issues
    # no write command); the read copies each entry dict.
    directory_entries: dict[str, list[DirectoryEntry]] = field(default_factory=dict)
    # Directory metadata (path -> the stat dict ``Directory`` returns -- the
    # same shape as ``file_stats`` -- or False for a path that exists but is
    # not a directory), backing ``Directory``. A separate store from
    # ``file_stats`` because a metadata dict carries no type flag, so one
    # store cannot answer both the file- and the directory-typed question
    # for the same path. Keys are the caller-supplied path strings verbatim,
    # ``~/...`` prefixes included; an absent key reads as None, like a
    # missing path. Also backing ``git.worktree``'s and ``git.repo``'s private
    # ``_DirectoryExists`` probe (the same seam, read as a bool):
    # ``add_worktree``/``remove_worktree`` (the simulated ``git.worktree``)
    # add/drop the worktree path so a repeat add or remove is a no-op, and
    # ``clone_repo`` (the simulated ``git.repo``) adds both ``dest`` and
    # ``<dest>/.git`` so a repeat clone short-circuits. The
    # ``files.directory`` seam maintains it too: ``make_directory`` writes a
    # ``755`` row for a simulated ``mkdir -p``, ``chmod_path``/``chown_path``
    # replace the row's mode/owner for a simulated ``chmod``/``chown``, and
    # ``remove_tree`` drops the row for a simulated ``rm -rf``. A test seeds
    # any other directory directly.
    directory_stats: dict[str, dict[str, Any] | bool] = field(default_factory=dict)
    # File metadata (path -> the stat dict ``File`` returns -- user, group,
    # mode, atime, mtime, ctime, size -- or False for a path that exists but
    # is not a regular file), backing ``File``. Keys are the caller-supplied
    # path strings verbatim, ``~/...`` prefixes included: the command leaves
    # the leading tilde for the remote shell to expand, so the effective
    # remote path is only known after expansion (like ``authorized_keys``,
    # this cannot ride the literal-path ``remote_files`` store -- which also
    # holds content bytes, not metadata). An absent key reads as None, like
    # a missing path. A test seeds it directly; the ``files.move`` seam
    # (``move_path``/``remove_tree``) relocates or drops a row, the
    # ``files.directory`` ``chmod_path``/``chown_path`` mutators rewrite a
    # row's mode/owner (``chmod -R``/``chown -R`` also every row under the
    # path), and the ``files.file`` ``create_file``/``remove_file``
    # mutators seed (mode 644, root-owned -- what a plain ``touch`` creates)
    # or drop the row, so the ``File`` fact stays consistent with the
    # ``FileExists`` probe's ``existing_files`` marker.
    file_stats: dict[str, dict[str, Any] | bool] = field(default_factory=dict)
    # Ext2-family attribute flags set on a path (the sorted one-letter
    # ``lsattr`` codes, ``i`` for immutable, ``a`` for append-only, ...),
    # backing ``FileFlags`` -- the read behind ``files.flags``. Keys are the
    # caller-supplied path strings verbatim; an absent key reads as [], like
    # a path with no attributes (or an absent one, which the fact's guard
    # short-circuits). A test seeds it directly; ``set_file_flags``/
    # ``clear_file_flags`` (the simulated ``chattr +flags``/``-flags``) add/
    # drop letters so a repeat ``files.flags`` is a no-op.
    file_flags: dict[str, set[str]] = field(default_factory=dict)
    # Find-path answers (rendered command string -> the path list the
    # find printed), backing ``FindFiles``/``FindDirectories``/
    # ``FindLinks``. The key is the *exact* command built by
    # ``<Fact>.command(...)`` -- the answer depends on every filter, so a
    # path-only key could answer a different question than the one asked.
    # An unseeded command reads as [], like the ``|| true`` guard masking
    # a missing start path. A read-only seam: a test seeds it directly;
    # the read copies the list.
    find_results: dict[str, list[str]] = field(default_factory=dict)
    # Find-with-metadata answers (rendered command string -> the
    # ``FoundFile`` entries ``FindFilesInfo`` returns), backing
    # ``FindFilesInfo``. Command-keyed like ``find_results`` (the filters
    # are part of the question); an unseeded command reads as []. A
    # read-only seam: a test seeds it directly; the read copies each
    # entry dict (the datetime values are immutable).
    found_files: dict[str, list[FoundFile]] = field(default_factory=dict)
    # Whether the login user is refused the firewall state reads of all
    # three firewall modules (iptables, firewalld, ufw), both the direct
    # read and the passwordless ``sudo -n`` retry. The facts'
    # unprivileged seam tier answers the same read-denied sentinel the
    # real probe produces, so the elevated re-read runs offline against
    # the module's own in-memory seams and the denied-then-elevated
    # scenario is testable (issue #52's two-tier contract). Defaults to
    # False -- a simulated login reads the firewall state (a root login
    # or a NOPASSWD sudoers rule collapse to the same answer).
    firewall_reads_denied: bool = False
    # The firewalld daemon record ({running, version}), backing
    # ``FirewalldStatus``. The default projects a stopped daemon with no
    # version; a test seeds it directly (read-only -- no operation starts
    # or stops the daemon; that is systemd.service's job).
    firewalld_status: FirewalldStatusInfo = field(
        default_factory=lambda: FirewalldStatusInfo(running=False, version="")
    )
    # The global default zone name, backing ``FirewalldDefaultZone``. An
    # unseeded host reads "" (a stopped daemon or an unprivileged read).
    # The simulated ``firewalld.default_zone`` arm writes it directly --
    # the setting is inherently dual-scope, so one field serves both.
    firewalld_default_zone: str = ""
    # Simulated runtime zones: name -> the ``FirewalldZone`` record
    # ``FirewalldZones`` returns, backing ``FirewalldZones``. The
    # firewalld mutators maintain it alongside ``firewalld_permanent_zones``;
    # ``reload_firewalld`` copies one scope over the other.
    firewalld_zones: dict[str, FirewalldZone] = field(default_factory=dict)
    # Simulated permanent zones (the on-disk configuration a reload
    # applies), backing ``FirewalldZones(permanent=True)``. Zone
    # creation/deletion is permanent-only, so a fresh zone lands here
    # and reaches the runtime store only via ``reload_firewalld``.
    firewalld_permanent_zones: dict[str, FirewalldZone] = field(default_factory=dict)
    # Service definitions (name -> the ``FirewalldService`` record),
    # backing ``FirewalldServices``. Definitions are permanent-only by
    # firewall-cmd's design, so one store serves the fact.
    firewalld_services: dict[str, FirewalldService] = field(default_factory=dict)
    # Simulated runtime ipsets: name -> the ``FirewalldIpSet`` record,
    # backing ``FirewalldIpSets``. Distinct from ``ipsets`` (the
    # iptables.IpSets kernel-table store): firewalld manages its own
    # prefixed containers.
    firewalld_ipsets: dict[str, FirewalldIpSet] = field(default_factory=dict)
    # Simulated permanent ipsets, backing ``FirewalldIpSets(permanent=True)``.
    firewalld_permanent_ipsets: dict[str, FirewalldIpSet] = field(default_factory=dict)
    # Simulated runtime policies: name -> the ``FirewalldPolicy`` record,
    # backing ``FirewalldPolicies``. Read-only (no policy management
    # operation); ``reload_firewalld`` keeps the scopes in sync.
    firewalld_policies: dict[str, FirewalldPolicy] = field(default_factory=dict)
    # Simulated permanent policies, backing ``FirewalldPolicies(permanent=True)``.
    firewalld_permanent_policies: dict[str, FirewalldPolicy] = field(default_factory=dict)
    # Whether lockdown mode is on, backing the private ``_FirewalldLockdown``
    # probe the ``firewalld.lockdown`` operation compares against.
    firewalld_lockdown: bool = False
    # Whether panic mode is on, backing the private ``_FirewalldPanicMode``
    # probe the ``firewalld.panic`` operation compares against.
    firewalld_panic_mode: bool = False
    # Whether the kernel is running in FIPS mode, backing ``FipsEnabled``.
    # Defaults to False -- a simulated server boots with FIPS off, like a
    # host whose /proc/sys/crypto/fips_enabled reads 0 (or is absent). A
    # read-only seam: enabling FIPS is a boot-time kernel setting no
    # operation changes, so a test simulating a FIPS host sets it directly.
    fips_enabled: bool = False
    # Per-package flatpak identity (package name -> the ``FlatpakPackageInfo``
    # dict ``FlatpakPackage`` returns -- id, ref and version), backing
    # ``FlatpakPackage``. A name absent from the mapping reads as None, like an
    # absent package printing no tracked ``flatpak info`` row. The system and
    # user installations are separate stores because Flatpak can hold the same
    # application ID in both. Defaults to {} -- a simulated machine with no
    # flatpaks installed. ``FlatpakPackages`` projects the selected store's
    # keys, and the install/remove/update mutators maintain the matching scope.
    flatpak_package_info: dict[str, FlatpakPackageInfo] = field(default_factory=dict)
    flatpak_user_package_info: dict[str, FlatpakPackageInfo] = field(default_factory=dict)
    # Application IDs with a pending update, keyed by installation method
    # (``"system"`` or ``"user"``), backing ``FlatpakUpdates``. The update
    # mutator retires the IDs it applies so a second latest run converges.
    flatpak_updates: dict[str, set[str]] = field(default_factory=dict)
    # Installed gems -- the state store the fact reads, kept as one mapping of
    # gem scope (named by the library's own ``_scope_key``: ``"system"``,
    # ``"user-install"`` or ``"gem_home=<path>"``/``"gem_path=<path>"``) to
    # that scope's name -> installed-version-list mapping, which
    # ``GemPackages.process`` projects into the sorted ``GemPackageInfo``
    # entries it returns for the scope a request addresses (the
    # ``npm_packages`` per-scope store precedent, widened to a version *list*
    # per name because gem genuinely keeps every installed version side by
    # side -- exactly what pyinfra's ``dict[str, list[str]]`` models). Names
    # are stored verbatim -- RubyGems names are case-sensitive and
    # ``GemPackages.parse`` performs no normalization -- and an unpinned
    # install with no registry metadata to resolve a version from records the
    # ``[""]`` placeholder (npm's/pip's precedent). Defaults to {} -- a
    # simulated machine with no gems installed anywhere, so the fact answers
    # ``[]`` for every scope. A test seeds it directly;
    # ``install_gem_packages``/``remove_gem_packages`` (the simulated
    # ``gem install``/``gem uninstall``) mutate the scope they address,
    # leaving the others untouched, so a system, a user and a relocated store
    # can never cross-contaminate.
    gem_packages: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    # Published gem versions in RubyGems' newest-first order, backing
    # ``GemRemoteVersions``. Repository/prerelease variants share this one
    # simulated catalog; an absent name answers []. Bare installs resolve their
    # concrete version from its first entry when one is seeded.
    gem_remote_versions: dict[str, list[str]] = field(default_factory=dict)
    # The resolved user gem directory backing ``GemUserInstallDir``. Non-None
    # so an unseeded simulated read stays off the real transport.
    gem_user_install_dir: str = "/home/gem/.local/share/gem/ruby/3.4.0"
    # The install store gem's configuration and ``gem env home`` resolve,
    # backing ``GemHome`` and the store gate behind
    # ``gem.packages(present=False)``. The empty
    # default is the fact's absent answer: an unseeded host has no store to
    # gate against, so the removal request stays on the plain scope view --
    # existing behaviour -- and the read never touches the transport. As one
    # directory per simulated machine it answers for both identities, so there
    # is no ``elevated_`` twin (issue #132). A test
    # that wants the gate seeds the store *and* the ``gem_home=<home>`` scope
    # of ``gem_packages`` it points at.
    gem_home_dir: str = ""
    # Installed npm packages -- the state store the fact reads, kept as one
    # mapping of npm scope (named by the library's own ``_environment_key``:
    # ``"global"``, ``"global@<prefix>"`` or ``"directory=<path>"``) to that
    # scope's name -> version mapping, which ``NpmPackages.process`` projects
    # into the sorted ``NpmPackageInfo`` entries it returns for the scope a
    # request addresses (the ``pip_packages`` mutated-dict-store precedent,
    # widened because npm genuinely keeps a separate tree per global prefix
    # and per project). Names are stored exactly as npm spells them -- no
    # normalization, as ``NpmPackages.parse`` performs none -- and the version
    # is the placeholder ``""`` when an unpinned install carries no registry
    # metadata to resolve from. Defaults to {} -- a simulated machine with no
    # npm installed anywhere, so the fact answers ``[]`` for every scope. A
    # test seeds it directly;
    # ``install_npm_packages``/``remove_npm_packages``/
    # ``apply_npm_package_json`` (the simulated ``npm install``/``uninstall``
    # and manifest install) mutate the scope they address, leaving the others
    # untouched, so a global and a project request can never cross-contaminate.
    npm_packages: dict[str, dict[str, str]] = field(default_factory=dict)
    # Pending npm updates, keyed by the same scope as ``npm_packages`` and then
    # by package name. Each value is ``(wanted, latest)``; ``NpmOutdated`` reads
    # the installed ``current`` version from ``npm_packages``. Defaults to no
    # pending updates. ``update_npm_packages`` applies ``wanted`` and retires the
    # entries it updates so ``npm.packages(latest=True)`` converges.
    npm_outdated: dict[str, dict[str, tuple[str, str]]] = field(default_factory=dict)
    # Installed pnpm packages -- one name -> installed-version-list mapping per
    # scope (``global`` or ``directory=<path>``), which ``PnpmPackages.process``
    # projects into sorted ``PnpmPackageInfo`` entries. Versions are retained
    # verbatim, including pnpm's ``link:<path>`` values. Defaults to no packages
    # in any tree. Package operation descriptors mutate the matching scope.
    # Elevated requests use ``elevated_pnpm_packages`` instead: the global tree
    # and a project's node_modules can differ between the login user and root.
    pnpm_packages: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    elevated_pnpm_packages: dict[str, dict[str, list[str]]] = field(
        default_factory=dict
    )
    # Whether each project's installed pnpm lockfile matches its current
    # ``pnpm-lock.yaml``, keyed by project directory. An absent directory reads
    # False, like missing lockfiles. ``PnpmProjectInstallCommand`` marks the
    # addressed project up to date. Elevated requests read and mutate the
    # separate ``elevated_pnpm_modules_up_to_date`` store.
    pnpm_modules_up_to_date: dict[str, bool] = field(default_factory=dict)
    elevated_pnpm_modules_up_to_date: dict[str, bool] = field(default_factory=dict)
    # Pending pnpm registry updates and deprecations, keyed by project directory
    # and package name. Each row is ``(current, wanted, latest, dependency_type,
    # is_deprecated)`` and backs ``PnpmOutdated``. Elevated reads use the separate
    # ``elevated_pnpm_outdated`` store. ``PnpmProjectUpdateCommand`` moves
    # version-pending packages to ``latest``, retires those rows, preserves
    # deprecation-only rows, and marks the project's installed lockfile current.
    pnpm_outdated: dict[str, dict[str, tuple[str, str, str, str, bool]]] = field(
        default_factory=dict
    )
    elevated_pnpm_outdated: dict[str, dict[str, tuple[str, str, str, str, bool]]] = (
        field(default_factory=dict)
    )
    # The active pnpm client version backing ``PnpmVersion``. The empty default
    # keeps an unseeded simulated read off the real transport and matches the
    # fact's empty-output answer. A read-only seam: a test seeds it directly.
    pnpm_version: str = ""
    # Installed pip packages -- the state store the fact reads, kept as the
    # PEP 503-normalized name -> version mapping the mutators edit (e.g.
    # ``six`` -> ``"1.16.0"``), which ``PipPackages.process`` projects into the
    # sorted ``PipPackageInfo`` entries it returns (the ``apt_packages`` /
    # ``apk_packages`` mutated-dict-store precedent). Keys are normalized
    # exactly as ``PipPackages.parse`` normalizes, so simulated state must use
    # the normalized form too; one store models one environment, whatever pip
    # executable the operation named. Named with the pip_ prefix (like
    # ``apk_packages``) so the pip-side state never mixes with the
    # apk/apt/dnf-side stores. Defaults to {} -- a simulated machine with no
    # installed pip packages, so the fact answers ``[]``. A test seeds it
    # directly; ``install_pip_packages``/``remove_pip_packages``/``apply_pip_requirements``
    # (the simulated ``pip install``/``uninstall``/``-r``) mutate it as the
    # corresponding pip commands would.
    pip_packages: dict[str, str] = field(default_factory=dict)
    # Installed uv packages -- the state store the fact reads, kept as one
    # mapping of the printed name -> version (e.g. ``pydash`` ->
    # ``"3.48"``) which ``Packages.process`` projects into the sorted
    # ``PackageInfo`` entries it returns (the ``pip_packages``
    # mutated-dict-store precedent). Keys are verbatim -- uv prints the
    # canonical name of each distribution and neither ``Packages.parse`` nor
    # the seam normalizes, so simulated state must use the printed spelling
    # too; one store models one environment, whether uv resolved it itself or
    # ``uv.packages(venv=...)`` named it -- the ``pip_packages`` precedent, which
    # likewise ignores the ``pip=`` executable. A venv-scoped store (the
    # ``npm_packages`` per-scope mapping) would be the alternative; the seam
    # stays flat, so a simulated host cannot hold two environments that differ.
    # Named with the uv_ prefix (like ``pip_packages``) so the uv-side state
    # never mixes with the pip-side store. Defaults to {} -- a simulated
    # machine with no uv environment, or an empty one, so the fact answers
    # ``[]``. ``install_uv_packages``/``remove_uv_packages``/
    # ``apply_uv_requirements`` (the simulated ``uv pip`` operations) mutate
    # it through ``execute_command``, and a test may seed it directly too.
    uv_packages: dict[str, str] = field(default_factory=dict)
    # The resolved uv installation -- the state store ``Info`` reads, kept as
    # one mapping of field name -> resolved string (``version`` ->
    # ``"0.9.22"``, ``tool_dir`` -> ``"/root/.local/share/uv/tools"``) so a test
    # seeds only the handful of fields a check cares about. ``Info.process``
    # names every field in its literal and reads it through ``get``, so an
    # unseeded field answers ``None`` exactly like a line the chained shell
    # never printed -- an empty store is the all-None record. Named with the
    # uv_ prefix (like ``uv_packages``) so the uv-side state never mixes with
    # the pip-side stores. The ``update_uv_shell`` mutator (the simulated
    # ``uv tool update-shell``) reads ``tool_bin_dir`` out of it to extend
    # ``os_env``'s PATH, but no operation installs uv itself, so a test seeds
    # the install layout directly.
    uv_install: dict[str, str] = field(default_factory=dict)
    # Installed ``uv tool install`` tools -- the state store ``Tools`` reads,
    # keyed by the printed tool name -> its ``ToolInfo`` record (version plus
    # the entrypoints the tool links onto the PATH), the very shape
    # ``Tools.parse`` returns. Names stay verbatim -- uv prints the
    # distribution name and neither the parse nor the seam normalizes -- and a
    # record may carry ``version=None`` (a local or git source) or an empty
    # ``entrypoints`` list; ``Tools.process`` rebuilds each entry so callers
    # never mutate simulated state. Defaults to {} -- no tools installed, so the
    # fact answers ``[]``. ``install_uv_tool``/``remove_uv_tool`` (the simulated
    # ``uv tool`` operations) mutate it through ``execute_command``, and a test
    # may seed it directly too.
    uv_tools: dict[str, ToolInfo] = field(default_factory=dict)
    # Interpreters present on the host -- the state store ``Pythons`` reads,
    # keyed by the interpreter path -> its ``PythonInfo`` record. The path is
    # the unique half of an entry's identity because uv repeats one ``key``
    # across every path at which it discovers the same interpreter, so one
    # version found twice seeds two entries; ``managed`` distinguishes a
    # uv-downloaded interpreter under ``uv python dir`` from a system one.
    # ``Pythons.process`` copies every record and fills the fields an
    # incompletely seeded one omits. Defaults to {} -- a host with no
    # interpreter uv knows about, so the fact answers ``[]``.
    # ``install_uv_python``/``remove_uv_python`` (the simulated ``uv python
    # install``/``uv python uninstall`` operations) mutate it through
    # ``execute_command``, and a test may seed it directly too.
    uv_pythons: dict[str, PythonInfo] = field(default_factory=dict)
    # Interpreters uv can download -- the read-only state store
    # ``AvailablePythons`` reads, keyed by uv's interpreter key -> its
    # ``AvailablePythonInfo`` record. No operation changes the catalogue, so a
    # test seeds it directly when exercising ``uv.pythons(latest=True)``.
    # Defaults to {} -- no downloadable releases, making an unseeded latest
    # request fail explicitly rather than inventing a target version.
    uv_available_pythons: dict[str, AvailablePythonInfo] = field(default_factory=dict)
    # The paths holding a ``uv venv`` virtualenv -- the state store the
    # uv-local ``_VenvExists`` probe reads, backing ``uv.venv`` idempotence.
    # Membership is the answer; an absent path reads as False (no venv, the
    # normal first run), the counterpart of pip's ``virtualenv_python_versions``
    # store. Named with the uv_ prefix so it never mixes with the pip-side
    # virtualenv store. ``create_uv_venv``/``remove_uv_venv`` (the simulated
    # ``uv venv``) add/discard the path so a repeat ``uv.venv`` is a no-op.
    uv_venvs: set[str] = field(default_factory=set)
    # Whether uv's tool bin directory already sits in *both* shell config
    # files ``uv tool update-shell`` edits -- the answer the uv-local
    # ``_ToolDirConfigured`` probe gives, backing ``uv.tools_update_shell``
    # idempotence on a host whose session PATH predates the update. One bool,
    # not a per-file set: uv's file pair is written together. The default
    # False reads like a shell uv has never configured, keeping the seam-first
    # read off the shell. ``update_uv_shell`` (the simulated ``uv tool
    # update-shell``) sets it alongside extending ``os_env``'s PATH, so a
    # repeat request converges whichever read answers first.
    uv_shell_configured: bool = False
    # Interpreter command -> the version it reports (the ``PythonVersionInfo``
    # entry ``server.PythonVersion`` returns), backing that fact: the key is
    # exactly how the caller names the interpreter (``python3``,
    # ``python3.12``, an absolute path). The fact raises ``KeyError`` for an
    # unseeded interpreter -- a test that reads an interpreter it has not
    # seeded has asked a question the simulation cannot answer. No operation
    # installs interpreters, so this is a read-only seam: a test seeds it
    # directly.
    python_versions: dict[str, PythonVersionInfo] = field(default_factory=dict)
    # Virtualenv path -> the version that tree's own ``bin/python`` reports
    # (the entry the pip-local ``_VirtualenvPython`` probe returns), backing
    # ``pip.virtualenv``/``pip.venv`` idempotence. An absent path reads as
    # None -- no virtualenv, the normal first run, not an error. Named with
    # the virtualenv_ prefix so it never mixes with the strict
    # ``python_versions`` store. ``create_virtualenv`` writes it from
    # ``python_versions`` (the base interpreter's version),
    # ``remove_virtualenv`` pops it.
    virtualenv_python_versions: dict[str, PythonVersionInfo] = field(
        default_factory=dict
    )
    # ZFS pool properties -- the read-only store ``ZfsPools`` reads, keyed by
    # pool name -> property -> raw string value (the very shape its parse
    # returns). ``process`` copies both levels so callers never mutate the
    # simulated state. Defaults to {} -- no pools, the fact's empty answer.
    zfs_pools: dict[str, dict[str, str]] = field(default_factory=dict)
    # ZFS dataset properties -- the store ``ZfsDatasets`` and its
    # ``filesystem``/``snapshot``/``volume`` projections read. Keys are the
    # dataset names and values map each property to its raw string value;
    # every projected record is copied before it is returned. The ZFS operation
    # mutators create, clone, update and destroy these rows; clones record their
    # ``origin`` so ``destroy_dependents`` can model ``zfs destroy -R``. Defaults
    # to {} -- no datasets, keeping all four facts seam-first on an unseeded host.
    zfs_datasets: dict[str, dict[str, str]] = field(default_factory=dict)
    # Docker Compose's JSON inventory and resolved YAML, backing the four
    # docker_compose_v2 facts. Services/config are keyed by
    # (project_directory, files, project_name); the lifecycle descriptor maintains
    # projects/services while pull/build/exec have no fact-visible effect.
    # Elevated requests use parallel stores because rootless and rootful Docker
    # have separate project and service state.
    docker_compose_projects: list[dict[str, Any]] = field(default_factory=list)
    docker_compose_services: dict[tuple[str, tuple[str, ...], str | None], list[dict[str, Any]]] = field(default_factory=dict)
    docker_compose_rendered_configs: dict[tuple[str, tuple[str, ...], str | None], str] = field(default_factory=dict)
    docker_compose_version: str = ""
    elevated_docker_compose_projects: list[dict[str, Any]] = field(default_factory=list)
    elevated_docker_compose_services: dict[tuple[str, tuple[str, ...], str | None], list[dict[str, Any]]] = field(default_factory=dict)
    elevated_docker_compose_rendered_configs: dict[tuple[str, tuple[str, ...], str | None], str] = field(default_factory=dict)
    elevated_docker_compose_version: str = ""
    # CrowdSec's cscli inventory, backing the six command facts. Elevated
    # requests use parallel stores because management commands may target a
    # different Local API identity. ``acquis_config`` uses ``remote_files`` for
    # its raw-content read-back rather than a dedicated parsed store.
    crowdsec_version: str = ""
    crowdsec_decisions: list[dict[str, Any]] = field(default_factory=list)
    crowdsec_collections: dict[str, dict[str, Any]] = field(default_factory=dict)
    crowdsec_bouncers: dict[str, dict[str, Any]] = field(default_factory=dict)
    crowdsec_machines: dict[str, dict[str, Any]] = field(default_factory=dict)
    crowdsec_hub_status: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    elevated_crowdsec_version: str = ""
    elevated_crowdsec_decisions: list[dict[str, Any]] = field(default_factory=list)
    elevated_crowdsec_collections: dict[str, dict[str, Any]] = field(default_factory=dict)
    elevated_crowdsec_bouncers: dict[str, dict[str, Any]] = field(default_factory=dict)
    elevated_crowdsec_machines: dict[str, dict[str, Any]] = field(default_factory=dict)
    elevated_crowdsec_hub_status: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # Podman's raw JSON documents -- stores for ``PodmanSystemInfo`` (object),
    # ``PodmanPs``/``PodmanImages``/``PodmanVolumes``/``PodmanPods``/
    # ``PodmanQuadlets``/``PodmanNetworks`` (arrays). Every fact deep-copies its
    # seam so nested labels, mounts and network options cannot be mutated by a
    # caller. The empty defaults model a host with no corresponding objects and
    # keep every read seam-first; Podman operation descriptors mutate the
    # container, image, volume and network stores on apply. Elevated requests use
    # parallel stores because rootful and rootless Podman have separate state.
    podman_system_info: dict[str, Any] = field(default_factory=dict)
    podman_containers: list[dict[str, Any]] = field(default_factory=list)
    podman_images: list[dict[str, Any]] = field(default_factory=list)
    podman_volumes: list[dict[str, Any]] = field(default_factory=list)
    podman_pods: list[dict[str, Any]] = field(default_factory=list)
    podman_quadlets: list[dict[str, Any]] = field(default_factory=list)
    podman_networks: list[dict[str, Any]] = field(default_factory=list)
    # Singular inspect answers, keyed by the exact container/image reference the
    # caller supplies. Empty defaults model an unseeded simulated host and keep
    # reads seam-first; a missing key projects to None. These are read-only seams
    # until container/image reconciliation consumes inspect data.
    podman_container_inspect: dict[str, dict[str, Any]] = field(default_factory=dict)
    podman_image_inspect: dict[str, dict[str, Any]] = field(default_factory=dict)
    elevated_podman_system_info: dict[str, Any] = field(default_factory=dict)
    elevated_podman_containers: list[dict[str, Any]] = field(default_factory=list)
    elevated_podman_images: list[dict[str, Any]] = field(default_factory=list)
    elevated_podman_volumes: list[dict[str, Any]] = field(default_factory=list)
    elevated_podman_pods: list[dict[str, Any]] = field(default_factory=list)
    elevated_podman_quadlets: list[dict[str, Any]] = field(default_factory=list)
    elevated_podman_networks: list[dict[str, Any]] = field(default_factory=list)
    elevated_podman_container_inspect: dict[str, dict[str, Any]] = field(
        default_factory=dict
    )
    elevated_podman_image_inspect: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Fluent Bit facts: the empty version string means the upstream binary is
    # absent; config checks are keyed by path so callers can inspect alternative
    # configurations. The package command mutates the version (and package-manager
    # stores) so a second install/remove plan converges without falling through to SSH.
    fluent_bit_version: str = ""
    fluent_bit_config_checks: dict[str, dict[str, Any]] = field(default_factory=dict)
    fluent_bit_plugins: list[str] = field(default_factory=list)
    fluent_bit_buffer_stats: dict[str, Any] = field(default_factory=dict)
    # Docker Buildx state -- ``BuildxAvailable``, ``BuildxBuilders``,
    # ``BuildxActiveBuilder`` and ``BuildxDiskUsage`` read these stores, while
    # ``_DockerImageTags`` backs ``buildx.build`` tag idempotence. The active
    # builder is stored as a string (empty means none); the builder rows use the
    # fact's canonical shape. Elevated requests use parallel stores because the
    # selected builder and image store belong to the Docker identity.
    buildx_available: bool = True
    buildx_builders: dict[str, dict[str, Any]] = field(default_factory=dict)
    buildx_active_builder: str = ""
    buildx_disk_usage: dict[str, str] = field(
        default_factory=lambda: {"total": "", "reclaimable": "", "shared": "", "private": ""}
    )
    docker_image_tags: set[str] = field(default_factory=set)
    elevated_buildx_available: bool = True
    elevated_buildx_builders: dict[str, dict[str, Any]] = field(default_factory=dict)
    elevated_buildx_active_builder: str = ""
    elevated_buildx_disk_usage: dict[str, str] = field(
        default_factory=lambda: {"total": "", "reclaimable": "", "shared": "", "private": ""}
    )
    elevated_docker_image_tags: set[str] = field(default_factory=set)
    # The branch a repository is on (``git describe --all``, the
    # heads/tags prefix stripped), backing ``GitBranch``: repo path ->
    # branch name. An absent repo reads as "", like the short-circuited
    # directory guard. A test seeds it directly for read-only fact checks;
    # ``clone_repo``/``checkout_branch`` (the simulated ``git.repo``) write it
    # so a repeat ``git.repo`` sees the branch already checked out.
    git_branches: dict[str, str] = field(default_factory=dict)
    # Git configuration items (the parsed ``git config -l`` rows), backing
    # ``GitConfig``: scope key -> the key -> value-list dict, which the fact
    # projects into its ``GitConfigItem`` entry list (the apk/apt mutated-
    # dict-store precedent). The scope
    # key is the repo path for a ``--local`` read, or the "global"/
    # "system" sentinels for the two repo-less login-user scopes. An
    # absent scope reads as [] (the baseline's ``default = dict``, projected).
    # A test
    # seeds it directly; ``set_git_config`` (the simulated ``git.config``)
    # sets or adds a key's value list under the targeted scope, so a
    # repeat ``git.config`` reads the value back and is a no-op.
    # ``clone_repo``/``set_git_remote_url`` (the simulated ``git.repo``)
    # additionally maintain the ``remote.origin.url`` row under the repo-
    # path scope, so a repeat ``git.repo`` sees origin already reconciled.
    git_configs: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    # Whether a repository's ``HEAD`` is detached (the ``attached``/
    # ``detached`` probe answer), backing ``GitHeadDetached``: repo path ->
    # detached bool. An absent repo reads as None (undetermined), like the
    # wrapped probe printing no token for a missing or invalid repository. A
    # read-only seam: no ``execute_command`` mutator maintains it, so a test
    # sets it directly.
    git_head_detached: dict[str, bool] = field(default_factory=dict)
    # Local ref SHAs (the ``git rev-parse <ref>`` answers), backing
    # ``GitLocalCommit``: repo path -> ref -> SHA. An absent repo or ref
    # reads as None, like the swallowed rev-parse failure. ``pull_worktree``
    # (the simulated ``git.worktree`` pull) advances a worktree's ``HEAD`` to
    # the remote tip; ``pull_repo`` (the simulated ``git.repo`` pull)
    # advances the repo's row at the effective-branch key, so a repeat pull
    # short-circuits through ``skip_pull``. A test seeds any other repo or
    # ref directly.
    git_local_commits: dict[str, dict[str, str]] = field(default_factory=dict)
    # Remote branch tip SHAs (the ``git ls-remote`` answers), backing
    # ``GitRemoteBranchCommit``: repo path -> remote name -> ref -> SHA,
    # where the ref is the requested branch or "HEAD" for a falsy one. An
    # absent repo, remote or ref reads as None, like the swallowed
    # ls-remote failure. A read-only seam: a test seeds it directly.
    git_remote_commits: dict[str, dict[str, dict[str, str]]] = field(
        default_factory=dict
    )
    # Remote fetch/push URLs (the ``git remote get-url`` answers), backing
    # ``GitRemoteUrl``: repo path -> remote name -> "fetch"/"push" -> URL. An
    # absent repo, remote or kind reads as None, like the swallowed
    # ``get-url`` failure. A read-only seam: a test seeds it directly.
    git_remote_urls: dict[str, dict[str, dict[str, str]]] = field(
        default_factory=dict
    )
    # The paths that are valid git working-tree repositories (the
    # ``git rev-parse --is-inside-work-tree`` answers), backing ``GitIsRepo``.
    # Membership is the answer; an absent path reads as False, like the guard
    # or rev-parse printing no ``true``. A test seeds it directly for
    # read-only fact checks; ``clone_repo`` (the simulated ``git.repo``)
    # adds the freshly cloned ``dest`` so the shape stays consistent with the
    # ``<dest>/.git`` entry it also writes into ``directory_stats``.
    git_repos: set[str] = field(default_factory=set)
    # The ``user@host`` targets whose ``ssh -T`` authentication succeeds,
    # backing ``GitSshKeyConfigured``. Membership is the answer; an absent
    # target reads as False, like the probe printing ``unauthenticated``. Not
    # repo-scoped -- the one git seam keyed by a remote target, not a repo
    # path. A read-only seam: a test seeds it directly.
    git_ssh_authenticated: set[str] = field(default_factory=set)
    # Working-tree statuses (the parsed ``git status --porcelain`` rows),
    # backing ``GitStatus``: repo path -> ``GitStatusSummary``. An absent repo
    # reads as a clean summary (``dirty=False``, empty lists), like the
    # short-circuited directory guard. A read-only seam: a test seeds it
    # directly.
    git_statuses: dict[str, GitStatusSummary] = field(default_factory=dict)
    # Submodule rows (the parsed ``git submodule status`` output), backing
    # ``GitSubmodule``: repo path -> ``GitSubmoduleStatus`` list. An absent
    # repo reads as [], like the short-circuited directory guard. A read-only
    # seam: a test seeds it directly.
    git_submodules: dict[str, list[GitSubmoduleStatus]] = field(default_factory=dict)
    # The repository's tags (the ``git tag`` lines), backing ``GitTag``:
    # repo path -> ``GitTagInfo`` entry list in listing order. An absent repo
    # reads as [], like the short-circuited directory guard. A read-only
    # seam: a test seeds it directly.
    git_tags: dict[str, list[GitTagInfo]] = field(default_factory=dict)
    # Upstream tracking branches (the ``...`` token of
    # ``git status --branch --porcelain``), backing ``GitTrackingBranch``:
    # repo path -> upstream branch. An absent repo reads as None, like a
    # branch without an upstream. A read-only seam: a test seeds it
    # directly.
    git_tracking_branches: dict[str, str] = field(default_factory=dict)
    # Embedded build metadata of compiled Go binaries (binary path -> the
    # ``GoBuildInfo`` dict ``GoBinaryBuildInfo`` returns for that file),
    # backing ``GoBinaryBuildInfo``: keyed by the same absolute path the
    # caller asks for, so an unseeded path reads None like a missing or
    # non-Go binary whose guarded ``go version -m`` prints nothing. The
    # ``go.build`` mutator ``build_go_binary`` records the output binary on
    # apply (embedding the current toolchain's version so a repeat build
    # converges), and a test may seed it directly too.
    go_binaries: dict[str, GoBuildInfo] = field(default_factory=dict)
    # Latest published module versions (module path -> version), backing
    # ``GoLatestVersion``. An absent module reads None. A read-only seam: a
    # test seeds it directly.
    go_latest_versions: dict[str, str] = field(default_factory=dict)
    # Effective ``go env`` configuration (variable -> value, values stored
    # unquoted -- the shape ``GoEnv.parse`` produces), backing ``GoEnv``.
    # ``GoEnv.process`` copies the store and, when the caller names keys,
    # keeps only the requested ones in order; unknown keys contribute
    # nothing. Defaults to {} -- an unseeded store and a host without go
    # both answer {}, like the self-guarded command's empty read. The
    # ``go.env`` mutators ``set_go_env``/``unset_go_env`` maintain it through
    # ``execute_command``, and a test may seed it directly too.
    go_env: dict[str, str] = field(default_factory=dict)
    # go.mod metadata of module directories (directory path -> its
    # ``GoModInfo`` dict ``GoModuleInfo`` returns for that path), backing
    # ``GoModuleInfo``: keyed by the same path the caller asks for, so an
    # unseeded directory reads None like a missing or unparsable go.mod.
    # A read-only seam: a test seeds it directly.
    go_modules: dict[str, GoModInfo] = field(default_factory=dict)
    # Package import path -> owning module path for command packages whose
    # embedded ``mod`` row differs from their ``path`` row. ``GoPackages``
    # projects only differing entries as optional ``module_path`` fields.
    # Tests may seed it directly; pinned installs also update it so a later
    # ``latest`` upgrade queries the owning module. Defaults to {}.
    go_package_modules: dict[str, str] = field(default_factory=dict)
    # Installed ``go install`` binaries -- the state store the fact reads,
    # kept as the import path -> installed-version-list mapping (e.g.
    # ``github.com/bitmagnet-io/bitmagnet`` -> ``["v0.9.0"]``) which
    # ``GoPackages.process`` projects into the sorted, de-duplicated
    # ``GoPackageInfo`` entries it returns (the ``gem_packages`` version-list
    # per name precedent, keyed by go's full import path instead of a short
    # name). Paths are stored verbatim -- ``go version -m`` records the
    # import path exactly, and ``GoPackages.parse`` performs no
    # normalization -- and a ``(devel)`` (``go build``) binary simply has no
    # entry. Defaults to {} -- a simulated machine with no ``go install``
    # binaries in its go bin directory, so the fact answers ``[]``. The
    # ``go.packages`` mutators ``install_go_packages``/``remove_go_packages``
    # maintain it through ``execute_command``, and a test may seed it
    # directly too.
    go_packages: dict[str, list[str]] = field(default_factory=dict)
    # Side-by-side installed Go SDKs (version -> binary path, e.g.
    # ``"1.22.10"`` -> ``"/usr/local/go1.22.10/bin/go"``), backing
    # ``GoInstalledSDKs``. The store models the whole host rather than one
    # scan, so the fact's ``search_dirs`` argument does not filter it --
    # simulated state holds what the requested directories would yield.
    # Defaults to {} -- a simulated machine with no SDK directories under
    # the scanned roots. A read-only seam: a test seeds it directly.
    go_sdks: dict[str, str] = field(default_factory=dict)
    # The active Go toolchain (the ``GoVersionInfo`` dict ``GoVersion``
    # returns: version, raw, goos, goarch), backing ``GoVersion``. The
    # empty-dict default projects to None -- a simulated host without go,
    # whose self-guarded command reads empty output. A read-only seam: a
    # test seeds it directly.
    go_version: dict[str, GoVersionInfo] = field(default_factory=dict)
    # GPG key files' contents (src path -> the ``GpgKeyInfo`` entries
    # ``GpgKey`` returns for that file), backing ``GpgKey``. An unseeded
    # path reads as [], the simulated stand-in for a file gpg cannot read.
    # Kept separate from ``gpg_keys`` (the default keychain's listing)
    # because a key file can be read without importing it. A read-only
    # seam: a test seeds it directly.
    gpg_key: dict[str, list[GpgKeyInfo]] = field(default_factory=dict)
    # One key's full metadata (keyid -> the ``GpgKeyMetadata`` dict
    # ``GpgKeyDetails`` returns for that key), backing ``GpgKeyDetails``.
    # An unseeded keyid reads as None, the simulated stand-in for an
    # absent key. Kept separate from ``gpg_keys`` because the metadata
    # carries algo/created/capabilities/uids the listing entries do not.
    # A read-only seam: a test seeds it directly.
    gpg_key_details: dict[str, GpgKeyMetadata] = field(default_factory=dict)
    # Keyring files found under the searched directories (the
    # ``GpgKeyring`` entries ``GpgKeyrings`` returns -- path, format and
    # the keys each file holds), backing ``GpgKeyrings``. The seam holds
    # the already-gathered answer, so the fact's ``directories`` argument
    # does not filter it. Defaults to [] -- a simulated machine with no
    # keyring files found. The ``gpg.key`` mutators maintain it alongside
    # ``remote_files``/``existing_files``/``file_stats``: an install
    # upserts an entry (with empty keys -- key material is not modeled,
    # a test seeds keys directly), a selective delete drops the matching
    # key entries, and a whole-file removal (or the empty-file cleanup)
    # drops the entry. ``import_gpg_key`` with a keyring appends a
    # content-hash stub key to the entry (creating it when absent) and
    # accumulates the imported bytes in ``remote_files`` -- an additive
    # merge, not an overwrite.
    gpg_keyrings: list[GpgKeyring] = field(default_factory=list)
    # Public keys in the default keychain (the ``GpgKeyInfo`` entries
    # ``GpgKeys`` returns -- id, validity, length, subkeys, fingerprint,
    # uid_hash, uid), backing ``GpgKeys``. The seam holds the default
    # keychain's answer, so the fact's ``keyring`` argument does not filter
    # it. Named with the gpg_ prefix (like ``apt_keys``) so the gpg-side
    # state never mixes with the apt projection. Defaults to [] -- a
    # simulated machine with an empty keychain. Tests seed it directly;
    # the ``import_gpg_key``/``gen_gpg_key``/``delete_gpg_key`` mutators
    # keep it consistent with the keychain operations (a keyring-scoped
    # ``import_gpg_key`` appends to ``gpg_keyrings`` instead, leaving this
    # keychain untouched).
    gpg_keys: list[GpgKeyInfo] = field(default_factory=list)
    # Secret keys in the default keychain (the ``GpgKeyInfo`` entries
    # ``GpgSecretKeys`` returns), backing ``GpgSecretKeys``. Kept separate
    # from ``gpg_keys`` because a public listing cannot tell which keys
    # have secret material on the host. Only metadata is modeled -- no
    # secret key material ever enters the simulation. Defaults to [] --
    # a simulated machine with no secret keys. Tests seed it directly;
    # the ``gen_gpg_key``/``delete_gpg_key`` mutators keep it consistent
    # (a simulated import models no secret material).
    gpg_secret_keys: list[GpgKeyInfo] = field(default_factory=list)
    # Ownertrust assignments in the trust database (the ``GpgKeyTrust``
    # entries ``GpgTrust`` returns -- fingerprint, raw numeric ownertrust
    # and level name), backing ``GpgTrust``. Defaults to [] -- a simulated
    # machine with no trust assignments exported. The ``set_gpg_trust``/
    # ``gen_gpg_key``/``delete_gpg_key`` mutators upsert/prune it alongside
    # the key lists.
    gpg_trust: list[GpgKeyTrust] = field(default_factory=list)
    # Signature verification outcomes (signature path -> the
    # ``GpgVerification`` dict ``GpgVerify`` returns for that signature),
    # backing ``GpgVerify``. An unseeded path reads as the error answer
    # {valid: False, status: "error"}, the simulated stand-in for a failed
    # verification; the fact's ``file`` argument does not select between
    # entries. A read-only seam: a test seeds it directly.
    gpg_verify: dict[str, GpgVerification] = field(default_factory=dict)
    # Grep matches ((path, pattern) -> the matching lines ``FindInFile``
    # returns), backing ``FindInFile``. A dedicated store rather than a
    # projection of ``remote_files``: grep's BRE semantics cannot be
    # faithfully re-derived from content bytes with Python's ``re``, so a
    # test seeds the matching lines directly. An empty list means the
    # file exists but nothing matches (the sentinel answer); an absent
    # key reads as None, like a missing file. A read-only seam; the read
    # copies the list.
    grep_lines: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    # Recursive grep matches ((path, pattern) -> the matching file paths
    # ``FindInFiles`` returns), backing ``FindInFiles``. The same dedicated-
    # store rationale as ``grep_lines``: grep's ERE semantics cannot be
    # faithfully re-derived from the ``remote_files`` content bytes with
    # Python's ``re``, so a test seeds the matching paths directly. Unlike
    # ``grep_lines`` there is no None answer -- ``FindInFiles`` always returns
    # a list -- so an absent key reads as [] (the ``|| true`` guard's empty
    # answer). A read-only seam; the read copies the list.
    grep_files: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    # Group names present on the system (the first ``/etc/group`` field of
    # each row, in file order), backing ``Groups``. Named with the ``os_``
    # prefix (like ``os_hostname``) so the ``/etc/group`` names stay clear of
    # the inventory's host classifiers.
    # ``server.group`` mutates it: ``add_group`` appends a new name (file
    # order preserved) and ``remove_group`` drops it, so a repeat operation
    # is a no-op once the fresh per-step fact cache sees the change.
    os_groups: list[str] = field(default_factory=list)
    # Group details (name -> the ``GroupEntry`` record ``GroupDetails``
    # returns: gid and members), backing ``GroupDetails``. A second, parallel
    # store to ``os_groups`` rather than a replacement: ``Groups``' own
    # name-only membership semantics stay untouched, and a name missing here
    # (a test that seeded only ``os_groups`` before the gid dimension
    # existed) reads back as an unknown gid rather than an error, so it never
    # looks like drift. ``server.group`` mutates it alongside ``os_groups``:
    # ``add_group`` records the requested gid (or ``None``, an unknown gid,
    # when the request carries none, exactly like a real ``groupadd`` whose
    # auto-chosen id the simulation cannot predict), ``remove_group`` drops
    # the entry and ``modify_group`` rewrites its gid.
    os_group_details: dict[str, GroupEntry] = field(default_factory=dict)
    # Whether a known desktop-session binary is installed, backing
    # ``HasGui``. Defaults to False -- a simulated server is headless, like
    # The baseline's gui_absent fixture (``ls /usr/bin/*session`` lists nothing).
    has_gui: bool = False
    # Home directories, backing ``Home``: username -> home directory path,
    # with "" keying the login user (the bare ``~``). An absent user reads as
    # None, like the shell failing to expand ``~user`` for an unknown user.
    home_directories: dict[str, str] = field(default_factory=dict)
    # The machine's fully qualified domain name (``hostname -f``), backing
    # ``Fqdn``: the spelling the host's own resolver answers with, which a
    # short ``os_hostname`` does not carry. Named ``os_fqdn`` to stay distinct
    # from ``Host.name`` (the inventory label) and from the ``os_hostname``
    # short name. Defaults to the same fixture name as ``os_hostname`` -- the
    # guarded probe always answers something, and a fixed default keeps
    # simulated reads deterministic. Seed a short ``os_hostname`` beside a
    # dotted ``os_fqdn`` to model a host whose FQDN lives only in the
    # ``/etc/hosts`` mapping (or an empty ``os_fqdn`` for a name that does
    # not resolve at all).
    os_fqdn: str = "my-host.net"
    # The machine's hostname (``uname -n``), backing ``Hostname``. Named
    # ``os_hostname`` to stay distinct from ``Host.name`` (the inventory
    # label) and the inventory's ``connection.hostname`` address alias.
    # Defaults to the baseline's own fact fixture hostname -- a real machine
    # always answers ``uname -n``, and a fixed default keeps simulated
    # reads deterministic. ``set_hostname`` (the simulated ``server.hostname``
    # effect) replaces it, so a repeat hostname set is a no-op.
    os_hostname: str = "my-host.net"
    # Simulated ip6tables chains: table -> {chain: policy}, backing
    # ``Ip6tablesChains``. A user chain created with -N carries policy
    # "-"; an unseeded table reads as {}. The iptables mutators
    # (``manage_iptables_chain``/``set_iptables_policy`` with version=6)
    # maintain it alongside the other ip6tables_* seams.
    ip6tables_chains: dict[str, dict[str, str]] = field(default_factory=dict)
    # Simulated ip6tables numbered rows: table -> the ``IptablesOrderedRule``
    # entries across all chains, backing ``Ip6tablesRulesOrdered``. The
    # rule/chain/flush mutators rebuild a table's rows from its rule
    # definitions (per-chain renumbering, counters reset to 0 -- the
    # simulation models no traffic); ``zero_iptables_counters`` zeroes
    # counters in place. A test seeds rich rows directly for fact checks.
    ip6tables_ordered_rules: dict[str, list[IptablesOrderedRule]] = field(default_factory=dict)
    # Simulated ip6tables persistence: snapshot path -> synced bool,
    # backing ``Ip6tablesPersistence``. An unseeded path reads False (an
    # absent file). ``save_iptables_rules``/``restore_iptables_rules``
    # set the path True; every rule/chain/policy/flush mutation flips the
    # stored paths back to False (zeroing counters does not -- a save
    # without -c omits counters).
    ip6tables_persistence: dict[str, bool] = field(default_factory=dict)
    # Simulated ip6tables rules: table -> the ``IptablesRule`` definitions
    # in listing order, backing ``Ip6tablesRules``. Definitions use the
    # iptables-save shape (bare hosts carry /128, a protocol implies its
    # ``-m`` extras pair); ``apply_iptables_rule`` re-parses the yielded
    # spec through the module's own parser so the stored form compares
    # equal to what the operation builds.
    ip6tables_rules: dict[str, list[IptablesRule]] = field(default_factory=dict)
    # Loaded ip6tables table names, backing ``Ip6tablesTables``. Defaults
    # to [] -- a simulated machine with no IPv6 tables loaded. A read-only
    # seam: no operation loads kernel modules, so a test seeds it directly.
    ip6tables_tables: list[str] = field(default_factory=list)
    # The installed ip6tables release record ({version, backend}), backing
    # ``Ip6tablesVersion``. The empty-dict default projects to None -- a
    # simulated host whose version has not been seeded. A read-only seam.
    ip6tables_version: dict[str, str] = field(default_factory=dict)
    # Simulated ipset containers: name -> the ``IpSet`` record ``IpSets``
    # returns, backing ``IpSets``. ``create_ipset``/``destroy_ipset``/
    # ``manage_ipset_entry`` (the simulated ``iptables.ipset``) maintain
    # it with the real commands' -exist tolerance.
    ipsets: dict[str, IpSet] = field(default_factory=dict)
    # Simulated iptables chains: table -> {chain: policy}, backing
    # ``IptablesChains``. A user chain created with -N carries policy
    # "-"; an unseeded table reads as {}. ``manage_iptables_chain``/
    # ``set_iptables_policy`` maintain it alongside the other iptables_*
    # seams.
    iptables_chains: dict[str, dict[str, str]] = field(default_factory=dict)
    # Normalized nftables ruleset backing all five Nftables* fact projections.
    # The command mutators below keep tables, chains, sets, maps and rules in
    # sync, so a second apply observes the first one's changes.
    nftables_ruleset: dict[str, Any] = field(default_factory=_empty_ruleset)
    # Loaded ``xt_*`` match-extension module names, backing
    # ``IptablesModules``. Defaults to [] -- a simulated machine with no
    # extension modules listed. A read-only seam: loading a module is
    # ``server.modprobe``'s job (the ``kernel_modules`` store), so a test
    # seeds this list directly.
    iptables_modules: list[str] = field(default_factory=list)
    # Simulated iptables numbered rows: table -> the ``IptablesOrderedRule``
    # entries across all chains, backing ``IptablesRulesOrdered``. The
    # rule/chain/flush mutators rebuild a table's rows from its rule
    # definitions (per-chain renumbering, counters reset to 0 -- the
    # simulation models no traffic); ``zero_iptables_counters`` zeroes
    # counters in place. A test seeds rich rows directly for fact checks.
    iptables_ordered_rules: dict[str, list[IptablesOrderedRule]] = field(default_factory=dict)
    # Simulated iptables persistence: snapshot path -> synced bool,
    # backing ``IptablesPersistence``. An unseeded path reads False (an
    # absent file). ``save_iptables_rules``/``restore_iptables_rules``
    # set the path True; every rule/chain/policy/flush mutation flips the
    # stored paths back to False (zeroing counters does not -- a save
    # without -c omits counters).
    iptables_persistence: dict[str, bool] = field(default_factory=dict)
    # Simulated iptables rules: table -> the ``IptablesRule`` definitions
    # in listing order, backing ``IptablesRules``. Definitions use the
    # iptables-save shape (bare hosts carry /32, a protocol implies its
    # ``-m`` extras pair); ``apply_iptables_rule`` re-parses the yielded
    # spec through the module's own parser so the stored form compares
    # equal to what the operation builds.
    iptables_rules: dict[str, list[IptablesRule]] = field(default_factory=dict)
    # Loaded iptables table names, backing ``IptablesTables``. Defaults
    # to [] -- a simulated machine with no tables loaded. A read-only
    # seam: no operation loads kernel modules, so a test seeds it directly.
    iptables_tables: list[str] = field(default_factory=list)
    # The installed iptables release record ({version, backend}), backing
    # ``IptablesVersion``. The empty-dict default projects to None -- a
    # simulated host whose version has not been seeded. A read-only seam.
    iptables_version: dict[str, str] = field(default_factory=dict)
    # IPv4 addresses per network interface (the parsed `ip addr show` /
    # `ifconfig -a` listing), backing ``Ipv4Addrs``: interface name -> the
    # list of address strings the fact returns, primary first, with any
    # interfaces that carry no IPv4 already absent. Defaults to {} -- a
    # simulated machine with no interfaces listed, like the baseline's
    # ``default = dict`` for a failed read.
    ipv4_addrs: dict[str, list[str]] = field(default_factory=dict)
    # IPv6 addresses per network interface (the parsed `ip addr show` /
    # `ifconfig -a` listing), backing ``Ipv6Addrs``: interface name -> the
    # list of address strings the fact returns, primary first, with any
    # interfaces that carry no IPv6 already absent. Defaults to {} -- a
    # simulated machine with no interfaces listed, like the baseline's
    # ``default = dict`` for a failed read.
    ipv6_addrs: dict[str, list[str]] = field(default_factory=dict)
    # The init system that owns PID 1 (the ``InitSystem`` answer), backing
    # ``InitSystem`` -- Ansible's ``ansible_facts.service_mgr`` parity. One of
    # ``"systemd"``, ``"openrc"``, ``"upstart"``, ``"sysvinit"``, ``"runit"``,
    # ``"dinit"`` or ``"unknown"``. Defaults to ``"systemd"`` -- the simulated
    # fleet is modern Linux servers whose PID 1 is systemd, and a fixed real
    # value (never ``None``) keeps the seam short-circuiting so a simulated
    # read never falls through to the shell. A read-only seam: the init system
    # is a boot-time property no operation changes, so a test simulating a
    # non-systemd host sets it directly. str is immutable, so no copy is
    # needed at the seam.
    init_system: str = "systemd"
    # The kernel name (``uname -s``), backing ``Kernel``. Named ``os_kernel``
    # with the os_ prefix (like ``os_hostname``) so it stays clear of any
    # inventory field. Defaults to ``Linux`` -- a real machine always answers
    # ``uname -s``, and the simulated fleet is Linux servers (the baseline's own
    # fixture value is the literal placeholder "os", not a real kernel name).
    os_kernel: str = "Linux"
    # Loaded kernel modules (module name -> info dict), backing
    # ``KernelModules``. Each value is the parsed form the fact returns: on
    # Linux {size, instances, state} plus an optional depends list, on
    # FreeBSD {id, refs, address, size} -- the seam holds whichever shape
    # matches the host's ``os_kernel``. Defaults to {} -- a simulated machine
    # with no modules listed, like the baseline's ``default = dict`` for a failed
    # or absent /proc/modules read. ``server.modprobe`` mutates it:
    # ``load_modules`` adds a name with a minimal Linux-shaped info dict and
    # ``unload_modules`` drops it, so a repeat operation is a no-op once the
    # fresh per-step fact cache sees the change.
    kernel_modules: dict[str, dict[str, Any]] = field(default_factory=dict)
    # The kernel release (``uname -r``), backing ``KernelVersion``. Named
    # ``os_kernel_version`` with the os_ prefix (like ``os_kernel``) so it
    # stays clear of any inventory field. Defaults to a real Fedora kernel
    # release -- a real machine always answers ``uname -r``, and the
    # simulated fleet is dnf-based Linux servers (the baseline's own fixture
    # value is the literal placeholder "os_version", not a real release).
    os_kernel_version: str = "6.11.4-301.fc41.x86_64"
    # Symlink metadata (path -> the stat dict ``Link`` returns -- the same
    # shape as ``file_stats`` plus a ``link_target`` key -- or False for a
    # path that exists but is not a symlink), backing ``Link``. A separate
    # store from ``file_stats``/``directory_stats`` because a metadata dict
    # carries no type flag, so one store cannot answer the file-, directory-
    # and link-typed questions for the same path. Keys are the caller-supplied
    # path strings verbatim, ``~/...`` prefixes included; an absent key reads
    # as None, like a missing path. ``make_link``/``remove_link`` (the
    # simulated ``ln``/``rm -f`` of ``files.link``) maintain it alongside the
    # bare ``links`` store; a test can also seed rows directly.
    link_stats: dict[str, dict[str, Any] | bool] = field(default_factory=dict)
    # Login records (the parsed ``last`` output), backing ``Last``. Each
    # entry is the dict the fact returns -- {user, tty, host, time} with
    # time the raw trailing string -- in ``last`` order. Defaults to [] --
    # a simulated machine with no recorded logins, like the baseline's
    # ``default = list`` for an empty or failed ``last`` read.
    login_records: list[dict[str, str]] = field(default_factory=list)
    # The Linux distribution info (the parsed /etc/*-release dump), backing
    # ``LinuxDistribution``: {name, family, major, minor, release_meta} in the
    # shape the fact returns. ``LinuxName`` delegates to ``LinuxDistribution``
    # and so reads this same seam -- there is deliberately no separate name
    # field, keeping the two facts consistent by construction. Defaults to
    # The baseline's ``default()`` -- all None with an empty release_meta, the
    # "no release files matched" answer (``family`` is reemote's extension and
    # defaults to None too) -- so a simulated machine makes no distro claim
    # until a test sets one.
    linux_distribution: dict[str, Any] = field(
        default_factory=lambda: {
            "name": None,
            "family": None,
            "major": None,
            "minor": None,
            "release_meta": {},
        }
    )
    # Installed GUI names (the parsed ``ls /usr/bin/*session`` listing),
    # backing ``LinuxGui``: the list of names the fact returns, in listing
    # order. Defaults to [] -- a simulated server is headless, matching the
    # ``has_gui`` flag's False default; a test simulating a desktop should
    # set both seams consistently (``has_gui`` is ``bool(linux_gui)``).
    linux_gui: list[str] = field(default_factory=list)
    # Installed locale names (the parsed ``locale -a`` listing, with ``utf8``
    # already normalized to ``UTF-8``), backing ``Locales``: the list of names
    # the fact returns, in command order. Defaults to [] -- a simulated
    # machine with no locales listed, like the baseline's ``default = list`` for an
    # empty or failed ``locale -a`` read. ``server.locale`` mutates it:
    # ``generate_locales`` (the simulated ``locale-gen``) adds or drops the
    # request's one name, so the next step's fresh fact cache sees the
    # locale as enabled/disabled.
    locales: list[str] = field(default_factory=list)
    # Release information (the parsed ``lsb_release -ca`` rows), backing
    # ``LsbRelease``: the lower-cased key -> stripped value dict the fact
    # returns (``Distributor ID`` already reduced to ``id``). Defaults to
    # {} -- a simulated machine makes no LSB claim until a test sets one,
    # like the fact's answer when the ``lsb_release`` read fails (a missing
    # ``lsb_release`` raises ``CommandNotFoundError`` on the real transport).
    lsb_release: dict[str, str] = field(default_factory=dict)
    # The block device tree (the parsed ``lsblk -J`` node list), backing
    # ``LsBlk``: each node is the ``LsBlkNode`` entry the fact returns --
    # name, type, size (int bytes), mountpoint (None when unmounted) --
    # with stacked devices nested under ``children``. Defaults to [] -- a
    # simulated machine with no block devices listed, like the fact's []
    # fallback for a failed or undecodable read.
    lsblk_devices: list[LsBlkNode] = field(default_factory=list)
    # The total installed memory in MB (the parsed ``LANG=C vmstat -s``
    # answer), backing ``Memory``. Defaults to the baseline's own fixture
    # value (1024) -- a real machine always answers ``vmstat``, and a fixed
    # default keeps simulated reads deterministic and never falls through
    # to the shell (the ``cpus`` seam precedent). int is immutable, so no
    # copy is needed at the seam.
    memory: int = 1024
    # Whether any swap device or file is currently active (the parsed
    # ``swapon --show`` answer), backing ``SwapEnabled``. Defaults to
    # ``False`` -- a simulated server runs with swap off until a test says
    # otherwise; like ``memory``/``cpus`` the default is a real value, never
    # ``None``, so the seam short-circuits (``False is not None`` holds) and a
    # simulated read never falls through to the shell. bool is immutable, so
    # no copy is needed at the seam. A read-only seam: the ``hardware``
    # namespace holds no swap operation, so nothing mutates it.
    swap_enabled: bool = False
    # Simulated classic LXC: container listing/info, templates, configured
    # lxcpath, parsed config, raw config text and snapshots. Elevated requests
    # read separate elevated_* stores, matching the facts' identity split.
    lxc_containers: dict[str, dict[str, str]] = field(default_factory=dict)
    elevated_lxc_containers: dict[str, dict[str, str]] = field(default_factory=dict)
    lxc_container_info: dict[str, dict[str, str]] = field(default_factory=dict)
    elevated_lxc_container_info: dict[str, dict[str, str]] = field(default_factory=dict)
    lxc_templates: list[str] = field(default_factory=list)
    elevated_lxc_templates: list[str] = field(default_factory=list)
    lxc_config_path: str = "/var/lib/lxc"
    elevated_lxc_config_path: str = "/var/lib/lxc"
    lxc_configs: dict[str, dict[str, str]] = field(default_factory=dict)
    elevated_lxc_configs: dict[str, dict[str, str]] = field(default_factory=dict)
    lxc_config_files: dict[str, str | None] = field(default_factory=dict)
    elevated_lxc_config_files: dict[str, str | None] = field(default_factory=dict)
    lxc_snapshots: dict[str, list[str]] = field(default_factory=dict)
    elevated_lxc_snapshots: dict[str, list[str]] = field(default_factory=dict)
    # Simulated Incus: name-keyed records matching the four JSON list facts.
    # Elevated requests use parallel stores so a rootful daemon view never
    # contaminates the login user's view (the Podman/crontab precedent).
    incus_instances: dict[str, IncusInstance] = field(default_factory=dict)
    incus_storage_pools: dict[str, IncusStoragePool] = field(default_factory=dict)
    incus_networks: dict[str, IncusNetwork] = field(default_factory=dict)
    incus_profiles: dict[str, IncusProfile] = field(default_factory=dict)
    elevated_incus_instances: dict[str, IncusInstance] = field(default_factory=dict)
    elevated_incus_storage_pools: dict[str, IncusStoragePool] = field(
        default_factory=dict
    )
    elevated_incus_networks: dict[str, IncusNetwork] = field(default_factory=dict)
    elevated_incus_profiles: dict[str, IncusProfile] = field(default_factory=dict)
    # Simulated LXD: one daemon per host (the remote/project kwargs
    # address that daemon, they do not key the seams). Server-wide seams
    # hold the entry lists / documents their facts return verbatim;
    # instance-scoped seams (``lxd_instance_configs`` /
    # ``lxd_instance_states`` / ``lxd_instance_snapshots``) are keyed by
    # instance name and ``lxd_storage_volumes`` by pool name -- an absent
    # key reads as None (configs/states) or [] (snapshots/volumes). Every
    # fact copies each entry on read, so a test can seed these directly.
    # The ``execute_command`` arms maintain them as the corresponding lxc
    # commands would: a launch fills instances + containers + configs +
    # states (+ an empty snapshot list), a delete cascades all of them
    # plus the instance's storage volumes, a state change updates every
    # status copy, and config/device/profile-assign edits keep the
    # listing entry and the expanded config document in step.
    # The fast container listing (``lxc list --fast``), backing
    # ``LxdContainers`` -- containers only, VMs never appear here.
    lxd_containers: list[LxdContainer] = field(default_factory=list)
    # Image alias -> fingerprint mappings, backing ``LxdImageAliases``.
    lxd_image_aliases: list[LxdImageAlias] = field(default_factory=list)
    # The cached image store, backing ``LxdImages``. A simulated copy
    # derives a deterministic fake fingerprint from sha256(source).
    lxd_images: list[LxdImage] = field(default_factory=list)
    # Per-instance expanded configuration documents, backing
    # ``LxdInstanceConfig`` (own config/devices plus the expanded_*
    # views with profile inheritance applied).
    lxd_instance_configs: dict[str, LxdInstance] = field(default_factory=dict)
    # Per-instance snapshot entries, backing ``LxdInstanceSnapshots``.
    lxd_instance_snapshots: dict[str, list[LxdSnapshot]] = field(default_factory=dict)
    # Per-instance runtime state documents, backing ``LxdInstanceState``.
    lxd_instance_states: dict[str, LxdInstanceStateData] = field(default_factory=dict)
    # The full instance listing (containers AND VMs), backing
    # ``LxdInstances``.
    lxd_instances: list[LxdInstance] = field(default_factory=list)
    # Managed and unmanaged networks, backing ``LxdNetworks``.
    lxd_networks: list[LxdNetwork] = field(default_factory=list)
    # Registered background operations, backing ``LxdOperations``. A
    # cancel or a wait prunes the id (the daemon drops finished
    # operations, and disappearance is the wait's completion signal).
    lxd_operations: list[LxdOperation] = field(default_factory=list)
    # Configuration profiles with their config/devices, backing
    # ``LxdProfiles``.
    lxd_profiles: list[LxdProfile] = field(default_factory=list)
    # Per-project configuration documents, backing ``LxdProjectConfig``.
    lxd_project_configs: dict[str, LxdProject] = field(default_factory=dict)
    # The server's projects, backing ``LxdProjects``.
    lxd_projects: list[LxdProject] = field(default_factory=list)
    # The daemon metadata document, backing ``LxdServerInfo``. Defaults
    # to {} -- a simulated daemon makes no version/capability claim
    # until a test seeds one (the fact's empty-output fallback).
    lxd_server_info: LxdServerInfoData = field(default_factory=dict)
    # The host hardware document, backing ``LxdServerResources``.
    # Defaults to {} for the same reason.
    lxd_server_resources: LxdServerResourcesData = field(default_factory=dict)
    # Storage pools and their drivers, backing ``LxdStoragePools``.
    lxd_storage_pools: list[LxdStoragePool] = field(default_factory=list)
    # Per-pool volume entries (custom AND instance/image volumes),
    # backing ``LxdStorageVolumes``.
    lxd_storage_volumes: dict[str, list[LxdStorageVolume]] = field(default_factory=dict)
    # Mounted filesystems (mount point -> {device, type, options}), backing
    # ``Mounts``. Each value is the parsed form the fact returns, with the
    # options already combined and octal escapes decoded -- the seam holds
    # whichever kernel's listing the host's ``os_kernel`` implies. Defaults
    # to {} -- a simulated machine with no mounts listed, like the baseline's
    # ``default = dict`` for a failed read. ``server.mount`` mutates it:
    # ``mount_filesystem`` records a new mount, ``remount_filesystem`` merges
    # the requested options into the entry and ``unmount_filesystem`` drops
    # the mount point, so the next step's fresh fact cache sees the change.
    mounts: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Simulated MySQL: one server per host (the connection kwargs address
    # that server, they do not key the seams). Server-wide seams hold the
    # entry lists / name-keyed dicts their facts return verbatim;
    # database-scoped seams (``mysql_indexes`` / ``mysql_tables``) are
    # keyed by database name and ``mysql_columns`` by "database.table" --
    # an absent key reads as []. ``mysql_users`` is keyed "user@host";
    # ``mysql_user_grants`` is keyed "user@host" -> grant target ->
    # privilege list, where targets carry the server's own rendering
    # (backticked "`db`.*", or "*.*" for global grants) and a role
    # membership is the backticked "`role`@`host`" target holding the
    # single "ROLE" privilege. Every fact copies each entry on read, so a
    # test can seed these directly. The ``execute_command`` arms maintain
    # them as the corresponding mysql commands would.
    # Binary-log files (SHOW BINARY LOGS), backing ``MysqlBinaryLogs``.
    mysql_binary_logs: list[MysqlBinaryLog] = field(default_factory=list)
    # Column definitions per "database.table", backing ``MysqlColumns``.
    mysql_columns: dict[str, list[MysqlColumn]] = field(default_factory=dict)
    # Active client threads (SHOW PROCESSLIST without INFO), backing
    # ``MysqlConnections``.
    mysql_connections: list[MysqlConnection] = field(default_factory=list)
    # The server's databases (name -> charset/collation), backing
    # ``MysqlDatabases``.
    mysql_databases: dict[str, MysqlDatabase] = field(default_factory=dict)
    # Storage engines (information_schema.ENGINES), backing ``MysqlEngines``.
    mysql_engines: list[MysqlEngine] = field(default_factory=list)
    # Index definitions per database, backing ``MysqlIndexes``.
    mysql_indexes: dict[str, list[MysqlIndex]] = field(default_factory=dict)
    # Installed plugins (information_schema.PLUGINS), backing ``MysqlPlugins``.
    mysql_plugins: list[MysqlPlugin] = field(default_factory=list)
    # Per-channel replica status (SHOW REPLICA STATUS), backing
    # ``MysqlReplication``.
    mysql_replication: list[MysqlReplicaStatus] = field(default_factory=list)
    # Runtime counters (SHOW GLOBAL STATUS), backing ``MysqlStatus``.
    mysql_status: dict[str, str] = field(default_factory=dict)
    # User tables per database, backing ``MysqlTables``.
    mysql_tables: dict[str, list[MysqlTable]] = field(default_factory=dict)
    # SHOW GRANTS output per "user@host" account (grant target -> the
    # sorted privilege list), backing ``MysqlUserGrants``.
    mysql_user_grants: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    # The server's accounts ("user@host" -> mysql.user attributes),
    # backing ``MysqlUsers``.
    mysql_users: dict[str, MysqlUser] = field(default_factory=dict)
    # Global system variables (SHOW GLOBAL VARIABLES), backing
    # ``MysqlVariables``.
    mysql_variables: dict[str, str] = field(default_factory=dict)
    # Network devices (interface -> the ``NetworkDevice`` entry the fact
    # returns -- {state, ether?, mtu?, ipv4?, ipv6?}), backing
    # ``NetworkDevices``. Each value is the parsed form the fact returns
    # -- an ipv4/ipv6 block holds the primary address plus its
    # mask/broadcast details and any ``additional_ips`` aliases. Defaults
    # to {} -- a simulated machine with no interfaces listed, like the baseline's
    # ``default = dict`` for a failed read.
    network_devices: dict[str, NetworkDevice] = field(default_factory=dict)
    # Listening sockets (``(protocol, port)`` -> the ``PortInfo`` record the
    # fact returns), backing ``Port`` and polled by ``server.wait``. An
    # unlisted port reads as "nothing listening", like a command whose port
    # filter matches no row; the read copies the record, so a test can seed
    # these directly. A read-only seam: a wait never mutates state (see
    # ``check_wait``), so a test that wants a port to appear seeds it between
    # steps -- or lets a command arm (``start_service``, a future listener
    # simulator) add it.
    listening_ports: dict[tuple[str, int], PortInfo] = field(default_factory=dict)
    # HTTP endpoint reads (url -> the ``HttpEndpointInfo`` record the fact
    # returns), backing ``HttpEndpoint`` and polled through ``server.wait_url``
    # with the ``EndpointReady`` predicate. An unlisted url reads as "no answer"
    # (status None, empty body), like a curl that reached nothing; the read
    # copies the record, so a test can seed these directly. A read-only seam:
    # nothing in the library serves HTTP, so no command ever mutates it -- a
    # test that wants an endpoint to become ready seeds it between steps, or
    # lets the simulated ``check_wait`` hold-or-fail at once.
    http_endpoints: dict[str, HttpEndpointInfo] = field(default_factory=dict)
    # TCP endpoint probes (``(address, port)`` -> the ``TcpEndpointInfo`` record
    # the fact returns), backing ``TcpEndpoint`` and polled through
    # ``server.wait(host=...)`` with the ``is_reachable`` predicate. An unlisted
    # endpoint reads as "not reachable", like a refused connect; the read copies
    # the record, so a test can seed these directly. A read-only seam: nothing
    # in the library serves TCP, so no command ever mutates it -- a test that
    # wants an endpoint to answer seeds it between steps, or lets the simulated
    # ``check_wait`` hold-or-fail at once.
    tcp_endpoints: dict[tuple[str, int], TcpEndpointInfo] = field(
        default_factory=dict
    )
    # Running processes (PID -> {user, state, cpu_percent, mem_percent,
    # command, args}), backing ``Processes``. Each value is the parsed form
    # the fact returns -- the seam holds the joined record regardless of
    # which kernel's ps listing ``os_kernel`` implies. Defaults to {} -- a
    # simulated machine with no processes listed, like the baseline's
    # ``default = dict`` for a failed ps read. ``server.kill`` mutates it:
    # ``kill_process`` drops the PID, so the next step's fresh fact cache
    # no longer lists the killed process.
    processes: dict[int, dict[str, Any]] = field(default_factory=dict)
    # Simulated PostgreSQL: one cluster per host. Cluster-wide seams
    # (``postgres_connections`` / ``postgres_databases`` / ``postgres_roles``
    # / ``postgres_role_memberships`` / ``postgres_settings`` /
    # ``postgres_replication`` / ``postgres_tablespaces``) hold the entry
    # lists / name-keyed dicts their facts return verbatim; database-scoped
    # seams (``postgres_default_privileges`` / ``postgres_extensions`` /
    # ``postgres_indexes`` /
    # ``postgres_privileges`` / ``postgres_publications`` /
    # ``postgres_schemas`` / ``postgres_subscriptions`` / ``postgres_tables``)
    # are keyed by database name, with the fact's default database
    # (``psql_database or "postgres"``) selecting the entry list -- an
    # absent key reads as []. Every fact copies each entry on read, so a
    # test can seed these directly. The ``execute_command`` arms maintain
    # them as the corresponding psql commands would.
    # Active client connections (pg_stat_activity without the query text),
    # backing ``PostgresqlConnections``.
    postgres_connections: list[PostgresqlConnection] = field(default_factory=list)
    # The cluster's databases (name -> pg_database metadata), backing
    # ``PostgresqlDatabases``.
    postgres_databases: dict[str, PostgresqlDatabase] = field(default_factory=dict)
    # ALTER DEFAULT PRIVILEGES grants per database, backing
    # ``PostgresqlDefaultPrivileges``.
    postgres_default_privileges: dict[str, list[PostgresqlDefaultPrivilege]] = field(
        default_factory=dict
    )
    # Installed extensions per database, backing ``PostgresqlExtensions``.
    postgres_extensions: dict[str, list[PostgresqlExtension]] = field(
        default_factory=dict
    )
    # User indexes per database, backing ``PostgresqlIndexes``.
    postgres_indexes: dict[str, list[PostgresqlIndex]] = field(default_factory=dict)
    # Object-level grants per database, backing ``PostgresqlPrivileges``.
    postgres_privileges: dict[str, list[PostgresqlPrivilege]] = field(
        default_factory=dict
    )
    # Logical-replication publications per database, backing
    # ``PostgresqlPublications``.
    postgres_publications: dict[str, list[PostgresqlPublication]] = field(
        default_factory=dict
    )
    # Streaming-replication standbys (pg_stat_replication), backing
    # ``PostgresqlReplication``.
    postgres_replication: list[PostgresqlReplicationClient] = field(
        default_factory=list
    )
    # Role-to-role grants (pg_auth_members), backing
    # ``PostgresqlRoleMemberships``.
    postgres_role_memberships: list[PostgresqlRoleMembership] = field(
        default_factory=list
    )
    # The cluster's roles (name -> pg_roles attributes), backing
    # ``PostgresqlRoles``.
    postgres_roles: dict[str, PostgresqlRole] = field(default_factory=dict)
    # Non-system schemas per database, backing ``PostgresqlSchemas``.
    postgres_schemas: dict[str, list[PostgresqlSchema]] = field(default_factory=dict)
    # Active GUC configuration (pg_settings), backing ``PostgresqlSettings``.
    postgres_settings: list[PostgresqlSetting] = field(default_factory=list)
    # Logical-replication subscriptions per database (conninfo deliberately
    # absent), backing ``PostgresqlSubscriptions``.
    postgres_subscriptions: dict[str, list[PostgresqlSubscription]] = field(
        default_factory=dict
    )
    # User tables per database, backing ``PostgresqlTables``.
    postgres_tables: dict[str, list[PostgresqlTable]] = field(default_factory=dict)
    # Tablespaces and their locations, backing ``PostgresqlTablespaces``.
    postgres_tablespaces: list[PostgresqlTablespace] = field(default_factory=list)
    # Simulated Proxmox VE: the cluster-wide guest inventory, the node the
    # login sits on, and the per-guest status, config, lock and snapshot
    # reads. The listing is keyed by VMID and holds the parsed ``QemuVm`` rows
    # the fact returns (node, name, status, mem_mib, bootdisk_gib); the four
    # per-guest seams are keyed by VMID too, and an absent key is how each
    # fact reports "this cluster has no such guest" (None).
    # ``qemu_local_node`` is the node ``pvesh get /cluster/status`` marks
    # ``local`` -- ``__post_init__`` fills it with the host's own name, so a
    # seeded row naming this node is manageable while one naming any other
    # node models a guest the cluster holds but this node cannot reach.
    # Elevated requests read the parallel ``elevated_qemu_*`` stores, because
    # ``qm`` and ``pvesh`` both talk to the local PGD socket as the invoking
    # user. Every fact copies what it returns, so a test can seed these
    # directly. The ``execute_command`` arm maintains them as the
    # corresponding ``qm`` commands would: a create or a clone fills the
    # listing row on the local node, the config and a ``stopped`` status, the
    # power verbs move the status, ``qm set`` edits the config and follows a
    # ``name=``/``memory=`` change into the listing, a resize rewrites the
    # drive's ``size=`` property, a rollback re-points ``parent`` and prunes
    # the snapshots after it, ``qm unlock`` drops the lock key, and a destroy
    # drops every trace of the guest.
    qemu_vms: dict[int, QemuVm] = field(default_factory=dict)
    elevated_qemu_vms: dict[int, QemuVm] = field(default_factory=dict)
    # The cluster node this simulated login answers for, backing
    # ``QemuLocalNode``. Left empty so ``__post_init__`` can derive it from the
    # host's own name; seeding a different one declares the host to sit on
    # that node, so every row naming its own name becomes remote.
    qemu_local_node: str = ""
    elevated_qemu_local_node: str = ""
    # One guest's QMP status (``qm status``), backing ``QemuVmStatus``. A
    # suspended guest still has its qemu process, so only the fully down
    # states stop being ``running`` for the power verbs.
    qemu_vm_status: dict[int, str] = field(default_factory=dict)
    elevated_qemu_vm_status: dict[int, str] = field(default_factory=dict)
    # One guest's effective configuration (``qm config``), backing
    # ``QemuVmConfig``.
    qemu_vm_config: dict[int, dict[str, str]] = field(default_factory=dict)
    elevated_qemu_vm_config: dict[int, dict[str, str]] = field(default_factory=dict)
    # One guest's snapshot names (``qm listsnapshot`` without the ``current``
    # pseudo entry), backing ``QemuVmSnapshots``.
    qemu_vm_snapshots: dict[int, list[str]] = field(default_factory=dict)
    elevated_qemu_vm_snapshots: dict[int, list[str]] = field(default_factory=dict)
    # The lock one guest holds (the ``lock`` key ``qm config`` prints), keyed
    # by VMID and backing ``QemuVmLock``. Only locked guests appear: an absent
    # key is an unlocked guest, which the fact reports as None -- the same
    # answer an absent guest gives, so callers read ``QemuVms``/``QemuVmStatus``
    # for existence. ``qm unlock`` drops the entry.
    qemu_vm_lock: dict[int, str] = field(default_factory=dict)
    elevated_qemu_vm_lock: dict[int, str] = field(default_factory=dict)
    # The next free VMID (``pvesh get /cluster/nextid``), backing
    # ``QemuNextVmId``. Defaults to the datacenter's lower bound -- a real
    # cluster always answers, and a fixed default keeps simulated reads
    # deterministic. A read-only seam: creating a guest does not consume the
    # prediction (``qm create`` with an explicit VMID is what the module
    # issues), so no command arm touches it.
    qemu_next_vm_id: int = 100
    elevated_qemu_next_vm_id: int = 100
    # Decoded SMBIOS tables (section title -> the field dict the fact
    # returns), backing ``SmbiosInfo``. Each field value is a raw string,
    # except a multi-item field (e.g. ``Characteristics``) whose value is
    # the list of item strings. Defaults to {} -- a simulated machine
    # whose dmidecode read fails (no binary, no root or passwordless
    # sudo), like the fact's {} fallback for a failed read.
    smbios_info: dict[str, dict[str, str | list[str]]] = field(default_factory=dict)
    # The system timezone (the ``readlink -f /etc/localtime | sed`` answer),
    # backing ``Timezone``. Named ``os_timezone`` with the os_ prefix (like
    # ``os_kernel``) so it stays clear of any inventory field. Defaults to
    # The baseline's own fact fixture timezone -- a real machine always resolves
    # ``/etc/localtime``, and a fixed default keeps simulated reads
    # deterministic. ``set_timezone`` (the simulated ``server.timezone``
    # effect) replaces it, so a repeat timezone set is a no-op.
    os_timezone: str = "Europe/Amsterdam"
    # The current user's name (the ``echo $USER`` answer), backing ``User``.
    # Named ``os_user`` with the os_ prefix (like ``os_env``) so it stays
    # clear of the inventory's ``connection.user`` login name. Defaults to
    # ``root`` -- a real machine always answers ``echo $USER``, and a fixed
    # default keeps simulated reads deterministic (the baseline ships no fixture
    # for this fact).
    os_user: str = "root"
    # System users (username -> the details dict ``Users`` returns -- home,
    # comment, shell, group, groups, uid, gid, lastlog, login_time,
    # password), backing ``Users``. Named ``os_users`` with the os_ prefix
    # (like ``os_user``) so it stays clear of the inventory's
    # ``connection.user`` login name. Defaults to {} -- a simulated machine
    # with no users listed, like the baseline's ``default = dict`` for a failed
    # or empty read. ``add_user``/``modify_user``/``remove_user`` (the
    # simulated ``useradd``/``usermod``/``userdel`` behind ``server.user``)
    # mutate it.
    os_users: dict[str, dict[str, Any]] = field(default_factory=dict)
    # The seconds since boot (the parsed ``cut -d. -f1 /proc/uptime`` answer,
    # or the BSD now-minus-boottime difference), backing ``Uptime``. Defaults
    # to the baseline's own fact fixture uptime (86400 -- one day) -- a real
    # machine always answers with an uptime, and a fixed default keeps
    # simulated reads deterministic.
    uptime_seconds: int = 86400
    # Resolvable commands (command name -> the path ``command -v`` prints),
    # backing ``Which``. An absent command reads as None, like the swallowed
    # non-zero exit of ``command -v nosuchcommand || true``. Defaults to {} --
    # a simulated machine resolves no commands until a test names them.
    command_paths: dict[str, str] = field(default_factory=dict)
    # Whether the account applets are BusyBox applets, backing the server-local
    # ``_BusyboxApplets`` probe behind ``server.group``/``server.user`` (issue
    # #89). Modelled as its own flag rather than derived from ``command_paths``
    # because that seam stores what ``command -v`` prints, not where a symlink
    # lands, so it cannot express "``addgroup`` resolves to the busybox binary"
    # -- the exact distinction the probe exists to make, since an Ubuntu host
    # carries both a busybox binary and a Perl ``adduser``. Defaults to False --
    # a simulated host using the shadow ``groupadd``/``useradd`` tools, which is
    # every non-Alpine layout and what a test not naming BusyBox should get.
    busybox_applets: bool = False
    # Whether the ``sysctl`` binary is the BusyBox applet, backing the
    # ``sysctl_d``-local ``_BusyboxSysctl`` probe that selects the whole-system
    # reload rendering. Its own flag for the same reason as ``busybox_applets``:
    # ``command_paths`` records what ``command -v`` prints, not that a symlink
    # lands on the busybox binary. Defaults to False -- a procps host running
    # ``sysctl --system``, which is every Ubuntu and Enterprise Linux layout.
    busybox_sysctl: bool = False
    # Ruff's version banner token and executable path, backing ``RuffVersion``
    # and ``RuffPath``. Empty-string defaults project to None, modelling a host
    # without Ruff while keeping the seam-first fact reads offline. The install
    # and uninstall mutators maintain both fields together.
    ruff_version: str = ""
    ruff_path: str = ""
    # Ruff's JSON diagnostics and formatter diff, backing ``RuffCheckIssues`` and
    # ``RuffFormatDiff``. Defaults model a clean, already-formatted checkout; the
    # lint/format command mutators remove only the state their command can fix.
    ruff_check_issues: list[dict[str, Any]] = field(default_factory=list)
    ruff_format_diff: str = ""
    # Installed rustup toolchains (toolchain name -> is the default),
    # backing ``RustupToolchains`` -- the channel half of each entry is
    # derived from the name, so the store cannot contradict it -- and
    # ``RustupDefaultToolchain``, which projects the flagged entry through
    # ``RustupToolchains.process``. Defaults to {} -- a simulated machine
    # with rustup but no toolchains installed. Keys are the qualified names
    # ``rustup toolchain list`` prints (``stable-x86_64-unknown-linux-gnu``
    # for an alias install of ``stable``, see ``_qualify_rustup_toolchain``);
    # a test may also seed qualified names directly. The fact's
    # ``rustup_home`` argument does not filter the store (the
    # ``GoInstalledSDKs`` rule).
    # ``install_rustup_toolchains``/``remove_rustup_toolchains``/
    # ``set_rustup_default`` (the ``rustup.toolchains`` mutators) maintain
    # it; they resolve a command's alias through the operation's own
    # ``_toolchain_matches`` rule.
    rustup_toolchains: dict[str, bool] = field(default_factory=dict)
    # Installed target triples (toolchain name -> target list, the empty
    # string keying the *active* toolchain what an argument-less
    # ``RustupTargets`` read asks for), backing ``RustupTargets``. An
    # absent key reads as [], like a toolchain with no targets beyond its
    # own or none installed at all. Defaults to {}.
    # ``add_rustup_targets``/``remove_rustup_targets`` (the
    # ``rustup.targets`` mutators) maintain it; a test may also seed it
    # directly; the read copies and sorts the list.
    rustup_targets: dict[str, list[str]] = field(default_factory=dict)
    # Installed component names (the ``rustup_targets`` keying: toolchain
    # name -> component list, the empty string keying the active
    # toolchain), backing ``RustupComponents``. An absent key reads as [],
    # and defaults to {}. ``add_rustup_components``/
    # ``remove_rustup_components`` (the ``rustup.components`` mutators)
    # maintain it; a test may also seed it directly; the read copies and
    # sorts the list.
    rustup_components: dict[str, list[str]] = field(default_factory=dict)
    # Simulated SELinux booleans (name -> on/off bool), backing ``Booleans``
    # (the whole map) and ``SEBoolean`` (one name projected to "on"/"off",
    # an absent name ""). ``set_selinux_boolean`` (the simulated
    # ``setsebool``) edits it.
    selinux_booleans: dict[str, bool] = field(default_factory=dict)
    # The runtime context of labelled paths (path -> SeContext), backing
    # ``FileContext``. ``chcon_path`` (the simulated ``chcon``) edits the
    # named components; ``relabel_path`` (the simulated ``restorecon``)
    # reapplies the fcontext database to them.
    selinux_file_contexts: dict[str, SeContext] = field(default_factory=dict)
    # Persistent fcontext database rules (target expression -> SeContext),
    # backing ``FileContextMapping``. ``manage_selinux_fcontext`` (the
    # simulated ``semanage fcontext -a/-m/-d``) edits it; a new rule seeds
    # the stock ``system_u:object_r:<type>:s0`` context.
    selinux_fcontext_mappings: dict[str, SeContext] = field(default_factory=dict)
    # Port type labels (protocol -> port -> type), backing ``SEPorts`` (the
    # whole map, optionally filtered) and ``SEPort`` (one pair projected).
    # ``manage_selinux_port`` (the simulated ``semanage port -a/-m/-d``)
    # edits it, dropping a protocol left empty.
    selinux_ports: dict[str, dict[int, str]] = field(default_factory=dict)
    # The SELinux status record, backing ``Mode``. Defaults to an
    # enforcing/targeted host; ``set_selinux_mode`` (the simulated
    # ``setenforce``) edits the runtime ``mode`` key only, mirroring
    # setenforce's runtime-only effect, while ``install_selinux_config_file``
    # (the ``selinux.config`` install) refreshes ``config_mode`` from the
    # installed file's SELINUX assignment -- sestatus reads the file live.
    selinux_mode: ModeInfo = field(
        default_factory=lambda: ModeInfo(
            mode="enforcing", config_mode="enforcing", policy="targeted"
        )
    )
    # One bool per configured boot entry (True means no ``selinux=0``),
    # backing ``KernelEnabled``. The non-None default keeps unseeded fact
    # reads offline; an empty or mixed tuple projects to None. The grubby
    # mutator replaces it with one uniform entry state.
    selinux_kernel_entries: tuple[bool, ...] = (True,)
    # Linux login -> SELinux user mappings, backing ``SELogin``.
    # ``manage_selinux_login`` (the simulated ``semanage login -a/-m/-d``)
    # edits it.
    selinux_logins: dict[str, SeLogin] = field(default_factory=dict)
    # SELinux user definitions (seuser -> SeUser), backing ``SEUser``. A
    # read-only seam: no operation manages user definitions, so a test
    # seeds it directly.
    selinux_users: dict[str, SeUser] = field(default_factory=dict)
    # Installed policy modules, backing ``Modules``. The semodule mutators
    # edit it: install appends an enabled instance, remove drops the
    # priority's instance, enable/disable flips every instance of the name.
    selinux_modules: list[Module] = field(default_factory=list)
    # Permissive domain exemptions, backing ``PermissiveDomains``.
    # ``manage_selinux_permissive`` (the simulated ``semanage permissive
    # -a/-d``) edits it.
    selinux_permissive_domains: list[str] = field(default_factory=list)
    # Per-package snap identity (package name -> the ``SnapPackageInfo`` dict
    # ``SnapPackage`` returns -- name, publisher, snap_id, channel, version),
    # backing ``SnapPackage`` and, through its key set, the ``SnapPackages``
    # name list (``SnapPackages`` projects ``list(store)``, so the two snap
    # facts can never disagree on a simulated host). A name absent from the
    # mapping reads as None, like an absent package printing no tracked
    # ``snap info`` row. Named with
    # the snap_ prefix and kept in its own store so the snap-side state never
    # mixes with the apk/apt/dnf package-detail seams. Defaults to {} -- a
    # simulated machine with no snaps installed. ``install_snap_packages``,
    # ``remove_snap_packages`` and ``refresh_snap_packages`` (the simulated
    # ``snap.package``) maintain it; a test may also seed it directly.
    snap_package_info: dict[str, SnapPackageInfo] = field(default_factory=dict)
    # Snap configuration, keyed by snap name (or the virtual ``system``
    # namespace). ``SnapOptions`` copies the selected mapping and
    # ``set_snap_options`` maintains it, so a repeated configuration request is
    # a no-op through the next step's fresh fact cache.
    snap_options: dict[str, dict[str, str]] = field(default_factory=dict)
    # Socket metadata (path -> the stat dict ``Socket`` returns -- the
    # same shape as ``file_stats`` -- or False for a path that exists but
    # is not a socket), backing ``Socket``. A separate store from
    # ``file_stats``/``directory_stats``/``link_stats`` because a metadata
    # dict carries no type flag, so one store cannot answer the
    # socket-typed question for the same path. Keys are the caller-supplied
    # path strings verbatim, ``~/...`` prefixes included; an absent key
    # reads as None, like a missing path. A read-only seam: a test seeds
    # it directly; the read copies the dict.
    socket_stats: dict[str, dict[str, Any] | bool] = field(default_factory=dict)
    # SSH key-pair fingerprints (the ``ssh-keygen -lf`` answers backing
    # ``SshKeyPair``), keyed by username for the default
    # ``~user/.ssh/id_rsa.pub`` path and by the literal public-key path for
    # explicit reads (the ``AuthorizedKeys`` seam convention). An absent key
    # reads as None, like a missing key pair. ``generate_ssh_keypair`` (the
    # simulated ``ssh-keygen`` behind ``server.ssh_keypair``) stores under
    # the generated public path, which is the shape the operation always
    # re-reads, so a repeat run sees the pair and no-ops; a test can also
    # seed it directly.
    ssh_key_pairs: dict[str, str] = field(default_factory=dict)
    # Sysctl settings (key -> the parsed value ``Sysctl`` returns -- an int,
    # a string, or a list of ints/strings), backing the relocated
    # ``sysctl.Sysctl`` fact. A keys filter selects the named settings; an
    # absent key reads as missing, like the swallowed ``sysctl nosuchkey``
    # error. Defaults to {} -- a simulated machine with no settings listed,
    # like the baseline's ``default = dict`` for an empty or failed read.
    # ``set_sysctl`` (the simulated ``sysctl -w`` behind ``sysctl.setting``)
    # and ``reload_sysctl_file`` (the ``sysctl -p`` arm) mutate it; the
    # demo-side ``sysctl`` recipe step stays a raw ``StringCommand`` with no
    # simulated effect.
    sysctls: dict[str, Any] = field(default_factory=dict)
    # Fail2ban facts and runtime mutations. Parameterized stores are keyed by
    # jail; set/unban keep the banned list and status counters in sync.
    fail2ban_jails: list[str] = field(default_factory=list)
    elevated_fail2ban_jails: list[str] = field(default_factory=list)
    fail2ban_banned_ips: dict[str, list[str]] = field(default_factory=dict)
    elevated_fail2ban_banned_ips: dict[str, list[str]] = field(default_factory=dict)
    fail2ban_jail_status: dict[str, Fail2banJailStatusInfo] = field(
        default_factory=dict
    )
    elevated_fail2ban_jail_status: dict[str, Fail2banJailStatusInfo] = field(
        default_factory=dict
    )
    # Tailscale node state backing TailscaleStatus, TailscaleIPs,
    # TailscalePeerCount and TailscalePrefs. Elevated requests read the matching
    # elevated_* stores. Defaults model a stopped, unauthenticated node.
    tailscale_status: dict[str, Any] = field(
        default_factory=lambda: {
            "backend_state": "Stopped",
            "self_dns_name": "",
            "tailscale_ips": [],
            "current_tailnet": "",
            "online": False,
        }
    )
    elevated_tailscale_status: dict[str, Any] = field(
        default_factory=lambda: {
            "backend_state": "Stopped",
            "self_dns_name": "",
            "tailscale_ips": [],
            "current_tailnet": "",
            "online": False,
        }
    )
    tailscale_ips: list[str] = field(default_factory=list)
    elevated_tailscale_ips: list[str] = field(default_factory=list)
    tailscale_peer_count: int = 0
    elevated_tailscale_peer_count: int = 0
    tailscale_prefs: dict[str, Any] = field(
        default_factory=lambda: {
            "advertise_routes": [],
            "advertise_exit_node": False,
            "accept_routes": False,
            "accept_dns": False,
            "shields_up": False,
            "ssh_enabled": False,
            "want_running": False,
        }
    )
    elevated_tailscale_prefs: dict[str, Any] = field(
        default_factory=lambda: {
            "advertise_routes": [],
            "advertise_exit_node": False,
            "accept_routes": False,
            "accept_dns": False,
            "shields_up": False,
            "ssh_enabled": False,
            "want_running": False,
        }
    )
    # Simulated systemd visibility -- the read-side seams for the seven
    # reemote-original facts (the two the baseline ports project the
    # ``services``/``enabled_services`` stores above, plus the
    # ``systemd_reload_pending`` store backing
    # ``SystemdNeedDaemonReload``). A test seeds the fact-only ones
    # directly; those facts issue no write command, so no
    # ``execute_command`` arm maintains them (``systemd_reload_pending`` is
    # the exception: the file installs and the ``daemon-reload`` arm
    # maintain it -- see below). The
    # ``mask``/``preset`` operations (which change a unit's boot state) do
    # mutate ``systemd_unit_files`` -- see their execute_command arms. The
    # scope flags (user_mode/machine/user_name) are ignored: one system-scope
    # store per fact, a documented approximation the real transport renders
    # faithfully.
    #
    # A unit's dependency edges (full unit name -> property -> unit-name
    # list), backing ``SystemdDependencies``. An absent unit reads as {}; the
    # read copies each list.
    systemd_dependencies: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    # The failed-unit table (the parsed ``SystemdFailedUnit`` entries),
    # backing ``SystemdFailedUnits``. Defaults to [] -- a healthy host with no
    # failed units; the read copies each entry dict.
    systemd_failed_units: list[SystemdFailedUnit] = field(default_factory=list)
    # The ``is-system-running`` health word (``running``/``degraded``/...),
    # backing ``SystemdSystemState``. The empty-string default projects to
    # ``unknown`` -- a simulated host whose systemctl could not be read.
    systemd_system_state: str = ""
    # The ``*.timer`` schedule (timer unit name -> ``SystemdTimer`` entry),
    # backing ``SystemdTimers``; the read copies each entry dict.
    systemd_timers: dict[str, SystemdTimer] = field(default_factory=dict)
    # The installed unit files (unit name -> ``SystemdUnitFile`` state/preset),
    # backing ``SystemdUnitFiles`` and read by the ``preset`` operation; the
    # ``mask``/``unmask``/``preset`` arms mutate the named unit's state.
    systemd_unit_files: dict[str, SystemdUnitFile] = field(default_factory=dict)
    # A unit's curated ``systemctl show`` properties (full unit name -> the
    # raw Key=Value dict), backing ``SystemdUnitProperties``. An absent unit
    # reads as {}; the read copies the property dict. The ``mask``/``unmask``/
    # ``preset`` arms also update the unit's ``UnitFileState`` here (the ``mask``
    # operation reads it for idempotence), keeping it in sync with
    # ``systemd_unit_files``.
    systemd_unit_properties: dict[str, dict[str, str]] = field(default_factory=dict)
    # A unit's full ``systemctl show`` status (full unit name -> raw property
    # dict), backing ``SystemdUnitStatus``. An absent unit reads as {}; the read
    # copies the property dict.
    systemd_unit_status: dict[str, dict[str, str]] = field(default_factory=dict)
    # The units whose loaded fragment changed on disk since the last simulated
    # ``daemon-reload`` (full unit names), backing the staleness half of
    # ``SystemdNeedDaemonReload`` and the state-gated
    # ``daemon_reload``/``service(daemon_reload=True)`` reads. The simulation
    # models systemd's stale cached fragment: a unit file or drop-in installed
    # under a ``/systemd/system/`` or ``/systemd/user/`` path joins the set
    # (``install_file``/``install_systemd_conf_file``) when the host has no
    # loaded state modelled for that unit or when the written path is the
    # loaded one, and a simulated ``systemctl daemon-reload`` clears it.
    # Defaults to the empty set -- nothing stale, the converged answer.
    systemd_reload_pending: set[str] = field(default_factory=set)
    # Pending units written through the user/global unit-file tree. Retaining
    # that scope lets a simulated reload resolve the user load roots even when
    # the unit had no loaded fragment to infer it from.
    systemd_reload_pending_user_units: set[str] = field(
        default_factory=set, kw_only=True
    )
    # What the simulated manager has loaded, the read-side model
    # ``SystemdNeedDaemonReload`` compares the simulated disk against (issue
    # #75): ``systemd_loaded_fragments`` is the unit -> ``FragmentPath`` answer
    # and ``systemd_loaded_dropins`` the unit -> ``DropInPaths`` answer. A unit
    # absent from the fragment store models a host that describes no loaded
    # state for it (the permissive default every pre-issue-75 test relies on);
    # an empty string models a loaded unit with no fragment of its own (a
    # transient or generated one), which nothing can shadow. A simulated
    # ``daemon-reload`` re-resolves both from the disk stores, so a shadowing
    # override converges. A test seeds them to model a packaged unit a role is
    # about to shadow.
    systemd_loaded_fragments: dict[str, str] = field(default_factory=dict)
    systemd_loaded_dropins: dict[str, list[str]] = field(default_factory=dict)
    # The ``systemctl --version`` banner (a partial/empty dict normalizes to
    # version None), backing ``SystemdVersion``. Defaults to {} -- a simulated
    # host whose systemctl could not be read.
    systemd_version: dict[str, Any] = field(default_factory=dict)
    # systemd-journald runtime reads. Configuration and storage mode derive
    # from the shared remote_files/directory_stats stores; these two fields
    # back the direct journalctl probes and the vacuum mutation.
    journald_disk_usage: int = 0
    journald_verify_status: bool = False
    # Simulated Podman Quadlet -- the seams the five quadlet facts read
    # (``QuadletLint`` keeps one per privilege identity) and the seven quadlet
    # descriptors mutate. ``quadlet_generator_path`` is the located
    # generator binary (the ``QuadletGeneratorPath`` answer); it defaults to the
    # canonical Debian/Ubuntu path so an unseeded host "has Quadlet installed"
    # and ``validate`` does not raise -- a test sets it to ``""`` to model an
    # absent generator (the fact projects ``""`` to None). ``quadlet_units``
    # (source filename -> ``{"type", "mtime"}``) backs ``QuadletUnits`` and is
    # mutated by the file install/remove arms; ``quadlet_generated_units``
    # (generated systemd unit name -> ``QuadletGeneratedUnit``) backs
    # ``QuadletGeneratedUnits`` and is mutated by the systemctl arm; an empty
    # record models a unit the manager has not generated. ``quadlet_lint`` is the
    # generator's dry-run stderr lines for a login-user read (``QuadletLint``),
    # ``elevated_quadlet_lint`` the answer for a flagged read -- the one that sees
    # past the root-only ``/run/containers`` runtime root on the RedHat family
    # (issue #117); both are read-only seams a test seeds. ``quadlet_linger`` is
    # the set of users with lingering enabled
    # (``UserLingerEnabled``), also read-only. Source-file contents ride the
    # shared ``remote_files`` store (the ``_QuadletConfFile`` read-back) and
    # directory mode/owner the shared ``directory_stats`` store (the
    # ``_QuadletDirectory`` read), so a simulated write converges.
    quadlet_generator_path: str = "/usr/lib/systemd/system-generators/podman-system-generator"
    quadlet_units: dict[str, dict[str, Any]] = field(default_factory=dict)
    quadlet_generated_units: dict[str, QuadletGeneratedUnit] = field(default_factory=dict)
    quadlet_lint: list[dict[str, str]] = field(default_factory=list)
    elevated_quadlet_lint: list[dict[str, str]] = field(default_factory=list)
    quadlet_linger: set[str] = field(default_factory=set)
    # Simulated systemd-networkd: the link table ``NetworkdLinks`` reads
    # (interface name -> ``NetworkdLinkInfo``, the same record the fact
    # returns), which is what ``link_state`` reconciles against. Defaults to {}
    # -- an unseeded host knows no links, so ``link_state`` raises
    # ``OperationError`` instead of guessing that an unknown name is already
    # down. The read copies the table; ``apply_networkctl_action`` (the
    # ``networkctl up``/``down`` arm) flips the named links' ``up`` flag. Unit
    # files and manager-config drop-ins ride the shared
    # ``remote_files``/``file_stats`` stores, so a simulated install converges
    # there.
    networkd_links: dict[str, NetworkdLinkInfo] = field(default_factory=dict)
    # Simulated ufw: the status record backing ``UfwStatus`` (the active
    # flag, the logging level word and the three default policies).
    # Defaults to the inactive/empty record -- an unseeded host reads like
    # an inactive or uninstalled ufw (the fact's unprivileged answer).
    # ``set_ufw_state`` (the enable/disable arm), ``set_ufw_default_policy``
    # and ``set_ufw_logging`` mutate it; ``reset_ufw`` restores the empty
    # record alongside the ruleset.
    ufw_status: UfwStatusInfo = field(
        default_factory=lambda: UfwStatusInfo(
            active=False,
            logging="",
            default_incoming="",
            default_outgoing="",
            default_routed="",
        )
    )
    # The numbered ruleset backing ``UfwRules`` -- ``UfwRule`` entries in
    # listing order (the v4 section then the v6 twins, as ``ufw status
    # numbered`` prints them; ``manage_ufw_rule`` renumbers after every
    # mutation). Defaults to [] -- an inactive firewall reports no rules.
    ufw_rules: list[UfwRule] = field(default_factory=list)
    # Installed application profile names backing ``UfwApplications`` (the
    # ``ufw app list`` answer, the names ``ufw.rule(app=...)`` references).
    # A read-only seam: no operation installs profiles, so a test seeds it
    # directly.
    ufw_applications: list[str] = field(default_factory=list)
    # Side effects of installing a package: package -> {link src: target}
    # and package -> {file path}. This is what lets the demo reproduce the
    # design doc section 9 trace: installing a package creates the default
    # site's link or ships files (e.g. httpd's welcome.conf), which the
    # *next* operation then sees because the fact cache is recreated per
    # step.
    installs_links: dict[str, dict[str, str]] = field(default_factory=dict)
    installs_files: dict[str, set[str]] = field(default_factory=dict)

    # Netplan configuration seams. ``netplan_config`` is the *merged YAML text*
    # the ``netplan get`` command prints -- what ``NetplanConfig`` returns and
    # what ``NetplanRenderer`` walks a dotted path through -- so an unseeded
    # host reads the empty document as ``None`` (no netplan configuration),
    # never as a refused read. The managed files themselves live in the shared
    # ``remote_files`` store, which is what ``NetplanFiles`` lists and
    # ``NetplanFile`` reads back after a simulated install. A test seeds this
    # text to model configuration another writer (cloud-init, a vendor image)
    # left behind; no ``execute_command`` arm maintains it, because netplan's
    # ``generate``/``apply`` render ``/run`` state the simulation does not model.
    netplan_config: str = ""

    # WireGuard live interfaces, backing ``WireguardInterfaces``. Starts empty;
    # tests seed the active interface names directly (the simulation does not
    # create kernel devices when systemd starts a wg-quick unit).
    wireguard_interfaces: list[str] = field(default_factory=list)
    # Interface -> derived public key, backing ``WireguardPublicKey``. The
    # keypair mutator installs a deterministic fake public key alongside the
    # private bytes in remote_files; it never overwrites an existing entry.
    wireguard_public_keys: dict[str, str] = field(default_factory=dict)
    # Checksums of configurations applied by sync_wireguard_peers, used to
    # converge hostname endpoints that wg dump reports as numeric addresses.
    wireguard_peer_config_checksums: dict[str, str] = field(default_factory=dict)
    # Interface -> peer public key -> ``WireguardPeerInfo``, backing
    # ``WireguardPeers``. ``sync_wireguard_peers`` replaces the selected
    # interface's peer table from the config parser, preserving counters for
    # peers that remain present and giving new peers zeroed counters.
    wireguard_peers: dict[str, dict[str, WireguardPeerInfo]] = field(default_factory=dict)
    # Interface -> active/enabled record, backing ``WireguardServiceState``.
    # The service mutator mirrors changes into services/enabled_services too.
    wireguard_service_states: dict[str, dict[str, bool | str]] = field(default_factory=dict)
    # Tool availability and IPv4 forwarding, backing the private installation
    # probes used by ``install_wireguard``. Non-None defaults keep unseeded
    # simulated reads offline.
    wireguard_installed: bool = False
    wireguard_ip_forward: bool = False
    # Module availability backing ``PamU2fInstalled``; non-None so reads stay offline.
    pam_u2f_installed: bool = False
    # Installed Smallstep binaries (binary name -> version), backing
    # ``StepCaVersion`` and ``StepCliVersion``. The empty default projects to
    # None for both facts; ``install_step_binaries`` records the pinned version.
    step_versions: dict[str, str | None] = field(default_factory=dict)
    # Local certificate metadata (certificate path -> the record
    # ``StepCaCertInfo`` returns). The read copies the record.
    step_certs: dict[str, StepCaCertMetadata] = field(default_factory=dict)
    # Installed logrotate version, backing ``LogrotateVersion``. The empty
    # default projects to None, modelling a host without the binary.
    logrotate_version: str = ""


    # Canned action answers (the exact shell string -> the ``Result``-shaped
    # ``{exit_status, stdout, stderr}`` record a ``gather_action`` call
    # returns), backing ``_run_shell``. Keyed like ``find_results``: the key
    # is the *exact* shell the action rendered -- the ``Shell`` ``command``
    # verbatim (its ``env`` prefix included), a ``Script`` gather's full
    # ``sh -c`` wrapper, an escalated gather's ``sudo``/``doas``/``su``
    # rendering -- because a prefix-insensitive key could answer a different
    # question than the one asked. A read-only seam: a test seeds it
    # directly; no ``execute_command`` mutator maintains it.
    shell_results: dict[str, Result] = field(default_factory=dict)
    # Every shell string ``_run_shell`` has been asked to run, verbatim and
    # in order. Lets a test prove an action ran -- and ran exactly once per
    # pass -- and shows the exact key to seed when ``UnseededShellResult``
    # fires. A recorder, not state: only the test reads it back.
    ran_shells: list[str] = field(default_factory=list)

    # The escalation tools this simulated host ships, in the shape
    # ``Host.privilege_tool_probe`` answers them: ``{"sudo": "usable"}`` is the
    # ordinary passwordless-sudo fleet, ``{"doas": "usable"}`` the sudo-less
    # Alpine target issue #78 is about, ``{"sudo": "present"}`` a sudo that
    # wants a password the inventory may still carry, and ``{}`` a host with
    # nothing to elevate with at all. Defaults to a usable sudo so an unseeded
    # host picks the tool every pre-issue-78 test assumed.
    privilege_tools: dict[str, PrivilegeToolState] = field(
        default_factory=lambda: {"sudo": "usable"}
    )

    def __post_init__(self) -> None:
        """Fill the Proxmox locality seam from the host's own name.

        ``qemu_local_node`` cannot carry a static default: it has to name the
        host it belongs to, or a row a test seeds would read as remote and
        every ``qm`` operation would refuse it. Deriving it here keeps the
        simulation a one-node cluster until a test says otherwise, and an
        explicitly seeded name is left alone (on both identities).
        """
        if not self.qemu_local_node:
            self.qemu_local_node = self.name
        if not self.elevated_qemu_local_node:
            self.elevated_qemu_local_node = self.name

    # Action transport seam: ``reemote.actions.gather_action``'s
    # ``Shell``/``Script`` fan-out reaches it through
    # ``run_shell_result``/``run_shell_privileged_result``. The command seam
    # below is the apply-path counterpart.

    async def _run_shell(self, shell: str) -> Any:
        """Answer one action shell from the ``shell_results`` seam.

        Overrides the inherited real transport (``Host._run_shell`` ->
        ``connect()`` -> asyncssh) so ``gather_action``'s ``Shell`` and
        ``Script`` fan-out runs offline. Every shell is recorded verbatim
        in ``ran_shells``; the answer comes from ``shell_results`` keyed by
        the exact shell string, and a command absent from the map raises
        ``UnseededShellResult`` rather than silently succeeding -- a new
        action read must never pass unseeded.
        """
        self.ran_shells.append(shell)
        record = self.shell_results.get(shell)
        if record is None:
            raise UnseededShellResult(
                f"host {self.name}: no shell_results entry for the action "
                f"shell {shell!r} -- seed host.shell_results[{shell!r}] with "
                "a {'exit_status': int, 'stdout': str, 'stderr': str} record"
            )
        return SimpleNamespace(
            exit_status=record["exit_status"],
            stdout=record["stdout"],
            stderr=record["stderr"],
        )

    async def privilege_tool_probe(self, tool: str) -> PrivilegeToolState:
        """Answer the escalation-tool probe from the ``privilege_tools`` seam.

        Overrides the inherited probe -- which runs ``sudo -n true`` over the
        real transport and would raise ``UnseededShellResult`` here -- so the
        tool an elevated read picks is pinned offline rather than inferred
        from a shell the simulation cannot run. A test seeds the seam to model
        its target's fleet, and ``run_shell_privileged_auto`` renders from
        that answer: a doas-only host elevates through ``doas -n``, and a host
        shipping nothing raises ``PrivilegeUnavailableError`` so a fact can
        degrade to its documented "reports as absent" answer.
        """
        return self.privilege_tools.get(tool, "absent")

    # Command seam: reemote.drivers.send_command forwards here. The match
    # on the typed descriptors lives in the test framework, not the library.

    def execute_command(
        self,
        cmd: Command,
        *,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> None:
        """Apply the simulated effect of a command descriptor.

        A raw ``StringCommand`` is accepted but has no simulated effect; an
        unknown descriptor is a hard error so new command types cannot be
        silently ignored.

        ``sudo``/``su``/``doas`` are the request's resolved escalation flags,
        which ``send_command`` forwards (issue #86). Almost every mutator is
        identity-blind -- an installed package is installed for everyone -- but a
        descriptor that acts on the *invoking* user has to mutate the state that
        user owns. ``CrontabInstallCommand`` selects that user's crontab, while
        Podman commands select separate rootless and rootful Podman stores.
        """
        elevated = sudo or su or doas
        match cmd:
            case ApkHoldCommand(packages=packages, present=False):
                self.unhold_apk_packages(packages)
            case ApkHoldCommand(packages=packages):
                self.hold_apk_packages(packages)
            case ApkInstallCommand(packages=packages):
                self.install_apk_packages(packages)
            case ApkPurgeCommand():
                self.autoremove_apk_packages()
            case ApkRemoveCommand(packages=packages):
                self.remove_apk_packages(packages)
            case ApkRepoInstallCommand(spool=spool, dest=dest):
                self.install_apk_repo_file(spool, dest)
            case ApkRepoUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case ApkSystemUpgradeCommand():
                self.system_upgrade_apk_packages()
            case ApkUpdateCommand():
                pass  # the simulation tracks no repository-index metadata
            case ApkUpgradeCommand():
                pass  # the simulation tracks no newer versions to upgrade to
            case ApkVirtualCommand(tag=tag, packages=packages, present=False):
                self.remove_apk_virtual(tag, packages)
            case ApkVirtualCommand(tag=tag, packages=packages):
                self.add_apk_virtual(tag, packages)
            case FluentBitPackageCommand(manager=manager, version=version, present=present):
                package = "fluent-bit" if version is None else f"fluent-bit={version}"
                if present:
                    if manager == "apt":
                        self.install_apt_packages((package,))
                    elif manager == "dnf":
                        self.install_packages((package,))
                    else:
                        self.install_apk_packages((package,))
                    self.fluent_bit_version = version or "0.0.0"
                else:
                    self.remove_apt_packages(("fluent-bit",))
                    self.remove_packages(("fluent-bit",))
                    self.remove_apk_packages(("fluent-bit",))
                    self.fluent_bit_version = ""
            case DnfInstallCommand(packages=packages):
                self.install_packages(packages)
            case DnfDowngradeCommand(packages=packages):
                self.downgrade_packages(packages)
            case DnfRemoveCommand(packages=packages):
                self.remove_packages(packages)
            case DnfUpdateCommand(packages=packages, exclude=excluded):
                self.update_packages(packages, excluded)
            case DnfCleanCommand() | DnfMakecacheCommand():
                pass  # the simulation tracks no repository-index metadata
            case DnfRepoUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case DnfRepoInstallCommand(spool=spool, dest=dest, mode=mode):
                self.install_repo_file(spool, dest, int(mode))
            case DnfRepoRemoveCommand(path=path):
                self.remove_repo_file(path)
            case RpmInstallCommand(src=src):
                self.install_rpm(src)
            case DebInstallCommand(src=src):
                self.install_deb(src)
            case AptInstallFixCommand():
                self.apt_broken_packages.clear()
                self.apt_broken_dependencies = False
            case AptBuildDepCommand():
                # The dependency set is not modeled, but a successful repair
                # leaves nothing for the matching build-dep dry run to propose.
                self.apt_simulations[cmd.command_phrase] = {
                    "upgraded": 0,
                    "newly_installed": 0,
                    "removed": 0,
                    "not_upgraded": 0,
                }
            case AptRemoveCommand(packages=packages):
                self.remove_apt_packages(packages)
            case AptInstallCommand(packages=packages):
                self.install_apt_packages(packages)
            case AptUpdateCommand():
                # ``apt-get update`` touches /var/lib/apt/periodic/
                # update-success-stamp on success. Refresh the seam to the
                # wall-clock now (naive UTC, matching ``AptUpdateStamp``'s
                # return type) so a ``cache_valid_time`` gate on a second
                # apply sees a fresh stamp and skips, mirroring real apt.
                # The simulation still tracks no package-list metadata.
                self.apt_update_stamp = datetime.now(UTC).replace(tzinfo=None)
            case AptUpgradeCommand():
                self.upgrade_apt_packages()
            case AptDistUpgradeCommand():
                self.dist_upgrade_apt_packages()
            case AptAutoRemoveCommand():
                self.auto_remove_apt_packages()
            case AptCleanCommand():
                # Archives are not modeled, but either cleanup removes every
                # obsolete archive the autoclean simulation could propose.
                self.apt_autoclean_pending = False
            case AptMarkHoldCommand(packages=packages):
                self.hold_apt_packages(packages)
            case AptMarkUnholdCommand(packages=packages):
                self.unhold_apt_packages(packages)
            case AptPpaCommand(src=src, present=False):
                self.remove_ppa(src)
            case AptPpaCommand(src=src):
                self.add_ppa(src)
            case AptRepoUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case AptRepoInstallCommand(spool=spool, dest=dest):
                self.install_apt_repo_file(spool, dest)
            case AptSourcesFileUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case AptSourcesFileInstallCommand(spool=spool, dest=dest):
                self.install_apt_sources_file(spool, dest)
            case AptSourcesFileRemoveCommand(path=path):
                self.remove_apt_sources_file(path)
            case DnfKeyUploadCommand(src=src, dest=dest):
                self.put_file(src, dest)
            case DnfKeyImportCommand(path=path):
                self.import_key(path)
            case DnfKeyRemoveCommand(keyid=keyid, release=release):
                self.remove_rpm_gpg_key(keyid, release)
            case AptKeyUploadCommand(src=src, dest=dest):
                self.put_file(src, dest)
            case AptKeyInstallCommand(spool=spool, dest=dest):
                self.install_apt_key(spool, dest)
            case GpgKeyUploadCommand(src=src, dest=dest):
                self.put_file(src, dest)
            case GpgKeyInstallCommand(spool=spool, dest=dest):
                self.install_gpg_key(spool, dest)
            case GpgKeyRemoveCommand(path=path):
                self.remove_gpg_keyring(path)
            case GpgKeyDeleteKeysCommand(keyring=keyring, fingerprints=fingerprints):
                self.delete_gpg_keys(keyring, fingerprints)
            case GpgKeyEmptyCleanupCommand(keyring=keyring):
                self.cleanup_empty_gpg_keyring(keyring)
            case GpgDearmorCommand(src=src, dest=dest):
                self.dearmor_gpg_key(src, dest)
            case GpgImportUploadCommand(src=src, dest=dest):
                self.put_file(src, dest)
            case GpgImportCommand(spool=spool, keyring=keyring):
                self.import_gpg_key(spool, keyring)
            case GpgExportCommand(keyid=keyid, dest=dest, armor=armor, secret=secret):
                self.export_gpg_key(keyid, dest, armor, secret)
            case GpgDeleteKeyCommand(fingerprint=fingerprint, secret=secret):
                self.delete_gpg_key(fingerprint, secret)
            case GpgGenKeyCommand(
                real_name=real_name, email=email, algo=algo, length=length, expire=expire
            ):
                self.gen_gpg_key(real_name, email, algo, length, expire)
            case GpgTrustCommand(fingerprint=fingerprint, ownertrust=ownertrust):
                self.set_gpg_trust(fingerprint, ownertrust)
            case GpgRefreshKeysCommand():
                pass  # refresh contacts keyservers; no key material is modeled
            case DnfModuleEnableCommand(module=module, stream=stream):
                self.enable_module(module, stream)
            case DnfModuleDisableCommand(module=module):
                self.disable_module(module)
            case DnfGroupInstallCommand(group=dnf_group):
                self.install_dnf_group(dnf_group)
            case DnfGroupRemoveCommand(group=dnf_group):
                self.remove_dnf_group(dnf_group)
            case DnfGroupMarkRemoveCommand(group=dnf_group):
                self.mark_remove_dnf_group(dnf_group)
            case LinkCommand(path=path, target=None):
                self.remove_link(path)
            case LinkCommand(path=path, target=target, symbolic=symbolic):
                self.make_link(path, target, symbolic)
            case FileCommand(path=path, present=False):
                self.remove_file(path)
            case FileCommand(path=path):
                self.create_file(path)
            case PutCommand(src=src, dest=dest):
                self.put_file(src, dest)
            case GetCommand(src=src, dest=dest):
                self.get_file(src, dest)
            case InstallSpoolCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case InstallBinarySpoolCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content), dest)
            case InstallValidateCommand(validate=validate, spool=spool):
                # The atomic validate-then-install step. A real validator exits
                # non-zero on a bad config and send_command's fail-fast aborts
                # before the InstallCommand runs; the simulation models no
                # config parser, so validation passes unless a test seeds the
                # spool into fail_validate to drive the abort.
                if spool in self.fail_validate:
                    raise CommandError(
                        self.name, validate, 1, "simulated validation failure"
                    )
            case InstallCommand(
                spool=spool, dest=dest, mode=mode, user=user, group=group
            ):
                self.install_file(spool, dest, mode, user, group)
            case LogrotateUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case LogrotateValidateCommand():
                pass  # the simulation models no logrotate parser
            case LogrotateInstallCommand(spool=spool, dest=dest):
                self.install_file(spool, dest, 0o644, user="root", group="root")
            case LogrotateRemoveCommand(config_file=path):
                self.remove_file(path)
            case LogrotateRotateCommand():
                pass  # the simulation models no rotated logs or state timestamps
            case UnarchiveSpoolCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content), dest)
            case UnarchiveCommand(src=src, dest=dest):
                self.extract_archive(src, dest)
            case HostDownloadCommand(src=url, dest=temp):
                # ``files.download``'s host-side fetch: the target's own
                # curl/wget writes the body to the /tmp spool, elevated when
                # the request is (so the spool lands root-owned, like the real
                # `sudo curl -o`).
                self.download_to_path(url, temp, elevated=elevated)
            case DownloadChecksumCommand(path=path, algorithm=algorithm, digest=digest):
                # The digest check the operation pins on the spool *before* the
                # move, so a mismatch aborts the apply with the destination
                # still untouched.
                self.verify_checksum(path, algorithm, digest)
            case MoveCommand(src=src, dest=dest):
                self.move_path(src, dest)
            case RemoveTreeCommand(src=src):
                self.remove_tree(src)
            case CopyCommand(src=src, dest=dest):
                self.copy_path(src, dest)
            case MkdirCommand(path=path):
                self.make_directory(path)
            case _HomeMkdirCommand(path=path):
                # server.user's inlined home-directory creation rides the
                # same mutation as files.directory's mkdir descriptor.
                self.make_directory(path)
            case _KeysTouchCommand(path=path):
                # server.user_authorized_keys's inlined authorized_keys
                # file creation rides the same touch mutation as files.file's
                # FileCommand descriptor; the paired _KeysChmodCommand then
                # rewrites the seeded 644 row to the operation's 600 mode.
                self.create_file(path)
            case ChattrCommand(path=path, flags=flags, present=False):
                self.clear_file_flags(path, flags)
            case ChattrCommand(path=path, flags=flags):
                self.set_file_flags(path, flags)
            case ChmodCommand(path=path, mode=mode, recursive=True):
                self.chmod_path(path, mode, recursive=True)
            case ChmodCommand(path=path, mode=mode):
                self.chmod_path(path, mode)
            case _KeysChmodCommand(path=path, mode=mode):
                # server.user_authorized_keys's inlined chmod for the .ssh
                # directory and the key file rides the same mutation as
                # files.directory's chmod descriptor.
                self.chmod_path(path, mode)
            case ChownCommand(
                path=path, user=user, group=group, recursive=True, dereference=dereference
            ):
                self.chown_path(path, user, group, dereference, recursive=True)
            case ChownCommand(path=path, user=user, group=group, dereference=dereference):
                self.chown_path(path, user, group, dereference)
            case _HomeChownCommand(path=path, user=user, group=group):
                # server.user's inlined home-ownership change rides the same
                # mutation as files.directory's chown descriptor.
                self.chown_path(path, user, group)
            case AuthorizedKeysUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case AuthorizedKeysInstallCommand(
                spool=spool, dest=dest, user=user, group=group
            ):
                # server.user_authorized_keys's install mutation updates the
                # key-file content, its existence/metadata seams and the
                # AuthorizedKeys fact seam in one place, so a repeat run
                # reads the keys as already written.
                self.install_authorized_keys_file(spool, dest, user, group)
            case SshKeyPairGenerateCommand(
                user=user,
                private_path=private_path,
                public_path=public_path,
                key_type=key_type,
            ):
                # server.ssh_keypair's generation writes the simulated pair
                # into the content/metadata seams and records its
                # fingerprint under the public path, so the fresh per-step
                # fact cache sees the pair and a repeat run is a no-op.
                self.generate_ssh_keypair(user, private_path, public_path, key_type)
            case EtcHostsUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case EtcHostsInstallCommand(spool=spool, dest=dest):
                # server.etc_hosts's install mutation stores the hosts-file
                # content plus its existence/metadata seams; the EtcHosts
                # fact parses remote_files directly, so no second store
                # needs refreshing and a repeat run reads the entry as
                # already written.
                self.install_etc_hosts_file(spool, dest)
            case FstabUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case FstabInstallCommand(spool=spool, dest=dest):
                # server.fstab's install mutation stores the fstab-file
                # content plus its existence/metadata seams; the Fstab fact
                # parses remote_files directly, so no second store needs
                # refreshing and a repeat run reads the entry as already
                # written.
                self.install_fstab_file(spool, dest)
            case LocaleUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case LocaleInstallCommand(spool=spool, dest=dest):
                # server.locale's install mutation stores the locale.gen
                # content plus its existence/metadata seams; the paired
                # LocaleGenCommand then flips the Locales seam, so a repeat
                # run reads the locale as already enabled/disabled.
                self.install_locale_gen_file(spool, dest)
            case LocaleGenCommand(locale=locale, present=present):
                self.generate_locales(locale, present)
            case SecurityLimitUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case SecurityLimitInstallCommand(spool=spool, dest=dest):
                # server.security_limit's install mutation stores the
                # limits.conf content plus its existence/metadata seams;
                # AuthorizedKeysFile reads remote_files directly, so no
                # second store needs refreshing and a repeat run reads the
                # limit line as already set.
                self.install_security_limits_file(spool, dest)
            case GitConfigCommand(
                key=key,
                value=value,
                multi_value=multi_value,
                repo=repo,
                system=system,
            ):
                self.set_git_config(key, value, multi_value, repo, system)
            case GitCheckoutCommand(dest=dest, branch=branch):
                self.checkout_branch(dest, branch)
            case GitCloneCommand(src=src, dest=dest, branch=branch):
                self.clone_repo(src, dest, branch)
            case GitFetchCommand():
                pass  # fetch only advances remote refs the facts do not read back
            case GitRemoteSetUrlCommand(dest=dest, url=url):
                self.set_git_remote_url(dest, url)
            case GitRepoPullCommand(dest=dest, branch=branch):
                self.pull_repo(dest, branch)
            case GitSubmoduleUpdateCommand():
                pass  # no migrated fact reads submodule sync state back
            case GitWorktreeAddCommand(worktree=worktree):
                self.add_worktree(worktree)
            case GitWorktreeRemoveCommand(worktree=worktree):
                self.remove_worktree(worktree)
            case GitPullCommand(
                worktree=worktree, from_remote_branch=from_remote_branch
            ):
                self.pull_worktree(worktree, from_remote_branch)
            case StringCommand():
                pass  # no simulated effect for raw shell strings
            case GroupAddCommand():
                self.add_group(cmd)
            case GroupDelCommand(group=name):
                self.remove_group(name)
            case GroupModCommand():
                self.modify_group(cmd)
            case UserAddCommand():
                self.add_user(cmd)
            case UserModCommand():
                self.modify_user(cmd)
            case UserDelCommand(user=name, remove_home=remove_home):
                self.remove_user(name, remove_home=remove_home)
            case GroupMemberAddCommand(user=name, group=group_name):
                self.add_user_to_group(name, group_name)
            case GroupMemberDelCommand(user=name, group=group_name):
                self.remove_user_from_group(name, group_name)
            case ChPasswdCommand(user=name, password=hashed):
                self.set_user_password(name, hashed)
            case SetHostnameCommand(hostname=name):
                self.set_hostname(name)
            case SetTimezoneCommand(timezone=timezone):
                self.set_timezone(timezone)
            case KillCommand(pid=pid):
                self.kill_process(pid)
            case ModprobeCommand(modules=modules, present=False):
                self.unload_modules(modules)
            case ModprobeCommand(modules=modules):
                self.load_modules(modules)
            case MountCommand(path=path, mounted=False):
                self.unmount_filesystem(path)
            case MountCommand(path=path, options=options, remount=True):
                self.remount_filesystem(path, options)
            case MountCommand(path=path, device=device, fs_type=fs_type, options=options):
                self.mount_filesystem(path, device, fs_type, options)
            case CaddyUpdateCommand(manager="apt"):
                self.apt_update_stamp = datetime.now(UTC).replace(tzinfo=None)
            case CaddyUpdateCommand():
                pass  # dnf makecache refreshes metadata; no version state moves
            case CaddyPackageCommand(present=present, manager="dnf"):
                if present:
                    # install_packages owns the pending-upgrade view: an
                    # unpinned name with a DnfUpgradable row records that
                    # candidate and retires it, so a latest=True deploy
                    # converges on the second read (the apt seam precedent).
                    self.install_packages(("caddy",))
                    self.caddy_version = "v2.10.2"
                else:
                    self.remove_packages(("caddy",))
                    self.caddy_version = ""
            case CaddyPackageCommand(present=present):
                if present:
                    self.install_apt_packages(("caddy",))
                    for upgrade in self.apt_upgradable:
                        if upgrade["name"] == "caddy":
                            self.apt_packages["caddy"] = [upgrade["candidate"]]
                    self.apt_upgradable[:] = [
                        upgrade for upgrade in self.apt_upgradable
                        if upgrade["name"] != "caddy"
                    ]
                    self.caddy_version = "v2.10.2"
                else:
                    self.remove_apt_packages(("caddy",))
                    self.caddy_version = ""
            case CaddyConfigUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case CaddyConfigValidateCommand(spool=spool, dest=dest):
                if spool not in self.remote_files:
                    raise CommandError(
                        self.name, CaddyConfigValidation.command(spool), 1,
                        "simulated staged configuration missing",
                    )
                if spool in self.fail_validate:
                    self.remove_file(spool)
                    self.caddy_config_validations.pop(spool, None)
                    raise CommandError(
                        self.name, CaddyConfigValidation.command(spool), 1,
                        "simulated validation failure",
                    )
                self.caddy_config_validations[spool] = {
                    "valid": True, "warnings": [], "errors": []
                }
            case CaddyConfigInstallCommand(
                spool=spool, dest=dest, mode=mode, user=user, group=group
            ):
                if spool not in self.remote_files:
                    command = CaddyConfigInstallCommand(
                        spool=spool, dest=dest, mode=mode, user=user, group=group
                    )
                    raise CommandError(
                        self.name, command.shell(), 1,
                        "simulated staged configuration missing",
                    )
                self.install_file(spool, dest, mode, user, group)
                self.caddy_config_validations.pop(spool, None)
                if dest in self.caddy_config_validations:
                    self.caddy_config_validations[dest]["valid"] = True
                    self.caddy_config_validations[dest]["errors"] = []
            case CaddyConfigRemoveCommand(path=path):
                self.remove_file(path)
                self.caddy_config_validations.pop(path, None)
            case CaddyValidateCommand(path=path):
                if path in self.fail_validate:
                    raise CommandError(
                        self.name, CaddyConfigValidation.command(path), 1,
                        "simulated validation failure",
                    )
            case CaddyServiceCommand(action="start", unit=unit):
                self.services[unit] = "active"
            case CaddyServiceCommand(action="stop", unit=unit):
                self.services[unit] = "inactive"
            case CaddyServiceCommand(action="restart" | "reload" | "reload-or-restart", unit=unit):
                self.services[unit] = "active"
            case CaddyServiceCommand(action="enable", unit=unit):
                self.enabled_services.add(unit)
            case CaddyServiceCommand(action="disable", unit=unit):
                self.enabled_services.discard(unit)
            case SystemctlCommand(action="daemon-reload"):
                # The reload invalidates every cached fragment and re-resolves
                # the search path: the pending state clears and the loaded
                # fragment/drop-in model follows the simulated disk.
                self.reload_systemd_units()
            case SystemctlCommand(
                action="start" | "restart" | "reload" | "reload-or-try-restart",
                unit=unit,
            ):
                self.services[unit] = "active"
            case SystemctlCommand(action="stop", unit=unit):
                self.services[unit] = "inactive"
            case SystemctlCommand(action="reset-failed", unit=unit):
                # reset-failed clears a failed unit back to inactive; any
                # other state is left alone (the real command is a no-op then).
                if self.services.get(unit) == "failed":
                    self.services[unit] = "inactive"
            case SystemctlCommand(action="enable", unit=unit, now=now):
                self.enabled_services.add(unit)
                if now:
                    self.services[unit] = "active"
            case SystemctlCommand(action="disable", unit=unit, now=now):
                self.enabled_services.discard(unit)
                if now:
                    self.services[unit] = "inactive"
            case LogrotateServiceCommand(action="start", unit=unit):
                self.services[unit] = "active"
            case LogrotateServiceCommand(action="stop", unit=unit):
                self.services[unit] = "inactive"
            case LogrotateServiceCommand(action="enable", unit=unit):
                self.enabled_services.add(unit)
            case LogrotateServiceCommand(action="disable", unit=unit):
                self.enabled_services.discard(unit)
            case SystemctlCommand(action="mask", unit=unit):
                self.mask_systemd_unit(unit)
            case SystemctlCommand(action="unmask", unit=unit):
                self.unmask_systemd_unit(unit)
            case SystemctlCommand(action="preset", unit=unit):
                self.preset_systemd_unit(unit)
            case SystemctlCommand(action="preset-all"):
                self.preset_all_systemd_units()
            case SystemdFileUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case SystemdFileInstallCommand(spool=spool, dest=dest):
                self.install_systemd_conf_file(spool, dest)
            case SystemdFileRemoveCommand(path=path):
                self.remove_systemd_conf_file(path)
            case QuadletFileUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case QuadletFileInstallCommand(spool=spool, dest=dest):
                self.install_quadlet_conf_file(spool, dest)
            case QuadletFileRemoveCommand(path=path):
                self.remove_quadlet_conf_file(path)
            case QuadletDirectoryCommand(
                path=path, mode=mode, owner=owner, group=group
            ):
                self.make_quadlet_directory(path, mode, owner, group)
            case QuadletRemoveTreeCommand(path=path):
                self.remove_quadlet_tree(path)
            case QuadletValidateCommand():
                pass  # the generator dry-run reports diagnostics, mutates nothing
            case QuadletSystemctlCommand(action="daemon-reload"):
                self.regenerate_quadlet_units()
            case QuadletSystemctlCommand(
                action="start" | "restart" | "reload", unit=unit
            ):
                self.set_quadlet_unit_state(unit, active="active")
            case QuadletSystemctlCommand(action="stop", unit=unit):
                self.set_quadlet_unit_state(unit, active="inactive")
            case QuadletSystemctlCommand(action="enable", unit=unit):
                self.set_quadlet_unit_state(unit, enabled="enabled")
            case QuadletSystemctlCommand(action="disable", unit=unit):
                self.set_quadlet_unit_state(unit, enabled="")
            case NetworkdFileUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case NetworkdFileInstallCommand(spool=spool, dest=dest):
                self.install_networkd_unit(spool, dest)
            case NetworkdFileRemoveCommand(path=path):
                self.remove_networkd_unit(path)
            case NetworkctlCommand(action=action, interfaces=interfaces):
                self.apply_networkctl_action(action, interfaces)
            case TailscaleAuthUploadCommand(auth_key=auth_key, dest=dest):
                self.put_file(io.BytesIO(auth_key.encode()), dest)
            case TailscaleAuthenticateCommand(spool=spool):
                self.authenticate_tailscale(spool, elevated=elevated)
            case TailscaleConnectionCommand(action=action):
                self.set_tailscale_connection(action, elevated=elevated)
            case TailscaleSetCommand(flags=flags):
                self.set_tailscale_prefs(flags, elevated=elevated)
            case SysctlSetCommand(key=key, value=value):
                self.set_sysctl(key, value)
            case PamU2fInstallCommand():
                self.pam_u2f_installed = True
            case PamU2fFileUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
                self.file_stats[dest] = {
                    "user": "root", "group": "root", "mode": 600,
                    "size": len(content.encode()),
                }
            case PamU2fFileInstallCommand(spool=spool, dest=dest, mode=mode):
                # Seam modes are decimal digits spelling an octal mode (600 == 0600).
                self.install_file(spool, dest, int(f"{mode:04o}"), user="root", group="root")
            case PamU2fFilePermissionsCommand(dest=dest, mode=mode):
                self.existing_files.add(dest)
                stats = self.file_stats.setdefault(
                    dest, {"size": len(self.remote_files.get(dest, b""))}
                )
                stats.update(user="root", group="root", mode=int(f"{mode:04o}"))
            case WireguardInstallCommand():
                self.wireguard_installed = True
            case WireguardForwardingCommand():
                self.wireguard_ip_forward = True
            case WireguardKeypairCommand(interface=interface, key_dir=key_dir):
                self.generate_wireguard_keypair(interface, key_dir)
            case WireguardMetadataCommand(path=path):
                self.reconcile_wireguard_metadata(path)
            case WireguardConfigUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case WireguardConfigInstallCommand():
                self.install_wireguard_config(cmd)
            case WireguardConfigRemoveCommand(path=path):
                self.remove_file(path)
            case WireguardSyncPeersCommand(interface=interface, key_dir=key_dir):
                self.sync_wireguard_peers(interface, key_dir)
            case WireguardServiceCommand(interface=interface, action=action):
                self.manage_wireguard_service(interface, action)
            case SysctlFileUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case SysctlFileInstallCommand(spool=spool, dest=dest):
                self.install_sysctl_conf_file(spool, dest)
            case SysctlFileRemoveCommand(path=path):
                self.remove_sysctl_conf_file(path)
            case SysctlReloadCommand(path=path):
                self.reload_sysctl_file(path)
            case SysctlDFileUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case SysctlDFileInstallCommand(spool=spool, dest=dest, mode=mode):
                self.install_sysctl_d_file(spool, dest, mode)
            case SysctlDFileRemoveCommand(path=path):
                self.remove_file(path)
            case SysctlDReloadCommand(path=path):
                self.reload_sysctl_d(path)
            case JournaldConfigUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case JournaldConfigInstallCommand(spool=spool, dest=dest):
                self.install_file(spool, dest, 0o644)
            case JournaldConfigRemoveCommand(path=path):
                self.remove_file(path)
            case JournaldDirectoryCommand(enabled=enabled):
                self.set_journald_persistent_directory(enabled)
            case JournaldRestartCommand():
                self.services["systemd-journald.service"] = "active"
            case JournaldMaintenanceCommand(action="vacuum"):
                self.journald_disk_usage = 0
            case JournaldMaintenanceCommand():
                pass  # rotate/flush have no fact-visible simulated effect
            case StepGroupAddCommand(user=group):
                self.add_step_group(group)
            case StepUserAddCommand(user=user, group=group, login_shell=login_shell):
                self.add_step_user(user, group, login_shell)
            case StepUserModifyCommand(user=user, login_shell=login_shell):
                self.modify_step_user(user, login_shell)
            case StepDirectoryCommand(path=path, user=user, group=group, mode=mode):
                self.make_step_directory(path, user, group, mode)
            case StepPasswordModeCommand(password_file=path, user=user, group=group):
                self.restrict_step_password(path, user, group)
            case StepInstallBinariesCommand(version=version):
                self.install_step_binaries(version)
            case StepCaInitCommand():
                self.initialize_step_ca(cmd)
            case StepUnitInstallCommand(path=path, content=content):
                self.install_step_unit(path, content)
            case StepServiceCommand():
                self.manage_step_service(cmd)
            case StepProvisionerAddCommand():
                self.add_step_provisioner(cmd)
            case NetplanFileUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case NetplanFileInstallCommand(
                spool=spool, dest=dest, mode=mode, user=user, group=group
            ):
                self.install_file(spool, dest, mode, user=user, group=group)
            case NetplanFileRemoveCommand(path=path):
                self.remove_file(path)
            case NetplanGenerateCommand():
                pass  # the simulation models no rendered /run backend state
            case NetplanApplyCommand():
                pass  # the simulation models no running network configuration
            case CronFileUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case CronFileInstallCommand(spool=spool, dest=dest):
                self.install_cron_file(spool, dest)
            case CronFileRemoveCommand(path=path):
                self.remove_cron_file(path)
            case CrontabUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case CrontabInstallCommand(spool=spool):
                self.install_crontab(spool, elevated=elevated)
            case SystemdTmpfilesCommand():
                pass  # the simulation models no runtime files/dirs to create
            case SystemdSysusersCommand():
                pass  # the simulation models no users/groups to create
            case RcServiceCommand(service=service, action=action):
                self.set_openrc_service_state(service, action)
            case RcUpdateCommand(service=name, runlevel=level, present=False, stack=True):
                self.unstack_openrc_runlevel(name, level)
            case RcUpdateCommand(service=name, runlevel=level, stack=True):
                self.stack_openrc_runlevel(name, level)
            case RcUpdateCommand(service=name, runlevel=level, present=False):
                self.disable_openrc_service(name, level)
            case RcUpdateCommand(service=name, runlevel=level):
                self.enable_openrc_service(name, level)
            case RunlevelCommand(runlevel=level, present=False):
                self.remove_openrc_runlevel(level)
            case RunlevelCommand(runlevel=level):
                self.create_openrc_runlevel(level)
            case OpenrcConfigUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case OpenrcConfigInstallCommand(spool=spool, dest=dest):
                self.install_openrc_config_file(spool, dest)
            case MysqlDatabaseCommand():
                self.manage_mysql_database(cmd)
            case MysqlDumpCommand():
                self.dump_mysql_database(cmd)
            case MysqlIndexCommand():
                self.manage_mysql_index(cmd)
            case MysqlKillCommand():
                self.kill_mysql_connection(cmd)
            case MysqlLoadCommand():
                pass  # the simulation executes no SQL, so a load changes no catalog
            case MysqlOptimizeCommand():
                pass  # maintenance refreshes statistics the simulation does not model
            case MysqlPluginCommand():
                self.manage_mysql_plugin(cmd)
            case MysqlPrivilegesCommand():
                self.manage_mysql_privileges(cmd)
            case MysqlReplicaCommand():
                self.manage_mysql_replica(cmd)
            case MysqlRoleCommand():
                self.manage_mysql_role(cmd)
            case MysqlSqlCommand():
                pass  # the simulation interprets no SQL (FLUSH PRIVILEGES included)
            case MysqlTableCommand():
                self.manage_mysql_table(cmd)
            case MysqlUserCommand():
                self.manage_mysql_user(cmd)
            case MysqlVariableCommand():
                self.set_mysql_variable(cmd)
            case PostgresqlDatabaseCommand():
                self.manage_postgresql_database(cmd)
            case PostgresqlDefaultPrivilegeCommand():
                self.manage_postgresql_default_privileges(cmd)
            case PostgresqlDumpCommand():
                self.dump_postgresql_database(cmd)
            case PostgresqlExtensionCommand():
                self.manage_postgresql_extension(cmd)
            case PostgresqlIndexCommand():
                self.manage_postgresql_index(cmd)
            case PostgresqlLoadCommand():
                pass  # the simulation executes no SQL, so a load changes no catalog
            case PostgresqlMembershipCommand():
                self.manage_postgresql_membership(cmd)
            case PostgresqlPrivilegeCommand():
                self.manage_postgresql_privileges(cmd)
            case PostgresqlPublicationCommand():
                self.manage_postgresql_publication(cmd)
            case PostgresqlRoleCommand():
                self.manage_postgresql_role(cmd)
            case PostgresqlSchemaCommand():
                self.manage_postgresql_schema(cmd)
            case PostgresqlSettingCommand():
                self.set_postgresql_setting(cmd)
            case PostgresqlSqlCommand():
                pass  # the simulation interprets no SQL (pg_reload_conf included)
            case PostgresqlSubscriptionCommand():
                self.manage_postgresql_subscription(cmd)
            case PostgresqlTablespaceCommand():
                self.manage_postgresql_tablespace(cmd)
            case SetseboolCommand(boolean=boolean, value=value):
                self.set_selinux_boolean(boolean, value)
            case ChconCommand():
                self.chcon_path(cmd)
            case SemanageFcontextCommand():
                self.manage_selinux_fcontext(cmd)
            case SemanagePortCommand():
                self.manage_selinux_port(cmd)
            case SetenforceCommand(mode=mode):
                self.set_selinux_mode(mode)
            case GrubbyCommand(enabled=enabled):
                self.set_selinux_kernel_enabled(enabled)
            case SemanageLoginCommand():
                self.manage_selinux_login(cmd)
            case SemoduleInstallCommand(source=source, priority=priority):
                self.install_selinux_module(source, priority)
            case SemoduleRemoveCommand(name=name, priority=priority):
                self.remove_selinux_module(name, priority)
            case SemoduleEnableCommand(name=name, present=present):
                self.enable_selinux_module(name, present)
            case SemanagePermissiveCommand():
                self.manage_selinux_permissive(cmd)
            case RestoreconCommand():
                self.relabel_path(cmd)
            case AutorelabelCommand():
                self.create_file(AUTORELABEL_PATH)
            case SelinuxConfigUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case SelinuxConfigInstallCommand(spool=spool, dest=dest):
                self.install_selinux_config_file(spool, dest)
            case IptablesChainCommand():
                self.manage_iptables_chain(cmd)
            case NftablesTableCommand():
                self.manage_nftables_table(cmd)
            case NftablesChainCommand():
                self.manage_nftables_chain(cmd)
            case NftablesSetCommand():
                self.manage_nftables_set(cmd)
            case NftablesElementsCommand():
                self.manage_nftables_elements(cmd)
            case NftablesRuleCommand():
                self.manage_nftables_rule(cmd)
            case NftablesRulesetCommand():
                self.apply_nftables_ruleset(cmd)
            case IptablesPolicyCommand():
                self.set_iptables_policy(cmd)
            case IptablesRuleCommand():
                self.apply_iptables_rule(cmd)
            case IptablesFlushCommand():
                self.flush_iptables_rules(cmd)
            case IptablesZeroCommand():
                self.zero_iptables_counters(cmd)
            case IptablesSaveCommand():
                self.save_iptables_rules(cmd)
            case IptablesRestoreCommand():
                self.restore_iptables_rules(cmd)
            case IpsetCreateCommand(set_name=set_name, set_type=set_type):
                self.create_ipset(set_name, set_type)
            case IpsetDestroyCommand(set_name=set_name):
                self.destroy_ipset(set_name)
            case IpsetEntryCommand(set_name=set_name, entry=entry, present=present):
                self.manage_ipset_entry(set_name, entry, present)
            case Fail2banSetCommand(jail=jail, action=action, ip=ip):
                self.set_fail2ban_ban(jail, ip, action, elevated=elevated)
            case Fail2banReloadCommand():
                pass  # reload re-reads configuration; no file state is modeled
            case FirewalldZoneCommand():
                self.manage_firewalld_zone(cmd)
            case FirewalldZoneTargetCommand():
                self.set_firewalld_zone_target(cmd)
            case FirewalldZoneTextCommand():
                self.set_firewalld_zone_text(cmd)
            case FirewalldZoneEntryCommand():
                self.manage_firewalld_zone_entry(cmd)
            case FirewalldIcmpBlockInversionCommand():
                self.set_firewalld_icmp_block_inversion(cmd)
            case FirewalldForwardCommand():
                self.set_firewalld_forward(cmd)
            case FirewalldMasqueradeCommand():
                self.set_firewalld_masquerade(cmd)
            case FirewalldServiceCommand():
                self.manage_firewalld_service(cmd)
            case FirewalldServiceEntryCommand():
                self.manage_firewalld_service_entry(cmd)
            case FirewalldServiceTextCommand():
                self.set_firewalld_service_text(cmd)
            case FirewalldIpsetCommand():
                self.manage_firewalld_ipset(cmd)
            case FirewalldIpsetEntryCommand():
                self.manage_firewalld_ipset_entry(cmd)
            case FirewalldDefaultZoneCommand(zone=zone):
                self.firewalld_default_zone = zone
            case FirewalldLockdownCommand(enabled=enabled):
                self.firewalld_lockdown = enabled
            case FirewalldPanicCommand(enabled=enabled):
                self.firewalld_panic_mode = enabled
            case FirewalldReloadCommand():
                self.reload_firewalld(cmd)
            case UfwStateCommand(enabled=enabled):
                self.set_ufw_state(enabled)
            case UfwDefaultPolicyCommand(policy=policy, direction=direction):
                self.set_ufw_default_policy(policy, direction)
            case UfwLoggingCommand(level=level):
                self.set_ufw_logging(level)
            case UfwResetCommand():
                self.reset_ufw()
            case UfwRuleCommand():
                self.manage_ufw_rule(cmd)
            case IncusStorageCreateCommand():
                self.create_incus_storage_pool(cmd, elevated)
            case IncusNetworkCreateCommand():
                self.create_incus_network(cmd, elevated)
            case IncusProfileCreateCommand():
                self.create_incus_profile(cmd, elevated)
            case IncusProfileDeviceAddCommand():
                self.add_incus_profile_device(cmd, elevated)
            case IncusProfileDeviceSetCommand():
                self.set_incus_profile_device(cmd, elevated)
            case IncusSetCommand():
                self.set_incus_config(cmd, elevated)
            case IncusLaunchCommand():
                self.launch_incus_instance(cmd, elevated)
            case IncusInitCommand():
                self.init_incus_instance(cmd, elevated)
            case IncusStateCommand():
                self.set_incus_instance_state(cmd, elevated)
            case LxcConfigUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case LxcConfigInstallCommand(spool=spool, dest=dest, merge=merge):
                self.install_lxc_config_file(spool, dest, elevated, merge=merge)
            case LxcCommand() as lxc_cmd:
                self.manage_lxc_container(lxc_cmd, elevated)
            case LxdLaunchCommand():
                self.launch_lxd_instance(cmd)
            case LxdStateCommand():
                self.set_lxd_instance_state(cmd)
            case LxdDeleteCommand():
                self.delete_lxd_instance(cmd)
            case LxdImageCommand():
                self.manage_lxd_image(cmd)
            case LxdImageAliasCommand():
                self.manage_lxd_image_alias(cmd)
            case LxdSetCommand():
                self.set_lxd_config(cmd)
            case LxdDeviceCommand():
                self.manage_lxd_device(cmd)
            case LxdProfileAssignCommand():
                self.assign_lxd_profiles(cmd)
            case LxdCopyCommand():
                self.copy_lxd_instance(cmd)
            case LxdSnapshotCommand():
                self.create_lxd_snapshot(cmd)
            case LxdRestoreCommand():
                self.restore_lxd_snapshot(cmd)
            case LxdNetworkCommand():
                self.manage_lxd_network(cmd)
            case LxdOperationCancelCommand():
                self.cancel_lxd_operation(cmd)
            case LxdOperationWaitCommand():
                self.finish_lxd_operation(cmd)
            case LxdProfileCommand():
                self.manage_lxd_profile(cmd)
            case LxdProjectCommand():
                self.manage_lxd_project(cmd)
            case LxdStoragePoolCommand():
                self.manage_lxd_storage_pool(cmd)
            case LxdStorageVolumeCommand():
                self.manage_lxd_storage_volume(cmd)
            case QemuCommand() as qemu_cmd:
                self.manage_qemu_vm(qemu_cmd, elevated)
            case FlatpakInstallCommand(packages=packages, method=method):
                self.install_flatpak_packages(packages, method)
            case FlatpakRemoveCommand(packages=packages, method=method):
                self.remove_flatpak_packages(packages, method)
            case FlatpakUpdateCommand(packages=packages, method=method):
                self.update_flatpak_packages(packages, method)
            case GemInstallCommand(
                packages=packages,
                user_install=user_install,
                gem_home=gem_home,
                gem_path=gem_path,
            ):
                self.install_gem_packages(
                    packages, user_install, gem_home, gem_path
                )
            case GemUpdateCommand(packages=packages, user_install=user_install, gem_home=gem_home, gem_path=gem_path):
                self.update_gem_packages(packages, user_install, gem_home, gem_path)
            case GemRemoveCommand(
                names=names,
                version=version,
                user_install=user_install,
                gem_home=gem_home,
                gem_path=gem_path,
            ):
                self.remove_gem_packages(
                    names, version, user_install, gem_home, gem_path
                )
            case GoInstallCommand(packages=packages):
                self.install_go_packages(packages)
            case GoRemoveCommand(packages=packages):
                self.remove_go_packages(packages)
            case GoEnvSetCommand(assignments=env_assignments):
                self.set_go_env(env_assignments)
            case GoEnvUnsetCommand(keys=env_keys):
                self.unset_go_env(env_keys)
            case GoCleanCommand():
                pass  # the simulation models no cache contents to clear
            case GoBuildCommand(output_path=built_path):
                self.build_go_binary(built_path)
            case CargoInstallCommand(packages=packages, git=git):
                self.install_cargo_packages(packages, use_registry=git is None)
            case CargoRemoveCommand(packages=packages):
                self.remove_cargo_packages(packages)
            case CargoCleanCommand():
                pass  # the simulation models no build artifacts to clear
            case CargoCacheRemoveCommand():
                pass  # the simulation models no cache contents to clear
            case RuffInstallCommand(version=version, present=present):
                self.install_ruff(version, present)
            case RuffLintCommand(unsafe_fixes=unsafe_fixes):
                self.fix_ruff(unsafe_fixes)
            case RuffFormatCommand():
                self.format_ruff()
            case RustupToolchainInstallCommand(toolchains=toolchain_names):
                self.install_rustup_toolchains(toolchain_names)
            case RustupToolchainRemoveCommand(toolchains=toolchain_names):
                self.remove_rustup_toolchains(toolchain_names)
            case RustupDefaultCommand(toolchain=default_toolchain):
                self.set_rustup_default(default_toolchain)
            case RustupTargetAddCommand(targets=targets, toolchain=toolchain):
                self.add_rustup_targets(targets, toolchain)
            case RustupTargetRemoveCommand(targets=targets, toolchain=toolchain):
                self.remove_rustup_targets(targets, toolchain)
            case RustupComponentAddCommand(
                components=components, toolchain=toolchain
            ):
                self.add_rustup_components(components, toolchain)
            case RustupComponentRemoveCommand(
                components=components, toolchain=toolchain
            ):
                self.remove_rustup_components(components, toolchain)
            case PipInstallCommand(packages=packages):
                self.install_pip_packages(packages)
            case PipForceReinstallCommand(packages=packages):
                # pip install --force-reinstall mutates like a plain install:
                # a pin records that version, a bare name the placeholder.
                self.install_pip_packages(packages)
            case PipUpgradeCommand():
                pass  # the simulation tracks no newer versions to upgrade to
            case PipRemoveCommand(packages=packages):
                self.remove_pip_packages(packages)
            case PipRequirementsCommand(path=path, present=present):
                self.apply_pip_requirements(path, present)
            case PipVenvCreateCommand():
                self.create_virtualenv(cmd)
            case PipVenvRemoveCommand(path=path):
                self.remove_virtualenv(path)
            case UvPipInstallCommand(packages=packages):
                self.install_uv_packages(packages)
            case UvPipUpgradeCommand():
                pass  # the simulation tracks no newer versions to upgrade to
            case UvPipRemoveCommand(packages=packages):
                self.remove_uv_packages(packages)
            case UvPipRequirementsCommand(path=path, present=present):
                self.apply_uv_requirements(path, present)
            case UvPythonInstallCommand(version=version):
                self.install_uv_python(version)
            case UvPythonRemoveCommand(version=version):
                self.remove_uv_python(version)
            case UvToolInstallCommand(tool=tool):
                self.install_uv_tool(tool)
            case UvToolUpgradeCommand():
                pass  # the simulation tracks no newer versions to upgrade to
            case UvToolRemoveCommand(name=name):
                self.remove_uv_tool(name)
            case UvToolUpgradeAllCommand():
                pass  # the simulation tracks no newer versions to upgrade to
            case UvToolUpdateShellCommand():
                self.update_uv_shell()
            case UvVenvCreateCommand(path=path):
                self.create_uv_venv(path)
            case UvVenvRemoveCommand(path=path):
                self.remove_uv_venv(path)
            case NpmInstallCommand(
                packages=packages, directory=directory, prefix=prefix
            ):
                self.install_npm_packages(packages, directory, prefix)
            case NpmUpdateCommand(
                packages=packages, directory=directory, prefix=prefix
            ):
                self.update_npm_packages(packages, directory, prefix)
            case NpmRemoveCommand(
                packages=packages, directory=directory, prefix=prefix
            ):
                self.remove_npm_packages(packages, directory, prefix)
            case NpmPackageJsonCommand(path=path, production=production):
                self.apply_npm_package_json(path, production)
            case NpmCiCommand(directory=directory, production=production):
                self.ci_npm_packages(directory, production)
            case PnpmInstallCommand(packages=packages, directory=directory):
                self.install_pnpm_packages(packages, directory, elevated)
            case PnpmUpdateCommand(packages=packages, directory=directory):
                self.update_pnpm_packages(packages, directory, elevated)
            case PnpmRemoveCommand(packages=packages, directory=directory):
                self.remove_pnpm_packages(packages, directory, elevated)
            case PnpmProjectInstallCommand(directory=directory):
                store = (
                    self.elevated_pnpm_modules_up_to_date
                    if elevated
                    else self.pnpm_modules_up_to_date
                )
                store[directory] = True
            case PnpmProjectUpdateCommand(directory=directory):
                self.update_pnpm_project(directory, elevated)
            case PnpmRunCommand():
                pass  # script execution has no fact-visible state in the simulation
            case ComposeCommand():
                self.manage_docker_compose(cmd, elevated)
            case ComposeServiceExecCommand():
                pass  # one-off execution has no fact-visible state
            case ComposeUpCheckCommand():
                self.check_wait(cmd)
            case CrowdSecDecisionCommand():
                self.manage_crowdsec_decision(cmd, elevated)
            case CrowdSecBouncerCommand():
                self.manage_crowdsec_bouncer(cmd, elevated)
            case CrowdSecMachinePasswordCommand(password=password, dest=dest):
                self.put_file(io.BytesIO(password.encode()), dest)
            case _KeyUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case CrowdSecMachineAddCommand():
                self.add_crowdsec_machine(cmd, elevated)
            case CrowdSecMachineCommand(machine_name=machine_name):
                self.remove_crowdsec_machine(machine_name, elevated)
            case CrowdSecCollectionCommand():
                self.manage_crowdsec_collection(cmd, elevated)
            case CrowdSecHubCommand(action=action):
                self.manage_crowdsec_hub(action, elevated)
            case CrowdSecAcquisUploadCommand(content=content, dest=dest):
                self.put_file(io.BytesIO(content.encode()), dest)
            case CrowdSecAcquisInstallCommand(spool=spool, path=path, mode=mode):
                self.install_file(spool, path, int(mode, 8))
            case PodmanContainerCommand():
                self.manage_podman_container(cmd, elevated)
            case PodmanImageCommand():
                self.manage_podman_image(cmd, elevated)
            case PodmanBuildCommand():
                self.build_podman_images(cmd, elevated)
            case PodmanVolumeCommand():
                self.manage_podman_volume(cmd, elevated)
            case PodmanNetworkCommand():
                self.manage_podman_network(cmd, elevated)
            case PodmanPruneCommand():
                self.prune_podman_resources(cmd, elevated)
            case PodmanComposeCommand():
                pass  # compose has no fact-visible state in the simulation
            case PodmanContainerExecCommand():
                pass  # exec has no fact-visible state in the simulation
            case BuildxBuilderCommand():
                self.manage_buildx_builder(cmd, elevated)
            case BuildxPruneCommand():
                self.prune_buildx_cache(cmd, elevated)
            case BuildxBuildCommand():
                self.build_buildx_images(cmd, elevated)
            case SnapInstallCommand(packages=packages, channel=channel):
                self.install_snap_packages(packages, channel)
            case SnapRefreshCommand(packages=packages, channel=channel):
                self.refresh_snap_packages(packages, channel)
            case SnapRemoveCommand(packages=packages):
                self.remove_snap_packages(packages)
            case SnapOptionsSetCommand(package=package, options=options):
                self.set_snap_options(package, options)
            case ZfsDatasetCommand(
                action=action,
                dataset_name=dataset_name,
                properties=properties,
                recursive=recursive,
                sparse=sparse,
                volume_size=volume_size,
                origin=origin,
                destroy_dependents=destroy_dependents,
            ):
                self.mutate_zfs_dataset(
                    action,
                    dataset_name,
                    properties,
                    recursive,
                    volume_size,
                    sparse=sparse,
                    origin=origin,
                    destroy_dependents=destroy_dependents,
                )
            case ZfsSnapshotCommand(
                snapshot_name=snapshot_name,
                properties=properties,
                recursive=recursive,
            ):
                self.mutate_zfs_dataset(
                    "snap", snapshot_name, properties, recursive, None
                )
            case WaitForFactCommand():
                self.check_wait(cmd)
            case _:
                raise TypeError(f"unknown command descriptor: {cmd!r}")

    # State mutations, invoked only via execute_command.

    def add_step_group(self, group: str) -> None:
        if group not in self.os_groups:
            self.os_groups.append(group)
        self.os_group_details.setdefault(group, {"gid": None, "members": ()})

    def add_step_user(self, user: str, group: str, shell: str) -> None:
        self.os_users[user] = {
            "home": f"/home/{user}",
            "comment": None,
            "shell": shell,
            "group": group,
            "groups": [],
            "uid": 1000 + len(self.os_users),
            "gid": None,
            "lastlog": None,
            "login_time": None,
            "password": None,
        }

    def modify_step_user(self, user: str, shell: str) -> None:
        info = self.os_users.get(user)
        if info is not None:
            info["shell"] = shell

    def make_step_directory(self, path: str, user: str, group: str, mode: str) -> None:
        self.directory_stats[path] = {"user": user, "group": group, "mode": mode}

    def restrict_step_password(self, path: str, user: str, group: str) -> None:
        stats = self.file_stats.get(path)
        if isinstance(stats, dict):
            stats["user"] = user
            stats["group"] = group
            stats["mode"] = "400"

    def install_step_binaries(self, version: str) -> None:
        self.step_versions["step"] = version
        self.step_versions["step-ca"] = version

    def initialize_step_ca(self, cmd: StepCaInitCommand) -> None:
        if cmd.config_path in self.remote_files:
            return
        config = {
            "address": cmd.address,
            "dnsNames": list(cmd.dns_names),
            "authority": {
                "provisioners": [{"type": "JWK", "name": cmd.provisioner_name}]
            },
            "db": {"type": "badger", "dataSource": posixpath.join(cmd.step_path, "db")},
        }
        self.remote_files[cmd.config_path] = json.dumps(config).encode()
        self.file_stats[cmd.config_path] = {"user": cmd.user, "group": cmd.group, "mode": "644"}
        self.directory_stats[posixpath.join(cmd.step_path, "certs")] = {
            "user": cmd.user, "group": cmd.group, "mode": "700"
        }
        self.directory_stats[posixpath.join(cmd.step_path, "db")] = {
            "user": cmd.user, "group": cmd.group, "mode": "700"
        }

    def install_step_unit(self, path: str, content: str) -> None:
        self.remote_files[path] = content.encode()
        self.file_stats[path] = {"user": "root", "group": "root", "mode": "644"}
        self.systemd_reload_pending.add(posixpath.basename(path))

    def manage_step_service(self, cmd: StepServiceCommand) -> None:
        if cmd.daemon_reload:
            self.reload_systemd_units()
        self.services[cmd.service] = "active" if cmd.running else "inactive"
        if cmd.enabled:
            self.enabled_services.add(cmd.service)
        else:
            self.enabled_services.discard(cmd.service)

    def add_step_provisioner(self, cmd: StepProvisionerAddCommand) -> None:
        raw = self.remote_files.get(cmd.ca_config)
        config = json.loads(raw) if raw else {"authority": {"provisioners": []}}
        authority = config.get("authority")
        if isinstance(authority, dict):
            provisioners = authority.setdefault("provisioners", [])
        else:
            provisioners = config.setdefault("provisioners", [])
        provisioners.append({"type": cmd.provisioner_type, "name": cmd.provisioner_name})
        self.remote_files[cmd.ca_config] = json.dumps(config).encode()

    def _crowdsec_store(self, name: str, elevated: bool = False) -> Any:
        prefix = "elevated_" if elevated else ""
        return getattr(self, f"{prefix}crowdsec_{name}")

    def manage_crowdsec_decision(
        self, cmd: CrowdSecDecisionCommand, elevated: bool = False
    ) -> None:
        """Record a simulated ``cscli decisions`` add or filtered delete."""
        decisions = self._crowdsec_store("decisions", elevated)
        decisions[:] = [
            row
            for row in decisions
            if not (
                str(row.get("value")) == cmd.value
                and str(row.get("scope", "")).lower() == cmd.scope
                and str(row.get("type", "ban")).lower()
                == cmd.decision_type.lower()
            )
        ]
        if cmd.action == "add":
            decisions.append(
                {
                    "id": len(decisions) + 1,
                    "value": cmd.value,
                    "scope": cmd.scope,
                    "type": cmd.decision_type,
                    "duration": cmd.duration,
                    "origin": "cscli",
                    "scenario": cmd.reason,
                }
            )

    def manage_crowdsec_bouncer(
        self, cmd: CrowdSecBouncerCommand, elevated: bool = False
    ) -> None:
        """Record a simulated bouncer registration without storing its API key."""
        bouncers = self._crowdsec_store("bouncers", elevated)
        if cmd.action == "delete":
            bouncers.pop(cmd.bouncer_name, None)
            return
        if cmd.api_key_path is not None:
            self.remote_files.pop(cmd.api_key_path, None)
        bouncers[cmd.bouncer_name] = {"name": cmd.bouncer_name, "revoked": False}

    def add_crowdsec_machine(
        self, cmd: CrowdSecMachineAddCommand, elevated: bool = False
    ) -> None:
        """Record machine enrollment and consume the private password spool."""
        self.remote_files.pop(cmd.password_path, None)
        self._crowdsec_store("machines", elevated)[cmd.machine_name] = {
            "machineId": cmd.machine_name,
            "registered": True,
        }

    def remove_crowdsec_machine(
        self, machine_name: str, elevated: bool = False
    ) -> None:
        self._crowdsec_store("machines", elevated).pop(machine_name, None)

    def manage_crowdsec_collection(
        self, cmd: CrowdSecCollectionCommand, elevated: bool = False
    ) -> None:
        collections = self._crowdsec_store("collections", elevated)
        if cmd.action == "remove":
            collections.pop(cmd.collection_name, None)
        else:
            collections[cmd.collection_name] = {
                "name": cmd.collection_name,
                "status": "enabled",
                "version": "",
            }

    def manage_crowdsec_hub(self, action: str, elevated: bool = False) -> None:
        if action != "upgrade":
            return
        for rows in self._crowdsec_store("hub_status", elevated).values():
            for row in rows:
                if str(row.get("status", "")).lower() == "outdated":
                    row["status"] = "current"

    def manage_docker_compose(self, cmd: ComposeCommand, elevated: bool = False) -> None:
        """Record lifecycle changes without inventing service inventory.

        ``up`` creates/replaces the project row and preserves any seeded service
        rows (the simulation does not parse Compose YAML); ``down`` removes both.
        Pull/build/exec have no fact-visible state.
        """
        if cmd.action not in ("up", "down"):
            return
        prefix = "elevated_" if elevated else ""
        projects = getattr(self, f"{prefix}docker_compose_projects")
        services = getattr(self, f"{prefix}docker_compose_services")
        key = (cmd.project_directory, cmd.files, cmd.project_name)
        name = cmd.project_name or cmd.project_directory.rstrip("/").rsplit("/", 1)[-1]
        if cmd.action == "down":
            setattr(
                self,
                f"{prefix}docker_compose_projects",
                [row for row in projects if row.get("Name") != name],
            )
            services.pop(key, None)
            return
        row = {
            "Name": name,
            "Status": "running(2)",
            "ConfigFiles": cmd.files or (f"{cmd.project_directory}/compose.yaml",),
        }
        setattr(
            self,
            f"{prefix}docker_compose_projects",
            [existing for existing in projects if existing.get("Name") != name] + [row],
        )
        services.setdefault(key, [])

    def _resolve_apk_pin(self, name: str, version: str) -> str:
        """The version a pinned apk install records for ``name``.

        A literal pin is stored verbatim. A *wildcard* pin (``16.*``, issue
        #81) names no concrete version, so it resolves from the state the
        simulation does hold: a recorded version of the name the pattern
        matches (what real apk resolves its ``~`` prefix constraint to),
        otherwise the pattern verbatim -- which satisfies its own pin on the
        next pass, the convergence a real resolved ``16.20.2-r0`` gives.
        """
        if not _is_apk_version_glob(version):
            return version
        for found in self.apk_packages.get(name) or []:
            if _apk_pin_satisfied_by(version, found):
                return found
        return version

    def install_apk_packages(self, packages: tuple[str, ...]) -> None:
        """Record a simulated ``apk add``: mark the names installed.

        ``apk.packages``' install mutation. A version pin (``pkg=version``)
        records exactly that version in ``apk_packages`` (the name -> sorted
        version list ``ApkInstalledPackages`` reads), so a repeat pinned install is a
        no-op; a *wildcard* pin resolves through ``_resolve_apk_pin`` (issue
        #81); an unpinned name carries no repository metadata to resolve a
        version from, so it gets the ``[""]`` placeholder -- and an
        already-installed name keeps its versions. Kept separate from
        ``packages``/``apt_packages`` (the dnf-/apt-side state) so apk, apt
        and dnf never mix.
        """
        for package in packages:
            name, sep, version = package.rpartition("=")
            if sep:
                self.apk_packages[name] = [self._resolve_apk_pin(name, version)]
            else:
                self.apk_packages.setdefault(package, [""])

    def remove_apk_packages(self, packages: tuple[str, ...]) -> None:
        """Record a simulated ``apk del``: drop the versions.

        The ``present=False`` direction of ``apk.packages``. A bare name pops
        the whole entry from ``apk_packages`` so ``ApkInstalledPackages`` no longer
        reports it; a version pin (``pkg=version``, which ``apk.packages``
        passes through verbatim) drops only the versions the pin satisfies --
        verbatim for a literal pin, every match for a wildcard pin (issue #81),
        the same ``_pin_satisfied_by`` comparison the operation's presence gate
        makes -- popping the name once no versions remain. An absent
        name/version is tolerated (the real command would exit non-zero, but
        the operation's fact check never yields the removal in that case).
        """
        for package in packages:
            name, sep, version = package.rpartition("=")
            if not sep:
                self.apk_packages.pop(package, None)
                continue
            versions = self.apk_packages.get(name)
            if versions is None:
                continue
            versions[:] = [
                found
                for found in versions
                if not _apk_pin_satisfied_by(version, found)
            ]
            if not versions:
                self.apk_packages.pop(name, None)

    def system_upgrade_apk_packages(self) -> None:
        """Record a simulated ``apk upgrade``: apply the pending plan.

        ``apk.upgrade``'s mutation. Every non-removal action installs its
        candidate version into ``apk_packages``; removals and purges drop the
        name. Repository tags are not modelled, so an ``@tag`` suffix is
        stripped from the action name and ``update_pinning`` leaves the installed
        version unchanged. An action without a candidate leaves existing state
        alone except an install, which records the unknown-version placeholder.
        Clears ``apk_upgradable`` so a repeat reads as converged. ``None`` models
        a failed simulation; the real command still ran, so the simulator likewise
        retires the pending view without inventing package changes.
        """
        pending = self.apk_upgradable
        if pending is None:
            self.apk_upgradable = []
            return
        for entry in pending:
            name = entry["name"].partition("@")[0]
            if entry["action"] in ("remove", "purge"):
                self.apk_packages.pop(name, None)
            elif entry["action"] == "update_pinning":
                continue
            elif entry["candidate"] is not None:
                self.apk_packages[name] = [entry["candidate"]]
            elif entry["action"] == "install":
                self.apk_packages.setdefault(name, [""])
        pending.clear()

    def add_apk_virtual(self, tag: str, packages: tuple[str, ...]) -> None:
        """Record a simulated ``apk add -t <tag> <packages>``.

        ``apk.virtual``'s create mutation. apk records the virtual group's
        ``tag`` in ``/etc/apk/world`` and installs the member packages as its
        dependencies, so this both inserts ``tag`` into ``apk_explicit_packages``
        (the sorted, de-duplicated ``ApkPackageVersion`` entries
        ``ApkExplicitPackages`` reads) -- as an unconstrained entry
        (``version`` ``""``), kept
        sorted and de-duplicated as the parsed world entries
        read -- and delegates the members to ``install_apk_packages`` so
        ``ApkInstalledPackages`` stays consistent for any later ``apk.packages`` read.
        """
        if not any(entry["name"] == tag for entry in self.apk_explicit_packages):
            self.apk_explicit_packages.append({"name": tag, "version": ""})
            self.apk_explicit_packages.sort(
                key=lambda entry: (entry["name"], entry["version"])
            )
        self.install_apk_packages(packages)

    def remove_apk_virtual(self, tag: str, packages: tuple[str, ...]) -> None:
        """Record a simulated ``apk del <tag>``.

        ``apk.virtual``'s remove mutation: drop the virtual group's ``tag`` from
        ``apk_explicit_packages`` (an absent tag is tolerated -- the real
        command would exit non-zero, but the operation's world-name check never
        yields the removal in that case) and remove whichever member packages
        the request named via ``remove_apk_packages``. A tag-only removal
        (``packages`` empty, the common ``present=False`` form) leaves the
        members installed: apk's own ``apk del <tag>`` would drop the ones
        nothing else needs, but the simulation models no dependency graph, so
        member cleanup on removal stays out of scope.
        """
        if tag in [entry["name"] for entry in self.apk_explicit_packages]:
            self.apk_explicit_packages = [
                entry
                for entry in self.apk_explicit_packages
                if entry["name"] != tag
            ]
        self.remove_apk_packages(packages)

    def hold_apk_packages(self, packages: tuple[str, ...]) -> None:
        """Record a simulated ``apk add <pkg><constraint>``: pin the names.

        ``apk.hold``'s ``present=True`` mutation. Each entry carries its
        version constraint (``curl=8.14.0-r0``), so ``_split_constraint``
        separates the bare name from the bound and the pair lands in
        ``apk_held_packages`` (the list of ``ApkPackageVersion`` entries
        ``ApkHeldPackages`` reads) as the entry's ``version``, exactly as
        the fact parses the world
        line the real command writes -- the ``@tag`` selector dropped, since
        a hold command the simulation models carries none. A repeat
        hold of the same pin is a no-op once the fresh per-step fact cache
        sees it. Holding does not touch ``apk_packages``
        -- the pin keeps a package out of upgrades, it never installs or
        removes anything.
        """
        for package in packages:
            name, constraint = _split_constraint(package)
            entry = {"name": name, "version": constraint}
            held = [e for e in self.apk_held_packages if e["name"] != name]
            held.append(entry)
            self.apk_held_packages = held

    def unhold_apk_packages(self, packages: tuple[str, ...]) -> None:
        """Record a simulated ``apk add <pkg>``: drop the pins.

        ``apk.hold``'s ``present=False`` mutation. Each entry is a bare name
        (the real ``apk add <pkg>`` rewrites the world line without a bound),
        so the name's entry is removed from ``apk_held_packages`` and
        ``ApkHeldPackages`` no longer reports it. An absent name is tolerated
        -- the operation's fact check only yields names currently held. The
        package stays installed: ``apk_packages`` is untouched.
        """
        self.apk_held_packages = [
            entry
            for entry in self.apk_held_packages
            if entry["name"] not in packages
        ]

    def autoremove_apk_packages(self) -> None:
        """Record a simulated ``apk add --purge``: drop the orphan names.

        ``apk.autoremove``'s mutation. Pops each ``apk_autoremovable`` name
        from ``apk_packages`` so ``ApkInstalledPackages`` no longer reports it,
        clears ``apk_autoremovable`` (nothing left to purge) so a repeat
        ``apk.autoremove`` is a no-op once the fresh per-step fact cache
        sees the empty list. ``apk_explicit_packages`` is deliberately
        untouched: an orphan is by definition NOT a world entry, so the
        purge never rewrites the world. ``apk_held_packages`` is likewise
        untouched -- a held package carries a version constraint in the
        world, so it is reachable and never an orphan. An absent name is
        tolerated (the operation's fact check only yields names the
        simulation reported).
        """
        for entry in self.apk_autoremovable:
            self.apk_packages.pop(entry["name"], None)
        self.apk_autoremovable.clear()

    def install_apk_repo_file(self, spool: str, dest: str) -> None:
        """Record a simulated ``apk.repository`` install of the spooled text.

        ``apk.repository`` first uploads the transformed repositories text to a
        ``/tmp`` spool path (the paired ``ApkRepoUploadCommand`` runs through
        ``put_file``, storing the bytes in ``remote_files``), then installs it as
        the ``dest`` file and removes the spool. This mirrors the
        install-and-remove: the spool bytes are popped out of ``remote_files``
        and stored at ``dest``, and the path is added to ``existing_files`` plus
        a minimal ``file_stats`` row (root-owned, mode 644 -- the real command's
        ``chmod 0644``), so the content-read (``ApkRepositoriesFile``), existence
        and metadata facts all see the installed file consistently. The
        ``apk_repositories`` seam is refreshed too: entries the *previous*
        content at ``dest`` parsed into are dropped and the new content's lines
        appended (both through ``ApkRepositories.parse``), so an add or a removal
        replaces rather than accumulates and a repeat ``apk.repository`` is a
        no-op once the fresh per-step fact cache sees them -- the refresh is
        content-based, never append-only, exactly like the real ``cp`` overlay.
        An absent spool path installs nothing (the paired ``apt.key`` and
        ``apt.sources_file`` mutators tolerate it the same way).
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        previous = self.remote_files.get(dest)
        if previous is not None:
            stale = ApkRepositories.parse(previous.decode("utf-8").splitlines())
            self.apk_repositories[:] = [
                entry for entry in self.apk_repositories if entry not in stale
            ]
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        self.file_stats[dest] = {
            "user": "root",
            "group": "root",
            "mode": 644,
            "size": len(data),
        }
        for entry in ApkRepositories.parse(data.decode("utf-8").splitlines()):
            if entry not in self.apk_repositories:
                self.apk_repositories.append(entry)

    def set_openrc_service_state(self, service: str, action: str) -> None:
        """Record a simulated ``rc-service <service> <action>``.

        ``openrc.service``'s runtime mutation. ``start``/``restart`` record
        ``started``, ``stop`` records ``stopped``, ``reload`` leaves the
        state word alone (a reload re-reads configuration without a state
        change). The word is updated in every runlevel listing the service
        appears in -- runtime state is global, while the seam is keyed by
        runlevel because ``rc-status <runlevel>`` lists per-runlevel
        assignments -- and a service no runlevel lists yet is inserted
        into ``default``, so starting an unassigned service stays
        observable through the default-runlevel facts (a documented
        simulation simplification).
        """
        if action == "reload":
            return
        state = "stopped" if action == "stop" else "started"
        found = False
        for services in self.openrc_service_states.values():
            if service in services:
                services[service] = state
                found = True
        if not found:
            self.openrc_service_states.setdefault("default", {})[service] = state

    def enable_openrc_service(self, service: str, runlevel: str) -> None:
        """Record a simulated ``rc-update add <service> <runlevel>``.

        Appends the service to the runlevel's assignment list
        (``openrc_runlevels``, which ``OpenrcRunlevels``/``OpenrcEnabled``
        read) and seeds a ``stopped`` state word in the runlevel's
        ``openrc_service_states`` listing -- enabling at boot never starts
        a service, and ``rc-status <runlevel>`` lists it once assigned. An
        already-assigned service is left alone (the operation's fact check
        only yields the add when absent).
        """
        names = self.openrc_runlevels.setdefault(runlevel, [])
        if service not in names:
            names.append(service)
        self.openrc_service_states.setdefault(runlevel, {}).setdefault(
            service, "stopped"
        )

    def disable_openrc_service(self, service: str, runlevel: str) -> None:
        """Record a simulated ``rc-update del <service> <runlevel>``.

        Drops the service from the runlevel's assignment list and from its
        ``openrc_service_states`` listing -- an unassigned service no
        longer appears in ``rc-status <runlevel>`` rows. The state words
        in *other* runlevels' listings are untouched (the real command
        only removes the one boot assignment). Absent entries are
        tolerated.
        """
        names = self.openrc_runlevels.get(runlevel)
        if names is not None and service in names:
            names.remove(service)
        services = self.openrc_service_states.get(runlevel)
        if services is not None:
            services.pop(service, None)

    def stack_openrc_runlevel(self, runlevel: str, target: str) -> None:
        """Record a simulated ``rc-update -s add <runlevel> <target>``.

        A stacked runlevel is a symlink inside the target's directory, so
        the runlevel name is appended to the target's assignment list
        (``OpenrcRunlevels`` reports it as an entry there). A repeat stack
        is a no-op.
        """
        names = self.openrc_runlevels.setdefault(target, [])
        if runlevel not in names:
            names.append(runlevel)

    def unstack_openrc_runlevel(self, runlevel: str, target: str) -> None:
        """Record a simulated ``rc-update -s del <runlevel> <target>``.

        Removes the runlevel's stack symlink from the target's assignment
        list; an absent entry is tolerated.
        """
        names = self.openrc_runlevels.get(target)
        if names is not None and runlevel in names:
            names.remove(runlevel)

    def create_openrc_runlevel(self, runlevel: str) -> None:
        """Record a simulated ``mkdir -p /etc/runlevels/<runlevel>``.

        Seeds the runlevel as an empty assignment list; ``mkdir -p`` on an
        existing directory is a no-op, and so is this.
        """
        self.openrc_runlevels.setdefault(runlevel, [])

    def remove_openrc_runlevel(self, runlevel: str) -> None:
        """Record a simulated ``rm -rf /etc/runlevels/<runlevel>``.

        Pops the runlevel's assignment list and state listing, and drops
        its name from every other runlevel's list -- the operation
        unstacks before removing, but the mutator stays consistent even
        when a test drives the descriptor directly (no dangling stack
        entry survives).
        """
        self.openrc_runlevels.pop(runlevel, None)
        self.openrc_service_states.pop(runlevel, None)
        for names in self.openrc_runlevels.values():
            if runlevel in names:
                names.remove(runlevel)

    def install_openrc_config_file(self, spool: str, dest: str) -> None:
        """Record a simulated ``openrc.config`` install of the spooled text.

        ``openrc.config`` first uploads the transformed rc.conf / conf.d text
        to a ``/tmp`` spool path (the paired ``OpenrcConfigUploadCommand`` runs
        through ``put_file``, storing the bytes in ``remote_files``), then
        installs it as the ``dest`` file and removes the spool. This mirrors
        the install-and-remove: the spool bytes are popped out of
        ``remote_files`` and stored at ``dest``, and the path is added to
        ``existing_files`` plus a minimal ``file_stats`` row (root-owned,
        mode 644 -- the real command's ``chmod 0644``), so the content-read
        (``OpenrcConfigFile``), existence and metadata facts all see the
        installed file consistently. There is no parsed store to refresh:
        ``OpenrcConfigFile`` reads ``remote_files`` directly, so the next
        step's fresh fact cache sees the new text and a repeat
        ``openrc.config`` is a no-op once the transform is a fixpoint. An
        absent spool path installs nothing (the ``install_apk_repo_file``
        tolerance).
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        self.file_stats[dest] = {
            "user": "root",
            "group": "root",
            "mode": 644,
            "size": len(data),
        }

    def _resolve_dnf_pin(self, name: str, version: str) -> str:
        """The version a pinned dnf install/downgrade records for ``name``.

        A literal pin is stored verbatim. A *wildcard* pin (``16.*``, issue
        #80) names no concrete version, so it resolves from the state the
        simulation does hold: a recorded version of the name the pattern
        matches (what real dnf resolves the glob to), otherwise the pattern
        verbatim -- which satisfies its own pin on the next pass, the
        convergence a real resolved ``16.20.2-1.el9`` gives.
        """
        if not _is_dnf_version_glob(version):
            return version
        for found in self.packages.get(name) or []:
            if _dnf_pin_satisfied_by(version, found):
                return found
        return version

    def _reconcile_dnf_upgradable(self, name: str | None = None) -> None:
        """Align pending upgrades with the simulated installed-version store.

        A package that is no longer installed has no pending upgrade. Installing
        the candidate or a newer version retires the row; an older installed
        version becomes the row's new ``installed`` value while the candidate
        remains pending.
        """
        for upgrade in list(self.dnf_upgradable):
            if name is not None and upgrade["name"] != name:
                continue
            versions = self.packages.get(upgrade["name"])
            if not versions:
                self.dnf_upgradable.remove(upgrade)
                continue
            installed = _newest_dnf_rpm_version(versions)
            if _compare_dnf_rpm_versions(installed, upgrade["candidate"]) >= 0:
                self.dnf_upgradable.remove(upgrade)
            else:
                upgrade["installed"] = installed

    def install_packages(self, packages: tuple[str, ...]) -> None:
        for package in packages:
            # A version pin (``pkg=version``) records exactly that version in
            # the name -> versions store, overwriting whatever was there
            # before (the ``install_apt_packages`` precedent), so a pinned
            # install converges even when the name was already present at a
            # different version; a *wildcard* pin resolves through
            # ``_resolve_dnf_pin`` (issue #80); an unpinned name with a
            # pending upgrade records that candidate and retires the row.
            name, sep, version = package.rpartition("=")
            if not sep:
                name = package
            pending = next(
                (entry for entry in self.dnf_upgradable if entry["name"] == name),
                None,
            )
            if sep:
                matches_pending = pending is not None and _dnf_pin_satisfied_by(
                    version, pending["candidate"]
                )
                self.packages[name] = [
                    pending["candidate"]
                    if matches_pending
                    else self._resolve_dnf_pin(name, version)
                ]
            else:
                if pending is not None:
                    self.packages[name] = [pending["candidate"]]
                else:
                    self.packages.setdefault(name, [""])
            self._reconcile_dnf_upgradable(name)
            for src, target in self.installs_links.get(name, {}).items():
                self.links[src] = target
                # The Link-fact seam too: files.link stats the path instead
                # of only probing readlink, so a package-dropped link must
                # answer with a row (root-owned, mode 777, the symlink
                # defaults) carrying its target.
                self.link_stats.setdefault(
                    src,
                    {
                        "mode": 777,
                        "user": "root",
                        "group": "root",
                        "link_target": target,
                    },
                )
            for path in self.installs_files.get(name, set()):
                self.existing_files.add(path)
                # The File-fact seam too: files.file(present=False) now
                # stats the path instead of only probing existence, so a
                # package-dropped file must answer with a metadata row
                # (root-owned mode 644, the rpm default).
                self.file_stats.setdefault(
                    path, {"mode": 644, "user": "root", "group": "root"}
                )

    def update_packages(
        self, packages: tuple[str, ...] = (), exclude: tuple[str, ...] = ()
    ) -> None:
        """Apply and retire pending upgrades selected by ``dnf update``.

        A bare command updates every non-excluded package; a named command
        updates only those names. Candidates move into ``packages`` in the same
        handler so a fresh ``DnfUpgradable`` read on the next pass is empty.
        """
        requested = set(packages)
        for upgrade in list(self.dnf_upgradable):
            name = upgrade["name"]
            if requested and name not in requested:
                continue
            if any(fnmatchcase(name, pattern) for pattern in exclude):
                continue
            self.packages[name] = [upgrade["candidate"]]
            self._reconcile_dnf_upgradable(name)

    def downgrade_packages(self, packages: tuple[str, ...]) -> None:
        """Record a simulated ``dnf downgrade``: pin the name to the requested
        version.

        ``dnf.packages(allow_downgrade=True)``'s mutation for a pinned
        ``<pkg>=<version>`` whose name is already installed at a different
        version. Always overwrites the name's versions with exactly the
        requested one (a wildcard pin resolved through ``_resolve_dnf_pin``,
        issue #80) and re-applies the same package side effects (dropped
        links/files) as ``install_packages``, keyed on the bare name.
        """
        for package in packages:
            name, sep, version = package.rpartition("=")
            if not sep:
                name, version = package, ""
            else:
                version = self._resolve_dnf_pin(name, version)
            self.packages[name] = [version]
            self._reconcile_dnf_upgradable(name)
            for src, target in self.installs_links.get(name, {}).items():
                self.links[src] = target
                self.link_stats.setdefault(
                    src,
                    {
                        "mode": 777,
                        "user": "root",
                        "group": "root",
                        "link_target": target,
                    },
                )
            for path in self.installs_files.get(name, set()):
                self.existing_files.add(path)
                self.file_stats.setdefault(
                    path, {"mode": 644, "user": "root", "group": "root"}
                )

    def remove_packages(self, packages: tuple[str, ...]) -> None:
        for package in packages:
            name, sep, version = package.rpartition("=")
            if not sep:
                self.packages.pop(package, None)
            else:
                # A pinned removal drops only the versions the pin satisfies --
                # verbatim for a literal pin, every match for a wildcard pin
                # (issue #80), the same ``_pin_satisfied_by`` comparison the
                # operation's presence gate makes -- and pops the name once no
                # versions remain, so a removal the gate promised always lands.
                versions = self.packages.get(name)
                if versions is not None:
                    versions[:] = [
                        found
                        for found in versions
                        if not _dnf_pin_satisfied_by(version, found)
                    ]
                    if not versions:
                        self.packages.pop(name, None)
            # A package installed from a ``.rpm`` (``dnf.rpm`` ``present=False``
            # reuses DnfRemoveCommand) must also leave ``rpm_packages``, or
            # ``RpmPackage`` would still report it installed.
            self.rpm_packages.pop(name if sep else package, None)
            self._reconcile_dnf_upgradable(name if sep else package)

    def install_rpm(self, src: str) -> None:
        """Record a simulated ``rpm -i``: mark the file's package installed.

        Reads the ``.rpm``'s name/version from ``rpm_files`` (the seam
        ``RpmPackage`` reads for a file path) and records them in
        ``rpm_packages`` plus ``packages``, so a repeat ``dnf.rpm`` is a no-op
        and ``DnfPackages`` also sees the package at that version. An unknown
        ``.rpm`` path has no metadata to install, so nothing changes.
        """
        info = self.rpm_files.get(src)
        if info is None:
            return
        name = info["name"]
        self.rpm_packages[name] = info["version"]
        self.packages[name] = [info["version"]]
        self._reconcile_dnf_upgradable(name)

    def install_deb(self, src: str) -> None:
        """Record a simulated ``dpkg -i``: mark the ``.deb``'s package installed.

        Reads the ``.deb``'s name/version from ``deb_files`` (the seam
        ``DebPackage`` reads for a file path) and records the version in
        ``apt_packages`` (the name -> sorted version list ``AptPackages``
        reads), so a repeat ``apt.deb`` is a no-op. Both install passes -- the
        tolerant first and the configuring final -- have the same simulated
        effect, and the middle ``apt-get install -f`` models no dependency
        resolution. An unknown ``.deb`` path has no metadata to install, so
        nothing changes. Kept separate from ``packages``/``rpm_packages`` (the
        dnf-side state) so apt and dnf never mix.
        """
        info = self.deb_files.get(src)
        if info is None:
            return
        self.apt_packages[info["name"]] = [info["version"]]

    def install_apt_packages(self, packages: tuple[str, ...]) -> None:
        """Record a simulated ``apt-get install``: mark the names installed.

        ``apt.packages``' install (and ``latest`` upgrade) mutation. A
        version pin (``pkg=version``) records exactly that version in
        ``apt_packages`` (the name -> sorted version list ``AptPackages``
        reads), so a repeat pinned install is a no-op. A *wildcard* pin
        (``pkg=16.*``, issue #41) names no concrete version, so it resolves
        from the state the simulation does hold: the pending candidate when
        the pattern matches it, otherwise the pattern verbatim -- which
        satisfies its own pin on the next pass, the convergence a real
        resolved ``16.20.2-1nodesource1`` gives.
        An unpinned name
        with a pending ``apt_upgradable`` entry moves to that candidate
        version and retires the entry -- what a real ``apt-get install``
        does, and what makes the fact-gated ``latest`` upgrade converge on
        a second pass; a pin retires the entry only when it matches the
        candidate version, literally or through the glob (any other pin
        leaves the package still
        upgradable). An unpinned name without a pending upgrade carries no
        repository metadata to resolve a version from, so it gets the
        ``[""]`` placeholder the baseline's own operation fixtures use for
        an unknown version -- and an already-installed name keeps its
        versions. Kept separate from ``packages``/``rpm_packages`` (the
        dnf-side state) so apt and dnf never mix.
        """
        for package in packages:
            name, sep, version = package.rpartition("=")
            if not sep:
                name = package
            pending = next(
                (entry for entry in self.apt_upgradable if entry["name"] == name),
                None,
            )
            matches_pending = pending is not None and (
                not sep or _pin_satisfied_by(version, pending["candidate"])
            )
            if sep:
                self.apt_packages[name] = [
                    pending["candidate"]
                    if _is_version_glob(version) and matches_pending
                    else version
                ]
            elif matches_pending:
                self.apt_packages[name] = [pending["candidate"]]
            else:
                self.apt_packages.setdefault(name, [""])
            if matches_pending:
                self.apt_upgradable.remove(pending)

    def remove_apt_packages(self, packages: tuple[str, ...]) -> None:
        """Record a simulated ``apt-get remove``/``purge``: drop the versions.

        The ``present=False`` direction of ``apt.deb`` and ``apt.packages``.
        A bare name pops the whole entry from ``apt_packages`` so
        ``AptPackages`` (and ``DebPackage``'s installed-name query) no
        longer report it; a version pin (``pkg=version``, which
        ``apt.packages`` passes through verbatim) drops only that version,
        popping the name once no versions remain. A wildcard pin
        (``pkg=16.*``, issue #41) drops every version the pattern matches --
        the same ``_pin_satisfied_by`` comparison the operation's presence
        gate makes, so a removal the gate promised always lands. An absent
        name/version is
        tolerated (the real command would exit non-zero, but the
        operation's fact check never yields the removal in that case).
        """
        for package in packages:
            name, sep, version = package.rpartition("=")
            if not sep:
                self.apt_packages.pop(package, None)
                continue
            versions = self.apt_packages.get(name)
            if versions is None:
                continue
            versions[:] = [
                found for found in versions if not _pin_satisfied_by(version, found)
            ]
            if not versions:
                self.apt_packages.pop(name, None)

    def upgrade_apt_packages(self) -> None:
        """Record a simulated ``apt-get upgrade``: apply pending upgrades.

        ``apt.upgrade``'s and ``apt.packages(upgrade=True)``'s mutation. Like
        ``dist_upgrade_apt_packages`` it moves every ``apt_upgradable``
        candidate version into ``apt_packages`` and clears
        ``apt_upgradable`` (a plain upgrade never installs new dependencies
        or removes conflicting packages, which the simulation does not
        model anyway), but zeroes the ``upgrade`` entry in
        ``apt_simulations`` -- the phrase both operations simulate -- so
        a repeat upgrade is a no-op.
        """
        for upgrade in self.apt_upgradable:
            self.apt_packages[upgrade["name"]] = [upgrade["candidate"]]
        self.apt_upgradable.clear()
        self.apt_simulations["upgrade"] = {
            "upgraded": 0,
            "newly_installed": 0,
            "removed": 0,
            "not_upgraded": 0,
        }

    def dist_upgrade_apt_packages(self) -> None:
        """Record a simulated ``apt-get dist-upgrade``: apply pending upgrades.

        ``apt.dist_upgrade``'s mutation. Moves every ``apt_upgradable``
        candidate version into ``apt_packages`` (the name -> sorted version
        list ``AptPackages`` reads), clears ``apt_upgradable`` (nothing left
        to upgrade) and zeroes the ``dist-upgrade`` entry in
        ``apt_simulations``, so a repeat ``apt.dist_upgrade`` is a no-op.
        Orphaned dependencies are left alone -- a plain dist-upgrade does
        not autoremove; that is ``auto_remove_apt_packages``' job.
        """
        for upgrade in self.apt_upgradable:
            self.apt_packages[upgrade["name"]] = [upgrade["candidate"]]
        self.apt_upgradable.clear()
        self.apt_simulations["dist-upgrade"] = {
            "upgraded": 0,
            "newly_installed": 0,
            "removed": 0,
            "not_upgraded": 0,
        }

    def auto_remove_apt_packages(self) -> None:
        """Record a simulated ``apt-get autoremove``: drop the removable names.

        ``apt.auto_remove``'s mutation. Pops each ``apt_autoremovable``
        entry's name from ``apt_packages`` so ``AptPackages`` no longer
        reports it,
        clears ``apt_autoremovable`` (nothing left to remove) and zeroes the
        ``autoremove`` entry in ``apt_simulations``, so a repeat
        ``apt.auto_remove`` is a no-op. An absent name is tolerated (the
        operation's fact check only yields names the simulation reported).
        """
        for entry in self.apt_autoremovable:
            self.apt_packages.pop(entry["name"], None)
        self.apt_autoremovable.clear()
        self.apt_simulations["autoremove"] = {
            "upgraded": 0,
            "newly_installed": 0,
            "removed": 0,
            "not_upgraded": 0,
        }

    def hold_apt_packages(self, packages: tuple[str, ...]) -> None:
        """Record a simulated ``apt-mark hold``: mark the names held.

        ``apt.mark``'s ``held=True`` mutation. Adds the names as entries to
        ``apt_held_packages`` (the list ``AptHeldPackages`` reads), keeping
        it sorted and de-duplicated as the fact's ``showhold`` parsing
        would, so a repeat hold is a no-op once the fresh per-step fact
        cache sees the change. Holding does not touch ``apt_packages`` --
        the mark keeps a package out of upgrades, it never installs or
        removes anything.
        """
        held = {entry["name"] for entry in self.apt_held_packages}
        self.apt_held_packages[:] = [
            {"name": name, "versions": []} for name in sorted(held | set(packages))
        ]

    def unhold_apt_packages(self, packages: tuple[str, ...]) -> None:
        """Record a simulated ``apt-mark unhold``: drop the held marks.

        ``apt.mark``'s ``held=False`` mutation. Removes the names' entries
        from
        ``apt_held_packages`` so ``AptHeldPackages`` no longer reports them
        (the list stays sorted). An absent name is tolerated -- the real
        ``apt-mark unhold`` reports "was already not on hold" and exits 0,
        and the operation's fact check never yields such a name anyway.
        """
        dropped = set(packages)
        self.apt_held_packages[:] = [
            entry for entry in self.apt_held_packages if entry["name"] not in dropped
        ]

    @staticmethod
    def _ppa_url(src: str) -> str:
        """The Launchpad URL a ``ppa:user/repo`` name expands to."""
        return f"http://ppa.launchpad.net/{src.removeprefix('ppa:')}/ubuntu"

    def add_ppa(self, src: str) -> None:
        """Record a simulated ``apt-add-repository``: add the PPA's source.

        ``apt.ppa``'s ``present=True`` mutation. A ``ppa:user/repo`` name
        expands to the Launchpad URL ``http://ppa.launchpad.net/user/repo/ubuntu``
        and is appended to ``apt_sources`` (the list ``AptSources`` reads) as a
        ``deb`` source with the ``main`` component and the host's codename (the
        ``lsb_release`` seam's ``Codename``, ``""`` when unset -- the simulation
        models no release detection). A repeat add of the same URL is a no-op.
        The entry carries the ``filename`` of the ``.list`` file a real
        ``apt-add-repository`` would write (``<owner>-ubuntu-<repo>-<codename>.list``).
        The signing key ``apt-add-repository`` also imports is not modeled,
        unlike ``install_apt_key``, which records its key in ``apt_keys``.
        """
        url = self._ppa_url(src)
        if any(source["url"] == url for source in self.apt_sources):
            return
        # apt-add-repository writes one .list file per PPA, named
        # <owner>-ubuntu-<repo>-<codename>.list; record that provenance so the
        # entry matches the file a real add would create.
        owner, _, repo = src.removeprefix("ppa:").partition("/")
        codename = self.lsb_release.get("Codename", "")
        self.apt_sources.append(
            {
                "type": "deb",
                "url": url,
                "distribution": codename,
                "components": ["main"],
                "options": {},
                "filename": f"/etc/apt/sources.list.d/{owner}-ubuntu-{repo}-{codename}.list",
            }
        )

    def remove_ppa(self, src: str) -> None:
        """Record a simulated ``apt-add-repository --remove``: drop the PPA.

        ``apt.ppa``'s ``present=False`` mutation. Removes every ``apt_sources``
        entry whose URL matches the PPA's Launchpad URL, so ``AptSources`` no
        longer reports it. An absent PPA is tolerated (the real command would
        exit non-zero, but the operation only yields the removal once it has
        read the source as present, so this seam rarely sees an absent one).
        """
        url = self._ppa_url(src)
        self.apt_sources[:] = [s for s in self.apt_sources if s["url"] != url]

    @staticmethod
    def _legacy_sources_entries(data: bytes, filename: str | None = None) -> list[AptSource]:
        """Parse the ``AptSource`` entries one legacy sources file lists.

        Blank and ``#`` comment lines are skipped and lines the fact's regex
        cannot parse contribute nothing -- exactly how ``AptSources`` reads a
        ``.list`` group -- so the ``apt_sources`` seam stays consistent with
        what the fact would report for the same bytes. ``filename`` is the
        file's provenance, attached to every entry when known.
        """
        entries: list[AptSource] = []
        for raw in data.decode("utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parsed = AptSources._parse_list_line(line, filename)
            if parsed is not None:
                entries.append(parsed)
        return entries

    def install_lxc_config_file(
        self, spool: str, dest: str, elevated: bool, *, merge: bool = False
    ) -> None:
        """Install spooled LXC config text and refresh every related seam."""
        data = self.remote_files.get(spool)
        if data is None:
            return
        container_name = PurePosixPath(dest).parent.name
        prefix = "elevated_" if elevated else ""
        files = getattr(self, f"{prefix}lxc_config_files")
        if merge:
            current = files.get(container_name)
            if current is None:
                # Real merge install runs ``test -f dest && ...`` and fails.
                command = LxcConfigInstallCommand(spool=spool, dest=dest, merge=True)
                raise CommandError(
                    self.name, command.shell(), 1, "simulated LXC container config missing"
                )
            requested = tuple(_parse_config(data.decode("utf-8")).items())
            text = _transform_config(current, requested, True)
        else:
            text = data.decode("utf-8")
        data = self.remote_files.pop(spool)
        configs = getattr(self, f"{prefix}lxc_configs")
        files[container_name] = text
        configs[container_name] = _parse_config(text)
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        self.file_stats[dest] = {
            "user": "root", "group": "root", "mode": 644, "size": len(data),
        }
        self.existing_files.discard(spool)
        self.file_stats.pop(spool, None)

    def manage_lxc_container(self, cmd: LxcCommand, elevated: bool) -> None:
        """Mirror one classic-LXC descriptor into the selected identity's state."""
        prefix = "elevated_" if elevated else ""
        containers = getattr(self, f"{prefix}lxc_containers")
        infos = getattr(self, f"{prefix}lxc_container_info")
        configs = getattr(self, f"{prefix}lxc_configs")
        files = getattr(self, f"{prefix}lxc_config_files")
        snapshots = getattr(self, f"{prefix}lxc_snapshots")
        name = cmd.container_name
        if cmd.action == "create":
            base = getattr(self, f"{prefix}lxc_config_path")
            template_config = (
                f"lxc.rootfs.path = dir:{base}/{name}/rootfs\n"
                "lxc.include = /usr/share/lxc/config/common.conf\n"
            )
            containers[name] = {"state": "STOPPED", "ipv4": "-", "autostart": "0"}
            infos[name] = {"name": name, "state": "STOPPED", "pid": "-1"}
            configs[name] = _parse_config(template_config)
            files[name] = template_config
            snapshots[name] = []
        elif cmd.action in {"start", "stop"}:
            if name in containers:
                state = "RUNNING" if cmd.action == "start" else "STOPPED"
                containers[name]["state"] = state
                infos.setdefault(name, {"name": name})["state"] = state
                infos[name]["pid"] = "1" if cmd.action == "start" else "-1"
        elif cmd.action == "destroy":
            containers.pop(name, None)
            infos.pop(name, None)
            configs.pop(name, None)
            files.pop(name, None)
            snapshots.pop(name, None)
        elif cmd.action == "snapshot":
            if cmd.present:
                existing = snapshots.setdefault(name, [])
                number = 0
                while f"snap{number}" in existing:
                    number += 1
                existing.append(f"snap{number}")
            else:
                snapshots.setdefault(name, [])
                snapshots[name] = [
                    snapshot for snapshot in snapshots[name] if snapshot != cmd.snapshot_name
                ]
        # attach/restart have no additional fact-visible effect in this model.

    def _qemu_stores(
        self, elevated: bool
    ) -> tuple[
        dict[int, QemuVm],
        dict[int, str],
        dict[int, dict[str, str]],
        dict[int, list[str]],
        dict[int, str],
    ]:
        """The selected identity's five Proxmox guest stores."""
        prefix = "elevated_" if elevated else ""
        return (
            getattr(self, f"{prefix}qemu_vms"),
            getattr(self, f"{prefix}qemu_vm_status"),
            getattr(self, f"{prefix}qemu_vm_config"),
            getattr(self, f"{prefix}qemu_vm_snapshots"),
            getattr(self, f"{prefix}qemu_vm_lock"),
        )

    @staticmethod
    def _qemu_mem_mib(config: dict[str, str]) -> float:
        """One guest config's allocated memory, in MiB.

        The cluster listing reports ``maxmem`` -- what the guest is configured
        with -- rather than the memory its process currently holds, so this
        stays put while the guest stops and starts (``qm list``'s MEMORY
        column, by contrast, reads 0 until the guest runs).
        """
        memory = config.get("memory", "")
        return float(memory) if memory.isdigit() else 512.0

    @staticmethod
    def _qemu_bootdisk_gib(config: dict[str, str]) -> float:
        """One guest config's boot disk, in GiB (the listing's ``maxdisk``).

        The listing reports the *boot* disk only, and which drive that is
        depends on the ``boot`` order; the simulation takes the first attached
        drive of the usual creation order, which is what a guest built by
        ``qm.vm``/``qm.clone`` has.
        """
        for drive in ("scsi0", "virtio0", "sata0", "ide0"):
            size = _drive_size(config.get(drive, ""))
            if size:
                return round(size / 1024**3, 2)
        return 0.0

    @staticmethod
    def _qemu_drive_value(vmid: int, key: str, value: str) -> str:
        """Expand a ``storage:SIZE`` drive argument the way ``qm`` stores it.

        ``qm create scsi0=local-lvm:32G`` writes
        ``local-lvm:vm-100-disk-0,size=32G``, and that printed form is what
        ``qm config`` answers and ``qm.disk`` reads the current size from, so
        the seam normalizes on write. A value that already names a volume (or
        carries a ``size=`` property) is stored verbatim.
        """
        if not _DRIVE_NAME.fullmatch(key):
            return value
        volume, separator, tail = value.partition(":")
        if not separator or _drive_size(value) is not None:
            return value
        requested, _, rest = tail.partition(",")
        try:
            size = _parse_size(requested)
        except ValueError:
            return value
        index = key[-1] if key[-1].isdigit() else "0"
        stored = f"{volume}:vm-{vmid}-disk-{index},size={_format_size(size)}"
        return f"{stored},{rest}" if rest else stored

    def _qemu_power(
        self,
        vmid: int,
        status: str,
        vms: dict[int, QemuVm],
        statuses: dict[int, str],
    ) -> None:
        """Move one guest to ``status`` in both places ``qm`` reports it.

        The two reads disagree by design: ``QemuVmStatus`` answers the QMP
        status (so a suspended guest is ``suspended``), while the listing
        carries the coarse one the cluster resource API publishes. Nothing
        else about the row moves -- ``mem_mib`` is the allocated memory, which
        a stopped guest keeps.
        """
        statuses[vmid] = status
        row = vms.get(vmid)
        if row is not None:
            row["status"] = status

    def manage_qemu_vm(self, cmd: QemuCommand, elevated: bool = False) -> None:
        """Mirror one ``qm`` descriptor into the selected identity's guest state.

        Every action keeps the five stores consistent, because the module's
        facts are separate reads of the same guest: ``QemuVms`` lists,
        ``QemuVmStatus`` powers, ``QemuVmConfig`` configures,
        ``QemuVmLock`` locks and ``QemuVmSnapshots`` snapshots. ``create`` and
        ``clone`` register a stopped, unlocked guest with ``qm``'s own defaults
        (``cores=1``, ``memory=512``, a ``vmbr0`` ``net0``) plus the requested
        options; a clone drops the internal snapshot keys, the ``lock`` key and
        the ``template`` flag and renames its disks, exactly as ``clone_vm``
        does. ``template`` writes the flag ``qm config`` prints (and, on a real
        node, converts the volumes to base images); ``suspend`` parks a guest as
        ``suspended`` (or as ``stopped`` for the to-disk form, whose RAM has
        been written out); ``unlock`` drops the lock entry; ``wait`` only blocks
        on a real node, so it changes nothing here; ``cloudinit_update``
        rewrites the seed volume no fact prints, so it leaves the stores alone.
        ``destroy`` removes every entry -- ``--purge`` only decides whether
        backups and templates go too, and the simulation tracks neither. An
        unknown guest changes nothing, which is how ``qm`` answers (it dies), so
        a test that wants to see an operation refuse does seed the seams itself.
        """
        vms, statuses, configs, snapshots, locks = self._qemu_stores(elevated)
        vmid = cmd.vmid
        options = dict(cmd.options)
        if cmd.action == "create":
            config = {
                key: self._qemu_drive_value(vmid, key, value)
                for key, value in options.items()
            }
            config.setdefault("cores", "1")
            config.setdefault("memory", "512")
            config.setdefault("net0", "virtio,bridge=vmbr0")
            configs[vmid] = config
            snapshots[vmid] = []
            locks.pop(vmid, None)
            vms[vmid] = {
                "node": self.qemu_local_node,
                "name": config.get("name") or f"VM {vmid}",
                "status": "stopped",
                "mem_mib": self._qemu_mem_mib(config),
                "bootdisk_gib": self._qemu_bootdisk_gib(config),
            }
            statuses[vmid] = "stopped"
            return
        if cmd.action == "clone":
            source = configs.get(vmid)
            if source is None or cmd.new_id is None:
                return
            new_id = cmd.new_id
            config = {
                key: self._qemu_drive_value(new_id, key, value).replace(
                    f"vm-{vmid}-", f"vm-{new_id}-"
                )
                for key, value in source.items()
                if key not in _QEMU_CLONE_DROPPED
            }
            if options.get("name"):
                config["name"] = options["name"]
            else:
                config.pop("name", None)
            if options.get("storage"):
                config = {
                    key: (
                        f"{options['storage']}:{value.partition(':')[2]}"
                        if _DRIVE_NAME.fullmatch(key) and ":" in value
                        else value
                    )
                    for key, value in config.items()
                }
            configs[new_id] = config
            locks.pop(new_id, None)
            # A full clone carries no snapshot tree; a linked clone follows the
            # template, which is the only guest that can be cloned that way.
            snapshots[new_id] = (
                [] if options.get("full") == "1" else list(snapshots.get(vmid, []))
            )
            vms[new_id] = {
                "node": self.qemu_local_node,
                "name": config.get("name") or f"VM {new_id}",
                "status": "stopped",
                "mem_mib": self._qemu_mem_mib(config),
                "bootdisk_gib": self._qemu_bootdisk_gib(config),
            }
            statuses[new_id] = "stopped"
            return
        if cmd.action == "destroy":
            vms.pop(vmid, None)
            statuses.pop(vmid, None)
            configs.pop(vmid, None)
            snapshots.pop(vmid, None)
            locks.pop(vmid, None)
            return
        config = configs.get(vmid)
        if config is None:
            return
        if cmd.action in {"start", "reboot", "resume"}:
            self._qemu_power(vmid, "running", vms, statuses)
        elif cmd.action in {"stop", "shutdown"}:
            self._qemu_power(vmid, "stopped", vms, statuses)
        elif cmd.action == "suspend":
            # Suspend-to-RAM parks the guest; suspend-to-disk has written its
            # RAM out, so the guest it leaves behind is stopped.
            self._qemu_power(
                vmid,
                "stopped" if options.get("todisk") == "1" else "suspended",
                vms,
                statuses,
            )
        elif cmd.action == "unlock":
            locks.pop(vmid, None)
        elif cmd.action == "wait":
            # ``qm wait`` blocks until the guest stops; the simulated guest is
            # already at whatever state the test seeded, so nothing to do.
            pass
        elif cmd.action == "set":
            for key, value in options.items():
                config[key] = self._qemu_drive_value(vmid, key, value)
            for key in cmd.delete_keys:
                config.pop(key, None)
        elif cmd.action == "disk_resize":
            drive = cmd.drive or ""
            value = config.get(drive, "")
            current = _drive_size(value)
            if current is not None and cmd.size:
                grown = current + _parse_size(cmd.size)
                config[drive] = _drive_size_set(value, grown)
        elif cmd.action == "disk_unlink":
            drive = cmd.drive or ""
            value = config.pop(drive, None)
            # ``qm`` only deletes the volume with ``--force 1``; without it the
            # unlink just drops the drive key and parks the volume under the
            # next free ``unusedN`` entry. An ``unusedN`` unlink always removes
            # physically, which is what the CLI documents.
            if (
                value is not None
                and options.get("force") != "1"
                and not drive.startswith("unused")
            ):
                index = 0
                while f"unused{index}" in config:
                    index += 1
                config[f"unused{index}"] = value
        elif cmd.action == "template":
            config["template"] = "1"
        elif cmd.action == "cloudinit_update":
            # Regenerating the seed rewrites the guest's own cloud-init volume;
            # no ``qm`` fact prints that volume's inputs, so there is nothing
            # for the guest stores to record.
            pass
        elif cmd.action == "snapshot":
            names = snapshots.setdefault(vmid, [])
            if cmd.snapshot_name not in names:
                names.append(cmd.snapshot_name)
            if options.get("vmstate") == "1":
                config["vmstate"] = "1"
            config.setdefault("snaptime", "1700000000")
        elif cmd.action == "delsnapshot":
            snapshots[vmid] = [
                name for name in snapshots.get(vmid, []) if name != cmd.snapshot_name
            ]
        elif cmd.action == "rollback":
            names = snapshots.setdefault(vmid, [])
            if cmd.snapshot_name in names:
                names[:] = names[: names.index(cmd.snapshot_name) + 1]
            config["parent"] = cmd.snapshot_name or config.get("parent", "")
            self._qemu_power(
                vmid,
                "running" if options.get("start") == "1" else "stopped",
                vms,
                statuses,
            )
        row = vms.get(vmid)
        if row is not None:
            row["name"] = config.get("name") or f"VM {vmid}"
            row["mem_mib"] = self._qemu_mem_mib(config)
            row["bootdisk_gib"] = self._qemu_bootdisk_gib(config)

    def install_apt_repo_file(self, spool: str, dest: str) -> None:
        """Record a simulated ``apt.repo`` install of the spooled sources text.

        ``apt.repo`` first uploads the transformed file text to a ``/tmp``
        spool path (the paired ``AptRepoUploadCommand`` runs through
        ``put_file``, storing the bytes in ``remote_files``), then installs
        it as the ``dest`` sources file and removes the spool. This mirrors
        the install-and-remove: the spool bytes are popped out of
        ``remote_files`` and stored at ``dest``, and the path is added to
        ``existing_files`` plus a minimal ``file_stats`` row (root-owned,
        mode 644 -- the real command's ``chmod 0644``), so the content-read
        (``AptSourcesFile``), existence and metadata facts all see the
        installed file consistently. The ``apt_sources`` seam is refreshed
        by provenance: every entry whose ``filename`` is ``dest`` is dropped
        and the new content's legacy lines (each carrying ``filename=dest``)
        appended, so an add or a removal replaces rather than accumulates
        and a repeat ``apt.repo`` is a no-op once the fresh per-step fact
        cache sees them. Entries from other files are left alone, which is
        what lets a global removal rewrite one file without disturbing the
        rest. An absent spool path installs nothing.
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self.apt_sources[:] = [s for s in self.apt_sources if s.get("filename") != dest]
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        self.file_stats[dest] = {
            "user": "root",
            "group": "root",
            "mode": 644,
            "size": len(data),
        }
        for entry in self._legacy_sources_entries(data, dest):
            if entry not in self.apt_sources:
                self.apt_sources.append(entry)

    def install_apt_sources_file(self, spool: str, dest: str) -> None:
        """Record a simulated ``apt.sources_file`` install of the spooled deb822.

        ``apt.sources_file`` first uploads the generated content to a
        ``/tmp`` spool path (the paired ``AptSourcesFileUploadCommand`` runs
        through ``put_file``, storing the bytes in ``remote_files``), then
        installs it as the ``dest`` sources file and removes the spool. This
        mirrors the install-and-remove: the spool bytes are popped out of
        ``remote_files`` and stored at ``dest``, and the path is added to
        ``existing_files`` plus a minimal ``file_stats`` row (root-owned,
        mode 644 -- the real command's ``chmod 0644``), so the file facts
        see the installed file consistently. The ``apt_sources`` seam is
        refreshed by provenance: every entry whose ``filename`` is ``dest``
        is dropped and the new content's entries (``AptSources``' deb822
        parser, each carrying ``filename=dest``) appended, so a rewrite
        replaces rather than accumulates and a repeat write is a no-op once
        the fresh per-step fact cache sees them. Entries from other files
        are left alone (mirrored by ``install_apt_repo_file``). An absent
        spool path installs nothing.

        The same mutator serves the URL ``signed_by`` form's keyring install
        (issue #17): ``dest`` is then ``/etc/apt/keyrings/<filename>.asc``
        holding ASCII-armored key text, which the deb822 parser reads as
        zero entries -- only the file seams change, exactly as on the host.
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self.apt_sources[:] = [s for s in self.apt_sources if s.get("filename") != dest]
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        self.file_stats[dest] = {
            "user": "root",
            "group": "root",
            "mode": 644,
            "size": len(data),
        }
        for entry in AptSources._parse_deb822_file(data.decode("utf-8").splitlines(), dest):
            if entry not in self.apt_sources:
                self.apt_sources.append(entry)

    def remove_apt_sources_file(self, path: str) -> None:
        """Record a simulated ``rm -f`` of a deb822 sources file.

        ``apt.sources_file``'s ``present=False`` mutation. The content
        bytes (``remote_files``), the existence marker (``existing_files``)
        and any ``file_stats`` row all go, and every ``apt_sources`` entry
        whose ``filename`` is ``path`` is dropped so ``AptSources`` no longer
        reports them (provenance-based, like the install mutators). An
        absent path is tolerated: ``rm -f`` exits 0 on a missing file and
        the operation always yields the removal.

        Also serves the URL ``signed_by`` form's keyring removals (issue
        #17): the managed ``/etc/apt/keyrings/<filename>.asc``/``.gpg``
        paths clear through the same seams.
        """
        self.remote_files.pop(path, None)
        self.apt_sources[:] = [s for s in self.apt_sources if s.get("filename") != path]
        self.existing_files.discard(path)
        self.file_stats.pop(path, None)

    def import_key(self, path: str) -> None:
        """Record a simulated ``rpm --import`` of the spooled key at ``path``.

        ``dnf.key`` first uploads the key stream to a ``/tmp`` spool path (the
        paired ``DnfKeyUploadCommand`` runs through ``put_file``, storing the
        bytes in ``remote_files``), then imports and removes it. This mirrors
        the import-and-remove: the spool bytes are popped out of
        ``remote_files`` and recorded in ``imported_keys``, so a test can assert
        both that the key was imported and that the spool file was cleaned up.
        A stub ``RpmGpgKey`` entry also lands in ``rpm_gpg_keys`` so
        ``RpmGpgKeys`` reports the import and a ``present=False`` removal can
        find it. The simulation models no OpenPGP parsing (the
        ``import_gpg_key`` precedent): the stub's keyid and release are
        derived from the content hash (stable across phases), not from the
        real key material, and its summary is a placeholder -- a test wanting
        a realistic keyid seeds ``rpm_gpg_keys`` directly. An already-present
        keyid/release pair is left alone (rpm's re-import is a no-op); an
        absent spool path imports nothing.
        """
        data = self.remote_files.pop(path, None)
        if data is not None:
            self.imported_keys.add(data)
            digest = hashlib.sha256(data).hexdigest()
            keyid, release = digest[-8:], digest[:8]
            if not any(
                entry["keyid"] == keyid and entry["release"] == release
                for entry in self.rpm_gpg_keys
            ):
                self.rpm_gpg_keys.append(
                    {
                        "keyid": keyid,
                        "release": release,
                        "summary": "gpg(reemote simulated key)",
                    }
                )

    def remove_rpm_gpg_key(self, keyid: str, release: str) -> None:
        """Record a simulated ``rpm -e`` of one ``gpg-pubkey`` pseudo-package.

        ``dnf.key``'s ``present=False`` mutation: the entry naming the keyid
        and release leaves ``rpm_gpg_keys``, so ``RpmGpgKeys`` no longer
        reports it and a repeat removal plans a no-op. The raw bytes stay in
        ``imported_keys`` -- that store observes the import event, not the
        rpmdb state. An absent entry is tolerated (the operation only yields
        the erase for a key the fact reported present).
        """
        self.rpm_gpg_keys[:] = [
            entry
            for entry in self.rpm_gpg_keys
            if not (entry["keyid"] == keyid and entry["release"] == release)
        ]

    def install_apt_key(self, spool: str, dest: str) -> None:
        """Record a simulated ``apt.key`` install of the spooled key at ``spool``.

        ``apt.key`` first uploads the key stream to a ``/tmp`` spool path (the
        paired ``AptKeyUploadCommand`` runs through ``put_file``, storing the
        bytes in ``remote_files``), then installs it as the ``dest`` keyring
        file and removes the spool. This mirrors the install-and-remove: the
        spool bytes are popped out of ``remote_files`` and stored at ``dest``,
        and the keyring path is added to ``existing_files`` plus a minimal
        ``file_stats`` row (root-owned, mode 644 -- the real command's
        ``chmod 0644``), so ``FileExists``, ``File`` and the content-read
        facts all see the installed file consistently. The simulated install
        models no ``gpg --dearmor``: armored content is stored verbatim (the
        real command would write its binary conversion).

        A stub ``AptKey`` entry also lands in ``apt_keys`` so ``AptKeys``
        reports the installed keyring and a ``keyid``-gated repeat install
        plans a no-op (the ``import_key``/``import_gpg_key`` precedent, issue
        #53). The simulation models no OpenPGP parsing: the stub's fingerprint
        is derived from the content hash (stable across phases) and its id is
        that fingerprint's last 16 digits -- a test wanting a realistic key id
        seeds ``apt_keys`` directly. An already-present id is left alone (the
        real keyring would simply hold the same key twice at worst); an absent
        spool path installs nothing.
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        self.file_stats[dest] = {
            "user": "root",
            "group": "root",
            "mode": 644,
            "size": len(data),
        }
        fingerprint = hashlib.sha256(data).hexdigest().upper()[:40]
        if not any(entry["id"] == fingerprint[-16:] for entry in self.apt_keys):
            self.apt_keys.append(
                {
                    "id": fingerprint[-16:],
                    "validity": "-",
                    "length": 4096,
                    "fingerprint": fingerprint,
                    "subkeys": [],
                }
            )

    def _store_gpg_keyring_file(self, dest: str, data: bytes) -> None:
        """Record a keyring file write consistently across every consulted seam.

        The shared core of ``install_gpg_key`` and ``dearmor_gpg_key``: the
        bytes land in ``remote_files``, the path joins ``existing_files``
        (the ``_KeyringFileExists``/``FileExists`` probe) and a minimal
        ``file_stats`` row (root-owned, mode 644 -- the real commands'
        ``chmod 0644``), and the ``gpg_keyrings`` entry for ``dest`` is
        upserted so ``GpgKeyrings`` sees the file too. The upserted entry
        carries empty keys: the simulation models no key material, so a
        test seeds the keys a keyring holds directly (an existing entry's
        seeded keys are kept -- a re-install over a seeded keyring does not
        erase the test's key fixture).
        """
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        self.file_stats[dest] = {
            "user": "root",
            "group": "root",
            "mode": 644,
            "size": len(data),
        }
        for keyring in self.gpg_keyrings:
            if keyring["path"] == dest:
                break
        else:
            self.gpg_keyrings.append(
                {"path": dest, "format": dest.split(".")[-1].lower(), "keys": []}
            )

    def install_gpg_key(self, spool: str, dest: str) -> None:
        """Record a simulated ``gpg.key`` install of the spooled key at ``spool``.

        ``gpg.key`` first uploads the key stream to a ``/tmp`` spool path (the
        paired ``GpgKeyUploadCommand`` runs through ``put_file``, storing the
        bytes in ``remote_files``), then installs it as the ``dest`` keyring
        file and removes the spool. This mirrors the install-and-remove: the
        spool bytes are popped out of ``remote_files`` and stored at ``dest``
        via ``_store_gpg_keyring_file``, so ``FileExists``, ``File``,
        ``GpgKeyrings`` and the content-read facts all see the installed file
        consistently. The simulated install models no ``gpg --dearmor``:
        armored content is stored verbatim (the real command would write its
        binary conversion). An absent spool path installs nothing.
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self._store_gpg_keyring_file(dest, data)

    def remove_gpg_keyring(self, path: str) -> None:
        """Record a simulated ``rm -f`` of a whole keyring file.

        The ``present=False`` direction of ``gpg.key`` without ``keyid``
        (and the all-keys-match removal of an armored keyring): the file
        leaves ``remote_files``, ``existing_files`` and ``file_stats``, and
        its ``gpg_keyrings`` entry is dropped, so every fact that consulted
        the file sees it gone. An absent path is left alone (``rm -f`` never
        fails on one).
        """
        self.remote_files.pop(path, None)
        self.existing_files.discard(path)
        self.file_stats.pop(path, None)
        self.gpg_keyrings[:] = [kr for kr in self.gpg_keyrings if kr["path"] != path]

    def delete_gpg_keys(self, keyring: str, fingerprints: tuple[str, ...]) -> None:
        """Record a simulated selective ``gpg --delete-keys`` on one keyring.

        Drops the key entries whose fingerprint (or id, when no fingerprint
        was attached -- the operation's own fallback) is named, keeping the
        rest and the file itself: the emptied-file pruning is the separate
        ``cleanup_empty_gpg_keyring`` step that follows. An unseeded keyring
        path deletes nothing (the simulation cannot list unmodeled keys).
        """
        for kr in self.gpg_keyrings:
            if kr["path"] == keyring:
                kr["keys"] = [
                    key
                    for key in kr["keys"]
                    if key.get("fingerprint", key["id"]) not in fingerprints
                ]
                break

    def cleanup_empty_gpg_keyring(self, keyring: str) -> None:
        """Record the simulated empty-keyring pruning after a selective delete.

        Mirrors the real command's ``--list-keys | grep -q '^pub' || rm -f``:
        when the seeded keyring entry holds no keys left, the whole file is
        removed (``remove_gpg_keyring``); a keyring with surviving keys -- or
        an unseeded path, whose keys the simulation cannot list -- is left
        alone.
        """
        for kr in self.gpg_keyrings:
            if kr["path"] == keyring:
                if not kr["keys"]:
                    self.remove_gpg_keyring(keyring)
                break

    def dearmor_gpg_key(self, src: str, dest: str) -> None:
        """Record a simulated ``gpg.dearmor`` conversion between remote paths.

        Reads the armored bytes from ``remote_files`` at ``src`` (which stays
        -- dearmor does not consume its input) and stores them at ``dest``
        via ``_store_gpg_keyring_file``, so the output file is visible to
        every consulted seam. Like the install mutator it models no actual
        dearmoring: the content is stored verbatim (the real command would
        write its binary conversion). An absent ``src`` writes nothing (the
        real ``gpg`` would fail; the seam stays safe regardless).
        """
        data = self.remote_files.get(src)
        if data is None:
            return
        self._store_gpg_keyring_file(dest, data)

    def import_gpg_key(self, spool: str, keyring: str | None = None) -> None:
        """Record a simulated ``gpg.import_key`` of the spooled key stream.

        Pops the spool bytes out of ``remote_files`` (the paired
        ``GpgImportUploadCommand`` stored them via ``put_file``) and appends
        a stub ``GpgKeyInfo`` entry so a repeat import with ``keyid`` sees
        the key. Without ``keyring`` the stub lands in ``gpg_keys`` (the
        default keychain). With ``keyring`` the import is path-scoped: the
        stub is appended to that file's ``gpg_keyrings`` entry (created
        when absent), the spool bytes are *appended* to the file's
        ``remote_files`` content -- gpg merges into the keyring, it does
        not overwrite it -- and the existence/metadata seams are maintained
        like ``_store_gpg_keyring_file`` (root-owned, mode 644, the real
        command's ``chmod 0644``); the default keychain stays untouched.
        The simulation models no OpenPGP parsing: the stub's fingerprint is
        derived from the content hash (stable across phases), it carries no
        uid, and secret material is not modeled into ``gpg_secret_keys`` (a
        test seeds that directly). An already-present fingerprint is left
        alone (gpg's merge is a no-op); an absent spool path imports
        nothing.
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        fingerprint = hashlib.sha256(data).hexdigest().upper()[:40]
        stub: GpgKeyInfo = {
            "id": fingerprint[-16:],
            "validity": "u",
            "length": 4096,
            "fingerprint": fingerprint,
            "subkeys": [],
        }
        if keyring is None:
            if any(key.get("fingerprint") == fingerprint for key in self.gpg_keys):
                return
            self.gpg_keys.append(stub)
            return
        entry = next((kr for kr in self.gpg_keyrings if kr["path"] == keyring), None)
        if entry is None:
            entry = {"path": keyring, "format": keyring.split(".")[-1].lower(), "keys": []}
            self.gpg_keyrings.append(entry)
        if any(key.get("fingerprint") == fingerprint for key in entry["keys"]):
            return
        entry["keys"].append(stub)
        merged = self.remote_files.get(keyring, b"") + data
        self.remote_files[keyring] = merged
        self.existing_files.add(keyring)
        self.file_stats[keyring] = {
            "user": "root",
            "group": "root",
            "mode": 644,
            "size": len(merged),
        }

    def export_gpg_key(self, keyid: str, dest: str, armor: bool, secret: bool) -> None:
        """Record a simulated ``gpg.export_key`` write of one key to ``dest``.

        The export file lands in ``remote_files``, ``existing_files`` and a
        minimal ``file_stats`` row, so the existence/content facts see it
        consistently -- but *not* in ``gpg_keyrings``: an export is a key
        dump, not an installed keyring. No real key material is modeled:
        the bytes are a deterministic placeholder naming the exported key
        (armored markers with ``armor``, a PRIVATE block for ``secret``).
        """
        if armor:
            kind = "PRIVATE" if secret else "PUBLIC"
            data = (
                f"-----BEGIN PGP {kind} KEY BLOCK-----\n"
                f"simulated export of {keyid}\n"
                f"-----END PGP {kind} KEY BLOCK-----\n"
            ).encode()
        else:
            data = f"\x99simulated export of {keyid}".encode()
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        self.file_stats[dest] = {
            "user": "root",
            "group": "root",
            "mode": 644,
            "size": len(data),
        }

    def delete_gpg_key(self, fingerprint: str, secret: bool) -> None:
        """Record a simulated ``gpg.delete_key`` from the default keychain.

        Drops the named key (matched by fingerprint, or id when none was
        attached -- the operation's own fallback) from ``gpg_keys``, and
        from ``gpg_secret_keys`` too with ``secret`` (the
        ``--delete-secret-and-public-keys`` form removes both halves). The
        key's ownertrust assignment leaves ``gpg_trust`` either way, like
        the real trustdb prune. Keyring *files* are untouched -- this
        mutator models the keychain, not ``gpg.key``'s removal. The real
        gpg refusal to delete a public key that still has secret material
        is not modeled; the seam stays safe regardless.
        """
        self.gpg_keys[:] = [
            key
            for key in self.gpg_keys
            if key.get("fingerprint", key["id"]) != fingerprint
        ]
        if secret:
            self.gpg_secret_keys[:] = [
                key
                for key in self.gpg_secret_keys
                if key.get("fingerprint", key["id"]) != fingerprint
            ]
        self.gpg_trust[:] = [
            entry for entry in self.gpg_trust if entry["fingerprint"] != fingerprint
        ]

    def gen_gpg_key(
        self, real_name: str, email: str, algo: str, length: int, expire: str
    ) -> None:
        """Record a simulated ``gpg.gen_key`` in the default keychain.

        Appends a stub key entry to ``gpg_keys`` *and* ``gpg_secret_keys``
        (a real generation creates both halves) plus the ultimate
        ownertrust assignment a fresh own key exports, so a repeat
        ``gen_key`` sees the uid and every consulted fact stays consistent.
        The stub's fingerprint/uid_hash derive from the uid's hash (stable
        across phases); ``algo`` and ``expire`` are not recorded -- no
        ``GpgKeyInfo`` field carries them. An already-present uid is left
        alone.
        """
        uid = f"{real_name} <{email}>"
        if any(key.get("uid") == uid for key in self.gpg_keys):
            return
        fingerprint = hashlib.sha256(uid.encode()).hexdigest().upper()[:40]
        entry: GpgKeyInfo = {
            "id": fingerprint[-16:],
            "validity": "u",
            "length": length,
            "fingerprint": fingerprint,
            "uid_hash": hashlib.sha256(uid.encode()).hexdigest().upper()[:40],
            "uid": uid,
            "subkeys": [],
        }
        self.gpg_keys.append({**entry})
        self.gpg_secret_keys.append({**entry})
        self.gpg_trust.append(
            {"fingerprint": fingerprint, "ownertrust": 6, "level": "ultimate"}
        )

    def set_gpg_trust(self, fingerprint: str, ownertrust: int) -> None:
        """Record a simulated ``gpg.trust`` ownertrust assignment.

        Upserts the ``GpgKeyTrust`` entry for ``fingerprint`` in
        ``gpg_trust`` so a repeat ``trust`` reads the level back and is a
        no-op. The numeric-to-level mapping mirrors gpg's ``_TRUST_LEVELS``
        (5 and 6 both mean ultimate; an unrecognized number keeps its raw
        value under ``unknown``).
        """
        level = {
            1: "unknown",
            2: "never",
            3: "marginal",
            4: "full",
            5: "ultimate",
            6: "ultimate",
        }.get(ownertrust, "unknown")
        for entry in self.gpg_trust:
            if entry["fingerprint"] == fingerprint:
                entry["ownertrust"] = ownertrust
                entry["level"] = level
                break
        else:
            self.gpg_trust.append(
                {
                    "fingerprint": fingerprint,
                    "ownertrust": ownertrust,
                    "level": level,
                }
            )

    def enable_module(self, module: str, stream: str) -> None:
        """Record a simulated ``dnf module enable``: set the enabled stream.

        A module is either enabled on one stream or disabled, never both, so
        enabling also clears any disabled marker -- keeping ``enabled_modules``
        and ``disabled_modules`` mutually consistent for the ``DnfEnabledModules``
        and ``DnfDisabledModules`` facts. A repeat enable of the same stream is
        then a no-op, and a switch re-points the stream.
        """
        self.enabled_modules[module] = stream
        if module in self.disabled_modules:
            self.disabled_modules.remove(module)

    def disable_module(self, module: str) -> None:
        """Record a simulated ``dnf module disable``: mark the module disabled.

        The mirror of ``enable_module``: clears any enabled stream and keeps
        ``disabled_modules`` sorted, matching what ``DnfDisabledModules`` reports
        (its seam projection yields sorted entries with stream "" -- a
        simulated disable names no stream), so a repeat disable
        is a no-op.
        """
        self.enabled_modules.pop(module, None)
        if module not in self.disabled_modules:
            self.disabled_modules.append(module)
        self.disabled_modules.sort()

    def install_dnf_group(self, group: str) -> None:
        """Record a simulated ``dnf group install``: the group becomes installed.

        The name moves from ``available_groups`` (where the group is listed as
        installable) into ``installed_groups`` -- the store ``DnfGroups`` reads,
        which ``dnf.group`` gates its idempotence on -- so the same request a
        second time is a no-op. Whatever ``group_packages`` lists for the group is
        installed alongside it (an unpinned version, the ``install_packages``
        form), which is how the group's compiler set reaches ``DnfPackages``; an
        already-installed name keeps its version, and a group with no modelled
        members changes only the listing the fact answers from.
        """
        self.available_groups.discard(group)
        self.installed_groups.add(group)
        for name in self.group_packages.get(group, ()):
            self.packages.setdefault(name, [""])
            self._reconcile_dnf_upgradable(name)

    def remove_dnf_group(self, group: str) -> None:
        """Record a simulated ``dnf group remove``: the group and its packages go.

        The mirror of ``install_dnf_group`` -- the name returns to
        ``available_groups`` (dnf can still install it after removal) and leaves
        ``installed_groups``, so a repeat removal is a no-op -- and the group's
        ``group_packages`` names are erased from ``packages`` through
        ``remove_packages``, because that is what the verb does: it takes the
        members no other installed group needs with it. ``mark_remove_dnf_group``
        is the record-only companion that keeps them, and the two must not share a
        mutator, or the ``remove_packages`` parameter goes back to being inert in
        simulation (issue #85).
        """
        self.installed_groups.discard(group)
        self.available_groups.add(group)
        self.remove_packages(tuple(self.group_packages.get(group, ())))

    def mark_remove_dnf_group(self, group: str) -> None:
        """Record a simulated ``dnf group mark remove``: only the record goes.

        dnf 4's record-only verb ("no packages will be removed by this command"):
        the name moves back to ``available_groups`` exactly as ``remove_dnf_group``
        puts it, but no ``group_packages`` name is touched, so ``DnfPackages``
        still reports every member the group installed and a later
        ``dnf.group(present=True)`` re-installs nothing. The group listing the fact
        reads still changes, so the operation's own idempotence converges.
        """
        self.installed_groups.discard(group)
        self.available_groups.add(group)

    def make_link(self, path: str, target: str, symbolic: bool = True) -> None:
        """Record a simulated ``ln [-s] target path``.

        A symlink fills both link stores: the bare ``links`` mapping the
        cheap ``FileLink`` readlink probe reads, and a ``link_stats`` row
        (root-owned, mode 777 -- ``ln -s``'s own defaults) carrying the
        ``link_target`` the stat-level ``Link`` fact ``files.link`` compares,
        so the next step's fresh cache reads the link back as requested.
        A hard link (``symbolic=False``) is not a symlink at all: it is one
        more name for ``target``'s inode, so the pair lands in
        ``same_files``, the path becomes a regular file answering with a
        copy of ``target``'s metadata row, and the typed link stores record
        the wrong-type existence (``False``) a real ``stat`` of a hard link
        reports -- never ``None``, which would mean "absent".
        """
        if symbolic:
            self.links[path] = target
            existing = self.link_stats.get(path)
            row = dict(existing) if isinstance(existing, dict) else {}
            row.setdefault("mode", 777)
            row.setdefault("user", "root")
            row.setdefault("group", "root")
            row["link_target"] = target
            self.link_stats[path] = row
            return
        self.links.pop(path, None)
        # stat reports "-" for a hard link: the Link/Directory facts answer
        # False ("exists, wrong type"), which is exactly what files.link's
        # hard-link idempotence branch keys on before re-reading File and
        # SameFile.
        self.link_stats[path] = False
        self.directory_stats[path] = False
        self.same_files.add((path, target))
        self.existing_files.add(path)
        source = self.file_stats.get(target)
        self.file_stats[path] = (
            dict(source)
            if isinstance(source, dict)
            else {"mode": 644, "user": "root", "group": "root"}
        )

    def remove_link(self, path: str) -> None:
        """Record a simulated ``rm -f`` of a link: both link stores go.

        ``links`` (the readlink probe) and ``link_stats`` (the stat-level
        ``Link`` fact) stop answering for the path. A hard link is a plain
        file name, so its side of the state goes too -- the ``same_files``
        pairs naming the path, its existence marker and its ``file_stats``
        row: the ``rm -f`` drops one name of the inode, never the inode.
        Any content bytes seeded at the link path go as well (the
        ``remote_files`` store ``FileContents`` reads), mirroring
        ``remove_tree``'s store order.
        """
        self.remote_files.pop(path, None)
        self.links.pop(path, None)
        self.link_stats.pop(path, None)
        self.same_files = {pair for pair in self.same_files if path not in pair}
        self.existing_files.discard(path)
        self.file_stats.pop(path, None)

    def create_file(self, src: str) -> None:
        """Record a simulated ``touch``: seed the existence marker and a
        ``file_stats`` row (root-owned, mode 644 -- an unprivileged
        ``touch`` creates exactly that), so the ``File`` fact ``files.file``
        consults and the cheaper ``FileExists`` probe both answer for the
        path. An existing row is kept: ``touch`` only moves timestamps.
        """
        self.existing_files.add(src)
        self.file_stats.setdefault(
            src, {"mode": 644, "user": "root", "group": "root"}
        )

    def remove_file(self, src: str) -> None:
        """Record a simulated ``rm -f``: the content bytes, the existence
        marker and any ``file_stats`` row go, so neither the ``File`` fact
        nor the ``FileExists`` probe answers for the path afterwards, and
        the ``FileContents``/``RemoteFileSha1`` read-backs stop answering
        its bytes -- the same store order ``remove_tree`` keeps.
        """
        self.remote_files.pop(src, None)
        self.existing_files.discard(src)
        self.file_stats.pop(src, None)

    def add_group(self, cmd: GroupAddCommand) -> None:
        """Record a simulated ``groupadd``: append the name to ``os_groups``.

        The ``Groups`` fact reads ``os_groups`` in file order, so a new group
        lands at the end and an already-present name is left alone (the real
        ``groupadd`` would exit non-zero; the operation's fact check never
        yields the command in that case). ``system`` carries no simulated
        state. The requested ``gid``, when there is one, is recorded in the
        parallel ``os_group_details`` store so ``GroupDetails`` reads back
        exactly what was asked for; a request with no ``gid`` records
        ``None`` -- an unknown id, since the simulation cannot predict what
        id the real ``groupadd`` would auto-choose -- which the reconciliation
        half of ``server.group`` treats as "nothing to compare, leave it
        alone", never as drift.
        """
        if cmd.group not in self.os_groups:
            self.os_groups.append(cmd.group)
        self.os_group_details[cmd.group] = {"gid": cmd.gid, "members": ()}

    def remove_group(self, name: str) -> None:
        """Record a simulated ``groupdel``: drop the name from both group
        stores, so a removed group stops showing up in ``Groups`` and
        ``GroupDetails`` alike.
        """
        if name in self.os_groups:
            self.os_groups.remove(name)
        self.os_group_details.pop(name, None)

    def modify_group(self, cmd: GroupModCommand) -> None:
        """Record a simulated ``groupmod -g``: rewrite the name's gid in
        ``os_group_details``.

        The name is already in ``os_groups`` (the operation only reaches this
        command for a group it found present), so a missing entry is created
        rather than skipped, keeping the two stores consistent by
        construction. Members are untouched -- ``groupmod -g`` renumbers the
        group, it does not re-write its membership -- so an existing entry
        keeps its own tuple and a fresh one starts empty.
        """
        entry = self.os_group_details.get(cmd.group)
        members = entry["members"] if entry else ()
        self.os_group_details[cmd.group] = {"gid": int(cmd.gid), "members": members}

    def add_user(self, cmd: UserAddCommand) -> None:
        """Record a simulated ``useradd``/``pw useradd``: add an ``os_users`` row.

        ``server.user``'s create mutation writes the row the ``Users`` fact
        reads back, seeding every field the operation compared (home, shell,
        group, groups, comment, password) so the next step's fresh fact cache
        sees the user already as requested. A missing detail stays ``None``
        (and ``groups`` ``[]``) exactly like an empty passwd field; ``uid``
        is the requested one or the next number after the seeded users, and
        the primary group defaults to the user's own name as useradd's
        user-Private-Group mode does. The ``-m`` skeleton content and the
        ``-r``/``-o``/``-M`` flags carry no simulated state. The home
        directory itself is not touched here: the operation's paired
        ``_HomeMkdirCommand``/``_HomeChownCommand`` write that seam.
        """
        info: dict[str, Any] = {
            "home": cmd.home if cmd.home else f"/home/{cmd.user}",
            "comment": cmd.comment,
            "shell": cmd.shell_path,
            "group": cmd.group or cmd.user,
            "groups": list(cmd.groups),
            "uid": cmd.uid if cmd.uid else 1000 + len(self.os_users),
            "gid": None,
            "lastlog": None,
            "login_time": None,
            "password": cmd.password,
        }
        self.os_users[cmd.user] = info

    def modify_user(self, cmd: UserModCommand) -> None:
        """Record a simulated ``usermod``/``pw usermod``: edit an ``os_users`` row.

        Only the fields the operation deemed different are written (the
        descriptor carries nothing else), so a repeat update reads back equal
        and is a no-op. ``groups``/``comment`` distinguish unset (``None``,
        left alone) from set-but-empty: an explicit empty tuple replaces the
        membership with ``[]`` (``usermod -G ''``) and an empty comment
        clears the field back to ``None`` (``usermod -c ''``, the empty
        passwd field the ``Users`` fact reads as ``None``). A non-empty
        ``groups`` write replaces the membership, or unions it in when
        ``append`` set (``usermod -a -G``); the FreeBSD password
        form (the ``echo '<hash>' | pw usermod -n <user> -H 0`` pipe) writes
        the hash through the same path. An absent user changes nothing -- the
        real command would exit non-zero and fail the apply step.
        """
        info = self.os_users.get(cmd.user)
        if info is None:
            return
        if cmd.home:
            info["home"] = cmd.home
        if cmd.shell_path:
            info["shell"] = cmd.shell_path
        if cmd.group:
            info["group"] = cmd.group
        if cmd.comment is not None:
            info["comment"] = cmd.comment or None
        if cmd.password:
            info["password"] = cmd.password
        if cmd.groups is not None:
            if cmd.append and cmd.groups:
                current = list(info.get("groups") or [])
                info["groups"] = current + [g for g in cmd.groups if g not in current]
            else:
                info["groups"] = list(cmd.groups)

    def remove_user(self, name: str, remove_home: bool = False) -> None:
        """Record a simulated ``userdel``/``pw userdel``: drop the ``os_users`` row.

        Plain ``userdel`` removes no files, so the home directory is left in
        place unless ``remove_home`` (``userdel -r``) is set. When it is, the
        home path -- resolved from the row's recorded ``home`` exactly as the
        operation resolves it, defaulting to ``/home/<name>`` -- is purged
        along with everything under it (the mail spool
        ``/var/spool/mail/<name>`` included), so ``File``/``FileContents`` and
        the typed facts stop answering for those paths -- the #18
        removal-purge rule. ``force`` (``userdel -f``) carries no simulated
        state: the model tracks no login sessions or unfindable owned files
        the way the real command does, so the account drops either way. An
        absent user is tolerated.
        """
        info = self.os_users.get(name)
        self.os_users.pop(name, None)
        if remove_home and info is not None:
            home = info.get("home") or f"/home/{name}"
            self.remove_tree(home)
            self._purge_subtree(home)
            self.remove_tree(f"/var/spool/mail/{name}")

    def add_user_to_group(self, name: str, group_name: str) -> None:
        """Record a simulated BusyBox ``adduser <user> <group>`` membership.

        The two-argument form adds the user to the group's member list
        (issue #77), so both stores the facts read stay consistent: the
        ``os_users`` row gains the group in its ``groups`` list (the
        ``Users`` fact's secondary-membership key) and the
        ``os_group_details`` entry gains the user in its ``members``
        tuple (``GroupDetails``); a group missing from ``os_groups``
        (``Groups``) is appended there too. An absent user changes
        nothing -- the real applet would exit non-zero and fail the
        apply step.
        """
        info = self.os_users.get(name)
        if info is not None:
            current = list(info.get("groups") or [])
            if group_name not in current:
                current.append(group_name)
            info["groups"] = current
        entry = self.os_group_details.setdefault(
            group_name, {"gid": None, "members": ()}
        )
        members = tuple(entry.get("members") or ())
        if name not in members:
            entry["members"] = members + (name,)
        if group_name not in self.os_groups:
            self.os_groups.append(group_name)

    def remove_user_from_group(self, name: str, group_name: str) -> None:
        """Record a simulated BusyBox ``delgroup <user> <group>`` membership: drop
        the user from the row's ``groups`` list and the group's
        ``os_group_details`` members, leaving the group itself in place
        (the two-argument ``delgroup`` removes only the membership).
        """
        info = self.os_users.get(name)
        if info is not None:
            info["groups"] = [
                g for g in (info.get("groups") or []) if g != group_name
            ]
        entry = self.os_group_details.get(group_name)
        if entry is not None:
            entry["members"] = tuple(
                m for m in (entry.get("members") or ()) if m != name
            )

    def set_user_password(self, name: str, hashed: str) -> None:
        """Record a simulated BusyBox ``chpasswd -e``: write the encrypted hash
        onto the ``os_users`` row's ``password`` field -- the same key the
        ``Users`` fact answers and the shadow ``useradd -p``/``usermod -p``
        mutators already write (issue #77).
        """
        info = self.os_users.get(name)
        if info is not None:
            info["password"] = hashed

    def _purge_subtree(self, root: str) -> None:
        """Drop every store entry strictly beneath ``root`` (a ``rm -rf`` of it).

        ``remove_tree`` clears only the exact path, but the stores are flat
        and a real ``userdel -r`` unlinks the whole home recursively, so the
        descendants (``<home>/.ssh/authorized_keys`` and friends) are cleared
        here too. Keys under the root share the ``root + "/"`` prefix because
        every store is keyed by literal path.
        """
        prefix = root.rstrip("/") + "/"
        for key in [k for k in self.remote_files if k.startswith(prefix)]:
            del self.remote_files[key]
        for key in [k for k in self.existing_files if k.startswith(prefix)]:
            self.existing_files.discard(key)
        for store in (
            self.file_stats,
            self.directory_stats,
            self.link_stats,
            self.links,
        ):
            for key in [k for k in store if k.startswith(prefix)]:
                del store[key]
        self.same_files = {
            pair for pair in self.same_files if not any(
                name.startswith(prefix) for name in pair
            )
        }

    def install_authorized_keys_file(
        self,
        spool: str,
        dest: str,
        user: str | None = None,
        group: str | None = None,
    ) -> None:
        """Record a simulated ``user_authorized_keys`` install of the spooled text.

        ``server.user_authorized_keys`` first uploads the transformed
        key-file content to a ``/tmp`` spool path (the paired
        ``AuthorizedKeysUploadCommand`` runs through ``put_file``, storing
        the bytes in ``remote_files``), then installs it over the key file
        and removes the spool. This mirrors the install-and-remove: the
        spool bytes are popped out of ``remote_files`` and stored at
        ``dest`` -- the same store ``AuthorizedKeysFile`` reads back -- so a
        repeat request with identical arguments is a no-op, since the fresh
        per-step fact cache sees these bytes and the content matches.
        The install chain re-applies the owner *after* the ``cp`` -- a
        BusyBox ``cp`` replaces the destination inode instead of truncating
        it, so the ``_HomeChownCommand`` the operation's state block
        rendered earlier would not survive the write -- so an existing
        ``file_stats`` row takes the descriptor's ``user``/``group`` when it
        carries them (the shape ``server.user_authorized_keys`` always
        yields) and keeps its user/group when it does not (a descriptor-only
        construction), mirroring ``install_file``. The mode always resets to
        600 (the real command's ``chmod 600``) and the size refreshes; a
        descriptor-only test with no prior row (the paired
        ``_KeysTouchCommand`` never ran) gets a minimal mode-600 one owned by
        the given ``user``/``group`` or root, and the path joins
        ``existing_files``. The parsed
        ``authorized_keys`` seam is recomputed from the installed text
        through ``AuthorizedKeys.parse`` under the caller-supplied ``path``
        key, so ``AuthorizedKeys(user, path=...)`` -- the shape this
        operation always reads -- sees exactly the written keys: content-
        based, so a repeat install never duplicates an entry and a
        ``delete_keys`` rewrite drops the unrequested ones. An absent spool
        path installs nothing.
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        stats = self.file_stats.get(dest)
        if isinstance(stats, dict):
            if user:
                stats["user"] = user
            if group:
                stats["group"] = group
            stats["mode"] = 600
            stats["size"] = len(data)
        else:
            self.file_stats[dest] = {
                "user": user or "root",
                "group": group or "root",
                "mode": 600,
                "size": len(data),
            }
        self.authorized_keys[dest] = AuthorizedKeys.parse(
            data.decode("utf-8").splitlines()
        )

    def generate_ssh_keypair(
        self,
        user: str,
        private_path: str,
        public_path: str,
        key_type: str,
    ) -> None:
        """Record a simulated ``ssh-keygen`` pair generation run as ``user``.

        ``server.ssh_keypair`` yields one ``SshKeyPairGenerateCommand`` (it
        refuses a passphrase, so there is no spool transfer to model). The
        simulation models what the elevated chain does: a deterministic fake
        fingerprint derived from the public path's sha1 (padded to the real
        ``SHA256:`` base64 length) joins ``ssh_key_pairs`` under the public
        path -- the shape the operation always re-reads, so a repeat run
        sees the pair and no-ops -- and both halves land in the
        content/metadata seams: a fixed PEM placeholder for the private file
        at mode 600 and a synthetic key row for the public file at mode 644,
        both owned by the target user because ``ssh-keygen`` ran as them (the
        operation needs no chown follow-up, and a re-generation over an
        existing pair simply rewrites the rows).
        """
        digest = hashlib.sha1(public_path.encode()).hexdigest()[:43]
        self.ssh_key_pairs[public_path] = f"SHA256:{digest}"
        public_data = (
            f"{key_type} AAAADEMO{digest[:32]} {user}@simulated "
            f"({key_type.upper()})\n"
        ).encode()
        self.remote_files[public_path] = public_data
        self.existing_files.add(public_path)
        self.file_stats[public_path] = {
            "user": user,
            "group": user,
            "mode": 644,
            "size": len(public_data),
        }
        private_data = b"-----BEGIN OPENSSH PRIVATE KEY-----\n"
        self.remote_files[private_path] = private_data
        self.existing_files.add(private_path)
        self.file_stats[private_path] = {
            "user": user,
            "group": user,
            "mode": 600,
            "size": len(private_data),
        }

    def install_etc_hosts_file(self, spool: str, dest: str) -> None:
        """Record a simulated ``etc_hosts`` install of the spooled hosts text.

        ``server.etc_hosts`` first uploads the transformed hosts-file
        content to a ``/tmp`` spool path (the paired
        ``EtcHostsUploadCommand`` runs through ``put_file``, storing the
        bytes in ``remote_files``), then installs it over the hosts file and
        removes the spool. This mirrors the install-and-remove: the spool
        bytes are popped out of ``remote_files`` and stored at ``dest`` --
        the same store ``AuthorizedKeysFile`` reads back and ``EtcHosts``
        parses directly, so no separate parsed seam exists to refresh and a
        repeat request with identical arguments is a no-op, since the fresh
        per-step fact cache sees these bytes and the entry matches.
        ``cp`` over an existing root-owned file and a BusyBox ``cp`` that
        replaces the destination inode both leave the file root-owned here --
        the whole chain runs elevated -- so an existing
        ``file_stats`` row keeps its user/group while the mode resets to
        644 (the real command's ``chmod 0644``) and the size refreshes; a
        descriptor-only test with no prior row gets a minimal root-owned
        mode-644 one, and the path joins ``existing_files``. An empty
        payload is legitimate (a removal that empties the hosts file) and
        installs as empty bytes. An absent spool path installs nothing.
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        stats = self.file_stats.get(dest)
        if isinstance(stats, dict):
            stats["mode"] = 644
            stats["size"] = len(data)
        else:
            self.file_stats[dest] = {
                "user": "root",
                "group": "root",
                "mode": 644,
                "size": len(data),
            }

    def install_fstab_file(self, spool: str, dest: str) -> None:
        """Record a simulated ``fstab`` install of the spooled fstab text.

        ``server.fstab`` first uploads the transformed fstab-file content
        to a ``/tmp`` spool path (the paired ``FstabUploadCommand`` runs
        through ``put_file``, storing the bytes in ``remote_files``), then
        installs it over the fstab file and removes the spool. This mirrors
        the install-and-remove: the spool bytes are popped out of
        ``remote_files`` and stored at ``dest`` -- the same store
        ``AuthorizedKeysFile`` reads back and ``Fstab`` parses directly, so
        no separate parsed seam exists to refresh and a repeat request with
        identical arguments is a no-op, since the fresh per-step fact cache
        sees these bytes and the entry matches. A BusyBox ``cp`` replaces
        the destination inode and GNU ``cp`` truncates it in place, but the
        chain runs elevated over a root-owned file either way, so an existing
        ``file_stats`` row keeps
        its user/group while the mode resets to 644 (the real command's
        ``chmod 0644``) and the size refreshes; a descriptor-only test with
        no prior row gets a minimal root-owned mode-644 one, and the path
        joins ``existing_files``. An empty payload is legitimate (a removal
        that empties the fstab file) and installs as empty bytes. An absent
        spool path installs nothing.
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        stats = self.file_stats.get(dest)
        if isinstance(stats, dict):
            stats["mode"] = 644
            stats["size"] = len(data)
        else:
            self.file_stats[dest] = {
                "user": "root",
                "group": "root",
                "mode": 644,
                "size": len(data),
            }

    def install_locale_gen_file(self, spool: str, dest: str) -> None:
        """Record a simulated ``locale`` install of the spooled locale.gen text.

        ``server.locale`` first uploads the transformed locale.gen content
        to a ``/tmp`` spool path (the paired ``LocaleUploadCommand`` runs
        through ``put_file``, storing the bytes in ``remote_files``), then
        installs it over the file and removes the spool. This mirrors the
        install-and-remove: the spool bytes are popped out of
        ``remote_files`` and stored at ``dest`` -- the same store
        ``AuthorizedKeysFile`` reads back -- so a repeat request with
        identical arguments is a no-op, since the fresh per-step fact cache
        sees these bytes and the definition line matches. A BusyBox ``cp``
        replaces the destination inode and GNU ``cp`` truncates it in place,
        but the chain runs elevated over a root-owned file either way, so an
        existing ``file_stats``
        row keeps its user/group while the mode resets to 644 (the real
        command's ``chmod 0644``) and the size refreshes; a descriptor-only
        test with no prior row gets a minimal root-owned mode-644 one, and
        the path joins ``existing_files``. An absent spool path installs
        nothing.
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        stats = self.file_stats.get(dest)
        if isinstance(stats, dict):
            stats["mode"] = 644
            stats["size"] = len(data)
        else:
            self.file_stats[dest] = {
                "user": "root",
                "group": "root",
                "mode": 644,
                "size": len(data),
            }

    def generate_locales(self, locale: str, present: bool) -> None:
        """Record a simulated ``locale-gen``: flip the name in ``locales``.

        The real ``locale-gen`` regenerates every uncommented definition in
        ``/etc/locale.gen``; the seam models only the request's delta --
        enabling appends the name to the ``Locales`` listing if absent,
        disabling drops it -- so the next step's fresh fact cache sees the
        locale in the requested state and a repeat request is a no-op.
        """
        if present:
            if locale not in self.locales:
                self.locales.append(locale)
        elif locale in self.locales:
            self.locales.remove(locale)

    def install_security_limits_file(self, spool: str, dest: str) -> None:
        """Record a simulated ``security_limit`` install of the spooled limits text.

        ``server.security_limit`` first uploads the transformed limits.conf
        content to a ``/tmp`` spool path (the paired
        ``SecurityLimitUploadCommand`` runs through ``put_file``, storing the
        bytes in ``remote_files``), then installs it over the file and
        removes the spool. This mirrors the install-and-remove: the spool
        bytes are popped out of ``remote_files`` and stored at ``dest`` --
        the same store ``AuthorizedKeysFile`` reads back -- so a repeat
        request with identical arguments is a no-op, since the fresh
        per-step fact cache sees these bytes and the limit line matches.
        ``cp`` over an existing root-owned file and a BusyBox ``cp`` that
        replaces the destination inode both leave the file root-owned here --
        the whole chain runs elevated -- so an existing
        ``file_stats`` row keeps its user/group while the mode resets to 644
        (the real command's ``chmod 0644``) and the size refreshes; a
        descriptor-only test with no prior row gets a minimal root-owned
        mode-644 one, and the path joins ``existing_files``. An absent spool
        path installs nothing.
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        stats = self.file_stats.get(dest)
        if isinstance(stats, dict):
            stats["mode"] = 644
            stats["size"] = len(data)
        else:
            self.file_stats[dest] = {
                "user": "root",
                "group": "root",
                "mode": 644,
                "size": len(data),
            }

    def set_hostname(self, name: str) -> None:
        """Record a simulated ``hostnamectl set-hostname``/``hostname``.

        Both command forms set the same running hostname, so the seam just
        replaces ``os_hostname`` -- the one field the ``Hostname`` fact
        reads -- and the next step's fresh fact cache sees the new name.
        """
        self.os_hostname = name

    def set_timezone(self, timezone: str) -> None:
        """Record a simulated ``timedatectl set-timezone``.

        The seam replaces ``os_timezone`` -- the one field the ``Timezone``
        fact reads -- so the next step's fresh fact cache sees the new zone
        and a repeat timezone set is a no-op.
        """
        self.os_timezone = timezone

    def kill_process(self, pid: int) -> None:
        """Record a simulated ``kill``: drop the PID from ``processes``.

        The ``Processes`` fact reads ``processes``, so the next step's fresh
        fact cache no longer lists the killed PID. The simulation treats
        every signal as terminal (it models no stopped/continued states),
        and an absent PID is left alone -- the real ``kill`` would exit
        non-zero and fail the apply step.
        """
        self.processes.pop(pid, None)

    def load_modules(self, modules: tuple[str, ...]) -> None:
        """Record a simulated ``modprobe -a``: add names to ``kernel_modules``.

        The ``KernelModules`` fact keys on the module name, so a newly loaded
        module gets a minimal Linux-shaped info dict; an already-loaded name
        is left alone (the real ``modprobe -a`` succeeds silently on it).
        ``force`` carries no simulated state: the fact reports no version or
        force-related field.
        """
        for name in modules:
            self.kernel_modules.setdefault(
                name, {"size": "16384", "instances": 1, "state": "Live"}
            )

    def unload_modules(self, modules: tuple[str, ...]) -> None:
        """Record a simulated ``modprobe -r -a``: drop names from ``kernel_modules``.

        The simulation models no reference counts, so an in-use module is
        unloaded too -- the real ``modprobe -r`` would exit non-zero and fail
        the apply step. An absent name is left alone.
        """
        for name in modules:
            self.kernel_modules.pop(name, None)

    def mount_filesystem(
        self, path: str, device: str | None, fs_type: str | None, options: tuple[str, ...]
    ) -> None:
        """Record a simulated ``mount``: add the mount point to ``mounts``.

        The ``Mounts`` fact keys on the mount point, so the entry holds the
        device/type as given (None when the request omitted them -- the
        simulation has no fstab to resolve them from) and the requested
        options. A repeat mount is then a no-op for the operation's
        membership check, and an unmount or remount by device fallback finds
        the entry.
        """
        self.mounts[path] = {"device": device, "type": fs_type, "options": list(options)}

    def unmount_filesystem(self, path: str) -> None:
        """Record a simulated ``umount``: drop the mount point from ``mounts``.

        An absent mount point is left alone -- the real ``umount`` would exit
        non-zero and fail the apply step.
        """
        self.mounts.pop(path, None)

    def remount_filesystem(self, path: str, options: tuple[str, ...]) -> None:
        """Record a simulated options remount: merge options into the entry.

        The existing options are kept and the requested ones appended in
        order, so the operation's subset check sees a repeat remount as a
        no-op. The BSD form's device/type already sit in the entry and are
        left alone. An absent mount point gains a minimal entry (the real
        ``mount -o remount`` would fail; the seam stays safe regardless).
        """
        info = self.mounts.setdefault(path, {"device": None, "type": None, "options": []})
        existing = list(info.get("options", []))
        info["options"] = existing + [opt for opt in options if opt not in existing]

    def install_repo_file(self, spool: str, dest: str, mode: int = 644) -> None:
        """Record a simulated ``dnf.repo`` install of the spooled ``.repo`` text.

        ``dnf.repo`` first uploads the generated content to a ``/tmp`` spool
        path (the paired ``DnfRepoUploadCommand`` runs through ``put_file``,
        storing the bytes in ``remote_files``), then installs it as the
        ``dest`` repo file and removes the spool. This mirrors the
        install-and-remove: the spool bytes are popped out of ``remote_files``
        and stored at ``dest`` -- the same store ``DnfRepoFile`` reads back
        (and ``RemoteFileSha1`` hashes) -- so a repeat ``dnf.repo`` with
        identical arguments is a no-op, since the fresh per-step fact cache
        sees these bytes and the content matches. The path is added to
        ``existing_files`` plus a minimal ``file_stats`` row (root-owned,
        ``mode`` -- the real command's ``chmod``, 644 by default or 600 when
        the content carries a ``proxy_password``). An absent spool path
        installs nothing.
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        self.file_stats[dest] = {
            "user": "root",
            "group": "root",
            "mode": mode,
            "size": len(data),
        }

    def remove_repo_file(self, path: str) -> None:
        """Record a simulated ``dnf.repo`` removal (``present=False``).

        The content bytes (``remote_files``), the existence marker
        (``existing_files``) and any ``file_stats`` row all go, so the file
        facts stay consistent. An absent path is tolerated -- ``rm -f``
        exits 0 on a missing file.
        """
        self.remote_files.pop(path, None)
        self.existing_files.discard(path)
        self.file_stats.pop(path, None)

    def install_systemd_conf_file(self, spool: str, dest: str) -> None:
        """Record a simulated systemd file install of the spooled config text.

        The ``dropin``/``tmpfiles``/``sysusers`` write direction: the paired
        ``SystemdFileUploadCommand`` spools the content into ``remote_files``
        (through ``put_file``), then this install pops the spool and stores the
        bytes at ``dest`` -- the same store ``_SystemdConfFile`` reads back --
        so a repeat with identical content is a no-op. Mirrors
        ``install_repo_file``: the path is added to ``existing_files`` plus a
        minimal root-owned mode-644 ``file_stats`` row (the real command's
        ``chmod 0644``). An absent spool path installs nothing.
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        self.file_stats[dest] = {
            "user": "root",
            "group": "root",
            "mode": 644,
            "size": len(data),
        }
        self.mark_systemd_unit_reload_pending(dest)

    def remove_systemd_conf_file(self, path: str) -> None:
        """Record a simulated systemd config removal (``present=False``).

        The content bytes (``remote_files``), the existence marker
        (``existing_files``) and any ``file_stats`` row all go, so the file
        facts stay consistent. An absent path is tolerated -- ``rm -f`` exits
        0 on a missing file. Mirrors ``remove_repo_file``.
        """
        self.remote_files.pop(path, None)
        self.existing_files.discard(path)
        self.file_stats.pop(path, None)

    def install_quadlet_conf_file(self, spool: str, dest: str) -> None:
        """Record a simulated quadlet unit file install of the spooled text.

        The ``quadlet.unit`` write direction: the paired
        ``QuadletFileUploadCommand`` spools the rendered INI into
        ``remote_files`` (through ``put_file``); this install pops the spool
        and stores the bytes at ``dest`` -- the same store the private
        ``_QuadletConfFile`` fact reads back -- so a repeat with identical
        sections is a no-op. Mirrors ``install_systemd_conf_file`` (root-owned
        mode-644 ``file_stats`` row) and keeps the ``QuadletUnits`` source
        listing (``quadlet_units``) in sync so ``prune`` observes the file.
        An absent spool installs nothing.
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        self.file_stats[dest] = {
            "user": "root",
            "group": "root",
            "mode": 644,
            "size": len(data),
        }
        name = PurePosixPath(dest).name
        if name.endswith(QUADLET_SUFFIXES):
            self.quadlet_units[name] = {"type": name.rpartition(".")[2], "mtime": 0.0}

    def remove_quadlet_conf_file(self, path: str) -> None:
        """Record a simulated quadlet source removal, unlisting the unit.

        The content bytes, the existence marker, any ``file_stats`` row and the
        ``QuadletUnits`` listing entry all go, so both ``quadlet.unit``
        (``present=False``) and ``quadlet.prune`` converge on a repeat. An
        absent path is tolerated -- ``rm -f`` exits 0 on a missing file.
        """
        self.remote_files.pop(path, None)
        self.existing_files.discard(path)
        self.file_stats.pop(path, None)
        self.quadlet_units.pop(PurePosixPath(path).name, None)

    def make_quadlet_directory(
        self, path: str, mode: str | int | None, owner: str | None, group: str | None
    ) -> None:
        """Record a simulated ``quadlet.directory`` mkdir -p/chmod/chown.

        Rides the shared ``directory_stats`` seam the private
        ``_QuadletDirectory`` fact reads: a missing path is created root-owned
        at the default ``755`` mode, then only the mode/owner steps the
        descriptor carries (the operation omits whatever already matched) are
        applied -- so a repeat ``quadlet.directory`` reads back a match and is
        a no-op. The mode is normalised to the canonical octal-digit int the
        seam uses.
        """
        row = self.directory_stats.get(path)
        if not isinstance(row, dict):
            row = {"mode": 755, "user": "root", "group": "root"}
            self.directory_stats[path] = row
        if mode is not None:
            resolved = _ensure_mode_int(mode)
            row["mode"] = resolved if isinstance(resolved, int) else mode
        if owner:
            row["user"] = owner
        if group:
            row["group"] = group

    def remove_quadlet_tree(self, path: str) -> None:
        """Record a simulated ``quadlet.directory(present=False)`` rm -rf."""
        self.directory_stats.pop(path, None)

    def regenerate_quadlet_units(self) -> None:
        """Model ``daemon-reload`` running the Quadlet generator.

        Every source file listed in ``quadlet_units`` becomes a loaded
        generated systemd unit (the ``{load, active, enabled}`` record
        ``QuadletGeneratedUnits`` reads through its own name mapping); an
        already-modelled unit keeps its live state and only gains
        ``load=loaded``, so a reload never reports a spurious change.
        """
        for name in list(self.quadlet_units):
            generated = _generated_service_name(name)
            record = self.quadlet_generated_units.setdefault(
                generated, {"load": "", "active": "", "enabled": ""}
            )
            record["load"] = "loaded"

    def set_quadlet_unit_state(
        self, unit: str, *, active: str | None = None, enabled: str | None = None
    ) -> None:
        """Apply one ``quadlet.service`` systemctl verb to the generated record.

        Creates the record (loaded, currently inactive) when the manager has
        not modelled the unit yet, then sets only the property the verb
        touches, so a repeat start/enable reads back a match and no-ops.
        """
        record = self.quadlet_generated_units.setdefault(
            unit, {"load": "loaded", "active": "inactive", "enabled": ""}
        )
        if active is not None:
            record["active"] = active
        if enabled is not None:
            record["enabled"] = enabled

    def authenticate_tailscale(self, spool: str, *, elevated: bool = False) -> None:
        """Model authentication from a private key spool, then remove the spool."""
        self.remote_files.pop(spool, None)
        prefix = "elevated_" if elevated else ""
        status = getattr(self, f"{prefix}tailscale_status")
        status.update(
            backend_state="Running",
            online=True,
            self_dns_name=status.get("self_dns_name") or "node.example.ts.net",
            tailscale_ips=status.get("tailscale_ips") or ["100.64.0.1", "fd7a:115c:a1e0::1"],
            current_tailnet=status.get("current_tailnet") or "example.ts.net",
        )
        getattr(self, f"{prefix}tailscale_ips")[:] = status["tailscale_ips"]
        getattr(self, f"{prefix}tailscale_prefs")["want_running"] = True

    def set_fail2ban_ban(
        self, jail: str, ip: str, action: str, *, elevated: bool = False
    ) -> None:
        """Apply a simulated ban/unban to both canonical fail2ban stores."""
        prefix = "elevated_" if elevated else ""
        banned = getattr(self, f"{prefix}fail2ban_banned_ips")
        statuses = getattr(self, f"{prefix}fail2ban_jail_status")
        ips = banned.setdefault(jail, [])
        status = statuses.setdefault(
            jail,
            {
                "currently_failed": 0,
                "total_failed": 0,
                "currently_banned": 0,
                "total_banned": 0,
                "banned_ips": [],
            },
        )
        if action == "banip":
            if ip not in ips:
                ips.append(ip)
                status["total_banned"] += 1
        elif action == "unbanip":
            if ip in ips:
                ips.remove(ip)
        else:
            raise TypeError(f"unsupported fail2ban action: {action}")
        status["banned_ips"] = list(ips)
        status["currently_banned"] = len(ips)

    def set_tailscale_connection(
        self, action: str, *, elevated: bool = False
    ) -> None:
        """Model ``tailscale up``/``down`` updating backend state and online."""
        prefix = "elevated_" if elevated else ""
        running = action == "up"
        getattr(self, f"{prefix}tailscale_status").update(
            backend_state="Running" if running else "Stopped",
            online=running,
        )
        getattr(self, f"{prefix}tailscale_prefs")["want_running"] = running

    def set_tailscale_prefs(self, flags: tuple[str, ...], *, elevated: bool = False) -> None:
        """Apply ``tailscale set`` flags to the canonical preference store."""
        prefs = getattr(self, f"{'elevated_' if elevated else ''}tailscale_prefs")
        default_routes = {"0.0.0.0/0", "::/0"}
        fields = {
            "--advertise-routes": "advertise_routes",
            "--advertise-exit-node": "advertise_exit_node",
            "--accept-routes": "accept_routes",
            "--accept-dns": "accept_dns",
            "--shields-up": "shields_up",
            "--ssh": "ssh_enabled",
        }
        for flag in flags:
            key, value = flag.split("=", 1)
            field = fields[key]
            if field == "advertise_routes":
                prefs[field] = sorted(set(value.split(","))) if value else []
            else:
                prefs[field] = value == "true"
        # tailscale rewrites the stored routes only when the exit-node flag
        # itself changes: enabling adds both default routes, disabling removes
        # them, and an untouched flag leaves explicit default routes alone.
        toggled = any(flag.split("=", 1)[0] == "--advertise-exit-node" for flag in flags)
        if toggled and prefs["advertise_exit_node"]:
            prefs["advertise_routes"] = sorted(
                set(prefs["advertise_routes"]) | default_routes
            )
        elif toggled:
            prefs["advertise_routes"] = [
                route
                for route in prefs["advertise_routes"]
                if route not in default_routes
            ]

    def set_sysctl(self, key: str, value: str) -> None:
        """Record a simulated ``sysctl -w``: store the parsed live value.

        The runtime half of ``sysctl.setting`` (and every row of a
        ``reload_sysctl_file`` pass). The ``key = value`` row goes through
        ``Sysctl.parse`` so the store holds exactly the shape the fact
        returns -- an int for digits, a list for multi-word values -- and a
        repeat apply compares equal.
        """
        self.sysctls.update(Sysctl.parse([f"{key} = {value}"]))

    def install_sysctl_conf_file(self, spool: str, dest: str) -> None:
        """Record a simulated sysctl file install of the spooled config text.

        The ``sysctl.setting``/``sysctl.conf`` write direction: the paired
        ``SysctlFileUploadCommand`` spools the content into ``remote_files``
        (through ``put_file``), then this install pops the spool and stores
        the bytes at ``dest`` -- the same store ``SysctlFile``/``SysctlFiles``
        read back -- so a repeat with identical content is a no-op. Mirrors
        ``install_systemd_conf_file``: the path is added to ``existing_files``
        plus a minimal root-owned mode-644 ``file_stats`` row (the real
        command's ``chmod 0644``). An absent spool path installs nothing.
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        self.file_stats[dest] = {
            "user": "root",
            "group": "root",
            "mode": 644,
            "size": len(data),
        }

    def remove_sysctl_conf_file(self, path: str) -> None:
        """Record a simulated sysctl config removal (``conf(present=False)``).

        The content bytes (``remote_files``), the existence marker
        (``existing_files``) and any ``file_stats`` row all go, so the file
        facts stay consistent. An absent path is tolerated -- ``rm -f`` exits
        0 on a missing file. Mirrors ``remove_systemd_conf_file``.
        """
        self.remote_files.pop(path, None)
        self.existing_files.discard(path)
        self.file_stats.pop(path, None)

    def reload_sysctl_file(self, path: str) -> None:
        """Record a simulated ``sysctl -p <path>``: apply the file's settings.

        Each assignment in the installed config parses with ``_parse_conf``
        (comments/blanks skipped) and applies through ``set_sysctl``, so the
        ``Sysctl`` fact reflects the file after a reload -- exactly the
        runtime effect of the real command. An absent path applies nothing.
        """
        data = self.remote_files.get(path)
        if data is None:
            return
        for key, value in _parse_conf(data.decode("utf-8")).items():
            self.set_sysctl(key, value)

    def install_sysctl_d_file(self, spool: str, dest: str, mode: str) -> None:
        """Install a sysctl_d spool with its requested mode into shared stores."""
        self.install_file(spool, dest, int(mode, 8))

    def reload_sysctl_d(self, path: str | None) -> None:
        """Apply one drop-in, or all standard sysctl configuration in order."""
        if path is not None:
            paths = [path]
        else:
            paths = []
            seen: set[str] = set()
            directories = (
                "/etc/sysctl.d",
                "/run/sysctl.d",
                "/usr/local/lib/sysctl.d",
                "/usr/lib/sysctl.d",
                "/lib/sysctl.d",
            )
            for directory in directories:
                prefix = directory + "/"
                candidates = sorted(
                    name
                    for name in self.remote_files
                    if name.startswith(prefix)
                    and "/" not in name[len(prefix) :]
                    and name.endswith(".conf")
                )
                for name in candidates:
                    basename = name[len(prefix) :]
                    if basename not in seen:
                        seen.add(basename)
                        paths.append(name)
            # procps applies the legacy file last; same-basename masking above
            # prevents lower-priority directories from overriding a drop-in.
            paths.append("/etc/sysctl.conf")
        for name in paths:
            data = self.remote_files.get(name)
            if data is not None:
                for key, value in _parse_sysctl_d_conf(data.decode("utf-8")).items():
                    self.set_sysctl(key, value)

    def set_journald_persistent_directory(self, enabled: bool) -> None:
        """Create/repair or remove the persistent journal directory."""
        if enabled:
            self.make_directory("/var/log/journal")
            self.directory_stats["/var/log/journal"].update(
                mode=2755, user="root", group="systemd-journal"
            )
        else:
            self.remove_tree("/var/log/journal")

    def install_networkd_unit(self, spool: str, dest: str) -> None:
        """Record a simulated systemd-networkd unit install of the spooled text.

        The ``systemd_networkd.network_unit`` write direction: the paired
        ``NetworkdFileUploadCommand`` spools the unit text into
        ``remote_files`` (through ``put_file``), then this install pops the
        spool and stores the bytes at ``dest`` -- the same store
        ``NetworkdUnitFile``/``NetworkdUnits`` read back -- so a repeat with
        identical content is a no-op. Mirrors ``install_sysctl_conf_file``: the
        path is added to ``existing_files`` plus a minimal root-owned mode-644
        ``file_stats`` row (the real command's ``chmod 0644``, which
        ``NetworkdUnits`` renders as the ``stat -c %a`` spelling ``"644"``). An
        absent spool path installs nothing.
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        self.file_stats[dest] = {
            "user": "root",
            "group": "root",
            "mode": 644,
            "size": len(data),
        }

    def remove_networkd_unit(self, path: str) -> None:
        """Record a simulated networkd unit removal (``network_unit(present=False)``).

        The content bytes (``remote_files``), the existence marker
        (``existing_files``) and any ``file_stats`` row all go, so the unit
        facts stay consistent. An absent path is tolerated -- ``rm -f`` exits 0
        on a missing file. Mirrors ``remove_sysctl_conf_file``.
        """
        self.remote_files.pop(path, None)
        self.existing_files.discard(path)
        self.file_stats.pop(path, None)

    def apply_networkctl_action(
        self, action: str, interfaces: tuple[str, ...]
    ) -> None:
        """Record a simulated ``networkctl`` action on the named links.

        ``up``/``down`` toggle the kernel ``IFF_UP`` flag the real command
        sets, which is the state ``link_state`` compares, so a repeat apply
        converges. The other three actions change no state the facts report --
        re-reading unit files the ``remote_files`` store already holds, or
        renewing a lease the simulation does not model -- so they are
        no-ops. An interface missing from the table gains no entry: the real
        command fails on an unknown name, and ``link_state`` already refuses to
        build a command for one.
        """
        if action not in ("up", "down"):
            return
        for name in interfaces:
            info = self.networkd_links.get(name)
            if info is not None:
                info["up"] = action == "up"

    def install_cron_file(self, spool: str, dest: str) -> None:
        """Install a spooled system-cron file into the shared filesystem seams."""
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        self.file_stats[dest] = {
            "user": "root",
            "group": "root",
            "mode": 644,
            "size": len(data),
        }

    def remove_cron_file(self, path: str) -> None:
        """Remove a system-cron file from the shared filesystem seams."""
        self.remote_files.pop(path, None)
        self.existing_files.discard(path)
        self.file_stats.pop(path, None)

    def install_crontab(self, spool: str, *, elevated: bool = False) -> None:
        """Record a simulated ``crontab <spool>``: replace the whole table.

        The ``crontab.crontab`` write direction: the paired
        ``CrontabUploadCommand`` spools the edited text into ``remote_files``
        (through ``put_file``), then this install pops the spool and stores its
        text in the table the request's identity owns -- ``elevated_crontab_text``
        for a ``sudo``/``su``/``doas`` request, ``crontab_text`` otherwise, the
        two stores ``Crontab`` reads back by the same rule (issue #86) -- so a
        repeat with the entry already in state is a no-op. ``crontab`` installs
        into the user's table, not a file path, so nothing lands in
        ``existing_files``/``file_stats``. An absent spool installs nothing.
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        text = data.decode("utf-8")
        if elevated:
            self.elevated_crontab_text = text
        else:
            self.crontab_text = text

    def _set_systemd_unit_file_state(self, unit: str, state: str) -> None:
        """Set a unit's boot state in both stores the systemd facts consult.

        ``systemd_unit_files`` (the ``SystemdUnitFiles`` state/preset table the
        ``preset`` operation reads) and ``systemd_unit_properties`` (the
        ``UnitFileState`` property the ``mask`` operation reads) both carry a
        unit's boot state, so a mask/unmask/preset mutation updates them
        together -- otherwise one operation's idempotence read would miss the
        change another made. An absent unit gains a minimal entry.
        """
        entry = self.systemd_unit_files.setdefault(unit, {"state": "", "preset": ""})
        entry["state"] = state
        props = self.systemd_unit_properties.setdefault(unit, {})
        props["UnitFileState"] = state

    def mask_systemd_unit(self, unit: str) -> None:
        """Record a simulated ``systemctl mask``: the unit's state becomes
        ``masked`` (in both unit-file stores). Masking is orthogonal to the
        boot-enable set, so ``enabled_services`` is left alone."""
        self._set_systemd_unit_file_state(unit, "masked")

    def unmask_systemd_unit(self, unit: str) -> None:
        """Record a simulated ``systemctl unmask``: the mask symlink is removed,
        leaving the unit ``disabled`` (the common post-unmask state)."""
        self._set_systemd_unit_file_state(unit, "disabled")

    def preset_systemd_unit(self, unit: str) -> None:
        """Record a simulated ``systemctl preset <unit>``: apply the unit's
        preset policy. Only an ``enabled``/``disabled`` policy changes the
        state (and the boot-enable set); an empty policy or an absent unit is a
        no-op, exactly as the real command leaves the unit unchanged."""
        entry = self.systemd_unit_files.get(unit)
        if entry is None:
            return
        policy = entry.get("preset", "")
        if policy not in ("enabled", "disabled"):
            return
        self._set_systemd_unit_file_state(unit, policy)
        if policy == "enabled":
            self.enabled_services.add(unit)
        else:
            self.enabled_services.discard(unit)

    def preset_all_systemd_units(self) -> None:
        """Record a simulated ``systemctl preset-all``: apply every installed
        unit's preset policy (the per-unit ``preset_systemd_unit`` over a
        snapshot of the keys, so the iteration never mutates mid-loop)."""
        for unit in list(self.systemd_unit_files):
            self.preset_systemd_unit(unit)

    def mark_systemd_unit_reload_pending(self, path: str) -> None:
        """Record that a unit's loaded file changed: the unit is reload-pending.

        systemd caches each unit's parsed fragment, and a file installed
        under a ``/systemd/system/`` or ``/systemd/user/`` load path leaves
        that cache stale -- the staleness half of
        ``SystemdNeedDaemonReload``, which the simulated
        ``systemctl daemon-reload`` clears. A top-level unit file
        (``<unit>.service``) marks its own unit; a drop-in
        (``<unit>.d/<name>.conf``) marks the unit owning the directory. Any
        other path marks nothing.

        Only the staleness half lives here (issue #75). When the host models
        what the manager loaded, an install at a path the manager never
        loaded marks nothing -- the faithful ``NeedDaemonReload=no`` answer a
        real systemd gives for a newly shadowing override -- and the
        loaded-versus-disk comparison inside
        ``SystemdNeedDaemonReload.pending`` answers the reload instead. A
        unit with no loaded state modelled keeps the permissive marking the
        pre-issue-75 tests rely on.
        """
        if "/systemd/system/" not in path and "/systemd/user/" not in path:
            return
        pure = PurePosixPath(path)
        if pure.name.endswith(_UNIT_SUFFIXES):
            unit = pure.name
        elif pure.parent.name.endswith(".d"):
            unit = pure.parent.name[:-2]
        else:
            return
        loaded = self.systemd_loaded_fragments.get(unit)
        if (
            loaded is None
            or path == loaded
            or path in self.systemd_loaded_dropins.get(unit, [])
        ):
            self.systemd_reload_pending.add(unit)
            if "/systemd/user/" in path:
                self.systemd_reload_pending_user_units.add(unit)

    def systemd_unit_disk_files(
        self, unit: str, user_mode: bool = False, global_scope: bool = False
    ) -> tuple[list[str], list[str]]:
        """The unit's files as the simulated disk holds them, in precedence order.

        ``(fragments, drop-ins)`` under the roots ``SystemdNeedDaemonReload``
        stats -- ``_UNIT_LOAD_ROOTS``, or ``_USER_UNIT_LOAD_ROOTS`` for a
        ``--user`` or ``--global`` unit-file scope -- read back out of the filesystem seams
        (``remote_files``/``existing_files``), so a unit file or drop-in a
        ``files.install``/``dropin`` wrote appears without a test seeding a
        second store.
        """
        roots = (
            _USER_UNIT_LOAD_ROOTS
            if user_mode or global_scope
            else _UNIT_LOAD_ROOTS
        )
        disk = set(self.remote_files) | set(self.existing_files)
        fragments: list[str] = []
        dropins: list[str] = []
        for root in roots:
            fragment = f"{root}/{unit}"
            if fragment in disk:
                fragments.append(fragment)
            prefix = f"{root}/{unit}.d/"
            dropins.extend(
                sorted(
                    path
                    for path in disk
                    if path.startswith(prefix) and path.endswith(".conf")
                )
            )
        return fragments, dropins

    def systemd_reload_report(
        self, unit: str, user_mode: bool = False, global_scope: bool = False
    ) -> _ReloadReport:
        """This host's ``SystemdNeedDaemonReload`` report, from its own state.

        The seam counterpart of the real combined read: ``stale`` comes from
        ``systemd_reload_pending``, ``fragment``/``loaded_dropins`` from the
        loaded-state stores, and ``units``/``disk_dropins`` from the simulated
        disk. The verdict stays the library's own
        (``SystemdNeedDaemonReload.pending``), so an offline test exercises
        the shadow comparison instead of a simulation shortcut.
        """
        units, disk_dropins = self.systemd_unit_disk_files(
            unit, user_mode, global_scope
        )
        return {
            "stale": unit in self.systemd_reload_pending,
            "fragment": self.systemd_loaded_fragments.get(unit, ""),
            "loaded_dropins": list(self.systemd_loaded_dropins.get(unit, [])),
            "units": units,
            "disk_dropins": disk_dropins,
        }

    def reload_systemd_units(self) -> None:
        """Record a simulated ``systemctl daemon-reload``.

        The reload invalidates every cached fragment (the pending set clears
        wholesale) and re-resolves each modelled unit's loaded fragment and
        drop-ins from the simulated disk in precedence order, so the
        shadowing override the read flagged becomes the loaded one and the
        next read converges to ``no`` -- the behaviour the real manager has.
        A unit with nothing on disk any more keeps the fragment it had loaded.
        """
        pending_user_units = set(self.systemd_reload_pending_user_units)
        units = (
            set(self.systemd_reload_pending)
            | pending_user_units
            | set(self.systemd_loaded_fragments)
        )
        self.systemd_reload_pending.clear()
        self.systemd_reload_pending_user_units.clear()
        for unit in sorted(units):
            loaded_paths = [
                self.systemd_loaded_fragments.get(unit, ""),
                *self.systemd_loaded_dropins.get(unit, []),
            ]
            user_scope = unit in pending_user_units or any(
                path.startswith(f"{root}/")
                for path in loaded_paths
                if path
                for root in _USER_UNIT_LOAD_ROOTS
            )
            fragments, dropins = self.systemd_unit_disk_files(
                unit, global_scope=user_scope
            )
            if fragments:
                self.systemd_loaded_fragments[unit] = fragments[0]
            self.systemd_loaded_dropins[unit] = dropins

    def generate_wireguard_keypair(self, interface: str, key_dir: str) -> None:
        """Install a fake keypair, preserving any seeded private-key file."""
        path = _key_path(interface, key_dir)
        data = self.remote_files.get(path)
        if path in self.remote_files or path in self.existing_files:
            if data:
                self.wireguard_public_keys.setdefault(
                    interface, hashlib.sha256(data).hexdigest()
                )
            return
        private = base64.b64encode(hashlib.sha256(interface.encode()).digest()) + b"\n"
        self.make_directory(str(PurePosixPath(path).parent))
        self.remote_files[path] = private
        self.existing_files.add(path)
        self.file_stats[path] = {
            "user": "root",
            "group": "root",
            "mode": 0o600,
            "size": len(private),
        }
        self.wireguard_public_keys[interface] = hashlib.sha256(private).hexdigest()

    def install_wireguard_config(self, command: WireguardConfigInstallCommand) -> None:
        """Insert the target key, rejecting missing keys or malformed templates."""
        key_path = str(PurePosixPath(command.dest).with_suffix(".key"))
        private = self.remote_files.get(key_path, b"").strip()
        template = self.remote_files.get(command.spool, b"").decode()
        lines = template.splitlines()
        if not re.fullmatch(rb"[A-Za-z0-9+/]{43}=", private) or lines.count(
            _PRIVATE_KEY_PLACEHOLDER
        ) != 1:
            raise CommandError(self.name, command.shell(), 1, "Invalid WireGuard key or template")
        content = "\n".join(
            f"PrivateKey = {private.decode()}" if line == _PRIVATE_KEY_PLACEHOLDER else line
            for line in lines
        ) + "\n"
        self.install_file(command.spool, command.dest, 0o600)
        self.remote_files[command.dest] = content.encode()
        self.file_stats[command.dest]["size"] = len(content.encode())

    def reconcile_wireguard_metadata(self, path: str) -> None:
        """Enforce root:root 0600 without changing the managed file's bytes."""
        stat = self.file_stats.setdefault(path, {})
        stat.update(user="root", group="root", mode=0o600)

    def sync_wireguard_peers(self, interface: str, key_dir: str) -> None:
        """Apply the config's peer table through the operation's own parser."""
        path = _config_path(interface, key_dir)
        data = self.remote_files.get(path)
        if data is None:
            return
        self.wireguard_peer_config_checksums[interface] = hashlib.sha256(data).hexdigest()
        previous = self.wireguard_peers.get(interface, {})
        peers: dict[str, WireguardPeerInfo] = {}
        for key, desired in _parse_config_peers(data.decode()).items():
            peers[key] = WireguardPeerInfo(
                allowed_ips=list(desired.allowed_ips),
                endpoint=desired.endpoint,
                persistent_keepalive=desired.persistent_keepalive or 0,
                latest_handshake=previous.get(key, {}).get("latest_handshake"),
                transfer_rx=previous.get(key, {}).get("transfer_rx", 0),
                transfer_tx=previous.get(key, {}).get("transfer_tx", 0),
            )
        self.wireguard_peers[interface] = peers

    def manage_wireguard_service(self, interface: str, action: str) -> None:
        """Mirror a wg-quick systemd action into both service-state stores."""
        unit = _unit(interface)
        state = self.wireguard_service_states.setdefault(
            interface, {"active": False, "enabled": False}
        )
        if action in {"start", "restart"}:
            state["active"] = True
            self.services[unit] = "active"
            if interface not in self.wireguard_interfaces:
                self.wireguard_interfaces.append(interface)
            self.sync_wireguard_peers(interface, "/etc/wireguard")
        elif action == "stop":
            state["active"] = False
            self.services[unit] = "inactive"
            self.wireguard_interfaces = [
                name for name in self.wireguard_interfaces if name != interface
            ]
        elif action == "enable":
            state["enabled"] = True
            state["enablement"] = "enabled"
            self.enabled_services.add(unit)
        elif action == "disable":
            state["enabled"] = False
            state["enablement"] = "disabled"
            self.enabled_services.discard(unit)

    def put_file(self, src, dest: str) -> None:
        """Record a simulated scp upload: store the IO-like source's content.

        The source is read through the library's own ``read_source_bytes``
        (rewind + UTF-8 normalization), so the bytes stored are exactly what
        ``LocalSha1`` hashes and what the real transport would copy. Storing
        the content -- rather than only its hash -- lets ``RemoteFileSha1``
        derive the digest and lets a later ``files.get`` read the same bytes
        back out.
        """
        self.remote_files[dest] = read_source_bytes(src)

    def download_to_path(self, url: str, dest: str, *, elevated: bool = False) -> None:
        """Record a simulated host-side ``curl``/``wget`` download.

        ``files.download``'s egress mutation: the body comes from the
        ``url_bodies`` seam -- what the target itself can reach -- and lands at
        ``dest`` (the operation's dest-derived ``/tmp`` spool) in the
        ``remote_files``/``existing_files``/``file_stats`` shape a real
        download leaves: a ``644`` file (``curl -o``/``wget -O`` under the usual
        ``022`` umask) owned by the invoking identity -- root for an elevated
        request, the login user and its primary group otherwise. The paired
        ``MoveCommand`` then renames the spool onto the destination, carrying
        the row with it, so a second run's ``File`` read sees the file. A URL
        absent from ``url_bodies`` models a target with no egress: the real
        ``curl -f``/``wget`` exits non-zero on a ``404``, so nothing is written
        and the failure surfaces as the ``CommandError`` that aborts the apply.
        """
        data = self.url_bodies.get(url)
        if data is None:
            raise CommandError(
                self.name, f"curl {url}", 22, "simulated download failure (404)"
            )
        if elevated:
            owner, group = "root", "root"
        else:
            login, _groups = self._login_identity()
            owner = login
            group = self.os_users.get(login, {}).get("group") or login
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        self.file_stats[dest] = {
            "user": owner,
            "group": group,
            "mode": 644,
            "size": len(data),
        }

    def verify_checksum(self, path: str, algorithm: str, digest: str) -> None:
        """Record a simulated on-host ``sha*sum``/``md5sum`` check.

        ``DownloadChecksumCommand``'s mutation: the spool's bytes are hashed
        with the named algorithm and compared against the expected digest. A
        mismatch removes the spool (the descriptor's own ``rm -f``) and raises
        ``CommandError``, so ``send_command``'s fail-fast aborts before the
        ``MoveCommand`` can install a tampered or truncated body -- the failure
        path a test drives by seeding the wrong digest. An absent spool is a
        mismatch too: the real ``sha256sum`` exits non-zero on a missing file.
        """
        data = self.remote_files.get(path)
        actual = None if data is None else hashlib.new(algorithm, data).hexdigest()
        if actual != digest:
            self.remove_tree(path)
            raise CommandError(
                self.name,
                f"{algorithm}sum {path}",
                1,
                f"{algorithm.upper()} did not match!",
            )

    def get_file(self, src: str, dest) -> None:
        """Record a simulated scp download: write the remote content into dest.

        The mirror of ``put_file``: the bytes stored at the remote path are
        written into the IO-like destination through the library's own
        ``write_dest_bytes`` (rewind + truncate + UTF-8 for a text stream), so
        the destination ends up holding exactly the content ``RemoteFileSha1``
        describes and a repeat get is a no-op. An absent remote path has no
        content to copy, so the destination is left untouched.
        """
        data = self.remote_files.get(src)
        if data is not None:
            write_dest_bytes(dest, data)

    def install_file(
        self,
        spool: str,
        dest: str,
        mode: int,
        user: str | None = None,
        group: str | None = None,
    ) -> None:
        """Record a simulated ``files.install``: install the spooled content.

        The elevated second half of ``files.install``: the paired
        ``InstallSpoolCommand`` (text) or ``InstallBinarySpoolCommand``
        (bytes) spools the content into ``remote_files`` (through
        ``put_file``), then this install pops the spool and stores
        the bytes at ``dest`` -- the same store ``FileContents`` and
        ``RemoteFileSha1`` read back -- so a repeat with identical content
        is a no-op for either content kind. Mirrors
        ``install_systemd_conf_file`` with the caller-chosen mode: the path
        is added to ``existing_files`` plus a ``file_stats`` row carrying
        the operation's canonical octal-digit mode (the real command's
        ``chmod``) and the requested owner -- the ``chown``/``chgrp`` step
        sets only the halves the request named, and neither named leaves
        the root:root owner the elevated ``cp`` creates -- while the
        ``mkdir -p`` parent lands in ``directory_stats``. An absent spool
        path installs nothing.
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self.existing_files.discard(spool)
        self.file_stats.pop(spool, None)
        self.make_directory(str(PurePosixPath(dest).parent))
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        self.file_stats[dest] = {
            "user": user or "root",
            "group": group or "root",
            "mode": mode,
            "size": len(data),
        }
        # A unit file installed by ``files.install`` (the templated-unit
        # pattern of role migrations) makes the unit reload-pending, the
        # state ``SystemdNeedDaemonReload`` gates the idempotent reload on.
        self.mark_systemd_unit_reload_pending(dest)

    def _login_identity(self) -> tuple[str, set[str]]:
        """The login user's name and the groups its ``os_users`` row lists.

        The name is the inventory's ``connection.username``/``user`` (absent
        means root); the groups are the primary ``group`` plus the
        supplementary ``groups`` of the ``os_users`` row, which together are
        what the POSIX group bit is checked against. An unseeded user has no
        groups at all, so only the owner and other bits can ever grant it
        access -- the conservative reading of a host whose accounts were never
        described.
        """
        login = (
            self.connection.get("username") or self.connection.get("user") or "root"
        )
        info = self.os_users.get(login, {})
        groups = set(info.get("groups") or [])
        if info.get("group"):
            groups.add(info["group"])
        return login, groups

    def _bits_allow(self, stats: Any, bits: tuple[int, int, int]) -> bool:
        """Whether one seeded metadata row grants the login user ``bits``.

        ``bits`` is the ``(owner, group, other)`` triple for the permission in
        question (read, or the directory search bit). The mode is stored as the
        decimal int of the octal digits, so ``640`` means ``0o640``; it is
        decoded with ``int(str(mode), 8)`` exactly as the facts' parsers encode
        it. Root bypasses the check. A path with no row -- or a non-dict row
        (``False``: exists but the wrong type) or a non-int mode (a symbolic
        request the simulation does not fold) -- allows: the legacy seams store
        content and metadata without a usable mode, and those tests model an
        accessible path rather than a hidden one.
        """
        if not isinstance(stats, dict):
            return True
        mode = stats.get("mode")
        if not isinstance(mode, int):
            return True
        login, groups = self._login_identity()
        if login == "root":
            return True
        perm = int(str(mode), 8)
        owner, group, other = bits
        if login == stats.get("user"):
            return bool(perm & owner)
        if stats.get("group") in groups:
            return bool(perm & group)
        return bool(perm & other)

    def login_can_read(self, path: str) -> bool:
        """Whether the login user can read the file at ``path`` (POSIX bits).

        The permission model behind ``FileContents``' simulated read: the
        unprivileged seam read consults this before decoding, so a file the
        login user cannot read returns the same unreadable sentinel the real
        transport's failed ``cat`` produces and the elevated fallback runs
        offline too. The name/group/mode lookup is ``_login_identity`` and
        ``_bits_allow``; the checked bits are the three read bits of the
        ``file_stats`` row.
        """
        return self._bits_allow(self.file_stats.get(path), (0o400, 0o040, 0o004))

    def login_can_traverse(self, path: str) -> bool:
        """Whether the login user may search (``x``) the directory at ``path``.

        The single permission question behind ``login_path_visible``: on a
        directory the execute bit *is* the search permission, and without it no
        name inside it resolves at all -- ``test -e``, ``cat`` and ``stat``
        report the ``EACCES`` as "no such file". The row comes from
        ``directory_stats`` (the seam ``Directory`` reads and ``make_directory``
        writes), falling back to ``file_stats`` for a path only the file store
        describes; an unseeded directory allows, permissive like every other
        seam lookup.
        """
        stats = self.directory_stats.get(path)
        if stats is None:
            stats = self.file_stats.get(path)
        return self._bits_allow(stats, (0o100, 0o010, 0o001))

    def login_path_visible(self, path: str) -> bool:
        """Whether the login user's own probe can see an entry at ``path``.

        The traversal model (issue #70) the facts' elevated re-probe consults
        before trusting an absent answer. The directories above ``path`` are
        walked outward to the nearest seeded one and that one decides: reaching
        *it* needed only its own parent's search bit, so a traversable nearest
        ancestor makes everything below it nameable and a deeper miss is genuine
        absence rather than invisibility. The walk stops at the filesystem root
        and at the two non-slash anchors a path can carry (``~``, ``.``). A path
        with no seeded ancestor directory is visible: most seams store content
        and metadata without describing the directories around them, and those
        tests model a reachable path.
        """
        directory = posixpath.dirname(path)
        seen: set[str] = set()
        while directory and directory not in seen:
            seen.add(directory)
            if directory in self.directory_stats or directory in self.file_stats:
                return self.login_can_traverse(directory)
            if directory in ("/", "~", "."):
                break
            directory = posixpath.dirname(directory)
        return True

    def move_path(self, src: str, dest: str) -> None:
        """Record a simulated ``mv``: relocate ``src`` to ``dest``.

        ``dest`` is resolved exactly as the operation resolves it (issue
        #22): a seeded ``directory_stats`` dict row makes it the directory
        to move into (the moved path is ``dest/basename(src)``); any other
        path is the full target path -- the rename form. The content bytes
        move within ``remote_files`` (so ``FileContents`` and
        ``RemoteFileSha1`` read them at the new path), any
        ``existing_files`` membership moves with them, and a seeded
        ``file_stats`` row relocates too, so the ``File`` fact answers
        consistently after the move. An absent source moves nothing -- the
        real ``mv`` would exit non-zero and fail the apply step.
        """
        if isinstance(self.directory_stats.get(dest), dict):
            full_dest = posixpath.join(dest, PurePosixPath(src).name)
        else:
            full_dest = dest
        data = self.remote_files.pop(src, None)
        if data is not None:
            self.remote_files[full_dest] = data
        if src in self.existing_files:
            self.existing_files.discard(src)
            self.existing_files.add(full_dest)
        stats = self.file_stats.pop(src, None)
        if stats is not None:
            self.file_stats[full_dest] = stats

    def copy_path(self, src: str, dest: str) -> None:
        """Record a simulated ``cp -r``: duplicate ``src`` to ``dest``.

        ``dest`` is resolved exactly as the operation resolves it (issue
        #22): a seeded ``directory_stats`` dict row makes it the directory
        to copy into (the copied path is ``dest/basename(src)``); any other
        path is the full target path -- the rename form. The source stays
        in place -- the difference from ``move_path``. The content bytes
        are duplicated within ``remote_files`` (so ``FileContents`` and
        ``RemoteFileSha1`` read them at both paths, which is what makes a
        repeat ``files.copy`` a no-op in either overwrite mode),
        ``existing_files`` gains the new member, and seeded
        ``file_stats``/``directory_stats`` rows are copied as fresh dicts
        so the two paths never share one mutable row. Nested paths inside
        a copied directory are not modelled -- the simulation's stores are
        flat. An absent source copies nothing: the real ``cp`` would exit
        non-zero and fail the apply step. The ``overwrite`` flag needs no
        separate arm: ``cp -r -f`` replaces the target's content exactly
        as the plain copy does.
        """
        if isinstance(self.directory_stats.get(dest), dict):
            full_dest = posixpath.join(dest, PurePosixPath(src).name)
        else:
            full_dest = dest
        data = self.remote_files.get(src)
        if data is not None:
            self.remote_files[full_dest] = data
        if src in self.existing_files:
            self.existing_files.add(full_dest)
        stats = self.file_stats.get(src)
        if stats is not None:
            self.file_stats[full_dest] = (
                dict(stats) if isinstance(stats, dict) else stats
            )
        dir_stats = self.directory_stats.get(src)
        if dir_stats is not None:
            self.directory_stats[full_dest] = (
                dict(dir_stats) if isinstance(dir_stats, dict) else dir_stats
            )

    def remove_tree(self, src: str) -> None:
        """Record a simulated ``rm -rf``: drop the path from every file store.

        The overwrite branch of ``files.move`` and the removal/``force``
        branches of ``files.directory``/``files.link`` remove the path
        before anything lands, so the content bytes (``remote_files``), the
        existence marker (``existing_files``), any seeded ``file_stats``,
        ``directory_stats`` and ``link_stats`` rows, the ``links`` mapping
        and any ``same_files`` pair naming the path all go -- a real
        ``rm -rf`` clears a file, a directory or a symlink alike, and the
        typed facts must stop answering for the path.
        """
        self.remote_files.pop(src, None)
        self.existing_files.discard(src)
        self.links.pop(src, None)
        self.same_files = {pair for pair in self.same_files if src not in pair}
        self.file_stats.pop(src, None)
        self.directory_stats.pop(src, None)
        self.link_stats.pop(src, None)

    def make_directory(self, path: str) -> None:
        """Record a simulated ``mkdir -p``: add a directory row if absent.

        ``files.directory``'s create mutation writes into
        ``directory_stats`` (the seam the ``Directory`` fact reads) with
        the default umask-resolved ``755`` mode the real command produces,
        with the root:root owner a fresh ``mkdir`` leaves -- the row is
        complete from the start (like ``create_file``'s) so later owner
        comparisons, which subscribe ``info["user"]``/``info["group"]``,
        never KeyError. An existing path is left alone -- ``mkdir -p``
        succeeds silently on an existing directory without touching its
        metadata.
        """
        self.directory_stats.setdefault(
            path, {"mode": 755, "user": "root", "group": "root"}
        )

    def extract_archive(self, src: str, dest: str) -> None:
        """Record a simulated ``tar -x``/``unzip``: materialize the members.

        ``files.unarchive``'s extraction mutation. The simulation models no
        archive parser, so the member listing comes from the seeded
        ``archive_members`` store (keyed by the archive's remote path -- the
        ``/tmp`` spool for a URL source, the remote path itself otherwise);
        an unseeded archive extracts nothing. Each member lands under
        ``dest``: a file member rides ``create_file`` (the ``existing_files``
        marker plus a root-owned ``644`` ``file_stats`` row -- the simulation
        does not model the archive's stored modes -- a ``files.unarchive``
        ``mode``/``user`` request converges them through the paired recursive
        ``ChmodCommand``/``ChownCommand``), and a directory member
        (a trailing ``/``) rides ``make_directory`` *plus* the
        ``existing_files`` marker, because ``FileExists`` is ``test -e`` and
        sees directories too -- that marker is what makes a ``creates``
        gate on an extracted directory converge on the second run. The
        archive itself is left in place: a URL spool is cleaned up by the
        paired ``RemoveTreeCommand``, a remote source stays.
        """
        for member in self.archive_members.get(src, ()):
            path = posixpath.join(dest, member)
            if member.endswith("/"):
                path = path.rstrip("/")
                self.make_directory(path)
                self.existing_files.add(path)
            else:
                self.create_file(path)

    def chmod_path(
        self, path: str, mode: int | str, recursive: bool = False
    ) -> None:
        """Record a simulated ``chmod``/``chmod -R``: replace the row's mode.

        ``files.directory``'s mode mutation writes the canonical spelling
        the operation normalised (an octal-digit int, or the symbolic
        string verbatim -- the simulation does not fold a symbolic mode
        into octal). ``chmod`` addresses files and directories alike, so
        both stats stores are visited; a ``False`` row (wrong type) or an
        absent path is left alone. ``recursive=True`` (``chmod -R``, what
        ``files.directory(recursive=True)`` and ``files.unarchive(mode=...)``
        request for a whole tree) additionally rewrites every seeded path
        under ``path``, in both stores -- which is how an extracted tree's
        modes converge.
        """
        prefix = f"{path.rstrip('/')}/"
        for store in (self.file_stats, self.directory_stats):
            for candidate, stats in store.items():
                if candidate != path and not (
                    recursive and candidate.startswith(prefix)
                ):
                    continue
                if isinstance(stats, dict):
                    stats["mode"] = mode

    def chown_path(
        self,
        path: str,
        user: str | None,
        group: str | None,
        dereference: bool = True,
        recursive: bool = False,
    ) -> None:
        """Record a simulated ``chown``/``chgrp``: replace the row's owner.

        ``files.directory``'s owner mutation sets only the halves the
        request named (``chgrp`` touches the group, a user-only ``chown``
        the user), exactly as the real commands do. Like ``chmod_path``
        both stats stores are visited and non-dict rows are left alone, and
        ``recursive=True`` (``chown -R``, what ``files.directory``'s
        ``recursive`` and ``files.unarchive``'s ``user``/``group`` request)
        covers every seeded path under ``path`` too.
        ``dereference=False`` (``chown -h``, what ``files.link`` requests for
        the link itself) edits the symlink's own ``link_stats`` row instead;
        only a dict row is a symlink -- a hard link's ``False`` row or an
        absent path means the ownership lives with the file stores after
        all.
        """
        if not dereference and isinstance(self.link_stats.get(path), dict):
            stores: tuple[dict[str, dict[str, Any] | bool], ...] = (self.link_stats,)
        else:
            stores = (self.file_stats, self.directory_stats)
        prefix = f"{path.rstrip('/')}/"
        for store in stores:
            for candidate, stats in store.items():
                if candidate != path and not (
                    recursive and candidate.startswith(prefix)
                ):
                    continue
                if isinstance(stats, dict):
                    if user:
                        stats["user"] = user
                    if group:
                        stats["group"] = group

    def set_file_flags(self, path: str, flags: tuple[str, ...]) -> None:
        """Record a simulated ``chattr +flags``: add the letters to the path.

        ``files.flags``' set mutation writes into ``file_flags`` (the seam
        the ``FileFlags`` fact reads), merging the requested letters into any
        already set so a repeat ``files.flags`` reads them back and is a
        no-op. Flags outside the ext2 vocabulary cannot reach this arm --
        the operation validates before yielding -- and ``chattr`` addresses
        files and directories alike, so one flat store covers both.
        """
        self.file_flags.setdefault(path, set()).update(flags)

    def clear_file_flags(self, path: str, flags: tuple[str, ...]) -> None:
        """Record a simulated ``chattr -flags``: drop the letters from the path.

        ``files.flags``' ``present=False`` mutation removes only the letters
        the operation computed (``current & requested``), leaving any other
        attribute set, exactly as the real command does; the operation only
        yields the clear when at least one requested letter is present, so a
        repeat reads back a no-op. An absent path is tolerated (the real
        command would exit non-zero, but the fact short-circuits absence to
        ``[]`` and the operation then plans no change).
        """
        self.file_flags.setdefault(path, set()).difference_update(flags)

    def add_worktree(self, worktree: str) -> None:
        """Record a simulated ``git worktree add``: create the tree directory.

        ``git.worktree``'s create mutation. The worktree path lands in
        ``directory_stats`` (the seam both ``_DirectoryExists`` and
        ``files.Directory`` read) as a non-empty metadata dict, so a repeat
        ``git.worktree`` for the same path sees the directory present and
        takes the pull/no-op branch instead of re-adding it. The source
        repository's ``.git/worktrees`` metadata the real command also writes
        is not modelled -- nothing in the library reads it back.
        """
        self.directory_stats[worktree] = {"mode": 755}

    def remove_worktree(self, worktree: str) -> None:
        """Record a simulated ``git worktree remove``: drop the tree directory.

        ``git.worktree``'s ``present=False`` mutation: the worktree path leaves
        ``directory_stats``, so a repeat removal sees it absent and is a no-op.
        An absent path is tolerated (the real command would exit non-zero, but
        the operation only yields the removal when the directory exists).
        """
        self.directory_stats.pop(worktree, None)

    def pull_worktree(
        self, worktree: str, from_remote_branch: tuple[str, str] | None
    ) -> None:
        """Record a simulated ``git pull``: fast-forward the tree's local HEAD.

        ``git.worktree``'s pull mutation. It advances ``git_local_commits``
        (the ``GitLocalCommit`` seam, keyed by the worktree path and ``HEAD``)
        to the remote tip in ``git_remote_commits`` (the
        ``GitRemoteBranchCommit`` seam), so a repeat pull reads local == remote
        and short-circuits via the operation's ``skip_pull``. The remote and
        branch are resolved exactly as the operation resolves them: the
        explicit ``from_remote_branch`` when given, else the worktree's
        ``GitTrackingBranch`` split on its first ``/``. A pull with neither a
        resolvable remote tip nor a tracking branch changes nothing.
        """
        if from_remote_branch:
            remote, branch = from_remote_branch
        else:
            tracking = self.git_tracking_branches.get(worktree)
            if not tracking or "/" not in tracking:
                return
            remote, branch = tracking.split("/", 1)
        tip = self.git_remote_commits.get(worktree, {}).get(remote, {}).get(branch)
        if tip:
            self.git_local_commits.setdefault(worktree, {})["HEAD"] = tip

    def set_git_config(
        self,
        key: str,
        value: str,
        multi_value: bool = False,
        repo: str | None = None,
        system: bool = False,
    ) -> None:
        """Record a simulated ``git config``: set or add a config item.

        ``git.config``'s mutation. It writes into ``git_configs`` (the
        ``GitConfig`` seam) under the scope the operation targets -- the repo
        path for a ``--local`` write, else the "system"/"global" sentinel for
        the two repo-less login-user scopes -- resolved exactly as
        ``GitConfig.process`` resolves it, so a repeat ``git.config`` reads the
        value back and is a no-op. A ``multi_value`` write appends the value to
        the key's list when absent (``git config --add``), leaving any existing
        entries; a single-valued write replaces the key's list with exactly
        ``[value]`` (``git config <key> <value>``). The key is normalized
        the way ``git config -l`` reports it (section and variable
        lowercased, subsection case preserved), so a mixed-case key reads
        back under its canonical spelling and converges.
        """
        scope = repo if repo is not None else ("system" if system else "global")
        config = self.git_configs.setdefault(scope, {})
        key = _normalize_config_key(key)
        if multi_value:
            values = config.setdefault(key, [])
            if value not in values:
                values.append(value)
        else:
            config[key] = [value]

    def clone_repo(self, src: str, dest: str, branch: str | None) -> None:
        """Record a simulated ``git clone``: bring the repository to life.

        ``git.repo``'s create mutation. Every seam a later ``git.repo`` read
        consults must be updated together so a repeat clone short-circuits:
        ``directory_stats`` gets both the ``dest`` directory (so the top-level
        ``files.Directory`` shape stays coherent) and the ``<dest>/.git``
        directory that the operation's ``_DirectoryExists`` probe reads --
        with that present the next pass takes the reconcile/branch/pull
        branch instead of re-cloning. ``git_configs[dest]`` records the
        ``remote.origin.url`` value list ``GitConfig``'s entry carries for
        the freshly cloned repository (matching the baseline's own fixture shape,
        a one-element list), so the origin-reconcile check reads equal on the
        second pass. ``git_branches[dest]`` becomes the requested ``branch``,
        or ``"main"`` when none was named -- the modern ``init.defaultBranch``
        a real clone resolves HEAD to -- so the branch-match check reads
        equal too. The clone's commit SHAs are deliberately not seeded:
        without a real remote there is nothing sensible to record in
        ``git_local_commits``/``git_remote_commits``, and the baseline's own
        clone fixtures assert only the clone command, never a follow-up.
        """
        self.directory_stats[dest] = {"mode": 755}
        self.directory_stats[f"{dest}/.git"] = {"mode": 755}
        self.git_repos.add(dest)
        config = self.git_configs.setdefault(dest, {})
        config["remote.origin.url"] = [src]
        self.git_branches[dest] = branch or "main"

    def set_git_remote_url(self, dest: str, url: str) -> None:
        """Record a simulated ``git remote set-url origin``: re-point origin.

        ``git.repo``'s origin-reconcile mutation. Writes the fetched URL into
        ``git_configs[dest]["remote.origin.url"]`` -- the exact key
        ``GitConfig`` returns and the operation compares against ``src`` -- so
        a repeat ``git.repo`` with the same ``src`` sees the values equal and
        skips the reset. The push URL is not modelled (no migrated fact reads
        it), matching the baseline, whose reset command only rewrites the fetch.
        """
        config = self.git_configs.setdefault(dest, {})
        config["remote.origin.url"] = [url]

    def checkout_branch(self, dest: str, branch: str) -> None:
        """Record a simulated ``git checkout``: switch the repository's HEAD.

        ``git.repo``'s branch-switch (and tag-detach) mutation. Writes
        ``branch`` into ``git_branches[dest]`` -- the value ``GitBranch``
        reads back -- so a repeat ``git.repo`` for the same target sees the
        current branch already equal and skips the fetch/checkout pair. A tag
        checkout writes the tag name into the same seam: the baseline's
        ``is_tag`` branch does not model the resulting detached HEAD (the
        fact's ``git describe --all`` answer for a detached tree is out of
        scope here), and the operation only compares ``GitBranch`` against
        ``branch``, so keeping the two consistent is enough to short-circuit
        the second pass.
        """
        self.git_branches[dest] = branch

    def pull_repo(self, dest: str, branch: str | None) -> None:
        """Record a simulated ``git pull``: fast-forward the branch's local tip.

        ``git.repo``'s pull mutation. Advances ``git_local_commits[dest]`` at
        the ``branch`` key (the ``GitLocalCommit`` ref the operation compared)
        to ``git_remote_commits[dest]["origin"][branch]`` -- the
        ``GitRemoteBranchCommit`` tip the operation resolved against the same
        effective branch -- so a repeat ``git.repo`` reads local == remote
        and short-circuits through ``skip_pull``. A pull whose branch is
        ``None`` (an empty repository with nothing checked out) or whose
        remote tip is unseeded changes nothing: the real command would either
        refuse or fetch from an unreachable origin, but the operation only
        yields the pull when it decided the two differ, and the simulated
        seam has no remote to contact for a missing tip.
        """
        if not branch:
            return
        tip = self.git_remote_commits.get(dest, {}).get("origin", {}).get(branch)
        if tip:
            self.git_local_commits.setdefault(dest, {})[branch] = tip

    def _postgresql_tablespace_oid(self, name: str | None) -> int:
        """Resolve a tablespace name to the OID ``pg_database`` reports.

        The database operation compares OIDs (the fact's ``tablespace``
        column), so the create/alter mutators must store one too. None
        means the database default (``pg_default``, OID 1663 on a stock
        cluster); an unknown name falls back to 1663 as well -- the
        operation's own PostgresqlTablespaces check never yields a
        command naming a tablespace the seam does not list.
        """
        wanted = name or "pg_default"
        for space in self.postgres_tablespaces:
            if space["name"] == wanted:
                return space["oid"]
        return 1663

    def manage_postgresql_database(self, cmd: PostgresqlDatabaseCommand) -> None:
        """Record a simulated CREATE/ALTER/DROP DATABASE.

        ``postgresql.database``'s mutation, maintaining the
        ``postgres_databases`` entry ``PostgresqlDatabases`` reads. A
        create seeds the full ``pg_database`` shape with the catalog
        defaults the clauses left unset imply (UTF8/C, connections
        allowed, unlimited), the tablespace NAME resolved to its OID
        through ``postgres_tablespaces``, and the owner's OID looked up
        in ``postgres_roles`` (10, the bootstrap superuser, when the
        role is unseeded); the xid placeholders mirror the baseline's own
        fact fixture. An alter applies only the non-None fields (the
        operation yields exactly the diffs), and a drop pops the entry.
        """
        if not cmd.present:
            self.postgres_databases.pop(cmd.database, None)
            return
        if cmd.alter:
            entry = self.postgres_databases.get(cmd.database)
            if entry is None:
                return
            if cmd.owner is not None:
                entry["owner"] = cmd.owner
                entry["dba"] = self.postgres_roles.get(cmd.owner, {}).get("oid", 10)
            if cmd.tablespace is not None:
                entry["tablespace"] = self._postgresql_tablespace_oid(cmd.tablespace)
            if cmd.connection_limit is not None:
                entry["connlimit"] = cmd.connection_limit
            if cmd.allow_connections is not None:
                entry["allowconn"] = cmd.allow_connections
            return
        owner = cmd.owner or "postgres"
        self.postgres_databases[cmd.database] = {
            "dba": self.postgres_roles.get(owner, {}).get("oid", 10),
            "encoding": cmd.encoding or "UTF8",
            "collate": cmd.lc_collate or "C",
            "ctype": cmd.lc_ctype or "C",
            "istemplate": False,
            "allowconn": True if cmd.allow_connections is None else cmd.allow_connections,
            "connlimit": -1 if cmd.connection_limit is None else cmd.connection_limit,
            "lastsysoid": 13052,
            "frozenxid": 548,
            "minmxid": 1,
            "tablespace": self._postgresql_tablespace_oid(cmd.tablespace),
            "acl": None,
            "owner": owner,
        }

    def dump_postgresql_database(self, cmd: PostgresqlDumpCommand) -> None:
        """Record a simulated ``pg_dump ... > dest``.

        ``postgresql.dump``'s mutation. The dump content itself is not
        modelled (the simulation holds no table data); a marker line
        naming the dumped database lands in ``remote_files`` so a test
        can observe the file exists -- and a later ``files.get`` of the
        path round-trips those bytes.
        """
        database = cmd.psql_database or "postgres"
        self.remote_files[cmd.dest] = f"-- simulated pg_dump of {database}\n".encode()

    def manage_postgresql_extension(self, cmd: PostgresqlExtensionCommand) -> None:
        """Record a simulated CREATE/ALTER/DROP EXTENSION.

        ``postgresql.extension``'s mutation on the database-keyed
        ``postgres_extensions`` seam. A create records the requested
        schema (``public`` when unset) and version -- an unset version
        gets the ``""`` placeholder, since the simulation has no
        control files to resolve a default version from and the
        operation only compares a version the caller named. The
        alter forms move the schema / bump the version in place.
        """
        database = cmd.psql_database or "postgres"
        entries = self.postgres_extensions.setdefault(database, [])
        if not cmd.present:
            self.postgres_extensions[database] = [
                e for e in entries if e["name"] != cmd.extension
            ]
            return
        current = next((e for e in entries if e["name"] == cmd.extension), None)
        if cmd.alter_schema:
            if current is not None:
                current["schema"] = cmd.schema or ""
            return
        if cmd.alter_version:
            if current is not None:
                current["version"] = cmd.version or ""
            return
        entries.append(
            {
                "name": cmd.extension,
                "version": cmd.version or "",
                "schema": cmd.schema or "public",
            }
        )

    def manage_postgresql_index(self, cmd: PostgresqlIndexCommand) -> None:
        """Record a simulated CREATE/DROP INDEX.

        ``postgresql.index``'s mutation on the database-keyed
        ``postgres_indexes`` seam. A create splits the (possibly
        qualified) index name into schema (``public`` when bare) and
        name, records the table's unqualified part (the fact reports
        ``table_name`` bare) and the definition fields the operation
        drift-checks; the owner is the simulated ``postgres`` run-as
        user (no fact consumer compares it). A drop removes the entry
        the operation's own lookup matched: bare name, optionally
        pinned to the named schema.
        """
        database = cmd.psql_database or "postgres"
        entries = self.postgres_indexes.setdefault(database, [])
        schema, _, bare = cmd.index.rpartition(".")
        if not cmd.present:
            self.postgres_indexes[database] = [
                e
                for e in entries
                if not (e["name"] == bare and (not schema or e["schema"] == schema))
            ]
            return
        entries.append(
            {
                "schema": schema or "public",
                "name": bare,
                "table": cmd.table.rpartition(".")[2],
                "owner": "postgres",
                "tablespace": cmd.tablespace,
                "unique": cmd.unique,
                "method": cmd.method,
            }
        )

    def manage_postgresql_membership(self, cmd: PostgresqlMembershipCommand) -> None:
        """Record a simulated GRANT/REVOKE role membership.

        ``postgresql.membership``'s mutation on ``postgres_role_memberships``.
        A grant upserts the (role, member) pair with the requested
        admin option; ``admin_only`` withdraws just the option (the
        membership stays, the REVOKE ADMIN OPTION FOR direction); a
        plain revoke drops the entry.
        """
        current = next(
            (
                m
                for m in self.postgres_role_memberships
                if m["role"] == cmd.role and m["member"] == cmd.member
            ),
            None,
        )
        if cmd.present:
            if current is None:
                self.postgres_role_memberships.append(
                    {
                        "role": cmd.role,
                        "member": cmd.member,
                        "admin_option": cmd.admin_option,
                    }
                )
            else:
                current["admin_option"] = cmd.admin_option
            return
        if cmd.admin_only:
            if current is not None:
                current["admin_option"] = False
            return
        if current is not None:
            self.postgres_role_memberships.remove(current)

    def manage_postgresql_default_privileges(
        self, cmd: PostgresqlDefaultPrivilegeCommand
    ) -> None:
        """Record a simulated ALTER DEFAULT PRIVILEGES GRANT/REVOKE.

        The default_privs arm of ``postgresql.privilege`` on the
        database-keyed ``postgres_default_privileges`` seam. Entries key
        on (target role, schema, object class, grantee, privilege) -- the
        same tuple the operation compares. A grant upserts one entry per
        privilege, ORing the grant option in; REVOKE GRANT OPTION FOR
        only clears ``grantable``; a plain revoke removes the entries
        (the manage_postgresql_privileges semantics).
        """
        database = cmd.psql_database or "postgres"
        entries = self.postgres_default_privileges.setdefault(database, [])
        for privilege in cmd.privileges:
            current = next(
                (
                    e
                    for e in entries
                    if e["target_role"] == cmd.target_role
                    and e["schema"] == cmd.schema
                    and e["object_class"] == cmd.object_class
                    and e["grantee"] == cmd.role
                    and e["privilege"] == privilege
                ),
                None,
            )
            if cmd.present:
                if current is None:
                    entries.append(
                        {
                            "target_role": cmd.target_role or "postgres",
                            "schema": cmd.schema,
                            "object_class": cmd.object_class,
                            "grantee": cmd.role,
                            "privilege": privilege,
                            "grantable": cmd.grant_option,
                        }
                    )
                else:
                    current["grantable"] = current["grantable"] or cmd.grant_option
            elif cmd.revoke_grant_option:
                if current is not None:
                    current["grantable"] = False
            elif current is not None:
                entries.remove(current)

    def manage_postgresql_privileges(self, cmd: PostgresqlPrivilegeCommand) -> None:
        """Record a simulated GRANT/REVOKE of object privileges.

        ``postgresql.privilege``'s mutation on the database-keyed
        ``postgres_privileges`` seam. Targets resolve exactly as the
        operation resolves them (the shared ``_normalize_object``
        helper; an ALL IN SCHEMA grant addresses the objects the
        grantee already holds grants on -- the same set the operation
        derived its targets from, since the simulation has no object
        catalog to enumerate). Matching uses ``_PRIVILEGE_ALIASES`` so
        a "table" grant finds an existing "view" row. A grant upserts
        one entry per (object, privilege), ORing the grant option in
        (a plain re-grant never strips an existing option, as in real
        SQL); REVOKE GRANT OPTION FOR only clears ``grantable``; a
        plain revoke removes the entries.
        """
        database = cmd.psql_database or "postgres"
        entries = self.postgres_privileges.setdefault(database, [])
        aliases = _PRIVILEGE_ALIASES[cmd.object_type]
        if cmd.all_in_schema:
            targets = sorted(
                {
                    (e["schema"], e["name"])
                    for e in entries
                    if e["grantee"] == cmd.role
                    and e["object_type"] in aliases
                    and e["schema"] == cmd.all_in_schema
                }
            )
        else:
            targets = sorted(
                {_normalize_object(cmd.object_type, name) for name in cmd.objects}
            )
        for schema, name in targets:
            for privilege in cmd.privileges:
                current = next(
                    (
                        e
                        for e in entries
                        if e["grantee"] == cmd.role
                        and e["object_type"] in aliases
                        and e["schema"] == schema
                        and e["name"] == name
                        and e["privilege"] == privilege
                    ),
                    None,
                )
                if cmd.present:
                    if current is None:
                        entries.append(
                            {
                                "object_type": cmd.object_type,
                                "schema": schema,
                                "name": name,
                                "grantee": cmd.role,
                                "privilege": privilege,
                                "grantable": cmd.grant_option,
                            }
                        )
                    else:
                        current["grantable"] = current["grantable"] or cmd.grant_option
                elif cmd.revoke_grant_option:
                    if current is not None:
                        current["grantable"] = False
                elif current is not None:
                    entries.remove(current)

    def manage_postgresql_publication(self, cmd: PostgresqlPublicationCommand) -> None:
        """Record a simulated CREATE/ALTER/DROP PUBLICATION.

        ``postgresql.publication``'s mutation on the database-keyed
        ``postgres_publications`` seam. A create records the table set
        (or the ALL TABLES flag) under the simulated ``postgres``
        run-as owner -- CREATE PUBLICATION has no OWNER clause, the
        operation yields a separate OWNER TO alter the arm below then
        applies. An alter replaces the table list when one is named
        and re-owns when an owner is named; a drop removes the entry.
        """
        database = cmd.psql_database or "postgres"
        entries = self.postgres_publications.setdefault(database, [])
        if not cmd.present:
            self.postgres_publications[database] = [
                p for p in entries if p["name"] != cmd.publication
            ]
            return
        current = next((p for p in entries if p["name"] == cmd.publication), None)
        if cmd.alter:
            if current is not None:
                if cmd.tables:
                    current["tables"] = list(cmd.tables)
                if cmd.owner is not None:
                    current["owner"] = cmd.owner
            return
        entries.append(
            {
                "name": cmd.publication,
                "owner": "postgres",
                "all_tables": cmd.all_tables,
                "tables": list(cmd.tables),
            }
        )

    def manage_postgresql_role(self, cmd: PostgresqlRoleCommand) -> None:
        """Record a simulated CREATE/ALTER/DROP ROLE.

        ``postgresql.role``'s mutation on ``postgres_roles``. A create
        seeds the full ``pg_roles`` shape from the descriptor's flags
        (the operation renders every flag explicitly, so None only
        appears when a test builds the descriptor by hand -- the
        catalog defaults apply then), no password (the namespace
        credentials decision), and a synthetic OID one past the
        highest seeded one. An alter applies only the non-None
        tri-state fields onto the fact's catalog keys (canlogin,
        super, connlimit, ... -- the same mapping the operation's
        drift check uses); a drop pops the entry.
        """
        if not cmd.present:
            self.postgres_roles.pop(cmd.role, None)
            return
        if cmd.alter:
            entry = self.postgres_roles.get(cmd.role)
            if entry is None:
                return
            for option, key in (
                ("login", "canlogin"),
                ("superuser", "super"),
                ("inherit", "inherit"),
                ("createdb", "createdb"),
                ("createrole", "createrole"),
                ("replication", "replication"),
                ("bypassrls", "bypassrls"),
            ):
                value = getattr(cmd, option)
                if value is not None:
                    entry[key] = value
            if cmd.connection_limit is not None:
                entry["connlimit"] = cmd.connection_limit
            return
        self.postgres_roles[cmd.role] = {
            "super": False if cmd.superuser is None else cmd.superuser,
            "inherit": True if cmd.inherit is None else cmd.inherit,
            "createrole": False if cmd.createrole is None else cmd.createrole,
            "createdb": False if cmd.createdb is None else cmd.createdb,
            "canlogin": True if cmd.login is None else cmd.login,
            "replication": False if cmd.replication is None else cmd.replication,
            "connlimit": -1 if cmd.connection_limit is None else cmd.connection_limit,
            "password": None,
            "validuntil": None,
            "bypassrls": False if cmd.bypassrls is None else cmd.bypassrls,
            "config": None,
            "oid": max(
                (e["oid"] for e in self.postgres_roles.values()), default=16383
            )
            + 1,
        }

    def manage_postgresql_schema(self, cmd: PostgresqlSchemaCommand) -> None:
        """Record a simulated CREATE/ALTER/DROP SCHEMA.

        ``postgresql.schema``'s mutation on the database-keyed
        ``postgres_schemas`` seam. A create records the owner (the
        simulated ``postgres`` run-as user when no AUTHORIZATION was
        named); an alter re-owns; a drop removes the entry (CASCADE
        needs no extra modelling -- the simulation tracks no objects
        living inside the schema beyond what other seams hold).
        """
        database = cmd.psql_database or "postgres"
        entries = self.postgres_schemas.setdefault(database, [])
        if not cmd.present:
            self.postgres_schemas[database] = [
                s for s in entries if s["name"] != cmd.schema
            ]
            return
        current = next((s for s in entries if s["name"] == cmd.schema), None)
        if cmd.alter:
            if current is not None:
                current["owner"] = cmd.owner or ""
            return
        entries.append({"name": cmd.schema, "owner": cmd.owner or "postgres"})

    def set_postgresql_setting(self, cmd: PostgresqlSettingCommand) -> None:
        """Record a simulated ALTER SYSTEM SET/RESET.

        ``postgresql.setting``'s mutation on ``postgres_settings``. A
        SET writes the value text and moves the source to
        "configuration file" (ALTER SYSTEM writes postgresql.auto.conf);
        a RESET moves the source back to "default" -- the boot value
        itself is not modelled (the operation's reset branch compares
        only the source, and its set branch only the value text). The
        pending_restart flag is left as seeded: whether a GUC needs a
        restart is server knowledge the simulation does not hold. An
        absent parameter is tolerated -- the operation's unknown-GUC
        check never yields for one.
        """
        current = next(
            (s for s in self.postgres_settings if s["name"] == cmd.name), None
        )
        if current is None:
            return
        if cmd.present:
            current["setting"] = cmd.value or ""
            current["source"] = "configuration file"
        else:
            current["source"] = "default"

    def manage_postgresql_subscription(self, cmd: PostgresqlSubscriptionCommand) -> None:
        """Record a simulated CREATE/ALTER/DROP SUBSCRIPTION.

        ``postgresql.subscription``'s mutation on the database-keyed
        ``postgres_subscriptions`` seam. A create records the
        publication list and enabled flag under the simulated
        ``postgres`` run-as owner; the connection string is never
        stored (the fact deliberately hides conninfo). An alter
        replaces the publications when named and flips enabled when
        set; a drop removes the entry.
        """
        database = cmd.psql_database or "postgres"
        entries = self.postgres_subscriptions.setdefault(database, [])
        if not cmd.present:
            self.postgres_subscriptions[database] = [
                s for s in entries if s["name"] != cmd.subscription
            ]
            return
        current = next(
            (s for s in entries if s["name"] == cmd.subscription), None
        )
        if cmd.alter:
            if current is not None:
                if cmd.publications:
                    current["publications"] = list(cmd.publications)
                if cmd.enabled is not None:
                    current["enabled"] = cmd.enabled
            return
        entries.append(
            {
                "name": cmd.subscription,
                "owner": "postgres",
                "enabled": True if cmd.enabled is None else cmd.enabled,
                "publications": list(cmd.publications),
            }
        )

    def manage_postgresql_tablespace(self, cmd: PostgresqlTablespaceCommand) -> None:
        """Record a simulated CREATE/ALTER/DROP TABLESPACE.

        ``postgresql.tablespace``'s mutation on ``postgres_tablespaces``.
        A create appends the entry with a synthetic OID one past the
        highest seeded one (1663/1664 are the built-ins on a stock
        cluster) so a later ``postgresql.database`` tablespace
        resolution finds it; an alter re-owns; a drop removes the
        entry (the real command fails while objects still live there,
        but the simulation models no tablespace occupancy).
        """
        if not cmd.present:
            self.postgres_tablespaces = [
                t for t in self.postgres_tablespaces if t["name"] != cmd.tablespace
            ]
            return
        current = next(
            (t for t in self.postgres_tablespaces if t["name"] == cmd.tablespace),
            None,
        )
        if cmd.alter:
            if current is not None:
                current["owner"] = cmd.owner or ""
            return
        self.postgres_tablespaces.append(
            {
                "oid": max(
                    (t["oid"] for t in self.postgres_tablespaces), default=16384
                )
                + 1,
                "name": cmd.tablespace,
                "owner": cmd.owner or "postgres",
                "location": cmd.location,
            }
        )

    @staticmethod
    def _mysql_ident(name: str) -> str:
        """Backtick-quote an identifier the way SHOW GRANTS renders it."""
        return "`" + name.replace("`", "``") + "`"

    def manage_mysql_database(self, cmd: MysqlDatabaseCommand) -> None:
        """Record a simulated CREATE/ALTER/DROP DATABASE.

        ``mysql.database``'s mutation, maintaining the ``mysql_databases``
        entry ``MysqlDatabases`` reads. A create seeds the server's
        utf8mb4 defaults for the clauses left unset (the charset ->
        default-collation mapping of a non-utf8mb4 charset is not
        modelled); an alter applies only the non-None fields (the
        operation yields exactly the diffs). A drop also clears what
        DROP DATABASE destroys server-side: the database's tables,
        indexes and column seams, and every grant target scoped to it.
        """
        if not cmd.present:
            self.mysql_databases.pop(cmd.database, None)
            self.mysql_tables.pop(cmd.database, None)
            self.mysql_indexes.pop(cmd.database, None)
            prefix = f"{cmd.database}."
            for key in [k for k in self.mysql_columns if k.startswith(prefix)]:
                del self.mysql_columns[key]
            grant_prefix = f"{self._mysql_ident(cmd.database)}."
            for grants in self.mysql_user_grants.values():
                for target in [t for t in grants if t.startswith(grant_prefix)]:
                    del grants[target]
            return
        if cmd.alter:
            entry = self.mysql_databases.get(cmd.database)
            if entry is None:
                return
            if cmd.charset is not None:
                entry["character_set"] = cmd.charset
            if cmd.collate is not None:
                entry["collation_name"] = cmd.collate
            return
        self.mysql_databases[cmd.database] = {
            "character_set": cmd.charset or "utf8mb4",
            "collation_name": cmd.collate or "utf8mb4_0900_ai_ci",
        }

    def dump_mysql_database(self, cmd: MysqlDumpCommand) -> None:
        """Record a simulated ``mysqldump ... > dest``.

        ``mysql.dump``'s mutation. The dump content itself is not
        modelled (the simulation holds no table data); a marker line
        naming the dumped database lands in ``remote_files`` so a test
        can observe the file exists -- and a later ``files.get`` of the
        path round-trips those bytes.
        """
        database = cmd.mysql_database or "an unspecified database"
        self.remote_files[cmd.dest] = f"-- simulated mysqldump of {database}\n".encode()

    def manage_mysql_index(self, cmd: MysqlIndexCommand) -> None:
        """Record a simulated CREATE/DROP INDEX.

        ``mysql.index``'s mutation on the database-keyed ``mysql_indexes``
        seam ``MysqlIndexes`` reads. A create replaces any same-named
        entry on the table (the operation never yields one on drift, so
        this only matters for a directly sent descriptor); a drop
        filters the entry out, tolerating an absent index.
        """
        entries = self.mysql_indexes.setdefault(cmd.database, [])
        entries[:] = [
            e for e in entries if not (e["table"] == cmd.table and e["name"] == cmd.index)
        ]
        if cmd.present:
            entries.append(
                {
                    "name": cmd.index,
                    "table": cmd.table,
                    "columns": list(cmd.columns),
                    "unique": cmd.unique,
                    "index_type": cmd.index_type,
                }
            )

    def kill_mysql_connection(self, cmd: MysqlKillCommand) -> None:
        """Record a simulated KILL / KILL QUERY.

        ``mysql.kill``'s mutation on ``mysql_connections``. A full kill
        drops the thread; KILL QUERY only cancels the running statement,
        so the connection remains, idling (Sleep, no state, zero time).
        An absent id is tolerated -- the real command errors, but the
        state outcome is the same.
        """
        for entry in self.mysql_connections:
            if entry["id"] == cmd.process_id:
                if cmd.query_only:
                    entry["command"] = "Sleep"
                    entry["state"] = None
                    entry["time"] = 0
                else:
                    self.mysql_connections.remove(entry)
                return

    def manage_mysql_plugin(self, cmd: MysqlPluginCommand) -> None:
        """Record a simulated INSTALL/UNINSTALL PLUGIN.

        ``mysql.plugin``'s mutation on ``mysql_plugins``. An install
        records an ACTIVE plugin loaded from the named library; the
        plugin type is server knowledge the INSTALL statement does not
        carry, so it records empty (the operation compares only the
        library). An uninstall drops the named plugin.
        """
        self.mysql_plugins[:] = [p for p in self.mysql_plugins if p["name"] != cmd.plugin]
        if cmd.present:
            self.mysql_plugins.append(
                {
                    "name": cmd.plugin,
                    "status": "ACTIVE",
                    "type": "",
                    "library": cmd.soname,
                    "license": "GPL",
                }
            )

    def manage_mysql_privileges(self, cmd: MysqlPrivilegesCommand) -> None:
        """Record a simulated GRANT/REVOKE ... ON ... TO/FROM.

        ``mysql.privileges``' mutation on ``mysql_user_grants`` (also the
        privileges bundle of ``mysql.database``/``mysql.user``). The
        descriptor's database/table arrive already rendered (backticked
        or ``*``), so the target key matches what SHOW GRANTS -- and the
        planner's fact lookup -- uses. REVOKE ALL PRIVILEGES clears every
        privilege except GRANT OPTION and role memberships; granting
        real privileges overrides USAGE, exactly as the server does.
        """
        grants = self.mysql_user_grants.setdefault(f"{cmd.user}@{cmd.user_hostname}", {})
        target = f"{cmd.database}.{cmd.table}"
        current = set(grants.get(target, []))
        if cmd.action == "GRANT":
            current.update(cmd.privileges)
            if cmd.with_statement == "GRANT OPTION":
                current.add("GRANT OPTION")
            if current - {"USAGE", "ROLE", "GRANT OPTION"}:
                current.discard("USAGE")
        else:
            if "ALL PRIVILEGES" in cmd.privileges:
                current &= {"GRANT OPTION", "ROLE"}
            current.difference_update(cmd.privileges)
        if current:
            grants[target] = sorted(current)
        else:
            grants.pop(target, None)

    def manage_mysql_replica(self, cmd: MysqlReplicaCommand) -> None:
        """Record a simulated START/STOP/RESET REPLICA.

        ``mysql.replica``'s mutation on ``mysql_replication``. A reset
        (RESET REPLICA ALL) forgets every channel's configuration; a
        start/stop flips both thread states on the named channel (the
        default channel when none is named). Starting clears the last
        error and the lag; stopping NULLs the lag, as SHOW REPLICA
        STATUS reports it with the applier stopped.
        """
        if cmd.reset:
            if cmd.channel is None:
                self.mysql_replication.clear()
            else:
                self.mysql_replication[:] = [
                    e for e in self.mysql_replication if e["channel"] != cmd.channel
                ]
            return
        for entry in self.mysql_replication:
            if entry["channel"] == (cmd.channel or ""):
                state = "Yes" if cmd.running else "No"
                entry["io_running"] = state
                entry["sql_running"] = state
                if cmd.running:
                    entry["last_error"] = ""
                    entry["seconds_behind_source"] = 0
                else:
                    entry["seconds_behind_source"] = None

    def manage_mysql_role(self, cmd: MysqlRoleCommand) -> None:
        """Record a simulated CREATE/DROP ROLE or GRANT/REVOKE role.

        ``mysql.role``'s mutation. A create seeds the role account
        (``is_role``, locked and password-expired, as CREATE ROLE leaves
        it) in ``mysql_users``; a drop pops it and revokes every
        membership server-side. A membership grant/revoke edits the
        member's ``mysql_user_grants`` under the backticked role@host
        target with the single "ROLE" privilege -- the same key the
        operation's idempotence check reads.
        """
        role_key = f"{cmd.role}@{cmd.role_hostname}"
        grant_key = f"{self._mysql_ident(cmd.role)}@{self._mysql_ident(cmd.role_hostname)}"
        if cmd.member is not None:
            grants = self.mysql_user_grants.setdefault(
                f"{cmd.member}@{cmd.member_hostname}", {}
            )
            if cmd.member_present:
                grants[grant_key] = ["ROLE"]
            else:
                grants.pop(grant_key, None)
            return
        if cmd.present:
            self.mysql_users[role_key] = {
                "privileges": [],
                "password_expired": True,
                "is_role": True,
                "account_locked": True,
            }
            return
        self.mysql_users.pop(role_key, None)
        for grants in self.mysql_user_grants.values():
            grants.pop(grant_key, None)

    def manage_mysql_table(self, cmd: MysqlTableCommand) -> None:
        """Record a simulated CREATE/DROP TABLE.

        ``mysql.table``'s mutation on the database-keyed ``mysql_tables``
        seam ``MysqlTables`` reads. A create seeds an empty table with
        the InnoDB/utf8mb4 defaults for the clauses left unset; the
        column definitions are free SQL text the simulation does not
        parse, so ``mysql_columns`` is NOT seeded (a test wanting column
        visibility seeds that seam directly). A drop also clears the
        table's indexes and column entries, as DROP TABLE does.
        """
        entries = self.mysql_tables.setdefault(cmd.database, [])
        entries[:] = [e for e in entries if e["name"] != cmd.table]
        if cmd.present:
            entries.append(
                {
                    "name": cmd.table,
                    "engine": cmd.engine or "InnoDB",
                    "rows": 0,
                    "data_length": 0,
                    "index_length": 0,
                    "collation": cmd.collate or "utf8mb4_0900_ai_ci",
                    "comment": cmd.comment or "",
                }
            )
            return
        indexes = self.mysql_indexes.get(cmd.database)
        if indexes is not None:
            indexes[:] = [e for e in indexes if e["table"] != cmd.table]
        self.mysql_columns.pop(f"{cmd.database}.{cmd.table}", None)

    def manage_mysql_user(self, cmd: MysqlUserCommand) -> None:
        """Record a simulated CREATE/ALTER/DROP USER.

        ``mysql.user``'s mutation on ``mysql_users``. A create seeds the
        account with the caching_sha2_password default plugin (no
        password is ever modelled -- the credentials decision), the
        REQUIRE level mapped to its ssl_type column (SSL -> ANY,
        X509 -> X509, or SPECIFIED with cipher/issuer/subject clauses)
        and the resource limits in their mysql.user columns. An alter
        applies only the non-None fields (the operation yields exactly
        the diffs). A drop pops the account and its grants, as DROP
        USER does.
        """
        key = f"{cmd.user}@{cmd.user_hostname}"
        if not cmd.present:
            self.mysql_users.pop(key, None)
            self.mysql_user_grants.pop(key, None)
            return

        def ssl_type() -> str | None:
            if cmd.require == "SSL":
                return "ANY"
            if cmd.require == "X509":
                if cmd.require_cipher or cmd.require_issuer or cmd.require_subject:
                    return "SPECIFIED"
                return "X509"
            return None

        if cmd.alter:
            entry = self.mysql_users.get(key)
            if entry is None:
                return
            if cmd.auth_plugin is not None:
                entry["plugin"] = cmd.auth_plugin
            if cmd.require is not None:
                entry["ssl_type"] = ssl_type()
            if cmd.require_cipher is not None:
                entry["ssl_cipher"] = cmd.require_cipher
            if cmd.require_issuer is not None:
                entry["x509_issuer"] = cmd.require_issuer
            if cmd.require_subject is not None:
                entry["x509_subject"] = cmd.require_subject
            if cmd.max_connections is not None:
                entry["max_user_connections"] = cmd.max_connections
            if cmd.max_queries_per_hour is not None:
                entry["max_questions"] = cmd.max_queries_per_hour
            if cmd.max_updates_per_hour is not None:
                entry["max_updates"] = cmd.max_updates_per_hour
            if cmd.max_connections_per_hour is not None:
                entry["max_connections"] = cmd.max_connections_per_hour
            return
        self.mysql_users[key] = {
            "privileges": [],
            "plugin": cmd.auth_plugin or "caching_sha2_password",
            "authentication_string": None,
            "ssl_type": ssl_type(),
            "ssl_cipher": cmd.require_cipher,
            "x509_issuer": cmd.require_issuer,
            "x509_subject": cmd.require_subject,
            "max_user_connections": cmd.max_connections or 0,
            "max_questions": cmd.max_queries_per_hour or 0,
            "max_updates": cmd.max_updates_per_hour or 0,
            "max_connections": cmd.max_connections_per_hour or 0,
            "password_expired": False,
            "is_role": False,
            "account_locked": False,
        }

    def set_mysql_variable(self, cmd: MysqlVariableCommand) -> None:
        """Record a simulated SET GLOBAL/PERSIST or RESET PERSIST.

        ``mysql.variable``'s mutation on ``mysql_variables``. A SET
        writes the value text (both scopes change the runtime value);
        the persisted-override set is not modelled, so RESET PERSIST
        leaves the runtime value untouched -- it keeps until restart
        either way, and the operation's reset branch is stateless.
        """
        if cmd.present:
            self.mysql_variables[cmd.name] = cmd.value or ""

    def set_selinux_boolean(self, boolean: str, value: str) -> None:
        """Record a simulated ``setsebool``: store the on/off bool.

        The ``SEBoolean``/``Booleans`` facts read ``selinux_booleans``, so
        the next step's fresh fact cache sees the new value and a repeat
        set is a no-op. ``persistent`` carries no simulated state: the
        simulation models no separate policy store, the runtime value is
        the only one the facts report.
        """
        self.selinux_booleans[boolean] = value == "on"

    def chcon_path(self, cmd: ChconCommand) -> None:
        """Record a simulated ``chcon``: edit the named context components.

        Only the components the descriptor carries are changed; the path
        gains a stock ``system_u:object_r:default_t:s0`` context first when
        unlabelled (the real chcon on an unlabelled filesystem would fail;
        the seam stays safe). ``FileContext`` reads the same store, so the
        relabel is observable on the next step.
        """
        context = self.selinux_file_contexts.setdefault(
            cmd.path,
            SeContext(user="system_u", role="object_r", type="default_t", level="s0"),
        )
        for component, value in (
            ("user", cmd.se_user),
            ("role", cmd.se_role),
            ("type", cmd.se_type),
            ("level", cmd.se_level),
        ):
            if value is not None:
                context[component] = value

    def manage_selinux_fcontext(self, cmd: SemanageFcontextCommand) -> None:
        """Record a simulated ``semanage fcontext -a/-m/-d``.

        Add seeds the stock ``system_u:object_r:<type>:s0`` context (the
        components semanage defaults when only ``-t`` is given), modify
        changes the type only, delete drops the rule. The
        ``FileContextMapping`` fact reads the same store; existing file
        labels are untouched, exactly like the real database-only write.
        """
        if not cmd.present:
            self.selinux_fcontext_mappings.pop(cmd.target, None)
        elif cmd.modify:
            if cmd.target in self.selinux_fcontext_mappings:
                self.selinux_fcontext_mappings[cmd.target]["type"] = cmd.se_type
        else:
            self.selinux_fcontext_mappings[cmd.target] = SeContext(
                user="system_u", role="object_r", type=cmd.se_type, level="s0"
            )

    def manage_selinux_port(self, cmd: SemanagePortCommand) -> None:
        """Record a simulated ``semanage port -a/-m/-d``.

        Add and modify both store the type at the protocol/port pair (the
        simulation keeps no add-vs-modify distinction in the label map),
        delete drops it and prunes a protocol left empty, so ``SEPorts``
        never reports an empty protocol dict.
        """
        if not cmd.present:
            ports = self.selinux_ports.get(cmd.protocol)
            if ports is not None:
                ports.pop(cmd.port, None)
                if not ports:
                    del self.selinux_ports[cmd.protocol]
        else:
            self.selinux_ports.setdefault(cmd.protocol, {})[cmd.port] = cmd.se_type

    def set_selinux_mode(self, mode: str) -> None:
        """Record a simulated ``setenforce``: switch the runtime mode only.

        The ``Mode`` fact reads ``selinux_mode``; only its ``mode`` key
        changes, mirroring setenforce's runtime-only effect -- the
        config-file mode and policy survive untouched.
        """
        self.selinux_mode["mode"] = mode

    def install_selinux_config_file(self, spool: str, dest: str) -> None:
        """Record a simulated ``selinux.config`` install of the spooled text.

        ``selinux.config`` first uploads the transformed /etc/selinux/config
        text to a ``/tmp`` spool path (the paired
        ``SelinuxConfigUploadCommand`` runs through ``put_file``, storing the
        bytes in ``remote_files``), then installs it as the ``dest`` file and
        removes the spool. This mirrors the install-and-remove: the spool
        bytes are popped out of ``remote_files`` and stored at ``dest``, and
        the path is added to ``existing_files`` plus a minimal ``file_stats``
        row (root-owned, mode 644 -- the real command's ``chmod 0644``), so
        the content-read (``SelinuxConfigFile``), existence and metadata
        facts all see the installed file consistently. ``Mode``'s
        ``config_mode`` is refreshed from the installed text's last active
        ``SELINUX=`` assignment, because sestatus reads the config file live
        -- except on a disabled subsystem, where sestatus reports no config
        mode at all. The runtime ``mode`` and loaded ``policy`` survive
        untouched: both change only at the next reboot. An absent spool path
        installs nothing (the ``install_openrc_config_file`` tolerance).
        """
        data = self.remote_files.pop(spool, None)
        if data is None:
            return
        self.remote_files[dest] = data
        self.existing_files.add(dest)
        self.file_stats[dest] = {
            "user": "root",
            "group": "root",
            "mode": 644,
            "size": len(data),
        }
        if self.selinux_mode["mode"] != "disabled":
            for line in data.decode("utf-8").splitlines():
                match = re.match(r"^[ \t]*SELINUX[ \t]*=[ \t]*(\S+)", line)
                if match:
                    self.selinux_mode["config_mode"] = match.group(1).lower()

    def manage_selinux_login(self, cmd: SemanageLoginCommand) -> None:
        """Record a simulated ``semanage login -a/-m/-d``.

        Add and modify store the seuser/range with the universal ``*``
        service (the simulation models no service-scoped mappings), delete
        drops the login. ``SELogin`` reads the same store.
        """
        if not cmd.present:
            self.selinux_logins.pop(cmd.login, None)
        else:
            self.selinux_logins[cmd.login] = SeLogin(
                seuser=cmd.seuser, mls_range=cmd.mls_range, service="*"
            )

    def install_selinux_module(self, source: str, priority: int) -> None:
        """Record a simulated ``semodule -X <priority> -i <source>``.

        The module name is the source basename minus its ``.pp``/``.cil``
        suffix (the name semodule derives from the package), the format is
        that suffix, and the instance lands enabled. An instance already
        stored at the same name/priority is replaced (a real reinstall
        upgrades it); ``Modules`` reads the same list.
        """
        base = PurePosixPath(source).name
        name, _, suffix = base.rpartition(".")
        fmt = suffix if suffix in ("pp", "cil") else "pp"
        if not name:
            name, fmt = base, "pp"
        self.selinux_modules = [
            entry
            for entry in self.selinux_modules
            if not (entry["name"] == name and entry["priority"] == priority)
        ]
        self.selinux_modules.append(
            Module(name=name, priority=priority, format=fmt, enabled=True)
        )

    def remove_selinux_module(self, name: str, priority: int) -> None:
        """Record a simulated ``semodule -X <priority> -r <name>``.

        Drops the priority's instance of the module; other priorities of
        the same name survive, exactly like the real priority-scoped
        removal. ``Modules`` reads the same list.
        """
        self.selinux_modules = [
            entry
            for entry in self.selinux_modules
            if not (entry["name"] == name and entry["priority"] == priority)
        ]

    def enable_selinux_module(self, name: str, present: bool) -> None:
        """Record a simulated ``semodule -e/-d <name>``: flip every instance.

        semodule's enable/disable acts on the name, so every stored
        priority of it flips together; ``Modules`` reads the same list.
        """
        for entry in self.selinux_modules:
            if entry["name"] == name:
                entry["enabled"] = present

    def set_selinux_kernel_enabled(self, enabled: bool) -> None:
        """Record ``grubby --update-kernel=ALL`` making every entry uniform."""
        self.selinux_kernel_entries = (enabled,)

    def manage_selinux_permissive(self, cmd: SemanagePermissiveCommand) -> None:
        """Record a simulated ``semanage permissive -a/-d``.

        Add appends the domain (keeping listing order, no duplicates),
        delete drops it; ``PermissiveDomains`` reads the same list.
        """
        if cmd.present:
            if cmd.domain not in self.selinux_permissive_domains:
                self.selinux_permissive_domains.append(cmd.domain)
        elif cmd.domain in self.selinux_permissive_domains:
            self.selinux_permissive_domains.remove(cmd.domain)

    def relabel_path(self, cmd: RestoreconCommand) -> None:
        """Record a simulated ``restorecon``: reapply the fcontext database.

        Every labelled path the command covers (the path itself, plus the
        paths under it when ``recurse``) is matched against the stored
        fcontext rules -- a rule's target expression is a regex, matched
        with ``re.fullmatch`` like semanage's own matching -- and the first
        matching rule's context replaces the path's label. ``force`` carries
        no extra simulated effect: the simulation keeps no user-customized
        context parts to protect. An unmatched path keeps its label, like
        the real restorecon falling back to a policy default the simulation
        does not model.
        """
        for path in list(self.selinux_file_contexts):
            covered = path == cmd.path or (
                cmd.recurse and path.startswith(cmd.path.rstrip("/") + "/")
            )
            if not covered:
                continue
            for target, context in self.selinux_fcontext_mappings.items():
                if re.fullmatch(target, path):
                    self.selinux_file_contexts[path] = dict(context)  # type: ignore[assignment]
                    break

    def _iptables_seams(
        self, version: int
    ) -> tuple[
        dict[str, dict[str, str]],
        dict[str, list[IptablesRule]],
        dict[str, list[IptablesOrderedRule]],
        dict[str, bool],
    ]:
        """The four rule-state stores for one address family.

        Every iptables mutator serves both families through this selector:
        version 4 reads the ``iptables_*`` fields, version 6 the
        ``ip6tables_*`` ones, so the two rule sets never mix.
        """
        prefix = "iptables" if version == 4 else "ip6tables"
        return (
            getattr(self, f"{prefix}_chains"),
            getattr(self, f"{prefix}_rules"),
            getattr(self, f"{prefix}_ordered_rules"),
            getattr(self, f"{prefix}_persistence"),
        )

    def _iptables_definition(self, line: str, version: int) -> IptablesRule:
        """Parse one rendered rule line into the iptables-save shape.

        Reuses the module's own parser so a stored definition compares
        equal to what ``iptables.rule`` builds, then mirrors the two
        normalizations the real ``iptables-save`` output applies: a bare
        source/destination gains its host prefix (/32 or /128), and a
        protocol implies its ``-m <protocol>`` extras pair (iptables
        auto-loads the matching extension, which the save file prints).
        """
        definition = _parse_iptables_rule(line)
        for key in ("source", "not_source", "destination", "not_destination"):
            if key in definition:
                definition[key] = _normalize_host(definition[key], version)  # type: ignore[literal-required]
        if "protocol" in definition:
            # Mirror iptables-save: a protocol auto-loads its match
            # extension, printed as ``-m <module>``. The module name is
            # looked up, not guessed from the protocol name (issue #49):
            # ``ipv6-icmp`` loads ``icmp6``, and ``all``/numeric
            # protocols load no extension, so they gain no ``-m`` pair.
            match_module = _PROTOCOL_MATCH_MODULE.get(definition["protocol"])
            if match_module is not None:
                extras = definition.get("extras", [])
                if ["-m", match_module] not in extras:
                    extras.append(["-m", match_module])
                    extras.sort()
                    definition["extras"] = extras
        return definition

    def _rebuild_iptables_ordered(self, table: str, version: int) -> None:
        """Reproject a table's numbered rows from its rule definitions.

        The ordered-rules seam is a derived view: every rule mutation
        rebuilds it with per-chain 1-based renumbering and zero counters
        (the simulation models no traffic). Negated matches and the
        free-form ``options`` detail text are not projected -- a test
        seeding rich rows for fact checks should not mutate rules after.
        """
        _, rules, ordered, _ = self._iptables_seams(version)
        any_host = "0.0.0.0/0" if version == 4 else "::/0"
        rows: list[IptablesOrderedRule] = []
        numbers: dict[str, int] = {}
        for rule in rules.get(table, []):
            chain = rule.get("chain", "")
            numbers[chain] = numbers.get(chain, 0) + 1
            rows.append(
                {
                    "chain": chain,
                    "number": numbers[chain],
                    "packets": 0,
                    "bytes": 0,
                    "target": rule.get("jump", "-"),
                    "protocol": rule.get("protocol", "all"),
                    "opt": "--",
                    "in_interface": rule.get("in_interface", "*"),
                    "out_interface": rule.get("out_interface", "*"),
                    "source": rule.get("source", any_host),
                    "destination": rule.get("destination", any_host),
                    "options": "",
                }
            )
        ordered[table] = rows

    def _mark_iptables_drift(self, version: int) -> None:
        """Flip every stored persistence path of one family to drifted.

        Any rule-set change invalidates every snapshot the simulation
        tracks (the live rules no longer match any previously synced
        file). Counter zeroing deliberately does not call this -- a save
        without -c omits counters.
        """
        _, _, _, persistence = self._iptables_seams(version)
        for path in persistence:
            persistence[path] = False

    def manage_nftables_table(self, cmd: NftablesTableCommand) -> None:
        state = self.nftables_ruleset
        key = (cmd.family, cmd.table)
        if cmd.present:
            state["tables"].setdefault(
                key, {"family": cmd.family, "name": cmd.table, "handle": 1}
            )
            return
        state["tables"].pop(key, None)
        for category in ("chains", "sets", "maps"):
            for child in [
                child_key for child_key in state[category] if child_key[:2] == key
            ]:
                del state[category][child]
        state["rules"][:] = [
            rule
            for rule in state["rules"]
            if (rule.get("family"), rule.get("table")) != key
        ]

    def manage_nftables_chain(self, cmd: NftablesChainCommand) -> None:
        state = self.nftables_ruleset
        key = (cmd.family, cmd.table, cmd.name)
        if not cmd.present:
            state["chains"].pop(key, None)
            state["rules"][:] = [
                rule
                for rule in state["rules"]
                if (rule.get("family"), rule.get("table"), rule.get("chain")) != key
            ]
            return
        if cmd.action == "policy":
            record = state["chains"].get(key)
            if record is not None:
                record["policy"] = cmd.definition.removeprefix(
                    " { policy "
                ).removesuffix("; }")
            return
        if cmd.action == "replace":
            self.manage_nftables_chain(
                NftablesChainCommand(cmd.family, cmd.table, cmd.name, present=False)
            )
        state["chains"][key] = {
            "family": cmd.family,
            "table": cmd.table,
            "name": cmd.name,
            "handle": 2,
            "_definition": cmd.definition or "",
        }
        definition = cmd.definition or ""
        for attribute in ("type", "hook", "policy"):
            match = re.search(rf"\b{attribute}\s+([^; }}]+)", definition)
            if match:
                state["chains"][key][attribute] = match.group(1)
        priority = re.search(r"\bpriority\s+(-?\d+)", definition)
        if priority:
            state["chains"][key]["prio"] = int(priority.group(1))
            state["chains"][key]["priority"] = int(priority.group(1))

    def manage_nftables_set(self, cmd: NftablesSetCommand) -> None:
        state = self.nftables_ruleset
        key = (cmd.family, cmd.table, cmd.name)
        if not cmd.present:
            state["sets"].pop(key, None)
            return
        if cmd.action == "replace":
            self.manage_nftables_set(
                NftablesSetCommand(cmd.family, cmd.table, cmd.name, present=False)
            )
        state["sets"][key] = {
            "family": cmd.family,
            "table": cmd.table,
            "name": cmd.name,
            "handle": 3,
            "set_type": "",
            "flags": [],
            "elements": [],
            "_definition": cmd.definition or "",
        }

    def manage_nftables_elements(self, cmd: NftablesElementsCommand) -> None:
        record = self.nftables_ruleset["sets"].get((cmd.family, cmd.table, cmd.name))
        if record is None:
            return
        elements = set(record["elements"])
        elements.difference_update(cmd.delete)
        elements.update(cmd.add)
        record["elements"] = sorted(elements)

    def manage_nftables_rule(self, cmd: NftablesRuleCommand) -> None:
        rules = self.nftables_ruleset["rules"]
        if cmd.action == "delete":
            rules[:] = [rule for rule in rules if rule.get("handle") != cmd.handle]
            return
        if cmd.action == "replace":
            rules[:] = [
                rule for rule in rules if rule.get("handle") not in cmd.handles
            ]
        handle = max((int(rule.get("handle", 0)) for rule in rules), default=0) + 1
        rules.append(
            {
                "family": cmd.family,
                "table": cmd.table,
                "chain": cmd.chain,
                "expr": [{"comment": cmd.comment}] if cmd.comment is not None else [],
                "handle": handle,
                "_requested": cmd.rule,
            }
        )

    def apply_nftables_ruleset(self, cmd: NftablesRulesetCommand) -> None:
        # The simulator does not parse nft syntax. Flush is still observable;
        # targeted-resource tests seed their normalized ruleset directly.
        if cmd.flush:
            self.nftables_ruleset.clear()
            self.nftables_ruleset.update(_empty_ruleset())

    def manage_iptables_chain(self, cmd: IptablesChainCommand) -> None:
        """Record a simulated ``iptables -N/-X``: create or delete a chain.

        A created chain carries policy ``-`` (a user chain has none);
        deleting a chain also drops its rules and rebuilds the numbered
        rows, like the kernel refusing to leave orphaned rules behind.
        """
        chains, rules, _, _ = self._iptables_seams(cmd.version)
        if cmd.present:
            chains.setdefault(cmd.table, {}).setdefault(cmd.chain, "-")
        else:
            chains.get(cmd.table, {}).pop(cmd.chain, None)
            rules[cmd.table] = [
                r for r in rules.get(cmd.table, []) if r.get("chain") != cmd.chain
            ]
            self._rebuild_iptables_ordered(cmd.table, cmd.version)
        self._mark_iptables_drift(cmd.version)

    def set_iptables_policy(self, cmd: IptablesPolicyCommand) -> None:
        """Record a simulated ``iptables -P``: set one chain's policy.

        The chain is created in the store if absent (the real command
        would fail on a missing chain; the simulation stays tolerant so
        an unprivileged empty fact read cannot break the apply path).
        """
        chains, _, _, _ = self._iptables_seams(cmd.version)
        chains.setdefault(cmd.table, {})[cmd.chain] = cmd.policy
        self._mark_iptables_drift(cmd.version)

    def apply_iptables_rule(self, cmd: IptablesRuleCommand) -> None:
        """Record a simulated ``iptables -A/-I/-D``: one rule change.

        The spec is re-rendered into a save line and parsed back through
        the module's own parser, so the stored definition compares equal
        to the operation's comparison form. An insert addresses the
        1-based position within its chain (a position past the end
        appends -- tolerant where the real command errors); a delete
        removes the first equal definition and tolerates an absent one.
        """
        _, rules, _, _ = self._iptables_seams(cmd.version)
        table_rules = rules.setdefault(cmd.table, [])
        definition = self._iptables_definition(
            f"-A {cmd.chain} " + " ".join(cmd.spec), cmd.version
        )
        if cmd.action == "-D":
            if definition in table_rules:
                table_rules.remove(definition)
        elif cmd.action == "-I":
            position = cmd.position if cmd.position is not None else 1
            indices = [
                i for i, r in enumerate(table_rules) if r.get("chain") == cmd.chain
            ]
            offset = min(position - 1, len(indices))
            index = indices[offset] if offset < len(indices) else len(table_rules)
            table_rules.insert(index, definition)
        else:  # -A
            table_rules.append(definition)
        self._rebuild_iptables_ordered(cmd.table, cmd.version)
        self._mark_iptables_drift(cmd.version)

    def flush_iptables_rules(self, cmd: IptablesFlushCommand) -> None:
        """Record a simulated ``iptables -F``: drop rules, keep chains.

        A chain scopes the flush to its rules; None flushes the whole
        table. Chain entries and policies survive, exactly like the real
        command (only -X/-P touch those).
        """
        _, rules, _, _ = self._iptables_seams(cmd.version)
        rules[cmd.table] = [
            r
            for r in rules.get(cmd.table, [])
            if cmd.chain is not None and r.get("chain") != cmd.chain
        ]
        self._rebuild_iptables_ordered(cmd.table, cmd.version)
        self._mark_iptables_drift(cmd.version)

    def zero_iptables_counters(self, cmd: IptablesZeroCommand) -> None:
        """Record a simulated ``iptables -Z``: zero counters in place.

        Only the seeded numbered rows' counters change; the rule set and
        the persistence flags are untouched (a save without -c omits
        counters, so a synced snapshot stays synced across a zero).
        """
        _, _, ordered, _ = self._iptables_seams(cmd.version)
        for row in ordered.get(cmd.table, []):
            if cmd.chain is None or row["chain"] == cmd.chain:
                row["packets"] = 0
                row["bytes"] = 0

    def save_iptables_rules(self, cmd: IptablesSaveCommand) -> None:
        """Record a simulated ``iptables-save > path``: mark the path synced.

        The simulation models persistence as the sync flag only -- no
        snapshot bytes are written to ``remote_files`` (rendering a full
        save file from definitions would need a spec renderer the facts
        never read back).
        """
        _, _, _, persistence = self._iptables_seams(cmd.version)
        persistence[cmd.path] = True

    def restore_iptables_rules(self, cmd: IptablesRestoreCommand) -> None:
        """Record a simulated ``iptables-restore < path``: load a snapshot.

        When ``remote_files`` holds an iptables-save format file at the
        path (a ``files.put`` upload, the atomic bulk-apply recipe), its
        ``*table``/``:chain``/``-A`` lines load into the rule stores --
        replacing each named table, or merging with ``noflush`` -- and
        the numbered rows rebuild. Without stored content only the sync
        flag is set (the simulation cannot diff what it cannot read).
        """
        chains, rules, _, persistence = self._iptables_seams(cmd.version)
        content = self.remote_files.get(cmd.path)
        if content is not None:
            parsed_chains: dict[str, dict[str, str]] = {}
            parsed_rules: dict[str, list[IptablesRule]] = {}
            table: str | None = None
            for raw in content.decode().splitlines():
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("*"):
                    table = line[1:]
                    parsed_chains.setdefault(table, {})
                    parsed_rules.setdefault(table, [])
                elif table is None:
                    continue
                elif line.startswith(":"):
                    name, policy, _ = line[1:].split()
                    parsed_chains[table][name] = policy
                elif line.startswith("-A"):
                    parsed_rules[table].append(
                        self._iptables_definition(line, cmd.version)
                    )
            for t, table_chains in parsed_chains.items():
                if cmd.noflush:
                    chains.setdefault(t, {}).update(table_chains)
                    rules.setdefault(t, []).extend(parsed_rules[t])
                else:
                    chains[t] = table_chains
                    rules[t] = parsed_rules[t]
                self._rebuild_iptables_ordered(t, cmd.version)
        persistence[cmd.path] = True

    def create_ipset(self, set_name: str, set_type: str) -> None:
        """Record a simulated ``ipset create ... -exist``.

        A missing set lands with default creation parameters and no
        members; an existing set is left alone whatever its type (the
        -exist tolerance -- the operation validates the type against the
        fact before yielding).
        """
        if set_name not in self.ipsets:
            self.ipsets[set_name] = {
                "type": set_type,
                "revision": 0,
                "header": "family inet hashsize 1024 maxelem 65536",
                "size_in_memory": 0,
                "references": 0,
                "members": [],
            }

    def destroy_ipset(self, set_name: str) -> None:
        """Record a simulated ``ipset destroy``: drop the set, tolerantly."""
        self.ipsets.pop(set_name, None)

    def manage_ipset_entry(self, set_name: str, entry: str, present: bool) -> None:
        """Record a simulated ``ipset add/del``: one membership change.

        Adds are idempotent (-exist) and keep insertion order; deletes
        drop the entry if present. An absent set is a tolerant no-op
        (the operation only yields entry commands for sets the fact saw).
        """
        info = self.ipsets.get(set_name)
        if info is None:
            return
        if present:
            if entry not in info["members"]:
                info["members"].append(entry)
        elif entry in info["members"]:
            info["members"].remove(entry)

    def _firewalld_zone_store(self, permanent: bool) -> dict[str, FirewalldZone]:
        """The zone record map for one configuration scope.

        Every dual-apply firewalld mutator serves both scopes through
        this selector (the ``_iptables_seams`` precedent): True reads
        the ``firewalld_permanent_zones`` field, False the
        ``firewalld_zones`` one, so the two configurations never mix.
        """
        return self.firewalld_permanent_zones if permanent else self.firewalld_zones

    def manage_firewalld_zone(self, cmd: FirewalldZoneCommand) -> None:
        """Record a simulated ``--new-zone``/``--delete-zone``.

        Existence is permanent-only (both verbs reject a runtime
        invocation): a created zone lands fully shaped with the defaults
        a fresh zone carries, and a deleted zone's runtime copy lingers
        until ``reload_firewalld`` -- the dual-state contract the
        operation's reasons describe. A repeat create or delete is a
        no-op.
        """
        if cmd.present:
            if cmd.zone not in self.firewalld_permanent_zones:
                self.firewalld_permanent_zones[cmd.zone] = FirewalldZone(
                    active=False,
                    target="default",
                    short="",
                    description="",
                    icmp_block_inversion=False,
                    interfaces=[],
                    sources=[],
                    services=[],
                    ports=[],
                    protocols=[],
                    forward=False,
                    masquerade=False,
                    forward_ports=[],
                    source_ports=[],
                    icmp_blocks=[],
                    rich_rules=[],
                )
        else:
            self.firewalld_permanent_zones.pop(cmd.zone, None)

    def set_firewalld_zone_target(self, cmd: FirewalldZoneTargetCommand) -> None:
        """Record a simulated ``--set-target`` in one scope.

        An absent zone is a tolerant no-op (the operation only yields
        property commands for zones the fact saw).
        """
        record = self._firewalld_zone_store(cmd.permanent).get(cmd.zone)
        if record is not None:
            record["target"] = cmd.target

    def set_firewalld_zone_text(self, cmd: FirewalldZoneTextCommand) -> None:
        """Record a simulated ``--set-short``/``--set-description`` in one scope."""
        record = self._firewalld_zone_store(cmd.permanent).get(cmd.zone)
        if record is not None:
            if cmd.kind == "short":
                record["short"] = cmd.text
            else:
                record["description"] = cmd.text

    def manage_firewalld_zone_entry(self, cmd: FirewalldZoneEntryCommand) -> None:
        """Record a simulated zone membership add/remove in one scope.

        An interface add rebinds: the value is removed from every other
        zone of the scope first (the ``--change-interface`` semantics the
        descriptor renders), so one interface lives in at most one zone
        per scope. Other adds are idempotent and keep insertion order;
        removes drop the value if present. An absent zone is a tolerant
        no-op (the operations only yield for zones the fact saw).
        """
        zones = self._firewalld_zone_store(cmd.permanent)
        record = zones.get(cmd.zone)
        if record is None:
            return
        members = record[_ZONE_MEMBER_FIELDS[cmd.kind]]  # type: ignore[literal-required]
        if cmd.present:
            if cmd.kind == "interface":
                for other in zones.values():
                    if cmd.value in other["interfaces"]:
                        other["interfaces"].remove(cmd.value)
            if cmd.value not in members:
                members.append(cmd.value)
        elif cmd.value in members:
            members.remove(cmd.value)

    def set_firewalld_icmp_block_inversion(
        self, cmd: FirewalldIcmpBlockInversionCommand
    ) -> None:
        """Record a simulated ICMP block-list inversion toggle in one scope."""
        record = self._firewalld_zone_store(cmd.permanent).get(cmd.zone)
        if record is not None:
            record["icmp_block_inversion"] = cmd.enabled

    def set_firewalld_forward(self, cmd: FirewalldForwardCommand) -> None:
        """Record a simulated ``--add-forward``/``--remove-forward`` in one scope."""
        record = self._firewalld_zone_store(cmd.permanent).get(cmd.zone)
        if record is not None:
            record["forward"] = cmd.enabled

    def set_firewalld_masquerade(self, cmd: FirewalldMasqueradeCommand) -> None:
        """Record a simulated ``--add-masquerade``/``--remove-masquerade``."""
        record = self._firewalld_zone_store(cmd.permanent).get(cmd.zone)
        if record is not None:
            record["masquerade"] = cmd.enabled

    def manage_firewalld_service(self, cmd: FirewalldServiceCommand) -> None:
        """Record a simulated ``--new-service``/``--delete-service``.

        Definitions are permanent-only, so one store serves both the
        fact and the mutator; a created definition lands fully shaped
        and empty, a repeat create or delete is a no-op.
        """
        if cmd.present:
            if cmd.service not in self.firewalld_services:
                self.firewalld_services[cmd.service] = FirewalldService(
                    short="",
                    description="",
                    ports=[],
                    source_ports=[],
                    protocols=[],
                    modules=[],
                    destination={},
                )
        else:
            self.firewalld_services.pop(cmd.service, None)

    def manage_firewalld_service_entry(self, cmd: FirewalldServiceEntryCommand) -> None:
        """Record a simulated service-definition membership add/remove.

        Adds are idempotent and keep insertion order; removes drop the
        value if present. An absent definition is a tolerant no-op.
        """
        record = self.firewalld_services.get(cmd.service)
        if record is None:
            return
        members = record[_SERVICE_MEMBER_FIELDS[cmd.kind]]  # type: ignore[literal-required]
        if cmd.present:
            if cmd.value not in members:
                members.append(cmd.value)
        elif cmd.value in members:
            members.remove(cmd.value)

    def set_firewalld_service_text(self, cmd: FirewalldServiceTextCommand) -> None:
        """Record a simulated service ``--set-short``/``--set-description``."""
        record = self.firewalld_services.get(cmd.service)
        if record is not None:
            if cmd.kind == "short":
                record["short"] = cmd.text
            else:
                record["description"] = cmd.text

    def _firewalld_ipset_store(self, permanent: bool) -> dict[str, FirewalldIpSet]:
        """The ipset record map for one configuration scope."""
        return self.firewalld_permanent_ipsets if permanent else self.firewalld_ipsets

    def manage_firewalld_ipset(self, cmd: FirewalldIpsetCommand) -> None:
        """Record a simulated ``--new-ipset``/``--delete-ipset``.

        Existence is permanent-only; the ``key=value`` creation options
        parse into the record's options map at creation only (an existing
        set keeps its options -- the operation validates the type before
        yielding). A deleted set's runtime copy lingers until
        ``reload_firewalld``.
        """
        if cmd.present:
            if cmd.ipset_name not in self.firewalld_permanent_ipsets:
                options: dict[str, str] = {}
                for token in cmd.options:
                    key, sep, value = token.partition("=")
                    if sep:
                        options[key] = value
                self.firewalld_permanent_ipsets[cmd.ipset_name] = FirewalldIpSet(
                    type=cmd.ipset_type, options=options, entries=[]
                )
        else:
            self.firewalld_permanent_ipsets.pop(cmd.ipset_name, None)

    def manage_firewalld_ipset_entry(self, cmd: FirewalldIpsetEntryCommand) -> None:
        """Record a simulated ipset ``--add-entry``/``--remove-entry`` in one scope."""
        record = self._firewalld_ipset_store(cmd.permanent).get(cmd.ipset_name)
        if record is None:
            return
        if cmd.present:
            if cmd.entry not in record["entries"]:
                record["entries"].append(cmd.entry)
        elif cmd.entry in record["entries"]:
            record["entries"].remove(cmd.entry)

    def reload_firewalld(self, cmd: FirewalldReloadCommand) -> None:
        """Record a simulated reload / complete-reload / runtime-to-permanent.

        reload and complete_reload copy the permanent zone/ipset/policy
        stores over the runtime ones (the simulation models no connection
        state, so the two verbs coincide); the runtime zone records regain
        their ``(active)`` marker from bound interfaces or sources.
        runtime_to_permanent copies the other way, clearing the marker (a
        permanent listing carries none). Records are copied through the
        module's own ``_copy_record`` so the two scopes never share
        mutable lists.
        """
        if cmd.mode == "runtime_to_permanent":
            self.firewalld_permanent_zones = {
                name: {**_copy_record(record), "active": False}  # type: ignore[assignment]
                for name, record in self.firewalld_zones.items()
            }
            self.firewalld_permanent_ipsets = {
                name: _copy_record(record)  # type: ignore[assignment]
                for name, record in self.firewalld_ipsets.items()
            }
            self.firewalld_permanent_policies = {
                name: _copy_record(record)  # type: ignore[assignment]
                for name, record in self.firewalld_policies.items()
            }
        else:
            self.firewalld_zones = {
                name: {
                    **_copy_record(record),
                    "active": bool(record["interfaces"] or record["sources"]),
                }  # type: ignore[assignment]
                for name, record in self.firewalld_permanent_zones.items()
            }
            self.firewalld_ipsets = {
                name: _copy_record(record)  # type: ignore[assignment]
                for name, record in self.firewalld_permanent_ipsets.items()
            }
            self.firewalld_policies = {
                name: _copy_record(record)  # type: ignore[assignment]
                for name, record in self.firewalld_permanent_policies.items()
            }

    def set_ufw_state(self, enabled: bool) -> None:
        """Record a simulated ``ufw --force enable`` / ``ufw disable``.

        The seam models the REPORTED status record: an inactive ufw prints
        only ``Status: inactive``, so disable restores the empty record
        (the real configuration persists in /etc/default/ufw, which the
        simulation does not model). Enable fills any empty field with the
        installation defaults (low logging, deny incoming, allow outgoing,
        disabled routed) a freshly enabled ufw reports; a seeded field is
        kept, so a policy set before enabling survives.
        """
        if enabled:
            self.ufw_status["active"] = True
            if not self.ufw_status["logging"]:
                self.ufw_status["logging"] = "low"
            if not self.ufw_status["default_incoming"]:
                self.ufw_status["default_incoming"] = "deny"
            if not self.ufw_status["default_outgoing"]:
                self.ufw_status["default_outgoing"] = "allow"
            if not self.ufw_status["default_routed"]:
                self.ufw_status["default_routed"] = "disabled"
        else:
            self.ufw_status = UfwStatusInfo(
                active=False,
                logging="",
                default_incoming="",
                default_outgoing="",
                default_routed="",
            )

    def set_ufw_default_policy(self, policy: str, direction: str) -> None:
        """Record a simulated ``ufw default <policy> <direction>``."""
        self.ufw_status[f"default_{direction}"] = policy  # type: ignore[literal-required]

    def set_ufw_logging(self, level: str) -> None:
        """Record a simulated ``ufw logging <level>``.

        ``on`` keeps the current level when already logging (ufw's
        set_loglevel semantics) and reads as ``low`` when off or
        unreadable; a concrete level replaces the word verbatim.
        """
        if level == "on":
            if self.ufw_status["logging"] in ("", "off", "unknown"):
                self.ufw_status["logging"] = "low"
        else:
            self.ufw_status["logging"] = level

    def reset_ufw(self) -> None:
        """Record a simulated ``ufw --force reset``.

        The real command backs up the current rules, deletes every user
        rule and disables the firewall; the post-reset status reads
        inactive, so the seam clears the ruleset and restores the
        inactive/empty record.
        """
        self.ufw_rules = []
        self.ufw_status = UfwStatusInfo(
            active=False,
            logging="",
            default_incoming="",
            default_outgoing="",
            default_routed="",
        )

    def manage_ufw_rule(self, cmd: UfwRuleCommand) -> None:
        """Record a simulated ``ufw [route] allow/deny/reject/limit`` change.

        The add form builds a ``UfwRule`` from the descriptor's identity
        projection (``_command_rule_key`` -- the same projection the
        operation matched against the fact) and appends it, or inserts it
        at ``insert - 1``; a non-v6 add also appends the ``(v6)`` twin ufw
        maintains itself, at the end of the v6 section the numbered
        listing prints. The delete form removes ONE matching row per
        descriptor (the operation yields one per match, so duplicates
        each get their delete) plus its v6 twin for a non-v6 delete; a
        comment-less delete ignores the stored comment, mirroring ufw's
        own delete. Numbers are renumbered after every mutation, as
        ``ufw status numbered`` always reads.
        """
        key = _command_rule_key(cmd)
        v6 = _is_v6(cmd.from_ip or None, cmd.to_ip or None)
        if cmd.present:
            row = UfwRule(number=0, v6=v6, **key)
            if cmd.insert is not None:
                self.ufw_rules.insert(min(cmd.insert - 1, len(self.ufw_rules)), row)
            else:
                self.ufw_rules.append(row)
            if not v6:
                self.ufw_rules.append(UfwRule(number=0, v6=True, **key))
        else:
            commentless = not cmd.comment
            self._remove_ufw_match(key, v6, commentless)
            if not v6:
                self._remove_ufw_match(key, True, commentless)
        for number, row in enumerate(self.ufw_rules, start=1):
            row["number"] = number

    def _remove_ufw_match(
        self, key: dict[str, Any], v6: bool, commentless: bool
    ) -> None:
        """Drop the first row of one family matching a rule key. Pure effect."""
        target = dict(key)
        if commentless:
            target.pop("comment")
        for index, row in enumerate(self.ufw_rules):
            if row["v6"] != v6:
                continue
            row_key = _rule_key(row)
            if commentless:
                row_key.pop("comment")
            if row_key == target:
                del self.ufw_rules[index]
                return

    def _incus_store(
        self,
        resource: Literal["instances", "storage_pools", "networks", "profiles"],
        elevated: bool,
    ) -> dict[str, Any]:
        """Select the login or elevated Incus state store."""
        if elevated:
            return getattr(self, f"elevated_incus_{resource}")
        return getattr(self, f"incus_{resource}")

    def create_incus_storage_pool(
        self, cmd: IncusStorageCreateCommand, elevated: bool = False
    ) -> None:
        """Record a simulated ``incus storage create``."""
        self._incus_store("storage_pools", elevated)[cmd.pool_name] = {
            "name": cmd.pool_name,
            "driver": cmd.driver,
            "status": "Created",
            "state": "Ready",
            "config": dict(cmd.config),
            "locations": [],
            "used_by": [],
        }

    def create_incus_network(
        self, cmd: IncusNetworkCreateCommand, elevated: bool = False
    ) -> None:
        """Record a simulated ``incus network create``."""
        self._incus_store("networks", elevated)[cmd.network_name] = {
            "name": cmd.network_name,
            "type": cmd.network_type,
            "managed": True,
            "status": "Created",
            "state": "Ready",
            "config": dict(cmd.config),
            "locations": [],
            "used_by": [],
        }

    def create_incus_profile(
        self, cmd: IncusProfileCreateCommand, elevated: bool = False
    ) -> None:
        """Record a simulated ``incus profile create``."""
        self._incus_store("profiles", elevated)[cmd.profile_name] = {
            "name": cmd.profile_name,
            "description": "",
            "config": {},
            "devices": {},
            "used_by": [],
        }

    def add_incus_profile_device(
        self, cmd: IncusProfileDeviceAddCommand, elevated: bool = False
    ) -> None:
        """Record a simulated ``incus profile device add``."""
        profile = self._incus_store("profiles", elevated).setdefault(
            cmd.profile_name,
            {
                "name": cmd.profile_name,
                "description": "",
                "config": {},
                "devices": {},
                "used_by": [],
            },
        )
        devices = dict(profile.get("devices") or {})
        devices[cmd.device_name] = {"type": cmd.device_type, **dict(cmd.config)}
        profile["devices"] = devices
        self._refresh_incus_profile(cmd.profile_name, elevated)

    def set_incus_profile_device(
        self, cmd: IncusProfileDeviceSetCommand, elevated: bool = False
    ) -> None:
        """Record a simulated ``incus profile device set``."""
        profile = self._incus_store("profiles", elevated).get(cmd.profile_name)
        if profile is None:
            return
        devices = {
            name: dict(spec) for name, spec in (profile.get("devices") or {}).items()
        }
        if cmd.device_name in devices:
            devices[cmd.device_name][cmd.key] = cmd.value
            profile["devices"] = devices
            self._refresh_incus_profile(cmd.profile_name, elevated)

    def set_incus_config(self, cmd: IncusSetCommand, elevated: bool = False) -> None:
        """Record a simulated ``incus <resource> set`` for config keys."""
        resource = {
            "storage": "storage_pools",
            "network": "networks",
            "profile": "profiles",
            "config": "instances",
        }[cmd.resource]
        entry = self._incus_store(resource, elevated).get(cmd.target)
        if entry is None:
            return
        config = dict(entry.get("config") or {})
        config[cmd.key] = cmd.value
        entry["config"] = config
        if cmd.resource == "profile":
            self._refresh_incus_profile(cmd.target, elevated)
        elif cmd.resource == "config" and "expanded_config" in entry:
            expanded = dict(entry.get("expanded_config") or {})
            expanded[cmd.key] = cmd.value
            entry["expanded_config"] = expanded

    def launch_incus_instance(
        self, cmd: IncusLaunchCommand, elevated: bool = False
    ) -> None:
        """Record a simulated ``incus launch`` as a running instance."""
        self._create_incus_instance(cmd, elevated, status="Running")

    def init_incus_instance(
        self, cmd: IncusInitCommand, elevated: bool = False
    ) -> None:
        """Record a simulated ``incus init`` as a stopped instance."""
        self._create_incus_instance(cmd, elevated, status="Stopped")

    def _create_incus_instance(
        self,
        cmd: IncusLaunchCommand | IncusInitCommand,
        elevated: bool,
        *,
        status: Literal["Running", "Stopped"],
    ) -> None:
        """Build the record shared by launch and stopped init creation."""
        profiles = list(cmd.profiles) or ["default"]
        profile_store = self._incus_store("profiles", elevated)
        expanded_config: dict[str, str] = {}
        expanded_devices: dict[str, dict[str, str]] = {}
        for profile_name in profiles:
            profile = profile_store.get(profile_name)
            if profile is not None:
                expanded_config.update(profile.get("config") or {})
                expanded_devices.update(profile.get("devices") or {})
        expanded_config.update(dict(cmd.config))
        self._incus_store("instances", elevated)[cmd.instance_name] = {
            "name": cmd.instance_name,
            "description": "",
            "status": status,
            "type": "virtual-machine" if cmd.vm else "container",
            "architecture": "x86_64",
            "location": "none",
            "profiles": profiles,
            "config": dict(cmd.config),
            "devices": {},
            "expanded_config": expanded_config,
            "expanded_devices": expanded_devices,
        }

    def set_incus_instance_state(
        self, cmd: IncusStateCommand, elevated: bool = False
    ) -> None:
        """Record a simulated ``incus start`` or ``incus stop``."""
        entry = self._incus_store("instances", elevated).get(cmd.instance_name)
        if entry is not None:
            entry["status"] = "Running" if cmd.action == "start" else "Stopped"

    def _refresh_incus_profile(self, profile_name: str, elevated: bool) -> None:
        """Re-expand instances applying an edited profile."""
        profile = self._incus_store("profiles", elevated).get(profile_name)
        if profile is None:
            return
        for entry in self._incus_store("instances", elevated).values():
            if profile_name not in (entry.get("profiles") or []):
                continue
            expanded_config: dict[str, str] = {}
            expanded_devices: dict[str, dict[str, str]] = {}
            store = self._incus_store("profiles", elevated)
            for name in entry.get("profiles") or []:
                applied = store.get(name)
                if applied is not None:
                    expanded_config.update(applied.get("config") or {})
                    expanded_devices.update(applied.get("devices") or {})
            expanded_config.update(entry.get("config") or {})
            entry["expanded_config"] = expanded_config
            entry["expanded_devices"] = expanded_devices

    def _lxd_instance(self, name: str) -> LxdInstance | None:
        """The stored listing entry for one instance, or None. Pure lookup."""
        return next(
            (entry for entry in self.lxd_instances if entry.get("name") == name), None
        )

    def _lxd_refresh_instance(self, name: str) -> None:
        """Keep every per-instance seam in step with the listing entry.

        Rebuilds the expanded config document (profile inheritance
        merged under the own config/devices, in profile order), syncs
        the fast container row's status and the runtime state
        document's status + snapshots copy. Called after every mutation
        that touches an instance, so no fact ever reads a stale view.
        """
        entry = self._lxd_instance(name)
        if entry is None:
            return
        expanded_config: dict[str, Any] = {}
        expanded_devices: dict[str, Any] = {}
        for profile_name in entry.get("profiles") or []:
            profile = next(
                (p for p in self.lxd_profiles if p.get("name") == profile_name), None
            )
            if profile is not None:
                expanded_config.update(profile.get("config") or {})
                expanded_devices.update(profile.get("devices") or {})
        expanded_config.update(entry.get("config") or {})
        expanded_devices.update(entry.get("devices") or {})
        self.lxd_instance_configs[name] = {
            "name": name,
            "description": entry.get("description", ""),
            "config": dict(entry.get("config") or {}),
            "devices": {
                key: dict(value)
                for key, value in (entry.get("devices") or {}).items()
            },
            "profiles": list(entry.get("profiles") or []),
            "expanded_config": expanded_config,
            "expanded_devices": expanded_devices,
        }
        container = next(
            (c for c in self.lxd_containers if c.get("name") == name), None
        )
        if container is not None:
            container["status"] = entry.get("status", "")
        state = self.lxd_instance_states.get(name)
        if state is not None:
            state["status"] = entry.get("status", "")
            state["snapshots"] = [
                dict(s) for s in self.lxd_instance_snapshots.get(name, [])
            ]

    def launch_lxd_instance(self, cmd: LxdLaunchCommand) -> None:
        """Record a simulated ``lxc launch``: create AND start an instance.

        ``lxd.container``/``lxd.instance``'s create mutation. Fills every
        seam the instance facts read: the full listing entry (status
        Running), the fast container row for a container (a VM never
        appears in ``lxc list --fast``), the expanded config document,
        the runtime state document and an empty snapshot list. The base
        image fingerprint resolves through the simulated image store
        (by fingerprint or alias) and falls back to a deterministic
        sha256 of the reference, recorded as ``volatile.base_image`` the
        way LXD does at launch -- which is what ``lxd.instance``'s
        image-drift report compares against.
        """
        name = cmd.instance
        instance_type = (
            "virtual-machine" if cmd.instance_type == "vm" else "container"
        )
        reference = cmd.image.partition(":")[2] if ":" in cmd.image else cmd.image
        matched = next(
            (
                entry
                for entry in self.lxd_images
                if entry.get("fingerprint") == reference
                or any(
                    alias.get("name") == reference
                    for alias in entry.get("aliases") or []
                )
            ),
            None,
        )
        fingerprint = (
            matched.get("fingerprint")
            if matched is not None
            else hashlib.sha256(cmd.image.encode()).hexdigest()
        )
        config = dict(_config_pairs(cmd.config))
        config["volatile.base_image"] = fingerprint or ""
        devices = {
            device_name: {"type": device_type, **dict(_config_pairs(props))}
            for device_name, device_type, props in cmd.devices
        }
        entry: LxdInstance = {
            "name": name,
            "description": "",
            "status": "Running",
            "type": instance_type,
            "architecture": "x86_64",
            "ephemeral": cmd.ephemeral,
            "profiles": list(cmd.profiles) or ["default"],
            "config": config,
            "devices": devices,
        }
        self.lxd_instances = [
            e for e in self.lxd_instances if e.get("name") != name
        ]
        self.lxd_instances.append(entry)
        if instance_type == "container":
            self.lxd_containers = [
                c for c in self.lxd_containers if c.get("name") != name
            ]
            self.lxd_containers.append(
                {"name": name, "status": "Running", "type": "container"}
            )
        self.lxd_instance_states[name] = {
            "name": name,
            "status": "Running",
            "type": instance_type,
            "pid": len(self.lxd_instances),
        }
        self.lxd_instance_snapshots.setdefault(name, [])
        self._lxd_refresh_instance(name)

    def set_lxd_instance_state(self, cmd: LxdStateCommand) -> None:
        """Record a simulated ``lxc start/stop/restart/pause/resume``.

        Updates the status in every seam that carries one (the listing
        entry, the fast container row, the runtime state document --
        created on first touch when a test seeded only the listing).
        ``restart``/``resume`` read as Running. Stopping an EPHEMERAL
        instance deletes it (LXD's own semantics), cascading through
        ``delete_lxd_instance``. A missing instance is a tolerant no-op:
        the stateless restarted/unfrozen requests never fact-check, and
        the real CLI would fail at apply time.
        """
        status = {
            "start": "Running",
            "stop": "Stopped",
            "restart": "Running",
            "pause": "Frozen",
            "resume": "Running",
        }[cmd.action]
        entry = self._lxd_instance(cmd.instance)
        if entry is None:
            return
        if cmd.action == "stop" and entry.get("ephemeral"):
            self.delete_lxd_instance(
                LxdDeleteCommand(
                    instance=cmd.instance, remote=cmd.remote, project=cmd.project
                )
            )
            return
        entry["status"] = status
        if cmd.instance not in self.lxd_instance_states:
            self.lxd_instance_states[cmd.instance] = {
                "name": cmd.instance,
                "status": status,
                "type": entry.get("type", "container"),
            }
        self._lxd_refresh_instance(cmd.instance)

    def delete_lxd_instance(self, cmd: LxdDeleteCommand) -> None:
        """Record a simulated ``lxc delete <instance>[/snapshot]``.

        The ``instance/snapshot`` name form (``lxd.instance_snapshot``'s
        delete) drops one snapshot and refreshes the state document's
        snapshots copy; a bare instance name cascades through every
        seam: the listing entry, the fast container row, the config and
        state documents, the snapshot list and the instance's own
        storage volumes (type container/virtual-machine) in every pool.
        An absent target is a tolerant no-op.
        """
        name = cmd.instance
        if "/" in name:
            instance, _, snapshot = name.partition("/")
            snapshots = self.lxd_instance_snapshots.get(instance)
            if snapshots is not None:
                self.lxd_instance_snapshots[instance] = [
                    s for s in snapshots if s.get("name") != snapshot
                ]
            self._lxd_refresh_instance(instance)
            return
        self.lxd_instances = [
            e for e in self.lxd_instances if e.get("name") != name
        ]
        self.lxd_containers = [
            c for c in self.lxd_containers if c.get("name") != name
        ]
        self.lxd_instance_configs.pop(name, None)
        self.lxd_instance_states.pop(name, None)
        self.lxd_instance_snapshots.pop(name, None)
        for pool, volumes in self.lxd_storage_volumes.items():
            self.lxd_storage_volumes[pool] = [
                v
                for v in volumes
                if not (
                    v.get("name") == name
                    and v.get("type") in ("container", "virtual-machine")
                )
            ]

    def copy_lxd_instance(self, cmd: LxdCopyCommand) -> None:
        """Record a simulated ``lxc copy``: register the destination.

        The destination inherits the source's config/devices/profiles
        (copied, never shared) and its snapshots unless instance_only;
        a stateless copy reads Stopped, otherwise the source's status
        carries over. The source's instance storage volumes are cloned
        alongside. A missing source or an already-registered destination
        is a tolerant no-op (the operation fact-checks same-daemon
        destinations; the real CLI fails otherwise).
        """
        source = self._lxd_instance(cmd.instance)
        if source is None or self._lxd_instance(cmd.dest_instance) is not None:
            return
        entry: LxdInstance = {
            "name": cmd.dest_instance,
            "description": source.get("description", ""),
            "status": "Stopped" if cmd.stateless else source.get("status", "Stopped"),
            "type": source.get("type", "container"),
            "architecture": source.get("architecture", "x86_64"),
            "ephemeral": False,
            "profiles": list(source.get("profiles") or []),
            "config": dict(source.get("config") or {}),
            "devices": {
                key: dict(value)
                for key, value in (source.get("devices") or {}).items()
            },
        }
        self.lxd_instances.append(entry)
        if entry.get("type") == "container":
            self.lxd_containers.append(
                {
                    "name": cmd.dest_instance,
                    "status": entry.get("status", "Stopped"),
                    "type": "container",
                }
            )
        self.lxd_instance_states[cmd.dest_instance] = {
            "name": cmd.dest_instance,
            "status": entry.get("status", "Stopped"),
            "type": entry.get("type", "container"),
            "pid": len(self.lxd_instances),
        }
        self.lxd_instance_snapshots[cmd.dest_instance] = (
            []
            if cmd.instance_only
            else [dict(s) for s in self.lxd_instance_snapshots.get(cmd.instance, [])]
        )
        for volumes in self.lxd_storage_volumes.values():
            volumes.extend(
                {
                    **v,
                    "name": cmd.dest_instance,
                    "config": dict(v.get("config") or {}),
                }
                for v in list(volumes)
                if v.get("name") == cmd.instance
                and v.get("type") in ("container", "virtual-machine")
            )
        self._lxd_refresh_instance(cmd.dest_instance)

    def _lxd_refresh_profile(self, profile: str) -> None:
        """Re-expand every instance applying one profile.

        A profile's config/devices feed the expanded views of each
        instance that applies it, so a profile edit refreshes those
        instances too -- otherwise ``LxdInstanceConfig`` would report
        the pre-edit inheritance.
        """
        for instance in self.lxd_instances:
            if profile in (instance.get("profiles") or []):
                self._lxd_refresh_instance(instance.get("name", ""))

    def manage_lxd_image(self, cmd: LxdImageCommand) -> None:
        """Record a simulated ``lxc image copy`` / ``lxc image delete``.

        ``lxd.image``'s mutations. Caching registers an entry in
        ``lxd_images`` -- the simulation downloads nothing, so the
        fingerprint is the requested one when it already looks like a
        full SHA-256, else a deterministic sha256 of the source
        reference -- plus the ``--alias`` mapping in both alias views
        (the ``lxd_image_aliases`` listing and the image's own aliases
        array), so ``LxdImages`` and ``LxdImageAliases`` agree. Deleting
        resolves the reference by fingerprint OR alias (the CLI accepts
        both) and drops the image together with every alias targeting
        it. An already-cached fingerprint or an absent reference is a
        tolerant no-op: the operation fact-checks before yielding.
        """
        if not cmd.present:
            target = next(
                (
                    entry
                    for entry in self.lxd_images
                    if entry.get("fingerprint") == cmd.image
                    or any(
                        alias.get("name") == cmd.image
                        for alias in entry.get("aliases") or []
                    )
                ),
                None,
            )
            if target is None:
                return
            fingerprint = target.get("fingerprint")
            self.lxd_images = [
                e for e in self.lxd_images if e.get("fingerprint") != fingerprint
            ]
            self.lxd_image_aliases = [
                a for a in self.lxd_image_aliases if a.get("target") != fingerprint
            ]
            return

        hex_digits = set("0123456789abcdef")
        fingerprint = (
            cmd.image
            if len(cmd.image) == 64 and set(cmd.image) <= hex_digits
            else hashlib.sha256(cmd.source.encode()).hexdigest()
        )
        if any(e.get("fingerprint") == fingerprint for e in self.lxd_images):
            return
        entry: LxdImage = {
            "fingerprint": fingerprint,
            "aliases": [{"name": cmd.alias, "description": ""}] if cmd.alias else [],
            "public": False,
            "cached": True,
            "size": 0,
            "type": "container",
            "properties": {},
            "auto_update": False,
        }
        self.lxd_images.append(entry)
        if cmd.alias:
            self.lxd_image_aliases = [
                a for a in self.lxd_image_aliases if a.get("name") != cmd.alias
            ]
            self.lxd_image_aliases.append(
                {
                    "name": cmd.alias,
                    "target": fingerprint,
                    "type": "image",
                    "description": "",
                }
            )

    def manage_lxd_image_alias(self, cmd: LxdImageAliasCommand) -> None:
        """Record a simulated ``lxc image alias create/delete``.

        ``lxd.image_alias``'s mutations, keeping both alias views in
        step: the ``lxd_image_aliases`` listing and the target image's
        own aliases array in ``lxd_images``. Any same-name mapping is
        dropped first (the CLI's create fails on a taken name, which is
        why a repoint arrives as delete+create); deleting removes the
        mapping only, never the image it targets. A fingerprint no
        cached image carries is tolerated -- the alias listing then
        points at a target ``LxdImages`` does not report, exactly as a
        real daemon allows.
        """
        self.lxd_image_aliases = [
            a for a in self.lxd_image_aliases if a.get("name") != cmd.alias
        ]
        for image in self.lxd_images:
            image["aliases"] = [
                a for a in image.get("aliases") or [] if a.get("name") != cmd.alias
            ]
        if not cmd.present:
            return
        self.lxd_image_aliases.append(
            {
                "name": cmd.alias,
                "target": cmd.fingerprint,
                "type": "image",
                "description": "",
            }
        )
        target = next(
            (
                e
                for e in self.lxd_images
                if e.get("fingerprint") == cmd.fingerprint
            ),
            None,
        )
        if target is not None:
            aliases = list(target.get("aliases") or [])
            aliases.append({"name": cmd.alias, "description": ""})
            target["aliases"] = aliases

    def set_lxd_config(self, cmd: LxdSetCommand) -> None:
        """Record a simulated ``lxc <resource> set|unset <target> <key>``.

        One arm for the five resource families ``LxdSetCommand``
        renders: ``config`` (an instance's OWN keys), ``profile``,
        ``project`` (both the listing entry and the per-project
        configuration document), ``network`` and ``storage`` (the pool
        listing). ``value=None`` is the ``unset`` verb and pops the key.
        An instance or profile edit re-expands the affected instances;
        a missing target is a tolerant no-op -- every operation
        fact-checks existence before yielding a set.
        """
        if cmd.resource == "config":
            instance = self._lxd_instance(cmd.target)
            if instance is None:
                return
            config = dict(instance.get("config") or {})
            if cmd.value is None:
                config.pop(cmd.key, None)
            else:
                config[cmd.key] = cmd.value
            instance["config"] = config
            self._lxd_refresh_instance(cmd.target)
            return

        entries: list[Any]
        if cmd.resource == "profile":
            entries = self.lxd_profiles
        elif cmd.resource == "project":
            entries = self.lxd_projects
        elif cmd.resource == "network":
            entries = self.lxd_networks
        elif cmd.resource == "storage":
            entries = self.lxd_storage_pools
        else:
            raise TypeError(f"unknown lxd set resource: {cmd.resource!r}")
        entry = next((e for e in entries if e.get("name") == cmd.target), None)
        if entry is None:
            return
        config = dict(entry.get("config") or {})
        if cmd.value is None:
            config.pop(cmd.key, None)
        else:
            config[cmd.key] = cmd.value
        entry["config"] = config
        if cmd.resource == "profile":
            self._lxd_refresh_profile(cmd.target)
        elif cmd.resource == "project":
            document = self.lxd_project_configs.get(cmd.target)
            if document is not None:
                document["config"] = dict(config)

    def manage_lxd_device(self, cmd: LxdDeviceCommand) -> None:
        """Record a simulated ``lxc config/profile device add|remove``.

        Attaches a device (``{"type": ..., **props}``) to, or detaches it
        from, an instance's OWN devices or a profile's devices; a drifted
        device arrives as remove+add, which this models exactly. Both
        edits re-expand the affected instances so ``LxdInstanceConfig``
        never reports stale inheritance. A missing target is a tolerant
        no-op.
        """
        entry: Any
        if cmd.resource == "config":
            entry = self._lxd_instance(cmd.target)
        elif cmd.resource == "profile":
            entry = next(
                (p for p in self.lxd_profiles if p.get("name") == cmd.target), None
            )
        else:
            raise TypeError(f"unknown lxd device resource: {cmd.resource!r}")
        if entry is None:
            return
        devices = {key: dict(value) for key, value in (entry.get("devices") or {}).items()}
        if cmd.present:
            devices[cmd.device] = {
                "type": cmd.device_type,
                **dict(_config_pairs(cmd.props)),
            }
        else:
            devices.pop(cmd.device, None)
        entry["devices"] = devices
        if cmd.resource == "config":
            self._lxd_refresh_instance(cmd.target)
        else:
            self._lxd_refresh_profile(cmd.target)

    def assign_lxd_profiles(self, cmd: LxdProfileAssignCommand) -> None:
        """Record a simulated ``lxc profile assign``: replace the list.

        The instance's profile list is replaced wholesale, in the given
        order (profile application order matters in LXD), and the
        expanded config/devices views are recomputed from the new list.
        A missing instance is a tolerant no-op.
        """
        entry = self._lxd_instance(cmd.instance)
        if entry is None:
            return
        entry["profiles"] = list(cmd.profiles)
        self._lxd_refresh_instance(cmd.instance)

    def create_lxd_snapshot(self, cmd: LxdSnapshotCommand) -> None:
        """Record a simulated ``lxc snapshot``: register the snapshot.

        ``lxd.instance_snapshot``'s create mutation. Upserts the entry in
        the instance's snapshot list (the operation only yields for an
        absent name) and refreshes the runtime state document, whose
        ``snapshots`` array ``LxdInstanceSnapshots`` shares. The
        ``stateful`` flag is recorded verbatim -- the simulation keeps no
        snapshot contents, only the metadata the facts report.
        """
        snapshots = self.lxd_instance_snapshots.setdefault(cmd.instance, [])
        entry: LxdSnapshot = {
            "name": cmd.snapshot,
            "stateful": cmd.stateful,
            "description": "",
        }
        self.lxd_instance_snapshots[cmd.instance] = [
            s for s in snapshots if s.get("name") != cmd.snapshot
        ] + [entry]
        self._lxd_refresh_instance(cmd.instance)

    def restore_lxd_snapshot(self, cmd: LxdRestoreCommand) -> None:
        """Record a simulated ``lxc restore``.

        The simulation stores no snapshot contents, so a restore models
        only what the facts can observe: a STATEFUL restore puts the
        instance back Running (the runtime state comes with it), a
        non-stateful one leaves the status alone (the CLI requires the
        instance stopped first). A missing instance is a tolerant no-op:
        ``restore=True`` is stateless and never fact-checks.
        """
        entry = self._lxd_instance(cmd.instance)
        if entry is None:
            return
        if cmd.stateful:
            entry["status"] = "Running"
        self._lxd_refresh_instance(cmd.instance)

    def manage_lxd_network(self, cmd: LxdNetworkCommand) -> None:
        """Record a simulated ``lxc network create/delete``.

        ``lxd.network``'s existence mutations. A create registers a
        MANAGED network with its type, creation-time config and the
        standalone-server ``["none"]`` location; a delete drops the
        entry. Config drift on an existing network arrives separately
        through ``set_lxd_config``. An unmanaged interface is never
        touched here -- the operation refuses it in prepare.
        """
        if not cmd.present:
            self.lxd_networks = [
                n for n in self.lxd_networks if n.get("name") != cmd.network
            ]
            return
        entry: LxdNetwork = {
            "name": cmd.network,
            "type": cmd.network_type,
            "managed": True,
            "status": "Created",
            "config": dict(_config_pairs(cmd.config)),
            "description": "",
            "locations": ["none"],
        }
        self.lxd_networks = [
            n for n in self.lxd_networks if n.get("name") != cmd.network
        ]
        self.lxd_networks.append(entry)

    def cancel_lxd_operation(self, cmd: LxdOperationCancelCommand) -> None:
        """Record a simulated ``lxc operation delete``: prune the id.

        ``lxd.operation``'s cancel mutation. The daemon drops a
        cancelled operation from the listing, so the id disappears from
        ``lxd_operations`` and a following wait succeeds at once. An
        already-pruned id is a tolerant no-op (the operation only yields
        a cancel for a registered one).
        """
        self.lxd_operations = [
            o for o in self.lxd_operations if o.get("id") != cmd.operation_id
        ]

    def finish_lxd_operation(self, cmd: LxdOperationWaitCommand) -> None:
        """Model a simulated operation wait as immediate completion.

        ``execute_command`` intercepts EVERY descriptor, wait commands
        included, so ``LxdOperationWaitCommand.wait`` is never awaited
        on a SimulatedHost: this arm prunes the id instead, which is
        exactly the state the real poll loop waits for (the daemon
        drops finished operations). An in-memory state never changes on
        its own, so an already-absent id -- the common case -- succeeds
        without any mutation, the ``check_wait`` precedent.
        """
        self.lxd_operations = [
            o for o in self.lxd_operations if o.get("id") != cmd.operation_id
        ]

    def manage_lxd_profile(self, cmd: LxdProfileCommand) -> None:
        """Record a simulated ``lxc profile create/delete``.

        ``lxd.profile``'s existence mutations. A create registers an
        EMPTY profile (the CLI's create verb takes no config flags --
        the requested keys and devices arrive afterwards through
        ``set_lxd_config``/``manage_lxd_device``); a delete drops the
        entry. The real CLI refuses to delete a profile instances still
        apply, which the simulation leaves to the operation's caller.
        """
        if not cmd.present:
            self.lxd_profiles = [
                p for p in self.lxd_profiles if p.get("name") != cmd.profile
            ]
            return
        if any(p.get("name") == cmd.profile for p in self.lxd_profiles):
            return
        self.lxd_profiles.append(
            {"name": cmd.profile, "description": "", "config": {}, "devices": {}}
        )

    def manage_lxd_project(self, cmd: LxdProjectCommand) -> None:
        """Record a simulated ``lxc project create/delete``.

        ``lxd.project``'s existence mutations. A create registers the
        listing entry WITH its ``-c`` creation-time config and copies
        the same document into ``lxd_project_configs`` (the two facts
        read the same shape); a delete drops both. Config drift on an
        existing project arrives through ``set_lxd_config``, which keeps
        the two stores in step.
        """
        if not cmd.present:
            self.lxd_projects = [
                p for p in self.lxd_projects if p.get("name") != cmd.project
            ]
            self.lxd_project_configs.pop(cmd.project, None)
            return
        entry: LxdProject = {
            "name": cmd.project,
            "description": "",
            "config": dict(_config_pairs(cmd.config)),
            "used_by": [],
        }
        self.lxd_projects = [
            p for p in self.lxd_projects if p.get("name") != cmd.project
        ]
        self.lxd_projects.append(entry)
        self.lxd_project_configs[cmd.project] = {
            **entry,
            "config": dict(entry["config"]),
            "used_by": list(entry["used_by"]),
        }

    def manage_lxd_storage_pool(self, cmd: LxdStoragePoolCommand) -> None:
        """Record a simulated ``lxc storage create/delete``.

        ``lxd.storage_pool``'s existence mutations. A create registers
        the pool with its driver, creation-time config and the
        standalone-server ``["none"]`` location; a delete drops the pool
        AND its volume list (no pool, no volumes to report). Config
        drift arrives through ``set_lxd_config``; a driver mismatch
        never reaches here -- the operation raises in prepare.
        """
        if not cmd.present:
            self.lxd_storage_pools = [
                p for p in self.lxd_storage_pools if p.get("name") != cmd.pool
            ]
            self.lxd_storage_volumes.pop(cmd.pool, None)
            return
        entry: LxdStoragePool = {
            "name": cmd.pool,
            "driver": cmd.driver,
            "status": "Created",
            "config": dict(_config_pairs(cmd.config)),
            "description": "",
            "locations": ["none"],
        }
        self.lxd_storage_pools = [
            p for p in self.lxd_storage_pools if p.get("name") != cmd.pool
        ]
        self.lxd_storage_pools.append(entry)

    def manage_lxd_storage_volume(self, cmd: LxdStorageVolumeCommand) -> None:
        """Record a simulated ``lxc storage volume create/delete``.

        ``lxd.storage_volume``'s mutations. A create registers a CUSTOM
        filesystem volume (the only user-manageable type) with its
        creation-time config in the pool's list; a delete drops the
        named volume. Instance/image volumes are never created here --
        they appear through ``launch_lxd_instance``/``copy_lxd_instance``
        seeding and are refused by the operation in prepare.
        """
        volumes = self.lxd_storage_volumes.setdefault(cmd.pool, [])
        if not cmd.present:
            self.lxd_storage_volumes[cmd.pool] = [
                v for v in volumes if v.get("name") != cmd.volume
            ]
            return
        entry: LxdStorageVolume = {
            "name": cmd.volume,
            "type": "custom",
            "content_type": "filesystem",
            "config": dict(_config_pairs(cmd.config)),
            "description": "",
            "location": "none",
        }
        self.lxd_storage_volumes[cmd.pool] = [
            v for v in volumes if v.get("name") != cmd.volume
        ] + [entry]

    @staticmethod
    def _podman_store_name(field_name: str, elevated: bool) -> str:
        """Select the login or rootful store for one Podman fact."""
        return f"elevated_{field_name}" if elevated else field_name

    @staticmethod
    def _podman_image_present(images: list[dict[str, Any]], reference: str) -> bool:
        """Match one image reference with the operation's normalization rules."""
        return _image_exists(images, reference)

    @staticmethod
    def _podman_image_is_dangling(image: dict[str, Any]) -> bool:
        """Return Podman's dangling state, with a legacy JSON-shape fallback."""
        dangling = image.get("Dangling")
        if isinstance(dangling, bool):
            return dangling
        return not (
            image.get("Names")
            or image.get("RepoTags")
            or image.get("RepoDigests")
        )

    @staticmethod
    def _podman_options(values: tuple[str, ...]) -> dict[str, str]:
        """Project repeated ``key=value`` CLI options into their JSON mapping."""
        return dict(
            value.split("=", 1) if "=" in value else (value, "")
            for value in values
        )

    def manage_buildx_builder(
        self, cmd: BuildxBuilderCommand, elevated: bool = False
    ) -> None:
        """Apply one simulated Buildx builder lifecycle command."""
        prefix = "elevated_" if elevated else ""
        builders = getattr(self, f"{prefix}buildx_builders")
        if cmd.action == "remove":
            builders.pop(cmd.builder, None)
            if getattr(self, f"{prefix}buildx_active_builder") == cmd.builder:
                setattr(self, f"{prefix}buildx_active_builder", "")
            for row in builders.values():
                row["is_default"] = False
            return
        if cmd.action == "inspect":
            if cmd.builder in builders:
                builders[cmd.builder]["status"] = "running"
            return
        if cmd.action == "use":
            for row in builders.values():
                row["is_default"] = False
            if cmd.builder in builders:
                builders[cmd.builder]["is_default"] = True
                setattr(self, f"{prefix}buildx_active_builder", cmd.builder)
            return
        for row in builders.values():
            row["is_default"] = False
        builders[cmd.builder] = {
            "driver": cmd.driver,
            "status": "running" if cmd.bootstrap else "inactive",
            "platforms": list(cmd.platforms),
            "endpoint": "",
            "is_default": False,
        }

    def build_buildx_images(
        self, cmd: BuildxBuildCommand, elevated: bool = False
    ) -> None:
        """Record tags only when the build loads its result into Docker."""
        if not cmd.load:
            return
        store = "elevated_docker_image_tags" if elevated else "docker_image_tags"
        getattr(self, store).update(cmd.tags)

    def prune_buildx_cache(
        self, cmd: BuildxPruneCommand, elevated: bool = False
    ) -> None:
        """Apply the fact-visible effect of a simulated Buildx cache prune."""
        store = (
            "elevated_buildx_disk_usage" if elevated else "buildx_disk_usage"
        )
        setattr(
            self,
            store,
            {"total": "", "reclaimable": "", "shared": "", "private": ""},
        )

    def manage_podman_container(
        self, cmd: PodmanContainerCommand, elevated: bool = False
    ) -> None:
        """Apply a simulated container lifecycle command to the selected store."""
        store = self._podman_store_name("podman_containers", elevated)
        containers = getattr(self, store)
        if cmd.action in ("start", "stop"):
            for row in containers:
                if cmd.container in (row.get("Names") or []) or str(
                    row.get("Id") or ""
                ).startswith(cmd.container):
                    row["State"] = "running" if cmd.action == "start" else "exited"
                    return
            return
        containers = [
            row
            for row in containers
            if cmd.container not in (row.get("Names") or [])
            and not str(row.get("Id") or "").startswith(cmd.container)
        ]
        if cmd.action != "remove":
            digest = hashlib.sha256(f"{cmd.container}\0{cmd.image}".encode()).hexdigest()
            containers.append(
                {
                    "Id": digest,
                    "Names": [cmd.container],
                    "Image": cmd.image,
                    "ImageID": "",
                    "State": "created",
                    "Labels": self._podman_options(cmd.labels),
                    "Networks": list(cmd.networks),
                    "Ports": list(cmd.ports),
                    "Mounts": list(cmd.mounts),
                }
            )
        setattr(self, store, containers)

    def manage_podman_image(
        self, cmd: PodmanImageCommand, elevated: bool = False
    ) -> None:
        """Apply a simulated image pull/removal to the selected identity store."""
        store = self._podman_store_name("podman_images", elevated)
        images = getattr(self, store)
        if cmd.action == "remove":
            setattr(
                self,
                store,
                [
                    row
                    for row in images
                    if not self._podman_image_present([row], cmd.image)
                ],
            )
            return
        if self._podman_image_present(images, cmd.image):
            return
        reference = _canonical_image_reference(cmd.image)
        digest_reference = _canonical_image_digest_reference(reference)
        is_digest = digest_reference is not None
        digest = hashlib.sha256(cmd.image.encode()).hexdigest()
        images.append(
            {
                "Id": digest,
                "Names": [] if is_digest else [reference],
                "RepoTags": None if is_digest else [reference],
                "RepoDigests": [digest_reference] if digest_reference else [],
                "Digest": "",
                "Containers": 0,
            }
        )
        setattr(self, store, images)

    def build_podman_images(
        self, cmd: PodmanBuildCommand, elevated: bool = False
    ) -> None:
        """Record every tag produced by a simulated Podman build."""
        for tag in cmd.tags:
            self.manage_podman_image(
                PodmanImageCommand(action="pull", image=tag), elevated
            )

    def manage_podman_volume(
        self, cmd: PodmanVolumeCommand, elevated: bool = False
    ) -> None:
        """Apply a simulated volume create/removal to the selected store."""
        store = self._podman_store_name("podman_volumes", elevated)
        volumes = [
            row for row in getattr(self, store) if row.get("Name") != cmd.volume
        ]
        if cmd.action == "create":
            volumes.append(
                {
                    "Name": cmd.volume,
                    "Driver": cmd.driver or "local",
                    "Labels": self._podman_options(cmd.labels),
                    "Options": self._podman_options(cmd.options),
                    "MountCount": 0,
                }
            )
        setattr(self, store, volumes)

    def manage_podman_network(
        self, cmd: PodmanNetworkCommand, elevated: bool = False
    ) -> None:
        """Apply a simulated network create/removal to the selected store."""
        store = self._podman_store_name("podman_networks", elevated)
        networks = [
            row for row in getattr(self, store) if row.get("name") != cmd.network
        ]
        if cmd.action == "create":
            networks.append(
                {
                    "name": cmd.network,
                    "driver": cmd.driver or "bridge",
                    "subnets": [{"subnet": cmd.subnet, "gateway": cmd.gateway}]
                    if cmd.subnet
                    else [],
                    "ipam_options": self._podman_options(cmd.ipam_opts),
                    "labels": self._podman_options(cmd.labels),
                    "options": self._podman_options(cmd.opts),
                }
            )
        setattr(self, store, networks)

    def prune_podman_resources(
        self, cmd: PodmanPruneCommand, elevated: bool = False
    ) -> None:
        """Apply the fact-visible part of a simulated Podman system prune."""
        container_store = self._podman_store_name("podman_containers", elevated)
        image_store = self._podman_store_name("podman_images", elevated)
        volume_store = self._podman_store_name("podman_volumes", elevated)
        setattr(
            self,
            container_store,
            [
                row
                for row in getattr(self, container_store)
                if row.get("State") == "running"
            ],
        )
        setattr(
            self,
            image_store,
            [
                row
                for row in getattr(self, image_store)
                if not (
                    (cmd.all or self._podman_image_is_dangling(row))
                    and not row.get("Containers")
                )
            ],
        )
        if cmd.volumes:
            setattr(
                self,
                volume_store,
                [
                    row
                    for row in getattr(self, volume_store)
                    if row.get("MountCount")
                ],
            )

    def _flatpak_package_store(
        self, method: str
    ) -> dict[str, FlatpakPackageInfo]:
        if method == "system":
            return self.flatpak_package_info
        if method == "user":
            return self.flatpak_user_package_info
        raise ValueError("flatpak method must be 'system' or 'user'")

    def install_flatpak_packages(
        self,
        packages: tuple[str, ...],
        method: str = "system",
    ) -> None:
        """Record a simulated scoped ``flatpak install``.

        Each name gains a ``FlatpakPackageInfo`` entry in the selected
        installation's store -- id set to the application ID, ref and version
        left as the empty strings an offline simulation has no remote metadata
        to fill. The install remote is not modeled. An already-installed name
        keeps its recorded detail, as ``flatpak install`` leaves a present
        application alone.
        """
        store = self._flatpak_package_store(method)
        for package in packages:
            if package in store:
                continue
            store[package] = {
                "id": package,
                "ref": "",
                "version": "",
            }

    def remove_flatpak_packages(
        self,
        packages: tuple[str, ...],
        method: str = "system",
    ) -> None:
        """Record a simulated scoped ``flatpak uninstall``: drop the applications.

        The name's entry leaves only the selected installation's store, so the
        other scope is untouched. An absent name is tolerated (the real command
        would exit non-zero, but the operation's fact check never yields that
        removal).
        """
        store = self._flatpak_package_store(method)
        for package in packages:
            store.pop(package, None)

    def update_flatpak_packages(
        self,
        packages: tuple[str, ...],
        method: str = "system",
    ) -> None:
        """Record a simulated scoped ``flatpak update``.

        The simulation tracks update availability but no candidate version
        metadata, so applying an update leaves the installed identity record
        unchanged and retires the pending-update marker. That retirement is
        what makes a second ``latest`` run a no-op.
        """
        self._flatpak_package_store(method)  # validate the scope
        updates = self.flatpak_updates.get(method)
        if updates is not None:
            updates.difference_update(packages)

    def _resolve_pip_pin(self, name: str, constraint: str) -> str:
        """The version a constrained pip install records for ``name``.

        The simulation has no package-index metadata. When the recorded
        version satisfies the PEP 440 constraint it keeps that concrete
        version; a wildcard otherwise gets a concrete synthetic match. Other
        constraints retain their text because no candidate can be inferred.
        Real pip always resolves a concrete candidate.
        """
        found = self.pip_packages.get(name)
        if found is not None and _requirement_satisfied_by(
            f"{name}{constraint}", found
        ):
            return found
        version = constraint.removeprefix("==")
        if version.endswith(".*"):
            return version.removesuffix(".*") + ".0"
        return version

    def install_pip_packages(self, packages: tuple[str, ...]) -> None:
        """Record a simulated ``pip install``: mark the packages installed.

        ``pip.packages``' install mutation. ``PipForceReinstallCommand``
        routes here too. A named PEP 508 requirement records its name in the
        normalized-name store; a constrained token resolves through
        ``_resolve_pip_pin``. An unpinned name carries no index metadata to
        resolve a version from, so a new name gets the ``""`` placeholder and
        an installed name keeps its recorded version.
        """
        for package in packages:
            requirement = _parse_requirement(package)
            key = _normalize_name(
                requirement.name if requirement else _requirement_name(package)
            )
            constraint = str(requirement.specifier) if requirement else None
            if not constraint and requirement is None:
                pin = _split_pin(package)[1]
                constraint = f"=={pin}" if pin else None
            if not constraint:
                self.pip_packages.setdefault(key, "")
            else:
                self.pip_packages[key] = self._resolve_pip_pin(key, constraint)

    def remove_pip_packages(self, packages: tuple[str, ...]) -> None:
        """Record a simulated ``pip uninstall``: drop the packages.

        The ``present=False`` direction of ``pip.packages``. Each token (which
        the operation feeds bare, normalized on lookup like the fact) pops its
        entry from ``pip_packages``, so ``PipPackages`` no longer reports it. A
        ``==`` pin token -- which only a requirements line or a direct caller
        can bring here, since pip's uninstall rejects it and the operation
        strips it -- drops the name only when the recorded version satisfies
        the pin, using the operation's PEP 440 constraint matcher. An absent
        name is tolerated (the real command would exit non-zero, but the
        operation's fact check never yields that removal).
        """
        for package in packages:
            requirement = _parse_requirement(package)
            key = _normalize_name(
                requirement.name if requirement else _requirement_name(package)
            )
            if requirement is not None and not requirement.specifier:
                self.pip_packages.pop(key, None)
                continue
            found = self.pip_packages.get(key)
            if found is not None and _requirement_satisfied_by(package, found):
                self.pip_packages.pop(key, None)

    def apply_pip_requirements(self, path: str, present: bool) -> None:
        """Record a simulated ``pip install -r`` / ``pip uninstall -r``.

        ``pip.packages``' requirements mutation. The file's text is read from
        the shared ``remote_files`` store, so a ``files.put`` earlier in the
        deploy is visible here; a path the simulation does not hold applies
        nothing -- the real pip would exit non-zero, but the simulated effect
        stays a pure function of seeded content. Each line is one
        requirement: blank lines and ``#`` comments (full-line and trailing)
        are skipped; a pinned line records exactly that version and a bare
        name the ``""`` placeholder (``install_pip_packages`` does both),
        while ``present=False`` drops the line's name. ``-r`` recursion and
        option lines are not modeled.
        """
        data = self.remote_files.get(path)
        if data is None:
            return
        for raw in data.decode("utf-8").splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            if present:
                self.install_pip_packages((line,))
            else:
                self.remove_pip_packages((_requirement_name(line),))

    def create_virtualenv(self, cmd: PipVenvCreateCommand) -> None:
        """Record a simulated ``venv``/``virtualenv`` create.

        ``pip.venv``/``pip.virtualenv``'s create mutation. The freshly built
        virtualenv's own interpreter reports its base interpreter's version,
        so the entry is copied out of ``python_versions`` at the command's
        ``python`` (bare ``python`` when the command named none). An
        unseeded base gets the ``3.12.1`` stand-in -- the simulation tracks
        the *shape* of the state, not real versions (the empty-string
        ``pip_packages`` placeholder precedent), and a test comparing
        versions seeds the base
        interpreter explicitly. Creating over an existing path
        replaces its entry, as ``venv --clear``/recreate would; the shared
        ``pip_packages`` store models one environment whatever the path, so
        a create (or the recreate of a mismatched tree) leaves it untouched.
        """
        base = cmd.python or "python"
        version = self.python_versions.get(base) or {
            "major": 3,
            "minor": 12,
            "micro": 1,
        }
        self.virtualenv_python_versions[cmd.path] = dict(version)

    def remove_virtualenv(self, path: str) -> None:
        """Record a simulated ``rm -rf`` of a virtualenv tree.

        The ``present=False`` direction of ``pip.venv``/``pip.virtualenv``
        and the first half of an interpreter-mismatch recreate. The path's
        entry leaves ``virtualenv_python_versions``, so the
        ``_VirtualenvPython`` probe reports no virtualenv there afterwards.
        An absent path is tolerated (the real ``rm -rf`` exits 0 either
        way).
        """
        self.virtualenv_python_versions.pop(path, None)

    def _resolve_uv_pin(self, name: str, version: str) -> str:
        """The version a pinned uv pip install records for ``name``.

        ``name`` is the request's printed spelling. A literal pin is stored
        verbatim. A *wildcard* pin (``1.16.*``, issue #82) names no concrete
        version, so it resolves from the state the simulation does hold: a
        recorded version the pattern matches (looked up case-insensitively -- the
        shared rule with ``uv.packages``, which lowercases both sides), otherwise
        the pattern verbatim -- which satisfies its own pin on the next pass, the
        convergence a real resolved ``1.16.0`` gives.
        """
        if not _is_uv_version_glob(version):
            return version
        lowered = name.lower()
        for key, found in self.uv_packages.items():
            if key.lower() == lowered and _uv_pin_satisfied_by(version, found):
                return found
        return version

    def install_uv_packages(self, packages: tuple[str, ...]) -> None:
        """Record a simulated ``uv pip install``: mark the packages installed.

        ``uv.packages``' install mutation, the counterpart of
        ``install_pip_packages``. A ``<pkg>==<version>`` pin (split with the
        shared ``_split_pin``) records exactly that version in ``uv_packages``
        (the printed-name -> version store ``Packages`` reads), OVERWRITING any
        version already there -- uv replaces the distribution on a re-pin -- so
        a repeat pinned install is a no-op; a *wildcard* pin resolves through
        ``_resolve_uv_pin`` (issue #82); an unpinned name carries no index
        metadata to resolve a version from, so a new name gets the empty-string
        placeholder (pip's/apk's precedent) and an installed name keeps its
        recorded version. Unlike pip, names are stored verbatim (uv prints the
        canonical name and neither the fact nor ``uv.packages`` normalizes); the
        operation compares case-insensitively, so a request in any case meets
        the stored spelling.
        """
        for package in packages:
            name, version = _split_pin(package)
            if version is None:
                self.uv_packages.setdefault(name, "")
            else:
                self.uv_packages[name] = self._resolve_uv_pin(name, version)

    def remove_uv_packages(self, packages: tuple[str, ...]) -> None:
        """Record a simulated ``uv pip uninstall``: drop the packages.

        The ``present=False`` direction of ``uv.packages``. Each name (which
        the operation feeds bare) pops its entry from ``uv_packages`` case-
        insensitively -- the shared rule with ``uv.packages``, which lowercases
        both sides -- so ``Packages`` no longer reports it. A ``==`` pin token --
        which only a direct caller can bring here, since ``uv pip uninstall``
        rejects it and the operation strips it -- drops the name only when the
        recorded version satisfies the pin, verbatim for a literal pin or by
        ``fnmatch`` for a wildcard one (issue #82), the same comparison the
        operation's presence gate makes. An absent name is tolerated (the real
        command would exit non-zero, but the operation's fact check never yields
        that removal).
        """
        for package in packages:
            name, version = _split_pin(package)
            lowered = name.lower()
            for key in [k for k in self.uv_packages if k.lower() == lowered]:
                found = self.uv_packages[key]
                if version is None or _uv_pin_satisfied_by(version, found):
                    self.uv_packages.pop(key, None)

    def apply_uv_requirements(self, path: str, present: bool) -> None:
        """Record a simulated ``uv pip install -r`` / ``uv pip uninstall -r``.

        ``uv.packages``' requirements mutation, the counterpart of
        ``apply_pip_requirements``. The file's text is read from the shared
        ``remote_files`` store, so a ``files.put`` earlier in the deploy is
        visible here; a path the simulation does not hold applies nothing.
        Each line is one requirement: blank lines and ``#`` comments are
        skipped; a pinned line records exactly that version and a bare name
        the empty-string placeholder, while ``present=False`` drops the line's
        name.
        """
        data = self.remote_files.get(path)
        if data is None:
            return
        for raw in data.decode("utf-8").splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            if present:
                self.install_uv_packages((line,))
            else:
                self.remove_uv_packages((_split_pin(line)[0],))

    def install_uv_python(self, version: str) -> None:
        """Record a simulated ``uv python install``: add a managed interpreter.

        ``uv.pythons``' install mutation. uv downloads a managed build under
        ``uv python dir``, so the entry lands in ``uv_pythons`` keyed by a
        deterministic path under the seeded ``python_dir`` (a fixed stand-in
        when unseeded) and flagged ``managed=True`` -- what the ``Pythons``
        fact's ``managed`` split reports and what ``uv.pythons`` counts as
        installed by default. The requested token is recorded verbatim as the
        version; the operation matches a request against installed versions
        dotted-component-wise (``_version_requested_matches``), so re-material
        ing the same request sees it satisfied and converges.
        """
        base = self.uv_install.get("python_dir") or "~/.local/share/uv/python"
        self.uv_pythons[f"{base}/cpython-{version}/bin/python3"] = {
            "key": f"cpython-{version}",
            "implementation": "cpython",
            "version": version,
            "managed": True,
        }

    def remove_uv_python(self, version: str) -> None:
        """Record a simulated ``uv python uninstall``: drop matching interpreters.

        The ``present=False`` direction of ``uv.pythons``. Every ``uv_pythons``
        entry whose version the request satisfies -- judged with the
        operation's own ``_version_requested_matches`` so a partial ``"3.13"``
        drops every ``3.13.*`` -- leaves the store, mirroring uv uninstalling
        every interpreter matching the request. The simulation only ever
        records managed installs here, but uv would also drop a matching system
        interpreter, so every entry is considered. No matching entry is
        tolerated (the operation's fact check never yields the removal then).
        """
        for path, record in list(self.uv_pythons.items()):
            have = record.get("version", "")
            if have and _version_requested_matches(version, have):
                self.uv_pythons.pop(path, None)

    def install_uv_tool(self, tool: str) -> None:
        """Record a simulated ``uv tool install``: mark the tool installed.

        ``uv.tools``' install mutation. The token is split with the shared
        ``_split_pin`` -- a ``<pkg>==<version>`` pin records exactly that
        version, a bare (or otherwise-specifier) token the ``None`` version a
        versionless ``tool list`` header would report -- keyed verbatim in
        ``uv_tools`` (uv prints the distribution name and neither the fact nor
        the operation normalizes). The entrypoints a fresh tool links are not
        modeled (the simulation tracks presence, not the exposed commands), nor
        is the ``--python``/``--with`` environment the descriptor asked for --
        ``uv tool list`` reports neither, so the operation keys idempotence on
        name and version alone and the mutator binds the same. A *wildcard* pin
        (``ruff==0.*``, issue #82) keeps a recorded version it matches, else
        stores the pattern verbatim -- which satisfies its own pin next pass.
        """
        name, version = _split_pin(tool)
        if version is not None and _is_uv_version_glob(version):
            for key, record in self.uv_tools.items():
                found = record.get("version")
                if (
                    key.lower() == name.lower()
                    and found is not None
                    and _uv_pin_satisfied_by(version, found)
                ):
                    version = found
                    break
        self.uv_tools[name] = {"name": name, "version": version, "entrypoints": []}

    def remove_uv_tool(self, name: str) -> None:
        """Record a simulated ``uv tool uninstall``: drop the tool.

        The ``present=False`` direction of ``uv.tools``. The bare name pops its
        entry from ``uv_tools`` case-insensitively -- the shared rule with
        ``uv.tools``, which lowercases both sides -- so ``Tools`` no longer
        reports it. An absent name is tolerated (the operation's fact check
        never yields that removal).
        """
        lowered = name.lower()
        for key in [key for key in self.uv_tools if key.lower() == lowered]:
            self.uv_tools.pop(key, None)

    def update_uv_shell(self) -> None:
        """Record a simulated ``uv tool update-shell``: put the bin dir on PATH.

        ``uv.tools_update_shell``'s mutation. uv appends its own tool
        executable directory -- the ``Info`` fact's ``tool_bin_dir`` read out
        of the seeded ``uv_install`` store -- to the login environment's
        ``PATH`` (``os_env``), which the operation colon-splits and tests for
        membership, and flags the shell config files as carrying the directory
        (``uv_shell_configured``), which the ``_ToolDirConfigured`` probe
        answers with -- the real uv writes both files and does *not* touch the
        open session's PATH. An unknown ``tool_bin_dir`` (uv not installed, the
        store unseeded) changes nothing; an already-configured directory is not
        duplicated, so a repeat ``uv.tools_update_shell`` converges to a no-op
        on either seam.
        """
        tool_bin_dir = self.uv_install.get("tool_bin_dir")
        if not tool_bin_dir:
            return
        current = self.os_env.get("PATH", "")
        parts = current.split(":") if current else []
        if tool_bin_dir not in parts:
            parts.append(tool_bin_dir)
        self.os_env["PATH"] = ":".join(parts)
        self.uv_shell_configured = True

    def create_uv_venv(self, path: str) -> None:
        """Record a simulated ``uv venv``: mark the path as holding a venv.

        ``uv.venv``'s create mutation, so the uv-local ``_VenvExists`` probe
        (which reads the ``uv_venvs`` set) reports the venv present and a
        repeat ``uv.venv`` is a no-op. The simulation models only that the
        venv exists, not its interpreter or contents.
        """
        self.uv_venvs.add(path)

    def remove_uv_venv(self, path: str) -> None:
        """Record a simulated ``rm -rf`` of a uv venv tree.

        The ``present=False`` direction of ``uv.venv``. The path leaves
        ``uv_venvs`` so ``_VenvExists`` reports no venv there afterwards. An
        absent path is tolerated (the real ``rm -rf`` exits 0 either way).
        """
        self.uv_venvs.discard(path)

    def _resolve_npm_pin(
        self, store: dict[str, str], name: str, version: str
    ) -> str:
        """The version a pinned npm install records for ``name``.

        A literal pin is stored verbatim. A *wildcard* pin (``4.18.*``, issue
        #81) names no concrete version, so it resolves from the state the
        simulation does hold: the recorded version of the name the pattern
        matches (what real npm resolves the range to), otherwise the pattern
        verbatim -- which satisfies its own pin on the next pass. npm keeps
        one version per name, so a match replaces rather than joins a list.
        """
        if not _is_npm_version_glob(version):
            return version
        found = store.get(name)
        if found is not None and _npm_pin_satisfied_by(version, found):
            return found
        return version

    def install_npm_packages(
        self, packages: tuple[str, ...], directory: str | None, prefix: str | None
    ) -> None:
        """Record a simulated ``npm install``: mark the packages installed.

        ``npm.packages``' install mutation, in whichever scope the command
        addressed (``_environment_key`` names it, exactly as the fact's seam
        reads it, so a global install never lands in a project tree). Each
        npm token is split with the library's own ``_npm_split_spec``: a
        ``<pkg>@<version>`` pin records exactly that version in
        ``npm_packages`` -- OVERWRITING any version already there, as npm
        replaces a package on a re-pin, so a repeat pinned install is a
        no-op -- and an unpinned name carries no registry metadata to resolve
        a version from, so it gets the ``""`` placeholder (pip's and apk's
        precedent) while an installed name keeps its recorded version. Names
        are stored verbatim, as npm spells them.
        """
        store = self.npm_packages.setdefault(_environment_key(directory, prefix), {})
        pending = self.npm_outdated.get(_environment_key(directory, prefix), {})
        for package in packages:
            name, version = _npm_split_spec(package)
            if version is None:
                store.setdefault(name, "")
            else:
                store[name] = self._resolve_npm_pin(store, name, version)
                pending.pop(name, None)

    def update_npm_packages(
        self, packages: tuple[str, ...], directory: str | None, prefix: str | None
    ) -> None:
        """Record a simulated ``npm update`` using the pending wanted versions.

        The latest mutation applies the ``wanted`` half of each seeded
        ``npm_outdated`` entry, which is the version npm resolves within the
        manifest's range. Explicitly versioned tokens keep their pin. Updated
        names leave the pending map so a repeat latest request is a no-op; an
        empty package tuple models npm's update-all form.
        """
        scope = _environment_key(directory, prefix)
        store = self.npm_packages.setdefault(scope, {})
        pending = self.npm_outdated.setdefault(scope, {})
        names = (
            tuple(pending)
            if not packages
            else tuple(_npm_split_spec(package)[0] for package in packages)
        )
        for package in packages:
            name, version = _npm_split_spec(package)
            if version is not None:
                store[name] = self._resolve_npm_pin(store, name, version)
        for name in names:
            update = pending.get(name)
            if update is not None:
                store[name] = update[0]
            pending.pop(name, None)

    def remove_npm_packages(
        self, packages: tuple[str, ...], directory: str | None, prefix: str | None
    ) -> None:
        """Record a simulated ``npm uninstall``: drop the packages.

        The ``present=False`` direction of ``npm.packages``. Each token's
        bare name pops its entry from the addressed scope's store, so
        ``NpmPackages`` no longer reports it: the operation emits bare names,
        because npm's own uninstall removes nothing for a ``<pkg>@<version>``
        argument, but every token is split the same way, so a hand-built
        command carrying a version selector still drops the whole package.
        An absent name, or a scope the simulation holds no tree for, is
        tolerated (the real command would exit non-zero, but the operation's
        fact check never yields that removal).
        """
        store = self.npm_packages.get(_environment_key(directory, prefix))
        if store is None:
            return
        pending = self.npm_outdated.get(_environment_key(directory, prefix), {})
        for package in packages:
            name = _npm_split_spec(package)[0]
            store.pop(name, None)
            pending.pop(name, None)

    def install_pnpm_packages(
        self,
        packages: tuple[str, ...],
        directory: str | None,
        elevated: bool = False,
    ) -> None:
        """Record ``pnpm add`` in the addressed package tree.

        Native ``<pkg>@<version>`` tokens replace the recorded version list,
        making a repeat pinned install a no-op. Bare names keep an existing
        version or receive the empty placeholder when no registry version is
        modelled. Elevated writes update only the elevated tree.
        """
        packages_store = self.elevated_pnpm_packages if elevated else self.pnpm_packages
        store = packages_store.setdefault(_pnpm_scope_key(directory), {})
        for package in packages:
            name, version = _pnpm_split_spec(package)
            if version is None:
                store.setdefault(name, [""])
            else:
                store[name] = [version]

    def update_pnpm_packages(
        self,
        packages: tuple[str, ...],
        directory: str | None,
        elevated: bool = False,
    ) -> None:
        """Record ``pnpm update --latest`` without inventing registry versions."""
        packages_store = self.elevated_pnpm_packages if elevated else self.pnpm_packages
        store = packages_store.setdefault(_pnpm_scope_key(directory), {})
        for package in packages:
            store.setdefault(_pnpm_split_spec(package)[0], [""])

    def update_pnpm_project(self, directory: str, elevated: bool = False) -> None:
        """Record ``pnpm update --latest`` for one project and identity.

        Version-pending rows install their ``latest`` version and leave the
        outdated map. Deprecation-only rows remain because updating cannot
        remove a package's deprecated status. The project's installed lockfile
        becomes current, while every other project and identity is untouched.
        """
        packages_store = self.elevated_pnpm_packages if elevated else self.pnpm_packages
        outdated_store = self.elevated_pnpm_outdated if elevated else self.pnpm_outdated
        modules_store = (
            self.elevated_pnpm_modules_up_to_date
            if elevated
            else self.pnpm_modules_up_to_date
        )
        scope = _pnpm_scope_key(directory)
        packages = packages_store.setdefault(scope, {})
        pending = outdated_store.setdefault(directory, {})
        for name, (current, _wanted, latest, _kind, _deprecated) in list(
            pending.items()
        ):
            if current != latest:
                packages[name] = [latest]
                pending.pop(name)
        modules_store[directory] = True

    def remove_pnpm_packages(
        self,
        packages: tuple[str, ...],
        directory: str | None,
        elevated: bool = False,
    ) -> None:
        """Record ``pnpm remove`` by dropping each name from its package tree."""
        packages_store = self.elevated_pnpm_packages if elevated else self.pnpm_packages
        store = packages_store.get(_pnpm_scope_key(directory))
        if store is None:
            return
        for package in packages:
            store.pop(_pnpm_split_spec(package)[0], None)

    def apply_npm_package_json(self, path: str, production: bool = False) -> None:
        """Record a simulated ``npm install`` driven by a package.json.

        ``npm.packages``' ``package_json`` mutation, the counterpart of
        ``apply_pip_requirements``. The manifest's text is read from the
        shared ``remote_files`` store, so a ``files.put`` earlier in the
        deploy is visible here; a path the simulation does not hold, text
        that is not a JSON object, and a manifest with no dependency maps
        apply nothing -- the real npm would exit non-zero, but the simulated
        effect stays a pure function of seeded content. Both ``dependencies``
        and ``devDependencies`` land, since a plain ``npm install`` in a
        project directory installs both. With ``production=True`` only
        ``dependencies`` land, modeling ``npm install --production``. Each
        declared name gets the ``""``
        placeholder: a manifest pins a *range* (``^1.2.3``) and the
        simulation has no registry to resolve it against, so it records that
        the name is installed, not at which version. The scope is the
        manifest's own directory, so a later ``npm.packages`` on that
        directory sees the tree npm built.
        """
        data = self.remote_files.get(path)
        if data is None:
            return
        try:
            manifest = json.loads(data.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            return
        if not isinstance(manifest, dict):
            return
        declared: list[str] = []
        keys = (
            ("dependencies",)
            if production
            else ("dependencies", "devDependencies")
        )
        for key in keys:
            dependencies = manifest.get(key)
            if isinstance(dependencies, dict):
                declared.extend(str(name) for name in dependencies)
        self.install_npm_packages(tuple(declared), posixpath.dirname(path), None)

    def ci_npm_packages(self, directory: str, production: bool = False) -> None:
        """Record ``npm ci`` by rebuilding a project from package-lock.json.

        The lockfile is read from ``remote_files``. Both modern ``packages``
        entries and lockfile v1's top-level ``dependencies`` are understood;
        nested dependencies are excluded because the simulation tracks only
        direct packages. Development entries are omitted with ``production``.
        Rebuilding replaces the project's tree while retaining pending updates
        for packages that remain installed; ``npm ci`` does not make a locked
        package current relative to the registry.
        """
        path = posixpath.join(directory, "package-lock.json")
        data = self.remote_files.get(path)
        if data is None:
            return
        try:
            lock = json.loads(data.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            return
        if not isinstance(lock, dict):
            return
        installed: dict[str, str] = {}
        packages = lock.get("packages")
        if isinstance(packages, dict):
            for location, entry in packages.items():
                if (
                    not location.startswith("node_modules/")
                    or location.count("node_modules/") > 1
                    or not isinstance(entry, dict)
                    or (production and entry.get("dev"))
                ):
                    continue
                relative = location.removeprefix("node_modules/")
                parts = relative.split("/")
                name = "/".join(parts[:2]) if relative.startswith("@") else parts[0]
                version = entry.get("version")
                if name and isinstance(version, str):
                    installed[name] = version
        else:
            dependencies = lock.get("dependencies")
            if isinstance(dependencies, dict):
                for name, entry in dependencies.items():
                    if not isinstance(entry, dict) or (production and entry.get("dev")):
                        continue
                    version = entry.get("version")
                    if isinstance(version, str):
                        installed[str(name)] = version
        scope = _environment_key(directory, None)
        self.npm_packages[scope] = installed
        pending = self.npm_outdated.get(scope, {})
        self.npm_outdated[scope] = {
            name: update for name, update in pending.items() if name in installed
        }

    def _resolve_gem_pin(
        self, store: dict[str, list[str]], name: str, version: str
    ) -> str:
        """The version a pinned gem install records for ``name``.

        A literal pin is stored verbatim. A *wildcard* pin (``13.*``, issue
        #81) names no concrete version, so it resolves from the state the
        simulation does hold: a recorded version of the name the pattern
        matches (what real gem resolves the requirement to), otherwise the
        pattern verbatim -- which satisfies its own pin on the next pass.
        """
        if not _is_gem_version_glob(version):
            return version
        for found in store.get(name) or []:
            if _gem_pin_satisfied_by(version, found):
                return found
        return version

    def install_gem_packages(
        self,
        packages: tuple[str, ...],
        user_install: bool,
        gem_home: str | None,
        gem_path: str | None,
    ) -> None:
        """Record a simulated ``gem install``: mark the gems installed.

        ``gem.packages``' install mutation, in whichever scope the command
        addressed (``_scope_key`` names it, exactly as the fact's seam reads
        it, so a ``--user-install`` never lands in the system store and a
        relocated ``GEM_HOME``/``GEM_PATH`` store stays separate). Each gem
        token is split with the library's own ``_gem_split_spec``: a
        ``<pkg>:<version>`` pin APPENDS that version to the name's list
        (de-duplicated) -- gem keeps every installed version side by side, so
        a re-install of a present version is a no-op while a new version joins
        the others -- and an unpinned name resolves from the shared remote
        catalog's newest seeded version when available, otherwise an absent
        name gets the ``[""]`` placeholder (npm's/pip's precedent) while an
        installed name keeps its recorded versions. Source and build flags do
        not change package identity. Names are stored verbatim, as gem spells
        them.
        """
        store = self.gem_packages.setdefault(
            _scope_key(user_install, gem_home, gem_path), {}
        )
        for package in packages:
            name, version = _gem_split_spec(package)
            versions = store.setdefault(name, [])
            if version is None:
                if not versions:
                    remote = self.gem_remote_versions.get(name) or []
                    versions.append(remote[0] if remote else "")
            else:
                resolved = self._resolve_gem_pin(store, name, version)
                if resolved not in versions:
                    versions.append(resolved)

    def update_gem_packages(
        self,
        packages: tuple[str, ...],
        user_install: bool,
        gem_home: str | None,
        gem_path: str | None,
    ) -> None:
        """Record a legacy ``gem update`` using the newest simulated version."""
        self.gem_packages.setdefault(_scope_key(user_install, gem_home, gem_path), {})
        for package in packages:
            name, version = _gem_split_spec(package)
            version = version or next(
                iter(self.gem_remote_versions.get(name, [])), None
            )
            if version is not None:
                self.install_gem_packages(
                    (f"{name}:{version}",), user_install, gem_home, gem_path
                )

    def remove_gem_packages(
        self,
        names: tuple[str, ...],
        version: str | None,
        user_install: bool,
        gem_home: str | None,
        gem_path: str | None,
    ) -> None:
        """Record a simulated ``gem uninstall``: drop the gems.

        The ``present=False`` direction of ``gem.packages``. The descriptor
        carries bare ``names`` and, for a pinned removal, the whole-command
        ``version`` flag (``gem uninstall`` has no ``name:version`` token, so
        a pinned removal is its own command). A version-less removal models
        gem's ``-a`` (all installed versions): the name's whole entry leaves
        the addressed scope's store. A pinned removal drops every version the
        pin satisfies (a literal pin verbatim, a wildcard pin by ``fnmatch``,
        issue #81), popping the name once no versions remain, so
        ``GemPackages`` no longer reports it. An absent name or version, or a
        scope the simulation holds no tree for, is tolerated (the real command
        would exit non-zero, but the operation's fact check never yields that
        removal).
        """
        store = self.gem_packages.get(_scope_key(user_install, gem_home, gem_path))
        if store is None:
            return
        for name in names:
            if version is None:
                store.pop(name, None)
                continue
            versions = store.get(name)
            if versions is None:
                continue
            # A pinned removal drops every version the pin satisfies --
            # verbatim for a literal pin, every match for a wildcard pin
            # (issue #81), the same ``_pin_satisfied_by`` comparison the
            # operation's presence gate makes.
            versions[:] = [
                found
                for found in versions
                if not _gem_pin_satisfied_by(version, found)
            ]
            if not versions:
                store.pop(name, None)

    def _resolve_go_pin(self, name: str, version: str) -> str:
        """The version a pinned go install records for ``name``.

        A literal pin is stored verbatim. A *wildcard* pin (``v0.9.*``, issue
        #81) names no concrete version, so it resolves from the state the
        simulation does hold: a recorded version of the path the pattern
        matches (what real go resolves the query to), otherwise the pattern
        verbatim -- which satisfies its own pin on the next pass.
        """
        if not _is_go_version_glob(version):
            return version
        for found in self.go_packages.get(name) or []:
            if _go_pin_satisfied_by(version, found):
                return found
        return version

    def install_go_packages(self, packages: tuple[str, ...]) -> None:
        """Record a simulated ``go install``: mark the binaries installed.

        ``go.packages``' install mutation (the ``latest`` re-install batch
        runs through the same descriptor). Each go token is split with the
        library's own ``_go_split_spec``: a ``<path>@<version>`` pin REPLACES
        the path's version list with that one version -- go links a single
        binary per import path and re-links it on a re-pin, so a repeat
        pinned install is a no-op and a version-changing deploy converges
        (npm's overwrite precedent) -- while the special ``@latest`` records
        the seeded registry version when available, making a latest upgrade
        converge on the next fact read. Without registry metadata an absent
        path gets the ``[""]`` placeholder and an installed path keeps its
        recorded version.
        """
        for package in packages:
            name, version = _go_split_spec(package)
            if version is None or version == "latest":
                module = self.go_package_modules.get(name, name)
                available = self.go_latest_versions.get(module)
                if available is not None:
                    self.go_packages[name] = [available]
                else:
                    self.go_packages.setdefault(name, [""])
            else:
                self.go_packages[name] = [self._resolve_go_pin(name, version)]
                # With no separate registry index keyed by import path, the
                # simulation models the package as its own module unless a
                # test seeded explicit owning-module provenance.
                self.go_package_modules.setdefault(name, name)

    def remove_go_packages(self, packages: tuple[str, ...]) -> None:
        """Record a simulated go bin directory ``rm -f``: drop the paths.

        The ``present=False`` direction of ``go.packages``. The descriptor
        carries the import paths, so each path's whole entry leaves
        ``go_packages`` and ``GoPackages`` no longer reports it -- one
        binary, one entry, no per-version selection to model. An absent
        path is tolerated (the real ``rm -f`` exits 0 either way, and the
        operation's fact check never yields that removal anyway).
        """
        for package in packages:
            self.go_packages.pop(package, None)
            self.go_package_modules.pop(package, None)

    def set_go_env(self, assignments: tuple[tuple[str, str], ...]) -> None:
        """Record a simulated ``go env -w``: persist the KEY=VAL pairs.

        ``go.env``'s write mutation. Each pair overwrites the key's entry in
        ``go_env`` (the variable -> value store ``GoEnv`` reads), so a repeat
        set of the same value is a no-op once the fresh per-step fact cache
        sees it.
        """
        for key, value in assignments:
            self.go_env[key] = value

    def unset_go_env(self, keys: tuple[str, ...]) -> None:
        """Record a simulated ``go env -u``: drop the keys.

        ``go.env``'s unset mutation. Each key leaves ``go_env`` so ``GoEnv``
        no longer reports it (an unset value simply has no entry, the same
        shape a never-set variable has). An absent key is tolerated -- the
        operation only yields keys the fact reported non-empty.
        """
        for key in keys:
            self.go_env.pop(key, None)

    def build_go_binary(self, output_path: str) -> None:
        """Record a simulated ``go build``: register the output binary.

        ``go.build``'s mutation. The binary lands in ``go_binaries`` (the
        path -> ``GoBuildInfo`` store ``GoBinaryBuildInfo`` reads) keyed by
        ``output_path``, embedding ``go`` + the current toolchain version from
        the ``go_version`` seam -- the exact ``go_version`` half ``go.build``
        compares for idempotence -- so a repeat build with an unchanged
        toolchain converges. A host with no toolchain records an empty
        version, matching a ``go version -m`` header with no ``go``-prefixed
        field. The module/settings halves stay empty -- the simulation
        compiles no real module.
        """
        version = self.go_version.get("version", "") if self.go_version else ""
        self.go_binaries[output_path] = {
            "go_version": f"go{version}" if version else "",
            "path": "",
            "module_path": "",
            "module_version": "",
            "settings": {},
        }

    def _resolve_cargo_pin(self, name: str, version: str) -> str:
        """The version a pinned cargo install records for ``name``.

        A literal pin is stored verbatim. A *wildcard* pin (``1.16.*``, issue
        #81) names no concrete version, so it resolves from the state the
        simulation does hold: a recorded version of the name the pattern
        matches (what real cargo resolves the glob to), otherwise the pattern
        verbatim -- which satisfies its own pin on the next pass.
        """
        if not _is_cargo_version_glob(version):
            return version
        for found in self.cargo_packages.get(name) or []:
            if _cargo_pin_satisfied_by(version, found):
                return found
        return version

    def install_cargo_packages(
        self, packages: tuple[str, ...], *, use_registry: bool = True
    ) -> None:
        """Record a simulated ``cargo install``: mark the crates installed.

        ``cargo.packages``' install mutation (the ``latest`` re-install batch
        runs through the same descriptor). Each cargo token is split with the
        library's own ``_cargo_split_spec``: a ``<crate>@<version>`` pin
        REPLACES the crate's version list with that one version -- cargo
        re-links a crate's binaries on a re-install at a new version rather
        than keeping two side by side (without ``--force``), so a repeat
        pinned install is a no-op and a version-changing deploy converges
        (npm's overwrite precedent) -- while a bare name carries no registry
        metadata to resolve a version from, so an absent crate gets the
        ``[""]`` placeholder (pip's/apk's/gem's precedent) and an installed
        crate keeps its recorded version. When the simulated registry has an
        available version, a non-git bare install records that version instead,
        which makes the fact-gated ``latest`` upgrade converge across passes. A
        git install never resolves a registry version, so it follows the same
        placeholder/keep-recorded rule even when the registry seam is seeded.
        """
        for package in packages:
            name, version = _cargo_split_spec(package)
            if version is None:
                available = (
                    self.cargo_available_versions.get(name) if use_registry else None
                )
                if available is not None:
                    self.cargo_packages[name] = [available]
                else:
                    self.cargo_packages.setdefault(name, [""])
            else:
                self.cargo_packages[name] = [self._resolve_cargo_pin(name, version)]

    def remove_cargo_packages(self, packages: tuple[str, ...]) -> None:
        """Record a simulated ``cargo uninstall``: drop the crates.

        The ``present=False`` direction of ``cargo.packages``. The descriptor
        carries cargo's tokens, pins included (cargo's package-ID spec
        selects the installed version), so a bare name pops the whole entry
        from ``cargo_packages`` while a ``<crate>@<version>`` token drops only
        that version, popping the name once no versions remain (the
        ``remove_apk_packages`` shape). An absent name/version is tolerated
        (the real command would exit non-zero, but the operation's fact check
        never yields that removal in that case).
        """
        for package in packages:
            name, version = _cargo_split_spec(package)
            if version is None:
                self.cargo_packages.pop(name, None)
                continue
            versions = self.cargo_packages.get(name)
            if versions is None:
                continue
            # A pinned removal drops every version the pin satisfies --
            # verbatim for a literal pin, every match for a wildcard pin
            # (issue #81), the same ``_pin_satisfied_by`` comparison the
            # operation's presence gate makes.
            versions[:] = [
                found
                for found in versions
                if not _cargo_pin_satisfied_by(version, found)
            ]
            if not versions:
                self.cargo_packages.pop(name, None)

    def install_ruff(self, version: str | None, present: bool) -> None:
        """Record Ruff installation, version replacement, or removal.

        An unpinned install uses a deterministic placeholder version and keeps an
        existing executable path; a pinned install records the requested version.
        Removal clears the version, path, diagnostics, and formatting diff because
        none can be observed without the binary.
        """
        if not present:
            self.ruff_version = ""
            self.ruff_path = ""
            self.ruff_check_issues.clear()
            self.ruff_format_diff = ""
            return
        self.ruff_version = version or self.ruff_version or "0.17.2"
        self.ruff_path = self.ruff_path or "/usr/local/bin/ruff"

    def fix_ruff(self, unsafe_fixes: bool) -> None:
        """Remove diagnostics whose fixes the rendered command can apply."""
        self.ruff_check_issues[:] = [
            issue
            for issue in self.ruff_check_issues
            if not _has_applicable_fix(issue, unsafe_fixes)
        ]

    def format_ruff(self) -> None:
        """Record that the simulated formatter made the diff empty."""
        self.ruff_format_diff = ""

    def install_rustup_toolchains(self, toolchains: tuple[str, ...]) -> None:
        """Record a simulated ``rustup toolchain install``: mark them installed.

        ``rustup.toolchains``' install mutation. Each alias gains a
        ``rustup_toolchains`` entry under the qualified name rustup really
        installs (``_qualify_rustup_toolchain``, the triple-qualified key
        ``rustup toolchain list`` prints) flagged non-default -- installing
        a toolchain never steals the default flag, and an installed name
        keeps whatever default state it carries (the ``install_*_packages``
        keep-existing precedent). The store records no profile/component/
        target install detail beyond nothing: ``rustup.targets`` and
        ``rustup.components`` read their own per-toolchain stores, so a
        batch's ``--component``/``--target`` flags seed no rows -- a toolchain
        installs with only its own host triple/components, exactly what an
        unseeded store reads.
        """
        for toolchain in toolchains:
            self.rustup_toolchains.setdefault(
                _qualify_rustup_toolchain(toolchain), False
            )

    def remove_rustup_toolchains(self, toolchains: tuple[str, ...]) -> None:
        """Record a simulated ``rustup toolchain uninstall``: drop them.

        The ``present=False`` direction of ``rustup.toolchains``. The alias
        selects its qualified store key through the operation's own
        ``_toolchain_matches`` rule (``_select_rustup_toolchain``), and the
        name leaves ``rustup_toolchains``; its per-toolchain
        ``rustup_targets``/``rustup_components`` rows go with it -- removing
        the toolchain removes the targets and components installed for it
        (those rows are keyed by the alias the command carries, the
        ``rustup.targets``/``rustup.components`` seam keying). An absent
        name is tolerated (the real command would exit non-zero, but the
        operation's fact check never yields that removal in that case).
        """
        for toolchain in toolchains:
            key = _select_rustup_toolchain(toolchain, self.rustup_toolchains)
            if key is not None:
                self.rustup_toolchains.pop(key, None)
            self.rustup_targets.pop(toolchain, None)
            self.rustup_components.pop(toolchain, None)

    def set_rustup_default(self, toolchain: str) -> None:
        """Record a simulated ``rustup default``: move the default flag.

        ``rustup.toolchains``' default mutation. Exactly one toolchain can be
        the default, so every other flag drops to False before the named one
        rises; the alias selects its qualified store key through the
        operation's own ``_toolchain_matches`` rule
        (``_select_rustup_toolchain``), and naming an uninstalled toolchain
        installs it (qualified) first, as the real command does (it
        downloads and selects the toolchain). The empty
        ``rustup_targets``/``rustup_components`` stores of the freshly named
        toolchain stay absent -- an unlisted key reads [], the host triple's
        targets the real install would bring.
        """
        key = _select_rustup_toolchain(toolchain, self.rustup_toolchains)
        if key is None:
            key = _qualify_rustup_toolchain(toolchain)
        for name in self.rustup_toolchains:
            self.rustup_toolchains[name] = False
        self.rustup_toolchains[key] = True

    def add_rustup_targets(self, targets: tuple[str, ...], toolchain: str | None) -> None:
        """Record a simulated ``rustup target add``: extend the toolchain's list.

        ``rustup.targets``' add mutation. The triple lands in the
        ``rustup_targets`` row keyed by the toolchain (the empty string
        keying the active toolchain, the fact's own rule); an absent row
        starts empty and a repeat add collapses, so a second deploy
        converges. Names stay sorted -- the shape the fact read promises.
        """
        row = self.rustup_targets.setdefault(toolchain or "", [])
        for target in targets:
            if target not in row:
                row.append(target)
        row.sort()

    def remove_rustup_targets(self, targets: tuple[str, ...], toolchain: str | None) -> None:
        """Record a simulated ``rustup target remove``: shrink the list.

        The ``present=False`` direction of ``rustup.targets``. Each named
        triple leaves the toolchain's row; an absent one is tolerated (the
        real command would exit non-zero, but the operation's fact check
        never yields that removal in that case). The row itself stays, empty
        or not -- removing a toolchain's last target does not drop its
        listing row, an unseeded and an emptied row both read [].
        """
        row = self.rustup_targets.get(toolchain or "", [])
        for target in targets:
            if target in row:
                row.remove(target)

    def add_rustup_components(
        self, components: tuple[str, ...], toolchain: str | None
    ) -> None:
        """Record a simulated ``rustup component add``: extend the toolchain's list.

        ``rustup.components``' add mutation, the ``add_rustup_targets``
        shape: the name lands in the ``rustup_components`` row keyed by the
        toolchain (empty string = active), repeats collapse, names stay
        sorted.
        """
        row = self.rustup_components.setdefault(toolchain or "", [])
        for component in components:
            if component not in row:
                row.append(component)
        row.sort()

    def remove_rustup_components(
        self, components: tuple[str, ...], toolchain: str | None
    ) -> None:
        """Record a simulated ``rustup component remove``: shrink the list.

        The ``present=False`` direction of ``rustup.components``, the
        ``remove_rustup_targets`` shape: each named component leaves the
        toolchain's row, an absent one tolerated.
        """
        row = self.rustup_components.get(toolchain or "", [])
        for component in components:
            if component in row:
                row.remove(component)

    def install_snap_packages(self, packages: tuple[str, ...], channel: str) -> None:
        """Record a simulated ``snap install``: mark the snaps installed.

        ``snap.package``'s install mutation. Each name gains a
        ``SnapPackageInfo`` entry in ``snap_package_info`` (the store
        ``SnapPackage`` reads) carrying the channel the command installed on --
        the one field the operation compares -- with the publisher, store id and
        version left as the empty strings an offline simulation has no store
        metadata to fill (apk's ``[""]`` placeholder precedent). An
        already-installed name keeps its recorded detail, as ``snap`` leaves a
        present snap alone.
        """
        for package in packages:
            if package in self.snap_package_info:
                continue
            self.snap_package_info[package] = {
                "name": package,
                "publisher": "",
                "snap_id": "",
                "channel": channel,
                "version": "",
            }

    def remove_snap_packages(self, packages: tuple[str, ...]) -> None:
        """Record a simulated ``snap remove``: drop the snaps.

        The ``present=False`` direction of ``snap.package``. The name's entry
        leaves ``snap_package_info``, so ``SnapPackage`` reports ``None`` for it
        afterwards. An absent name is tolerated (the real command would exit
        non-zero, but the operation's fact check never yields that removal).
        """
        for package in packages:
            self.snap_package_info.pop(package, None)
            self.snap_options.pop(package, None)

    def set_snap_options(self, package: str, options: tuple[str, ...]) -> None:
        """Record a simulated ``snap set -s`` in the namespace's option store."""
        current = self.snap_options.setdefault(package, {})
        for option in options:
            key, value = option.split("=", 1)
            current[key] = value

    def refresh_snap_packages(self, packages: tuple[str, ...], channel: str) -> None:
        """Record a simulated ``snap refresh --channel=<channel>``: switch tracking.

        ``snap.package``'s channel-change mutation. The entry is REPLACED with a
        copy carrying the new ``channel`` -- never mutated in place, so a test's
        seeded ``SnapPackageInfo`` object is never aliased into host state --
        and keeps its recorded publisher, store id and version. An absent name
        is skipped: refreshing an uninstalled snap fails on the real host, and
        the operation only yields names the fact reported installed.
        """
        for package in packages:
            info = self.snap_package_info.get(package)
            if info is None:
                continue
            self.snap_package_info[package] = {**info, "channel": channel}

    def mutate_zfs_dataset(
        self,
        action: str,
        dataset_name: str,
        properties: tuple[tuple[str, str], ...],
        recursive: bool,
        volume_size: str | None,
        *,
        sparse: bool = False,
        origin: str | None = None,
        destroy_dependents: bool = False,
    ) -> None:
        """Apply a ZFS operation's simulated create/clone/set/snap/destroy effect.

        Creation records the type the command implies (volume when ``-V`` is
        present, snapshot for ``@``, otherwise filesystem), then overlays the
        requested properties. Clones inherit their source dataset's type and their
        destination parent's known properties, then record their origin. ``-p``
        records missing parent filesystems, recursive snapshots include existing
        descendant datasets, and recursive destruction removes children plus the
        matching snapshot hierarchy. ``destroy_dependents`` additionally removes
        clones whose origin belongs to the destroyed hierarchy. Properties unknown
        to the simulation are not invented; explicit clone properties overlay the
        known inherited values.
        """
        if action == "destroy":
            names = {dataset_name}
            if recursive or destroy_dependents:
                if "@" in dataset_name:
                    dataset, snapshot = dataset_name.split("@", 1)
                    prefix = dataset + "/"
                    suffix = "@" + snapshot
                    names.update(
                        name
                        for name in self.zfs_datasets
                        if name.startswith(prefix) and name.endswith(suffix)
                    )
                else:
                    prefix = dataset_name + "/"
                    names.update(
                        name
                        for name in self.zfs_datasets
                        if name.startswith((prefix, dataset_name + "@"))
                    )
            if destroy_dependents:
                while True:
                    dependents = {
                        name
                        for name, props in self.zfs_datasets.items()
                        if name not in names
                        and props.get("origin")
                        and any(
                            props["origin"] == candidate
                            or props["origin"].startswith(candidate + "/")
                            or props["origin"].startswith(candidate + "@")
                            for candidate in names
                        )
                    }
                    if not dependents:
                        break
                    names.update(dependents)
            for name in names:
                self.zfs_datasets.pop(name, None)
            return

        if action == "snap" and recursive:
            dataset, snapshot = dataset_name.split("@", 1)
            prefix = dataset + "/"
            targets = [dataset_name]
            targets.extend(
                name + "@" + snapshot
                for name in self.zfs_datasets
                if name.startswith(prefix) and "@" not in name
            )
            for target in targets:
                row = self.zfs_datasets.setdefault(target, {"type": "snapshot"})
                row.update(properties)
            return

        if action in ("create", "clone") and recursive:
            parts = dataset_name.split("/")
            for index in range(1, len(parts)):
                self.zfs_datasets.setdefault(
                    "/".join(parts[:index]), {"type": "filesystem"}
                )

        if action == "clone":
            source_name = origin.split("@", 1)[0] if origin else ""
            source_type = self.zfs_datasets.get(source_name, {}).get(
                "type", "filesystem"
            )
            if source_type not in ("filesystem", "volume"):
                source_type = "filesystem"
            parent_name = dataset_name.rpartition("/")[0]
            inherited = {
                key: value
                for key, value in self.zfs_datasets.get(parent_name, {}).items()
                if key not in {"type", "origin"}
            }
            row = {**inherited, "type": source_type}
            if origin:
                row["origin"] = origin
            self.zfs_datasets[dataset_name] = row
        else:
            dataset_type = (
                "snapshot"
                if action == "snap" or "@" in dataset_name
                else "volume"
                if volume_size is not None
                else "filesystem"
            )
            row = self.zfs_datasets.setdefault(dataset_name, {"type": dataset_type})
        row.update(properties)

    def check_wait(self, cmd: WaitForFactCommand | ComposeUpCheckCommand) -> None:
        """Evaluate a simulated wait once, without polling or sleeping.

        The in-memory state never changes on its own, so there is nothing to
        wait *for*: the condition either already holds -- the wait succeeds
        -- or it never will, and the wait fails at once with the same
        ``WaitTimeoutError`` the real poll loop raises at its deadline. The
        fact's value is read straight from the seam the fact itself would
        read (``execute_command`` is synchronous, so the async ``process``
        cannot be awaited here); a wait on a fact this simulation does not
        model is a hard error, like any unknown descriptor.
        """
        if isinstance(cmd, ComposeUpCheckCommand):
            prefix = "elevated_" if cmd.sudo or cmd.su or cmd.doas else ""
            services = getattr(self, f"{prefix}docker_compose_services")
            value = services.get(
                (cmd.project_directory, cmd.files, cmd.project_name), []
            )
            predicate = ComposeServicesReady(cmd.services, cmd.require_healthy)
            if not predicate(value):
                raise WaitTimeoutError(
                    f"host {self.name}: {cmd} -- condition not met within "
                    f"{cmd.timeout}s (last value: {value!r})"
                )
            return
        if cmd.fact_cls is SystemdServiceState:
            (unit,) = cmd.args
            value = self.services.get(unit)
        elif cmd.fact_cls is Port:
            # The same seam ``Port.process`` reads, with the same
            # nothing-listening record it returns for an unlisted port.
            port, protocol = cmd.args
            value = self.listening_ports.get(
                (protocol, port),
                PortInfo(listening=False, process=None, pid=None),
            )
        elif cmd.fact_cls is HttpEndpoint:
            # The same seam ``HttpEndpoint.process`` reads, with the same
            # no-answer record it returns for an unlisted url.
            (url,) = cmd.args
            value = self.http_endpoints.get(url, HttpEndpointInfo(status=None, body=""))
        elif cmd.fact_cls is TcpEndpoint:
            # The same seam ``TcpEndpoint.process`` reads, with the same
            # not-reachable record it returns for an unlisted endpoint.
            address, port = cmd.args
            value = self.tcp_endpoints.get(
                (address, port), TcpEndpointInfo(reachable=False)
            )
        else:
            raise TypeError(f"unsupported simulated wait fact: {cmd.fact_cls!r}")
        if not cmd.predicate(value):
            raise WaitTimeoutError(
                f"host {self.name}: {cmd} -- condition not met within "
                f"{cmd.timeout}s (last value: {value!r})"
            )


__all__ = ["SimulatedHost", "UnseededShellResult"]
