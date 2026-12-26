# SPDX-License-Identifier: EPL-2.0

"""Tests for ``files.download``: the *host* fetches a URL with curl/wget.

``files.download`` is the host-side half of the URL-download pair and the
deliberate opposite of ``files.download_url``: the target runs ``curl``/``wget``
itself, so the artifact crosses the network once, straight into the host,
instead of being fetched control-side and pushed back over scp. It exists for
the fleet shape ``files.download_url`` cannot serve -- a target with internet
egress and a control machine without.

The operation follows pyinfra's decision ladder off facts instead of re-running
the tool: ``File(dest)`` says absent, ``cache_time`` compares the host's clock
(``Date``) against the file's mtime, each pinned ``*sum`` compares the digest the
destination already holds, and ``force`` short-circuits all of it. It reads
``Which`` to pick the tool (curl, then wget, then the ``( curl ) || ( wget )``
fallback) and yields, in order, a ``HostDownloadCommand`` (the fetch, into a
dest-derived ``/tmp`` spool), one ``DownloadChecksumCommand`` per pinned digest
(verified on the *spool*), the ``MoveCommand`` that renames the spool into
place, and the requested ``chown``/``chmod``.

The simulation's egress seam is ``url_bodies`` -- the bytes the target's own
download would receive -- so an unseeded URL fails at apply exactly as a ``404``
does. Covers the descriptor rendering (including the ``sh -c`` wrapping that
keeps an elevated request whole), the option parsers, the idempotence ladder,
the checksum and metadata paths, the SimulatedHost mutations, and the
``run``/plan/log behaviour end to end.
"""

import hashlib
import shlex
import shutil
import subprocess
from collections.abc import Generator
from datetime import UTC, datetime, timedelta, timezone

import pytest

from reemote.core import FactCache, OpContext, OperationRequest, op
from reemote.drivers import command_shell, format_log, format_plan, run, send_command
from reemote.hosts import CommandError, Host
from reemote.modules import files
from reemote.modules.files.files import (
    ChmodCommand,
    ChownCommand,
    DownloadChecksumCommand,
    HostDownloadCommand,
    MoveCommand,
    _download_checksum_pins,
    _download_pairs,
    _download_spool_path,
    _download_tool_args,
)
from tests.simulated_host import SimulatedHost

INVENTORY = [
    {
        "host": "web1",
        "family": "Ubuntu",
        "connection": {"key_path": "~/.ssh/id_ed25519"},
    },
]

URL = "https://download.example.com/linux/centos/docker-ce.repo"
DEST = "/etc/yum.repos.d/docker-ce.repo"
CONTENT = "[docker-ce-stable]\nname=Docker CE Stable\nenabled=1\n"
DATA = CONTENT.encode()
SHA1 = hashlib.sha1(DATA).hexdigest()
SHA256 = hashlib.sha256(DATA).hexdigest()
SPOOL = _download_spool_path(DEST)
STATS = {"user": "root", "group": "root", "mode": 644, "size": len(DATA)}


def context(host: SimulatedHost | None = None) -> tuple[SimulatedHost, OpContext]:
    """A host and a prepare-phase context, the shape every unit test drives."""
    host = host or SimulatedHost(name="h")
    return host, OpContext(host=host, facts=FactCache(host, phase="prepare"))


def downloaded(host: SimulatedHost | None = None, **kwargs) -> SimulatedHost:
    """A host already holding DATA at DEST, so only a pin/cache_time re-fetches.

    Both stores are seeded: ``file_stats`` is what ``File(dest)`` reads (so the
    path is present with an owner and a mode) and ``remote_files`` is what the
    digest facts hash.
    """
    host = host or SimulatedHost(name="h")
    host.remote_files[DEST] = DATA
    host.file_stats[DEST] = dict(STATS)
    return host


# --- Descriptor rendering -----------------------------------------------------


