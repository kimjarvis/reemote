# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the core module: the ``core.Shell`` fact.

Covers the raw-result transport seam (seeded ``shell_results`` on
``SimulatedHost``), outcome normalization (bytes and ``None`` fields),
non-zero and 127 exits travelling back as data, verbatim command forwarding,
``env`` rendering (shell-quoted ``env K=V ...`` prefix, ``None``/empty left
unchanged), ``gather_fact`` fan-out, per-command and per-environment
``FactCache`` caching, connection failure propagation, ``ShellResponse``
field parity with ``reemote.actions.Result``, and the namespace/root export
wiring.
"""

import inspect
import shlex
from collections.abc import Mapping
from types import SimpleNamespace

import pytest

import reemote
from reemote.actions import Result
from reemote.actions import Shell as ActionShell
from reemote.core import FactCache
from reemote.drivers import gather_fact
from reemote.hosts import Host, HostConnectionError
from reemote.modules import core
from reemote.modules.core import Shell, ShellResponse
from tests.simulated_host import SimulatedHost, UnseededShellResult


class RawResultHost(Host):
    """A host whose ``run_shell_result`` returns a canned raw result.

    Lets the tests feed the bytes/``None`` transport shapes that
    ``SimulatedHost``'s seeded string results do not produce.
    """

    def __init__(self, result):
        super().__init__(name="raw")
        self.result = result
        self.shells: list[str] = []

    async def run_shell_result(self, shell):
        self.shells.append(shell)
        return self.result


class FailingShellHost(Host):
    """A host whose ``run_shell_result`` raises a connection failure."""

    def __init__(self):
        super().__init__(name="down")
        self.shells: list[str] = []

    async def run_shell_result(self, shell):
        self.shells.append(shell)
        raise HostConnectionError([("down", "192.0.2.99", OSError("connection reset"))])


def seeded_host(name: str = "h", **commands: dict) -> SimulatedHost:
    """A ``SimulatedHost`` with its ``shell_results`` seeded per command."""
    host = SimulatedHost(name=name)
    for command, record in commands.items():
        host.shell_results[command] = record
    return host


# --- Shell ---------------------------------------------------------------------


async def test_shell_returns_the_seeded_result():
    host = seeded_host(
        **{
            "uname -s": {
                "exit_status": 0,
                "stdout": "Linux\n",
                "stderr": "",
            }
        }
    )
    result = await Shell.process(host, "uname -s")
    assert result == {"exit_status": 0, "stdout": "Linux\n", "stderr": ""}
    assert host.ran_shells == ["uname -s"]


async def test_shell_accepts_the_command_as_a_keyword():
    host = seeded_host(
        hostname={
            "exit_status": 0,
            "stdout": "web1\n",
            "stderr": "",
        }
    )
    assert await Shell.process(host, command="hostname") == {
        "exit_status": 0,
        "stdout": "web1\n",
        "stderr": "",
    }


async def test_nonzero_and_command_not_found_exits_are_data():
    # Exit 127 (command not found) and any other non-zero exit travel back in
    # the response rather than raising: the fact never interprets the status.
    host = seeded_host(
        **{
            "no-such-tool": {
                "exit_status": 127,
                "stdout": "",
                "stderr": "sh: 1: no-such-tool: not found\n",
            },
            "false": {"exit_status": 1, "stdout": "", "stderr": ""},
        }
    )
    missing = await Shell.process(host, "no-such-tool")
    assert missing["exit_status"] == 127
    assert missing["stderr"] == "sh: 1: no-such-tool: not found\n"
    failed = await Shell.process(host, "false")
    assert failed["exit_status"] == 1
    assert host.ran_shells == ["no-such-tool", "false"]


async def test_shell_command_is_sent_verbatim():
    command = "printf '%s\\n' \"a b\" && echo done | tr a-z A-Z"
    host = seeded_host(
        **{
            command: {
                "exit_status": 0,
                "stdout": "A B\nDONE\n",
                "stderr": "",
            }
        }
    )
    result = await Shell.process(host, command)
    assert result["stdout"] == "A B\nDONE\n"
    assert host.ran_shells == [command]


async def test_env_renders_a_shell_quoted_prefix():
    host = seeded_host(
        **{
            "env FOO=bar printenv FOO": {
                "exit_status": 0,
                "stdout": "bar\n",
                "stderr": "",
            }
        }
    )
    result = await Shell.process(host, "printenv FOO", env={"FOO": "bar"})
    assert result == {"exit_status": 0, "stdout": "bar\n", "stderr": ""}
    assert host.ran_shells == ["env FOO=bar printenv FOO"]


async def test_env_renders_multiple_variables_in_mapping_order():
    host = SimulatedHost(name="h")
    host.shell_results["env FOO=bar BAZ=qux env"] = {
        "exit_status": 0,
        "stdout": "",
        "stderr": "",
    }
    await Shell.process(host, "env", env={"FOO": "bar", "BAZ": "qux"})
    assert host.ran_shells == ["env FOO=bar BAZ=qux env"]


async def test_env_quotes_keys_and_values_with_special_characters():
    key = "MY VAR"
    value = "it's a test"
    expected = f"env {shlex.quote(key)}={shlex.quote(value)} echo"
    host = seeded_host(
        **{
            expected: {
                "exit_status": 0,
                "stdout": "ok\n",
                "stderr": "",
            }
        }
    )
    result = await Shell.process(host, "echo", env={key: value})
    assert result["stdout"] == "ok\n"
    assert host.ran_shells == [expected]


async def test_env_none_and_empty_mapping_leave_the_command_unchanged():
    host = seeded_host(ls={"exit_status": 0, "stdout": "bin\n", "stderr": ""})
    assert (await Shell.process(host, "ls", env=None))["stdout"] == "bin\n"
    assert (await Shell.process(host, "ls", env={}))["stdout"] == "bin\n"
    assert host.ran_shells == ["ls", "ls"]


async def test_unseeded_command_raises_and_is_recorded():
    host = SimulatedHost(name="h")
    with pytest.raises(UnseededShellResult):
        await Shell.process(host, "bespoke-tool --version")
    assert host.ran_shells == ["bespoke-tool --version"]


async def test_shell_normalizes_bytes_and_none_fields():
    host = RawResultHost(
        SimpleNamespace(exit_status=None, stdout=b"ok\xff\n", stderr=None)
    )
    result = await Shell.process(host, "raw-command")
    assert result == {
        "exit_status": None,
        "stdout": "ok\ufffd\n",
        "stderr": "",
    }
    assert host.shells == ["raw-command"]
    assert isinstance(result, dict)


async def test_connection_failure_propagates():
    host = FailingShellHost()
    with pytest.raises(HostConnectionError):
        await Shell.process(host, "uptime")
    assert host.shells == ["uptime"]


async def test_gather_fact_fans_out_across_hosts():
    hosts = [
        seeded_host(
            name="web1",
            **{
                "uptime -p": {
                    "exit_status": 0,
                    "stdout": "up 3 days\n",
                    "stderr": "",
                }
            },
        ),
        seeded_host(
            name="web2",
            **{
                "uptime -p": {
                    "exit_status": 0,
                    "stdout": "up 1 hour\n",
                    "stderr": "",
                }
            },
        ),
    ]
    assert await gather_fact(hosts, Shell, "uptime -p") == {
        "web1": {"exit_status": 0, "stdout": "up 3 days\n", "stderr": ""},
        "web2": {"exit_status": 0, "stdout": "up 1 hour\n", "stderr": ""},
    }
    assert [host.ran_shells for host in hosts] == [["uptime -p"], ["uptime -p"]]


async def test_fact_cache_keys_each_command_separately():
    host = seeded_host(
        **{
            "echo one": {"exit_status": 0, "stdout": "one\n", "stderr": ""},
            "echo two": {"exit_status": 0, "stdout": "two\n", "stderr": ""},
        }
    )
    cache = FactCache(host, phase="prepare")
    first = await cache.get(Shell, "echo one")
    again = await cache.get(Shell, "echo one")
    second = await cache.get(Shell, "echo two")
    assert first == again == {"exit_status": 0, "stdout": "one\n", "stderr": ""}
    assert second == {"exit_status": 0, "stdout": "two\n", "stderr": ""}
    # The repeated read is served from the cache: each command runs once.
    assert host.ran_shells == ["echo one", "echo two"]


async def test_fact_cache_accepts_a_dict_env_and_keys_it_separately():
    host = seeded_host(
        **{
            "env A=1 echo": {"exit_status": 0, "stdout": "one\n", "stderr": ""},
            "env A=2 echo": {"exit_status": 0, "stdout": "two\n", "stderr": ""},
        }
    )
    cache = FactCache(host, phase="prepare")
    first = await cache.get(Shell, "echo", env={"A": "1"})
    again = await cache.get(Shell, "echo", env={"A": "1"})
    second = await cache.get(Shell, "echo", env={"A": "2"})
    assert first == again == {"exit_status": 0, "stdout": "one\n", "stderr": ""}
    assert second == {"exit_status": 0, "stdout": "two\n", "stderr": ""}
    # A dict env is hashable in the cache key; the repeated read is cached and
    # a different environment is a separate entry.
    assert host.ran_shells == ["env A=1 echo", "env A=2 echo"]


async def test_shell_process_is_host_first():
    signature = inspect.signature(Shell.process)
    assert list(signature.parameters) == ["host", "command", "env"]
    assert signature.parameters["command"].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert signature.parameters["command"].annotation is str
    env = signature.parameters["env"]
    assert env.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert env.default is None
    assert env.annotation == Mapping[str, str] | None
    assert signature.return_annotation is ShellResponse


def test_shell_response_has_the_actions_result_shape():
    # Same field names, same order and same annotations as actions.Result.
    assert ShellResponse.__annotations__ == Result.__annotations__
    assert list(ShellResponse.__annotations__) == ["exit_status", "stdout", "stderr"]
    # Both are plain dict TypedDicts at runtime, so equal fields compare equal.
    response = ShellResponse(exit_status=0, stdout="hi\n", stderr="")
    result = Result(exit_status=0, stdout="hi\n", stderr="")
    assert response == result == {
        "exit_status": 0,
        "stdout": "hi\n",
        "stderr": "",
    }


def test_shell_is_exported_through_the_namespace():
    assert core.Shell is Shell
    assert "Shell" in core.__all__
    assert core.ShellResponse is ShellResponse
    assert "ShellResponse" in core.__all__
    assert "core" in reemote.modules.__all__
    assert reemote.modules.core is core


def test_root_exports_shell_response_but_keeps_name_collisions():
    assert reemote.ShellResponse is ShellResponse
    assert "ShellResponse" in reemote.__all__
    # The root Shell name still belongs to the actions class, and the root
    # core name still belongs to the framework core submodule.
    assert reemote.Shell is ActionShell
    assert reemote.Shell is not Shell
    assert "Shell" in reemote.__all__
    assert hasattr(reemote.core, "FactCache")
    assert "core" not in reemote.__all__
