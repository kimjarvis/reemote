# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Hygiene checks for the runnable scripts under ``examples/``.

Operation examples drive *real* SSH hosts, so the suite never executes them end
to end: the demo inventory is shared and the operations mutate it. Their
arguments still have to satisfy the request hashability rule --
``compose(dedupe=True)`` hashes every ``args``/``kwargs`` value, so
``OperationRequest.__post_init__`` rejects an unhashable one -- and only a few
examples are reachable from any other pytest. So the examples are covered three
ways, all of which stay offline:

* **statically** -- every ``op(...)`` call in every example, and in the
  migrated role modules under ``src/reemote/roles/`` once they land (§17), is
  scanned for a mutable container: a ``list``/``dict``/``set`` or comprehension,
  a call that returns one, or a name bound to either (including values unpacked
  with ``**``);
* **dynamically** -- every example module is *imported* (module-level code
  builds the constants its deploys use and opens no connection, the same
  import the docs build already performs) and each deploy-shaped entrypoint is
  drained against a lazily built host, so the requests really are constructed
  and really are hashed. ``op()`` construction sends nothing, so no transport
  is ever reached. A deploy that yields a *barrier* is drained only up to that
  first barrier (``drain(..., until_barrier=True)``) -- resuming past it would
  inject ``None`` where the driver's fact value, action ``Result``, wave report
  or control return belongs -- so a barrier-bearing stream cannot masquerade as
  a lost request (§11.8). No barrier-free example is affected.
* **isolatedly** -- an example that imports a sibling helper by bare name is
  re-imported with only its own directory on ``sys.path``, because running it by
  path is what a reader does and one process sharing ``sys.path`` can hide a
  helper that lives elsewhere.

One documentation gate covers the whole corpus: every run command an example or
a docs page states goes through ``uv``, so a reader never follows an instruction
that runs the script against an arbitrary interpreter.

