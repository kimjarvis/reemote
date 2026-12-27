# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the gem module beyond the YAML fixture corpus.

The fact and operation fixture cases under ``tests/fixtures/modules/gem/`` cover
``GemPackages``/``GemRemoteVersions``/``GemUserInstallDir``/``GemHome``
command-and-parse behavior and the ``gem.packages`` install/upgrade/remove
matrix (pins, glob pins, latest, elevation, scope validation, store gate,
local gem source and platform override). What remains here is what the fixture
harness does not model:

- pure private helpers (``_split_version``, ``_gem_package_spec``,
  ``_gem_split_spec``, ``_gem_env``, ``_scope_key`` and the glob-pin gate);
- the user-scope pin and home-store chain really resolving, executed against a
  ``gem`` shim placed first on ``PATH``;
- ``SimulatedHost`` fact seams, copy semantics and ``send_command`` mutators;
- real-transport routing/privileged store reads (``_RoutingShellHost``),
  ``gather_fact`` fan-out and command failure surfacing;
- structural descriptor rendering (``GemUpdateCommand``, empty token lists) and
  exports, plus unknown ``**kwargs`` absorption;
- multi-step end-to-end ``run``/``run_prepare``+``run_apply``/dry-run
  convergence.

``asyncio_mode = "auto"`` lets the async tests run without decorators.
"""

import os
import shlex
import subprocess
from types import SimpleNamespace

import pytest

from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    format_log,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import CommandError, Host
from reemote.modules import gem
from reemote.modules.gem.gem import (
    GemHome,
    GemInstallCommand,
    GemPackageInfo,
    GemPackages,
    GemRemoteVersions,
    GemRemoveCommand,
    GemUpdateCommand,
    GemUserInstallDir,
    _gem_env,
    _gem_package_spec,
    _gem_split_spec,
    _is_version_glob,
    _pin_satisfied_by,
    _pin_satisfied_by_any,
    _scope_key,
    _split_version,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Returns fixed stdout from ``run_shell``, recording the shell it was
    given so the command parity checks can assert on it."""

    def __init__(self, stdout: str, exit_status: int = 0):
        super().__init__(name="canned")
        self._stdout = stdout
        self.exit_status = exit_status
        self.last_shell: str | None = None

    async def _run_shell(self, shell: str) -> SimpleNamespace:
        self.last_shell = shell
        return SimpleNamespace(
            exit_status=self.exit_status, stdout=self._stdout, stderr=""
        )


def _entry(name: str, version: str, *, default: bool = False) -> GemPackageInfo:
    """One installed ``GemPackageInfo`` entry, spelled once per test; the
    keyword only keys the dict when set, mirroring the parse (issue #120)."""
    entry: GemPackageInfo = {"name": name, "version": version}
    if default:
        entry["default"] = True
    return entry


# --- Shared helpers -----------------------------------------------------------


def test_split_version_splits_at_the_last_equals():
    """reemote's one user-facing pin spelling, shared with apt/dnf/apk/npm:
    the split is at the *last* ``=``, so a version carrying one stays whole."""
    assert _split_version("rails") == ("rails", None)
    assert _split_version("rails=7.1.0") == ("rails", "7.1.0")
    assert _split_version("odd=1=2") == ("odd=1", "2")


def test_gem_package_spec_translates_the_pin_to_gem_grammar():
    """The request's ``=`` becomes gem's ``:`` (pyinfra's ``version_join``);
    an unpinned name passes through verbatim."""
    assert _gem_package_spec("rails=7.1.0") == "rails:7.1.0"
    assert _gem_package_spec("rspec") == "rspec"


def test_gem_split_spec_inverts_the_translation():
    """The seam's reader splits at the last ``:`` -- a gem name never carries
    one, so the split is unambiguous and a bare name yields no version."""
    assert _gem_split_spec("rails:7.1.0") == ("rails", "7.1.0")
    assert _gem_split_spec("rspec") == ("rspec", None)


def test_gem_env_renders_the_command_environment():
    """The two variables the ``gem`` CLI reads, each ``shlex``-quoted; nothing
    precedes ``gem`` when neither is asked for."""
    assert _gem_env(None, None) == ""
    assert _gem_env("/opt/gems", None) == "GEM_HOME=/opt/gems "
    assert _gem_env(None, "/opt/gems") == "GEM_PATH=/opt/gems "
    assert _gem_env("/opt/gems", "/usr/share") == (
        "GEM_HOME=/opt/gems GEM_PATH=/usr/share "
    )
    hostile = "/opt/gems; rm -rf /"
    assert _gem_env(hostile, None) == f"GEM_HOME={shlex.quote(hostile)} "


