# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Pytest coverage for the npm module beyond the fixture cases.

Fact parsing and commands, operation command rendering, idempotence, pins,
``latest``, removal, ``package_json``, ``ci`` and validation errors live in
``tests/fixtures/modules/npm``. These tests keep what the fixture harness
does not model: pure private helpers, public exports, the ``SimulatedHost``
seams and copy/fan-out semantics, unknown ``**kwargs`` absorption,
real-transport option threading, and end-to-end convergence through
``run_prepare`` + ``run_apply`` and ``run`` (including dry runs).

``asyncio_mode = "auto"`` lets the async tests run without decorators.
"""

import shlex

import pytest

import reemote
from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    format_log,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import Host
from reemote.modules import npm
from reemote.modules.npm.npm import (
    NpmCiCommand,
    NpmInstallCommand,
    NpmOutdated,
    NpmOutdatedInfo,
    NpmPackageInfo,
    NpmPackageJsonCommand,
    NpmPackages,
    NpmRemoveCommand,
    NpmUpdateCommand,
    _environment_key,
    _is_version_glob,
    _npm_env,
    _npm_package_spec,
    _npm_split_spec,
    _pin_satisfied_by,
    _pin_satisfied_by_any,
    _split_version,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Returns fixed stdout from ``run_shell``, recording the shell it was
    given so the command parity checks can assert on it."""

    def __init__(self, stdout: str):
        super().__init__(name="canned")
        self._stdout = stdout
        self.last_shell: str | None = None

    async def run_shell(self, shell: str) -> str:
        self.last_shell = shell
        return self._stdout


def _entry(name: str, version: str) -> NpmPackageInfo:
    """One installed ``NpmPackageInfo`` entry, spelled once per test."""
    return {"name": name, "version": version}


# --- Shared helpers -----------------------------------------------------------


def test_split_version_splits_at_the_last_equals():
    """reemote's one user-facing pin spelling, shared with apt/dnf/apk: the
    split is at the *last* ``=``, so a version carrying one stays whole, and
    a scoped name is not cut at its leading ``@``."""
    assert _split_version("node-sass") == ("node-sass", None)
    assert _split_version("node-sass=9.0.0") == ("node-sass", "9.0.0")
    assert _split_version("@qwen-code/qwen-code=0.8.2") == (
        "@qwen-code/qwen-code",
        "0.8.2",
    )
    assert _split_version("odd=1=2") == ("odd=1", "2")


def test_npm_package_spec_translates_the_pin_to_npm_grammar():
    """The request's ``=`` becomes npm's ``@``; an unpinned token -- a bare
    name or a scoped name whose only ``@`` leads it -- passes through."""
    assert _npm_package_spec("jslint=0.9.3") == "jslint@0.9.3"
    assert _npm_package_spec("@scope/name=1.2.3") == "@scope/name@1.2.3"
    assert _npm_package_spec("node-sass") == "node-sass"
    assert _npm_package_spec("@scope/name") == "@scope/name"


def test_npm_split_spec_inverts_the_translation():
    """The seam's reader splits at the last ``@``, and only when one follows
    the token's first character, so a scoped name keeps its leading ``@``."""
    assert _npm_split_spec("jslint@0.9.3") == ("jslint", "0.9.3")
    assert _npm_split_spec("node-sass") == ("node-sass", None)
    assert _npm_split_spec("@scope/name") == ("@scope/name", None)
    assert _npm_split_spec("@scope/name@1.2.3") == ("@scope/name", "1.2.3")


def test_npm_env_renders_the_command_environment():
    """Ansible's task ``environment:`` block, reduced to the two variables
    npm itself reads; the prefix is quoted and nothing precedes ``npm`` when
    neither is asked for."""
    assert _npm_env(None, False) == ""
    assert _npm_env("/usr/local/lib/npm", False) == (
        "NPM_CONFIG_PREFIX=/usr/local/lib/npm "
    )
    assert _npm_env(None, True) == "NPM_CONFIG_UNSAFE_PERM=true "
    hostile = "/usr/local/lib/npm; rm -rf /"
    assert _npm_env(hostile, True) == (
        f"NPM_CONFIG_PREFIX={shlex.quote(hostile)} NPM_CONFIG_UNSAFE_PERM=true "
    )


