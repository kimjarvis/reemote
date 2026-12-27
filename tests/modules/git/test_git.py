# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the git module: ``GitBranch``, ``GitConfig``,
``GitHeadDetached``, ``GitIsRepo``, ``GitLocalCommit``,
``GitRemoteBranchCommit``, ``GitRemoteUrl``, ``GitSshKeyConfigured``,
``GitStatus``, ``GitSubmodule``, ``GitTag`` and ``GitTrackingBranch``,
plus the ``config``, ``repo`` and ``worktree`` operations.

The migrated baseline fixtures and native coverage live in
``tests/fixtures/modules/git/``: every fact's rendered command and parse
behaviour (the ``heads/``/``tags/`` prefix strip, ``key=value`` splitting
and multi-valued keys, the SHA fullmatch gate, the tab-separated
``ls-remote`` row, the porcelain ``...`` upstream token, the tri-state,
state-map, summary and describe-splitting shapes, empty output and the
``shlex`` quoting), and every operation branch (``git.config`` scopes,
multi-value handling, the ``repo/.git`` gate, reasons and elevation;
``git.worktree`` create/remove/pull branches, errors and elevation;
``git.repo`` clone/reconcile/switch/pull/tag/submodule branches,
``clone=False``/``update=False``, errors and elevation).