def test_scope_key_names_the_gem_store():
    """One key per tree gem keeps -- the system ``GEM_HOME``, the invoking
    user's directory (``--user-install``) and each relocated override -- so the
    fact seam and the mutators address the same store; an explicit override
    wins over the user flag."""
    assert _scope_key() == "system"
    assert _scope_key(user_install=True) == "user-install"
    assert _scope_key(gem_home="/opt/gems") == "gem_home=/opt/gems"
    assert _scope_key(gem_path="/opt/gems") == "gem_path=/opt/gems"
    assert _scope_key(user_install=True, gem_home="/opt") == "gem_home=/opt"


# --- Fact: the user-store pin really resolves (shell execution) ---------------

# The pin is a command *substitution*, so no string assertion can prove it
# resolves: what decides idempotence on a real host is the value the remote
# shell substitutes. These tests therefore run the rendered command against a
# ``gem`` shim placed first on ``PATH``, the way the ``BINDIR`` read of
# ``GoPackages.command`` is a shell fallback of exactly this shape. The shim
# records the ``GEM_HOME`` the listing saw in ``PIN_FILE`` and can be told
# whether the machine verb ``gem env user_gemhome`` exists (RubyGems 3.3+, the
# Ubuntu demo host's 3.4.20) or is rejected with an empty stdout (CentOS
# Stream 9's 3.2.33), what ``gem env home`` answers (``HOME_DIR_ANSWER``) and
# what gem's own ``"gem" => "..."`` default-options line holds
# (``CFG_GEM_OPTS``, empty for none).
GEM_SHIM = """\
#!/bin/sh
case "$*" in
    "env user_gemhome")
        if [ "$VERB_KNOWN" = yes ]; then
            echo "$VERB_DIR"
            exit 0
        fi
        echo "ERROR:  While executing gem ... (Gem::CommandLineError)" >&2
        echo "    Unknown environment option [user_gemhome]" >&2
        exit 1
        ;;
    "env home")
        echo "$HOME_DIR_ANSWER"
        exit 0
        ;;
    "env")
        echo "RubyGems Environment:"
        echo "  - RUBYGEMS VERSION: 3.2.33"
        echo "  - INSTALLATION DIRECTORY: $HOME_DIR_ANSWER"
        echo "  - USER INSTALLATION DIRECTORY: $LABEL_DIR"
        echo "  - GEM CONFIGURATION:"
        if [ -n "$CFG_GEM_OPTS" ]; then
            echo "     - \"gem\" => \"$CFG_GEM_OPTS\""
        fi
        exit 0
        ;;
    "list --local")
        printf '%s' "$GEM_HOME" > "$PIN_FILE"
        echo "colorize (1.1.0)"
        exit 0
        ;;
esac
exit 0
"""


def _shim_env(tmp_path, **values) -> dict[str, str]:
    """Environment for a ``gem`` shim run: ``PATH`` first, then the knobs the
    shim's arms read, each with its documented default."""
    env = {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "VERB_KNOWN": "yes",
        "VERB_DIR": "",
        "LABEL_DIR": "/home/dev/.local/share/gem/ruby",
        "HOME_DIR_ANSWER": "/usr/share/gems",
        "CFG_GEM_OPTS": "",
        "PIN_FILE": str(tmp_path / "pin"),
    }
    env.update({key: value for key, value in values.items() if value is not None})
    return env


def _write_gem_shim(tmp_path) -> None:
    shim = tmp_path / "gem"
    shim.write_text(GEM_SHIM, encoding="utf-8")
    shim.chmod(0o755)