def test_download_command_renders_curl_wrapped_for_elevation():
    """The fetch is a compound, so it rides ``sh -c``: a bare ``sudo curl ... ||
    ( rm -f ... )`` would elevate only the fetch and leave the cleanup branch
    unparseable."""
    cmd = HostDownloadCommand(src=URL, dest=SPOOL, tool="curl")
    assert cmd.shell() == (
        f"sh -c 'curl -sSLf {URL} -o {SPOOL} || ( rm -f {SPOOL} ; exit 1 )'"
    )
    assert command_shell(cmd, sudo=True) == f"sudo {cmd.shell()}"


def test_download_command_renders_wget_with_its_own_flags():
    cmd = HostDownloadCommand(
        src=URL, dest=SPOOL, tool="wget", wget_args=("-e use_proxy=yes",)
    )
    assert cmd.shell() == (
        f"sh -c 'wget -q -e use_proxy=yes {URL} -O {SPOOL} "
        f"|| ( rm -f {SPOOL} ; exit 1 )'"
    )


def test_download_command_renders_the_either_tool_fallback():
    """``auto`` is pyinfra's "neither tool is known to be installed" rendering:
    curl, and wget when that fails."""
    cmd = HostDownloadCommand(src=URL, dest=SPOOL, tool="auto")
    curl = f"curl -sSLf {URL} -o {SPOOL} || ( rm -f {SPOOL} ; exit 1 )"
    wget = f"wget -q {URL} -O {SPOOL} || ( rm -f {SPOOL} ; exit 1 )"
    assert cmd.shell() == f"sh -c '( {curl} ) || ( {wget} )'"


def test_download_command_rejects_an_unknown_tool():
    cmd = HostDownloadCommand(src=URL, dest=SPOOL, tool="ftp")
    with pytest.raises(ValueError, match="unknown download tool"):
        cmd.shell()


def test_checksum_command_tries_every_tool_spelling_then_fails_loudly():
    """GNU coreutils, then the BSD ``shasum``, then the bare BSD digest -- the
    same vocabulary the hash facts read with -- and a signed-out failure."""
    cmd = DownloadChecksumCommand(path=SPOOL, algorithm="sha256", digest=SHA256)
    chain = (
        f"sha256sum {SPOOL} 2> /dev/null || shasum -a 256 {SPOOL} 2> /dev/null "
        f"|| sha256 {SPOOL} 2> /dev/null"
    )
    assert cmd.shell() == (
        f"sh -c '(( {chain} ) | grep {SHA256} ) "
        f'|| ( rm -f {SPOOL} ; echo "SHA256 did not match!" ; exit 1 )\''
    )
    assert command_shell(cmd, sudo=True) == f"sudo {cmd.shell()}"


def test_checksum_command_verifies_sha384_with_the_facts_own_spellings():
    """``Sha384File`` reads with ``sha384sum``/``shasum -a 384``/``sha384``, so
    the verification offers the bare BSD spelling too -- pyinfra's chain stops
    at ``shasum -a 384``, which left a host whose only SHA-384 tool is ``sha384``
    able to skip a download but unable to verify one it made."""
    digest = "a" * 96
    cmd = DownloadChecksumCommand(path=SPOOL, algorithm="sha384", digest=digest)
    chain = (
        f"sha384sum {SPOOL} 2> /dev/null || shasum -a 384 {SPOOL} 2> /dev/null "
        f"|| sha384 {SPOOL} 2> /dev/null"
    )
    assert cmd.shell() == (
        f"sh -c '(( {chain} ) | grep {digest} ) "
        f'|| ( rm -f {SPOOL} ; echo "SHA384 did not match!" ; exit 1 )\''
    )


def test_checksum_command_rejects_an_unsupported_algorithm():
    cmd = DownloadChecksumCommand(path=SPOOL, algorithm="crc32", digest="0" * 8)
    with pytest.raises(ValueError, match="unsupported checksum algorithm"):
        cmd.shell()


