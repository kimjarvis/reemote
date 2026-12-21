# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``php_pecl`` role.

The role is library code, so it is imported (``from reemote.roles import
php_pecl``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, php_pecl(v), host_factory=...)``. There is no harness of
its own -- the extension installs are ``act(Shell)`` barriers and the driver
runs them, so a test only runs the role (the ``tests/roles/test_apache.py``
precedent).

Three assertions carry the migration's claims:

* **the extension command runs on every pass** -- unlike a package request, an
  ``act`` is not content-idempotent, so the second pass issues the same shells
  again (``ran_shells`` doubles) while the *report* changes nothing, because an
  ``act`` records no entry and the package has converged (deviation D5).
* **the stdout marker is the whole success test** -- a run whose output carries
  ``install ok:`` or ``already installed`` passes even at exit status 1 (D6,
  Ansible's ``failed_when`` overriding the return-code gate), and one carrying
  neither aborts the loop before the next extension runs.
* **the request is entirely gated** -- with the default ``install_pecl`` off the
  role emits no package request and touches no package store; with no extensions
  at all it emits no records whatsoever.

Seeding choices, none of them a bridge:

* the canned ``pecl`` answers are keyed by the exact ``sudo``-prefixed command
  string the act builds: the shell seam reads
  ``host.shell_results[...]`` verbatim and records the same string in
  ``ran_shells``, so the assertions name the real pipeline.
* the Ubuntu host keeps the package absent so the install request has something
  to do; the RedHat host keeps both the apt-side and dnf-side stores empty so
  the family-switch assertions can prove nothing leaked across managers.
"""

import shlex
from typing import Any

import pytest
from pydantic import ValidationError

from reemote import CommandError, run_waves
from reemote.core import Privilege
from reemote.roles import PhpPeclVars, php_pecl
from reemote.roles.php_pecl import (
    INSTALL_NAME,
    PECL_PACKAGE,
    SUCCESS_MARKERS,
    TARGET_FAMILIES,
    extension_install_name,
    pecl_install_command,
    pecl_succeeded,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import ActionRequest, scoped
from tests.simulated_host import SimulatedHost

REDIS_BARRIER = extension_install_name("redis")
APCU_BARRIER = extension_install_name("apcu")


def installed_text(extension: str) -> str:
    """The canned stdout for an extension the host already had (marker present)."""
    return f"{extension} extension already installed"


def ok_text(extension: str) -> str:
    """The canned stdout for a freshly built extension (the other marker)."""
    return f"install ok: channel://pecl.php.net/{extension}-6.0.2"


def shell_key(extension: str, **vars_overrides: Any) -> str:
    """The ``ran_shells``/``shell_results`` key for one extension's act."""
    hv = PhpPeclVars(**vars_overrides)
    return f"sudo {pecl_install_command(hv, extension)}"


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A two-host inventory: one Ubuntu target, one Alpine host to be skipped.

    Both ``"Ubuntu"`` and ``"RedHat"`` are target families (the RedHat section
    runs one), so only a third family proves the guard. The role variables ride
    on the entry's ``roles`` mapping under ``"php_pecl"``, written with the
    model's bare field names -- what ``resolve_vars(PhpPeclVars, "php_pecl",
    inventory)`` binds -- so a test changes a variable exactly as an operator
    does. The base entry installs the pecl package and two extensions;
    parametrized overrides exercise the gated branches.
    """
    entry: dict[str, Any] = {
        "host": "ubuntu",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"php_pecl": {"install_pecl": True, "extensions": ["redis", "apcu"]}},
    }
    entry["roles"]["php_pecl"].update(overrides)
    return [
        entry,
        {
            "host": "web1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.11", "username": "admin"},
        },
    ]


def seed(host: SimulatedHost) -> None:
    """Pre-state: a stock Ubuntu machine with no php-pear and canned pecl answers.

    The install request has the package to add; the acts read their canned
    stdout. Nothing else is seeded -- the role writes no files and touches no
    service.
    """
    host.apt_packages = {}
    for extension in ("redis", "apcu"):
        host.shell_results[shell_key(extension)] = {
            "exit_status": 0,
            "stdout": installed_text(extension),
            "stderr": "",
        }


def make_hosts(inventory: list[dict[str, Any]]) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, target seeded."""
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") == "Ubuntu":
            seed(host)
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve the role's variables and run one wave pass against persistent hosts."""
    v = resolve_vars(PhpPeclVars, "php_pecl", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, php_pecl(v), host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def entry_named(report: Any, name: str, host: str = "ubuntu") -> Any:
    """The one log entry with *name* on *host*."""
    return next(
        entry for entry in report.merged().log if entry.name == name and entry.host == host
    )


def host_records(report: Any, host: str) -> list[Any]:
    """Every record (request step or barrier) attributed to *host*."""
    return [record for record in report.records if record.host == host]


def barriers(report: Any, host: str = "ubuntu") -> list[Any]:
    """The barrier objects *host* parked on, in wave order."""
    return [record.barrier for record in host_records(report, host) if record.barrier]


def barrier_names(report: Any, host: str = "ubuntu") -> list[str]:
    """The ``name`` each *host* barrier carried, in stream order."""
    return [barrier.name for barrier in barriers(report, host)]


def waves(report: Any, host: str = "ubuntu") -> list[int]:
    """The distinct wave numbers *host* emitted records in."""
    return sorted({record.wave for record in host_records(report, host)})


def request_record(report: Any, name: str, host: str = "ubuntu"):
    """The one planning record whose request is called *name* on *host*."""
    return next(
        record
        for record in report.records
        if record.planned is not None
        and record.planned.request.name == name
        and record.host == host
    )


def request_kwargs(report: Any, name: str, host: str = "ubuntu") -> dict:
    """The forwarded keyword arguments of the one planned request called *name*."""
    return request_record(report, name, host).planned.request.kwargs


# --- the first pass installs the package and runs the extensions --------------


async def test_first_pass_installs_package_and_every_extension():
    """Package request plus one act per extension, in configured order."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # The pecl package landed in the apt store, elevated, under the task name.
    assert PECL_PACKAGE in host.apt_packages
    assert request_kwargs(report, INSTALL_NAME)["packages"] == (PECL_PACKAGE,)
    assert request_record(report, INSTALL_NAME).planned.request.sudo is Privilege.ON
    assert entry_named(report, INSTALL_NAME).changed

    # Both extensions ran through the shell, in ``with_items`` order.
    assert host.ran_shells == [shell_key("redis"), shell_key("apcu")]
    # An ``act`` is not a report entry: only the package changed (D5).
    assert [e.name for e in changed_entries(report)] == [INSTALL_NAME]


async def test_one_stream_is_two_waves_of_action_barriers():
    """The request + first act close wave 0; the second act closes wave 1.

    Ansible ran one ``include_vars``, one gated ``package`` and one looped
    ``shell``. Here the loop's barriers each end a wave, so a two-extension
    install on a package-installing host carries exactly two waves.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert all(isinstance(b, ActionRequest) for b in barriers(report))
    assert waves(report) == [0, 1]
    assert barrier_names(report) == [REDIS_BARRIER, APCU_BARRIER]


# --- the extension success test (deviation D6) ---------------------------------


async def test_fresh_build_install_ok_marker_converges_next_pass():
    """A first install prints ``install ok:``; the marker, not the file, is the test.

    The role has nothing to read back -- unlike the package request the act's
    success is decided entirely by the stdout -- so a build that prints
    ``install ok:`` passes, and the very next pass (printing ``already
    installed``) passes too, running the command again on each (D5).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    # First pass: a real build (the other accepted marker).
    for extension in ("redis", "apcu"):
        host.shell_results[shell_key(extension)] = {
            "exit_status": 0,
            "stdout": ok_text(extension),
            "stderr": "",
        }
    first = await run_role(inventory, hosts)
    assert changed_entries(first)  # the package install still changed
    assert len(host.ran_shells) == 2

    # Second pass: now already installed -- still runs, still succeeds.
    for extension in ("redis", "apcu"):
        host.shell_results[shell_key(extension)] = {
            "exit_status": 0,
            "stdout": installed_text(extension),
            "stderr": "",
        }
    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    # Four shells total: every extension, both passes.
    assert host.ran_shells == [
        shell_key("redis"),
        shell_key("apcu"),
        shell_key("redis"),
        shell_key("apcu"),
    ]


async def test_nonzero_exit_with_success_marker_is_not_a_failure():
    """``failed_when`` replaced the return-code gate upstream (D6).

    ``pecl`` can exit non-zero after printing ``install ok:`` (a post-install
    warning), and Ansible called that a success; the body consults only the
    stdout, so the same result passes here.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    for extension in ("redis", "apcu"):
        host.shell_results[shell_key(extension)] = {
            "exit_status": 1,
            "stdout": f"{extension} extension already installed",
            "stderr": "some warning",
        }

    await run_role(inventory, hosts)
    assert len(host.ran_shells) == 2  # nothing aborted early


async def test_unmarked_output_raises_and_stops_the_loop():
    """A run whose output carries neither marker aborts before the next one (D6).

    The body raises :class:`CommandError` itself -- an ``act`` Result is data,
    never an exception -- so the second extension's shell never runs.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.shell_results[shell_key("redis")] = {
        "exit_status": 1,
        "stdout": "download failed: Connection to pecl.php.net failed",
        "stderr": "pecl.php.net is not responsive",
    }

    with pytest.raises(CommandError, match="pecl install"):
        await run_role(inventory, hosts)

    # redis ran and failed; apcu never reached.
    assert host.ran_shells == [shell_key("redis")]


# --- the family guard ----------------------------------------------------------


async def test_alpine_host_emits_nothing():
    """The family guard is the body's opening ``if``, not a ``when`` on each op.

    Alpine has no upstream path -- no ``vars/Alpine.yml``, no apk ``php-pear``
    and no ``pecl`` binary -- so it is outside the target families: the host
    returns before its first ``yield`` and records no request and no barrier.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    skipped = hosts["web1"]

    assert host_records(report, "web1") == []
    assert [e for e in report.merged().log if e.host == "web1"] == []
    assert skipped.apt_packages == {}
    assert skipped.ran_shells == []


# --- the gated request (install_pecl) ------------------------------------------


async def test_pecl_off_runs_extensions_without_a_package_request():
    """The default ``install_pecl: false`` drops the role's only request (D3).

    Upstream's extension task does not depend on that gate -- it runs whenever
    ``pecl`` is already present -- so a host with the gate off still installs
    its extensions and touches no package store.
    """
    inventory = make_inventory(install_pecl=False)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert INSTALL_NAME not in [e.name for e in report.merged().log]
    assert host.apt_packages == {}
    assert host.ran_shells == [shell_key("redis"), shell_key("apcu")]
    assert waves(report) == [0, 1]


async def test_bare_defaults_emit_no_records():
    """An all-defaults host (no package, no extensions) yields nothing at all.

    The upstream role with its ``defaults/main.yml`` untouched ran one
    ``include_vars`` and two skipped/gated tasks. Here there is no fact barrier
    to run (D2) and no request or act to emit, so the host carries zero records
    and an empty tree.
    """
    inventory = [{"host": "ubuntu", "family": "Ubuntu", "connection": {"address": "192.0.2.10"}, "roles": {}}]
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert report.records == []
    assert report.tree(show_commands=True) == ""
    assert hosts["ubuntu"].ran_shells == []


async def test_package_override_names_the_requested_package():
    """``php_pecl_package`` is taken verbatim -- the EOL ``php-pecl`` spelling (D1).

    The role froze every reachable ``vars/`` branch to ``php-pear``; an operator
    on an old Debian 8 host (where the dispatch found ``php-pecl``) overrides the
    field and the request carries that name instead.
    """
    inventory = [{"host": "ubuntu", "family": "Ubuntu", "connection": {"address": "192.0.2.10"},
                  "roles": {"php_pecl": {"install_pecl": True, "package": "php-pecl"}}}]
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_NAME)["packages"] == ("php-pecl",)
    assert "php-pecl" in hosts["ubuntu"].apt_packages


