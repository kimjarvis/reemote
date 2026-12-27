# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the go module not covered by the fixture harness.

The fact shell commands and parsers (``GoPackages``, ``GoLatestVersion``,
``GoVersion``, ``GoEnv``, ``GoInstalledSDKs``, ``GoModuleInfo``,
``GoBinaryBuildInfo``) and the operation idempotence, quoting and elevation
of ``go.packages``, ``go.env``, ``go.cache_clean`` and ``go.build`` live in
the YAML fixtures under ``tests/fixtures/modules/go/``.

What remains here is what the fixture harness cannot model: the
``SimulatedHost`` seams and their copy semantics, ``gather_fact`` fan-out
and parameterized cache keys, the pure pin/wildcard helpers, structural
command-descriptor rendering (including empty-token and driver elevation/
env wrapping), fact command-failure surfacing (``CommandError``), unknown
``**kwargs`` absorption, ``send_command`` seam mutators, end-to-end
``run`` / ``run_prepare`` + ``run_apply`` convergence, and the exports.

``asyncio_mode = "auto"`` lets the async tests run without decorators.
"""

import shlex
from types import SimpleNamespace

import pytest

from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    command_shell,
    format_log,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import CommandError, Host
from reemote.modules import go
from reemote.modules.go.go import (
    GoBinaryBuildInfo,
    GoBuildCommand,
    GoBuildInfo,
    GoCleanCommand,
    GoEnv,
    GoEnvSetCommand,
    GoEnvUnsetCommand,
    GoInstallCommand,
    GoInstalledSDKs,
    GoLatestVersion,
    GoModInfo,
    GoModuleInfo,
    GoPackageInfo,
    GoPackages,
    GoRemoveCommand,
    GoVersion,
    GoVersionInfo,
    _binary_name,
    _go_package_spec,
    _go_split_spec,
    _is_version_glob,
    _pin_satisfied_by,
    _pin_satisfied_by_any,
    _split_version,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Returns fixed stdout from ``run_shell``, recording the shell it was
    given so the command parity check can assert on it."""

    def __init__(self, stdout: str, *, exit_status: int = 0, stderr: str = ""):
        super().__init__(name="canned")
        self._stdout = stdout
        self._exit_status = exit_status
        self._stderr = stderr
        self.last_shell: str | None = None

    async def _run_shell(self, shell: str) -> SimpleNamespace:
        self.last_shell = shell
        return SimpleNamespace(
            exit_status=self._exit_status,
            stdout=self._stdout,
            stderr=self._stderr,
        )


def _entry(path: str, version: str) -> GoPackageInfo:
    """One installed ``GoPackageInfo`` entry, spelled once per test."""
    return {"path": path, "version": version}


# --- Fact: SimulatedHost seam ---------------------------------------------------


async def test_go_packages_reads_the_simulated_seam():
    """A SimulatedHost answers from its ``go_packages`` store, bypassing the
    shell; the default empty store reads as ``[]``."""
    host = SimulatedHost(
        name="h", go_packages={"github.com/bitmagnet-io/bitmagnet": ["v0.9.0"]}
    )
    assert await GoPackages.process(host) == [
        _entry("github.com/bitmagnet-io/bitmagnet", "v0.9.0")
    ]
    assert await GoPackages.process(SimulatedHost(name="h")) == []


async def test_go_packages_seam_reports_every_version():
    """One path installed at several versions projects one entry per
    version, sorted and de-duplicated."""
    host = SimulatedHost(
        name="h",
        go_packages={"example.com/a": ["v0.9.0", "v0.10.0", "v0.9.0"]},
    )
    assert await GoPackages.process(host) == [
        _entry("example.com/a", "v0.10.0"),
        _entry("example.com/a", "v0.9.0"),
    ]


async def test_go_packages_seam_returns_copies():
    """Mutating a returned entry (or the list) never touches the simulated
    state, so the seam hands back freshly built dicts."""
    host = SimulatedHost(
        name="h",
        go_packages={"example.com/a": ["v1.0.0"], "example.com/b": ["v2.0.0"]},
    )
    entries = await GoPackages.process(host)
    entries[0]["version"] = "tampered"
    entries.append(_entry("example.com/tampered", "v0"))
    assert await GoPackages.process(host) == [
        _entry("example.com/a", "v1.0.0"),
        _entry("example.com/b", "v2.0.0"),
    ]
    assert host.go_packages == {
        "example.com/a": ["v1.0.0"],
        "example.com/b": ["v2.0.0"],
    }


async def test_gather_fact_go_packages_fans_out():
    """Across a simulated fleet each host answers from its own seam store,
    keyed by host name."""
    host1 = SimulatedHost(name="web1", go_packages={"example.com/tool": ["v1.0.0"]})
    host2 = SimulatedHost(name="web2")
    answers = await gather_fact([host1, host2], GoPackages)
    assert answers == {
        "web1": [_entry("example.com/tool", "v1.0.0")],
        "web2": [],
    }


# --- Operation: shared helpers -------------------------------------------------


def test_split_version_splits_at_the_last_equals():
    """reemote's one user-facing pin spelling, shared with apt/dnf/apk/npm/
    gem: the split is at the *last* ``=``, so a version carrying one stays
    whole."""
    assert _split_version("github.com/foo/bar") == ("github.com/foo/bar", None)
    assert _split_version("github.com/foo/bar=v1.2.3") == (
        "github.com/foo/bar",
        "v1.2.3",
    )
    assert _split_version("odd=1=2") == ("odd=1", "2")