@pytest.mark.parametrize(
    "command",
    [
        HostDownloadCommand(src=URL, dest=SPOOL, tool="curl"),
        HostDownloadCommand(src=URL, dest=SPOOL, tool="wget"),
        HostDownloadCommand(src=URL, dest=SPOOL, tool="auto"),
        DownloadChecksumCommand(path=SPOOL, algorithm="sha1", digest=SHA1),
        DownloadChecksumCommand(path=SPOOL, algorithm="sha256", digest=SHA256),
        DownloadChecksumCommand(path=SPOOL, algorithm="sha384", digest="a" * 96),
        DownloadChecksumCommand(path=SPOOL, algorithm="md5", digest="b" * 32),
    ],
    ids=["curl", "wget", "auto", "sha1", "sha256", "sha384", "md5"],
)
def test_rendered_shell_parses_as_posix_sh(command):
    """``sudo``/``su`` run their argument with no shell, so each descriptor
    carries its own ``sh -c``; the payload inside must be valid POSIX shell.
    ``sh -n`` proves the grammar without executing anything -- a syntax error
    would otherwise only surface at apply time, on a host."""
    sh = shutil.which("sh")
    if sh is None:  # pragma: no cover - a POSIX test host always has sh
        pytest.skip("no sh on the test host")
    argv = shlex.split(command.shell())
    assert argv[:2] == ["sh", "-c"]
    result = subprocess.run(
        [sh, "-n", "-c", argv[2]], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


# --- The option parsers (pure) -------------------------------------------------


def test_tool_args_follow_pyinfra_order():
    """Caller extras, then proxy, insecure, limit_rate and one header each --
    pyinfra's order, so a reemote command line stays recognizable."""
    curl_args, wget_args = _download_tool_args(
        headers=(("X-Token", "abc"),),
        extra_curl_args=(("--retry", "3"),),
        extra_wget_args=(("--tries", "3"),),
        insecure=True,
        proxy="http://proxy:3128",
        limit_rate="1M",
    )
    assert curl_args == (
        "--retry 3",
        "--proxy http://proxy:3128",
        "--insecure",
        "--limit-rate",
        "1M",
        "--header 'X-Token: abc'",
    )
    # wget spells the proxy as an environment override for this one run.
    assert wget_args == (
        "--tries 3",
        "-e use_proxy=yes",
        "-e http_proxy=http://proxy:3128",
        "--no-check-certificate",
        "--limit-rate",
        "1M",
        "--header 'X-Token: abc'",
    )


def test_tool_args_are_empty_without_options():
    assert _download_tool_args((), (), (), False, None, None) == ((), ())


def test_pairs_accept_two_string_pairs():
    pairs = (("X-Token", "abc"), ("Accept", "text/plain"))
    assert _download_pairs(pairs, "headers") == pairs


def test_pairs_reject_a_bare_string():
    """A request argument must be hashable, so a dict-shaped option is spelled
    as pairs; a bare string is a shape mistake, not an empty option."""
    with pytest.raises(TypeError, match="tuple of \\(key, value\\) pairs"):
        _download_pairs(("X-Token: abc",), "headers")


@pytest.mark.parametrize(
    "pairs", [(("only-key",),), (("a", "b", "c"),), (("", "abc"),), ((1, "a"),)]
)
def test_pairs_reject_malformed_entries(pairs):
    with pytest.raises(ValueError, match="entry"):
        _download_pairs(pairs, "headers")


def test_checksum_pins_lowercase_and_keep_pyinfra_order():
    md5 = "d41d8cd98f00b204e9800998ecf8427e"
    pins = _download_checksum_pins(None, SHA256.upper(), None, md5)
    assert pins == (("sha256", SHA256), ("md5", md5))


def test_checksum_pins_reject_a_short_digest():
    with pytest.raises(ValueError, match="64 hex digits"):
        _download_checksum_pins(None, "abc123", None, None)


def test_checksum_pins_reject_a_non_hex_digest():
    with pytest.raises(ValueError, match="40 hex digits"):
        _download_checksum_pins("z" * 40, None, None, None)


def test_spool_path_is_dest_derived_and_collision_free():
    assert _download_spool_path(DEST) == SPOOL
    assert SPOOL.startswith("/tmp/reemote-download-")
    assert _download_spool_path(DEST) != _download_spool_path(DEST + ".bak")
    # ``temp_dir`` replaces /tmp, with or without a trailing slash.
    assert _download_spool_path(DEST, "/var/tmp").startswith("/var/tmp/reemote-")
    assert _download_spool_path(DEST, "/var/tmp/") == _download_spool_path(
        DEST, "/var/tmp"
    )


# --- The http(s) scheme guard -------------------------------------------------


@pytest.mark.parametrize("url", ["ftp://example.com/f", "file:///etc/passwd", "/local"])
async def test_download_rejects_a_non_http_url(url):
    """The target runs the tool, so a ``file:``/``ftp:`` scheme or a bare path
    can only be a mistake -- rejected before any fact read."""
    _host, ctx = context()
    with pytest.raises(ValueError, match=r"http\(s\) URL"):
        [cmd async for cmd in files.download(ctx, url, DEST)]


async def test_download_rejects_pre_rename_control_side_kwargs():
    """Legacy ``url``/``checksum``/``validate`` keywords must fail loudly rather
    than vanish into ``**kwargs`` with the integrity pin silently dropped."""
    _host, ctx = context()
    with pytest.raises(TypeError) as exc_info:
        [
            cmd
            async for cmd in files.download(
                ctx, URL, DEST, url=URL, checksum="sha256:abc", validate="true"
            )
        ]
    assert str(exc_info.value) == (
        "files.download does not accept checksum, url, validate; "
        "the control-side fetch is files.download_url"
    )


# --- The download branch -------------------------------------------------------


async def test_download_fetches_an_absent_file_on_the_host():
    host, ctx = context(
        SimulatedHost(name="h", command_paths={"curl": "/usr/bin/curl"})
    )
    commands = [cmd async for cmd in files.download(ctx, URL, DEST)]

    assert ctx.changed
    assert ctx.reason == f"{DEST} is absent, will download"
    download_cmd, move_cmd = commands
    assert isinstance(download_cmd, HostDownloadCommand)
    assert download_cmd.src == URL
    assert download_cmd.dest == SPOOL
    assert download_cmd.tool == "curl"
    assert isinstance(move_cmd, MoveCommand)
    assert (move_cmd.src, move_cmd.dest) == (SPOOL, DEST)
    assert host.remote_files == {}


async def test_download_prefers_wget_when_curl_is_missing():
    _host, ctx = context(SimulatedHost(name="h", command_paths={"wget": "/bin/wget"}))
    commands = [cmd async for cmd in files.download(ctx, URL, DEST)]
    assert commands[0].tool == "wget"


async def test_download_falls_back_to_either_tool_when_which_knows_neither():
    """``Which`` answers None for both -- a host the simulation has no tool
    paths for -- so the command carries pyinfra's either-tool fallback."""
    _host, ctx = context()
    commands = [cmd async for cmd in files.download(ctx, URL, DEST)]
    assert commands[0].tool == "auto"


async def test_download_threads_the_tool_options_into_the_descriptor():
    _host, ctx = context(
        SimulatedHost(name="h", command_paths={"curl": "/usr/bin/curl"})
    )
    commands = [
        cmd
        async for cmd in files.download(
            ctx,
            URL,
            DEST,
            headers=(("X-Token", "abc"),),
            insecure=True,
            proxy="http://proxy:3128",
            limit_rate="1M",
            extra_curl_args=(("--retry", "3"),),
        )
    ]
    download_cmd = commands[0]
    assert "--retry 3" in download_cmd.curl_args
    assert "--proxy http://proxy:3128" in download_cmd.curl_args
    assert "--insecure" in download_cmd.curl_args
    assert download_cmd.curl_args[3:5] == ("--limit-rate", "1M")
    assert download_cmd.curl_args[5] == "--header 'X-Token: abc'"


async def test_download_spools_under_temp_dir_when_asked():
    _host, ctx = context(
        SimulatedHost(name="h", command_paths={"curl": "/usr/bin/curl"})
    )
    commands = [
        cmd async for cmd in files.download(ctx, URL, DEST, temp_dir="/var/tmp")
    ]
    assert commands[0].dest.startswith("/var/tmp/reemote-download-")


async def test_download_rejects_a_dest_that_is_not_a_regular_file():
    host = SimulatedHost(name="h")
    host.file_stats[DEST] = False
    _host, ctx = context(host)
    with pytest.raises(ValueError, match="not a regular file"):
        [cmd async for cmd in files.download(ctx, URL, DEST)]


# --- Digest pins ---------------------------------------------------------------


async def test_download_verifies_each_pin_on_the_spool_before_the_move():
    """The digest check addresses the *spool*, so a mismatch aborts before the
    destination is touched (pyinfra checks the installed file after the move)."""
    _host, ctx = context(
        SimulatedHost(name="h", command_paths={"curl": "/usr/bin/curl"})
    )
    commands = [
        cmd
        async for cmd in files.download(
            ctx, URL, DEST, sha256sum=SHA256, md5sum="0" * 32
        )
    ]
    assert [type(cmd) for cmd in commands] == [
        HostDownloadCommand,
        DownloadChecksumCommand,
        DownloadChecksumCommand,
        MoveCommand,
    ]
    assert [(cmd.algorithm, cmd.digest) for cmd in commands[1:3]] == [
        ("sha256", SHA256),
        ("md5", "0" * 32),
    ]
    assert all(cmd.path == SPOOL for cmd in commands[1:3])


async def test_download_is_a_no_op_when_every_pin_matches():
    _host, ctx = context(
        downloaded(SimulatedHost(name="h", command_paths={"curl": "/usr/bin/curl"}))
    )
    commands = [cmd async for cmd in files.download(ctx, URL, DEST, sha256sum=SHA256)]

    assert not ctx.changed
    assert ctx.reason == f"file {DEST} has already been downloaded"
    assert commands == []


async def test_download_refetches_when_a_pin_differs():
    host = SimulatedHost(name="h", command_paths={"curl": "/usr/bin/curl"})
    host.remote_files[DEST] = b"stale\n"
    host.file_stats[DEST] = {"user": "root", "group": "root", "mode": 644, "size": 6}
    _host, ctx = context(host)
    commands = [cmd async for cmd in files.download(ctx, URL, DEST, sha256sum=SHA256)]

    assert ctx.changed
    assert ctx.reason == f"sha256 of {DEST} differs, will download"
    assert len(commands) == 3  # download, verify, move


async def test_download_refetches_when_the_digest_cannot_be_read():
    """A destination with metadata but no readable content (no checksum tool)
    reads as a mismatch: the pin cannot be disproved, so fetch and verify."""
    host = SimulatedHost(name="h", command_paths={"curl": "/usr/bin/curl"})
    host.file_stats[DEST] = dict(STATS)
    _host, ctx = context(host)
    commands = [cmd async for cmd in files.download(ctx, URL, DEST, sha1sum=SHA1)]
    assert commands[0].dest == SPOOL
    assert commands[1].algorithm == "sha1"


# --- cache_time ----------------------------------------------------------------


async def test_download_refetches_a_file_older_than_cache_time():
    host = downloaded(SimulatedHost(name="h", command_paths={"curl": "/usr/bin/curl"}))
    host.date = datetime(2026, 1, 1, tzinfo=UTC)
    host.file_stats[DEST]["mtime"] = datetime(2025, 12, 1)
    _host, ctx = context(host)
    commands = [cmd async for cmd in files.download(ctx, URL, DEST, cache_time=86400)]

    assert ctx.changed
    assert ctx.reason == f"{DEST} is older than 86400s, will download"
    assert isinstance(commands[0], HostDownloadCommand)


async def test_download_keeps_a_file_within_cache_time():
    host = downloaded(SimulatedHost(name="h", command_paths={"curl": "/usr/bin/curl"}))
    host.date = datetime(2026, 1, 1, tzinfo=UTC)
    host.file_stats[DEST]["mtime"] = datetime(2025, 12, 31, 23, 0)
    _host, ctx = context(host)
    commands = [cmd async for cmd in files.download(ctx, URL, DEST, cache_time=86400)]

    assert not ctx.changed
    assert ctx.reason == f"file {DEST} has already been downloaded"
    assert commands == []


async def test_download_compares_a_utc_plus_clock_in_utc():
    """``Date`` is aware and carries the host's own offset while ``File`` mtimes
    are naive UTC, so the clock is converted before the comparison. On a UTC+2
    host at 12:00 local (10:00 UTC) a 15-minute-old file is fresh; stripping the
    tzinfo instead put the threshold at 11:00 and re-downloaded it every run."""
    host = downloaded(SimulatedHost(name="h", command_paths={"curl": "/usr/bin/curl"}))
    host.date = datetime(2026, 1, 1, 12, 0, tzinfo=timezone(timedelta(hours=2)))
    host.file_stats[DEST]["mtime"] = datetime(2026, 1, 1, 9, 45)
    _host, ctx = context(host)
    commands = [cmd async for cmd in files.download(ctx, URL, DEST, cache_time=3600)]

    assert not ctx.changed
    assert ctx.reason == f"file {DEST} has already been downloaded"
    assert commands == []


async def test_download_refreshes_a_utc_minus_clock_in_utc():
    """The other direction: on a UTC-5 host at 07:00 local (12:00 UTC) a
    two-hour-old file is stale. Stripping the tzinfo instead compared it against
    06:00 and left it in place forever."""
    host = downloaded(SimulatedHost(name="h", command_paths={"curl": "/usr/bin/curl"}))
    host.date = datetime(2026, 1, 1, 7, 0, tzinfo=timezone(timedelta(hours=-5)))
    host.file_stats[DEST]["mtime"] = datetime(2026, 1, 1, 10, 0)
    _host, ctx = context(host)
    commands = [cmd async for cmd in files.download(ctx, URL, DEST, cache_time=3600)]

    assert ctx.changed
    assert ctx.reason == f"{DEST} is older than 3600s, will download"
    assert isinstance(commands[0], HostDownloadCommand)


async def test_download_keeps_a_file_whose_mtime_is_unknown():
    """A metadata row with no ``mtime`` (the shape the simulation's install
    rows carry) cannot be aged out, so a cache_time read does not re-fetch."""
    host = downloaded(SimulatedHost(name="h"))
    _host, ctx = context(host)
    assert [cmd async for cmd in files.download(ctx, URL, DEST, cache_time=86400)] == []


# --- force ---------------------------------------------------------------------


async def test_force_downloads_even_when_the_digest_matches():
    host = downloaded(SimulatedHost(name="h", command_paths={"curl": "/usr/bin/curl"}))
    _host, ctx = context(host)
    commands = [
        cmd
        async for cmd in files.download(ctx, URL, DEST, sha256sum=SHA256, force=True)
    ]

    assert ctx.changed
    assert ctx.reason == f"force is set, will download {DEST}"
    assert isinstance(commands[0], HostDownloadCommand)


# --- Metadata reconciliation on the no-download branch -------------------------


async def test_download_reconciles_owner_and_mode_without_refetching():
    """pyinfra's issue #1200 fix: a changed ``user``/``group``/``mode`` converges
    without a re-download, and the chown precedes the chmod."""
    _host, ctx = context(downloaded(SimulatedHost(name="h")))
    commands = [
        cmd
        async for cmd in files.download(
            ctx, URL, DEST, user="www", group="www", mode="0640"
        )
    ]

    assert ctx.changed
    assert ctx.reason == (
        f"ownership of {DEST} differs, will chown; "
        f"mode 644 of {DEST} differs, will chmod 640"
    )
    chown_cmd, chmod_cmd = commands
    assert isinstance(chown_cmd, ChownCommand)
    assert (chown_cmd.user, chown_cmd.group) == ("www", "www")
    assert isinstance(chmod_cmd, ChmodCommand)
    assert chmod_cmd.mode == 640


async def test_download_reconciles_nothing_when_owner_and_mode_already_match():
    host = SimulatedHost(name="h")
    host.file_stats[DEST] = {
        "user": "www",
        "group": "www",
        "mode": 640,
        "size": len(DATA),
    }
    _host, ctx = context(host)
    commands = [
        cmd
        async for cmd in files.download(
            ctx, URL, DEST, user="www", group="www", mode="0640"
        )
    ]
    assert not ctx.changed
    assert ctx.reason == f"file {DEST} has already been downloaded"
    assert commands == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"mode": "888"},
        {"sha256sum": "nothex"},
        {"headers": (("a", "b", "c"),)},
    ],
)
async def test_download_surfaces_option_validation(kwargs):
    _host, ctx = context()
    with pytest.raises(ValueError):
        [cmd async for cmd in files.download(ctx, URL, DEST, **kwargs)]