async def test_install_command_override_reaches_the_shell():
    """``php_pecl_install_command: "pecl install -Z"`` splices into the pipeline (D7).

    The README's Ubuntu 14.04 workaround is exactly this override; the ``yes ''``
    half and the quoted extension name are unchanged.
    """
    inventory = [{"host": "ubuntu", "family": "Ubuntu", "connection": {"address": "192.0.2.10"},
                  "roles": {"php_pecl": {"install_command": "pecl install -Z", "extensions": ["redis"]}}}]
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.shell_results[shell_key("redis", install_command="pecl install -Z")] = {
        "exit_status": 0,
        "stdout": installed_text("redis"),
        "stderr": "",
    }

    await run_role(inventory, hosts)
    assert host.ran_shells == [shell_key("redis", install_command="pecl install -Z")]
    assert "-Z" in host.ran_shells[0]


# --- the RedHat family ---------------------------------------------------------


def make_redhat_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A one-host RedHat inventory mirroring the Ubuntu entry's branches."""
    entry: dict[str, Any] = {
        "host": "rocky",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.12",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"php_pecl": {"install_pecl": True, "extensions": ["redis"]}},
    }
    entry["roles"]["php_pecl"].update(overrides)
    return [entry]


def make_redhat_hosts(inventory: list[dict[str, Any]]) -> dict[str, SimulatedHost]:
    """Materialize the RedHat entry with both package stores empty (no leak)."""
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        host.packages = {}
        host.apt_packages = {}
        for extension in ("redis", "apcu"):
            host.shell_results[shell_key(extension)] = {
                "exit_status": 0,
                "stdout": installed_text(extension),
                "stderr": "",
            }
        hosts[host.name] = host
    return hosts