Four deliberately network-free scripts -- the in-memory role demonstration,
the in-memory proxied apt demonstration, the in-deploy action guard, and the
connection-wait stand-in -- are additionally run end to end as subprocesses,
because they can be executed without touching the demo hosts at all. The wave
demonstrations under ``examples/core/waves/`` used to be on that list as
in-memory SimulatedHost runs; they now drive the real inventory hosts over
``run_waves`` (each undoes its own changes), so they are covered by the
static and dynamic checks here, and their live evidence lands in the test
matrix after a sweep.
"""

import ast
import importlib.util
import inspect
import json
import pathlib
import re
import subprocess
import sys
import types

import pytest

from reemote import (
    ApplyReport,
    Host,
    Result,
    VarsSet,
    apk,
    apt,
    dnf,
)
from reemote.core import OperationRequest
from reemote.roles import FirewallVars
from reemote.stages import Barrier, CheckpointRequest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
EXAMPLES_ROOT = REPO_ROOT / "examples"
ROLES_ROOT = REPO_ROOT / "src" / "reemote" / "roles"

# Containers and calls that produce one: both are unhashable, so both are
# rejected at request construction. ``tuple(...)``/``frozenset(...)`` are the
# sanctioned way to build an immutable value, so they stop the search.
MUTABLE_CONTAINERS = (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp)
MUTABLE_CONSTRUCTORS = {"list", "dict", "set", "sorted"}
MUTABLE_METHODS = {"split", "splitlines", "items", "keys", "values", "copy"}
IMMUTABLE_WRAPPERS = {"tuple", "frozenset"}

# Entrypoints that close over a *fact snapshot* (or a frozen apply-outcome
# set) rather than a host. The value built here mirrors the shape the example
# reads between its runs, so the deploy body can be exercised offline; keyed
# by script and function name, because two scripts share the factory name but
# not the fact behind it.
SNAPSHOT_ARGS = {
    # Linux article factories close over rendered content or frozen outcomes.
    (
        "examples/articles/linux/caddy.py",
        "build_caddy",
    ): lambda name: {name: ":80 {\n    respond \"Hello world!\"\n}\n"},
    (
        "examples/articles/linux/caddy.py",
        "build_restart",
    ): lambda name: frozenset({name}),
    (
        "examples/articles/linux/conditional.py",
        "build_debian_deploy",
    ): lambda name: frozenset({name}),
    (
        "examples/core/composition/two_deploy_split.py",
        "build_configure_nginx",
    ): lambda name: {name: ("nginx",)},
    (
        "examples/core/composition/conf_d_cleanup.py",
        "build_cleanup_conf_d",
    ): lambda name: {
        name: [
            "/etc/datadog-agent/conf.d/cpu/conf.yaml",
            "/etc/datadog-agent/conf.d/legacy_check/conf.yaml",
        ]
    },
    (
        "examples/core/actions/deploy_action_deploy.py",
        "build_configure_nginx",
    ): lambda name: {name: Result(exit_status=0, stdout="nginx/1.24.0", stderr="")},
    (
        "examples/modules/server/server_kill.py",
        "build_kill",
    ): lambda name: {name: {4321: {"command": "nginx"}}},
    # The server etc_hosts cleanup closes over the pre-run EtcHosts mapping; an
    # empty mapping (the DB entry absent) makes it build the removal request.
    (
        "examples/modules/server/server_etc_hosts.py",
        "build_cleanup",
    ): lambda name: {name: {}},
    # The server fstab cleanup closes over the pre-run Fstab mapping; an empty
    # mapping (the swap entry absent) makes it build the removal request.
    (
        "examples/modules/server/server_fstab.py",
        "build_cleanup",
    ): lambda name: {name: {}},
    # The server group cleanup closes over the pre-run Groups + GroupDetails
    # snapshot; no pre-existing groups makes it remove every managed group.
    (
        "examples/modules/server/server_group.py",
        "build_cleanup",
    ): lambda name: {name: (frozenset(), {})},
    # The server hostname cleanup closes over the pre-run Hostname snapshot; a
    # non-empty original name makes it build the restore request.
    (
        "examples/modules/server/server_op_hostname.py",
        "build_cleanup",
    ): lambda name: {name: "web1"},
    # The server locale cleanup closes over the pre-run Locales listing; an
    # empty listing makes it disable the managed locale on every host.
    (
        "examples/modules/server/server_op_locale.py",
        "build_cleanup",
    ): lambda name: {name: []},
    # The server timezone cleanup closes over the pre-run Timezone snapshot; a
    # zone different from the target makes it restore the original zone.
    (
        "examples/modules/server/server_op_timezone.py",
        "build_cleanup",
    ): lambda name: {name: "UTC"},
    # The server user cleanup closes over the pre-run Users + Groups snapshot;
    # no pre-existing accounts or groups makes it remove every created account
    # and group.
    (
        "examples/modules/server/server_op_user.py",
        "build_cleanup",
    ): lambda name: {name: ({}, frozenset())},
    # The server security_limit cleanup closes over the pre-run limits.conf
    # content; absent (None) makes it build the removal request.
    (
        "examples/modules/server/server_security_limit.py",
        "build_cleanup",
    ): lambda name: {name: None},
    # The server ssh_keypair cleanup closes over home, .ssh presence and absent
    # key pairs; one absent pair in a new .ssh directory makes it remove both
    # halves and the directory.
    (
        "examples/modules/server/server_ssh_keypair.py",
        "build_cleanup",
    ): lambda name: {
        name: ("/home/user", False, ("/home/user/.ssh/id_ed25519.pub",))
    },
    # The server authorized_keys cleanup closes over ssh dir, key path, prior
    # content and directory presence; absent content in a new directory makes
    # it remove the file and the directory.
    (
        "examples/modules/server/server_user_authorized_keys.py",
        "build_cleanup",
    ): lambda name: {
        name: ("/home/user/.ssh", "/home/user/.ssh/authorized_keys", None, False)
    },
    # The server modprobe cleanup closes over the pre-run KernelModules snapshot;
    # no preloaded modules makes it unload every managed module.
    (
        "examples/modules/server/server_modprobe.py",
        "build_cleanup",
    ): lambda name: {name: ()},
    # The server mount cleanup closes over the pre-run Mounts snapshot; no
    # /data mount unmounts it and a prior /scratch mount restores it.
    (
        "examples/modules/server/server_mount.py",
        "build_cleanup",
    ): lambda name: {
        name: {
            "/scratch": {
                "device": "/dev/loop0",
                "type": "ext4",
                "options": ("rw",),
            }
        }
    },
    # The server sysctl cleanup closes over the pre-run live value and
    # /etc/sysctl.conf content; a differing live value and existing content make
    # it restore both and remove the spool.
    (
        "examples/modules/server/server_op_sysctl.py",
        "build_cleanup",
    ): lambda name: {name: (90000, "# /etc/sysctl.conf\n")},
    # The lxd alias example freezes one cached-image fingerprint per host
    # between its runs; a 64-char hex str is the shape main() selects.
    (
        "examples/modules/lxd/lxd_image_alias.py",
        "build_alias_image",
    ): lambda name: {name: "0" * 64},
    # Both apk repository deploys close over the same per-host pinned source,
    # read off the pre-deploy ApkRepositories snapshot; one versioned URL is the
    # shape community_source() returns.
    (
        "examples/modules/apk/apk_repository.py",
        "build_community_deploy",
    ): lambda name: {name: "https://dl-cdn.alpinelinux.org/alpine/v3.22/community"},
    (
        "examples/modules/apk/apk_repository.py",
        "build_restore_deploy",
    ): lambda name: {name: "https://dl-cdn.alpinelinux.org/alpine/v3.22/community"},
    # The apk packages deploy and cleanup close over the pre-deploy
    # ApkInstalledPackages snapshot; an empty preinstalled set and one
    # busybox version make both factories build every request.
    (
        "examples/modules/apk/apk_packages.py",
        "make_deploy",
    ): lambda name: {name: (frozenset(), "1.36.1-r0")},
    (
        "examples/modules/apk/apk_packages.py",
        "build_cleanup",
    ): lambda name: {name: (frozenset(), "1.36.1-r0")},
    # The apk hold deploy and cleanup close over the pre-deploy installed-name
    # set and prior held constraints snapshot; no preinstalled packages and no
    # prior holds make both factories build every request.
    (
        "examples/modules/apk/apk_hold.py",
        "make_deploy",
    ): lambda name: {name: (frozenset(), ())},
    (
        "examples/modules/apk/apk_hold.py",
        "build_cleanup",
    ): lambda name: {name: (frozenset(), ())},
    # The apk virtual deploy and cleanup close over the pre-deploy
    # ApkExplicitPackages snapshot of managed tags already present; an empty
    # pre-existing set makes both factories build every request.
    (
        "examples/modules/apk/apk_virtual.py",
        "make_deploy",
    ): lambda name: {name: frozenset()},
    (
        "examples/modules/apk/apk_virtual.py",
        "build_cleanup",
    ): lambda name: {name: frozenset()},
    # The apt package deploy and cleanup close over the pre-run AptPackages
    # snapshot of baseline names already installed; an empty pre-existing set
    # makes both factories build every request.
    (
        "examples/modules/apt/apt_packages.py",
        "make_deploy",
    ): lambda name: {name: frozenset()},
    (
        "examples/modules/apt/apt_packages.py",
        "build_cleanup",
    ): lambda name: {name: frozenset()},
    # The apt mark deploy closes over the pre-run AptHeldPackages snapshot of
    # critical names already held; an empty pre-existing set makes it hold and
    # release every critical package.
    (
        "examples/modules/apt/apt_mark.py",
        "make_deploy",
    ): lambda name: {name: frozenset()},
    # The apt deb cleanup closes over whether bat was installed before the run;
    # False (absent) makes it build the uninstall request and the staged file
    # removal.
    (
        "examples/modules/apt/apt_deb.py",
        "build_cleanup",
    ): lambda name: {name: False},
    # The SELinux kernel example snapshots one consistent Boolean per host; True
    # makes both its flip-and-no-op demo and its restore pass build requests.
    (
        "examples/modules/selinux/selinux_op_kernel_enabled.py",
        "build_deploy",
    ): lambda name: {name: True},
    (
        "examples/modules/selinux/selinux_op_kernel_enabled.py",
        "build_restore_deploy",
    ): lambda name: {name: True},
    # The journald config cleanup closes over the pre-deploy drop-in states,
    # parent directory and service-state snapshot; one existing
    # content/mode/owner tuple per managed drop-in, a pre-existing directory and
    # a running service make it build the restore requests instead of the
    # absent-drop-in removal request.
    (
        "examples/modules/systemd_journald/systemd_journald_config.py",
        "build_cleanup",
    ): lambda name: {
        name: (
            (
                ("[Journal]\nSystemMaxUse=2G\n", "644", "root", "root"),
                ("[Journal]\nSyncIntervalSec=5m\n", "644", "root", "root"),
            ),
            True,
            True,
        )
    },
    # The preset cleanup closes over the pre-deploy global enablement snapshot
    # (host -> (unit, prior_enabled) pairs); one recorded unit makes it build
    # both the httpd restore and the global restore request.
    (
        "examples/modules/systemd/systemd_preset.py",
        "build_cleanup",
    ): lambda name: {
        name: (("systemd-tmpfiles-setup.service", True),)
    },
    # The journald persistent cleanup closes over the pre-deploy drop-in,
    # parent directory, /var/log/journal and service-state snapshot; a
    # pre-existing drop-in and directory plus a running service make it build
    # the restore requests without removing pre-existing journals.
    (
        "examples/modules/systemd_journald/systemd_journald_persistent.py",
        "build_cleanup",
    ): lambda name: {
        name: (
            ("[Journal]\nStorage=volatile\n", "644", "root", "root"),
            True,
            ("2755", "root", "root"),
            True,
        )
    },
    # The sysctl_d write/reload cleanups close over the pre-deploy drop-in
    # snapshot (content/mode/owner or None) and the captured live kernel values
    # for the managed keys; one existing drop-in and two live values make them
    # build the restore requests instead of the absent-file removal request.
    (
        "examples/modules/sysctl_d/sysctl_d_file.py",
        "build_cleanup",
    ): lambda name: {
        name: (
            ("vm.swappiness = 60\n", "644", "root", "root"),
            (("vm.swappiness", "60"), ("net.ipv4.ip_forward", "0")),
        )
    },
    (
        "examples/modules/sysctl_d/sysctl_d_setting.py",
        "build_cleanup",
    ): lambda name: {
        name: (
            ("vm.swappiness = 60\n", "644", "root", "root"),
            (("vm.swappiness", "60"), ("net.ipv4.ip_forward", "0")),
        )
    },
    (
        "examples/modules/sysctl_d/sysctl_d_reload.py",
        "build_cleanup",
    ): lambda name: {
        name: (
            ("vm.swappiness = 60\n", "644", "root", "root"),
            (("vm.swappiness", "60"), ("net.ipv4.ip_forward", "0")),
        )
    },
    # The tailscale preference restore closes over the TailscalePrefs snapshot
    # captured before planning; one non-default preferences record makes it build
    # the restore request instead of skipping an uncaptured host.
    (
        "examples/modules/tailscale/tailscale_configure_node.py",
        "build_restore_deploy",
    ): lambda name: {
        name: {
            "advertise_routes": ["192.0.2.0/24"],
            "advertise_exit_node": False,
            "accept_routes": True,
            "accept_dns": True,
            "shields_up": False,
            "ssh_enabled": False,
        }
    },
    # The tailscale connection-state restore closes over the backend state the
    # preflight gate read; a running node makes it build the reconnect request.
    (
        "examples/modules/tailscale/tailscale_ensure_connection_state.py",
        "build_restore_deploy",
    ): lambda name: {name: "Running"},
    # The tailscale forwarding restore closes over the runtime sysctls and prior
    # drop-in content; live values other than 1 and an absent drop-in make it
    # build both the runtime restore and the drop-in removal requests.
    (
        "examples/modules/tailscale/tailscale_configure_ip_forwarding.py",
        "build_restore_deploy",
    ): lambda name: (
        {
            name: {
                "net.ipv4.ip_forward": 0,
                "net.ipv6.conf.all.forwarding": 0,
            }
        },
        {name: None},
    ),
    # The fetch_url example freezes the Composer installer signature main()
    # fetches control-side into the download's checksum; a 96-char hex str is
    # the sha384 shape main() reads.
    (
        "examples/modules/files/files_fetch_url.py",
        "build_installer",
    ): lambda name: "0" * 96,
    # The pnpm example carries the per-host PATH it reads control-side into each
    # request's ``env`` meta-parameter, so the drain only needs some PATH; the
    # requests are identical apart from that text.
    (
        "examples/modules/pnpm/pnpm_packages_op.py",
        "make_deploy",
    ): lambda name: {name: "/usr/local/bin"},
    # The go example maps each host to the two package tokens its toolchain
    # builds; one modern pair stands in for the ``GoVersion`` read main()
    # performs, so the drain builds the same eight requests the live run sends.
    (
        "examples/modules/go/go_packages.py",
        "make_deploy",
    ): lambda name: {
        name: (
            "honnef.co/go/tools/cmd/staticcheck=v0.6.1",
            "mvdan.cc/gofumpt",
        )
    },
    # The quadlet generator-gated deploys and service cleanup act only on hosts
    # whose podman ships a Quadlet generator, the mapping
    # ``gather_generator_paths`` reads back without provisioning; one located
    # path makes every systemd host eligible offline.
    (
        "examples/modules/quadlet/quadlet_service.py",
        "make_deploy",
    ): lambda name: {name: "/usr/libexec/podman/quadlet"},
    (
        "examples/modules/quadlet/quadlet_service.py",
        "make_cleanup",
    ): lambda name: {name: "/usr/libexec/podman/quadlet"},
    (
        "examples/modules/quadlet/quadlet_validate.py",
        "make_deploy",
    ): lambda name: {name: "/usr/libexec/podman/quadlet"},
    # The uv_venv cleanup deploy closes over the hosts that carried no uv-managed
    # 3.13 before the run; one host in the set exercises the cleanup request
    # alongside the eight venv requests.
    (
        "examples/modules/uv/uv_venv.py",
        "make_deploy",
    ): lambda name: frozenset({name}),
    # The uv_tools_op cleanup deploy closes over the hosts that carried no
    # uv-managed 3.13 before the run; one host in the set exercises the cleanup
    # request alongside the five tool requests.
    (
        "examples/modules/uv/uv_tools_op.py",
        "make_deploy",
    ): lambda name: frozenset({name}),
    # The openrc service cleanup closes over crond's captured runtime and
    # runlevel state; stopped and disabled in both runlevels makes it build
    # all three restore requests.
    (
        "examples/modules/openrc/openrc_service.py",
        "build_cleanup",
    ): lambda name: {name: (False, False, False)},
    # The openrc ensure cleanup closes over whether nginx was installed and its
    # service state; absent (not installed) makes it build the stop/disable
    # restore and the uninstall request.
    (
        "examples/modules/openrc/openrc_ensure.py",
        "build_cleanup",
    ): lambda name: {name: (False, False, False)},
    # The openrc runlevel cleanup closes over crond's captured membership in the
    # default and boot runlevels; both absent makes it build both restores.
    (
        "examples/modules/openrc/openrc_runlevel.py",
        "build_cleanup",
    ): lambda name: {name: (False, False)},
    # Both openrc custom-runlevel factories close over the managed runlevel
    # names that already existed; an empty pre-existing set makes the deploy
    # build every create, repeat, remove and absent-removal request and the
    # cleanup build both removals.
    (
        "examples/modules/openrc/openrc_custom_runlevel.py",
        "make_deploy",
    ): lambda name: {name: frozenset()},
    (
        "examples/modules/openrc/openrc_custom_runlevel.py",
        "build_cleanup",
    ): lambda name: {name: frozenset()},
    # The openrc config cleanup closes over the pre-deploy content/mode/owner
    # snapshot of every managed path; one existing rc.conf and two absent
    # paths make it build both the files.install restore and files.file
    # removals.
    (
        "examples/modules/openrc/openrc_config.py",
        "build_cleanup",
    ): lambda name: {
        name: (
            ("/etc/rc.conf old\n", "644", "root", "root"),
            None,
            None,
        )
    },
    # The firewall undo deletes the nat redirects the demo inserted, so it
    # resolves the same variables the demo's overrides build: one TCP and one
    # UDP forward make both protocol loops build their twin chain deletes.
    (
        "examples/roles/firewall.py",
        "undo_firewall",
    ): lambda name: VarsSet(
        "firewall",
        {
            name: FirewallVars(
                forwarded_tcp_ports=({"src": 8080, "dest": 80},),
                forwarded_udp_ports=({"src": 5353, "dest": 53},),
            )
        },
    ),
}


# Entrypoints that only behave inside a driver run. The in-deploy action guard
# reads a flag ``run`` sets, so calling the deploy on its own lets the action
# through instead of raising -- the request it would build is a static literal
# (covered by the scan below) and the script is run end to end further down.
DRIVER_ONLY_ENTRYPOINTS = {
    # The Rust article's target example deliberately yields only on Ubuntu.
    # The harness fallback host has no family; the focused Rust article test
    # exercises both the Ubuntu request and the RedHat no-op.
    ("examples/articles/rust/extend_rustup.py", "deploy"),
    # The focused Linux article test seeds the per-host package metadata that
    # this deploy requires; the repository inventory deliberately has none.
    ("examples/articles/linux/deploy.py", "host_packages"),
    # Cleanup reads bindings before yielding any mutation. Its complete wave
    # path and request construction run in test_firewalld_article_examples.py.
    ("examples/articles/firewalld/firewalld_cleanup.py", "build_deploy"),
    # The CrowdSec teardown only speaks for hosts tagged into the fleet, and the
    # harness's stand-in host carries no tags, so a drain plans nothing at all.
    # Both families' waves -- and the zero-delta rerun -- are exercised by the
    # fleet fixture in test_crowdsec_article_examples.py.
    ("examples/articles/crowdsec/crowdsec_deprovision.py", "deploy"),
    ("examples/core/actions/action_in_deploy_guard.py", "illegal_deploy"),
    # Every parent request in the outputs-relay demo is built *after* the
    # scoped child's fact barrier, so a break-at-barrier drain reaches none of
    # them; the op literals are covered by the static scan and the full body
    # by the live sweep run of the script over the real inventory hosts.
    ("examples/core/waves/role_outputs_relay.py", "parent"),
    # The php_pecl example's toolchain pre-task guards on ``host.family`` (the
    # Ubuntu/RedHat build-package table), and the harness's fallback host
    # declares no family, so a standalone drain yields nothing. Inside the
    # driver it rides the composed deploy, whose family the inventory entries
    # do declare; the two op literals it yields are covered by the static
    # hashability scan above.
    ("examples/roles/php_pecl.py", "build_prereqs"),
    # The php_mysql undo mirrors the role's own opening barrier: the Ubuntu
    # package name interpolates the php role's resolved version, so nothing can
    # be named before the ``LinuxDistribution`` read answers -- a
    # break-at-barrier drain therefore reaches no request. The two op literals
    # it yields are covered by the static hashability scan above, and the whole
    # stream by the role test under ``tests/roles/``.
    ("examples/roles/php_mysql.py", "undo_php_mysql"),
    # The php_xdebug undo mirrors its dependency's opening barrier: every ini it
    # un-writes is named for the PHP version the ``include_vars`` table selects
    # for the gathered distribution, so the pass reads ``LinuxDistribution``
    # before it has anything to yield. Its op literals are covered by the static
    # hashability scan above, and the stream by the role test under
    # ``tests/roles/``.
    ("examples/roles/php_xdebug.py", "undo_php_xdebug"),
    # The php undo needs the same read for the same reason: the package list,
    # the conf paths and the FPM unit name all interpolate the PHP version the
    # ``include_vars`` table selects for the gathered release, so a
    # break-at-barrier drain reaches none of its requests.
    ("examples/roles/php.py", "undo_php"),
    # The composing_roles example's php teardown is that same pass, embedded in a
    # composed program: it reads ``LinuxDistribution`` before it can name the
    # version-derived unit, conf paths and package list, so a break-at-barrier
    # drain reaches none of its requests. Its op literals are covered by the
    # static hashability scan above, and the stream by the php role test under
    # ``tests/roles/``.
    ("examples/roles/composing_roles.py", "undo_php"),
    # The php_pecl undo leads with the ``pecl uninstall`` actions, because
    # ``pecl`` is the executable the purged ``php-pear`` package owns -- an
    # action barrier is a barrier, so the drain stops before any request.
    ("examples/roles/php_pecl.py", "undo_php_pecl"),
    # The php_versions undo removes one artifact, the Sury repository, and its
    # filename carries the release codename: like the role itself, the pass must
    # read ``LinuxDistribution`` before it has anything to yield.
    ("examples/roles/php_versions.py", "undo_php_versions"),
    # The php_redis undo names its package the way the role does: the static
    # ``php-redis`` on the Debian half, and on RedHat the PhpRedis 5 or 6 series
    # package the gathered Enterprise Linux major selects (deviation D8). Like the
    # role body, then, the pass leads with ``LinuxDistribution`` and a
    # break-at-barrier drain reaches no request. Its two op literals are covered by
    # the static hashability scan above, and the stream by the role test under
    # ``tests/roles/``.
    ("examples/roles/php_redis.py", "undo_php_redis"),
    # The ntp undo mirrors the role's own opening barrier: the package and the
    # config path are both entries of the vars table the gathered distribution
    # selects (``ntpsec``/``ntp``), so the pass reads ``LinuxDistribution``
    # before it has anything to yield. Its two op literals are covered by the
    # static hashability scan above, and the stream by the role test under
    # ``tests/roles/``.
    ("examples/roles/ntp.py", "undo_ntp"),
    # The two repository roles serve one family, and their undo passes guard on
    # it the way the role bodies do: the harness's fallback host is declared
    # Ubuntu, so a drain of ``undo_repo_epel``/``undo_repo_remi`` yields nothing
    # at all. Their op literals are covered by the static hashability scan above
    # (the loop over the pinned key ids included), and the streams by the role
    # tests under ``tests/roles/``.
    ("examples/roles/repo_epel.py", "undo_repo_epel"),
    ("examples/roles/repo_remi.py", "undo_repo_remi"),
    # The backup undo resolves the three paths it removes exactly as the role
    # does -- ``backup_user`` falling back to the inventory entry's login user
    # (deviation D2), ``backup_path`` to that user's home (D9). The harness's
    # fallback host carries no connection username, so the pass has nothing it
    # may name and yields nothing at all. Its four op literals are covered by
    # the static hashability scan above, and the stream by the plan the role
    # test under ``tests/roles/`` compares.
    ("examples/roles/backup.py", "undo_backup"),
    # The htpasswd undo leads with the ``FileContents`` read the role's own
    # merge needs: it un-writes its lines instead of deleting a file it may not
    # have created, so a break-at-barrier drain stops before any request. Its
    # two op literals are covered by the static hashability scan above, and the
    # stream by the merge the role test under ``tests/roles/`` compares.
    ("examples/roles/htpasswd.py", "undo_htpasswd"),
    # The hosts undo restores the one file whose earlier content is still
    # recoverable -- /etc/hostname, from the name the kernel is answering to --
    # so its single request only exists after the ``server.Hostname`` barrier
    # and a break-at-barrier drain never reaches it. The op literal it yields is
    # covered by the static hashability scan above, and the install the pass
    # mirrors by the role test under ``tests/roles/``.
    ("examples/roles/hosts.py", "undo_hosts"),
    # The dotfiles undo expands the role's ``~`` defaults exactly as the role
    # does, through its own :func:`dotfiles_plan`, so both paths it removes only
    # exist after the ``server.Home`` read answers -- the barrier the role body
    # leads with. Its op literals are covered by the static hashability scan
    # above, and the stream by the role test under ``tests/roles/``.
    ("examples/roles/dotfiles.py", "undo_dotfiles"),
    # The rustup undo leads with the role's own binary barrier, inverted: the
    # crate and toolchain removals read through ``cargo``/``rustup`` while being
    # planned, so a host that no longer has them must not be probed -- a
    # break-at-barrier drain therefore stops before any request. Its op literals
    # are covered by the static hashability scan above, and the package half of
    # the stream by the live sweep run of the script.
    ("examples/roles/rustup.py", "undo_rustup"),
    # The classic LXC teardown leads with the container listing, because
    # ``lxc-snapshot -L`` exits 1 for a container that is not there at all: the
    # snapshot names it destroys are read from the host, so a break-at-barrier
    # drain stops before the snapshot and destroy requests. Its op literals are
    # covered by the static hashability scan above, and the full stream by the
    # live sweep run of the script.
    ("examples/modules/lxc/deprovision_lxc.py", "destroy_fixture"),
}

# The in-memory ``env`` demonstration, named here because the roster test below
# runs it on its own and the offline collection runs it with everything else.
APT_PROXY_EXAMPLE = "examples/core/environment/environment_apt_proxy.py"

# Scripts that run without a connection: in-memory hosts, or a guard that fires
# during prepare before any transport is opened. The wave demonstrations under
# ``examples/core/waves/`` used to be here as in-memory SimulatedHost runs;
# they now drive the real inventory hosts (each example undoes its own
# changes), so their harness coverage is the static and dynamic checks above
# and their outcome evidence is the test matrix's, from the live sweep.
OFFLINE_EXAMPLES = (
    "examples/core/composition/composed_family_tag_roles.py",
    APT_PROXY_EXAMPLE,
    "examples/core/actions/action_in_deploy_guard.py",
    # The connection wait overrides ``Host.connect`` on stand-in hosts instead of
    # rebooting a demo machine, so both the retry-to-success and the fatal
    # timeout paths run in memory, one family at a time.
    "examples/core/actions/action_wait_for_connection.py",
)


# A synthetic one-host-per-family roster for the inventory-reading offline
# examples: no test examines the repository's inventory.json hosts.
OFFLINE_INVENTORY = [
    {"host": "u1", "family": "Ubuntu", "connection": {}},
    {"host": "r1", "family": "RedHat", "connection": {}},
    {"host": "a1", "family": "Alpine", "connection": {}},
]

# Extra CLI arguments an offline example requires. Every inventory-reading
# example takes a required ``--inventory`` path; the end-to-end test writes a
# temporary copy of OFFLINE_INVENTORY there rather than reading the repo file.
OFFLINE_EXAMPLE_ARGS: dict[str, list[str]] = {
    "examples/core/composition/composed_family_tag_roles.py": [
        "--inventory",
        "inventory.json",
    ],
    APT_PROXY_EXAMPLE: ["--inventory", "inventory.json"],
    "examples/core/actions/action_in_deploy_guard.py": [
        "--inventory",
        "inventory.json",
    ],
}


def example_files() -> list[pathlib.Path]:
    """Every example script, in a stable order."""
    return sorted(
        path for path in EXAMPLES_ROOT.rglob("*.py") if "__pycache__" not in path.parts
    )


def relative(path: pathlib.Path) -> str:
    """The path as it appears in docs and run commands."""
    return path.relative_to(REPO_ROOT).as_posix()


def static_scan_files() -> list[pathlib.Path]:
    """Every module the immutable-container ``op(...)`` rule must hold across.

    That is the example scripts *and* the migrated role modules under
    ``src/reemote/roles/``: the ``op(...)`` calls carrying ``list``/``dict``
    arguments move there when the roles land, and a mutable default in a role
    module is a library bug, not an example bug (§17.5). The private helpers
    (``__init__.py``, ``_render.py``) build no ``op(...)`` requests, so they are
    skipped. Unlike ``example_files`` this set is only walked by the *static*
    scan -- role modules get their own offline drain under ``tests/roles/``, not
    the example import harness.
    """
    files = list(example_files())
    if ROLES_ROOT.is_dir():
        files += sorted(
            path
            for path in ROLES_ROOT.rglob("*.py")
            if "__pycache__" not in path.parts and not path.name.startswith("_")
        )
    return files


# --- static: no mutable container reaches an op(...) ------------------------


def assigned_values(tree: ast.Module) -> dict:
    """Every name assigned anywhere in the module, mapped to its value node.

    Used to follow ``packages=MY_PACKAGES`` back to the literal or call that
    produced it, since the request would carry exactly that object.
    """
    bound: dict[str, ast.expr] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    bound.setdefault(target.id, node.value)
    return bound


def mutable_reason(node: ast.expr, bound: dict, seen: frozenset) -> str | None:
    """Why *node* itself would be unhashable as a request value, if it would.

    ``seen`` guards the name-following recursion; a ``Call`` whose result is
    unknown is left alone (that is the dynamic check's job).
    """
    if isinstance(node, MUTABLE_CONTAINERS):
        return type(node).__name__
    if isinstance(node, ast.Name):
        if node.id in seen:
            return None
        target = bound.get(node.id)
        if target is None:
            return None
        return mutable_reason(target, bound, seen | {node.id})
    if isinstance(node, ast.Call):
        func = node.func
        names = (
            {func.id}
            if isinstance(func, ast.Name)
            else {func.attr}
            if isinstance(func, ast.Attribute)
            else set()
        )
        if names & (MUTABLE_CONSTRUCTORS | MUTABLE_METHODS):
            return "result of a mutable-returning call"
    return None


def is_immutable_wrapper(node: ast.expr) -> bool:
    """Whether *node* spells ``tuple(...)``/``frozenset(...)``: hashable."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in IMMUTABLE_WRAPPERS
    )