async def test_download_absorbs_unknown_kwargs():
    _host, ctx = context(
        SimulatedHost(name="h", command_paths={"curl": "/usr/bin/curl"})
    )
    commands = [
        cmd async for cmd in files.download(ctx, URL, DEST, some_global_arg=True)
    ]
    assert len(commands) == 2


@pytest.mark.parametrize(
    "kwargs",
    [
        {"checksum": f"sha256:{SHA256}"},
        {"validate": "/bin/true"},
        {"url": URL},
    ],
)
async def test_download_rejects_the_pre_rename_control_side_arguments(kwargs):
    """This name was the control-side fetch until it became
    ``files.download_url``; ``**kwargs`` would absorb the old operation's
    arguments and silently drop an integrity pin, so they are refused with a
    pointer to the replacement."""
    _host, ctx = context()
    with pytest.raises(TypeError, match="files.download_url"):
        [cmd async for cmd in files.download(ctx, URL, DEST, **kwargs)]


# --- The SimulatedHost seam ----------------------------------------------------


async def test_send_command_downloads_the_seeded_url_body():
    host = SimulatedHost(name="h")
    host.url_bodies[URL] = DATA
    await send_command(host, HostDownloadCommand(src=URL, dest=SPOOL))

    assert host.remote_files[SPOOL] == DATA
    assert host.existing_files == {SPOOL}
    assert host.file_stats[SPOOL] == dict(STATS)


