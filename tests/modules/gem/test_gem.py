# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the gem module: the ``GemPackages`` fact and ``gem.packages``.

Covers ``reemote.modules.gem.gem.GemPackages`` -- the installed RubyGems
packages as ``GemPackageInfo`` entries -- both over the real-transport path (a
``CannedShellHost`` returning canned ``gem list --local`` output, including the
shapes a live gem prints that pyinfra's ``[0-9.]+`` regex silently drops: a
multi-version row, a ``default:`` annotation, a platform tag and a name
carrying a ``.``) and through the ``SimulatedHost`` seam, plus the
``user_install``/``gem_home``/``gem_path``/``gem_bin`` arguments threading the
gem scope and the ``gather_fact`` fan-out. The ``GemHome`` fact and the
store gate it backs -- removals queue only against what ``gem uninstall`` can
reach (issue #120), read from the store gem's own default options point at and
from the identity the request escalates to (issue #132) -- are covered on both
paths too.

The user-scope pin and the home-store resolution are command substitutions, so
they are additionally executed against a ``gem`` shim placed first on ``PATH``:
what decides idempotence on a real host is the value the shell resolves, not
the spelling of the command.

The ``gem.packages`` operation -- a pyinfra port reading ``GemPackages``,
extended to the surface the Ansible ``gem`` module needs (issue #57) -- is
exercised over its three command descriptors (``GemInstallCommand`` /
``GemUpdateCommand`` / ``GemRemoveCommand``), their rendering (``gem install``/
``gem update``/``gem uninstall`` with the deterministic ``--[no-]user-install``
scope flag, the non-interactive ``-a``/``--version``/``-x``/``-I`` removal
flags and the ``GEM_HOME``/``GEM_PATH`` command environment), elevation and
shell quoting, the version-aware idempotence (exact ``=`` pins translated to
gem's ``:`` install token and to ``--version`` on removal), the ``latest``
upgrade path, removal subsumption of a pin by a bare name, the removal
store gate (an RPM-provided or default gem is skipped with a reason, not
queued to fail, issue #120), the
``user_install``/``gem_home`` scope validation, the ``SimulatedHost`` seam
dispatch (per-scope stores holding a version list per name), and end to end
through ``run`` / ``run_prepare`` + ``run_apply`` (sudo elevation, per-step
fresh-cache no-ops, and a dry run).

``asyncio_mode = "auto"`` lets the async tests run without decorators.
"""

import os
import shlex
import subprocess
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


# --- Fact: command parity -----------------------------------------------------


def test_gem_packages_command_is_the_local_listing():
    """``gem list --local``, pyinfra's own probe: the locally installed gems,
    not the remote index."""
    assert GemPackages.command() == "gem list --local"


def test_gem_packages_command_pins_the_user_store():
    """``gem list`` has no ``--user-install`` flag, so the user scope is
    addressed by path: the resolved user gem directory pinned into both
    ``GEM_HOME`` and ``GEM_PATH``, so the listing reads exactly the tree a
    ``--user-install`` command writes. ``gem env user_gemhome`` is asked first
    and the ``gem env`` label read is the fallback, because the verb does not
    exist before RubyGems 3.3."""
    assert GemPackages.command(user_install=True) == (
        'GEM_USER_DIR="$(gem env user_gemhome 2>/dev/null)"; '
        '[ -z "$GEM_USER_DIR" ] && '
        'GEM_USER_DIR="$(gem env | sed -n '
        "'s/^[^:]*USER INSTALLATION DIRECTORY:[[:space:]]*//p')\"; "
        "printf '%s\\n' \"$GEM_USER_DIR\"; "
        'GEM_HOME="$GEM_USER_DIR" GEM_PATH="$GEM_USER_DIR" gem list --local'
    )


def test_gem_packages_command_threads_the_overrides():
    """An explicit ``GEM_HOME``/``GEM_PATH`` relocates the whole store, user
    flag or not, and renders as the assignments gem reads."""
    assert GemPackages.command(gem_home="/opt/gems") == (
        "GEM_HOME=/opt/gems gem list --local"
    )
    assert GemPackages.command(gem_home="/opt/gems", gem_path="/usr/share") == (
        "GEM_HOME=/opt/gems GEM_PATH=/usr/share gem list --local"
    )


def test_gem_packages_command_threads_the_executable():
    """Ansible's ``executable``: a relocated gem is named verbatim (and quoted
    when it carries a metacharacter), so an rbenv/rvm shim is addressable."""
    assert GemPackages.command(gem_bin="/usr/local/bin/gem") == (
        "/usr/local/bin/gem list --local"
    )


def test_gem_packages_command_quotes_a_hostile_override():
    """A path carrying a metacharacter is quoted, so it never reaches the
    remote shell unescaped."""
    hostile = "/opt/gems; rm -rf /"
    assert GemPackages.command(gem_home=hostile) == (
        f"GEM_HOME={shlex.quote(hostile)} gem list --local"
    )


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


# --- Fact: real-transport parsing (live gem shapes) ---------------------------

# A listing as a live gem prints it: the header, a single-version row, a
# multi-version row, a ``default:`` annotation (kept as the entry's
# ``default`` flag), a trailing `` default`` and a platform-suffixed version.
LISTING_OUTPUT = """\
*** LOCAL GEMS ***

pydash (3.48)
json (2.6.3, 2.6.1)
stringio (default: 3.0.1)
bigdecimal (3.1.4 default)
nokogiri (1.16.5 x86_64-linux)
"""


async def test_gem_packages_parses_the_listing():
    """Over the real-transport path every ``name (versions)`` row contributes
    one entry per version; the header is discarded, versions are sorted, both
    ``default`` spellings survive as the flag, and the gathered command is
    the fact's own."""
    host = CannedShellHost(LISTING_OUTPUT)
    assert await GemPackages.process(host) == [
        _entry("bigdecimal", "3.1.4", default=True),
        _entry("json", "2.6.1"),
        _entry("json", "2.6.3"),
        _entry("nokogiri", "1.16.5"),
        _entry("pydash", "3.48"),
        _entry("stringio", "3.0.1", default=True),
    ]
    assert host.last_shell == GemPackages.command()


async def test_gem_packages_parses_pyinfras_fixture():
    """pyinfra's own fact fixture: ``pydash (3.48)`` reads as the single
    ``{"pydash": ["3.48"]}`` entry -- reemote reports it as one
    ``GemPackageInfo``."""
    assert await GemPackages.process(CannedShellHost("pydash (3.48)\n")) == [
        _entry("pydash", "3.48")
    ]


async def test_gem_packages_keeps_rows_pyinfras_regex_drops():
    """Deliberate widening of pyinfra's ``^([a-zA-Z0-9\\-\\+\\_]+)\\s\\(([0-9\\.]+)\\)$``:
    a name carrying a ``.``, a multi-version row and a prerelease version all
    survive here, where pyinfra silently discards them."""
    output = "io-console (0.6.0)\nrails (7.1.0, 7.0.0)\ncandidate (1.1.0.beta4)\n"
    assert await GemPackages.process(CannedShellHost(output)) == [
        _entry("candidate", "1.1.0.beta4"),
        _entry("io-console", "0.6.0"),
        _entry("rails", "7.0.0"),
        _entry("rails", "7.1.0"),
    ]


async def test_gem_packages_unparsable_output_reads_empty():
    """The bare-store answer (only a header) and output with no listing rows at
    all read as ``[]``, the counterpart of pyinfra's ``default = dict``."""
    assert await GemPackages.process(CannedShellHost("*** LOCAL GEMS ***\n")) == []
    assert await GemPackages.process(CannedShellHost("")) == []
    assert await GemPackages.process(CannedShellHost("gem: not found")) == []


def test_gem_packages_default_annotation_survives_parsing():
    """Issue #120: the annotation is provenance, not noise -- the removal gate
    needs it to tell a Ruby-shipped gem from an installed one. A pair printed
    *both* annotated and plainly (reinstalled over) is an ordinary install,
    whichever row came first: the copy in the writable store IS removable."""
    assert GemPackages.parse(["stringio (default: 3.0.1)"]) == [
        _entry("stringio", "3.0.1", default=True)
    ]
    assert GemPackages.parse(["bigdecimal (3.1.4 default)"]) == [
        _entry("bigdecimal", "3.1.4", default=True)
    ]
    assert GemPackages.parse(
        ["stringio (default: 3.0.1)", "stringio (3.0.1)"]
    ) == [_entry("stringio", "3.0.1")]
    assert GemPackages.parse(
        ["rake (13.2.1, default: 13.1.0)"]
    ) == [_entry("rake", "13.1.0", default=True), _entry("rake", "13.2.1")]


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


async def test_gem_packages_threads_scope_over_the_real_path():
    """The operation's scope arguments reach the fact's command, so the listing
    always reports the tree the commands mutate."""
    host = CannedShellHost("")
    await GemPackages.process(host, user_install=True)
    assert host.last_shell == GemPackages.command(user_install=True)
    await GemPackages.process(host, gem_home="/opt/gems")
    assert host.last_shell == GemPackages.command(gem_home="/opt/gems")


async def test_gather_fact_gem_packages_fans_out():
    """Across a simulated fleet each host answers from its own seam store,
    keyed by host name."""
    host1 = SimulatedHost(name="web1", gem_packages={"system": {"rails": ["7.1.0"]}})
    host2 = SimulatedHost(name="web2")
    answers = await gather_fact([host1, host2], GemPackages)
    assert answers == {"web1": [_entry("rails", "7.1.0")], "web2": []}


# --- Operation: command descriptors -------------------------------------------


def test_gem_install_command_renders_the_system_scope():
    """The scope flag is rendered in *both* directions, so the tree written is
    always the one the fact read -- never gem's own writable-GEM_HOME
    heuristic."""
    assert GemInstallCommand(packages=("rails:7.1.0", "rspec")).shell() == (
        "gem install --norc --no-user-install --no-document rails:7.1.0 rspec"
    )


def test_gem_install_command_renders_the_user_scope():
    assert GemInstallCommand(packages=("paint",), user_install=True).shell() == (
        "gem install --norc --user-install --no-document paint"
    )


def test_gem_install_command_threads_bindir_and_env():
    """Ansible's ``bindir`` and the ``GEM_HOME``/``GEM_PATH`` overrides render
    immediately before ``gem`` (the assignments) and after the verb (bindir)."""
    cmd = GemInstallCommand(
        packages=("rspec",), bindir="/usr/local/bin", gem_home="/opt/gems"
    )
    assert cmd.shell() == (
        "GEM_HOME=/opt/gems gem install --norc --no-user-install "
        "--bindir /usr/local/bin --no-document rspec"
    )


def test_gem_install_command_quotes_a_hostile_token():
    """A metacharacter inside a token stays quoted, so it never reaches the
    remote shell unescaped."""
    hostile = "rails;touch /tmp/pwned"
    assert GemInstallCommand(packages=(hostile,)).shell() == (
        f"gem install --norc --no-user-install --no-document {shlex.quote(hostile)}"
    )


def test_gem_update_command_renders_the_update_verb():
    """pyinfra's ``upgrade_command``: ``gem update``, bare names only."""
    assert GemUpdateCommand(packages=("rails",)).shell() == (
        "gem update --norc --no-user-install --no-document rails"
    )


def test_gem_remove_command_renders_non_interactive_flags():
    """A deliberate deviation from pyinfra's bare ``gem uninstall <pkg>``,
    which stops at prompts an unattended deploy cannot answer: an unpinned
    removal carries ``-a`` (all versions), a pinned one ``--version``, and both
    carry ``-x`` (drop executables) and ``-I`` (ignore dependents)."""
    assert GemRemoveCommand(names=("bower",)).shell() == (
        "gem uninstall --norc --no-user-install -a -x -I bower"
    )
    assert GemRemoveCommand(names=("rails",), version="7.1.0").shell() == (
        "gem uninstall --norc --no-user-install --version 7.1.0 -x -I rails"
    )
    assert GemRemoveCommand(names=("paint",), user_install=True).shell() == (
        "gem uninstall --norc --user-install -a -x -I paint"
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


def test_gem_commands_are_elevated_by_sudo():
    """Installing into the root-owned system store needs root, so the request's
    ``sudo=True`` prefixes the rendered shell (the run-as user comes from the
    inventory ``privilege``, never the operation)."""
    cmd = GemInstallCommand(packages=("rails",))
    assert (
        command_shell(cmd) == "gem install --norc --no-user-install --no-document rails"
    )
    assert command_shell(cmd, sudo=True) == (
        "sudo gem install --norc --no-user-install --no-document rails"
    )
    remove = GemRemoveCommand(names=("rails",))
    assert command_shell(remove, su=True) == f"su -c {shlex.quote(remove.shell())}"


# --- Operation: idempotence ---------------------------------------------------


async def test_gem_packages_installs_missing_packages():
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in gem.packages(ctx, packages=("rspec", "rails"))]
    assert ctx.changed
    assert ctx.reason == "2 package(s) to install"
    assert commands == [GemInstallCommand(packages=("rspec", "rails"))]


async def test_gem_packages_no_change_when_present():
    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.1.0"]}})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in gem.packages(ctx, packages=("rails",))]
    assert not ctx.changed
    assert ctx.reason == "all packages present"  # recorded even when unchanged
    assert commands == []


async def test_gem_packages_accepts_a_bare_string():
    """pyinfra accepts ``packages="rails"`` as shorthand for a one-item list."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in gem.packages(ctx, packages="rails")]
    assert commands == [GemInstallCommand(packages=("rails",))]


async def test_gem_packages_none_is_a_noop():
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in gem.packages(ctx)]
    assert not ctx.changed
    assert ctx.reason == "no packages requested"
    assert commands == []


async def test_gem_packages_installs_only_the_missing_pin():
    """pyinfra's ``add_packages`` shape: rails is installed at 7.0.0, so the
    ``rails=7.1.0`` pin is a delta and is fed to gem as ``rails:7.1.0``."""
    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.0.0"]}})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in gem.packages(ctx, packages=("rails=7.1.0", "rspec"))]
    assert ctx.reason == "2 package(s) to install"
    assert commands == [GemInstallCommand(packages=("rails:7.1.0", "rspec"))]


async def test_gem_packages_pin_present_only_on_exact_version():
    """A *literal* pinned ``<pkg>=<version>`` is present only when that exact
    version is installed (``ensure_packages``' rule, apt's/apk's/npm's)."""
    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.1.0"]}})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in gem.packages(ctx, packages=("rails=7.1.0",))]
    assert not ctx.changed
    assert ctx.reason == "all packages present"
    assert commands == []


async def test_gem_packages_present_when_any_installed_version_matches():
    """gem keeps several versions side by side, so a pin is satisfied when the
    requested version is *one of* the installed ones -- not only the newest."""
    host = SimulatedHost(
        name="h", gem_packages={"system": {"rails": ["7.0.0", "7.1.0"]}}
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in gem.packages(ctx, packages=("rails=7.0.0",))]
    assert not ctx.changed
    assert commands == []


# --- Operation: wildcard version pins (issue #81) --------------------------------


async def test_gem_packages_glob_pin_matches_an_installed_version():
    """Issue #81: ``rails=7.1.*`` is satisfied by an installed ``7.1.0`` -- the
    gate compares a wildcard pin with ``fnmatch``, so the request converges
    instead of reinstalling every run."""
    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.1.0"]}})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in gem.packages(ctx, packages=("rails=7.1.*",))]
    assert not ctx.changed
    assert ctx.reason == "all packages present"
    assert commands == []


async def test_gem_packages_glob_pin_installs_when_no_version_matches():
    """The same request on a gem at another line -- or absent -- is a change;
    the ``:7.1.*`` token needs no translation beyond gem's ``:`` join (gem
    resolves the quoted glob itself)."""
    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.0.0"]}})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in gem.packages(ctx, packages=("rails=7.1.*",))]
    assert ctx.changed
    assert ctx.reason == "1 package(s) to install"
    assert commands == [GemInstallCommand(packages=("rails:7.1.*",))]
    assert (
        commands[0].shell()
        == "gem install --norc --no-user-install --no-document 'rails:7.1.*'"
    )

    absent = SimulatedHost(name="h")
    ctx2 = OpContext(host=absent, facts=FactCache(absent, phase="prepare"))
    commands2 = [c async for c in gem.packages(ctx2, packages=("rails=7.1.*",))]
    assert commands2 == [GemInstallCommand(packages=("rails:7.1.*",))]


async def test_gem_packages_literal_pin_stays_exact():
    """Issue #81 leaves the exact-match path untouched: ``7.1`` carries no glob
    metacharacter, so it is a literal pin that does not match the installed
    ``7.1.0`` and installs."""
    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.1.0"]}})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in gem.packages(ctx, packages=("rails=7.1",))]
    assert ctx.changed
    assert commands == [GemInstallCommand(packages=("rails:7.1",))]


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


async def test_gem_packages_removal_matches_a_glob_pin():
    """The removal gate shares the pin comparison, so ``rails=7.1.*`` removes a
    gem holding a matching 7.1.x (as its own ``--version`` command) and leaves
    one at another line alone."""
    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.1.0"]}})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in gem.packages(ctx, packages=("rails=7.1.*",), present=False)
    ]
    assert ctx.changed
    assert ctx.reason == "1 package(s) to remove"
    assert commands == [GemRemoveCommand(names=("rails",), version="7.1.*")]

    other = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.0.0"]}})
    ctx2 = OpContext(host=other, facts=FactCache(other, phase="prepare"))
    commands2 = [
        c async for c in gem.packages(ctx2, packages=("rails=7.1.*",), present=False)
    ]
    assert not ctx2.changed
    assert ctx2.reason == "no packages to remove"
    assert commands2 == []


async def test_gem_packages_latest_skips_a_glob_pinned_name():
    """A wildcard pin still declares a version, so the gem is *pinned* and never
    joins the ``latest`` upgrade set -- even though the presence gate now matches
    its installed 7.1.x."""
    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.1.0"]}})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in gem.packages(ctx, packages=("rails=7.1.*",), latest=True)
    ]
    assert not ctx.changed
    assert ctx.reason == "all packages present"
    assert commands == []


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


# --- Operation: latest --------------------------------------------------------


async def test_gem_packages_latest_upgrades_installed_unpinned_packages():
    """``latest`` installs the newest exact remote version: missing gems are
    installed first, then outdated installed gems, with no ``gem update``."""
    host = SimulatedHost(
        name="h",
        gem_packages={"system": {"rails": ["7.0.0"]}},
        gem_remote_versions={"rails": ["7.1.0"], "rspec": ["3.13.0"]},
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in gem.packages(ctx, packages=("rails", "rspec"), latest=True)
    ]
    assert commands == [
        GemInstallCommand(packages=("rspec:3.13.0",)),
        GemInstallCommand(packages=("rails:7.1.0",)),
    ]
    assert ctx.reason == "1 package(s) to install; 1 package(s) to upgrade"


async def test_gem_packages_latest_skips_version_pins():
    """A pinned ``<pkg>=<version>`` is never an upgrade candidate."""
    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.1.0"]}})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in gem.packages(ctx, packages=("rails=7.1.0",), latest=True)
    ]
    assert not ctx.changed
    assert ctx.reason == "all packages present"
    assert commands == []


# --- Operation: removal -------------------------------------------------------


async def test_gem_packages_removes_an_installed_bare_name():
    """A bare name removes *all* versions (the ``-a`` flag)."""
    host = SimulatedHost(
        name="h", gem_packages={"system": {"rails": ["7.0.0", "7.1.0"]}}
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in gem.packages(ctx, packages=("rails",), present=False)]
    assert ctx.changed
    assert ctx.reason == "1 package(s) to remove"
    assert commands == [GemRemoveCommand(names=("rails",))]
    assert (
        commands[0].shell() == "gem uninstall --norc --no-user-install -a -x -I rails"
    )


async def test_gem_packages_removes_a_matched_pin_as_its_own_command():
    """A pinned removal is its own command with ``--version``, since
    ``gem uninstall`` has no ``name:version`` token."""
    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.1.0"]}})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in gem.packages(ctx, packages=("rails=7.1.0",), present=False)
    ]
    assert ctx.changed
    assert ctx.reason == "1 package(s) to remove"
    assert commands == [GemRemoveCommand(names=("rails",), version="7.1.0")]


async def test_gem_packages_removal_skips_a_mismatched_pin():
    """pyinfra's version-aware removal: ``rails=7.1.0`` is *not* removed while
    only 7.0.0 is installed, because the pin is what the request asked to be
    absent."""
    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.0.0"]}})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in gem.packages(ctx, packages=("rails=7.1.0",), present=False)
    ]
    assert not ctx.changed
    assert ctx.reason == "no packages to remove"
    assert commands == []


async def test_gem_packages_removal_of_an_absent_package_is_a_noop():
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in gem.packages(ctx, packages=("rails",), present=False)]
    assert not ctx.changed
    assert ctx.reason == "no packages to remove"
    assert commands == []


async def test_gem_packages_bare_removal_subsumes_a_pin_on_the_same_name():
    """A bare name removes all versions with ``-a``, so a pin on the same name
    rides that removal rather than becoming a second ``--version`` command."""
    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["7.1.0"]}})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in gem.packages(
            ctx, packages=("rails", "rails=7.1.0"), present=False
        )
    ]
    assert commands == [GemRemoveCommand(names=("rails",))]
    assert ctx.reason == "1 package(s) to remove"


async def test_gem_packages_removal_batches_bare_names():
    """Several bare names share one ``-a`` removal command, in request order."""
    host = SimulatedHost(
        name="h", gem_packages={"system": {"rails": ["7.1.0"], "rspec": ["3.12.0"]}}
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in gem.packages(ctx, packages=("rails", "rspec"), present=False)
    ]
    assert commands == [GemRemoveCommand(names=("rails", "rspec"))]
    assert ctx.reason == "2 package(s) to remove"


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


async def test_gem_packages_removal_skips_gems_outside_the_home_store():
    """The alma10 shape: ``gem list`` sees the RPM-provided bundler through
    the GEM_PATH, but the home store the uninstaller writes holds only rake.
    Bundler is skipped with a reason -- the teardown completes instead of
    dying on ``Gem::InstallError``."""
    host = SimulatedHost(
        name="h",
        gem_home_dir="/usr/local/share/gems",
        gem_packages={
            "system": {"bundler": ["2.5.22"], "rake": ["13.2.1"]},
            "gem_home=/usr/local/share/gems": {"rake": ["13.2.1"]},
        },
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in gem.packages(
            ctx, packages=("bundler", "rake"), present=False
        )
    ]
    assert ctx.changed
    assert commands == [GemRemoveCommand(names=("rake",))]
    assert ctx.reason == (
        "1 package(s) to remove; not removable by gem (default or outside "
        "the writable store): bundler"
    )


async def test_gem_packages_removal_without_a_home_keeps_the_plain_view():
    """An unseeded ``gem_home_dir`` answers ``None``, so the gate reads the
    scope listing alone -- every pre-gate removal test keeps this path, and
    the fact never touches the transport."""
    host = SimulatedHost(name="h", gem_packages={"system": {"bundler": ["2.5.22"]}})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in gem.packages(ctx, packages=("bundler",), present=False)]
    assert ctx.changed
    assert commands == [GemRemoveCommand(names=("bundler",))]
    assert ctx.reason == "1 package(s) to remove"


async def test_gem_packages_pinned_scopes_are_not_home_gated():
    """``user_install`` and an explicit ``gem_home``/``gem_path`` request
    already name the tree the commands mutate -- that's the listing the gate
    queues from, so the *system* home must not veto removals there."""
    host = SimulatedHost(
        name="h",
        gem_home_dir="/usr/local/share/gems",
        gem_packages={
            "user-install": {"bundler": ["2.5.22"]},
            "gem_home=/opt/gems": {"paint": ["2.3.0"]},
        },
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in gem.packages(
            ctx, packages=("bundler",), present=False, user_install=True
        )
    ]
    assert commands == [GemRemoveCommand(names=("bundler",), user_install=True)]
    commands = [
        c
        async for c in gem.packages(
            ctx, packages=("paint",), present=False, gem_home="/opt/gems"
        )
    ]
    assert commands == [GemRemoveCommand(names=("paint",), gem_home="/opt/gems")]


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


# --- Operation: scope ---------------------------------------------------------


async def test_gem_packages_user_install_and_overrides_are_exclusive():
    """``user_install`` and an explicit ``gem_home``/``gem_path`` are two ways
    of choosing the store, so the combination is refused up front -- both are
    static request data, so raising here cannot make the two phases disagree."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    with pytest.raises(ValueError, match="one scope choice, not both"):
        _ = [
            c
            async for c in gem.packages(
                ctx, packages=("rails",), user_install=True, gem_home="/opt/gems"
            )
        ]
    with pytest.raises(ValueError, match="one scope choice, not both"):
        _ = [
            c
            async for c in gem.packages(
                ctx, packages=("rails",), user_install=True, gem_path="/opt/gems"
            )
        ]


async def test_gem_packages_user_scope_reads_and_writes_one_tree():
    """``user_install`` keys the fact read *and* every command with the user
    scope, so the user tree -- not the system one -- converges."""
    host = SimulatedHost(name="h", gem_packages={"user-install": {"paint": ["2.3.0"]}})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in gem.packages(ctx, packages=("paint", "rspec"), user_install=True)
    ]
    assert ctx.changed
    assert commands == [GemInstallCommand(packages=("rspec",), user_install=True)]
    assert (
        commands[0].shell() == "gem install --norc --user-install --no-document rspec"
    )


async def test_gem_packages_gem_home_keys_the_relocated_store():
    """The relocated ``GEM_HOME`` the request names is the tree the fact reads,
    so a gem installed in the system store is not mistaken for one under
    ``/opt/gems``."""
    host = SimulatedHost(
        name="h",
        gem_packages={"system": {"rails": ["7.1.0"]}, "gem_home=/opt/gems": {}},
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in gem.packages(ctx, packages=("rails",), gem_home="/opt/gems")
    ]
    assert ctx.reason == "1 package(s) to install"
    assert commands[0].shell() == (
        "GEM_HOME=/opt/gems gem install --norc --no-user-install --no-document rails"
    )


# --- Remote versions and user directory facts ---------------------------------


def test_gem_remote_versions_command_is_exact_and_checked_shape():
    assert GemRemoteVersions.command("rails") == (
        "gem list --remote --all --exact rails --norc"
    )
    assert GemRemoteVersions.command(
        "rails",
        repository="https://gems.example.com",
        pre_release=True,
        norc=False,
        gem_home="/opt/gems",
        gem_bin="/opt/bin/gem",
    ) == (
        "GEM_HOME=/opt/gems /opt/bin/gem list --remote --all --exact rails "
        "--source https://gems.example.com --prerelease"
    )


def test_gem_remote_versions_preserves_newest_first_and_deduplicates():
    output = [
        "rails (8.0.0, 7.1.0 x86_64-linux, 7.1.0, 6.1.0)",
        "rails-extra (99.0.0)",
        "*** REMOTE GEMS ***",
    ]
    assert GemRemoteVersions.parse(output, "rails") == [
        _entry("rails", "8.0.0"),
        _entry("rails", "7.1.0"),
        _entry("rails", "6.1.0"),
    ]
    assert GemRemoteVersions.parse([], "rails") == []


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


def test_gem_user_install_dir_command_and_parse():
    assert GemUserInstallDir.command() == (
        'GEM_USER_DIR="$(gem env user_gemhome 2>/dev/null)"; '
        '[ -z "$GEM_USER_DIR" ] && '
        'GEM_USER_DIR="$(gem env | sed -n '
        "'s/^[^:]*USER INSTALLATION DIRECTORY:[[:space:]]*//p')\"; "
        "printf '%s\\n' \"$GEM_USER_DIR\""
    )
    assert (
        GemUserInstallDir.parse(["", " /home/gem gems/ruby "]) == "/home/gem gems/ruby"
    )
    assert GemUserInstallDir.parse([]) is None


async def test_gem_user_install_dir_seam_is_non_none():
    host = SimulatedHost(name="h")
    assert await GemUserInstallDir.process(host) == host.gem_user_install_dir


# --- Fact: GemHome -------------------------------------------------------------

# The ``sed`` program the store chain runs, spelled out here so a change to it
# has to be a deliberate one: it keeps gem's ``--install-dir`` default option,
# written with either separator, and stops at a blank or the configuration
# line's closing double quote.
_HOME_DIR_SED = (
    r's/.*--install-dir=\([^[:space:]"]*\).*/\1/p; '
    r's/.*--install-dir \([^[:space:]"]*\).*/\1/p'
)


class _RecordingShellHost(Host):
    """Records every shell the transport actually ran -- the escalation prefix
    and all -- and answers each with one canned directory line."""

    def __init__(self, stdout: str):
        super().__init__(name="recording")
        self._stdout = stdout
        self.shells: list[str] = []

    async def _run_shell(self, shell: str) -> SimpleNamespace:
        self.shells.append(shell)
        return SimpleNamespace(exit_status=0, stdout=self._stdout, stderr="")


def test_gem_home_command_and_parse():
    """gem's own default options are read first and the ``gem env home`` verb
    is the fallback (issue #132); the parse takes the first nonempty line,
    stripped, and answers ``None`` on nothing -- an absent store is the gate's
    "stay on the plain view" answer."""
    assert GemHome.command() == (
        'GEM_HOME_DIR="$(gem env | sed -n '
        f"'{_HOME_DIR_SED}')\"; "
        '[ -z "$GEM_HOME_DIR" ] && '
        'GEM_HOME_DIR="$(gem env home)"; '
        "printf '%s\\n' \"$GEM_HOME_DIR\""
    )
    hostile = "/opt/bin/gem; x"
    rendered = GemHome.command(gem_bin=hostile)
    assert rendered.startswith(f'GEM_HOME_DIR="$({shlex.quote(hostile)} env | sed -n ')
    assert f"{shlex.quote(hostile)} env home" in rendered
    assert GemHome.parse(["", " /usr/local/share/gems "]) == "/usr/local/share/gems"
    assert GemHome.parse([]) is None
    assert GemHome.parse(["\n"]) is None


async def test_gem_home_reads_the_real_path():
    host = CannedShellHost("/usr/local/share/gems\n")
    assert await GemHome.process(host) == "/usr/local/share/gems"
    assert host.last_shell == GemHome.command()


def test_gem_home_command_is_valid_shell():
    """The chain is assignments, a test, a substitution and a printf, so a
    stray quote would break every real read while the offline suite stayed
    green -- the rendered shell is therefore parsed before it is trusted."""
    subprocess.run(["sh", "-n"], input=GemHome.command(), text=True, check=True)


async def test_gem_home_elevated_read_asks_the_mutating_identity():
    """The configuration default is baked per identity: on the same CentOS
    Stream 9 machine root's ``gem env`` carries the ``--install-dir`` the
    ``sudo gem uninstall`` honours and the login user's does not, so a flagged
    read rides ``run_shell_privileged`` (issue #86's channel) -- and the
    compound self-wraps in ``sh -c`` so sudo elevates the substitutions rather
    than only their first word (issue #69's rule)."""
    host = _RecordingShellHost("/usr/local/share/gems\n")
    assert await GemHome.process(host, sudo=True) == "/usr/local/share/gems"
    (shell,) = host.shells
    assert shlex.split(shell)[:3] == ["sudo", "sh", "-c"]
    assert shlex.split(shell)[3] == GemHome.command()


async def test_gem_home_unprivileged_read_stays_on_the_login_shell():
    """Without a flag nothing is escalated -- the read is an ordinary
    ``run_shell``, exactly as the pre-#132 fact ran it."""
    host = _RecordingShellHost("/usr/share/gems\n")
    assert await GemHome.process(host) == "/usr/share/gems"
    assert host.shells == [GemHome.command()]


async def test_gem_home_seam_default_is_the_absent_answer():
    """The empty ``gem_home_dir`` default is ``None``, so an unseeded
    simulated host keeps the removal gate off the extra store read -- and off
    the transport (issue #120)."""
    host = SimulatedHost(name="h")
    assert await GemHome.process(host) is None
    seeded = SimulatedHost(name="h", gem_home_dir="/opt/gems")
    assert await GemHome.process(seeded) == "/opt/gems"


# --- Latest remote-version matrix ---------------------------------------------


async def test_gem_latest_already_newest_with_older_version_is_noop():
    host = SimulatedHost(
        name="h",
        gem_packages={"system": {"rails": ["7.0.0", "8.0.0"]}},
        gem_remote_versions={"rails": ["8.0.0", "7.1.0"]},
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in gem.packages(ctx, packages=("rails",), latest=True)]
    assert not ctx.changed
    assert commands == []
    assert ctx.reason == "all packages present"


async def test_gem_latest_empty_remote_answer_raises():
    from reemote.core import OperationError

    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["8.0.0"]}})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    with pytest.raises(OperationError, match="no remote version.*rails"):
        _ = [c async for c in gem.packages(ctx, packages=("rails",), latest=True)]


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