def test_npm_public_exports_include_outdated_and_ci():
    for name in (
        "NpmCiCommand",
        "NpmOutdated",
        "NpmOutdatedInfo",
    ):
        assert name in reemote.__all__
        assert getattr(reemote, name) is getattr(npm, name)
        assert name in npm.__all__


def test_environment_key_names_the_npm_scope():
    """One key per tree npm keeps -- the default global prefix, a relocated
    one, and each project directory -- so the fact seam and the mutators
    address the same store."""
    assert _environment_key(None, None) == "global"
    assert _environment_key(None, "/usr/local/lib/npm") == (
        "global@/usr/local/lib/npm"
    )
    assert _environment_key("/srv/app", None) == "directory=/srv/app"
    assert _environment_key("/srv/app", "/ignored") == "directory=/srv/app"


# --- Fact: SimulatedHost seam -------------------------------------------------


async def test_npm_packages_reads_the_simulated_seam():
    """A SimulatedHost answers from its ``npm_packages`` store, bypassing the
    shell; the default empty store reads as ``[]``, like the baseline's
    ``default = dict`` for a bare environment."""
    host = SimulatedHost(name="h", npm_packages={"global": {"npm": "11.8.0"}})
    assert await NpmPackages.process(host) == [_entry("npm", "11.8.0")]
    assert await NpmPackages.process(SimulatedHost(name="h")) == []


async def test_npm_packages_seam_addresses_one_scope():
    """The scope a read names selects the tree it answers from, so a global
    and a project store on one host never cross-report."""
    host = SimulatedHost(
        name="h",
        npm_packages={
            "global": {"npm": "11.8.0"},
            "global@/opt/npm": {"jslint": "0.9.3"},
            "directory=/srv/app": {"react": "18.2.0"},
        },
    )
    assert await NpmPackages.process(host) == [_entry("npm", "11.8.0")]
    assert await NpmPackages.process(host, prefix="/opt/npm") == [
        _entry("jslint", "0.9.3")
    ]
    assert await NpmPackages.process(host, directory="/srv/app") == [
        _entry("react", "18.2.0")
    ]
    # A scope the simulation holds no tree for is nothing installed there.
    assert await NpmPackages.process(host, directory="/srv/other") == []


async def test_npm_packages_seam_returns_copies():
    """Mutating a returned entry never touches the simulated state, so the
    seam hands back freshly built dicts in sorted order."""
    host = SimulatedHost(name="h", npm_packages={"global": {"a": "1", "b": "2"}})
    entries = await NpmPackages.process(host)
    entries[0]["version"] = "tampered"
    assert await NpmPackages.process(host) == [_entry("a", "1"), _entry("b", "2")]


async def test_gather_fact_npm_packages_fans_out():
    """Across a simulated fleet each host answers from its own seam store,
    keyed by host name."""
    host1 = SimulatedHost(name="web1", npm_packages={"global": {"npm": "11.8.0"}})
    host2 = SimulatedHost(name="web2")
    answers = await gather_fact([host1, host2], NpmPackages)
    assert answers == {
        "web1": [_entry("npm", "11.8.0")],
        "web2": [],
    }


# --- Fact: npm outdated ------------------------------------------------------


def _outdated(
    name: str, current: str, wanted: str, latest: str
) -> NpmOutdatedInfo:
    return {
        "name": name,
        "current": current,
        "wanted": wanted,
        "latest": latest,
    }


