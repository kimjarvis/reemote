# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Migrated Ansible roles as first-class ``reemote`` library citizens (§17).

A role here is a factory that returns a resumable deploy generator, reached
through this package rather than the top level::

    from reemote.roles import ApacheVars, apache

    report, hosts = await run_waves(inventory, apache(v))

Each role module ships a pydantic ``<Role>Vars`` model, the deploy factory
``<role>(v: VarsSet[<Role>Vars]) -> Deploy``, and -- only where another role
consumes them -- an outputs dataclass (§17.2). This ``__init__`` re-exports
those public names explicitly. It is **never** star-imported into
``reemote/__init__.py``: a role name would otherwise shadow a module namespace.

The collisions are handled deliberately. Sixteen role names -- ``caddy``,
``fail2ban``, ``git``, ``go``, ``logrotate``, ``netplan``, ``pip``,
``postgresql``, ``rustup``, ``step_ca``, ``systemd``, ``systemd_journald``,
``systemd_networkd``, ``tailscale``, ``wireguard`` and ``zfs`` -- already name
operation-module namespaces re-exported at the top level, so roles live only under
``reemote.roles`` and the top-level names stay the module namespaces; inside
``roles/postgresql.py`` the module is aliased
(``from reemote.modules import postgresql as pg``), as it is in
``roles/rustup.py`` (``from ..modules import rustup as rustup_mod``).
``tests/roles/test_exports.py`` pins both facts.

The template-rendering roles (``apache``, ``caddy``, ``datadog``, ``elasticsearch``,
``elasticsearch_curator``, ``firewall``, ``fluentd``, ``gitlab``, ``haproxy``,
``kibana``, ``kubernetes``, ``logrotate``, ``logstash``, ``memcached``, ``minio``,
``munin_node``, ``netplan``, ``nginx``, ``ntp``, ``passenger``, ``postgresql``,
``redis``, ``supervisor``, ``systemd``, ``varnish``, ``zabbix_agent``) import
jinja2 and PyYAML only through :mod:`reemote.roles._render`, the single import
site for them, which needs the ``reemote[templates]`` extra (§17.4). Nothing in
this package pulls that module in at import time, so ``import reemote.roles``
stays clean without the extra.
``php`` renders its four templates as plain f-strings, so it never needs the
extra even though it templates files -- and ``php_xdebug`` inherits that, since
its one template is pure substitution too. ``nfs`` builds ``/etc/exports`` with
a Python join, the same no-extra case, as does ``security``, whose four config
files are f-string renders and fixpoint text transforms.