# --- New installation controls -------------------------------------------------


def test_gem_install_command_renders_all_controls_and_quotes_values():
    cmd = GemInstallCommand(
        packages=("nokogiri",),
        repository="https://gems.example.com/a b",
        build_flags="--use-system-libraries",
        include_dependencies=False,
        force=True,
        norc=False,
        pre_release=True,
        include_doc=True,
        env_shebang=True,
    )
    assert cmd.shell() == (
        "gem install --source 'https://gems.example.com/a b' --no-user-install "
        "--ignore-dependencies --pre --document --env-shebang --force "
        "nokogiri -- --use-system-libraries"
    )


def test_gem_install_local_source_uses_artifact_not_package_tokens():
    cmd = GemInstallCommand(packages=("ignored",), gem_source="/tmp/a gem;evil.gem")
    assert cmd.shell().endswith(f"{shlex.quote('/tmp/a gem;evil.gem')}")
    assert "ignored" not in cmd.shell()


def test_gem_remove_command_renders_force_norc_and_install_dir():
    cmd = GemRemoveCommand(
        names=("rails",), force=True, norc=False, install_dir="/opt/user gems"
    )
    assert cmd.shell() == (
        "gem uninstall --no-user-install --install-dir '/opt/user gems' "
        "--force -a -x -I rails"
    )