def find_mutable(node: ast.expr, bound: dict, seen: frozenset = frozenset()) -> str | None:
    """The first unhashable container at or below *node*, pruning safe spots."""
    reason = mutable_reason(node, bound, seen)
    if reason:
        return reason
    if isinstance(node, ast.JoinedStr):
        return None  # an f-string renders a str: always hashable
    if isinstance(node, ast.Subscript):
        # ``MAPPING[key]`` yields the mapping's *value*, not the mapping, and
        # that value's type is only known at run time -- the dynamic check
        # builds those requests for real.
        return None
    if is_immutable_wrapper(node):
        return None  # tuple(...)/frozenset(...) is the sanctioned spelling
    for child in ast.iter_child_nodes(node):
        found = find_mutable(child, bound, seen)
        if found:
            return found
    return None


def is_op_call(node: ast.AST) -> bool:
    """Whether *node* calls ``op`` -- the request builder in every example."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "op"
    )


def mutable_op_arguments(source: str, rel: str) -> list[str]:
    """Offending ``op(...)`` arguments in one module's source, as notes."""
    tree = ast.parse(source)
    bound = assigned_values(tree)
    offenders = []
    for call in ast.walk(tree):
        if not is_op_call(call):
            continue
        # args[0] is the operation function itself, never a data value.
        checked = [(f"args[{index}]", expr) for index, expr in enumerate(call.args[1:])]
        for keyword in call.keywords:
            if keyword.arg is not None:
                checked.append((f"kwargs[{keyword.arg!r}]", keyword.value))
                continue
            # ``**MAPPING`` spreads a dict: the dict is consumed here, so only
            # its *values* end up in the request.
            spread = keyword.value
            if isinstance(spread, ast.Name):
                spread = bound.get(spread.id, spread)
            if isinstance(spread, ast.Dict):
                for key, value in zip(spread.keys, spread.values):
                    if value is None:  # ``**other`` nested inside a dict literal
                        continue
                    reason = find_mutable(value, bound)
                    if reason:
                        location = f"kwargs(**{getattr(key, 'value', '?')})"
                        offenders.append(f"{rel}:{call.lineno} {location}: {reason}")
                # A spread of a computed mapping cannot be resolved here; the
                # dynamic check builds those requests for real.
                continue
        for location, expr in checked:
            reason = find_mutable(expr, bound)
            if reason:
                offenders.append(f"{rel}:{call.lineno} {location}: {reason}")
    return [note for note in offenders if note]