async def test_npm_outdated_simulated_seam_joins_current_versions():
    host = SimulatedHost(
        name="h",
        npm_packages={
            "global": {"react": "18.2.0", "current": "1.0.0"},
            "directory=/srv/app": {"vue": "3.4.0"},
        },
        npm_outdated={
            "global": {
                "react": ("18.3.1", "19.0.0"),
                "absent": ("2.0.0", "2.0.0"),
            },
            "directory=/srv/app": {"vue": ("3.5.0", "3.5.0")},
        },
    )
    assert await NpmOutdated.process(host) == [
        _outdated("react", "18.2.0", "18.3.1", "19.0.0")
    ]
    assert await NpmOutdated.process(host, directory="/srv/app") == [
        _outdated("vue", "3.4.0", "3.5.0", "3.5.0")
    ]
    assert await NpmOutdated.process(SimulatedHost(name="empty")) == []


# --- Operation: command descriptors --------------------------------------------


def test_npm_commands_omit_empty_package_lists():
    """A command with no tokens stays bare, so no trailing space reaches the
    log."""
    assert NpmInstallCommand(packages=()).shell() == "npm install -g"
    assert NpmUpdateCommand(packages=(), directory="app").shell() == (
        "cd app && npm update"
    )


# --- Operation: wildcard version pins (issue #81) --------------------------------


def test_npm_version_glob_pin_helpers():
    """The pure comparison behind the gate: only ``*``, ``?`` and ``[`` mark a
    pattern (none can occur in a version ``npm ls`` printed), the match is a
    case-sensitive ``fnmatch`` of the whole string, and a pattern is tested
    against every recorded version."""
    assert _is_version_glob("0.9.*")
    assert _is_version_glob("0.9.?")
    assert _is_version_glob("0.[0-9].3")
    assert not _is_version_glob("0.9.3")
    assert not _is_version_glob("1.0.0-beta.2")
    assert _pin_satisfied_by("0.9.*", "0.9.3")
    assert not _pin_satisfied_by("0.9.*", "0.10.0")
    assert _pin_satisfied_by("0.9.?", "0.9.3")
    assert _pin_satisfied_by("0.[0-9].3", "0.9.3")
    assert _pin_satisfied_by("0.9.3", "0.9.3")
    assert not _pin_satisfied_by("0.9", "0.9.3")
    assert not _pin_satisfied_by("0.9.*", "0.9")
    assert _pin_satisfied_by_any("0.9.*", ["0.8.0", "0.9.3"])
    assert not _pin_satisfied_by_any("0.9.*", ["0.8.0", "0.10.0"])
    assert not _pin_satisfied_by_any("0.9.*", [])


async def test_npm_install_seam_glob_pin_resolves_a_matching_version():
    """Issue #81's seam: a wildcard install records the already-recorded version
    when the pattern matches it (what real npm resolves the range to); otherwise
    it records the pattern verbatim -- which satisfies its own pin on the next
    pass. npm keeps one version per name, so it replaces rather than joins."""
    host = SimulatedHost(name="h", npm_packages={"global": {"jslint": "0.9.3"}})
    await send_command(host, NpmInstallCommand(packages=("jslint@0.9.*",)))
    assert host.npm_packages == {"global": {"jslint": "0.9.3"}}
    await send_command(host, NpmInstallCommand(packages=("jslint@0.8.*",)))
    assert host.npm_packages == {"global": {"jslint": "0.8.*"}}


async def test_npm_remove_seam_glob_pin_drops_the_name():
    """The seam splits whatever token it is handed: the operation now emits the
    bare name, but a versioned spelling (a hand-built command, pyinfra's own
    token) still pops the name, because npm's uninstall drops the whole package
    once it reads the name at all."""
    host = SimulatedHost(name="h", npm_packages={"global": {"jslint": "0.9.3"}})
    await send_command(host, NpmRemoveCommand(packages=("jslint@0.9.*",)))
    assert host.npm_packages == {"global": {}}