async def test_gem_packages_local_source_is_deliberately_stateless():
    host = SimulatedHost(name="h")
    for _ in range(2):
        ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
        commands = [
            c
            async for c in gem.packages(
                ctx, packages=("rails",), gem_source="/tmp/rails.gem"
            )
        ]
        assert ctx.changed
        assert commands == [
            GemInstallCommand(packages=("rails",), gem_source="/tmp/rails.gem")
        ]


async def test_gem_packages_local_source_is_ignored_for_absent():
    host = SimulatedHost(name="h", gem_packages={"system": {"rails": ["8.0.0"]}})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in gem.packages(
            ctx, packages=("rails",), gem_source="/tmp/rails.gem", present=False
        )
    ]
    assert commands == [GemRemoveCommand(names=("rails",))]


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


@pytest.mark.parametrize(
    "kwargs",
    [
        {"repository": "https://gems.example.com"},
        {"packages": None},
        {"latest": True},
        {"packages": ("rails=8.0.0",)},
        {"packages": ("rails", "rspec")},
    ],
)
async def test_gem_packages_rejects_invalid_local_source_combinations(kwargs):
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    options = {"packages": ("rails",), "gem_source": "/tmp/rails.gem", **kwargs}
    with pytest.raises(ValueError):
        _ = [c async for c in gem.packages(ctx, **options)]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"user_install": False},
        {"gem_home": "/opt/gems"},
        {"gem_path": "/opt/gems"},
    ],
)
async def test_gem_packages_rejects_invalid_platform_override(kwargs):
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    options = {
        "packages": ("rails",),
        "user_install": True,
        "override_platform_install_dir": True,
        **kwargs,
    }
    with pytest.raises(ValueError):
        _ = [c async for c in gem.packages(ctx, **options)]