async def test_redhat_first_pass_installs_the_package_with_dnf():
    """The same stream -- only the manager and the request command differ."""
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["rocky"]

    assert PECL_PACKAGE in host.packages
    assert host.apt_packages == {}  # the apt store stays empty on RedHat
    kwargs = request_kwargs(report, INSTALL_NAME, "rocky")
    assert kwargs["packages"] == (PECL_PACKAGE,)
    assert host.ran_shells == [shell_key("redis")]


async def test_redhat_second_pass_reruns_the_command_changes_nothing():
    """Convergence rides the package store; the act reruns regardless (D5)."""
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first)

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert hosts["rocky"].ran_shells == [shell_key("redis"), shell_key("redis")]


# --- convergence and the dry preview -------------------------------------------


async def test_second_pass_changes_nothing_but_reruns_the_command():
    """The report is stable, the extension command is not (D5, the whole point).

    A package request is content-idempotent, so the second pass reports no
    change; an ``act`` always runs, so the shell runs again. The tree is
    identical to the first except the install line now reports ``no change`` --
    there is no handler wave to drop, because there is no handler.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert first.tree(show_commands=True) == UBUNTU_FIRST_PASS_TREE

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert second.tree(show_commands=True) == UBUNTU_CONVERGED_TREE
    assert all(isinstance(b, ActionRequest) for b in barriers(second))


async def test_dry_preview_parks_at_the_first_action_barrier():
    """``dry=True`` plans the request wave and stops at the first barrier.

    The apt request is planned (it is not itself a barrier), then the redis act
    parks with ``unknown until run``; apcu is never reached and no shell runs.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts, dry=True)

    assert report.tree(show_commands=True) == DRY_PREVIEW_TREE
    assert host.apt_packages == {}
    assert host.ran_shells == []
    assert barrier_names(report) == [REDIS_BARRIER]