def test_go_package_spec_translates_the_pin_to_go_grammar():
    """The request's ``=`` becomes go's ``@``; an unpinned name and the
    special ``latest`` pin both become go's ``@latest`` token (pyinfra never
    installs a bare path)."""
    assert _go_package_spec("github.com/foo/bar=v1.2.3") == "github.com/foo/bar@v1.2.3"
    assert _go_package_spec("github.com/foo/bar") == "github.com/foo/bar@latest"
    assert _go_package_spec("github.com/foo/bar=latest") == "github.com/foo/bar@latest"


def test_go_split_spec_inverts_the_translation():
    """The seam's reader splits at the *first* ``@`` -- pyinfra's
    ``partition("@")`` rule -- because a go import path carries no ``@``;
    a bare path yields no version."""
    assert _go_split_spec("github.com/foo/bar@v1.2.3") == (
        "github.com/foo/bar",
        "v1.2.3",
    )
    assert _go_split_spec("github.com/foo/bar") == ("github.com/foo/bar", None)


def test_binary_name_strips_the_major_version_suffix():
    """Go's Semantic Import Versioning: a trailing ``/v<N>`` is not part of
    the binary name, and the command-less ``cmd/...`` shape just takes the
    last segment (pyinfra's builder, verbatim)."""
    assert _binary_name("github.com/foo/bar/cmd/mytool") == "mytool"
    assert _binary_name("honnef.co/go/tools/cmd/staticcheck") == "staticcheck"
    assert _binary_name("github.com/foo/bar/v2") == "bar"
    assert _binary_name("tool") == "tool"
    # A lone ``v2`` segment is not a suffix *of another segment*: len < 2
    # keeps the last part as the name.
    assert _binary_name("v2") == "v2"


# --- Operation: descriptor rendering -------------------------------------------


def test_go_install_command_shells_as_go_install():
    """Tokens pass through ``go install`` in order; safe module paths need no
    quoting, so the render matches pyinfra's command verbatim."""
    cmd = GoInstallCommand(packages=("github.com/bitmagnet-io/bitmagnet@latest",))
    assert cmd.shell() == "go install github.com/bitmagnet-io/bitmagnet@latest"
    multiple = GoInstallCommand(packages=("a.co/x@latest", "b.co/y@latest"))
    assert multiple.shell() == "go install a.co/x@latest b.co/y@latest"


def test_go_install_command_omits_empty_lists():
    """A command with no tokens stays bare, so no trailing space reaches the
    log."""
    assert GoInstallCommand(packages=()).shell() == "go install"


def test_go_install_command_quotes_a_hostile_token():
    """A path carrying a metacharacter is ``shlex``-quoted, so it never
    reaches the remote shell unescaped."""
    hostile = "evil.co/x; rm -rf /"
    assert GoInstallCommand(packages=(hostile,)).shell() == (
        f"go install {shlex.quote(hostile)}"
    )


def test_go_remove_command_shells_as_the_bindir_removal():
    """The removal is pyinfra's exact compound shape: resolve the go bin
    directory, then ``rm -f`` each binary under it."""
    cmd = GoRemoveCommand(packages=("github.com/foo/bar/cmd/mytool",))
    assert cmd.shell() == (
        "BINDIR=$(go env GOBIN); "
        'if [ -z "$BINDIR" ]; then '
        'GOPATH=$(go env GOPATH); [ -n "$GOPATH" ] || exit 0; '
        'BINDIR="${GOPATH%%:*}/bin"; fi; rm -f "$BINDIR"/mytool'
    )
    # A major-version suffix is stripped from the file, not kept.
    assert GoRemoveCommand(packages=("github.com/foo/bar/v2",)).shell() == (
        "BINDIR=$(go env GOBIN); "
        'if [ -z "$BINDIR" ]; then '
        'GOPATH=$(go env GOPATH); [ -n "$GOPATH" ] || exit 0; '
        'BINDIR="${GOPATH%%:*}/bin"; fi; rm -f "$BINDIR"/bar'
    )


def test_go_remove_command_omits_empty_lists():
    """With no paths the command still stands bare (``rm -f`` alone), never
    with a dangling space."""
    assert GoRemoveCommand(packages=()).shell() == (
        "BINDIR=$(go env GOBIN); "
        'if [ -z "$BINDIR" ]; then '
        'GOPATH=$(go env GOPATH); [ -n "$GOPATH" ] || exit 0; '
        'BINDIR="${GOPATH%%:*}/bin"; fi; rm -f'
    )


def test_go_commands_are_elevated_by_sudo():
    """The commands need no root (they act on the connecting user's go
    tree), but the driver's elevation plumbing works the same when a request
    is flagged (the run-as user comes from the inventory ``privilege``,
    never the operation)."""
    cmd = GoInstallCommand(packages=("a.co/x@latest",))
    assert command_shell(cmd) == "go install a.co/x@latest"
    assert command_shell(cmd, sudo=True) == "sudo go install a.co/x@latest"
    remove = GoRemoveCommand(packages=("a.co/x",))
    assert command_shell(remove, su=True) == f"su -c {shlex.quote(remove.shell())}"


# --- Operation: prepare-phase context helper -----------------------------------