def test_no_example_passes_a_mutable_container_to_op():
    """The documented immutable-container rule holds across every example.

    Examples are not executed by the suite (they target the shared demo
    hosts), so this scan is what keeps their ``op(...)`` calls legal: an
    unhashable value would raise ``UnhashableArgumentError`` at the deploy line.
    The migrated role modules are scanned by the same rule (``static_scan_files``).
    """
    offenders = []
    for path in static_scan_files():
        offenders += mutable_op_arguments(path.read_text(), relative(path))

    assert not offenders, "op(...) arguments must stay hashable:\n" + "\n".join(offenders)


# The scan is only worth having if it really bites, so both directions are
# pinned: each planted offender must be named, and the legal spellings --
# including the ones the pruners above exist to allow -- must stay quiet.
PLANTED_OFFENDERS = {
    "a list literal": 'op(dnf.packages, packages=["nginx"])\n',
    "a name bound to a list": 'PACKAGES = ["nginx"]\nop(dnf.packages, packages=PACKAGES)\n',
    "a mutable-returning call": "op(dnf.packages, packages=sorted(names))\n",
    "a list nested in a tuple": 'op(dnf.packages, packages=(["nginx"],))\n',
    "a value spread from a constant": (
        'SPEC = {"packages": ["nginx"]}\nop(dnf.packages, **SPEC)\n'
    ),
}