async def test_send_command_fails_a_download_of_an_unseeded_url():
    """No seeded body is a target with no egress: the real ``curl -f`` exits
    non-zero on a 404, so the fetch raises and nothing is written."""
    host = SimulatedHost(name="h")
    with pytest.raises(CommandError, match="simulated download failure"):
        await send_command(host, HostDownloadCommand(src=URL, dest=SPOOL))
    assert host.remote_files == {}


async def test_send_command_records_the_login_user_for_an_unprivileged_fetch():
    host = SimulatedHost(name="web1", connection={"username": "kim"})
    host.url_bodies[URL] = DATA
    await send_command(host, HostDownloadCommand(src=URL, dest=SPOOL))
    assert host.file_stats[SPOOL]["user"] == "kim"

    await send_command(host, HostDownloadCommand(src=URL, dest=SPOOL), sudo=True)
    assert host.file_stats[SPOOL]["user"] == "root"


async def test_send_command_passes_a_matching_checksum():
    host = SimulatedHost(name="h")
    host.remote_files[SPOOL] = DATA
    await send_command(
        host, DownloadChecksumCommand(path=SPOOL, algorithm="sha256", digest=SHA256)
    )
    assert host.remote_files == {SPOOL: DATA}


async def test_send_command_rejects_a_mismatch_and_drops_the_spool():
    host = SimulatedHost(name="h")
    host.remote_files[SPOOL] = b"tampered"
    with pytest.raises(CommandError, match="did not match"):
        await send_command(
            host,
            DownloadChecksumCommand(path=SPOOL, algorithm="sha256", digest=SHA256),
        )
    # The descriptor's own rm -f, modelled so a retry never sees stale bytes.
    assert host.remote_files == {}
    assert SPOOL not in host.existing_files