def _ctx(host: SimulatedHost) -> OpContext:
    """A prepare-phase context over a simulated host."""
    return OpContext(host=host, facts=FactCache(host, phase="prepare"))


# --- Operation: wildcard version pins (issue #81) --------------------------------


def test_go_version_glob_pin_helpers():
    """The pure comparison behind the gate: only ``*``, ``?`` and ``[`` mark a
    pattern (none can occur in a version ``go version -m`` printed), the match
    is a case-sensitive ``fnmatch`` of the whole string, and a pattern is tested
    against every recorded version."""
    assert _is_version_glob("v0.9.*")
    assert _is_version_glob("v0.9.?")
    assert _is_version_glob("v0.[0-9].0")
    assert not _is_version_glob("v0.9.0")
    assert not _is_version_glob("v0.9.0-rc1")
    assert _pin_satisfied_by("v0.9.*", "v0.9.0")
    assert not _pin_satisfied_by("v0.9.*", "v1.0.0")
    assert _pin_satisfied_by("v0.9.?", "v0.9.0")
    assert _pin_satisfied_by("v0.[0-9].0", "v0.9.0")
    assert _pin_satisfied_by("v0.9.0", "v0.9.0")
    assert not _pin_satisfied_by("v0.9", "v0.9.0")
    assert not _pin_satisfied_by("v0.9.*", "v0.9")
    assert _pin_satisfied_by_any("v0.9.*", ["v0.8.0", "v0.9.0"])
    assert not _pin_satisfied_by_any("v0.9.*", ["v0.8.0", "v1.0.0"])
    assert not _pin_satisfied_by_any("v0.9.*", [])


async def test_go_install_seam_glob_pin_resolves_a_matching_version():
    """Issue #81's seam: a wildcard install records the already-recorded version
    when the pattern matches it (what real go resolves the query to); otherwise
    it records the pattern verbatim -- which satisfies its own pin on the next
    pass -- and, as with a literal pin, replaces the path's single version."""
    host = SimulatedHost(name="h", go_packages={"github.com/foo/bar": ["v0.9.0"]})
    await send_command(host, GoInstallCommand(packages=("github.com/foo/bar@v0.9.*",)))
    assert host.go_packages == {"github.com/foo/bar": ["v0.9.0"]}
    await send_command(host, GoInstallCommand(packages=("github.com/foo/bar@v1.*",)))
    assert host.go_packages == {"github.com/foo/bar": ["v1.*"]}


async def test_go_packages_glob_pin_end_to_end_converges():
    """Issue #81's acceptance, end to end: a wildcard pin on a host already at a
    matching v0.9.x is a no-op from the first pass, and on a host at another
    line the install lands once and the next prepare converges."""

    def glob_deploy(host):
        yield op(
            go.packages,
            name="Install any go/foo/bar v0.9.x",
            packages=("github.com/foo/bar=v0.9.*",),
        )

    satisfied = SimulatedHost(name="h", go_packages={"github.com/foo/bar": ["v0.9.0"]})
    _runtimes, plans = await run_prepare([satisfied], glob_deploy)
    assert not plans["h"][0].changed
    assert plans["h"][0].reason == "all packages present"

    other = SimulatedHost(name="h", go_packages={"github.com/foo/bar": ["v1.0.0"]})
    runtimes2, plans2 = await run_prepare([other], glob_deploy)
    assert plans2["h"][0].changed
    report = await run_apply(runtimes2, plans=plans2)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        GoInstallCommand(packages=("github.com/foo/bar@v0.9.*",)),
    )
    assert other.go_packages == {"github.com/foo/bar": ["v0.9.*"]}
    _runtimes, plans3 = await run_prepare([other], glob_deploy)
    assert not plans3["h"][0].changed
    assert plans3["h"][0].reason == "all packages present"


# --- Operation: kwargs absorption ------------------------------------------------


async def test_go_packages_absorbs_the_pyinfra_globals():
    """``**kwargs`` takes pyinfra's global arguments and any unknown keyword
    with no effect, like every sibling module."""
    host = SimulatedHost(name="h")
    ctx = _ctx(host)
    commands = [
        c
        async for c in go.packages(
            ctx, packages=("a.co/x",), untar=False, clean=False, quote=True
        )
    ]
    assert commands == [GoInstallCommand(packages=("a.co/x@latest",))]


# --- Operation: SimulatedHost seam dispatch ---------------------------------------


async def test_go_install_seam_records_versions():
    """``send_command`` maps ``GoInstallCommand`` onto the store: a pin
    records exactly that version (replacing any older one, as go re-links
    the single binary) and ``@latest`` gets the ``[""]`` placeholder."""
    host = SimulatedHost(name="h", go_packages={"github.com/foo/bar": ["v1.0.0"]})
    await send_command(
        host,
        GoInstallCommand(
            packages=("github.com/foo/bar@v2.0.0", "github.com/new/tool@latest")
        ),
    )
    assert host.go_packages == {
        "github.com/foo/bar": ["v2.0.0"],
        "github.com/new/tool": [""],
    }


async def test_go_install_seam_latest_keeps_recorded_version():
    """An installed path re-served ``@latest`` keeps its recorded version:
    the simulation has no registry to resolve a newer one."""
    host = SimulatedHost(name="h", go_packages={"github.com/foo/bar": ["v1.0.0"]})
    await send_command(host, GoInstallCommand(packages=("github.com/foo/bar@latest",)))
    assert host.go_packages == {"github.com/foo/bar": ["v1.0.0"]}