LEGAL_SPELLINGS = (
    'op(dnf.packages, packages=("nginx",))\n',
    "op(dnf.packages, packages=tuple(sorted(names)))\n",
    'op(dnf.packages, name=f"{len(names)} packages", packages=("nginx",))\n',
    'SPEC = {"packages": ("nginx",)}\nop(dnf.packages, **SPEC)\n',
    # A subscript yields the mapping's value, which the scan cannot type; the
    # dynamic check builds those requests for real.
    "op(files.edit, transform=SPOOL_TRANSFORMS[host.name])\n",
)


@pytest.mark.parametrize("kind", sorted(PLANTED_OFFENDERS))
def test_the_scan_flags_a_planted_offender(kind: str):
    found = mutable_op_arguments(PLANTED_OFFENDERS[kind], "planted.py")

    assert found, f"the scan missed {kind}"


@pytest.mark.parametrize("source", LEGAL_SPELLINGS)
def test_the_scan_accepts_the_legal_spellings(source: str):
    assert not mutable_op_arguments(source, "planted.py")


# --- dynamic: import each example and really build its requests --------------


def import_example(path: pathlib.Path):
    """Import one example module by file path, without touching ``main()``.

    Every example guards its entrypoint with ``if __name__ == "__main__"``, and
    its module-level code only builds constants, so importing is side-effect
    free and opens no connection.
    """
    name = "example_module_" + relative(path).replace("/", "_").removesuffix(".py")
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {relative(path)}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def required_parameters(node: ast.FunctionDef) -> int:
    """How many positional arguments *node* needs before defaults kick in."""
    return len(node.args.posonlyargs) + len(node.args.args) - len(node.args.defaults)


def entrypoint_parameter_name(node: ast.FunctionDef) -> str | None:
    """The name of the first required positional parameter, if any."""
    positional = [*node.args.posonlyargs, *node.args.args]
    index = len(positional) - len(node.args.defaults) - 1
    return positional[index].arg if index >= 0 else None


def deploy_entrypoints(tree: ast.Module) -> list[tuple[str, str]]:
    """Deploy-shaped module-level callables, as ``(name, how)`` pairs.

    ``how`` is ``"host"`` for a deploy (or a composed ``deploy`` object) that
    takes a host, ``"snapshot"`` for a factory closing over a fact snapshot,
    and ``"none"`` for a zero-argument factory. ``main`` is never a candidate:
    it drives the network.
    """
    entrypoints = []
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef) or not isinstance(
            node, (ast.FunctionDef, ast.Assign)
        ):
            continue
        if isinstance(node, ast.FunctionDef):
            if not any(is_op_call(inner) for inner in ast.walk(node)):
                continue
            name = node.name
            if name == "main":
                continue
            required = required_parameters(node)
            if required > 1:
                continue
            if required == 0:
                entrypoints.append((name, "none"))
            elif entrypoint_parameter_name(node) == "host":
                entrypoints.append((name, "host"))
            else:
                entrypoints.append((name, "snapshot"))
            continue
        for target in node.targets:
            # ``deploy = compose(...)`` / ``sub_deploy(...)``: a composed deploy
            # is a host-taking callable, so it is worth driving directly.
            if isinstance(target, ast.Name) and target.id == "deploy" and isinstance(
                node.value, ast.Call
            ):
                entrypoints.append((target.id, "host"))
    return entrypoints


def smoke_host(_module):
    """A deterministic stand-in host for offline request building.

    ``Host.from_inventory`` only validates and stores the entry: the asyncssh
    connection is opened lazily on the first command, and building a request
    sends none. This stand-in ignores ``module.INVENTORY`` so no test examines
    or depends on the repository inventory's host entries.
    """
    return Host(name="web1", family="Ubuntu")


def seed_spool_transforms(module, host: Host) -> None:
    """Fill the spool-and-install recipe's per-host transform table.

    Those examples build ``SPOOL_TRANSFORMS`` between their fact snapshot and
    run 1 (in ``main``), so the table is still empty when a deploy is driven
    offline. The seed transform is a plain function -- hashable, and identity-
    stable for one request -- which is all the request needs.
    """
    transforms = getattr(module, "SPOOL_TRANSFORMS", None)
    if isinstance(transforms, dict):
        transforms.setdefault(host.name, lambda current: "seeded")


# Sentinel: this entrypoint takes no argument at all.
_NO_ARG = object()


def drain(stream, *, until_barrier: bool = False) -> list:
    """Pull a deploy stream into a list, optionally stopping at the first barrier.

    Without ``until_barrier`` this is a plain ``list(...)``: the body runs to
    exhaustion. A barrier-bearing deploy -- a wave demonstration, or a role body
    drained offline -- must instead be abandoned at the first barrier it yields.
    Resuming past a barrier sends ``None`` back into the ``yield fact(...)`` /
    ``yield act(...)`` expression where a fact value, an action ``Result``, an
    ``ApplyReport`` or a control return belongs, so the body either crashes on
    the ``None`` or builds a later ``op(...)`` it never yields -- which the
    built-versus-yielded counter reports as a lost request. Stopping at the
    barrier keeps that accounting balanced while still constructing (and so
    hashing) every request the body reached before it (§11.8).
    """
    items = []
    for item in stream:
        items.append(item)
        if until_barrier and isinstance(item, Barrier):
            break
    return items


def build_requests(factory, argument, host: Host, *, until_barrier: bool = False) -> list:
    """Call an entrypoint and flatten whatever generator it produces.

    A factory that returns a deploy (``package_role(*packages)``,
    ``build_kill(snapshot)``) is called again with the host, so both layers get
    exercised. ``until_barrier`` is handed straight to :func:`drain`; it stays
    ``False`` for the barrier-free example corpus and is set by the wave
    demonstrations (§19).
    """
    produced = factory(argument) if argument is not _NO_ARG else factory()
    if callable(produced) and not isinstance(produced, types.GeneratorType):
        produced = produced(host)
    return drain(produced, until_barrier=until_barrier)


def requests_in(items: list) -> list[OperationRequest]:
    """Only the ``OperationRequest`` items of a drained entrypoint.

    A deploy that yields ``sub_deploy`` wrappers or composed sub-streams can
    hand back callables as well, so the drain is filtered rather than assumed.
    """
    return [item for item in items if isinstance(item, OperationRequest)]


def test_drain_stops_at_the_first_barrier():
    """``until_barrier`` abandons the stream the moment it yields a barrier.

    The tail is never reached, so a body that would build-but-not-yield past the
    barrier is not exercised -- exactly the lost-request case the flag guards.
    """
    before = object()
    barrier = CheckpointRequest(name="configure done")
    after = object()

    def stream():
        yield before
        yield barrier
        yield after

    assert drain(stream(), until_barrier=True) == [before, barrier]


def test_drain_without_the_flag_runs_to_exhaustion():
    """The default drain is the plain full pull the barrier-free corpus needs."""
    barrier = CheckpointRequest(name="configure done")
    tail = object()

    def stream():
        yield barrier
        yield tail

    assert drain(stream()) == [barrier, tail]


@pytest.mark.parametrize("path", example_files(), ids=relative)
def test_example_builds_hashable_requests_offline(path: pathlib.Path):
    """Every request an example can build is built here, and hashed.

    Construction is where the hashability rule is enforced, so this is the
    offline proof that no example trips it -- including arguments computed at
    runtime, which the static scan cannot see.
    """
    module = import_example(path)
    entrypoints = deploy_entrypoints(ast.parse(path.read_text()))
    if not entrypoints:
        # A read-only fact script: it builds no requests by design, so the
        # clean import above is the whole check.
        return

    rel = relative(path)
    host = smoke_host(module)
    seed_spool_transforms(module, host)
    built = 0
    for name, how in entrypoints:
        if (rel, name) in DRIVER_ONLY_ENTRYPOINTS:
            continue
        factory = getattr(module, name, None)
        assert callable(factory), f"{rel}: {name} is not callable"
        argument: dict | Host | object
        if how == "host":
            argument = host
        elif how == "snapshot":
            key = (rel, name)
            assert key in SNAPSHOT_ARGS, f"{rel}: {name} needs a snapshot fixture"
            argument = SNAPSHOT_ARGS[key](host.name)
        else:
            argument = _NO_ARG
        items = build_requests(factory, argument, host, until_barrier=True)
        requests = requests_in(items)
        built += len(requests)
        for request in requests:
            # The rule under test: every argument value participates in the
            # deduplication key, so the built request must hash.
            hash(request)

    assert built or all(
        (rel, name) in DRIVER_ONLY_ENTRYPOINTS for name, _how in entrypoints
    ), f"{rel}: no request built by {entrypoints}"