# --- the variables model -------------------------------------------------------


def test_pecl_succeeded_marker_predicate():
    assert pecl_succeeded(installed_text("redis")) is True
    assert pecl_succeeded(ok_text("redis")) is True
    assert pecl_succeeded("download failed") is False
    assert pecl_succeeded("") is False
    # The test is a substring match on the raw stdout, not a line match (D6).
    assert pecl_succeeded("WARNING: extension redis already installed here") is True
    assert set(SUCCESS_MARKERS) == {"already installed", "install ok:"}


def test_pecl_install_command_shape():
    """The pipeline is a single quoted ``sh -c`` body (D7).

    Asserted through ``shlex`` rather than a hand-written quote nest: the outer
    token is ``sh -c`` and the argument is the exact ``yes '' | pecl install
    <ext>`` text the upstream ``shell:`` line ran.
    """
    command = pecl_install_command(PhpPeclVars(), "redis")
    words = shlex.split(command)
    assert words == ["sh", "-c", "yes '' | pecl install redis"]
    # The install_command half is spliced verbatim, the name still quoted.
    hard = pecl_install_command(PhpPeclVars(install_command="pecl install -Z"), "x")
    assert shlex.split(hard) == ["sh", "-c", "yes '' | pecl install -Z x"]


def test_extension_install_name_is_per_item():
    assert extension_install_name("redis") == "Install PECL libaries (redis)"


def test_vars_reject_a_multiline_install_command():
    with pytest.raises(ValidationError, match="single shell line"):
        PhpPeclVars(install_command="pecl install\nredis")


def test_vars_reject_an_empty_install_command():
    with pytest.raises(ValidationError, match="must not be empty"):
        PhpPeclVars(install_command="   ")