This module keeps the pytest-only surface the fixture harness does not
model: the ``SimulatedHost`` fact seams and copy semantics, the
``gather_fact`` fan-out across hosts, command-descriptor rendering and
descriptor-level elevation, unknown ``**kwargs`` absorption, the
``send_command`` seam mutations, the end-to-end
``run``/``run_prepare``+``run_apply``/dry-run convergence flows, and the
public namespace exports. The baseline's
``user``/``group``/``ssh_keyscan`` options are intentionally dropped (see
the operation's docstring).
"""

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
from reemote.modules import git
from reemote.modules.git.git import (
    GitBranch,
    GitCheckoutCommand,
    GitCloneCommand,
    GitConfig,
    GitConfigCommand,
    GitFetchCommand,
    GitHeadDetached,
    GitIsRepo,
    GitLocalCommit,
    GitPullCommand,
    GitRemoteBranchCommit,
    GitRemoteSetUrlCommand,
    GitRemoteUrl,
    GitRepoPullCommand,
    GitSshKeyConfigured,
    GitStatus,
    GitSubmodule,
    GitSubmoduleUpdateCommand,
    GitTag,
    GitTrackingBranch,
    GitWorktreeAddCommand,
    GitWorktreeRemoveCommand,
)
from tests.simulated_host import SimulatedHost

# The baseline's own fixture SHA (tests/facts/git.GitLocalCommit,
# git.GitRemoteBranchCommit) and a 64-character SHA-256 digest.
SHA40 = "1a2b3c4d5e6f7890abcdef1234567890abcdef12"
SHA64 = "ab" * 32


# --- GitBranch ---------------------------------------------------------------


async def test_git_branch_reads_the_simulated_seam():
    host = SimulatedHost(name="h", git_branches={"/srv/app": "develop"})
    assert await GitBranch.process(host, "/srv/app") == "develop"
    # An unknown repo reads as "", like the short-circuited guard; the
    # seam defaults to {}: a simulated machine with no repositories.
    assert await GitBranch.process(host, "/srv/other") == ""
    assert await GitBranch.process(SimulatedHost(name="h"), "/srv/app") == ""


async def test_git_branch_gathers_across_hosts():
    # gather_fact forwards the repo argument to every host's process and
    # keys the results by host name.
    hosts = [
        SimulatedHost(name="web1", git_branches={"/srv/app": "main"}),
        SimulatedHost(name="web2", git_branches={"/srv/app": "develop"}),
    ]
    assert await gather_fact(hosts, GitBranch, "/srv/app") == {
        "web1": "main",
        "web2": "develop",
    }


# --- GitConfig ---------------------------------------------------------------


async def test_git_config_reads_the_simulated_seam():
    host = SimulatedHost(
        name="h",
        git_configs={
            "/srv/app": {"user.email": ["app@example.com"]},
            "global": {"user.name": ["kim"]},
            "system": {"core.pager": ["less"]},
        },
    )
    # Repo scope, global scope and system scope each read their own key,
    # projected from the mutated dict store into entry lists.
    assert await GitConfig.process(host, "/srv/app") == [
        {"key": "user.email", "values": ["app@example.com"]}
    ]
    assert await GitConfig.process(host) == [{"key": "user.name", "values": ["kim"]}]
    assert await GitConfig.process(host, system=True) == [
        {"key": "core.pager", "values": ["less"]}
    ]
    # An unknown scope reads as []; the seam defaults to {} everywhere.
    assert await GitConfig.process(host, "/srv/other") == []
    assert await GitConfig.process(SimulatedHost(name="h")) == []


async def test_git_config_seam_returns_a_copy():
    host = SimulatedHost(
        name="h", git_configs={"/srv/app": {"user.email": ["app@example.com"]}}
    )
    config = await GitConfig.process(host, "/srv/app")
    config[0]["values"].append("mutated@example.com")
    config.append({"key": "extra", "values": ["leak"]})
    # The simulated state is untouched: both the entry dicts and the value
    # lists are copied on read.
    assert host.git_configs["/srv/app"] == {"user.email": ["app@example.com"]}


# --- GitHeadDetached ---------------------------------------------------------


async def test_git_head_detached_reads_the_simulated_seam():
    host = SimulatedHost(
        name="h", git_head_detached={"/srv/app": True, "/srv/clean": False}
    )
    assert await GitHeadDetached.process(host, "/srv/app") is True
    assert await GitHeadDetached.process(host, "/srv/clean") is False
    # An unknown repo reads as None (undetermined); the seam defaults to {}.
    assert await GitHeadDetached.process(host, "/srv/other") is None
    assert (
        await GitHeadDetached.process(SimulatedHost(name="h"), "/srv/app") is None
    )


# --- GitIsRepo ---------------------------------------------------------------


async def test_git_is_repo_reads_the_simulated_seam():
    host = SimulatedHost(name="h", git_repos={"/srv/app"})
    assert await GitIsRepo.process(host, "/srv/app") is True
    # A path absent from the set reads as False; the seam defaults to empty.
    assert await GitIsRepo.process(host, "/srv/other") is False
    assert await GitIsRepo.process(SimulatedHost(name="h"), "/srv/app") is False


# --- GitLocalCommit ----------------------------------------------------------


async def test_git_local_commit_reads_the_simulated_seam():
    host = SimulatedHost(name="h", git_local_commits={"/srv/app": {"HEAD": SHA40}})
    assert await GitLocalCommit.process(host, "/srv/app") == SHA40
    # An unknown ref, repo or an unseeded host reads as None, like the
    # swallowed rev-parse failure.
    assert await GitLocalCommit.process(host, "/srv/app", "mybranch") is None
    assert await GitLocalCommit.process(host, "/srv/other") is None
    assert await GitLocalCommit.process(SimulatedHost(name="h"), "/srv/app") is None


# --- GitRemoteBranchCommit ---------------------------------------------------


async def test_git_remote_branch_commit_reads_the_simulated_seam():
    host = SimulatedHost(
        name="h",
        git_remote_commits={
            "/srv/app": {
                "origin": {"main": SHA40, "HEAD": SHA64},
                "upstream": {"main": SHA64},
            }
        },
    )
    assert (
        await GitRemoteBranchCommit.process(host, "/srv/app", branch="main") == SHA40
    )
    assert await GitRemoteBranchCommit.process(host, "/srv/app") == SHA64
    assert (
        await GitRemoteBranchCommit.process(host, "/srv/app", "upstream", "main")
        == SHA64
    )
    # An unknown repo, remote or branch reads as None; so does a falsy
    # branch keyed as "HEAD" on a remote without it.
    assert (
        await GitRemoteBranchCommit.process(host, "/srv/other", branch="main")
        is None
    )
    assert (
        await GitRemoteBranchCommit.process(host, "/srv/app", "fork", "main") is None
    )
    assert (
        await GitRemoteBranchCommit.process(SimulatedHost(name="h"), "/srv/app")
        is None
    )


# --- GitRemoteUrl ------------------------------------------------------------


async def test_git_remote_url_reads_the_simulated_seam():
    host = SimulatedHost(
        name="h",
        git_remote_urls={
            "/srv/app": {
                "origin": {
                    "fetch": "git@github.com:acme/app.git",
                    "push": "ssh://git@push.example.com/acme/app.git",
                }
            }
        },
    )
    assert (
        await GitRemoteUrl.process(host, "/srv/app")
        == "git@github.com:acme/app.git"
    )
    # push=True resolves the "push" kind, a distinct URL from the fetch one.
    assert await GitRemoteUrl.process(host, "/srv/app", push=True) == (
        "ssh://git@push.example.com/acme/app.git"
    )
    # An unknown repo, remote or kind reads as None.
    assert await GitRemoteUrl.process(host, "/srv/app", "fork") is None
    assert await GitRemoteUrl.process(host, "/srv/other") is None
    assert await GitRemoteUrl.process(SimulatedHost(name="h"), "/srv/app") is None


async def test_git_remote_url_gathers_across_hosts():
    # gather_fact forwards the repo argument to every host's process.
    hosts = [
        SimulatedHost(
            name="web1",
            git_remote_urls={"/srv/app": {"origin": {"fetch": "git@h1:app.git"}}},
        ),
        SimulatedHost(
            name="web2",
            git_remote_urls={"/srv/app": {"origin": {"fetch": "git@h2:app.git"}}},
        ),
    ]
    assert await gather_fact(hosts, GitRemoteUrl, "/srv/app") == {
        "web1": "git@h1:app.git",
        "web2": "git@h2:app.git",
    }


# --- GitSshKeyConfigured -----------------------------------------------------


async def test_git_ssh_key_configured_reads_the_simulated_seam():
    host = SimulatedHost(name="h", git_ssh_authenticated={"git@github.com"})
    # The default user is git, so the probed target is "git@github.com".
    assert await GitSshKeyConfigured.process(host, "github.com") is True
    # A different user builds a different target, absent from the set -> False.
    assert await GitSshKeyConfigured.process(host, "github.com", "deploy") is False
    # An unseeded host authenticates nothing.
    assert (
        await GitSshKeyConfigured.process(SimulatedHost(name="h"), "github.com")
        is False
    )


# --- GitStatus ---------------------------------------------------------------


async def test_git_status_reads_the_simulated_seam():
    host = SimulatedHost(
        name="h",
        git_statuses={
            "/srv/app": {
                "dirty": True,
                "staged": [],
                "unstaged": ["app.py"],
                "untracked": [],
            }
        },
    )
    assert await GitStatus.process(host, "/srv/app") == {
        "dirty": True,
        "staged": [],
        "unstaged": ["app.py"],
        "untracked": [],
    }
    clean = {"dirty": False, "staged": [], "unstaged": [], "untracked": []}
    # An unknown repo reads as a clean summary; the seam defaults to {}.
    assert await GitStatus.process(host, "/srv/other") == clean
    assert await GitStatus.process(SimulatedHost(name="h"), "/srv/app") == clean


async def test_git_status_seam_returns_a_copy():
    host = SimulatedHost(
        name="h",
        git_statuses={
            "/srv/app": {
                "dirty": True,
                "staged": ["a.py"],
                "unstaged": [],
                "untracked": ["b.py"],
            }
        },
    )
    status = await GitStatus.process(host, "/srv/app")
    status["staged"].append("mutated.py")
    status["untracked"] = ["leak"]
    # The simulated state is untouched: the summary and its lists are copied.
    assert host.git_statuses["/srv/app"] == {
        "dirty": True,
        "staged": ["a.py"],
        "unstaged": [],
        "untracked": ["b.py"],
    }


# --- GitSubmodule ------------------------------------------------------------


async def test_git_submodule_reads_the_simulated_seam():
    host = SimulatedHost(
        name="h",
        git_submodules={
            "/srv/app": [
                {
                    "path": "vendor/foo",
                    "sha": SHA40,
                    "state": "synced",
                    "describe": "heads/main",
                }
            ]
        },
    )
    assert await GitSubmodule.process(host, "/srv/app") == [
        {
            "path": "vendor/foo",
            "sha": SHA40,
            "state": "synced",
            "describe": "heads/main",
        }
    ]
    # An unknown repo reads as []; the seam defaults to {}.
    assert await GitSubmodule.process(host, "/srv/other") == []
    assert (
        await GitSubmodule.process(SimulatedHost(name="h"), "/srv/app") == []
    )


async def test_git_submodule_seam_returns_a_copy():
    host = SimulatedHost(
        name="h",
        git_submodules={
            "/srv/app": [
                {
                    "path": "vendor/foo",
                    "sha": SHA40,
                    "state": "synced",
                    "describe": None,
                }
            ]
        },
    )
    rows = await GitSubmodule.process(host, "/srv/app")
    rows[0]["state"] = "mutated"
    rows.append({"path": "leak", "sha": "", "state": "", "describe": None})
    # The simulated state is untouched: each row dict is copied on read.
    assert host.git_submodules["/srv/app"] == [
        {
            "path": "vendor/foo",
            "sha": SHA40,
            "state": "synced",
            "describe": None,
        }
    ]


# --- GitTag ------------------------------------------------------------------


async def test_git_tag_reads_the_simulated_seam():
    host = SimulatedHost(
        name="h", git_tags={"/srv/app": [{"name": "v1.0.0"}, {"name": "v1.0.1"}]}
    )
    assert await GitTag.process(host, "/srv/app") == [
        {"name": "v1.0.0"},
        {"name": "v1.0.1"},
    ]
    # An unknown repo reads as []; the seam defaults to {} everywhere.
    assert await GitTag.process(host, "/srv/other") == []
    assert await GitTag.process(SimulatedHost(name="h"), "/srv/app") == []


async def test_git_tag_seam_returns_a_copy():
    host = SimulatedHost(name="h", git_tags={"/srv/app": [{"name": "v1.0.0"}]})
    tags = await GitTag.process(host, "/srv/app")
    tags[0]["name"] = "mutated"
    tags.append({"name": "v2.0.0"})
    # The simulated state is untouched: each entry dict is copied on read.
    assert host.git_tags["/srv/app"] == [{"name": "v1.0.0"}]


# --- GitTrackingBranch -------------------------------------------------------


async def test_git_tracking_branch_reads_the_simulated_seam():
    host = SimulatedHost(
        name="h", git_tracking_branches={"/srv/app": "origin/master"}
    )
    assert await GitTrackingBranch.process(host, "/srv/app") == "origin/master"
    # An unknown repo reads as None, like a branch without an upstream;
    # the seam defaults to {} everywhere.
    assert await GitTrackingBranch.process(host, "/srv/other") is None
    assert (
        await GitTrackingBranch.process(SimulatedHost(name="h"), "/srv/app") is None
    )


# --- Namespace exports -------------------------------------------------------


def test_git_namespace_exports_every_fact():
    # The package, the module and the top-level package all reach the
    # same twelve fact classes and the four TypedDict result shapes.
    for name in (
        "GitBranch",
        "GitConfig",
        "GitConfigItem",
        "GitHeadDetached",
        "GitIsRepo",
        "GitLocalCommit",
        "GitRemoteBranchCommit",
        "GitRemoteUrl",
        "GitSshKeyConfigured",
        "GitStatus",
        "GitStatusSummary",
        "GitSubmodule",
        "GitSubmoduleStatus",
        "GitTag",
        "GitTagInfo",
        "GitTrackingBranch",
    ):
        module_cls = getattr(git.git, name)
        assert getattr(git, name) is module_cls
        assert getattr(reemote, name) is module_cls
    assert reemote.git is git


def test_git_namespace_exports_the_config_operation_and_descriptor():
    # The operation is reached through the namespace and the package
    # (git.config), never the top level; the descriptor is re-exported at
    # all three sites like the other command descriptors.
    assert git.config is git.git.config
    assert git.GitConfigCommand is git.git.GitConfigCommand
    assert reemote.GitConfigCommand is git.git.GitConfigCommand
    assert not hasattr(reemote, "config")


def test_git_namespace_exports_the_worktree_operation_and_descriptors():
    # ``git.worktree`` is reached through the namespace and the package, never
    # the top level; its three command descriptors are re-exported at all
    # three sites like the other descriptors.
    assert git.worktree is git.git.worktree
    for name in (
        "GitWorktreeAddCommand",
        "GitWorktreeRemoveCommand",
        "GitPullCommand",
    ):
        module_cls = getattr(git.git, name)
        assert getattr(git, name) is module_cls
        assert getattr(reemote, name) is module_cls
    assert not hasattr(reemote, "worktree")


# --- config operation --------------------------------------------------------

# The baseline's git.config fixtures render the scope selector first, then --add
# for a multi-valued key, then the key and value. reemote shlex-quotes the
# value (the baseline wraps it in literal double quotes), so a plain value renders
# bare -- command parity holds for ordinary keys and values.
GIT_CONFIG_GLOBAL_SHELL = "git config --global key value"
GIT_CONFIG_SYSTEM_SHELL = "git config --system key value"
GIT_CONFIG_ADD_SHELL = "git config --global --add key value"
GIT_CONFIG_LOCAL_SHELL = "cd /my/repo && git config --local key value"


async def materialize_config(host: Host, **kwargs):
    """Run ``git.config`` against a fresh cache; return ``(ctx, commands)``."""
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [cmd async for cmd in git.config(ctx, **kwargs)]
    return ctx, commands


def test_git_config_command_renders_the_scopes():
    assert GitConfigCommand(key="key", value="value").shell() == GIT_CONFIG_GLOBAL_SHELL
    assert (
        GitConfigCommand(key="key", value="value", system=True).shell()
        == GIT_CONFIG_SYSTEM_SHELL
    )
    assert (
        GitConfigCommand(key="key", value="value", multi_value=True).shell()
        == GIT_CONFIG_ADD_SHELL
    )
    assert (
        GitConfigCommand(key="key", value="value", repo="/my/repo").shell()
        == GIT_CONFIG_LOCAL_SHELL
    )


def test_git_config_command_quotes_key_value_and_repo():
    # The baseline's set_key_needs_quotes / set_repo_needs_quotes /
    # set_multivalue_needs_quotes fixtures: a key or repo carrying shell
    # metacharacters is shlex-quoted, so it is read literally rather than
    # executed.
    assert (
        GitConfigCommand(
            key="user.name; whoami", value="Anon", repo="/my/repo"
        ).shell()
        == "cd /my/repo && git config --local 'user.name; whoami' Anon"
    )
    assert (
        GitConfigCommand(
            key="user.name", value="Anon", repo="/my repo; whoami"
        ).shell()
        == "cd '/my repo; whoami' && git config --local user.name Anon"
    )
    assert (
        GitConfigCommand(
            key="url.evil; whoami.insteadOf",
            value="git://new",
            multi_value=True,
            repo="/my repo",
        ).shell()
        == "cd '/my repo' && git config --local --add "
        "'url.evil; whoami.insteadOf' git://new"
    )


def test_git_config_command_elevates_as_a_whole_under_sudo():
    # command_shell prefixes the whole rendered shell with sudo, exactly as
    # it does for any descriptor.
    assert (
        command_shell(GitConfigCommand(key="key", value="value"), sudo=True)
        == f"sudo {GIT_CONFIG_GLOBAL_SHELL}"
    )


async def test_git_config_absorbs_unknown_kwargs():
    # **kwargs mirrors the baseline's global-arguments slot; op() already strips
    # the name/sudo/su meta-parameters, the rest is ignored.
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize_config(
        host, key="key", value="value", future_flag=True
    )
    assert commands == [GitConfigCommand(key="key", value="value")]


async def test_git_config_simulated_seam_sets_and_adds():
    # send_command maps GitConfigCommand onto git_configs: a single-valued
    # write replaces the key's list (idempotently), a multi_value write
    # appends, and each scope keys its own sentinel or repo path.
    host = SimulatedHost(name="h")
    await send_command(host, GitConfigCommand(key="key", value="value"))
    assert host.git_configs == {"global": {"key": ["value"]}}
    await send_command(host, GitConfigCommand(key="key", value="value"))
    assert host.git_configs == {"global": {"key": ["value"]}}
    await send_command(host, GitConfigCommand(key="multi", value="a", multi_value=True))
    await send_command(host, GitConfigCommand(key="multi", value="b", multi_value=True))
    await send_command(host, GitConfigCommand(key="multi", value="a", multi_value=True))
    assert host.git_configs["global"]["multi"] == ["a", "b"]
    await send_command(host, GitConfigCommand(key="k", value="v", system=True))
    assert host.git_configs["system"] == {"k": ["v"]}
    await send_command(host, GitConfigCommand(key="k", value="v", repo="/srv/app"))
    assert host.git_configs["/srv/app"] == {"k": ["v"]}


async def test_git_config_end_to_end_set_then_noop():
    # Through run(): the first apply sets the global config into the
    # simulated state; a second run reads it back and is a no-op.

    def deploy(host):
        yield op(git.config, name="Set the global user name", key="user.name", value="kim")

    host = SimulatedHost(name="h")

    def factory(entry):
        return host  # reuse ONE host so the second run sees the first's write

    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], deploy, host_factory=factory
    )
    assert plans["h"][0].changed
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (GitConfigCommand(key="user.name", value="kim"),)
    assert host.git_configs == {"global": {"user.name": ["kim"]}}
    assert "$ git config --global user.name kim" in format_log(report, show_commands=True)

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == "git config user.name is set to kim"


async def test_git_config_end_to_end_mixed_case_key_converges():
    # git reports section/variable names lowercased; a mixed-case write lands
    # under that canonical spelling in the simulated store and the second run
    # matches it through key normalization, as real git does.

    def deploy(host):
        yield op(
            git.config,
            name="Set the default branch",
            key="init.defaultBranch",
            value="main",
        )

    host = SimulatedHost(name="h")

    def factory(entry):
        return host

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        GitConfigCommand(key="init.defaultBranch", value="main"),
    )
    assert host.git_configs == {"global": {"init.defaultbranch": ["main"]}}

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == "git config init.defaultBranch is set to main"

    # A mixed-case key already stored in the seam normalizes the same way.
    seeded = SimulatedHost(
        name="seeded", git_configs={"global": {"Init.DefaultBranch": ["main"]}}
    )
    ctx, commands = await materialize_config(
        seeded, key="init.defaultBranch", value="main"
    )
    assert commands == []
    assert not ctx.changed
    assert ctx.reason == "git config init.defaultBranch is set to main"


async def test_git_config_dry_run_sends_nothing():
    # dry=True materializes the plan (changed, one command) but mutates no
    # simulated state -- the write is only planned, never sent.

    def deploy(host):
        yield op(git.config, name="Set the global user name", key="user.name", value="kim")

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        deploy,
        dry=True,
        host_factory=lambda entry: host,
    )
    assert report is None
    assert plans["h"][0].changed
    assert plans["h"][0].commands == (GitConfigCommand(key="user.name", value="kim"),)
    assert host.git_configs == {}
    assert "changed" in format_plan(plans)


async def test_git_config_privilege_sudo_flows_into_the_log():
    # A repo --local or --system write often needs root: sudo=True prefixes
    # the whole shell in the apply log. The credential comes from the
    # inventory privilege, never the operation, and never appears in the log.

    def deploy(host):
        yield op(
            git.config,
            name="Set the system date format",
            key="log.date",
            value="iso",
            system=True,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], deploy)
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert "$ sudo git config --system log.date iso" in format_log(report, show_commands=True)
    assert host.git_configs == {"system": {"log.date": ["iso"]}}


# --- worktree operation ------------------------------------------------------

# The baseline's git.worktree renders ``cd <repo> && git worktree add ...`` to
# create, ``cd <worktree> && git worktree remove .`` to remove and
# ``cd <worktree> && git pull[...]`` to update. reemote shlex-quotes every
# operand (the baseline uses raw QuoteString interpolation), so plain paths quote
# to themselves and command parity holds for ordinary values.
GIT_WORKTREE_ADD_SHELL = "cd /srv/app && git worktree add /srv/wt"
GIT_WORKTREE_REMOVE_SHELL = "cd /srv/wt && git worktree remove ."
GIT_WORKTREE_PULL_SHELL = "cd /srv/wt && git pull"


async def materialize_worktree(host: Host, **kwargs):
    """Run ``git.worktree`` against a fresh cache; return ``(ctx, commands)``."""
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [cmd async for cmd in git.worktree(ctx, **kwargs)]
    return ctx, commands


def test_git_worktree_add_command_renders_flags():
    # The baseline's argument order: -b <new_branch> (or --detach when no new
    # branch), then --force, then the worktree path, then the commitish.
    assert GitWorktreeAddCommand(repo="/srv/app", worktree="/srv/wt").shell() == (
        GIT_WORKTREE_ADD_SHELL
    )
    assert GitWorktreeAddCommand(
        repo="/srv/app", worktree="/srv/wt", new_branch="feature"
    ).shell() == "cd /srv/app && git worktree add -b feature /srv/wt"
    assert GitWorktreeAddCommand(
        repo="/srv/app", worktree="/srv/wt", detached=True
    ).shell() == "cd /srv/app && git worktree add --detach /srv/wt"
    assert GitWorktreeAddCommand(
        repo="/srv/app", worktree="/srv/wt", force=True
    ).shell() == "cd /srv/app && git worktree add --force /srv/wt"
    assert GitWorktreeAddCommand(
        repo="/srv/app", worktree="/srv/wt", commitish="v1.0"
    ).shell() == "cd /srv/app && git worktree add /srv/wt v1.0"
    # new_branch wins over detached, and --force plus a commitish stack on top.
    assert GitWorktreeAddCommand(
        repo="/srv/app",
        worktree="/srv/wt",
        new_branch="feature",
        detached=True,
        force=True,
        commitish="main",
    ).shell() == "cd /srv/app && git worktree add -b feature --force /srv/wt main"


def test_git_worktree_remove_and_pull_commands_render():
    assert GitWorktreeRemoveCommand(worktree="/srv/wt").shell() == (
        GIT_WORKTREE_REMOVE_SHELL
    )
    assert GitWorktreeRemoveCommand(worktree="/srv/wt", force=True).shell() == (
        "cd /srv/wt && git worktree remove . --force"
    )
    assert GitPullCommand(worktree="/srv/wt").shell() == GIT_WORKTREE_PULL_SHELL
    assert GitPullCommand(worktree="/srv/wt", rebase=True).shell() == (
        "cd /srv/wt && git pull --rebase"
    )
    # A tracking-driven pull renders bare ``git pull`` (no operands); only an
    # explicit from_remote_branch names the remote and branch, as the baseline does.
    assert GitPullCommand(
        worktree="/srv/wt", from_remote_branch=("origin", "main")
    ).shell() == "cd /srv/wt && git pull origin main"


def test_git_worktree_commands_quote_operands_needing_it():
    # A repo, worktree, branch or commitish carrying shell metacharacters is
    # shlex-quoted so it is read literally, not executed.
    assert GitWorktreeAddCommand(
        repo="/my repo; whoami", worktree="/srv/wt"
    ).shell() == "cd '/my repo; whoami' && git worktree add /srv/wt"
    assert GitWorktreeAddCommand(
        repo="/srv/app", worktree="/srv/my wt", new_branch="fea ture"
    ).shell() == "cd /srv/app && git worktree add -b 'fea ture' '/srv/my wt'"
    assert GitPullCommand(
        worktree="/srv/wt", from_remote_branch=("my remote", "my branch")
    ).shell() == "cd /srv/wt && git pull 'my remote' 'my branch'"


def test_git_worktree_command_elevates_as_a_whole_under_sudo():
    # command_shell prefixes the whole rendered shell with sudo, exactly as it
    # does for any descriptor.
    assert command_shell(
        GitWorktreeAddCommand(repo="/srv/app", worktree="/srv/wt"), sudo=True
    ) == f"sudo {GIT_WORKTREE_ADD_SHELL}"


async def test_git_worktree_absorbs_unknown_kwargs():
    # **kwargs mirrors the baseline's global-arguments slot; op() already strips
    # name/sudo/su, the rest is ignored.
    host = SimulatedHost(name="h", directory_stats={"/srv/app/.git": {"mode": 755}})
    _ctx, commands = await materialize_worktree(
        host, worktree="/srv/wt", repo="/srv/app", future_flag=True
    )
    assert commands == [GitWorktreeAddCommand(repo="/srv/app", worktree="/srv/wt")]


async def test_git_worktree_simulated_seam_mutates_state():
    # send_command maps each descriptor onto the shared directory_stats / git_*
    # seams so a repeat operation reads the new state back.
    host = SimulatedHost(name="h")
    await send_command(host, GitWorktreeAddCommand(repo="/srv/app", worktree="/srv/wt"))
    assert host.directory_stats["/srv/wt"] == {"mode": 755}
    # A pull advances the tree's HEAD to the remote tip via its tracking branch.
    host.git_tracking_branches["/srv/wt"] = "origin/main"
    host.git_remote_commits["/srv/wt"] = {"origin": {"main": SHA40}}
    await send_command(host, GitPullCommand(worktree="/srv/wt"))
    assert host.git_local_commits["/srv/wt"]["HEAD"] == SHA40
    # A removal drops the directory so a repeat add would create it again.
    await send_command(host, GitWorktreeRemoveCommand(worktree="/srv/wt"))
    assert "/srv/wt" not in host.directory_stats


async def test_git_worktree_end_to_end_add_then_noop():
    # Through run(): the first apply registers the tree in directory_stats; a
    # second run sees it present and, with no tracking branch, is a no-op.

    def deploy(host):
        yield op(
            git.worktree,
            name="Add a worktree",
            worktree="/srv/wt",
            repo="/srv/app",
            assume_repo_exists=True,
        )

    host = SimulatedHost(name="h")

    def factory(entry):
        return host  # reuse ONE host so the second run sees the first's add

    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], deploy, host_factory=factory
    )
    assert plans["h"][0].changed
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        GitWorktreeAddCommand(repo="/srv/app", worktree="/srv/wt"),
    )
    assert host.directory_stats["/srv/wt"] == {"mode": 755}
    assert "$ cd /srv/app && git worktree add /srv/wt" in format_log(report, show_commands=True)

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == "worktree /srv/wt is not linked to a tracking branch"


async def test_git_worktree_dry_run_sends_nothing():
    # dry=True materializes the plan (changed, one command) but adds no
    # directory to the simulated state -- the write is only planned, never sent.

    def deploy(host):
        yield op(
            git.worktree,
            name="Add a worktree",
            worktree="/srv/wt",
            repo="/srv/app",
            assume_repo_exists=True,
        )

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        deploy,
        dry=True,
        host_factory=lambda entry: host,
    )
    assert report is None
    assert plans["h"][0].changed
    assert plans["h"][0].commands == (
        GitWorktreeAddCommand(repo="/srv/app", worktree="/srv/wt"),
    )
    assert "/srv/wt" not in host.directory_stats
    assert "changed" in format_plan(plans)


async def test_git_worktree_privilege_sudo_flows_into_the_log():
    # Adding/removing a worktree writes under the repository's .git, often
    # root-owned, so sudo=True prefixes the whole shell in the apply log. The
    # credential comes from the inventory privilege, never the operation.

    def deploy(host):
        yield op(
            git.worktree,
            name="Add a worktree",
            worktree="/srv/wt",
            repo="/srv/app",
            assume_repo_exists=True,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], deploy)
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert "$ sudo cd /srv/app && git worktree add /srv/wt" in format_log(report, show_commands=True)
    assert host.directory_stats["/srv/wt"] == {"mode": 755}


# --- repo operation ----------------------------------------------------------

# The baseline's git.repo renders ``cd <dest> && git clone <src> ... .`` because it
# first mkdir -p's ``dest`` and clones into ``.``. reemote deliberately drops
# the ensure-directory step (there is no files.directory to delegate to), so
# the clone descriptor names ``dest`` itself and needs no ``cd`` prefix. Every
# other verb keeps the baseline's ``cd <dest> &&`` shape, and the baseline's final
# ``chown -R <user>`` mutation and its ``ssh_keyscan`` preflight are dropped
# too (see the operation's docstring), so the parity assertions below compare
# only the git-side commands the baseline still emits.
GIT_CLONE_SHELL = "git clone myrepo /home/myrepo"
GIT_REMOTE_SET_URL_SHELL = "cd /home/myrepo && git remote set-url origin mynewremote"
GIT_FETCH_SHELL = "cd /home/myrepo && git fetch"
GIT_CHECKOUT_SHELL = "cd /home/myrepo && git checkout mybranch"
GIT_REPO_PULL_SHELL = "cd /home/myrepo && git pull"
GIT_SUBMODULE_SHELL = "cd /home/myrepo && git submodule update --init"


async def materialize_repo(host: Host, **kwargs):
    """Run ``git.repo`` against a fresh cache; return ``(ctx, commands)``."""
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [cmd async for cmd in git.repo(ctx, **kwargs)]
    return ctx, commands


def test_git_clone_command_renders_flags():
    # The baseline's clone.json / clone_depth.json / branch_pull.json fixtures
    # order the flags ``--depth N --branch B <dest>`` after the src, exactly
    # as reemote does -- but without the baseline's leading ``cd <dest> &&``
    # because the ensure-directory step is dropped.
    assert GitCloneCommand(src="myrepo", dest="/home/myrepo").shell() == (
        GIT_CLONE_SHELL
    )
    assert GitCloneCommand(
        src="myrepo", dest="/home/myrepo", branch="mybranch"
    ).shell() == "git clone myrepo --branch mybranch /home/myrepo"
    assert GitCloneCommand(
        src="myrepo", dest="/home/myrepo", branch="mybranch", depth=1
    ).shell() == "git clone myrepo --depth 1 --branch mybranch /home/myrepo"


def test_git_repo_reconcile_fetch_checkout_pull_commands_render():
    # Each verb's flag order matches the baseline's own rendered fixtures: --depth
    # first, then --tags (fetch only), then --rebase (pull only), then
    # --force.
    assert GitRemoteSetUrlCommand(
        dest="/home/myrepo", url="mynewremote"
    ).shell() == GIT_REMOTE_SET_URL_SHELL
    assert GitFetchCommand(dest="/home/myrepo").shell() == GIT_FETCH_SHELL
    assert GitFetchCommand(
        dest="/home/myrepo", depth=1, tags=True
    ).shell() == "cd /home/myrepo && git fetch --depth 1 --tags"
    assert GitFetchCommand(
        dest="/home/myrepo", tags=True, force=True
    ).shell() == "cd /home/myrepo && git fetch --tags --force"
    assert GitCheckoutCommand(
        dest="/home/myrepo", branch="mybranch"
    ).shell() == GIT_CHECKOUT_SHELL
    assert GitCheckoutCommand(
        dest="/home/myrepo", branch="mybranch", force=True
    ).shell() == "cd /home/myrepo && git checkout mybranch --force"
    assert GitRepoPullCommand(dest="/home/myrepo").shell() == GIT_REPO_PULL_SHELL
    assert GitRepoPullCommand(dest="/home/myrepo", depth=1).shell() == (
        "cd /home/myrepo && git pull --depth 1"
    )
    assert GitRepoPullCommand(dest="/home/myrepo", rebase=True).shell() == (
        "cd /home/myrepo && git pull --rebase"
    )
    # force=True and branch=... stack: branch is seam-only, never rendered.
    assert GitRepoPullCommand(
        dest="/home/myrepo", branch="mybranch", force=True
    ).shell() == "cd /home/myrepo && git pull --force"


def test_git_submodule_update_command_renders_recursion():
    assert GitSubmoduleUpdateCommand(dest="/home/myrepo").shell() == (
        GIT_SUBMODULE_SHELL
    )
    assert GitSubmoduleUpdateCommand(
        dest="/home/myrepo", recursive=True
    ).shell() == "cd /home/myrepo && git submodule update --init --recursive"


def test_git_repo_commands_quote_operands_needing_it():
    # The baseline's clone_src_needs_quotes / clone_branch_needs_quotes /
    # checkout_branch_needs_quotes fixtures: an operand carrying a shell
    # metacharacter is read literally, never executed. Plain URLs and paths
    # quote to themselves so command parity holds for ordinary values.
    assert GitCloneCommand(
        src="https://example.com/repo; cat /etc/passwd", dest="/home/myrepo"
    ).shell() == (
        "git clone 'https://example.com/repo; cat /etc/passwd' /home/myrepo"
    )
    assert GitCloneCommand(
        src="myrepo", dest="/home/myrepo", branch="main; rm -rf /"
    ).shell() == "git clone myrepo --branch 'main; rm -rf /' /home/myrepo"
    assert GitCheckoutCommand(
        dest="/home/myrepo", branch="feature/evil; rm -rf /"
    ).shell() == "cd /home/myrepo && git checkout 'feature/evil; rm -rf /'"
    assert GitRepoPullCommand(
        dest="/my repo; whoami"
    ).shell() == "cd '/my repo; whoami' && git pull"


def test_git_repo_command_elevates_as_a_whole_under_sudo():
    # command_shell prefixes the whole rendered shell with sudo, exactly as it
    # does for any descriptor.
    assert command_shell(
        GitCloneCommand(src="myrepo", dest="/home/myrepo"), sudo=True
    ) == f"sudo {GIT_CLONE_SHELL}"


async def test_git_repo_absorbs_unknown_kwargs():
    # **kwargs mirrors the baseline's global-arguments slot; op() already strips
    # name/sudo/su, the rest is ignored.
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize_repo(
        host, src="myrepo", dest="/home/myrepo", future_flag=True
    )
    assert commands == [GitCloneCommand(src="myrepo", dest="/home/myrepo")]


async def test_git_repo_simulated_seam_clone_and_pull_mutate_state():
    # send_command maps each descriptor onto the shared directory_stats /
    # git_* seams so a repeat operation reads the new state back: clone
    # materialises the repo and its .git, seeds origin, sets the branch;
    # set-url rewrites the origin; checkout advances GitBranch; pull
    # fast-forwards the local commit to the remote tip at the branch key.
    host = SimulatedHost(name="h")
    await send_command(
        host,
        GitCloneCommand(src="myrepo", dest="/home/myrepo", branch="mybranch"),
    )
    assert host.directory_stats["/home/myrepo"] == {"mode": 755}
    assert host.directory_stats["/home/myrepo/.git"] == {"mode": 755}
    assert "/home/myrepo" in host.git_repos
    assert host.git_configs["/home/myrepo"]["remote.origin.url"] == ["myrepo"]
    assert host.git_branches["/home/myrepo"] == "mybranch"

    await send_command(
        host, GitRemoteSetUrlCommand(dest="/home/myrepo", url="mynewremote")
    )
    assert host.git_configs["/home/myrepo"]["remote.origin.url"] == ["mynewremote"]

    await send_command(
        host, GitCheckoutCommand(dest="/home/myrepo", branch="other")
    )
    assert host.git_branches["/home/myrepo"] == "other"

    # A pull fast-forwards only when the remote tip is seeded at that key.
    host.git_remote_commits["/home/myrepo"] = {"origin": {"mybranch": SHA64}}
    await send_command(
        host, GitRepoPullCommand(dest="/home/myrepo", branch="mybranch")
    )
    assert host.git_local_commits["/home/myrepo"]["mybranch"] == SHA64

    # fetch and submodule update have no observable effect: they touch state
    # no migrated fact reads back.
    await send_command(host, GitFetchCommand(dest="/home/myrepo", tags=True))
    await send_command(
        host, GitSubmoduleUpdateCommand(dest="/home/myrepo", recursive=True)
    )


async def test_git_repo_end_to_end_clone_then_noop():
    # Through run(): the first apply clones into the simulated state; a
    # second run sees the .git directory present, origin reconciled and the
    # branch already checked out (pull=False keeps the flow to the clone and
    # the following no-op), so no commands are sent.

    def deploy(host):
        yield op(
            git.repo,
            name="Clone the app repo",
            src="myrepo",
            dest="/home/myrepo",
            branch="mybranch",
            pull=False,
        )

    host = SimulatedHost(name="h")

    def factory(entry):
        return host  # reuse ONE host so the second run sees the first's clone

    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], deploy, host_factory=factory
    )
    assert plans["h"][0].changed
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        GitCloneCommand(src="myrepo", dest="/home/myrepo", branch="mybranch"),
    )
    assert host.directory_stats["/home/myrepo/.git"] == {"mode": 755}
    assert "$ git clone myrepo --branch mybranch /home/myrepo" in format_log(report, show_commands=True)

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.commands == ()


async def test_git_repo_end_to_end_clone_false_update_false_is_a_noop():
    # Both flags survive op() request construction and hashing. Against an
    # existing checkout the apply phase sends nothing and changes no state.

    def deploy(host):
        yield op(
            git.repo,
            name="Require the local app checkout",
            src="mynewremote",
            dest="/home/myrepo",
            branch="master",
            clone=False,
            update=False,
        )

    host = SimulatedHost(
        name="h",
        directory_stats={"/home/myrepo/.git": {"mode": 755}},
        git_configs={"/home/myrepo": {"remote.origin.url": ["myoldremote"]}},
        git_branches={"/home/myrepo": "master"},
    )
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        deploy,
        host_factory=lambda entry: host,
    )
    assert not plans["h"][0].changed
    (entry,) = report.log
    assert not entry.changed
    assert entry.commands == ()
    assert entry.reason == "updates are disabled"
    assert host.git_configs["/home/myrepo"]["remote.origin.url"] == ["myoldremote"]


async def test_git_repo_dry_run_sends_nothing():
    # dry=True materialises the plan (changed, one clone command) but mutates
    # no simulated state -- the clone is only planned, never sent.

    def deploy(host):
        yield op(
            git.repo,
            name="Clone the app repo",
            src="myrepo",
            dest="/home/myrepo",
            pull=False,
        )

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        deploy,
        dry=True,
        host_factory=lambda entry: host,
    )
    assert report is None
    assert plans["h"][0].changed
    assert plans["h"][0].commands == (
        GitCloneCommand(src="myrepo", dest="/home/myrepo"),
    )
    assert host.directory_stats == {}
    assert "changed" in format_plan(plans)


async def test_git_repo_privilege_sudo_flows_into_the_log():
    # Cloning into /srv (root-owned) needs sudo=True; the whole shell is
    # prefixed in the apply log. The credential comes from the inventory
    # privilege, never the operation, and never appears in the log.

    def deploy(host):
        yield op(
            git.repo,
            name="Clone into /srv",
            src="myrepo",
            dest="/srv/app",
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], deploy)
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert "$ sudo git clone myrepo /srv/app" in format_log(report, show_commands=True)
    assert host.directory_stats["/srv/app/.git"] == {"mode": 755}