async def test_gem_packages_platform_override_install_and_remove():
    host = SimulatedHost(name="h", gem_user_install_dir="/custom/gems")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in gem.packages(
            ctx,
            packages=("rails",),
            user_install=True,
            override_platform_install_dir=True,
        )
    ]
    assert commands[0].install_dir == "/custom/gems"
    assert commands[0].bindir == "/custom/gems/bin"
    assert "no-user-install --install-dir /custom/gems" in commands[0].shell()
    await send_command(host, commands[0])
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in gem.packages(
            ctx,
            packages=("rails",),
            user_install=True,
            override_platform_install_dir=True,
            present=False,
        )
    ]
    assert commands[0].install_dir == "/custom/gems"


async def test_gem_latest_forwards_repository_and_prerelease_to_remote_fact():
    class RecordingHost(SimulatedHost):
        async def run_shell(self, shell, **kwargs):
            self.last_shell = shell
            return "rails (8.0.0.pre, 7.1.0)"

    host = RecordingHost(name="h", gem_remote_versions=None)
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in gem.packages(
            ctx,
            packages=("rails",),
            latest=True,
            repository="https://gems.example.com",
            pre_release=True,
        )
    ]
    assert "gem list --remote" in host.last_shell
    assert "--source https://gems.example.com --prerelease" in host.last_shell
    assert commands[0].packages == ("rails:8.0.0.pre",)
    assert "gem list --remote" in host.last_shell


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