async def test_go_remove_seam_drops_the_paths():
    """A removal pops each requested path; an absent path is tolerated."""
    host = SimulatedHost(
        name="h",
        go_packages={"github.com/foo/bar": ["v1.0.0"], "a.co/tool": ["v2"]},
    )
    await send_command(host, GoRemoveCommand(packages=("github.com/foo/bar",)))
    assert host.go_packages == {"a.co/tool": ["v2"]}
    await send_command(host, GoRemoveCommand(packages=("absent.co/x",)))


# --- Operation: end to end ----------------------------------------------------------

# One inventory entry, so ``run`` materializes one simulated host through the
# injected factory and hands it back for the state assertions.
INVENTORY = [
    {
        "host": "h",
        "family": "Ubuntu",
        "connection": {"address": "127.0.0.1", "username": "u"},
    }
]


def install_deploy(host):
    yield op(
        go.packages,
        name="Install go tools",
        packages=("github.com/foo/bar=v1.2.3", "honnef.co/go/tools/cmd/staticcheck"),
    )


async def test_go_packages_end_to_end_install_then_noop():
    """The dry run plans separate install commands, sends nothing, the
    applied run converges the host, and the second pass reports no change."""
    host = SimulatedHost(name="h")

    def factory(entry: dict) -> SimulatedHost:
        return host

    plans, dry_report, _hosts = await run(
        INVENTORY, install_deploy, host_factory=factory, dry=True
    )
    assert dry_report is None
    assert plans["h"][0].changed
    assert plans["h"][0].reason == "2 package(s) to install"
    assert host.go_packages == {}  # a dry run sends nothing

    _plans, report, _hosts = await run(INVENTORY, install_deploy, host_factory=factory)
    log = format_log(report, show_commands=True)
    assert "$ go install github.com/foo/bar@v1.2.3" in log
    assert "$ go install honnef.co/go/tools/cmd/staticcheck@latest" in log
    assert host.go_packages == {
        "github.com/foo/bar": ["v1.2.3"],
        "honnef.co/go/tools/cmd/staticcheck": [""],
    }

    plans2, report2, _hosts = await run(INVENTORY, install_deploy, host_factory=factory)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"
    log2 = format_log(report2, show_commands=True)
    assert "[no change: all packages present]" in log2
    assert "$ " not in log2


async def test_go_packages_end_to_end_latest_install_then_noop():
    """Two missing modules install separately at latest, then converge."""

    def install_deploy(host):
        yield op(
            go.packages,
            name="Install latest tools",
            packages=(
                "golang.org/x/tools/cmd/stringer",
                "mvdan.cc/gofumpt",
            ),
            latest=True,
        )

    host = SimulatedHost(
        name="h",
        go_package_modules={
            "golang.org/x/tools/cmd/stringer": "golang.org/x/tools",
        },
        go_latest_versions={
            "golang.org/x/tools": "v0.31.0",
            "mvdan.cc/gofumpt": "v0.8.0",
        },
    )
    runtimes, plans = await run_prepare([host], install_deploy)
    assert plans["h"][0].changed
    assert plans["h"][0].reason == "2 package(s) to install"
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.commands == (
        GoInstallCommand(packages=("golang.org/x/tools/cmd/stringer@latest",)),
        GoInstallCommand(packages=("mvdan.cc/gofumpt@latest",)),
    )
    assert host.go_packages == {
        "golang.org/x/tools/cmd/stringer": ["v0.31.0"],
        "mvdan.cc/gofumpt": ["v0.8.0"],
    }

    runtimes2, plans2 = await run_prepare([host], install_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"
    report2 = await run_apply(runtimes2, plans=plans2)
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.commands == ()


async def test_go_packages_end_to_end_removal_cycle():
    """One deploy installs then removes: the apply log shows both shells and
    the removal -- a fresh step with its own fact cache -- sees the install's
    mutation."""

    def cycle_deploy(host):
        yield op(go.packages, name="Install tool", packages=("github.com/foo/bar",))
        yield op(
            go.packages,
            name="Remove tool",
            packages=("github.com/foo/bar",),
            present=False,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], cycle_deploy)
    assert plans["h"][0].changed
    # Prepare reads pre-deployment state only: the still-empty store has
    # nothing to remove.
    assert not plans["h"][1].changed
    assert plans["h"][1].reason == "no packages to remove"
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert "$ go install github.com/foo/bar@latest" in log
    assert (
        "$ BINDIR=$(go env GOBIN); "
        'if [ -z "$BINDIR" ]; then '
        'GOPATH=$(go env GOPATH); [ -n "$GOPATH" ] || exit 0; '
        'BINDIR="${GOPATH%%:*}/bin"; fi; rm -f "$BINDIR"/bar' in log
    )
    assert host.go_packages == {}


async def test_go_packages_latest_converges_across_runs():
    """The first run upgrades to the registry version; the second is a no-op."""

    def update_deploy(host):
        yield op(
            go.packages,
            name="Update tools",
            packages=("github.com/foo/bar",),
            latest=True,
        )

    host = SimulatedHost(
        name="h",
        go_packages={"github.com/foo/bar": ["v1.0.0"]},
        go_latest_versions={"github.com/foo/bar": "v1.1.0"},
    )

    def factory(entry: dict) -> SimulatedHost:
        return host

    plans1, _report, _hosts = await run(INVENTORY, update_deploy, host_factory=factory)
    assert plans1["h"][0].changed
    assert plans1["h"][0].reason == "1 package(s) to upgrade"
    assert host.go_packages == {"github.com/foo/bar": ["v1.1.0"]}
    plans2, report2, _hosts2 = await run(INVENTORY, update_deploy, host_factory=factory)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"
    assert "$ " not in format_log(report2, show_commands=True)