async def test_npm_packages_glob_pin_end_to_end_converges():
    """Issue #81's acceptance, end to end: a wildcard pin on a host already at a
    matching 0.9.x is a no-op from the first pass, and on a host at another line
    the install lands once and the next prepare converges."""

    def glob_deploy(host):
        yield op(
            npm.packages,
            name="Install any jslint 0.9.x",
            packages=("jslint=0.9.*",),
            sudo=True,
        )

    satisfied = SimulatedHost(
        name="h", npm_packages={"global": {"jslint": "0.9.3"}}
    )
    _runtimes, plans = await run_prepare([satisfied], glob_deploy)
    assert not plans["h"][0].changed
    assert plans["h"][0].reason == "all packages present"

    other = SimulatedHost(name="h", npm_packages={"global": {"jslint": "0.8.0"}})
    runtimes2, plans2 = await run_prepare([other], glob_deploy)
    assert plans2["h"][0].changed
    report = await run_apply(runtimes2, plans=plans2)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (NpmInstallCommand(packages=("jslint@0.9.*",)),)
    assert other.npm_packages == {"global": {"jslint": "0.9.*"}}
    _runtimes, plans3 = await run_prepare([other], glob_deploy)
    assert not plans3["h"][0].changed
    assert plans3["h"][0].reason == "all packages present"


# --- Operation: latest ----------------------------------------------------------


async def test_npm_packages_latest_converges_after_simulated_update():
    host = SimulatedHost(
        name="h",
        npm_packages={"global": {"react": "18.2.0"}},
        npm_outdated={"global": {"react": ("18.3.1", "19.0.0")}},
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in npm.packages(ctx, packages=("react",), latest=True)
    ]
    assert commands == [NpmUpdateCommand(packages=("react",))]
    await send_command(host, commands[0])
    assert host.npm_packages["global"]["react"] == "18.3.1"
    assert host.npm_outdated["global"] == {}
    second = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    assert [
        c async for c in npm.packages(second, packages=("react",), latest=True)
    ] == []
    assert not second.changed


async def test_npm_packages_latest_threads_options_into_fact_and_update():
    host = CannedShellHost('{"dependencies": {"react": {"version": "18.2.0"}}}')
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    with pytest.MonkeyPatch.context() as patch:
        outputs = iter(
            [
                '{"dependencies": {"react": {"version": "18.2.0"}}}',
                '{"react": {"current": "18.2.0", "wanted": "18.3.1", "latest": "19.0.0"}}',
            ]
        )
        shells = []

        async def run_shell(shell):
            shells.append(shell)
            return next(outputs)

        patch.setattr(host, "run_shell", run_shell)
        commands = [
            c
            async for c in npm.packages(
                ctx,
                packages=("react",),
                latest=True,
                executable="/opt/node/bin/npm",
                registry="https://registry.example.test",
                ignore_scripts=True,
                production=True,
            )
        ]
    assert commands == [
        NpmUpdateCommand(
            packages=("react",),
            executable="/opt/node/bin/npm",
            registry="https://registry.example.test",
            ignore_scripts=True,
            production=True,
        )
    ]
    assert shells == [
        (
            "/opt/node/bin/npm ls -g --depth=0 --json "
            "--registry https://registry.example.test"
        ),
        (
            "/opt/node/bin/npm outdated -g --json "
            "--registry https://registry.example.test"
        ),
    ]


# --- Operation: kwargs absorption -----------------------------------------------------