def _user_listing_through_shim(
    tmp_path,
    *,
    verb_known: bool,
    verb_dir: str = "",
    label_dir: str = "/home/dev/.local/share/gem/ruby",
    command: str | None = None,
) -> tuple[str, str]:
    """Run one user-scope listing command against the ``gem`` shim.

    Returns the ``GEM_HOME`` the shim's ``gem list`` actually saw together with
    its stdout, so a test can assert both that the pin resolved and that the
    answer parses.
    """
    _write_gem_shim(tmp_path)
    pin_file = tmp_path / "pin"
    env = _shim_env(
        tmp_path,
        VERB_KNOWN="yes" if verb_known else "no",
        VERB_DIR=verb_dir,
        LABEL_DIR=label_dir,
    )
    completed = subprocess.run(
        ["sh", "-c", command or GemPackages.command(user_install=True)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return pin_file.read_text(encoding="utf-8"), completed.stdout


def test_gem_packages_user_pin_falls_back_to_the_env_label(tmp_path):
    """Regression for the RubyGems 3.2.33 shape CentOS Stream 9 ships: the
    ``user_gemhome`` verb exits 1 with nothing on stdout, so the pin must come
    from the ``USER INSTALLATION DIRECTORY`` line of plain ``gem env``. An
    empty pin is not a harmless default -- ``GEM_HOME=`` reads the *system*
    store, the user gem never appears and ``gem.packages`` re-installs it on
    every single run."""
    seen, stdout = _user_listing_through_shim(tmp_path, verb_known=False)
    assert seen == "/home/dev/.local/share/gem/ruby"
    assert GemPackages.parse(stdout.splitlines()) == [_entry("colorize", "1.1.0")]


def test_gem_packages_user_pin_prefers_the_verb(tmp_path):
    """Where the verb exists (RubyGems 3.3+, the Ubuntu host's 3.4.20) it is
    the answer: the label read is a fallback, never a second opinion, so a
    host that reports both uses the machine-readable one."""
    seen, _stdout = _user_listing_through_shim(
        tmp_path,
        verb_known=True,
        verb_dir="/home/dev/.local/share/gem/ruby/3.2.0",
        label_dir="/wrong/store",
    )
    assert seen == "/home/dev/.local/share/gem/ruby/3.2.0"


def test_gem_packages_user_pin_keeps_a_spaced_path(tmp_path):
    """The fallback strips the label and its blanks and keeps the rest of the
    line, so a user directory carrying a space pins whole -- a last-field
    split would silently truncate it back to the empty-pin bug."""
    seen, _stdout = _user_listing_through_shim(
        tmp_path,
        verb_known=False,
        label_dir="/home/dev/My Gems/.local/share/gem/ruby",
    )
    assert seen == "/home/dev/My Gems/.local/share/gem/ruby"


def test_gem_packages_empty_verb_pin_reads_the_system_store(tmp_path):
    """The pre-fix render, kept as the counter-example that gives the fallback
    its reason: asked bare, ``gem env user_gemhome`` exits 1 on 3.2.33 and the
    substitution collapses to an empty ``GEM_HOME`` -- no error anywhere, just
    a listing of the wrong tree."""
    stale = (
        'GEM_HOME="$(gem env user_gemhome 2>/dev/null)" '
        'GEM_PATH="$(gem env user_gemhome 2>/dev/null)" gem list --local'
    )
    seen, _stdout = _user_listing_through_shim(
        tmp_path, verb_known=False, command=stale
    )
    assert seen == ""


# --- Fact: the home-store chain really resolves (shell execution) -------------

# ``GemHome`` is a chain of substitutions like the user pin above, so the
# question is what the remote shell prints, not how the string reads. These
# runs use the same shim, driven by the two knobs the live probes recorded:
# CentOS Stream 9's root answers ``gem env home`` with the RPM's own
# ``/usr/share/gems`` while its configuration default installs into
# ``/usr/local/share/gems`` (issue #132), and AlmaLinux 10 and Ubuntu have no
# such line at all, so the verb alone is the answer.


def _gem_home_through_shim(
    tmp_path,
    *,
    cfg_gem_opts: str | None = None,
    home_dir: str = "/usr/share/gems",
    command: str | None = None,
) -> str:
    """Run one store-resolution shell against the shim; its printed directory."""
    _write_gem_shim(tmp_path)
    completed = subprocess.run(
        ["sh", "-c", command or GemHome.command()],
        env=_shim_env(tmp_path, CFG_GEM_OPTS=cfg_gem_opts, HOME_DIR_ANSWER=home_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout.strip()


def test_gem_home_chain_prefers_the_configured_install_dir(tmp_path):
    """The CentOS Stream 9 root shape: ``gem env home`` names the RPM store,
    gem's own default options name the one the commands write -- and that is
    what the chain prints. Gating on the verb alone queued the RPM bundler the
    uninstaller cannot reach and vetoed the gems installed into the real
    store, which is issue #132 in both directions."""
    assert (
        _gem_home_through_shim(
            tmp_path,
            cfg_gem_opts="--install-dir=/usr/local/share/gems --bindir /usr/local/bin",
            home_dir="/usr/share/gems",
        )
        == "/usr/local/share/gems"
    )


def test_gem_home_chain_falls_back_to_env_home(tmp_path):
    """The AlmaLinux 10, Ubuntu and unprivileged shapes: with no
    ``--install-dir`` on the configuration line the substitution is empty and
    the verb answers, so nothing is lost where the host has no default."""
    assert _gem_home_through_shim(tmp_path, home_dir="/var/lib/gems/3.3.0") == (
        "/var/lib/gems/3.3.0"
    )
    assert (
        _gem_home_through_shim(
            tmp_path,
            cfg_gem_opts="--user-install --bindir /home/supervisor/bin",
            home_dir="/usr/share/gems",
        )
        == "/usr/share/gems"
    )


def test_gem_home_chain_keeps_the_space_separated_form(tmp_path):
    """``--install-dir /path`` is the same option written with a space instead
    of an ``=``, and a closing quote can sit right against the path when the
    option is last -- both forms resolve, neither keeps a stray character."""
    assert (
        _gem_home_through_shim(
            tmp_path, cfg_gem_opts="--install-dir /opt/gems --bindir /usr/bin"
        )
        == "/opt/gems"
    )
    assert (
        _gem_home_through_shim(tmp_path, cfg_gem_opts="--verbose --install-dir=/srv/gems")
        == "/srv/gems"
    )


def test_gem_home_pre_fix_verb_chooses_the_wrong_store(tmp_path):
    """The counter-example, run rather than asserted: asked plainly on the same
    host, ``gem env home`` prints the RPM directory silently -- no error, just
    the tree no gem command will ever write."""
    assert (
        _gem_home_through_shim(
            tmp_path,
            cfg_gem_opts="--install-dir=/usr/local/share/gems",
            command="gem env home",
        )
        == "/usr/share/gems"
    )


# --- Fact: SimulatedHost seam -------------------------------------------------


async def test_gem_packages_reads_the_simulated_seam():
    """A SimulatedHost answers from its ``gem_packages`` store, bypassing the
    shell; the default empty store reads as ``[]``."""
    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.1.0"]}})
    assert await GemPackages.process(host) == [_entry("rails", "7.1.0")]
    assert await GemPackages.process(SimulatedHost(name="h")) == []


async def test_gem_packages_seam_reports_every_version():
    """gem keeps several versions installed at once, so the seam projects one
    entry per name/version pair, sorted and de-duplicated."""
    host = SimulatedHost(
        name="h", gem_packages={"system": {"rails": ["7.1.0", "7.0.0", "7.1.0"]}}
    )
    assert await GemPackages.process(host) == [
        _entry("rails", "7.0.0"),
        _entry("rails", "7.1.0"),
    ]


async def test_gem_packages_seam_addresses_one_scope():
    """The scope a read names selects the tree it answers from, so a system, a
    user and a relocated store on one host never cross-report."""
    host = SimulatedHost(
        name="h",
        gem_packages={
            "system": {"rails": ["7.1.0"]},
            "user-install": {"paint": ["2.3.0"]},
            "gem_home=/opt/gems": {"rspec": ["3.12.0"]},
        },
    )
    assert await GemPackages.process(host) == [_entry("rails", "7.1.0")]
    assert await GemPackages.process(host, user_install=True) == [
        _entry("paint", "2.3.0")
    ]
    assert await GemPackages.process(host, gem_home="/opt/gems") == [
        _entry("rspec", "3.12.0")
    ]
    # A scope the simulation holds no tree for is nothing installed there.
    assert await GemPackages.process(host, gem_home="/srv/other") == []


async def test_gem_packages_seam_returns_copies():
    """Mutating a returned entry never touches the simulated state, so the
    seam hands back freshly built dicts."""
    host = SimulatedHost(name="h", gem_packages={"system": {"a": ["1"], "b": ["2"]}})
    entries = await GemPackages.process(host)
    entries[0]["version"] = "tampered"
    assert await GemPackages.process(host) == [_entry("a", "1"), _entry("b", "2")]


async def test_gather_fact_gem_packages_fans_out():
    """Across a simulated fleet each host answers from its own seam store,
    keyed by host name."""
    host1 = SimulatedHost(name="web1", gem_packages={"system": {"rails": ["7.1.0"]}})
    host2 = SimulatedHost(name="web2")
    answers = await gather_fact([host1, host2], GemPackages)
    assert answers == {"web1": [_entry("rails", "7.1.0")], "web2": []}


# --- Operation: command descriptors -------------------------------------------


def test_gem_update_command_renders_the_update_verb():
    """pyinfra's ``upgrade_command``: ``gem update``, bare names only."""
    assert GemUpdateCommand(packages=("rails",)).shell() == (
        "gem update --norc --no-user-install --no-document rails"
    )


def test_gem_commands_omit_empty_lists():
    """A command with no tokens stays bare, so no trailing space reaches the
    log."""
    assert (
        GemInstallCommand(packages=()).shell()
        == "gem install --norc --no-user-install --no-document"
    )
    assert GemUpdateCommand(packages=()).shell() == (
        "gem update --norc --no-user-install --no-document"
    )


# --- Operation: wildcard version pins (issue #81) --------------------------------


def test_gem_version_glob_pin_helpers():
    """The pure comparison behind the gate: only ``*``, ``?`` and ``[`` mark a
    pattern (none can occur in a version ``gem list`` printed), the match is a
    case-sensitive ``fnmatch`` of the whole string, and a pattern is tested
    against every recorded version."""
    assert _is_version_glob("7.1.*")
    assert _is_version_glob("7.1.?")
    assert _is_version_glob("7.[0-9].0")
    assert not _is_version_glob("7.1.0")
    assert not _is_version_glob("1.1.0.beta4")
    assert _pin_satisfied_by("7.1.*", "7.1.0")
    assert not _pin_satisfied_by("7.1.*", "8.0.0")
    assert _pin_satisfied_by("7.1.?", "7.1.0")
    assert _pin_satisfied_by("7.[0-9].0", "7.1.0")
    assert _pin_satisfied_by("7.1.0", "7.1.0")
    assert not _pin_satisfied_by("7.1", "7.1.0")
    assert not _pin_satisfied_by("7.1.*", "7.1")
    assert _pin_satisfied_by_any("7.1.*", ["7.0.0", "7.1.0"])
    assert not _pin_satisfied_by_any("7.1.*", ["7.0.0", "8.0.0"])
    assert not _pin_satisfied_by_any("7.1.*", [])


async def test_gem_install_seam_glob_pin_resolves_a_matching_version():
    """Issue #81's seam: a wildcard install records the already-recorded version
    when the pattern matches it (what real gem resolves the requirement to) and
    the pattern itself otherwise -- which satisfies its own pin on the next
    pass."""
    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.1.0"]}})
    await send_command(host, GemInstallCommand(packages=("rails:7.1.*",)))
    assert host.gem_packages == {"system": {"rails": ["7.1.0"]}}
    await send_command(host, GemInstallCommand(packages=("rails:8.*",)))
    assert host.gem_packages == {"system": {"rails": ["7.1.0", "8.*"]}}


async def test_gem_remove_seam_glob_pin_drops_a_matching_version():
    """A pinned removal token drops every version the pin satisfies, wildcard
    included (issue #81) -- the same comparison the operation's gate makes."""
    host = SimulatedHost(
        name="h",
        gem_packages={"system": {"rails": ["7.0.0", "7.1.0", "7.1.1"]}},
    )
    await send_command(host, GemRemoveCommand(names=("rails",), version="7.2.*"))
    assert host.gem_packages == {"system": {"rails": ["7.0.0", "7.1.0", "7.1.1"]}}
    await send_command(host, GemRemoveCommand(names=("rails",), version="7.1.*"))
    assert host.gem_packages == {"system": {"rails": ["7.0.0"]}}


async def test_gem_packages_glob_pin_end_to_end_converges():
    """Issue #81's acceptance, end to end: a wildcard pin on a host already at a
    matching 7.1.x is a no-op from the first pass, and on a host at another line
    the install lands once and the next prepare converges."""

    def glob_deploy(host):
        yield op(
            gem.packages,
            name="Install any rails 7.1.x",
            packages=("rails=7.1.*",),
            sudo=True,
        )

    satisfied = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.1.0"]}})
    _runtimes, plans = await run_prepare([satisfied], glob_deploy)
    assert not plans["h"][0].changed
    assert plans["h"][0].reason == "all packages present"

    other = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.0.0"]}})
    runtimes2, plans2 = await run_prepare([other], glob_deploy)
    assert plans2["h"][0].changed
    report = await run_apply(runtimes2, plans=plans2)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (GemInstallCommand(packages=("rails:7.1.*",)),)
    assert other.gem_packages == {"system": {"rails": ["7.0.0", "7.1.*"]}}
    _runtimes, plans3 = await run_prepare([other], glob_deploy)
    assert not plans3["h"][0].changed
    assert plans3["h"][0].reason == "all packages present"


# --- Operation: removal store gate (issue #120) --------------------------------


class _RoutingShellHost(Host):
    """Answers each shell from the first needle its text contains, recording
    every shell in order -- the shape the store gate's three reads need."""

    def __init__(self, answers: dict[str, str]):
        super().__init__(name="routing")
        self._answers = answers
        self.shells: list[str] = []

    async def _run_shell(self, shell: str) -> SimpleNamespace:
        self.shells.append(shell)
        for needle, stdout in self._answers.items():
            if needle in shell:
                return SimpleNamespace(exit_status=0, stdout=stdout, stderr="")
        return SimpleNamespace(exit_status=0, stdout="", stderr="")


async def test_gem_packages_removal_gate_reads_the_home_store_for_real():
    """The whole gate over the real path, mirroring the live alma10 probes:
    three reads in order (plain listing, the store chain, the store-pinned
    listing); the bundler is absent from the pinned store and the default-ge-
    m-flagged stringio survives even *inside* it -- both are skipped, only
    rake is queued."""
    host = _RoutingShellHost(
        {
            "gem env": "/usr/local/share/gems\n",
            "GEM_HOME=": "rake (13.2.1)\nstringio (default: 3.1.1)\n",
            "gem list --local": (
                "bundler (2.5.22)\nrake (13.2.1)\nstringio (default: 3.1.1)\n"
            ),
        }
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in gem.packages(
            ctx, packages=("bundler", "stringio", "rake"), present=False
        )
    ]
    assert ctx.changed
    assert commands == [GemRemoveCommand(names=("rake",))]
    assert ctx.reason == (
        "1 package(s) to remove; not removable by gem (default or outside "
        "the writable store): bundler, stringio"
    )
    assert host.shells == [
        GemPackages.command(),
        GemHome.command(),
        GemPackages.command(
            gem_home="/usr/local/share/gems", gem_path="/usr/local/share/gems"
        ),
    ]


async def test_gem_packages_removal_gate_asks_the_privileged_store():
    """The CentOS Stream 9 shape of issue #132: the request escalates, so the
    store read must escalate with it -- the second transport call is the
    self-wrapped chain under ``sudo``, and the queue still comes from the store
    root's gem writes to rather than the RPM's."""
    host = _RoutingShellHost(
        {
            "gem env": "/usr/local/share/gems\n",
            "GEM_HOME=": "rake (13.2.1)\n",
            "gem list --local": "bundler (2.5.22)\nrake (13.2.1)\n",
        }
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"), sudo=True)
    commands = [
        c async for c in gem.packages(ctx, packages=("bundler", "rake"), present=False)
    ]
    assert commands == [GemRemoveCommand(names=("rake",))]
    assert ctx.reason == (
        "1 package(s) to remove; not removable by gem (default or outside "
        "the writable store): bundler"
    )
    assert shlex.split(host.shells[0]) == ["gem", "list", "--local"]
    assert shlex.split(host.shells[1])[:3] == ["sudo", "sh", "-c"]
    assert shlex.split(host.shells[1])[3] == GemHome.command()
    assert host.shells[2] == GemPackages.command(
        gem_home="/usr/local/share/gems", gem_path="/usr/local/share/gems"
    )


async def test_gem_packages_store_gate_end_to_end_converges():
    """Issue #120's acceptance shape (the ruby role's undo): the teardown
    removes what gem owns in the home store, skips the RPM-provided bundler
    -- and the *next* pass is a stable no-op rather than a failing
    uninstall."""

    def teardown(host):
        yield op(
            gem.packages,
            name="Remove gems",
            packages=("bundler", "rake"),
            present=False,
            sudo=True,
        )

    host = SimulatedHost(
        name="h",
        gem_home_dir="/usr/local/share/gems",
        gem_packages={
            "system": {"bundler": ["2.5.22"], "rake": ["13.2.1"]},
            "gem_home=/usr/local/share/gems": {"rake": ["13.2.1"]},
        },
    )
    runtimes, plans = await run_prepare([host], teardown)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (GemRemoveCommand(names=("rake",)),)
    assert host.gem_packages["system"] == {"bundler": ["2.5.22"]}
    _runtimes, plans = await run_prepare([host], teardown)
    assert not plans["h"][0].changed
    assert plans["h"][0].reason == (
        "no packages to remove; not removable by gem (default or outside "
        "the writable store): bundler"
    )


# --- Remote versions and user directory facts ---------------------------------


async def test_gem_remote_versions_reads_seam_and_gathers_per_host():
    host = SimulatedHost(
        name="h", gem_remote_versions={"rails": ["8.0.0", "7.1.0", "8.0.0"]}
    )
    assert await GemRemoteVersions.process(host, "rails") == [
        _entry("rails", "8.0.0"),
        _entry("rails", "7.1.0"),
    ]
    answers = await gather_fact(
        [host, SimulatedHost(name="empty")], GemRemoteVersions, "rails"
    )
    assert answers == {
        "h": [_entry("rails", "8.0.0"), _entry("rails", "7.1.0")],
        "empty": [],
    }


async def test_gem_remote_versions_command_failure_is_not_absence():
    host = CannedShellHost("", exit_status=1)
    with pytest.raises(CommandError):
        await GemRemoteVersions.process(host, "rails")
    assert "--remote" in host.last_shell


async def test_gem_user_install_dir_seam_is_non_none():
    host = SimulatedHost(name="h")
    assert await GemUserInstallDir.process(host) == host.gem_user_install_dir


# --- Fact: GemHome -------------------------------------------------------------


def test_gem_home_command_is_valid_shell():
    """The chain is assignments, a test, a substitution and a printf, so a
    stray quote would break every real read while the offline suite stayed
    green -- the rendered shell is therefore parsed before it is trusted."""
    subprocess.run(["sh", "-n"], input=GemHome.command(), text=True, check=True)


async def test_gem_home_seam_default_is_the_absent_answer():
    """The empty ``gem_home_dir`` default is ``None``, so an unseeded
    simulated host keeps the removal gate off the extra store read -- and off
    the transport (issue #120)."""
    host = SimulatedHost(name="h")
    assert await GemHome.process(host) is None
    seeded = SimulatedHost(name="h", gem_home_dir="/opt/gems")
    assert await GemHome.process(seeded) == "/opt/gems"


# --- Latest remote-version matrix ---------------------------------------------


async def test_gem_latest_end_to_end_converges_and_dry_sends_nothing():
    host = SimulatedHost(
        name="h",
        gem_packages={"system": {"rails": ["7.0.0"]}},
        gem_remote_versions={"rails": ["8.0.0"]},
    )

    def deploy(host):
        yield op(gem.packages, name="Latest rails", packages=("rails",), latest=True)

    runtimes, plans = await run_prepare([host], deploy)
    assert plans["h"][0].changed
    # Prepare alone sends nothing.
    assert host.gem_packages["system"]["rails"] == ["7.0.0"]
    runtimes, plans = await run_prepare([host], deploy)
    await run_apply(runtimes, plans=plans)
    assert host.gem_packages["system"]["rails"] == ["7.0.0", "8.0.0"]
    _runtimes, plans = await run_prepare([host], deploy)
    assert not plans["h"][0].changed


async def test_gem_local_source_simulation_keeps_requested_identity():
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        command
        async for command in gem.packages(
            ctx, packages=("rails",), gem_source="/tmp/rails.gem"
        )
    ]
    await send_command(host, commands[0])
    assert host.gem_packages == {"system": {"rails": [""]}}


async def test_gem_simulation_bare_install_resolves_remote_newest():
    host = SimulatedHost(name="h", gem_remote_versions={"rails": ["8.0.0"]})
    await send_command(host, GemInstallCommand(packages=("rails",)))
    assert host.gem_packages["system"]["rails"] == ["8.0.0"]
    await send_command(host, GemUpdateCommand(packages=("rails",)))
    assert host.gem_packages["system"]["rails"] == ["8.0.0"]


# --- Operation: kwargs absorption ---------------------------------------------


async def test_gem_packages_absorbs_the_pyinfra_globals():
    """``**kwargs`` takes pyinfra's global arguments and any unknown keyword
    with no effect, like every sibling module."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in gem.packages(
            ctx, packages=("rails",), untar=False, clean=False, quote=True
        )
    ]
    assert commands == [GemInstallCommand(packages=("rails",))]


# --- Operation: SimulatedHost seam dispatch ------------------------------------


async def test_gem_install_seam_records_the_addressed_scope():
    """``send_command`` maps ``GemInstallCommand`` onto the store its scope
    names: a pin appends that version (gem keeps versions side by side) and an
    unpinned new name gets the ``[""]`` placeholder."""
    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.0.0"]}})
    await send_command(
        host, GemInstallCommand(packages=("rails:7.1.0", "rspec", "paint"))
    )
    assert host.gem_packages == {
        "system": {"rails": ["7.0.0", "7.1.0"], "rspec": [""], "paint": [""]}
    }
    # A user-scope install never lands in the system store.
    await send_command(
        host, GemInstallCommand(packages=("nokogiri",), user_install=True)
    )
    assert host.gem_packages["user-install"] == {"nokogiri": [""]}


async def test_gem_update_seam_leaves_versions_without_a_catalog():
    """Legacy direct descriptor use stays unchanged when no catalog is seeded."""
    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.0.0"]}})
    await send_command(host, GemUpdateCommand(packages=("rails",)))
    assert host.gem_packages == {"system": {"rails": ["7.0.0"]}}


async def test_gem_remove_seam_drops_the_name_or_version():
    """A bare removal pops the whole name; a pinned one drops only that
    version, popping the name once none remain; an absent name or scope is
    tolerated."""
    host = SimulatedHost(
        name="h",
        gem_packages={"system": {"rails": ["7.0.0", "7.1.0"], "rspec": ["3.12.0"]}},
    )
    await send_command(host, GemRemoveCommand(names=("rails",), version="7.1.0"))
    assert host.gem_packages["system"]["rails"] == ["7.0.0"]
    await send_command(host, GemRemoveCommand(names=("rails",), version="7.0.0"))
    assert "rails" not in host.gem_packages["system"]
    await send_command(host, GemRemoveCommand(names=("rspec",)))
    assert host.gem_packages == {"system": {}}
    await send_command(host, GemRemoveCommand(names=("absent",), user_install=True))


# --- Operation: end to end ----------------------------------------------------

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
        gem.packages,
        name="Install gems",
        packages=("rails=7.1.0", "rspec"),
        sudo=True,
    )


async def test_gem_packages_end_to_end_install_then_noop():
    """Issue #57's acceptance criteria through ``run``: the dry run plans the
    pinned system install under sudo and sends nothing, the applied run
    converges the host, and the second pass reports no change."""
    host = SimulatedHost(name="h")

    def factory(entry: dict) -> SimulatedHost:
        return host

    plans, dry_report, _hosts = await run(
        INVENTORY, install_deploy, host_factory=factory, dry=True
    )
    assert dry_report is None
    assert plans["h"][0].changed
    assert plans["h"][0].reason == "2 package(s) to install"
    assert host.gem_packages == {}  # a dry run sends nothing

    _plans, report, _hosts = await run(INVENTORY, install_deploy, host_factory=factory)
    log = format_log(report, show_commands=True)
    assert (
        "$ sudo gem install --norc --no-user-install --no-document rails:7.1.0 rspec"
        in log
    )
    assert host.gem_packages == {"system": {"rails": ["7.1.0"], "rspec": [""]}}

    plans2, report2, _hosts = await run(INVENTORY, install_deploy, host_factory=factory)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"
    log2 = format_log(report2, show_commands=True)
    assert "[no change: all packages present]" in log2
    assert "$ " not in log2


async def test_gem_packages_end_to_end_removal_cycle():
    """One deploy installs then removes: the apply log shows both shells and
    the removal -- a fresh step with its own fact cache -- sees the install's
    mutation."""

    def cycle_deploy(host):
        yield op(gem.packages, name="Install rails", packages=("rails",))
        yield op(gem.packages, name="Remove rails", packages=("rails",), present=False)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], cycle_deploy)
    assert plans["h"][0].changed
    # Prepare reads pre-deployment state only: the still-empty store has
    # nothing to remove.
    assert not plans["h"][1].changed
    assert plans["h"][1].reason == "no packages to remove"
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert "$ gem install --norc --no-user-install --no-document rails" in log
    assert "$ gem uninstall --norc --no-user-install -a -x -I rails" in log
    assert host.gem_packages == {"system": {}}


async def test_gem_packages_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare, so a host whose store already has one
    of two names plans only the other and stays untouched."""

    def deploy(host):
        yield op(gem.packages, name="Ensure", packages=("rails", "rspec"))

    plans, report, hosts = await run(
        INVENTORY,
        deploy,
        host_factory=lambda entry: SimulatedHost(
            name=entry["host"], gem_packages={"system": {"rails": ["7.1.0"]}}
        ),
        dry=True,
    )
    assert report is None
    assert plans["h"][0].changed
    assert plans["h"][0].reason == "1 package(s) to install"
    assert hosts[0].gem_packages == {"system": {"rails": ["7.1.0"]}}


# --- Exports ------------------------------------------------------------------


def test_gem_module_exports():
    """The package re-exports the fact, its entry type, the operation and the
    descriptors, so both ``gem.packages`` and ``gem.GemPackages`` resolve."""
    assert gem.GemPackages is GemPackages
    assert gem.GemRemoteVersions is GemRemoteVersions
    assert gem.GemUserInstallDir is GemUserInstallDir
    assert gem.GemHome is GemHome
    assert gem.GemPackageInfo is GemPackageInfo
    assert gem.packages is not None
    assert gem.GemInstallCommand is GemInstallCommand
    assert gem.GemUpdateCommand is GemUpdateCommand
    assert gem.GemRemoveCommand is GemRemoveCommand