Public names are added here as each role is migrated (T4-T17): append a
``from .<role> import (...)`` block and extend ``__all__`` to match that
module's own ``__all__``. ``tests/roles/test_exports.py`` asserts ``__all__``
stays in lockstep with the role modules on disk.
"""

from .apache import ApacheOutputs, ApacheVars, apache
from .apache_php_fpm import ApachePhpFpmVars, apache_php_fpm
from .aws_inspector import AwsInspectorVars, aws_inspector
from .backup import BackupVars, backup
from .caddy import CaddyVars, caddy
from .certbot import Cert, CertbotVars, certbot
from .clamav import ClamavVars, ConfigChange, clamav
from .composer import ComposerVars, composer
from .containerd import ContainerdVars, containerd
from .daemonize import DaemonizeVars, daemonize
from .datadog import DatadogVars, datadog
from .docker import DockerVars, docker
from .dotfiles import DotfilesPlan, DotfilesVars, dotfiles, dotfiles_plan
from .drush import DrushVars, drush
from .elasticsearch import ElasticsearchVars, elasticsearch
from .elasticsearch_curator import (
    CuratorCronJob,
    ElasticsearchCuratorVars,
    elasticsearch_curator,
)
from .exim import EximVars, exim
from .fail2ban import ActionSetting, Fail2banVars, IniSetting, fail2ban
from .firewall import FirewallVars, ForwardedPort, firewall
from .fluentd import FluentdVars, fluentd
from .git import GitVars, git
from .github_users import GithubUserSpec, GithubUsersVars, github_users
from .gitlab import GitlabVars, gitlab
from .glusterfs import GlusterfsVars, glusterfs
from .go import GoVars, go
from .haproxy import HaproxyVars, haproxy
from .helm import HelmChecksum, HelmVars, helm
from .hosts import HostsEntry, HostsVars, hosts
from .htpasswd import HtpasswdCredential, HtpasswdVars, htpasswd
from .java import JavaVars, java
from .kibana import KibanaVars, kibana
from .kubectl import KubectlChecksum, KubectlVars, kubectl
from .kubernetes import (
    KubernetesOutputs,
    KubernetesPackage,
    KubernetesPodNetwork,
    KubernetesVars,
    kubernetes,
)
from .logrotate import LogrotateEntry, LogrotateVars, logrotate
from .logstash import LogstashVars, logstash
from .mailhog import MailhogVars, mailhog
from .memcached import MemcachedVars, memcached
from .minio import MinioOutputs, MinioVars, minio
from .munin_node import (
    MuninInstallPlugin,
    MuninNodeVars,
    MuninPlugin,
    munin_node,
)
from .netplan import NetplanVars, netplan
from .nfs import NfsVars, nfs
from .nginx import NginxVars, nginx
from .node_exporter import NodeExporterVars, node_exporter
from .nodejs import NodejsVars, NpmGlobalPackage, nodejs
from .ntp import NtpVars, ntp
from .nut_client import NutClientVars, nut_client
from .packer import PackerVars, packer
from .passenger import PassengerVars, passenger
from .php import PhpOutputs, PhpVars, php
from .php_memcached import PhpMemcachedVars, php_memcached
from .php_mysql import PhpMySqlVars, php_mysql
from .php_pecl import PhpPeclVars, php_pecl
from .php_pgsql import PhpPgsqlVars, php_pgsql
from .php_redis import PhpRedisVars, php_redis
from .php_versions import PhpVersionsOutputs, PhpVersionsVars, php_versions
from .php_xdebug import PhpXdebugVars, php_xdebug
from .pip import PipPackage, PipVars, pip
from .postfix import PostfixVars, postfix
from .postgresql import PostgresqlVars, postgresql, postgresql_data
from .rabbitmq import RabbitmqVars, rabbitmq
from .redis import RedisVars, redis
from .repo_epel import EpelVars, repo_epel
from .repo_remi import RemiVars, repo_remi
from .ruby import GemSpec, RubyVars, ruby
from .rustup import RustupVars, rustup
from .samba import SambaVars, samba
from .security import SecurityVars, security
from .solr import SolrVars, solr
from .ssh_chroot_jail import SshChrootJailVars, ssh_chroot_jail
from .step_ca import StepCaOutputs, StepCaVars, step_ca
from .supervisor import Program, SupervisorVars, supervisor
from .swap import SwapVars, swap
from .systemd import SystemdVars, UnitSpec, systemd
from .systemd_journald import JournaldVars, systemd_journald
from .systemd_networkd import (
    NetdevSpec,
    NetworkSpec,
    SystemdNetworkdVars,
    systemd_networkd,
)
from .tailscale import TailscaleOutputs, TailscaleVars, tailscale
from .users import DeletedUserSpec, GroupSpec, UserSpec, UsersVars, users
from .varnish import VarnishVars, varnish
from .wireguard import WireguardOutputs, WireguardVars, wireguard
from .zabbix_agent import ZabbixAgentVars, zabbix_agent
from .zfs import ZfsOutputs, ZfsVars, zfs

__all__: list[str] = [
    "ActionSetting",
    "ApacheOutputs",
    "ApachePhpFpmVars",
    "ApacheVars",
    "AwsInspectorVars",
    "BackupVars",
    "CaddyVars",
    "Cert",
    "CertbotVars",
    "ClamavVars",
    "ComposerVars",
    "ConfigChange",
    "ContainerdVars",
    "CuratorCronJob",
    "DaemonizeVars",
    "DatadogVars",
    "DeletedUserSpec",
    "DockerVars",
    "DotfilesPlan",
    "DotfilesVars",
    "DrushVars",
    "ElasticsearchCuratorVars",
    "ElasticsearchVars",
    "EpelVars",
    "EximVars",
    "Fail2banVars",
    "FirewallVars",
    "FluentdVars",
    "ForwardedPort",
    "GemSpec",
    "GitVars",
    "GithubUserSpec",
    "GithubUsersVars",
    "GitlabVars",
    "GlusterfsVars",
    "GoVars",
    "GroupSpec",
    "HaproxyVars",
    "HelmChecksum",
    "HelmVars",
    "HostsEntry",
    "HostsVars",
    "HtpasswdCredential",
    "HtpasswdVars",
    "IniSetting",
    "JavaVars",
    "JournaldVars",
    "KibanaVars",
    "KubectlChecksum",
    "KubectlVars",
    "KubernetesOutputs",
    "KubernetesPackage",
    "KubernetesPodNetwork",
    "KubernetesVars",
    "LogrotateEntry",
    "LogrotateVars",
    "LogstashVars",
    "MailhogVars",
    "MemcachedVars",
    "MinioOutputs",
    "MinioVars",
    "MuninInstallPlugin",
    "MuninNodeVars",
    "MuninPlugin",
    "NetdevSpec",
    "NetplanVars",
    "NetworkSpec",
    "NfsVars",
    "NginxVars",
    "NodeExporterVars",
    "NodejsVars",
    "NpmGlobalPackage",
    "NtpVars",
    "NutClientVars",
    "PackerVars",
    "PassengerVars",
    "PhpMemcachedVars",
    "PhpMySqlVars",
    "PhpOutputs",
    "PhpPeclVars",
    "PhpPgsqlVars",
    "PhpRedisVars",
    "PhpVars",
    "PhpVersionsOutputs",
    "PhpVersionsVars",
    "PhpXdebugVars",
    "PipPackage",
    "PipVars",
    "PostfixVars",
    "PostgresqlVars",
    "Program",
    "RabbitmqVars",
    "RedisVars",
    "RemiVars",
    "RubyVars",
    "RustupVars",
    "SambaVars",
    "SecurityVars",
    "SolrVars",
    "SshChrootJailVars",
    "StepCaOutputs",
    "StepCaVars",
    "SupervisorVars",
    "SwapVars",
    "SystemdNetworkdVars",
    "SystemdVars",
    "TailscaleOutputs",
    "TailscaleVars",
    "UnitSpec",
    "UserSpec",
    "UsersVars",
    "VarnishVars",
    "WireguardOutputs",
    "WireguardVars",
    "ZabbixAgentVars",
    "ZfsOutputs",
    "ZfsVars",
    "apache",
    "apache_php_fpm",
    "aws_inspector",
    "backup",
    "caddy",
    "certbot",
    "clamav",
    "composer",
    "containerd",
    "daemonize",
    "datadog",
    "docker",
    "dotfiles",
    "dotfiles_plan",
    "drush",
    "elasticsearch",
    "elasticsearch_curator",
    "exim",
    "fail2ban",
    "firewall",
    "fluentd",
    "git",
    "github_users",
    "gitlab",
    "glusterfs",
    "go",
    "haproxy",
    "helm",
    "hosts",
    "htpasswd",
    "java",
    "kibana",
    "kubectl",
    "kubernetes",
    "logrotate",
    "logstash",
    "mailhog",
    "memcached",
    "minio",
    "munin_node",
    "netplan",
    "nfs",
    "nginx",
    "node_exporter",
    "nodejs",
    "ntp",
    "nut_client",
    "packer",
    "passenger",
    "php",
    "php_memcached",
    "php_mysql",
    "php_pecl",
    "php_pgsql",
    "php_redis",
    "php_versions",
    "php_xdebug",
    "pip",
    "postfix",
    "postgresql",
    "postgresql_data",
    "rabbitmq",
    "redis",
    "repo_epel",
    "repo_remi",
    "ruby",
    "rustup",
    "samba",
    "security",
    "solr",
    "ssh_chroot_jail",
    "step_ca",
    "supervisor",
    "swap",
    "systemd",
    "systemd_journald",
    "systemd_networkd",
    "tailscale",
    "users",
    "varnish",
    "wireguard",
    "zabbix_agent",
    "zfs",
]