async def test_go_packages_latest_multi_module_two_pass_converges():
    """Two outdated modules upgrade in separate commands, then converge."""

    def update_deploy(host):
        yield op(
            go.packages,
            name="Update tools",
            packages=(
                "golang.org/x/tools/cmd/stringer",
                "mvdan.cc/gofumpt",
            ),
            latest=True,
        )

    host = SimulatedHost(
        name="h",
        go_packages={
            "golang.org/x/tools/cmd/stringer": ["v0.30.0"],
            "mvdan.cc/gofumpt": ["v0.7.0"],
        },
        go_package_modules={
            "golang.org/x/tools/cmd/stringer": "golang.org/x/tools",
        },
        go_latest_versions={
            "golang.org/x/tools": "v0.31.0",
            "mvdan.cc/gofumpt": "v0.8.0",
        },
    )
    runtimes, plans = await run_prepare([host], update_deploy)
    assert plans["h"][0].changed
    assert plans["h"][0].reason == "2 package(s) to upgrade"
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.commands == (
        GoInstallCommand(packages=("golang.org/x/tools/cmd/stringer@latest",)),
        GoInstallCommand(packages=("mvdan.cc/gofumpt@latest",)),
    )
    assert host.go_packages == {
        "golang.org/x/tools/cmd/stringer": ["v0.31.0"],
        "mvdan.cc/gofumpt": ["v0.8.0"],
    }

    runtimes2, plans2 = await run_prepare([host], update_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"
    report2 = await run_apply(runtimes2, plans=plans2)
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.commands == ()


async def test_go_packages_seam_projects_optional_module_path():
    """The simulation attaches module_path only for differing module rows."""
    host = SimulatedHost(
        name="h",
        go_packages={"example.com/cmd/tool": ["v1"], "example.com/app": ["v2"]},
        go_package_modules={"example.com/cmd/tool": "example.com"},
    )
    entries = await GoPackages.process(host)
    assert entries == [
        {"path": "example.com/app", "version": "v2"},
        {
            "path": "example.com/cmd/tool",
            "version": "v1",
            "module_path": "example.com",
        },
    ]
    entries[1]["module_path"] = "tampered"
    assert (await GoPackages.process(host))[1]["module_path"] == "example.com"


# --- Fact: GoLatestVersion ------------------------------------------------------


async def test_go_latest_version_registry_failure_raises_command_error():
    host = CannedShellHost("", exit_status=1, stderr="registry unavailable")
    with pytest.raises(CommandError):
        await GoLatestVersion.process(host, "example.com/x")


async def test_go_latest_version_simulation_seam():
    host = SimulatedHost(name="h", go_latest_versions={"example.com/x": "v2"})
    assert await GoLatestVersion.process(host, "example.com/x") == "v2"
    assert await GoLatestVersion.process(host, "example.com/missing") is None


async def test_go_latest_install_records_registry_version_in_simulation():
    host = SimulatedHost(name="h", go_latest_versions={"example.com/tool": "v2"})
    await send_command(host, GoInstallCommand(packages=("example.com/tool@latest",)))
    assert host.go_packages == {"example.com/tool": ["v2"]}


# --- Fact: GoVersion ------------------------------------------------------------


async def test_go_version_seam_projects_the_store():
    """A seeded store copies straight out (no shell); the default empty
    store projects None -- the simulated host without go."""
    info: GoVersionInfo = {
        "version": "1.22.10",
        "raw": "go version go1.22.10 linux/amd64",
        "goos": "linux",
        "goarch": "amd64",
    }
    host = SimulatedHost(name="h", go_version=info)
    assert await GoVersion.process(host) == info
    answer = await GoVersion.process(host)
    answer["version"] = "tampered"
    assert await GoVersion.process(host) == info
    assert await GoVersion.process(SimulatedHost(name="h")) is None


# --- Fact: GoEnv ----------------------------------------------------------------


async def test_go_env_seam_filters_and_copies():
    """The seam reads the ``go_env`` store (no shell), the default empty
    store answers {} like a host without go, a filter narrows the copy, and
    mutation never reaches simulated state."""
    host = SimulatedHost(
        name="h",
        go_env={"GOPATH": "/home/dev/go", "GOPROXY": "https://proxy.golang.org,direct"},
    )
    assert await GoEnv.process(host, keys=["GOPATH"]) == {"GOPATH": "/home/dev/go"}
    env = await GoEnv.process(host)
    env["GOPATH"] = "tampered"
    assert await GoEnv.process(host) == {
        "GOPATH": "/home/dev/go",
        "GOPROXY": "https://proxy.golang.org,direct",
    }
    assert await GoEnv.process(SimulatedHost(name="h")) == {}


# --- Fact: GoInstalledSDKs --------------------------------------------------------


async def test_go_installed_sdks_seam_whole_host():
    """The store models the whole host, so ``search_dirs`` does not filter
    it; the default empty store answers {} -- no SDKs found."""
    host = SimulatedHost(name="h", go_sdks={"1.22.10": "/usr/local/go1.22.10/bin/go"})
    assert await GoInstalledSDKs.process(host, search_dirs=("/nowhere",)) == {
        "1.22.10": "/usr/local/go1.22.10/bin/go"
    }
    sdks = await GoInstalledSDKs.process(host)
    sdks["1.0.0"] = "tampered"
    assert await GoInstalledSDKs.process(host) == {
        "1.22.10": "/usr/local/go1.22.10/bin/go"
    }
    assert await GoInstalledSDKs.process(SimulatedHost(name="h")) == {}


# --- Fact: GoModuleInfo -----------------------------------------------------------


async def test_go_module_info_seam_keys_by_directory():
    """The store keys by the same path the caller asks for; an unseeded
    directory reads None and the returned entry is freshly built."""
    info: GoModInfo = {
        "module": "example.com/app",
        "go": "1.23",
        "require": {"github.com/gin-gonic/gin": "v1.10.0"},
    }
    host = SimulatedHost(name="h", go_modules={"/srv/app": info})
    assert await GoModuleInfo.process(host, "/srv/app") == info
    assert await GoModuleInfo.process(host, "/srv/other") is None
    answer = await GoModuleInfo.process(host, "/srv/app")
    answer["require"]["evil.co/x"] = "v0"
    assert await GoModuleInfo.process(host, "/srv/app") == info


# --- Fact: GoBinaryBuildInfo -------------------------------------------------------


async def test_go_binary_build_info_seam_keys_by_path():
    """The store keys by the same binary path the caller asks for; an
    unseeded path reads None and the returned entry is freshly built."""
    info: GoBuildInfo = {
        "go_version": "go1.23.4",
        "path": "example.com/app/cmd/api",
        "module_path": "example.com/app",
        "module_version": "v1.4.2",
        "settings": {"GOOS": "linux"},
    }
    host = SimulatedHost(name="h", go_binaries={"/usr/local/bin/api": info})
    assert await GoBinaryBuildInfo.process(host, "/usr/local/bin/api") == info
    assert await GoBinaryBuildInfo.process(host, "/usr/local/bin/other") is None
    answer = await GoBinaryBuildInfo.process(host, "/usr/local/bin/api")
    answer["settings"]["GOOS"] = "tampered"
    assert await GoBinaryBuildInfo.process(host, "/usr/local/bin/api") == info


# --- gather_fact: parameterized caching --------------------------------------------


async def test_gather_fact_keys_the_parameterized_facts():
    """``gather_fact`` forwards the fact's arguments and keys its cache by
    them: two directories answer separately, a repeat read is served from
    the cache without re-gathering, and a fleet fans out per host."""
    host1 = SimulatedHost(
        name="web1",
        go_modules={"/srv/a": {"module": "a", "go": "1.23", "require": {}}},
        go_version={
            "version": "1.23.4",
            "raw": "go version",
            "goos": "linux",
            "goarch": "amd64",
        },
    )
    host2 = SimulatedHost(name="web2")
    cache = FactCache(host1, phase="prepare")
    first = await cache.get(GoModuleInfo, "/srv/a")
    assert first == {"module": "a", "go": "1.23", "require": {}}
    assert await cache.get(GoModuleInfo, "/srv/a") is first  # cached, no re-gather
    assert await cache.get(GoModuleInfo, "/srv/b") is None
    answers = await gather_fact([host1, host2], GoVersion)
    assert answers == {
        "web1": {
            "version": "1.23.4",
            "raw": "go version",
            "goos": "linux",
            "goarch": "amd64",
        },
        "web2": None,
    }


# --- Operation descriptors: go.env / go.cache_clean / go.build rendering ---------


def test_go_env_set_command_renders_sorted_pairs():
    """One ``go env -w`` batch, every ``KEY=VAL`` a single ``shlex``-quoted
    token in sorted key order -- a value with spaces or metacharacters
    reaches go whole, and the request order never changes the shell."""
    cmd = GoEnvSetCommand(
        assignments=(("GOPROXY", "off"), ("GOFLAGS", "-mod=vendor -trimpath"))
    )
    assert cmd.shell() == "go env -w 'GOFLAGS=-mod=vendor -trimpath' GOPROXY=off"
    # Same pairs, other spelling order: identical shell (sorted rendering).
    same = GoEnvSetCommand(assignments=(("GOFLAGS", "-mod=vendor"), ("GOPROXY", "off")))
    assert same.shell() == "go env -w GOFLAGS=-mod=vendor GOPROXY=off"


def test_go_env_unset_command_renders_sorted_keys():
    """One ``go env -u`` batch of the removed keys, sorted and quoted."""
    cmd = GoEnvUnsetCommand(keys=("GONOSUMCHECK", "GOFLAGS"))
    assert cmd.shell() == "go env -u GOFLAGS GONOSUMCHECK"


def test_go_clean_command_flags_follow_selection():
    """``go clean`` carries ``-cache`` for the build cache and ``-modcache``
    for the module cache; the operation never emits it with neither."""
    assert GoCleanCommand(build_cache=True, mod_cache=False).shell() == (
        "go clean -cache"
    )
    assert GoCleanCommand(build_cache=True, mod_cache=True).shell() == (
        "go clean -cache -modcache"
    )
    assert GoCleanCommand(build_cache=False, mod_cache=True).shell() == (
        "go clean -modcache"
    )


def test_go_build_command_wraps_the_chain_in_sh_c():
    """The whole step is one ``sh -c``-wrapped compound -- ``mkdir -p`` of the
    output's parent, ``cd`` into the source dir, then ``go build`` -- so the
    chain runs together and an ``op(env=...)`` prefix reaches ``go build``.
    ``tags`` join into one comma ``-tags`` list, ``ldflags`` is one argument,
    and every path/value is quoted."""
    cmd = GoBuildCommand(
        src_dir="/srv/app",
        output_path="/out/bin/app",
        pkg="./cmd/server",
        ldflags="-s -w -X main.version=1.2.3",
        tags=("netgo", "osusergo"),
    )
    assert cmd.shell() == (
        """sh -c 'mkdir -p /out/bin && cd /srv/app && go build """
        """-tags netgo,osusergo -ldflags '"'"'-s -w -X main.version=1.2.3'"'"' """
        """-o /out/bin/app ./cmd/server'"""
    )


def test_go_build_command_minimal_and_bare_output():
    """With no tags/ldflags and the default ``.`` package only ``-o`` and the
    package appear; a bare (no-directory) output builds into the current
    directory (``mkdir -p .``), never ``mkdir`` of the binary's own name."""
    minimal = GoBuildCommand(src_dir="/srv/app", output_path="/out/app")
    assert minimal.shell() == (
        "sh -c 'mkdir -p /out && cd /srv/app && go build -o /out/app .'"
    )
    bare = GoBuildCommand(src_dir="/srv/app", output_path="app")
    assert bare.shell() == ("sh -c 'mkdir -p . && cd /srv/app && go build -o app .'")


def test_go_build_command_env_and_sudo_wrap_the_shell():
    """The driver renders ``op(env=...)`` as an ``env K=V`` prefix ahead of the
    ``sh -c`` wrapper (so it applies to the whole build, not just the leading
    ``mkdir``) and ``sudo`` elevates the entire command."""
    cmd = GoBuildCommand(src_dir="/srv/app", output_path="/out/bin/app")
    plain = "sh -c 'mkdir -p /out/bin && cd /srv/app && go build -o /out/bin/app .'"
    assert command_shell(cmd) == plain
    assert command_shell(cmd, sudo=True, env={"GOOS": "linux"}) == (
        f"sudo env GOOS=linux {plain}"
    )


# --- Operation: go.build normalization ------------------------------------------


_BUILD_VERSION = {
    "version": "1.23.4",
    "raw": "go version go1.23.4 linux/amd64",
    "goos": "linux",
    "goarch": "amd64",
}


async def test_go_build_normalizes_tags_and_absorbs_globals():
    """A ``tags`` sequence becomes the tuple on the descriptor; ``**kwargs``
    takes pyinfra's global arguments with no effect."""
    host = SimulatedHost(name="h")
    ctx = _ctx(host)
    commands = [
        c
        async for c in go.build(
            ctx,
            src_dir="/srv/app",
            output_path="/out/app",
            tags=["netgo", "osusergo"],
            untar=False,
            quote=True,
        )
    ]
    assert commands[0].tags == ("netgo", "osusergo")


# --- Operation: SimulatedHost seam dispatch (env/clean/build) -------------------


async def test_go_env_set_unset_seam_mutates_store():
    """``send_command`` maps the two env descriptors onto the ``go_env``
    store: a set persists the pair, an unset drops the key."""
    host = SimulatedHost(name="h", go_env={"GOFLAGS": "-x"})
    await send_command(host, GoEnvSetCommand(assignments=(("GOPROXY", "off"),)))
    assert host.go_env == {"GOFLAGS": "-x", "GOPROXY": "off"}
    await send_command(host, GoEnvUnsetCommand(keys=("GOFLAGS",)))
    assert host.go_env == {"GOPROXY": "off"}


async def test_go_clean_seam_is_a_noop():
    """The simulation models no cache contents, so a ``go clean`` command
    dispatches without touching state (and without error)."""
    host = SimulatedHost(name="h")
    await send_command(host, GoCleanCommand(build_cache=True, mod_cache=True))
    assert host.go_env == {}


async def test_go_build_seam_registers_binary():
    """A build records the output binary embedding ``go`` + the current
    toolchain version -- the exact half ``go.build`` compares -- so a repeat
    build with an unchanged toolchain converges."""
    host = SimulatedHost(name="h", go_version=dict(_BUILD_VERSION))
    await send_command(
        host, GoBuildCommand(src_dir="/srv/app", output_path="/out/bin/app")
    )
    assert host.go_binaries["/out/bin/app"]["go_version"] == "go1.23.4"


# --- Operation: end to end (env / cache_clean / build) --------------------------


def env_deploy(host):
    yield op(go.env, name="Tune go env", settings=(("GOPROXY", "off"),))


def env_unset_deploy(host):
    yield op(go.env, name="Clear go flag", settings=(("GOPROXY", None),))


def clean_deploy(host):
    yield op(go.cache_clean, name="Clean go cache")


def build_deploy(host):
    yield op(
        go.build,
        name="Build app",
        src_dir="/srv/app",
        output_path="/out/bin/app",
    )


async def test_go_env_end_to_end_set_then_unset_cycle():
    """The dry run plans the set and sends nothing, the applied run persists
    the value, a repeat set is a no-op, and the unset pass then clears it."""
    host = SimulatedHost(name="h")

    def factory(entry: dict) -> SimulatedHost:
        return host

    plans, dry_report, _hosts = await run(
        INVENTORY, env_deploy, host_factory=factory, dry=True
    )
    assert dry_report is None
    assert plans["h"][0].changed
    assert plans["h"][0].reason == "set GOPROXY"
    assert host.go_env == {}  # a dry run sends nothing

    _plans, report, _hosts = await run(INVENTORY, env_deploy, host_factory=factory)
    assert "$ go env -w GOPROXY=off" in format_log(report, show_commands=True)
    assert host.go_env == {"GOPROXY": "off"}

    plans2, report2, _hosts2 = await run(INVENTORY, env_deploy, host_factory=factory)
    assert not plans2["h"][0].changed
    assert "[no change: settings already in place]" in format_log(report2, show_commands=True)

    _plans3, report3, _hosts3 = await run(
        INVENTORY, env_unset_deploy, host_factory=factory
    )
    assert "$ go env -u GOPROXY" in format_log(report3, show_commands=True)
    assert host.go_env == {}


async def test_go_cache_clean_end_to_end_always_fires():
    """The stateless clean sends ``go clean -cache`` on every applied run --
    it re-plans even after a run already cleaned -- and the dry run sends
    nothing."""
    host = SimulatedHost(name="h")

    def factory(entry: dict) -> SimulatedHost:
        return host

    plans, _report, _hosts = await run(
        INVENTORY, clean_deploy, host_factory=factory, dry=True
    )
    assert plans["h"][0].changed
    assert plans["h"][0].reason == "clean build cache"

    _plans, report, _hosts = await run(INVENTORY, clean_deploy, host_factory=factory)
    assert "$ go clean -cache" in format_log(report, show_commands=True)
    plans2, report2, _hosts2 = await run(INVENTORY, clean_deploy, host_factory=factory)
    assert plans2["h"][0].changed
    assert "$ go clean -cache" in format_log(report2, show_commands=True)


async def test_go_build_end_to_end_build_then_noop():
    """The dry run plans the build and writes nothing, the applied run
    converges the binary into ``go_binaries``, and the second pass is a
    no-op against the current toolchain."""
    host = SimulatedHost(name="h", go_version=dict(_BUILD_VERSION))

    def factory(entry: dict) -> SimulatedHost:
        return host

    plans, dry_report, _hosts = await run(
        INVENTORY, build_deploy, host_factory=factory, dry=True
    )
    assert dry_report is None
    assert plans["h"][0].changed
    assert plans["h"][0].reason == "/out/bin/app missing, will build"
    assert host.go_binaries == {}  # a dry run sends nothing

    _plans, report, _hosts = await run(INVENTORY, build_deploy, host_factory=factory)
    assert (
        "$ sh -c 'mkdir -p /out/bin && cd /srv/app && "
        "go build -o /out/bin/app .'" in format_log(report, show_commands=True)
    )
    assert host.go_binaries["/out/bin/app"]["go_version"] == "go1.23.4"

    plans2, report2, _hosts2 = await run(INVENTORY, build_deploy, host_factory=factory)
    assert not plans2["h"][0].changed
    assert "[no change: /out/bin/app already built with the current toolchain]" in (
        format_log(report2, show_commands=True)
    )


# --- Exports ----------------------------------------------------------------------


def test_go_module_exports():
    """The package re-exports every fact, entry type, the operation and the
    descriptors, so both ``go.packages`` and ``go.GoPackages`` resolve, and
    the top-level package makes ``from reemote import GoPackages`` (and
    each new fact) work."""
    assert go.GoPackages is GoPackages
    assert go.GoPackageInfo is GoPackageInfo
    assert go.packages is not None
    assert go.GoInstallCommand is GoInstallCommand
    assert go.GoRemoveCommand is GoRemoveCommand
    assert go.env is not None and go.cache_clean is not None and go.build is not None
    assert go.GoEnvSetCommand is GoEnvSetCommand
    assert go.GoEnvUnsetCommand is GoEnvUnsetCommand
    assert go.GoCleanCommand is GoCleanCommand
    assert go.GoBuildCommand is GoBuildCommand
    for name in (
        "GoVersion",
        "GoVersionInfo",
        "GoLatestVersion",
        "GoEnv",
        "GoInstalledSDKs",
        "GoModuleInfo",
        "GoModInfo",
        "GoBinaryBuildInfo",
        "GoBuildInfo",
    ):
        assert getattr(go, name) is globals()[name]
    import reemote

    assert reemote.GoPackages is GoPackages
    assert reemote.GoPackageInfo is GoPackageInfo
    assert reemote.GoInstallCommand is GoInstallCommand
    assert reemote.GoRemoveCommand is GoRemoveCommand
    for name in (
        "GoVersion",
        "GoVersionInfo",
        "GoLatestVersion",
        "GoEnv",
        "GoInstalledSDKs",
        "GoModuleInfo",
        "GoModInfo",
        "GoBinaryBuildInfo",
        "GoBuildInfo",
        "GoEnvSetCommand",
        "GoEnvUnsetCommand",
        "GoCleanCommand",
        "GoBuildCommand",
    ):
        assert getattr(reemote, name) is globals()[name]
        assert name in reemote.__all__
    # The operation functions are reached through the namespace, never the
    # top level.
    assert not hasattr(reemote, "cache_clean")