@pytest.mark.parametrize(
    ("family", "uses_sudo", "uses_doas"),
    [
        ("Ubuntu", True, False),
        ("RedHat", True, False),
        ("Alpine", False, True),
    ],
)
def test_crontab_cron_file_cleanup_drains_verified_empty_directory(
    monkeypatch, family: str, uses_sudo: bool, uses_doas: bool
):
    """The directory-removal branch builds one escalated removal request.

    ``main`` enables the branch only after a fresh ``CronFiles`` read finds no
    cron files left in an example-created ``/etc/cron.d``; the gate is empty at
    import time, so the branch is drained here with the gate populated. The
    entry cleanup deploy itself never removes the directory, and the removal
    request uses the family's escalation tool and hashes like every other
    example request.
    """
    module = import_example(
        EXAMPLES_ROOT / "modules" / "crontab" / "crontab_cron_file.py"
    )
    host = Host(name="cron-host", family=family)

    cleanup_requests = requests_in(drain(module.cleanup(host)))
    assert cleanup_requests
    assert all(
        request.func is not module.files.directory for request in cleanup_requests
    )
    assert requests_in(drain(module.cleanup_directory(host))) == []

    monkeypatch.setattr(module, "CRON_D_TO_REMOVE", frozenset({host.name}))
    requests = requests_in(drain(module.cleanup_directory(host)))

    assert len(requests) == 1
    request = requests[0]
    assert request.func is module.files.directory
    assert request.kwargs == {
        "path": module.CRON_D_DIR,
        "present": False,
    }
    assert request.name == "Remove the example-created /etc/cron.d directory"
    assert request.sudo.elevates() is uses_sudo
    assert request.doas.elevates() is uses_doas
    assert request.su.elevates() is False
    hash(request)


async def test_crontab_cron_file_empty_check_selects_only_empty_hosts(monkeypatch):
    """Only absent hosts whose fresh ``CronFiles`` read is empty are removable.

    The check skips hosts that pre-existed ``/etc/cron.d`` and hosts that still
    have a cron file, and it gathers each family with that family's escalation
    tool.
    """
    module = import_example(
        EXAMPLES_ROOT / "modules" / "crontab" / "crontab_cron_file.py"
    )
    inventory = [
        {"host": "u1", "family": "Ubuntu", "connection": {}},
        {"host": "r1", "family": "RedHat", "connection": {}},
        {"host": "a1", "family": "Alpine", "connection": {}},
    ]
    calls = []

    async def fake_gather_fact(hosts, fact, **kwargs):
        calls.append((fact, [host.name for host in hosts], kwargs))
        return {
            "u1": {},
            "a1": {"/etc/cron.d/leftover": []},
        }

    monkeypatch.setattr(module, "gather_fact", fake_gather_fact)
    selected = await module._snapshot_empty_cron_d(
        inventory, frozenset({"u1", "a1"})
    )

    assert selected == frozenset({"u1"})
    assert calls == [
        (module.CronFiles, ["u1"], {"sudo": True}),
        (module.CronFiles, ["a1"], {"doas": True}),
    ]


@pytest.mark.parametrize(
    ("empty_check_result", "directory_removal_expected"),
    [
        (frozenset({"a1"}), True),
        (frozenset(), False),
    ],
)
async def test_crontab_cron_file_main_cleans_entries_before_empty_check(
    monkeypatch,
    tmp_path: pathlib.Path,
    empty_check_result: frozenset[str],
    directory_removal_expected: bool,
):
    """``main`` runs cleanup, re-checks emptiness, then removes verified directories.

    The entry cleanup deploy must finish before the fresh ``CronFiles`` check
    runs, the check must receive only the hosts that started without
    ``/etc/cron.d``, and the directory-removal deploy runs only when that check
    selects at least one host. Stale gate values from an earlier call are
    cleared at the start of ``main``.
    """
    module = import_example(
        EXAMPLES_ROOT / "modules" / "crontab" / "crontab_cron_file.py"
    )
    inventory_path = tmp_path / "inventory.json"
    inventory_path.write_text(
        json.dumps(
            [
                {"host": "u1", "family": "Ubuntu", "connection": {}},
                {"host": "a1", "family": "Alpine", "connection": {}},
            ]
        ),
        encoding="utf-8",
    )
    events: list[tuple] = []

    async def fake_snapshot_absent(inventory):
        assert module.CRON_D_ABSENT == frozenset()
        assert module.CRON_D_TO_REMOVE == frozenset()
        events.append(("snapshot_absent",))
        return frozenset({"a1"})

    async def fake_run(inventory, deploy, *, dry=False):
        events.append(("run", deploy.__name__, dry))
        if deploy is module.cleanup_directory:
            assert module.CRON_D_TO_REMOVE == empty_check_result
        if deploy is module.deploy and not dry:
            return {}, ApplyReport(), []
        return {}, None, []

    async def fake_snapshot_empty(inventory, absent):
        events.append(("snapshot_empty", absent))
        return empty_check_result

    monkeypatch.setattr(module, "_snapshot_cron_d_absent", fake_snapshot_absent)
    monkeypatch.setattr(module, "_snapshot_empty_cron_d", fake_snapshot_empty)
    monkeypatch.setattr(module, "run", fake_run)
    monkeypatch.setattr(module, "CRON_D_ABSENT", frozenset({"stale"}))
    monkeypatch.setattr(module, "CRON_D_TO_REMOVE", frozenset({"stale"}))

    await module.main(["-i", str(inventory_path)])

    expected = [
        ("snapshot_absent",),
        ("run", "deploy", True),
        ("run", "deploy", False),
        ("run", "cleanup", False),
        ("snapshot_empty", frozenset({"a1"})),
    ]
    if directory_removal_expected:
        expected.append(("run", "cleanup_directory", False))
    assert events == expected


# --- imports: a sibling helper must resolve from the importing script --------


# Every module name an example can be handed by bare name: the stem of some file
# under ``examples/``. Those are the per-directory provisioning helpers.
HELPER_STEMS = frozenset(path.stem for path in example_files())