def test_vars_reject_an_extension_with_whitespace():
    with pytest.raises(ValidationError, match="must be one word"):
        PhpPeclVars(extensions=["not a word"])
    with pytest.raises(ValidationError, match="must be one word"):
        PhpPeclVars(extensions=[""])


def test_vars_are_frozen_and_reject_unknown_fields():
    v = PhpPeclVars()
    with pytest.raises(ValidationError):
        v.extensions = ("redis",)  # type: ignore[misc]
    with pytest.raises(ValidationError):
        # The prefixed inventory spelling is not a field name.
        PhpPeclVars(php_pecl_extensions=["redis"])


def test_inventory_binds_the_prefixed_variables():
    v = resolve_vars(PhpPeclVars, "php_pecl", make_inventory(install_pecl=False))

    assert v["ubuntu"].install_pecl is False
    assert v["ubuntu"].extensions == ("redis", "apcu")
    # The Alpine host carries no php_pecl keys, so it keeps the defaults.
    assert v["web1"] == PhpPeclVars()


def test_typoed_role_variable_is_reported_not_ignored():
    inventory = make_inventory(pakcage="php-pear")
    with pytest.raises(RoleVarsError, match="pakcage"):
        resolve_vars(PhpPeclVars, "php_pecl", inventory)


def test_target_families_are_two():
    assert TARGET_FAMILIES == ("Ubuntu", "RedHat")


# --- composition ---------------------------------------------------------------


async def test_composing_role_captures_no_outputs():
    """``yield from scoped(...)`` returns ``None`` on both paths.

    The role publishes no outputs -- but it still has to *return* on every path,
    the skipped host included, because a composing role reads a return value, not
    a log (design doc section 18.2).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    v = resolve_vars(PhpPeclVars, "php_pecl", inventory)
    captured: dict[str, Any] = {}

    def parent(host):
        outputs = yield from scoped("php_pecl", php_pecl(v))(host)
        captured[host.name] = outputs

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(inventory, parent, host_factory=factory)

    assert captured == {"ubuntu": None, "web1": None}
    assert "php_pecl" in report.tree(show_commands=True)
    assert entry_named(report, INSTALL_NAME).changed


# --- the wave tree (design doc section 7.2) ------------------------------------

# Pinned from a real simulated run (``dist/pp_trees.py``, pasted verbatim). The
# barrier lines carry each act's ``Result`` dict; the package request is the only
# changed entry, so the converged tree differs from the first in one word.
UBUNTU_FIRST_PASS_TREE = """(root)
  wave 0
    ubuntu: Ensure pecl is installed (if configured) [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install php-pear
    barrier: Install PECL libaries (redis) → {'exit_status': 0, 'stdout': 'redis extension already installed', 'stderr': ''}
  wave 1
    barrier: Install PECL libaries (apcu) → {'exit_status': 0, 'stdout': 'apcu extension already installed', 'stderr': ''}"""

UBUNTU_CONVERGED_TREE = """(root)
  wave 0
    ubuntu: Ensure pecl is installed (if configured) [no change: all packages present]
    barrier: Install PECL libaries (redis) → {'exit_status': 0, 'stdout': 'redis extension already installed', 'stderr': ''}
  wave 1
    barrier: Install PECL libaries (apcu) → {'exit_status': 0, 'stdout': 'apcu extension already installed', 'stderr': ''}"""

ROCKY_FIRST_PASS_TREE = """(root)
  wave 0
    rocky: Ensure pecl is installed (if configured) [changed: 1 package(s) to install]
        $ sudo dnf install -y php-pear
    barrier: Install PECL libaries (redis) → {'exit_status': 0, 'stdout': 'redis extension already installed', 'stderr': ''}"""

DRY_PREVIEW_TREE = """(root)
  wave 0
    ubuntu: Ensure pecl is installed (if configured) [changed: 1 package(s) to install]
    barrier: Install PECL libaries (redis) → unknown until run"""


async def test_tree_snapshot_both_families():
    """The whole run as one tree on each family: request, then one act per item.

    The second Ubuntu tree is what a rerun prints -- the same waves, only the
    install line reports ``no change`` -- and it is the honest preview ``dry``
    stops short of (§16.6).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert first.tree(show_commands=True) == UBUNTU_FIRST_PASS_TREE

    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == UBUNTU_CONVERGED_TREE

    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert first.tree(show_commands=True) == ROCKY_FIRST_PASS_TREE