# --- End to end through the driver ---------------------------------------------


def seeded_factory(entry: dict) -> SimulatedHost:
    """A simulated host with egress (the URL body) and curl installed."""
    host = SimulatedHost.from_inventory(entry)
    host.url_bodies[URL] = DATA
    host.command_paths["curl"] = "/usr/bin/curl"
    return host


def download_deploy():
    """One download, then a second of the same URL to the same path, whose
    identity is hashable scalars so both phases issue the same requests."""

    def deploy(host: Host) -> Generator[OperationRequest]:
        for name in ("Download repo", "Re-download repo"):
            yield op(
                files.download,
                name=name,
                src=URL,
                dest=DEST,
                sha256sum=SHA256,
                mode="0644",
                sudo=True,
            )

    return deploy


async def test_download_end_to_end_plan_log_and_second_no_op():
    plans, report, hosts = await run(
        INVENTORY, download_deploy(), host_factory=seeded_factory
    )

    first, second = plans["web1"]
    assert first.changed
    assert second.changed  # prepare never sends: the file was absent for both
    assert f"{DEST} is absent, will download" in format_plan(plans)

    assert report is not None
    entries = {entry.name: entry for entry in report.log}
    assert entries["Download repo"].changed
    assert not entries["Re-download repo"].changed
    assert entries["Re-download repo"].reason == (
        f"file {DEST} has already been downloaded"
    )

    # The host fetched the body itself: no scp anywhere, and the spool is gone.
    host = hosts[0]
    assert host.remote_files == {DEST: DATA}
    assert host.file_stats[DEST] == dict(STATS)

    log = format_log(report, show_commands=True)
    assert f"$ sudo sh -c 'curl -sSLf {URL} -o {SPOOL}" in log
    assert f"$ sudo sh -c '(( sha256sum {SPOOL} 2> /dev/null" in log
    assert f"$ sudo mv {SPOOL} {DEST}" in log
    assert f"$ sudo chmod 644 {DEST}" in log
    assert "scp" not in log

    # A third run over the same host state converges: nothing to download.
    _plans, third, _hosts = await run(
        INVENTORY, download_deploy(), host_factory=lambda entry: host
    )
    assert third is not None
    assert not third.log[0].changed
    assert third.log[0].reason == f"file {DEST} has already been downloaded"


