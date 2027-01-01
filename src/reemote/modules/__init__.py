# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Self-contained module namespaces.

Each subpackage combines the facts and operations of one namespace in a
single source, so ``modules/apk/apk.py`` holds the apk fact classes
(``ApkAutoremovablePackages``, ``ApkExplicitPackages``, ``ApkHeldPackages``,
``ApkInstalledPackages``, ``ApkPackage``, ``ApkRepositories``) beside the
``autoremove``/``hold``/``packages``/``virtual`` operations and the typed
command descriptors they yield,
``modules/apt/apt.py`` holds the apt fact classes (``AptKeys``,
``AptPackages``, ``AptUpgradable``, ``AptAutoremovable``),
``modules/buildx/buildx.py`` holds the ``BuildxAvailable``, ``BuildxBuilders``,
``BuildxActiveBuilder`` and ``BuildxDiskUsage`` facts beside the ``builder``,
``use``, ``prune`` and ``build`` operations and their typed command descriptors,
``modules/caddy/caddy.py`` holds the ``CaddyVersion``, ``CaddyConfig``,
``CaddyConfigValidation``, ``CaddyServiceState`` and ``CaddyServiceEnabled``
facts beside the ``packages``, ``config``, ``validate`` and ``service``
operations and their typed command descriptors,
``modules/cargo/cargo.py`` holds the ``CargoPackages`` (with its
``CargoPackageInfo`` entry type), ``CargoAvailableVersion`` and ``CargoConfig``
facts beside the ``packages`` operation and the
``CargoInstallCommand``/``CargoRemoveCommand`` descriptors it yields,
``modules/core/core.py`` holds the ``Shell`` fact (with its ``ShellResponse``
entry type) that runs one read-only shell command -- optionally behind a
shell-quoted ``env K=V ...`` prefix from its ``env`` mapping -- and returns
its exit status, stdout and stderr,
``modules/crontab/crontab.py`` holds the ``Crontab`` whole-table fact and
its structured ``CrontabEntries`` companion beside the ``crontab``
entry-management operation and the typed command descriptors it yields,
``modules/crowdsec/crowdsec.py`` holds the ``CrowdSecVersion``,
``CrowdSecDecisions``, ``CrowdSecCollections``, ``CrowdSecBouncers``,
``CrowdSecMachines``, ``CrowdSecHubStatus`` and ``CrowdSecAcquisConfigFile`` facts
beside the ``decision``, ``bouncer``, ``machine``, ``collections``, ``collection``,
``hub_upgrade`` and ``acquis_config`` operations and their typed descriptors,
``modules/docker_compose_v2/docker_compose_v2.py`` holds the ``ComposeProjects``,
``ComposeProjectServices``, ``ComposeRenderedConfig`` and ``ComposeVersion``
facts beside the ``compose``, ``pull_or_build``, ``service_exec`` and
``up_check`` operations and their typed command descriptors,
``modules/dnf/dnf.py`` holds the dnf fact classes
(``DnfPackages``, ``DnfRepositories``, ``DnfEnabledModules``,
``DnfDisabledModules``) beside the ``packages`` operation and the typed
command descriptors it yields, ``modules/fail2ban/fail2ban.py`` holds the ``Fail2banJails``,
``Fail2banBannedIps`` and ``Fail2banJailStatus`` facts beside the
``ensure_ip_banned``, ``ensure_ip_unbanned`` and ``reload_config`` operations
and their typed command descriptors,
``modules/files/files.py`` holds
``FileLink``/``FileExists``/``Link``/``SameFile`` beside the
``link``/``file`` operations,
``modules/firewalld/firewalld.py`` holds the ``FirewalldStatus``,
``FirewalldDefaultZone``, ``FirewalldZones``, ``FirewalldServices``,
``FirewalldIpSets`` and ``FirewalldPolicies`` facts beside the ``zone``,
``zone_service``, ``port``, ``interface``, ``source``, ``rich_rule``,
``protocol``, ``icmp_block``, ``icmp_block_inversion``, ``forward``,
``forward_port``, ``masquerade``,
``service``, ``ipset``, ``default_zone``, ``lockdown``, ``panic`` and
``reload`` operations and the typed command descriptors they yield,
``modules/flatpak/flatpak.py`` holds the ``FlatpakPackage`` fact (with its
``FlatpakPackageInfo`` entry type), the ``FlatpakPackages`` and ``FlatpakUpdates``
facts beside the ``packages``/``latest`` operations and the
``FlatpakInstallCommand``/``FlatpakUpdateCommand``/``FlatpakRemoveCommand``
descriptors they yield,
``modules/fluent_bit/fluent_bit.py`` holds the ``FluentBitVersion``,
``FluentBitConfigCheck``, ``FluentBitPlugins`` and ``FluentBitBufferStats`` facts
beside the ``install``, ``configure``, ``pipeline_include`` and ``service``
operations and the ``FluentBitPackageCommand`` descriptor,
``modules/gem/gem.py`` holds the ``GemHome``, ``GemPackages``,
``GemRemoteVersions`` and ``GemUserInstallDir`` facts (the package facts
share their ``GemPackageInfo`` entry type) beside the ``packages`` operation and the
``GemInstallCommand``/``GemUpdateCommand``/``GemRemoveCommand``
descriptors it yields,
``modules/git/git.py`` holds the ``GitBranch``, ``GitConfig``,
``GitHeadDetached``, ``GitIsRepo``, ``GitLocalCommit``,
``GitRemoteBranchCommit``, ``GitRemoteUrl``, ``GitSshKeyConfigured``,
``GitStatus``, ``GitSubmodule``, ``GitTag`` and ``GitTrackingBranch``
facts beside the ``config``, ``repo`` and ``worktree`` operations,
``modules/go/go.py`` holds the ``GoPackages`` fact (with its
``GoPackageInfo`` entry type), the ``GoVersion`` (``GoVersionInfo``),
``GoLatestVersion``, ``GoEnv``, ``GoInstalledSDKs``, ``GoModuleInfo``
(``GoModInfo``) and
``GoBinaryBuildInfo`` (``GoBuildInfo``) facts beside the ``packages``
operation and the ``GoInstallCommand``/``GoRemoveCommand`` descriptors it
yields,
``modules/gpg/gpg.py`` holds the ``GpgKey``, ``GpgKeyrings``, ``GpgKeys``
and ``GpgSecretKeys`` facts,
``modules/hardware/hardware.py`` holds the ``BlockDevices``, ``CpuInfo``,
``Cpus``, ``DiskStats``, ``DmiInfo``, ``Ipv4Addrs``, ``Ipv6Addrs``,
``LsBlk``, ``Memory``, ``NetworkDevices``, ``SmbiosInfo`` and ``SwapEnabled``
facts,
``modules/incus/incus.py`` holds the ``IncusInstances``,
``IncusStoragePools``, ``IncusNetworks`` and ``IncusProfiles`` JSON facts
beside the ``ensure_storage_pool``, ``ensure_network``, ``ensure_profile``
and ``ensure_instance`` operations and their typed command descriptors,
``modules/iptables/iptables.py`` holds the ``IptablesChains``,
``IptablesRules``, ``IptablesRulesOrdered``, ``IptablesTables``,
``IptablesVersion``, ``IptablesModules``, ``IpSets`` and
``IptablesPersistence`` facts (each with an ``Ip6tables`` IPv6 sibling
where applicable) beside the ``chain``, ``policy``, ``rule``, ``flush``,
``zero``, ``save``, ``restore`` and ``ipset`` operations and the typed
command descriptors they yield,
``modules/lxc/lxc.py`` holds the ``LxcContainers``, ``LxcContainerInfo``,
``LxcTemplates``, ``LxcConfig``, ``LxcConfigFile``, ``LxcConfigPath`` and
``LxcSnapshots`` facts beside the ``container``, ``state``, ``config``,
``attach`` and ``snapshot`` operations and their typed command descriptors,
``modules/lxd/lxd.py`` holds the ``LxdContainers``, ``LxdImages``,
``LxdImageAliases``, ``LxdInstances``, ``LxdInstanceConfig``,
``LxdInstanceState``, ``LxdInstanceSnapshots``, ``LxdNetworks``,
``LxdStoragePools``, ``LxdStorageVolumes``, ``LxdProfiles``,
``LxdProjects``, ``LxdProjectConfig``, ``LxdServerInfo``,
``LxdServerResources`` and ``LxdOperations`` facts beside the
``container``, ``instance``, ``instance_state``, ``instance_config``,
``instance_snapshot``, ``instance_copy``, ``image``, ``image_alias``,
``project``, ``network``, ``storage_pool``, ``storage_volume``,
``profile`` and ``operation`` operations and the typed command
descriptors they yield,
``modules/logrotate/logrotate.py`` holds the ``LogrotateVersion``,
``LogrotateConfig`` and ``LogrotateStatus`` facts beside the ``rule``,
``validate``, ``rotate`` and ``service`` operations and their typed command
descriptors,
``modules/mysql/mysql.py`` holds the ``MysqlBinaryLogs``, ``MysqlColumns``,
``MysqlConnections``, ``MysqlDatabases``, ``MysqlEngines``,
``MysqlIndexes``, ``MysqlPlugins``, ``MysqlReplication``, ``MysqlStatus``,
``MysqlTables``, ``MysqlUserGrants``, ``MysqlUsers`` and ``MysqlVariables``
facts beside the ``database``, ``dump``, ``index``, ``kill``, ``load``,
``optimize``, ``plugin``, ``privileges``, ``replica``, ``role``, ``sql``,
``table``, ``user`` and ``variable`` operations and the typed command
descriptors they yield,
``modules/netplan/netplan.py`` holds the ``NetplanConfig`` (merged YAML text),
``NetplanRenderer``, ``NetplanFiles`` and ``NetplanFile`` facts beside the
``config``, ``absent`` and ``apply`` operations and the typed command
descriptors they yield,
``modules/npm/npm.py`` holds the ``NpmPackages`` and ``NpmOutdated``
facts (with their ``NpmPackageInfo``/``NpmOutdatedInfo`` entry types) beside
the ``packages`` operation and the ``NpmInstallCommand``/
``NpmUpdateCommand``/``NpmRemoveCommand``/``NpmPackageJsonCommand``/
``NpmCiCommand`` descriptors it yields,
``modules/nftables/nftables.py`` holds the ``NftablesRuleset``,
``NftablesTables``, ``NftablesChains``, ``NftablesSets`` and ``NftablesRules``
JSON facts beside the ``table``, ``chain``, ``set``, ``set_elements``, ``rule``
and ``ruleset`` operations and their typed command descriptors,
``modules/openrc/openrc.py`` holds the ``OpenrcEnabled``,
``OpenrcRunlevels``, ``OpenrcServices``, ``OpenrcStatus`` and
``OpenrcVersion`` facts beside the ``service``, ``runlevel`` and
``custom_runlevel`` operations and the typed command descriptors they
yield,
``modules/pam_u2f/pam_u2f.py`` holds the ``PamU2fInstalled``, ``PamU2fConfig``,
``PamU2fMappings`` and ``PamServiceU2fRule`` facts beside the
``install_pam_u2f``, ``configure_pam_u2f``, ``sync_u2f_mappings`` and
``enable_pam_u2f_service`` operations and their typed command descriptors,
``modules/pip/pip.py`` holds the ``PipPackages`` fact (with its
``PipPackageInfo`` entry type) beside the ``packages``, ``virtualenv`` and
``venv`` operations and the
``PipInstallCommand``/``PipUpgradeCommand``/``PipForceReinstallCommand``/
``PipRemoveCommand``/
``PipRequirementsCommand``/``PipVenvCreateCommand``/``PipVenvRemoveCommand``
descriptors they yield,
``modules/pnpm/pnpm.py`` holds the ``PnpmPackages`` fact (with its
``PnpmPackageInfo`` entry type), ``PnpmOutdated`` (with ``PnpmOutdatedInfo``),
``PnpmModulesUpToDate`` and ``PnpmVersion``,
``modules/podman/podman.py`` holds the ``PodmanSystemInfo``, ``PodmanPs``,
``PodmanImages``, ``PodmanVolumes``, ``PodmanPods``, ``PodmanQuadlets`` and
``PodmanNetworks`` JSON facts beside the ``container``, ``image``,
``build``, ``volume``, ``network``, ``prune``, ``compose`` and
``container_exec`` operations and their typed command descriptors,
``modules/qm/qm.py`` holds the cluster-wide ``QemuVms`` (with its ``QemuVm``
entry type) and ``QemuLocalNode`` facts, the ``QemuVmStatus``, ``QemuVmConfig``,
``QemuVmLock``, ``QemuVmSnapshots`` and ``QemuNextVmId`` facts beside the
``vm``, ``clone``, ``state``, ``suspend``,
``wait``, ``unlock``, ``config``, ``disk``, ``snapshot``, ``rollback``,
``template`` and ``cloudinit`` operations for Proxmox VE guests on the node's own
``qm`` and ``pvesh`` tools and the ``QemuCommand`` descriptor they yield,
``modules/quadlet/quadlet.py`` holds the ``QuadletGeneratorPath``, ``QuadletUnits``,
``QuadletGeneratedUnits``, ``QuadletLint`` and ``UserLingerEnabled`` facts beside
the ``unit``, ``directory``, ``validate``, ``service`` and ``prune`` operations
for Podman Quadlet systemd-generator units and their typed command descriptors,
``modules/postgresql/postgresql.py`` holds the ``PostgresqlConnections``,
``PostgresqlDatabases``, ``PostgresqlExtensions``, ``PostgresqlIndexes``,
``PostgresqlPrivileges``, ``PostgresqlPublications``,
``PostgresqlReplication``, ``PostgresqlRoleMemberships``,
``PostgresqlRoles``, ``PostgresqlSchemas``, ``PostgresqlSettings``,
``PostgresqlSubscriptions``, ``PostgresqlTables`` and
``PostgresqlTablespaces`` facts beside the ``database``, ``role``,
``sql``, ``dump``, ``load``, ``privilege``, ``membership``, ``schema``,
``extension``, ``index``, ``setting``, ``tablespace``, ``publication``
and ``subscription`` operations and the typed command descriptors they
yield,
``modules/ruff/ruff.py`` holds the ``RuffVersion``, ``RuffPath``,
``RuffCheckIssues`` and ``RuffFormatDiff`` facts beside the ``installed``,
``config``, ``fix``, ``format`` and ``check`` operations and their typed command
descriptors,
``modules/rustup/rustup.py`` holds the ``RustupToolchains`` (with its
``RustupToolchainInfo`` entry type), ``RustupDefaultToolchain``,
``RustupTargets`` and ``RustupComponents`` facts,
``modules/selinux/selinux.py`` holds the ``SEBoolean``, ``Booleans``,
``FileContext``, ``FileContextMapping``, ``SEPorts``, ``SEPort``, ``Mode``,
``KernelEnabled``, ``SELogin``, ``SEUser``, ``Modules``, ``PermissiveDomains``
and ``SelinuxConfigFile`` facts beside the ``boolean``, ``file_context``,
``file_context_mapping``, ``port``, ``mode``, ``kernel_enabled``, ``login``,
``module``, ``permissive_domain``, ``restorecon``, ``autorelabel`` and
``config`` operations and the typed command descriptors they yield,
``modules/step_ca/step_ca.py`` holds the ``StepCaVersion``, ``StepCliVersion``,
``StepCaInitialized``, ``StepCaConfig`` and ``StepCaCertInfo`` facts beside the
``ensure_user``, ``install_binaries``, ``ensure_directories``, ``initialize_ca``,
``configure_service`` and ``ensure_provisioner`` operations and their typed
command descriptors,
``modules/systemd/systemd.py`` holds the ``SystemdServiceState``,
``SystemdServiceEnabled``, ``SystemdStatus``, ``SystemdEnabled``,
``SystemdUnitProperties``, ``SystemdUnitStatus``, ``SystemdFailedUnits``,
``SystemdTimers``,
``SystemdUnitFiles``, ``SystemdVersion``, ``SystemdSystemState`` and
``SystemdDependencies`` facts beside the ``service``, ``daemon_reload``,
``mask``, ``reset_failed``, ``dropin``, ``tmpfiles``, ``sysusers``,
``preset`` and ``timer`` operations and the typed command descriptors they
yield,
``modules/systemd_journald/systemd_journald.py`` holds the ``JournaldConfig``,
``JournaldDiskUsage``, ``JournaldStorageMode`` and ``JournaldVerifyStatus``
facts beside the ``config``, ``persistent``, ``vacuum``, ``rotate`` and
``flush`` operations and their typed command descriptors,
``modules/systemd_networkd/systemd_networkd.py`` holds the ``NetworkdUnits``,
``NetworkdUnitFile``, ``NetworkdLinks`` (with its ``NetworkdUnitInfo`` and
``NetworkdLinkInfo`` entry types) and ``NetworkdConfig`` facts beside the
``network_unit``, ``link_state``, ``reconfigure_links`` and ``reload``
operations and their typed command descriptors,
``modules/sysctl/sysctl.py`` holds the ``Sysctl``, ``SysctlFile`` and
``SysctlFiles`` facts beside the ``setting`` and ``conf`` operations and
the typed command descriptors they yield,
``modules/sysctl_d/sysctl_d.py`` holds the ``SysctlDropInFiles``,
``SysctlDropInConfig`` and ``SysctlEffective`` facts beside the ``file``,
``setting``, ``reload`` and ``prune`` operations and their typed command
descriptors,
``modules/tailscale/tailscale.py`` holds the ``TailscaleStatus``,
``TailscaleIPs``, ``TailscalePrefs`` and ``TailscalePeerCount`` facts beside the
``ensure_authenticated``, ``configure_node``, ``ensure_connection_state`` and
``configure_ip_forwarding`` operations and their typed command descriptors,
``modules/ufw/ufw.py`` holds the ``UfwStatus``, ``UfwRules`` and
``UfwApplications`` facts beside the ``state``, ``default_policy``,
``rule``, ``logging`` and ``reset`` operations and the typed command
descriptors they yield,
``modules/uv/uv.py`` holds the ``Info`` fact (with its ``InstallInfo``
record), the ``Packages`` fact (with its ``PackageInfo`` entry type) -- the
port of pyinfra's ``uv.UvPipPackages`` -- and the ``Pythons``,
``AvailablePythons`` and ``Tools`` facts (with ``PythonInfo``,
``AvailablePythonInfo`` and ``ToolInfo``), which together consolidate
pyinfra's scattered ``UvVersion``/``UvToolDir``/``UvPythonDir``/``UvTools``
and installed-Pythons family, beside the six pyinfra operations
(``packages``, ``pythons``, ``tools``, ``tools_upgrade_all``,
``tools_update_shell`` and ``venv``) and their ``Uv*Command`` descriptors,
``modules/wireguard/wireguard.py`` holds the ``WireguardInterfaces``,
``WireguardPublicKey``, ``WireguardPeers``, ``WireguardServiceState`` and
``WireguardConfig`` facts beside the ``install_wireguard``, ``ensure_keypair``,
``configure_interface``, ``sync_peers`` and ``manage_service`` operations and
the typed command descriptors they yield,
``modules/zfs/zfs.py`` holds the ``ZfsPools``, ``ZfsDatasets``,
``ZfsFilesystems``, ``ZfsSnapshots`` and ``ZfsVolumes`` facts beside the
``dataset``, ``snapshot``, ``volume`` and ``filesystem`` operations and the
``ZfsDatasetCommand``/``ZfsSnapshotCommand`` descriptors they yield,
``modules/snap/snap.py`` holds the ``SnapPackage`` fact (with its
``SnapPackageInfo`` entry type), the ``SnapPackages`` name list and the
``SnapOptions`` configuration fact beside the ``package`` and ``options``
operations and their typed command descriptors, and
``modules/server/server.py`` holds the ``wait_service`` operation (which
polls the relocated ``systemd.SystemdServiceState`` fact). The subpackages
are re-exported here, so a deploy can keep writing
``from reemote.modules import apk, apt, buildx, caddy, cargo, core, crowdsec, crontab, dnf, docker_compose_v2, fail2ban, files, firewalld, flatpak, fluent_bit, gem, git, go, gpg, hardware, incus, iptables, logrotate, lxc, lxd, mysql, netplan, nftables, npm, openrc, pam_u2f, pip, pnpm, podman, postgresql, qm, quadlet, ruff, rustup, selinux, snap, step_ca, sysctl, sysctl_d, systemd, systemd_journald, systemd_networkd, tailscale, ufw, uv, wireguard, zfs, server``
and read ``apk.ApkInstalledPackages`` / ``apt.AptKeys`` / ``buildx.BuildxBuilders`` / ``buildx.builder`` / ``caddy.CaddyVersion`` / ``caddy.config`` / ``cargo.CargoPackages`` / ``cargo.CargoAvailableVersion`` / ``cargo.packages`` / ``core.Shell`` / ``crowdsec.CrowdSecVersion`` / ``docker_compose_v2.ComposeProjects`` / ``docker_compose_v2.compose`` / ``fail2ban.Fail2banJails`` / ``fluent_bit.FluentBitVersion`` / ``fluent_bit.configure`` / ``lxc.LxcContainers`` / ``pam_u2f.PamU2fInstalled`` / ``ruff.RuffVersion`` / ``ruff.installed`` / ``sysctl_d.SysctlDropInConfig`` / ``systemd_journald.JournaldConfig`` / ``dnf.packages`` /
``files.link`` / ``firewalld.FirewalldZones`` / ``gem.GemPackages`` / ``gem.GemRemoteVersions`` / ``git.GitBranch`` / ``go.GoPackages`` / ``gpg.GpgKeys`` / ``hardware.BlockDevices`` /
``iptables.IptablesChains`` / ``incus.IncusInstances`` / ``incus.ensure_instance`` / ``logrotate.LogrotateConfig`` / ``logrotate.rule`` / ``lxd.LxdInstances`` / ``mysql.MysqlDatabases`` / ``netplan.NetplanConfig`` / ``netplan.config`` / ``nftables.NftablesRuleset`` / ``npm.NpmPackages`` / ``npm.NpmOutdated`` / ``openrc.OpenrcStatus`` / ``pnpm.PnpmOutdated`` / ``pnpm.update`` / ``postgresql.PostgresqlRoles`` / ``qm.QemuVms`` / ``qm.QemuLocalNode`` / ``qm.disk`` / ``rustup.RustupToolchains`` /
``selinux.Mode`` / ``sysctl.setting`` / ``systemd.service`` / ``systemd_networkd.network_unit`` / ``ufw.UfwRules`` / ``uv.Info`` / ``uv.Packages`` / ``uv.Pythons`` / ``uv.AvailablePythons`` / ``uv.Tools`` / ``uv.packages`` / ``uv.tools`` / ``uv.venv`` / ``wireguard.WireguardInterfaces`` / ``wireguard.configure_interface`` / ``zfs.ZfsPools`` / ``zfs.dataset`` / ``server.wait_service``.
"""

from . import (
    apk,
    apt,
    buildx,
    caddy,
    cargo,
    core,
    crontab,
    crowdsec,
    dnf,
    docker_compose_v2,
    fail2ban,
    files,
    firewalld,
    flatpak,
    fluent_bit,
    gem,
    git,
    go,
    gpg,
    hardware,
    incus,
    iptables,
    logrotate,
    lxc,
    lxd,
    mysql,
    netplan,
    nftables,
    npm,
    openrc,
    pam_u2f,
    pip,
    pnpm,
    podman,
    postgresql,
    qm,
    quadlet,
    ruff,
    rustup,
    selinux,
    server,
    snap,
    step_ca,
    sysctl,
    sysctl_d,
    systemd,
    systemd_journald,
    systemd_networkd,
    tailscale,
    ufw,
    uv,
    wireguard,
    zfs,
)

__all__ = [
    "apk",
    "apt",
    "buildx",
    "caddy",
    "cargo",
    "core",
    "crontab",
    "crowdsec",
    "dnf",
    "docker_compose_v2",
    "fail2ban",
    "files",
    "firewalld",
    "flatpak",
    "fluent_bit",
    "gem",
    "git",
    "go",
    "gpg",
    "hardware",
    "incus",
    "iptables",
    "logrotate",
    "lxc",
    "lxd",
    "mysql",
    "netplan",
    "nftables",
    "npm",
    "openrc",
    "pam_u2f",
    "pip",
    "pnpm",
    "podman",
    "postgresql",
    "qm",
    "quadlet",
    "ruff",
    "rustup",
    "selinux",
    "server",
    "snap",
    "step_ca",
    "sysctl",
    "sysctl_d",
    "systemd",
    "systemd_journald",
    "systemd_networkd",
    "tailscale",
    "ufw",
    "uv",
    "wireguard",
    "zfs",
]