def bare_helper_imports(tree: ast.Module) -> set[str]:
    """The example-directory module names *tree* imports by bare name.

    An example reaches its sibling helper with ``sys.path.insert(0, ...)`` plus
    ``from provision_npm import provision_npm``, so the import is a path lookup
    rather than a package one, and it resolves only while the helper's directory
    is on the path.
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            root = node.module.split(".")[0]
            if root in HELPER_STEMS:
                names.add(root)
        elif isinstance(node, ast.Import):
            names |= {
                alias.name.split(".")[0]
                for alias in node.names
                if alias.name.split(".")[0] in HELPER_STEMS
            }
    return names


def test_example_helper_imports_resolve_from_the_script_alone():
    """No example may borrow another example's ``sys.path`` bootstrap.

    Running ``uv run python examples/modules/<ns>/<script>.py`` puts that script's
    own directory first on ``sys.path``, so a helper imported from beside it needs
    no bootstrap at all. A helper living in a *different* example directory does,
    and the rest of this suite cannot notice: it imports the whole corpus in one
    process, so an earlier file's insertion is still on the path and the leak
    resolves. It breaks only on the direct run (issue #100 class E, where
    ``provision_pnpm`` imported ``provision_npm`` after adding just its own
    directory).

    So each helper-consuming example is imported again with every ``examples/``
    directory stripped from ``sys.path`` and only its own put back -- the exact
    situation a reader running it by path is in. ``main()`` stays guarded, so the
    re-import still opens no connection.
    """
    examples_dirs = {str(path.parent) for path in example_files()}
    offenders = []
    for path in example_files():
        names = bare_helper_imports(ast.parse(path.read_text()))
        if not names:
            continue
        saved_path = list(sys.path)
        saved_modules = {
            name: sys.modules.pop(name) for name in names if name in sys.modules
        }
        sys.path[:] = [str(path.parent)] + [
            entry for entry in saved_path if entry not in examples_dirs
        ]
        try:
            import_example(path)
        except ModuleNotFoundError as exc:
            offenders.append(f"{relative(path)}: {exc}")
        finally:
            sys.path[:] = saved_path
            # Drop the helper instances imported under the scrubbed path, then
            # put back whatever this process had cached before the test ran.
            for name in names:
                sys.modules.pop(name, None)
            sys.modules.update(saved_modules)

    assert not offenders, (
        "helper imports must resolve from the importing script alone:\n"
        + "\n".join(offenders)
    )


# --- documented run commands go through uv -----------------------------------

# Every example is run from the repository root with ``uv run python <path>``: uv
# resolves the interpreter and the locked dependencies from ``uv.lock``, so the
# reader gets the environment the example was written against. A bare
# ``python <path>`` is the same script against whatever interpreter the reader's
# PATH happens to name -- often one with no ``reemote`` installed at all. So a run
# command counts only when nothing before it on the line says ``uv run``, which
# passes every sanctioned spelling, including
# ``uv run --extra templates python`` for the templating roles.
RUN_COMMAND_RE = re.compile(r"(?<![\w.-])python examples/")


def documented_run_lines(path: pathlib.Path) -> list[str]:
    """Lines in *path* that tell a reader to run an example without uv."""
    offenders = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        match = RUN_COMMAND_RE.search(line)
        if match and "uv run" not in line[: match.start()]:
            offenders.append(f"{relative(path)}:{number}: {line.strip()}")
    return offenders


def uv_gate_files() -> list[pathlib.Path]:
    """Every example script, plus every markdown page that documents a run.

    The example scripts state their own invocation in a module docstring, which
    the docs pages render, and the articles under ``docs/`` repeat it for the
    reader step by step -- both drift the same way, so both are scanned.
    """
    files = example_files()
    files += sorted((REPO_ROOT / "docs").rglob("*.md"))
    files.append(REPO_ROOT / "README.md")
    return files


def test_documented_run_commands_go_through_uv():
    """No documented example run may skip uv.

    Static text, not an import: it catches the docstring literal block and any
    bash fence that spells out the example path, and it names the offending line
    so the fix is the one-token prefix rather than a hunt.
    """
    offenders = []
    for path in uv_gate_files():
        offenders += documented_run_lines(path)

    assert not offenders, "run every example with uv:\n" + "\n".join(offenders)


# --- fenced run commands go through uv ---------------------------------------

# The scan above keys on the ``examples/`` prefix, so two spellings of the same
# instruction slip past it: a command that names the virtualenv's interpreter
# directly, and a bare filename for a script the repository does hold. Both run
# whatever environment the reader's shell resolves instead of the locked one.
# Only shell fences are read; a ``text`` fence carries transcripts and directory
# listings, where a stray ``python`` is output rather than advice.

SHELL_FENCE_LANGS = {"bash", "sh", "shell", "console"}
FENCE_RE = re.compile(r"^\s*```(\w*)\s*$")
INTERPRETER_PATH_RE = re.compile(r"^(?:\S*/)?bin/python\b")
BARE_INTERPRETER_RE = re.compile(r"^python[0-9.]*\b")
SCRIPT_NAME_RE = re.compile(r"([A-Za-z0-9_-]+\.py)")
# A page's own links to its scripts, as used by the articles' example indexes.
REPO_EXAMPLE_RE = re.compile(r"examples/[^\s`)\"']*?/([A-Za-z0-9_-]+\.py)")


def fenced_run_lines(path: pathlib.Path) -> list[str]:
    """Fenced commands in the markdown *path* that tell a reader to skip uv.

    An interpreter path is always wrong: every command the repository documents
    reaches its environment through ``uv run``, which is what selects ``uv.lock``.
    A bare ``python <name>.py`` counts only when the same page also names that
    file under ``examples/``. That separates a repository example from the
    reader's own script -- the quickstart pages say to save ``hello.py`` and run it
    from an activated virtualenv, where a bare ``python`` is the correct advice and
    ``uv run`` would look for a project that is not there.
    """
    text = path.read_text(encoding="utf-8")
    repo_examples = set(REPO_EXAMPLE_RE.findall(text))
    offenders = []
    language = None
    for number, line in enumerate(text.splitlines(), 1):
        fence = FENCE_RE.match(line)
        if fence:
            language = fence.group(1).lower() if language is None else None
            continue
        if language not in SHELL_FENCE_LANGS:
            continue
        command = line.strip()
        named_here = BARE_INTERPRETER_RE.match(command) and (
            set(SCRIPT_NAME_RE.findall(command)) & repo_examples
        )
        if INTERPRETER_PATH_RE.match(command) or named_here:
            offenders.append(f"{relative(path)}:{number}: {command}")
    return offenders


def test_fenced_run_commands_go_through_uv():
    """No shell fence may run a repository example outside uv.

    The filename shape is what the article run steps reach for when they are
    written from memory rather than from the example index, so it needs its own
    scan of the fenced blocks.
    """
    offenders = []
    for path in uv_gate_files():
        if path.suffix == ".md":
            offenders += fenced_run_lines(path)

    assert not offenders, "run every documented example with uv:\n" + "\n".join(offenders)


# --- end to end: the scripts that need no connection -------------------------


@pytest.mark.parametrize("script", OFFLINE_EXAMPLES)
def test_offline_example_runs_end_to_end(script: str, tmp_path: pathlib.Path):
    """Network-free examples run for real, so their whole path is covered.

    ``composed_family_tag_roles`` and ``environment_apt_proxy`` inject the test
    framework's ``SimulatedHost`` via ``run``'s ``host_factory``,
    ``action_in_deploy_guard`` aborts during prepare before any transport
    opens and ``action_wait_for_connection`` overrides ``connect`` on stand-in
    hosts, so none contacts a host. The inventory-reading examples are handed a
    synthetic stand-in roster in a temporary directory, never the repository's
    ``inventory.json``.
    """
    (tmp_path / "inventory.json").write_text(
        json.dumps(OFFLINE_INVENTORY), encoding="utf-8"
    )
    completed = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / script),
            *OFFLINE_EXAMPLE_ARGS.get(script, []),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, (
        f"{script} exited {completed.returncode}\n"
        f"--- stdout ---\n{completed.stdout}\n--- stderr ---\n{completed.stderr}"
    )
    assert completed.stdout, f"{script} produced no output"
    # A guarded failure is printed; an uncaught one dumps a traceback.
    assert "Traceback" not in completed.stdout + completed.stderr


# --- the apt-proxy demo's own roster ----------------------------------------

# The demo reads the inventory file named by ``--inventory`` like every other
# example, so these two shapes are what a reader's file could hold: the same
# first host of each family, with extra servers of every family appended.
APT_PROXY_ROSTERS: dict[str, list[dict]] = {
    "one-each": [
        {"host": "u1", "family": "Ubuntu", "connection": {}},
        {"host": "r1", "family": "RedHat", "connection": {}},
        {"host": "a1", "family": "Alpine", "connection": {}},
    ],
    "three-each": [
        {"host": "u1", "family": "Ubuntu", "connection": {}},
        {"host": "r1", "family": "RedHat", "connection": {}},
        {"host": "a1", "family": "Alpine", "connection": {}},
        {"host": "u2", "family": "Ubuntu", "connection": {}},
        {"host": "r2", "family": "RedHat", "connection": {}},
        {"host": "a2", "family": "Alpine", "connection": {}},
        {"host": "u3", "family": "Ubuntu", "connection": {}},
        {"host": "r3", "family": "RedHat", "connection": {}},
        {"host": "a3", "family": "Alpine", "connection": {}},
    ],
}

# The two lines naming the loaded roster come first; everything from this header
# on is what the run itself produced.
RUN_MARKER = "== Plan (prepare phase, --dry) =="


def run_with_roster(
    script: str, roster: list[dict], directory: pathlib.Path
) -> dict[str, str]:
    """Run *script* with *roster* as the inventory file named by ``--inventory``.

    The working directory holds the file the flag points at, so the project root
    the example derives from ``__file__`` keeps ``SimulatedHost`` importable
    while no demo host is read or contacted. Returns the loaded-roster text and
    the run text separately.
    """
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "inventory.json").write_text(json.dumps(roster), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(REPO_ROOT / script), "--inventory", "inventory.json"],
        cwd=directory,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, (
        f"{script} exited {completed.returncode} in {directory}\n"
        f"--- stdout ---\n{completed.stdout}\n--- stderr ---\n{completed.stderr}"
    )
    assert RUN_MARKER in completed.stdout, completed.stdout
    head, _, run = completed.stdout.partition(RUN_MARKER)
    return {"roster": head, "run": RUN_MARKER + run}


def test_the_apt_proxy_demo_runs_one_host_per_family(tmp_path: pathlib.Path):
    """The demo's asserted counts are its own selection, not the file's size.

    Its in-script assertions pin one Ubuntu host's worth of rendered commands,
    so it narrows the roster it loads to the first host of each family. Hand it
    three servers per family and the plan, the log and the final state have to
    come back identical to the single-host run -- otherwise a reader who adds
    machines to ``inventory.json`` fails the suite over a demonstration that
    never contacts them.
    """
    narrow = run_with_roster(
        APT_PROXY_EXAMPLE, APT_PROXY_ROSTERS["one-each"], tmp_path / "one-each"
    )
    wide = run_with_roster(
        APT_PROXY_EXAMPLE, APT_PROXY_ROSTERS["three-each"], tmp_path / "three-each"
    )

    # The extra hosts are reported as loaded, then dropped from the run: every
    # line there is prefixed with the host it belongs to.
    for extra in ("u2", "u3", "r2", "r3", "a2", "a3"):
        assert extra in wide["roster"], wide["roster"]
        assert f"{extra}:" not in wide["run"], wide["run"]

    assert wide["run"] == narrow["run"], (
        f"--- one host per family ---\n{narrow['run']}\n"
        f"--- three hosts per family ---\n{wide['run']}"
    )
    # The five commands one Ubuntu host contributes: the sources upload, its
    # elevated install, the index refresh, the agent install, the curl install.
    assert narrow["run"].count("\n    $ ") == 5


# --- the family-env demo's per-family dispatch -------------------------------


def test_the_family_env_demo_dispatches_per_family():
    """The install/remove pair is the family's own operation, env on install only.

    The deploy branches on static inventory data, so a drain with a family
    stand-in pins the whole stream: two requests per family -- the install
    carrying ``INSTALL_ENV`` under the family's escalator, the removal carrying
    none -- and an empty stream for a family no branch covers.
    """
    module = import_example(
        EXAMPLES_ROOT / "core" / "environment" / "environment_family_env.py"
    )
    escalators = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}
    operations = {
        "Ubuntu": apt.packages,
        "RedHat": dnf.packages,
        "Alpine": apk.packages,
    }
    for family, func in operations.items():
        requests = requests_in(list(module.deploy(Host(name="h1", family=family))))
        escalator = escalators[family]
        assert [request.name for request in requests] == [
            "Install tree with the demo environment",
            "Remove tree again (no environment)",
        ]
        assert all(request.func is func for request in requests)
        assert requests[0].kwargs == {"packages": ("tree",)}
        assert requests[1].kwargs == {"packages": ("tree",), "present": False}
        # The install carries the demo environment; the removal carries none.
        assert requests[0].env == module.INSTALL_ENV
        assert requests[1].env == ()
        assert getattr(requests[0], escalator).elevates()
        assert getattr(requests[1], escalator).elevates()

    # A family no branch covers plans nothing.
    assert list(module.deploy(Host(name="h1", family="Debian"))) == []


# --- the when-guard demo's cleanup guard -------------------------------------


def test_the_when_guard_cleanup_carries_the_role_level_guard():
    """Cleanup skips an unsupported family before its service arms can match.

    ``is_systemd`` is spelled "not Alpine", so without the role-level
    ``is_supported`` wrapper the cleanup pass would run systemd stop/disable
    against any unknown family the deploy itself skips. Every cleanup request
    must carry the wrapper predicate before its own guards.
    """
    module = import_example(
        EXAMPLES_ROOT / "core" / "composition" / "composed_when_guard.py"
    )
    requests = requests_in(
        list(module.cleanup(Host(name="odd1", family="Debian")))
    )

    assert requests
    assert all(
        request.when and request.when[0] is module.is_supported
        for request in requests
    )


# --- the firewall demo's nat hand-back ---------------------------------------


def test_the_firewall_undo_deletes_the_redirects_it_inserted():
    """The undo's deletes are the exact inverse of the template's ``-I`` pair.

    The nat half of ``firewall.bash`` inserts two redirects per forwarded port;
    the hand-back must delete both chains' rules with the same match spec --
    ``extras`` carries the ``--dport`` text so a port range renders as the
    script wrote it -- and gate each delete on the fact, so a host that never
    carried the rules plans nothing. The stream order is what a re-run depends
    on: the service stops before its redirects go, and both files are removed
    before the reload that forgets the unit.
    """
    module = import_example(EXAMPLES_ROOT / "roles" / "firewall.py")
    vars_set = VarsSet(
        "firewall",
        {
            "web1": FirewallVars(
                forwarded_tcp_ports=({"src": 8080, "dest": 80},),
                forwarded_udp_ports=({"src": 5353, "dest": 53},),
            )
        },
    )
    requests = requests_in(
        list(module.undo_firewall(vars_set)(Host(name="web1", family="Ubuntu")))
    )

    assert [request.name for request in requests] == [
        "Stop and disable the firewall service.",
        "Delete the tcp 8080 redirect from PREROUTING.",
        "Delete the tcp 8080 redirect from OUTPUT.",
        "Delete the udp 5353 redirect from PREROUTING.",
        "Delete the udp 5353 redirect from OUTPUT.",
        "Remove the firewall unit file.",
        "Remove the firewall script.",
        "Reload systemd after removing the firewall unit.",
    ]
    deletes = [r for r in requests if r.kwargs.get("table") == "nat"]
    # The twin deletes per port: the same match spec, OUTPUT wearing the -o lo
    # the template gave it -- and every one a fact-gated removal, so a host
    # without the rule plans nothing.
    assert [
        (
            request.kwargs["chain"],
            request.kwargs["protocol"],
            request.kwargs.get("out_interface"),
            request.kwargs["extras"],
            request.kwargs["to_ports"],
        )
        for request in deletes
    ] == [
        ("PREROUTING", "tcp", None, "--dport 8080", "80"),
        ("OUTPUT", "tcp", "lo", "--dport 8080", "80"),
        ("PREROUTING", "udp", None, "--dport 5353", "53"),
        ("OUTPUT", "udp", "lo", "--dport 5353", "53"),
    ]
    assert all(request.kwargs["jump"] == "REDIRECT" for request in deletes)
    assert all(request.kwargs["present"] is False for request in deletes)


# --- the empty-inventory contract -------------------------------------------

ARTICLE_COMMONS = sorted((EXAMPLES_ROOT / "articles").glob("*/*_article_common.py"))

# Readers bring their own fleet: a fresh checkout may hold no host at all, and
# someone who runs only Ubuntu has no Alpine server. Every shape below is a
# complete, valid inventory of the kind a real reader could hand over.
INVENTORY_SHAPES: dict[str, list[dict]] = {
    "empty": [],
    "ubuntu-only": [{"host": "u1", "family": "Ubuntu", "connection": {}}],
    "redhat-only": [{"host": "r1", "family": "RedHat", "connection": {}}],
    "alpine-only": [{"host": "a1", "family": "Alpine", "connection": {}}],
    # One article selects a tagged fleet rather than a family, so the roster
    # that lets it work has to carry that role data.
    "crowdsec-fleet": [
        {
            "host": "security-hub",
            "family": "Ubuntu",
            "tags": ["crowdsec"],
            "connection": {},
            "crowdsec_role": "hub",
            "wg_address": "10.77.0.1/32",
            "wg_endpoint": "203.0.113.10:51820",
        },
        {
            "host": "security-spoke",
            "family": "Ubuntu",
            "tags": ["crowdsec"],
            "connection": {},
            "crowdsec_role": "spoke",
            "wg_address": "10.77.0.2/32",
        },
    ],
}


def article_loader(module):
    """The inventory loader an article module defines, however it is named."""
    for name, value in vars(module).items():
        if (
            name.endswith("inventory")
            and callable(value)
            and getattr(value, "__module__", "") == module.__name__
        ):
            return value
    return None


def article_runners(module):
    """The public preview/apply entrypoints a module hands its scripts."""
    runners = []
    for name, value in vars(module).items():
        if not name.startswith("execute") or not callable(value):
            continue
        if "apply_changes" in inspect.signature(value).parameters:
            runners.append(value)
    return runners


@pytest.mark.parametrize("path", ARTICLE_COMMONS, ids=relative)
def test_loading_any_inventory_selects_instead_of_failing(
    path: pathlib.Path, monkeypatch, tmp_path
):
    """No roster shape may turn an absent family into an error.

    Loading happens at import, so a loader that raised for a family the reader
    does not run would take every example -- and every pytest that imports it --
    down with it. A loader still has to select, so a filter that matched nothing
    on any roster is caught here too; a malformed fleet a reader *does* run
    stays an error, which is what the article's own suite pins.
    """
    module = import_example(path)
    loader = article_loader(module)
    if loader is None:
        pytest.skip(f"{relative(path)} loads no inventory")
    takes_path = any(
        parameter.kind is parameter.POSITIONAL_OR_KEYWORD
        for parameter in inspect.signature(loader).parameters.values()
    )

    def load(shape: str):
        file = tmp_path / f"{shape}.json"
        file.write_text(json.dumps(INVENTORY_SHAPES[shape]))
        if takes_path:
            return loader(file)
        monkeypatch.setattr(module, "INVENTORY_PATH", file)
        return loader()

    selected_families: set[str] = set()
    for shape in sorted(INVENTORY_SHAPES):
        selected = load(shape)
        assert isinstance(selected, list), f"{relative(path)}: {shape}"
        roster = {entry["host"] for entry in INVENTORY_SHAPES[shape]}
        assert {entry["host"] for entry in selected} <= roster, shape
        selected_families |= {entry["family"] for entry in selected}

    assert selected_families, f"{relative(path)} selects no family at all"


@pytest.mark.parametrize("path", ARTICLE_COMMONS, ids=relative)
async def test_the_runner_without_a_host_previews_and_applies_nothing(
    path: pathlib.Path, monkeypatch
):
    """An empty selection ends the run cleanly instead of crashing on it.

    These calls reach the real ``run``/``run_waves``, which contact nothing when
    the inventory is empty, so the proof stays offline while still exercising
    the path an apply run takes. A runner reports ``None`` when it did nothing:
    a report here would claim a preview or an apply that never had a host.
    """
    module = import_example(path)
    runners = article_runners(module)
    if not runners:
        pytest.skip(f"{relative(path)} defines no guarded runner")

    def deploy(_host):
        yield from ()

    monkeypatch.setattr(module, "INVENTORY", [], raising=False)
    loader = article_loader(module)
    if loader is not None:
        monkeypatch.setattr(module, loader.__name__, lambda *_args: [], raising=False)

    for runner in runners:
        # Each article hands its runner the inventory its own way.
        first = next(iter(inspect.signature(runner).parameters))
        if first == "inventory":
            report = await runner([], deploy, apply_changes=True)
        elif first == "deploy_factory":
            report = await runner(lambda *_args: deploy, apply_changes=True)
        else:
            report = await runner(deploy, apply_changes=True)
        assert report is None, f"{relative(path)}: {runner.__name__} ran without a host"