async def test_download_end_to_end_applies_the_requested_owner():
    host = SimulatedHost(name="web1")
    host.url_bodies[URL] = DATA
    host.command_paths["curl"] = "/usr/bin/curl"
    host.os_users["www"] = {"group": "www"}

    def deploy(inner: Host) -> Generator[OperationRequest]:
        yield op(
            files.download,
            name="Download owned repo",
            src=URL,
            dest=DEST,
            mode="0640",
            user="www",
            group="www",
            sudo=True,
        )

    _plans, report, hosts = await run(
        INVENTORY, deploy, host_factory=lambda entry: host
    )
    assert report is not None and report.log[0].changed
    assert hosts[0].file_stats[DEST]["user"] == "www"
    assert hosts[0].file_stats[DEST]["group"] == "www"
    assert hosts[0].file_stats[DEST]["mode"] == 640
    log = format_log(report, show_commands=True)
    assert f"$ sudo chown www:www {DEST}" in log
    assert f"$ sudo chmod 640 {DEST}" in log


async def test_download_checksum_failure_preserves_the_existing_file():
    """The all-or-nothing guarantee: a tampered body fails the digest check on
    the spool, so the destination keeps what it held and no spool survives."""
    built: list[SimulatedHost] = []

    def failing_factory(entry: dict) -> SimulatedHost:
        host = seeded_factory(entry)
        host.url_bodies[URL] = b"tampered"
        host.remote_files[DEST] = b"old = true\n"
        host.file_stats[DEST] = {
            "user": "root",
            "group": "root",
            "mode": 644,
            "size": 12,
        }
        built.append(host)
        return host

    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(
            files.download, name="Download pinned", src=URL, dest=DEST, sha256sum=SHA256
        )

    with pytest.raises(CommandError):
        await run(INVENTORY, deploy, host_factory=failing_factory)

    assert built[0].remote_files[DEST] == b"old = true\n"
    assert SPOOL not in built[0].remote_files


async def test_download_dry_run_sends_nothing():
    plans, report, hosts = await run(
        INVENTORY, download_deploy(), host_factory=seeded_factory, dry=True
    )
    assert report is None
    assert plans["web1"][0].changed
    assert hosts[0].remote_files == {}