async def test_npm_packages_absorbs_the_pyinfra_globals():
    """``**kwargs`` takes pyinfra's global arguments and any unknown keyword
    with no effect, like every sibling module."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in npm.packages(
            ctx, packages=("react",), untar=False, clean=False, quote=True
        )
    ]
    assert commands == [NpmInstallCommand(packages=("react",))]


# --- Operation: SimulatedHost seam dispatch --------------------------------------------


async def test_npm_install_seam_records_the_addressed_scope():
    """``send_command`` maps ``NpmInstallCommand`` onto the store its scope
    names: a pin records exactly that version -- OVERWRITING an older one,
    npm's re-pin behavior -- and an unpinned new name gets the ``""``
    placeholder while an installed name keeps its version."""
    host = SimulatedHost(name="h", npm_packages={"global": {"react": "18.2.0"}})
    await send_command(
        host,
        NpmInstallCommand(packages=("react@19.0.0", "@scope/name", "pyinfra")),
    )
    assert host.npm_packages == {
        "global": {"react": "19.0.0", "@scope/name": "", "pyinfra": ""}
    }
    await send_command(host, NpmInstallCommand(packages=("pyinfra",)))
    assert host.npm_packages["global"]["pyinfra"] == ""
    # A different prefix is a different tree, touched and left alone.
    await send_command(
        host, NpmInstallCommand(packages=("jslint@0.9.3",), prefix="/opt/npm")
    )
    assert host.npm_packages["global@/opt/npm"] == {"jslint": "0.9.3"}


async def test_npm_update_seam_applies_wanted_and_clears_pending():
    host = SimulatedHost(
        name="h",
        npm_packages={"global": {"react": "18.2.0", "vue": "3.4.0"}},
        npm_outdated={
            "global": {
                "react": ("18.3.1", "19.0.0"),
                "vue": ("3.5.0", "3.5.0"),
            }
        },
    )
    await send_command(host, NpmUpdateCommand(packages=("react",)))
    assert host.npm_packages["global"] == {"react": "18.3.1", "vue": "3.4.0"}
    assert host.npm_outdated["global"] == {"vue": ("3.5.0", "3.5.0")}


async def test_npm_remove_seam_drops_the_name():
    """Removal pops the token's bare name from the addressed scope, the
    version selector included, and an absent name or scope is tolerated."""
    host = SimulatedHost(
        name="h", npm_packages={"global": {"react": "18.2.0", "@scope/name": "1.0"}}
    )
    await send_command(
        host, NpmRemoveCommand(packages=("react@18.2.0", "@scope/name", "absent"))
    )
    assert host.npm_packages == {"global": {}}
    await send_command(host, NpmRemoveCommand(packages=("react",), directory="/srv"))


async def test_npm_package_json_seam_applies_the_manifest():
    """The manifest descriptor reads its text from the shared
    ``remote_files`` store -- so a ``files.put`` earlier in the deploy is
    visible here -- and records each declared name in the manifest's own
    directory scope. An unseeded path, and a file that is not JSON, apply
    nothing."""
    host = SimulatedHost(name="h")
    host.remote_files["/srv/app/package.json"] = (
        b'{"name": "app", "dependencies": {"react": "^18.2.0"},'
        b' "devDependencies": {"eslint": "8.57.0"}}'
    )
    await send_command(host, NpmPackageJsonCommand(path="/srv/app/package.json"))
    assert host.npm_packages == {"directory=/srv/app": {"react": "", "eslint": ""}}
    production = SimulatedHost(name="p")
    production.remote_files["/srv/app/package.json"] = host.remote_files[
        "/srv/app/package.json"
    ]
    await send_command(
        production,
        NpmPackageJsonCommand(path="/srv/app/package.json", production=True),
    )
    assert production.npm_packages == {"directory=/srv/app": {"react": ""}}
    host.remote_files["/srv/bad/package.json"] = b"not json at all"
    await send_command(host, NpmPackageJsonCommand(path="/srv/bad/package.json"))
    await send_command(host, NpmPackageJsonCommand(path="/srv/gone/package.json"))
    assert host.npm_packages == {"directory=/srv/app": {"react": "", "eslint": ""}}


# --- Operation: npm ci ---------------------------------------------------------


async def test_npm_ci_seam_rebuilds_from_the_lockfile():
    host = SimulatedHost(
        name="h",
        npm_packages={
            "directory=/srv/app": {"stale": "1.0.0"},
            "global": {"untouched": "1.0.0"},
        },
        npm_outdated={
            "directory=/srv/app": {
                "stale": ("2.0.0", "2.0.0"),
                "react": ("18.4.0", "19.0.0"),
            }
        },
    )
    host.remote_files["/srv/app/package-lock.json"] = (
        b'{"lockfileVersion": 3, "packages": {'
        b'"": {"version": "1.0.0"},'
        b'"node_modules/react": {"version": "18.3.1"},'
        b'"node_modules/@scope/name": {"version": "2.0.0"},'
        b'"node_modules/eslint": {"version": "8.57.0", "dev": true},'
        b'"node_modules/react/node_modules/transitive": {"version": "1.0.0"}}}'
    )
    await send_command(
        host, NpmCiCommand(directory="/srv/app", production=True)
    )
    assert host.npm_packages["directory=/srv/app"] == {
        "react": "18.3.1",
        "@scope/name": "2.0.0",
    }
    assert host.npm_outdated["directory=/srv/app"] == {
        "react": ("18.4.0", "19.0.0")
    }
    assert await NpmOutdated.process(host, directory="/srv/app") == [
        _outdated("react", "18.3.1", "18.4.0", "19.0.0")
    ]
    assert host.npm_packages["global"] == {"untouched": "1.0.0"}


async def test_npm_ci_seam_supports_lockfile_v1():
    host = SimulatedHost(name="h")
    host.remote_files["/srv/app/package-lock.json"] = (
        b'{"lockfileVersion": 1, "dependencies": {'
        b'"react": {"version": "18.3.1"},'
        b'"eslint": {"version": "8.57.0", "dev": true}}}'
    )
    await send_command(host, NpmCiCommand(directory="/srv/app"))
    assert host.npm_packages["directory=/srv/app"] == {
        "react": "18.3.1",
        "eslint": "8.57.0",
    }


# --- Operation: end to end ---------------------------------------------------------------

# One inventory entry, so ``run`` materializes one simulated host through the
# injected factory and hands it back for the state assertions.
INVENTORY = [{"host": "h", "family": "Ubuntu", "connection": {"address": "127.0.0.1", "username": "u"}}]


def install_deploy(host):
    yield op(
        npm.packages,
        name="Install globals",
        packages=("jslint=0.9.3", "node-sass"),
        prefix="/usr/local/lib/npm",
        sudo=True,
    )


async def test_npm_packages_end_to_end_install_then_noop():
    """Issue #40's acceptance criteria through ``run``: the dry run plans the
    pinned global install under sudo with the prefix in its environment and
    sends nothing, the applied run converges the host, and the second pass
    reports no change with no commands."""

    # One host across all three runs: ``Host.aclose`` is a no-op for a
    # simulation that never connects, so the factory can hand the same
    # instance back and the second pass really sees the first one's work.
    host = SimulatedHost(name="h")

    def factory(entry: dict) -> SimulatedHost:
        return host

    plans, dry_report, _hosts = await run(
        INVENTORY, install_deploy, host_factory=factory, dry=True
    )
    assert dry_report is None
    assert plans["h"][0].changed
    assert plans["h"][0].reason == "2 package(s) to install"
    assert host.npm_packages == {}  # a dry run sends nothing

    _plans, report, _hosts = await run(INVENTORY, install_deploy, host_factory=factory)
    log = format_log(report, show_commands=True)
    assert (
        "$ sudo NPM_CONFIG_PREFIX=/usr/local/lib/npm "
        "npm install -g jslint@0.9.3 node-sass" in log
    )
    assert host.npm_packages == {
        "global@/usr/local/lib/npm": {"jslint": "0.9.3", "node-sass": ""}
    }

    # The second pass against the converged host: no change, no commands.
    plans2, report2, _hosts = await run(INVENTORY, install_deploy, host_factory=factory)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"
    log2 = format_log(report2, show_commands=True)
    assert "[no change: all packages present]" in log2
    assert "$ " not in log2


async def test_npm_packages_end_to_end_removal_cycle():
    """One deploy installs then removes: the apply log shows both shells and
    the removal -- a fresh step with its own fact cache -- sees the install's
    mutation, then no-ops once the package is gone."""

    def cycle_deploy(host):
        yield op(npm.packages, name="Install react", packages=("react",))
        yield op(
            npm.packages, name="Remove react", packages=("react",), present=False
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], cycle_deploy)
    assert plans["h"][0].changed
    # Prepare reads pre-deployment state only: the still-empty environment
    # has nothing to remove.
    assert not plans["h"][1].changed
    assert plans["h"][1].reason == "no packages to remove"
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert "$ npm install -g react" in log
    assert "$ npm uninstall -g react" in log
    assert host.npm_packages == {"global": {}}
    _runtimes, plans2 = await run_prepare([host], cycle_deploy)
    assert not plans2["h"][1].changed


async def test_npm_packages_end_to_end_pinned_removal_uninstalls():
    """A pinned ``present=False`` request must really uninstall: the install
    carries npm's ``@`` token, the removal the bare name npm obeys, so the
    cycle leaves the tree as it found it and repeats on the next run instead
    of stranding the package at the pinned version."""

    def cycle_deploy(host):
        yield op(npm.packages, name="Install react", packages=("react=18.2.0",))
        yield op(
            npm.packages,
            name="Remove react",
            packages=("react=18.2.0",),
            present=False,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], cycle_deploy)
    assert plans["h"][0].changed
    assert not plans["h"][1].changed
    assert plans["h"][1].reason == "no packages to remove"
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert "$ npm install -g react@18.2.0" in log
    assert "$ npm uninstall -g react" in log
    assert host.npm_packages == {"global": {}}
    # The tree is empty again, so the same deploy re-plans the install and
    # finds nothing to remove -- the pin played no part in the uninstall.
    _runtimes, plans2 = await run_prepare([host], cycle_deploy)
    assert plans2["h"][0].changed
    assert not plans2["h"][1].changed


async def test_npm_packages_end_to_end_project_scope_with_manifest():
    """The project-scope pair: the stateless ``package_json`` install builds the
    tree, and the following scoped request re-materializes against it and finds
    nothing to install."""

    def deploy(host):
        yield op(
            npm.packages,
            name="Install app dependencies",
            package_json="/srv/app/package.json",
        )
        yield op(
            npm.packages,
            name="Ensure react",
            packages=("react",),
            global_=False,
            directory="/srv/app",
        )

    host = SimulatedHost(name="h")
    host.remote_files["/srv/app/package.json"] = b'{"dependencies": {"react": "^18.2.0"}}'
    runtimes, plans = await run_prepare([host], deploy)
    # Prepare reads the untouched project tree: the scoped request plans an
    # install the apply phase will not need.
    assert plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert "$ cd /srv/app && npm install" in log
    # The scoped request re-materialized against the manifest's tree: nothing
    # left to install, so its shell never appears.
    assert "cd /srv/app && npm install react" not in log
    assert "[no change: all packages present]" in log
    assert host.npm_packages == {"directory=/srv/app": {"react": ""}}


async def test_npm_packages_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare, so a host whose tree already has
    one of two names plans only the other and stays untouched."""

    def deploy(host):
        yield op(npm.packages, name="Ensure", packages=("react", "pyinfra"))

    plans, report, hosts = await run(
        INVENTORY,
        deploy,
        host_factory=lambda entry: SimulatedHost(
            name=entry["host"], npm_packages={"global": {"react": "18.2.0"}}
        ),
        dry=True,
    )
    assert report is None
    assert plans["h"][0].changed
    assert plans["h"][0].reason == "1 package(s) to install"
    assert hosts[0].npm_packages == {"global": {"react": "18.2.0"}}
