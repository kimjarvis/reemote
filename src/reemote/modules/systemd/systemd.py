# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``systemd`` module: facts and operations in one source.
#
# This namespace is the canonical home for systemd visibility and control.
# The per-unit ``SystemdServiceState``/``SystemdServiceEnabled`` facts, the
# ``SystemctlCommand`` descriptor and the ``service`` operation were
# relocated here from ``server`` (which re-exports them for backward
# compatibility and keeps ``server.wait_service``, polling the relocated
# ``SystemdServiceState``). ``unit_name`` is the shared normalization helper
# both sides key on.
#
# Fact side: ``SystemdServiceState`` (a unit's raw ``ActiveState`` string, or None when
# systemd answers nothing), ``SystemdServiceEnabled`` (whether a unit's
# ``UnitFileState`` counts as enabled) and ``SystemdNeedDaemonReload`` (whether a
# ``daemon-reload`` is pending for a unit: its loaded fragment is stale, or a newly
# installed unit file or drop-in shadows what it loaded) are the per-unit probes the
# ``service`` and ``daemon_reload`` operations read for idempotence. ``SystemdStatus``
# and ``SystemdEnabled`` are the two fleet-wide facts (the unit -> active bool and unit
# -> enabled bool parsed from ``systemctl show --all``). Like every fact they are
# phase-unaware: their ``process`` coroutine just gathers the raw value.
#
# Operation side: ``service`` manages a unit through the ``SystemctlCommand``
# descriptor, reading ``SystemdServiceState``/``SystemdServiceEnabled`` for idempotence,
# and ``daemon_reload`` reloads the daemon. Operations are async generators that receive
# an ``OpContext``, await facts, set ``ctx.changed``/``ctx.reason`` and yield command
# descriptors; they never touch the host directly.

import hashlib
import io
import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, TypedDict, cast

from ...commands import Command, StringCommand, TransferCommand
from ...core import OpContext
from ...hosts import Host

#: Unit suffixes systemd recognises; a bare name gets ``.service`` appended
#: (the ``service`` operation's name normalization).
_UNIT_SUFFIXES = (
    ".service",
    ".socket",
    ".device",
    ".mount",
    ".automount",
    ".swap",
    ".target",
    ".path",
    ".timer",
    ".slice",
    ".scope",
)


def unit_name(service: str) -> str:
    """Normalize a service name to a full systemd unit name.

    ``httpd`` becomes ``httpd.service``; a name already carrying a systemd unit suffix (``logrotate.timer``,
      ``httpd.service``) is returned as is. Both the facts and the operations key on the
      normalized name, so the test framework's simulated state must use full unit names
      too.

    Args:
        service (str): The ``service`` parameter.

    Note: Implementation details
        Early-return gates skip yielding when ``service.endswith(_UNIT_SUFFIXES)`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Return annotation is ``str``; implementation helpers run directly without an
          async operation context.
    """
    if service.endswith(_UNIT_SUFFIXES):
        return service
    return f"{service}.service"


_GLOBAL_UNIT_FILE_ACTIONS = frozenset(
    {"enable", "disable", "mask", "unmask", "preset", "preset-all"}
)


def _validate_global_scope(
    global_scope: bool,
    *,
    user_mode: bool = False,
    machine: str | None = None,
    user_name: str | None = None,
) -> None:
    """Reject global unit-file scope combined with manager-specific scope.

    Args:
        global_scope (bool): The ``global_scope`` parameter.
        user_mode (bool, optional): The ``user_mode`` parameter. Defaults to False.
        machine (str | None, optional): The ``machine`` parameter. Defaults to None.
        user_name (str | None, optional): The ``user_name`` parameter. Defaults to None.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if not global_scope:
        return
    if user_mode or machine is not None or user_name is not None:
        raise ValueError(
            "global_scope cannot be combined with user_mode, machine, or user_name"
        )


def _systemctl_cmd(
    user_mode: bool = False,
    machine: str | None = None,
    user_name: str | None = None,
    global_scope: bool = False,
) -> str:
    """Render the ``systemctl`` base command for a scope.

    ``systemctl`` normally, ``systemctl --user`` for a per-user manager, and ``systemctl --global`` for the all-users
      unit-file scope. A ``machine`` adds ``--machine=<machine>`` (or ``--machine=<user>@<machine>`` when a ``user_name`` is also given);
      a lone ``user_name`` targets that user's session on the local host via ``--machine=<user>@.host``. The
      machine/user values are interpolated verbatim.

    Args:
        user_mode (bool, optional): The ``user_mode`` parameter. Defaults to False.
        machine (str | None, optional): The ``machine`` parameter. Defaults to None.
        user_name (str | None, optional): The ``user_name`` parameter. Defaults to None.
        global_scope (bool, optional): The ``global_scope`` parameter. Defaults to False.
    """
    _validate_global_scope(
        global_scope, user_mode=user_mode, machine=machine, user_name=user_name
    )
    if global_scope:
        cmd = "systemctl --global"
    else:
        cmd = "systemctl --user" if user_mode else "systemctl"
    if machine is not None:
        if user_name is not None:
            cmd += f" --machine={user_name}@{machine}"
        else:
            cmd += f" --machine={machine}"
    elif user_name is not None:
        cmd += f" --machine={user_name}@.host"
    return cmd


# The unit-name validation regex: a name prefix of ASCII
# letters, digits, ``: - _ . \ @`` then a dot and a recognised unit suffix.
# ``SystemdStatus``/``SystemdEnabled`` validate each ``Id=`` value against it
# so a stray line never becomes a unit key.
_UNIT_NAME_RE = re.compile(
    r"[a-zA-Z0-9\:\-\_\.\\\@]+\."
    r"(?:service|socket|device|mount|automount|swap|target|path|timer|slice|scope)"
)

#: The curated ``systemctl show`` properties ``SystemdUnitProperties`` asks
#: for -- the identity, load/active/sub states, boot setting, the unit file
#: path and the main PID. A fixed, useful subset rather than the hundreds of
#: properties a bare ``systemctl show`` dumps; the values stay raw strings.
_UNIT_PROPERTIES = (
    "Id",
    "Description",
    "LoadState",
    "ActiveState",
    "SubState",
    "UnitFileState",
    "FragmentPath",
    "MainPID",
)

#: The dependency properties ``SystemdDependencies`` reads. Each value is a
#: whitespace-separated list of unit names systemd prints for the property.
_DEPENDENCY_PROPERTIES = ("Requires", "Wants", "After", "Before", "Conflicts")

#: The unit-file load roots, in systemd's search-path precedence order (the
#: highest-precedence root first). ``SystemdNeedDaemonReload`` stats these to
#: find a unit file the running manager has never seen -- an override in
#: ``/etc/systemd/system`` shadowing the packaged fragment in
#: ``/usr/lib/systemd/system``. The list mirrors what ``systemd-path`` prints
#: for admin and package unit files, without the ``system.control``,
#: ``transient`` and ``generator`` directories: a unit loaded from one of those
#: has no on-disk override to miss, so leaving them out can only under-report
#: a pending reload, never invent one. The paths are spelled literally under
#: ``/usr`` because that is the ``FragmentPath`` a merged-usr host reports --
#: adding the ``/lib/systemd/system`` alias would stat the same file twice and
#: make the loaded path look outranked by itself.
_UNIT_LOAD_ROOTS = (
    "/etc/systemd/system",
    "/run/systemd/system",
    "/usr/local/lib/systemd/system",
    "/usr/lib/systemd/system",
)

#: The same precedence list for a ``systemctl --user`` manager, restricted to
#: the system-wide user-unit roots. The login user's own ``$HOME`` roots are
#: deliberately absent: the scan runs as the connecting user, and a fact read
#: has no business walking a home directory it does not manage.
_USER_UNIT_LOAD_ROOTS = (
    "/etc/systemd/user",
    "/run/systemd/user",
    "/usr/local/share/systemd/user",
    "/usr/share/systemd/user",
    "/usr/local/lib/systemd/user",
    "/usr/lib/systemd/user",
)

#: The line prefixes the combined reload report prints for an on-disk unit
#: file and for an on-disk drop-in; every other line is a ``systemctl show``
#: property.
_UNIT_LINE = "unit "
_DROPIN_LINE = "dropin "


class _ReloadReport(TypedDict):
    """The parsed [`SystemdNeedDaemonReload`][reemote.modules.systemd.systemd.SystemdNeedDaemonReload] report -- internal, testable.

    ``stale`` is the ``NeedDaemonReload`` property (the fragment systemd loaded changed on disk);
      ``fragment``/``loaded_dropins`` are what the manager has loaded (``FragmentPath``/``DropInPaths``, empty for a unit
      it never loaded); ``units``/``disk_dropins`` are what the load roots hold now, the fragments
      in precedence order. ``pending`` turns the five into the verdict.

    Attributes:
        stale (bool): ``stale`` field value.
        fragment (str): ``fragment`` field value.
        loaded_dropins (list[str]): The loaded dropins value.
        units (list[str]): ``units`` field value.
        disk_dropins (list[str]): The disk dropins value.
    """

    stale: bool
    fragment: str
    loaded_dropins: list[str]
    units: list[str]
    disk_dropins: list[str]


def _load_root_scan(user_mode: bool = False) -> str:
    """The shell that lists a unit's files as they sit on disk.

    Prints a ``unit <path>`` line for ``<root>/<unit>`` and a ``dropin <path>`` line for every ``<root>/<unit>.d/*.conf``, root by
      root in precedence order, so the first ``unit`` line is the file a ``daemon-reload`` would
      load. The unit name rides the ``$u`` the caller assigns (this renders the loop
      only), so a name with a metacharacter stays data rather than shell. Each entry is
      tested with ``-f``/``-L`` so a missing directory, an unexpanded glob and a
      ``/dev/null`` mask all behave, and the script ends in ``true`` so the read never exits
      non-zero.

    Args:
        user_mode (bool, optional): The ``user_mode`` parameter. Defaults to False.
    """
    roots = _USER_UNIT_LOAD_ROOTS if user_mode else _UNIT_LOAD_ROOTS
    root_list = " ".join(shlex.quote(root) for root in roots)
    return (
        f'for d in {root_list}; do f="$d/$u"; '
        f'{{ [ -f "$f" ] || [ -L "$f" ]; }} && printf "{_UNIT_LINE}%s\\n" "$f"; '
        f'for c in "$d/$u.d/"*.conf; do [ -f "$c" ] '
        f'&& printf "{_DROPIN_LINE}%s\\n" "$c"; done; done; true'
    )


# ``systemctl --version``'s first line: ``systemd 255 (255.4-1ubuntu8.6)`` --
# the upstream integer version and the distribution release in parentheses.
_SYSTEMD_VERSION_RE = re.compile(r"systemd (\d+) \((.*)\)")


# --- Facts -------------------------------------------------------------------


class SystemdServiceState:
    """A unit's systemd ``ActiveState`` (``active``, ``inactive``, ...), or None.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `service` | `str` | Name of the systemd unit to query; a bare name without a unit suffix gets `.service` appended. | <em>required</em> |
    | `user_mode` | `bool` | Query the per-user systemd manager (`systemctl --user`) instead of the system manager. | `False` |
    | `machine` | <code>str &#124; None</code> | Optional remote hostname passed as `--machine=<machine>`; with `user_name` it becomes `--machine=<user>@<machine>`. | `None` |
    | `user_name` | <code>str &#124; None</code> | Optional user passed as `--machine=<user>@<machine>`, or `--machine=<user>@.host` when `machine` is `None`. | `None` |

    **Commands:**

    ```bash
    systemctl show -p ActiveState --value <unit>
    ```

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``None`` means systemd reported nothing for the unit (``systemctl`` is missing or
          failed); an unknown unit reports ``inactive``, as systemd does. The value is the
          raw state string so a predicate (``is_active`` or ``is_inactive``) can decide what counts as
          "ready" -- ``activating`` is deliberately not ``active``, which is exactly what [`server.wait_service`][reemote.modules.server.server.wait_service]
          waits through. The scope flags (``user_mode``/``machine``/``user_name``) select which systemd
          manager to query; the SimulatedHost seam keeps a single system-scope ``services``
          store, so a simulated read ignores them (a documented approximation -- the
          real transport renders them faithfully).

        Transport uses ``run_shell`` transport.
    """

    # ``None`` means systemd reported nothing for the unit (``systemctl`` is
    # missing or failed); an unknown unit reports ``inactive``, as systemd
    # does. The value is the raw state string so a predicate (``is_active``
    # or ``is_inactive``)
    # can decide what counts as "ready" -- ``activating`` is deliberately not
    # ``active``, which is exactly what ``server.wait_service`` waits through.
    # The scope flags (``user_mode``/``machine``/``user_name``) select which
    # systemd manager to query; the SimulatedHost seam keeps a single
    # system-scope ``services`` store, so a simulated read ignores them (a
    # documented approximation -- the real transport renders them faithfully).

    @classmethod
    def command(
        cls,
        service: str,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
    ) -> str:
        """The ``systemctl show`` command for a unit's ``ActiveState``.

        """
        unit = unit_name(service)
        base = _systemctl_cmd(user_mode, machine, user_name)
        return f"{base} show -p ActiveState --value {shlex.quote(unit)}"

    @classmethod
    async def process(
        cls,
        host: Host,
        service: str,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
    ) -> str | None:
        unit = unit_name(service)
        services = getattr(host, "services", None)
        if services is not None:
            # SimulatedHost seam: read the in-memory state directly.
            return services.get(unit)
        # Real transport: `systemctl show` over asyncssh. A failure exits
        # non-zero with empty stdout (check is off in run_shell), which maps
        # to None just like the simulated absent-unit case.
        stdout = await host.run_shell(cls.command(service, user_mode, machine, user_name))
        return stdout.strip() or None


class SystemdServiceEnabled:
    """Whether a unit is enabled on boot.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `service` | `str` | Name of the systemd unit to query; a bare name without a unit suffix gets `.service` appended. | <em>required</em> |
    | `user_mode` | `bool` | Query the per-user systemd manager (`systemctl --user`) instead of the system manager. | `False` |
    | `machine` | <code>str &#124; None</code> | Optional remote hostname passed as `--machine=<machine>`; with `user_name` it becomes `--machine=<user>@<machine>`. | `None` |
    | `user_name` | <code>str &#124; None</code> | Optional user passed as `--machine=<user>@<machine>`, or `--machine=<user>@.host` when `machine` is `None`. | `None` |
    | `global_scope` | `bool` | Query the all-users unit-file scope (`systemctl --global`) instead of a running manager; cannot be combined with `user_mode`, `machine` or `user_name`. | `False` |

    **Commands:**

    ```bash
    systemctl show -p UnitFileState --value <unit>
    systemctl --global is-enabled <unit>
    ```

    **Returns:**

    ``bool``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The unit's ``UnitFileState`` is read and ``enabled``, ``static`` or ``indirect`` count as enabled;
          anything else (``disabled``, ``masked``, an empty answer) does not. ``indirect`` is a unit
          enabled through another unit's ``Also=`` symlinks (e.g. socket-activated ``incus.service``
          whose ``incus.socket`` is enabled): ``systemctl is-enabled`` exits 0 on it and ``systemctl enable`` cannot move it
          to plain ``enabled``, so treating it as disabled would re-plan ``enable`` on every
          run. : ``UnitFileState`` values that count as enabled.

        Transport uses ``run_shell`` transport.
    """

    # The unit's ``UnitFileState`` is read and ``enabled``, ``static`` or
    # ``indirect`` count as enabled; anything else (``disabled``, ``masked``,
    # an empty answer) does not. ``indirect`` is a unit enabled through another
    # unit's ``Also=`` symlinks (e.g. socket-activated ``incus.service`` whose
    # ``incus.socket`` is enabled): ``systemctl is-enabled`` exits 0 on it and
    # ``systemctl enable`` cannot move it to plain ``enabled``, so treating it
    # as disabled would re-plan ``enable`` on every run.

    #: ``UnitFileState`` values that count as enabled.
    ENABLED_STATES = ("enabled", "static", "indirect")

    @classmethod
    def command(
        cls,
        service: str,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
        global_scope: bool = False,
    ) -> str:
        """The unit-file state command in the requested scope.

        """
        unit = unit_name(service)
        if global_scope:
            _validate_global_scope(
                global_scope,
                user_mode=user_mode,
                machine=machine,
                user_name=user_name,
            )
            return f"systemctl --global is-enabled {shlex.quote(unit)}"
        base = _systemctl_cmd(user_mode, machine, user_name)
        return f"{base} show -p UnitFileState --value {shlex.quote(unit)}"

    @classmethod
    async def process(
        cls,
        host: Host,
        service: str,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
        global_scope: bool = False,
    ) -> bool:
        _validate_global_scope(
            global_scope, user_mode=user_mode, machine=machine, user_name=user_name
        )
        unit = unit_name(service)
        enabled_services = getattr(host, "enabled_services", None)
        if enabled_services is not None:
            # SimulatedHost seam: read the in-memory state directly.
            return unit in enabled_services
        # Real transport: `systemctl show` over asyncssh; a failure's empty
        # stdout maps to False.
        stdout = await host.run_shell(
            cls.command(service, user_mode, machine, user_name, global_scope)
        )
        return stdout.strip() in cls.ENABLED_STATES


class SystemdNeedDaemonReload:
    """Whether a ``daemon-reload`` is pending for a unit.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `unit` | `str` | Name of the systemd unit to query; a bare name without a unit suffix gets `.service` appended. | <em>required</em> |
    | `user_mode` | `bool` | Query the per-user systemd manager (`systemctl --user`) instead of the system manager. | `False` |
    | `machine` | <code>str &#124; None</code> | Optional remote hostname passed as `--machine=<machine>`; with `user_name` it becomes `--machine=<user>@<machine>`. | `None` |
    | `user_name` | <code>str &#124; None</code> | Optional user passed as `--machine=<user>@<machine>`, or `--machine=<user>@.host` when `machine` is `None`. | `None` |

    Two states make one pending: the fragment systemd loaded has **changed** on disk
      (``NeedDaemonReload=yes``), or a **newly added** unit file or drop-in now shadows what it loaded (a
      ``/etc/systemd/system`` override of a unit still running the packaged ``/usr/lib`` fragment). The
      property answers only the first, so the read pairs it with a stat of the load
      roots and compares that against ``FragmentPath``/``DropInPaths``.

    **Commands:**

    ```bash
    systemctl show <unit> -p NeedDaemonReload -p FragmentPath -p DropInPaths
    for d in <load root>; do test <d>/<unit> and <d>/<unit>.d/*.conf; done
    ```

    **Returns:**

    ``bool``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        systemd caches each unit's parsed fragment and ``daemon-reload`` is the only verb that
          re-reads it. Three on-disk situations, two of them pending:
        * an **edited** fragment -- the file systemd loaded, at the path it loaded it
          from, changed on disk -- is what ``NeedDaemonReload`` reports, the staleness half; * a
          **newly shadowing** override is not reported: the loaded fragment is
          untouched, so the property says ``no`` while a higher-precedence file in the
          search path is still unknown to the manager. Only ``daemon-reload`` re-resolves the
          search path, so a bare ``restart`` keeps running the packaged ``ExecStart`` while the
          deploy reports the change applied. The load-root scan covers this half: a
          ``<root>/<unit>`` file ahead of the loaded ``FragmentPath``, or a ``<unit>.d/*.conf`` missing from ``DropInPaths``,
          is pending; * a **fresh** unit name (no ``FragmentPath`` at all) is not pending --
          systemd loads the new file lazily on ``start``/``enable``, so the reload would be
          noise. Both file halves therefore need a unit the manager has already loaded.
        The converged answer stays ``no``: after the reload the loaded fragment is
          the highest-precedence file on disk and every drop-in on disk is loaded, so a
          handler request can carry ``daemon_reload=True`` without breaking idempotence. The three
          properties and the scan ride one shell because the verdict needs them
          together; ``parse`` and ``pending`` stay pure so both halves are testable without a host. A bare name is normalized with ``unit_name``.

        Transport uses ``run_shell`` transport.
    """

    # systemd caches each unit's parsed fragment and ``daemon-reload`` is the
    # only verb that re-reads it. Three on-disk situations, two of them
    # pending (issue #75):
    #
    # * an **edited** fragment -- the file systemd loaded, at the path it
    #   loaded it from, changed on disk -- is what ``NeedDaemonReload``
    #   reports, the staleness half;
    # * a **newly shadowing** override is not reported: the loaded fragment is
    #   untouched, so the property says ``no`` while a higher-precedence file
    #   in the search path is still unknown to the manager. Only
    #   ``daemon-reload`` re-resolves the search path, so a bare ``restart``
    #   keeps running the packaged ``ExecStart`` while the deploy reports the
    #   change applied. The load-root scan covers this half: a ``<root>/<unit>``
    #   file ahead of the loaded ``FragmentPath``, or a ``<unit>.d/*.conf``
    #   missing from ``DropInPaths``, is pending;
    # * a **fresh** unit name (no ``FragmentPath`` at all) is not pending --
    #   systemd loads the new file lazily on ``start``/``enable``, so the
    #   reload would be noise. Both file halves therefore need a unit the
    #   manager has already loaded.
    #
    # The converged answer stays ``no``: after the reload the loaded fragment
    # is the highest-precedence file on disk and every drop-in on disk is
    # loaded, so a handler request can carry ``daemon_reload=True`` without
    # breaking idempotence (issue #50). The three properties and the scan ride
    # one shell because the verdict needs them together; ``parse`` and
    # ``pending`` stay pure so both halves are testable without a host. A bare
    # name is normalized with ``unit_name``.
    #
    # SimulatedHost seam: the host builds the same report from its own model
    # (``systemd_reload_report``) -- ``systemd_reload_pending`` for staleness,
    # ``systemd_loaded_fragments``/``systemd_loaded_dropins`` for what the
    # manager loaded, and the installed-file stores for what is on disk -- so
    # the shadow case is decided by this class's own ``pending`` offline and
    # not by a simulation shortcut. The scope flags are ignored by the single
    # system-scope store -- a documented approximation; the real transport
    # renders them faithfully.

    @classmethod
    def command(
        cls,
        unit: str,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
    ) -> str:
        """The combined ``systemctl show`` and load-root probe for one unit.

        With no ``machine``/``user_name`` the shell assigns ``$u`` once and runs the property read
          followed by ``_load_root_scan``; with either scope flag only the property read runs, since the
          scan would stat the wrong filesystem.
        """
        base = _systemctl_cmd(user_mode, machine, user_name)
        quoted = shlex.quote(unit_name(unit))
        properties = (
            f'{base} show "$u" -p NeedDaemonReload -p FragmentPath -p DropInPaths'
        )
        if machine is not None or user_name is not None:
            return f"u={quoted}; {properties}"
        return f"u={quoted}; {properties}; {_load_root_scan(user_mode)}"

    @classmethod
    def parse(cls, output: Iterable[str]) -> _ReloadReport:
        """Split one report into its five parts (pure/testable).

        ``unit``/``dropin``-prefixed lines are the on-disk files, kept in the order the shell
          printed them (precedence order for the fragments); every other line is a ``systemctl show``
          ``Key=Value`` property, read by key because ``systemctl`` does not preserve the requested
          order. ``DropInPaths`` is one whitespace-separated line. An empty or absent property reads
          as not-stale/no-fragment/no-drop-ins, which is what ``systemctl`` prints for a unit it
          cannot load.
        """
        stale = False
        fragment = ""
        loaded_dropins: list[str] = []
        units: list[str] = []
        disk_dropins: list[str] = []
        for line in output:
            line = line.strip()
            if line.startswith(_UNIT_LINE):
                units.append(line[len(_UNIT_LINE) :])
            elif line.startswith(_DROPIN_LINE):
                disk_dropins.append(line[len(_DROPIN_LINE) :])
            elif line.startswith("NeedDaemonReload="):
                stale = line.partition("=")[2] == "yes"
            elif line.startswith("FragmentPath="):
                fragment = line.partition("=")[2]
            elif line.startswith("DropInPaths="):
                loaded_dropins = line.partition("=")[2].split()
        return {
            "stale": stale,
            "fragment": fragment,
            "loaded_dropins": loaded_dropins,
            "units": units,
            "disk_dropins": disk_dropins,
        }

    @classmethod
    def pending(cls, report: _ReloadReport) -> bool:
        """The verdict for one report (pure/testable).

        Stale, or -- only for a unit the manager has already loaded, so a fresh unit name
          stays a no-op -- a fragment on disk that outranks the loaded one, or a drop-in on
          disk systemd never loaded. A fragment loaded from a root outside the scan (a
          generated or transient unit) cannot be outranked: the loaded path never appears
          among the candidates, so the answer stays ``no`` rather than guessing.
        """
        if report["stale"]:
            return True
        fragment = report["fragment"]
        if not fragment:
            return False
        units = report["units"]
        if units and units[0] != fragment and fragment in units:
            return True
        return bool(set(report["disk_dropins"]) - set(report["loaded_dropins"]))

    @classmethod
    async def process(
        cls,
        host: Host,
        unit: str,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
    ) -> bool:
        report = getattr(host, "systemd_reload_report", None)
        if report is not None:
            # SimulatedHost seam: the host models the loaded state and the
            # files on disk; the verdict is this class's own.
            return cls.pending(report(unit_name(unit), user_mode))
        # Real transport: one unprivileged shell over asyncssh. A failure (or
        # a missing systemctl) prints nothing, which parses as not pending.
        stdout = await host.run_shell(cls.command(unit, user_mode, machine, user_name))
        return cls.pending(cls.parse(stdout.splitlines()))


class SystemdStatus:
    """Whether each systemd unit is active, as a dict of unit name -> bool.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `user_mode` | `bool` | Query the per-user systemd manager (`systemctl --user`) instead of the system manager. | `False` |
    | `machine` | <code>str &#124; None</code> | Optional remote hostname passed as `--machine=<machine>`; with `user_name` it becomes `--machine=<user>@<machine>`. | `None` |
    | `user_name` | <code>str &#124; None</code> | Optional user passed as `--machine=<user>@<machine>`, or `--machine=<user>@.host` when `machine` is `None`. | `None` |
    | `services` | <code>str &#124; list[str] &#124; tuple[str, ...] &#124; None</code> | Unit name, or a list or tuple of unit names, to query; `None` queries all units with the `'*'` glob. | `None` |

    **Commands:**

    ```bash
    systemctl show --all --property Id --property SubState '*'
    ```

    **Returns:**

    ``dict[str, bool]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``systemctl show --all`` prints ``Id=<unit>`` / ``SubState=<state>`` pairs (blank-line separated), and a unit
          reads True when its SubState is one of ``state_values`` (``running``, ``waiting``, ``exited``,
          ``listening``, ``mounted``, ``active``, ``plugged``) -- so a oneshot service that ``exited``
          cleanly counts as active, while ``dead``/``failed`` do not. Each ``Id`` value
          is validated against ``_UNIT_NAME_RE``; a line with no ``=`` resets the current
          unit, so a stray banner can never be paired with the next unit's state.
        The ``services`` argument narrows the query (a name, a list of names, or None for
          the ``'*'`` glob); ``user_mode`` wraps the command in ``( ... 2>/dev/null || true )`` so a not-yet-available
          user manager bus does not fail the prepare phase. The ``machine``/``user_name`` scope
          flags render exactly as the ``_systemctl_cmd`` helper does.
        SimulatedHost seam note: the ``services`` field stores each unit's raw ``ActiveState``
          string (the [`SystemdServiceState`][reemote.modules.systemd.systemd.SystemdServiceState] shape), and this fact projects it to the active bool
          (``ActiveState == "active"``). That is a documented simulation approximation -- the real transport
          parses the richer ``SubState`` faithfully, so an ``exited`` oneshot reads True over
          SSH but a simulated ``inactive`` reads False. The projection ignores the scope
          flags (one system-scope store). : ``SubState`` values that count as active.

        Transport uses ``run_shell`` transport. ``parse`` works by matching rows with ``_UNIT_NAME_RE``.
    """

    # ``systemctl show --all`` prints ``Id=<unit>`` / ``SubState=<state>``
    # pairs (blank-line separated),
    # and a unit reads True when its SubState is one of ``state_values``
    # (``running``, ``waiting``, ``exited``, ``listening``, ``mounted``,
    # ``active``, ``plugged``) -- so a oneshot service that ``exited`` cleanly
    # counts as active, while ``dead``/``failed`` do not. Each ``Id`` value is
    # validated against ``_UNIT_NAME_RE``; a line with no ``=`` resets the
    # current unit, so a stray
    # banner can never be paired with the next unit's state.
    #
    # The ``services`` argument narrows the query (a name, a list of names, or
    # None for the ``'*'`` glob); ``user_mode`` wraps the command in
    # ``( ... 2>/dev/null || true )`` so a not-yet-available user manager bus
    # does not fail the prepare phase. The ``machine``/``user_name`` scope
    # flags render exactly as the ``_systemctl_cmd`` helper does.
    #
    # SimulatedHost seam note: the ``services`` field stores each unit's raw
    # ``ActiveState`` string (the ``SystemdServiceState`` shape), and this fact
    # projects it to the active bool (``ActiveState == "active"``). That is a
    # documented simulation approximation -- the real transport parses the
    # richer ``SubState`` faithfully, so an ``exited`` oneshot reads True over
    # SSH but a simulated ``inactive`` reads False. The projection ignores the
    # scope flags (one system-scope store).

    #: ``SubState`` values that count as active.
    state_key = "SubState"
    state_values = (
        "running",
        "waiting",
        "exited",
        "listening",
        "mounted",
        "active",
        "plugged",
    )

    @classmethod
    def command(
        cls,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
        services: str | list[str] | tuple[str, ...] | None = None,
    ) -> str:
        """The ``systemctl show --all`` command for the active-state probe.

        """
        base = _systemctl_cmd(user_mode, machine, user_name)
        if services is None:
            patterns = [shlex.quote("*")]
        elif isinstance(services, str):
            patterns = [shlex.quote(services)]
        else:
            patterns = [shlex.quote(s) for s in services]
        cmd = (
            f"{base} show --all --property Id --property {cls.state_key} "
            + " ".join(patterns)
        )
        if user_mode:
            return f"( {cmd} 2>/dev/null || true )"
        return cmd

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, bool]:
        """Parse ``systemctl show`` Id/state pairs into unit -> bool. Pure/testable.

        An ``Id=`` line whose value matches the unit-name regex starts a new unit; a
          ``<state_key>=`` line records its bool. A line with no ``=`` resets the current unit so a
          stray line cannot be mispaired.
        """
        services: dict[str, bool] = {}
        current_unit: str | None = None
        for line in output:
            key, sep, value = line.strip().partition("=")
            if not sep:
                current_unit = None
                continue
            if key == "Id" and _UNIT_NAME_RE.match(value):
                current_unit = value
                continue
            if key == cls.state_key and current_unit:
                services[current_unit] = value in cls.state_values
        return services

    @classmethod
    async def process(
        cls,
        host: Host,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
        services: str | list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, bool]:
        state = getattr(host, "services", None)
        if state is not None:
            # SimulatedHost seam: project the raw ActiveState store to bools.
            return {unit: active == "active" for unit, active in state.items()}
        # Real transport: `systemctl show --all` over asyncssh.
        stdout = await host.run_shell(cls.command(user_mode, machine, user_name, services))
        return cls.parse(stdout.splitlines())


class SystemdEnabled(SystemdStatus):
    """Whether each systemd unit is enabled on boot, as a dict of unit -> bool.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `user_mode` | `bool` | Query the per-user systemd manager (`systemctl --user`) instead of the system manager. | `False` |
    | `machine` | <code>str &#124; None</code> | Optional remote hostname passed as `--machine=<machine>`; with `user_name` it becomes `--machine=<user>@<machine>`. | `None` |
    | `user_name` | <code>str &#124; None</code> | Optional user passed as `--machine=<user>@<machine>`, or `--machine=<user>@.host` when `machine` is `None`. | `None` |
    | `services` | <code>str &#124; list[str] &#124; tuple[str, ...] &#124; None</code> | Unit name, or a list or tuple of unit names, to query; `None` queries all units with the `'*'` glob. | `None` |

    **Commands:**

    ```bash
    systemctl show --all --property Id --property UnitFileState '*'
    ```

    **Returns:**

    ``dict[str, bool]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        A subclass of [`SystemdStatus`][reemote.modules.systemd.systemd.SystemdStatus] flipping only ``state_key`` to ``UnitFileState`` and ``state_values`` to
          (``enabled``, ``static``) -- a ``static`` unit has no [Install] section but is still
          pulled in by its dependents, so it counts as enabled. ``command``/``parse`` are
          inherited verbatim.
        SimulatedHost seam note: the ``enabled_services`` set holds the unit names enabled on boot;
          this fact projects membership over the union of that set and the ``services``
          store's keys (the simulated universe of known units), a documented
          approximation of the real ``UnitFileState`` parse. The scope flags are ignored by the
          projection.

        Transport uses ``run_shell`` transport. ``parse`` works by deduplicating entries.
    """

    # A subclass of ``SystemdStatus`` flipping only ``state_key`` to
    # ``UnitFileState`` and ``state_values`` to (``enabled``, ``static``) -- a
    # ``static`` unit has no
    # [Install] section but is still pulled in by its dependents, so it
    # counts as enabled. ``command``/``parse`` are inherited verbatim.
    #
    # SimulatedHost seam note: the ``enabled_services`` set holds the unit
    # names enabled on boot; this fact projects membership over the union of
    # that set and the ``services`` store's keys (the simulated universe of
    # known units), a documented approximation of the real ``UnitFileState``
    # parse. The scope flags are ignored by the projection.

    state_key = "UnitFileState"
    state_values = ("enabled", "static")

    @classmethod
    async def process(
        cls,
        host: Host,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
        services: str | list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, bool]:
        enabled = getattr(host, "enabled_services", None)
        if enabled is not None:
            # SimulatedHost seam: project membership over the known units.
            known = getattr(host, "services", None) or {}
            units = set(known) | set(enabled)
            return {unit: unit in enabled for unit in units}
        # Real transport: `systemctl show --all` over asyncssh.
        stdout = await host.run_shell(cls.command(user_mode, machine, user_name, services))
        return cls.parse(stdout.splitlines())


class SystemdUnitProperties:
    """A unit's curated ``systemctl show`` properties, as raw strings.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `unit` | `str` | Name of the systemd unit to query; a bare name without a unit suffix gets `.service` appended. | <em>required</em> |
    | `user_mode` | `bool` | Query the per-user systemd manager (`systemctl --user`) instead of the system manager. | `False` |
    | `machine` | <code>str &#124; None</code> | Optional remote hostname passed as `--machine=<machine>`; with `user_name` it becomes `--machine=<user>@<machine>`. | `None` |
    | `user_name` | <code>str &#124; None</code> | Optional user passed as `--machine=<user>@<machine>`, or `--machine=<user>@.host` when `machine` is `None`. | `None` |

    **Commands:**

    ```bash
    systemctl show <unit> --property=Id,Description,LoadState,ActiveState,SubState,UnitFileState,FragmentPath,MainPID
    ```

    **Returns:**

    ``dict[str, str]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``systemctl show`` is preferred over parsing ``systemctl status`` text: it prints stable ``Key=Value``
          lines. Every value stays the raw string systemd printed (``MainPID`` is ``"0"``
          for a stopped unit, not an int) -- the dict keeps plain string keys because
          the property set is a fixed tool vocabulary, the agreed dynamic-key exception
          to the "facts return TypedDicts" rule (like ``CpuInfo``). A bare name is
          normalized with ``unit_name``.
        SimulatedHost seam: ``systemd_unit_properties`` maps a full unit name to its property dict; an
          absent unit reads as {} (the real command prints nothing for a unit systemd
          cannot load). The scope flags are ignored by the single system-scope store --
          a documented simulation approximation; the real transport renders them
          faithfully.

        Transport uses ``run_shell`` transport.
    """

    # A reemote original: where ``SystemdServiceState`` reads one property,
    # this reads a curated, useful subset (``_UNIT_PROPERTIES``) so a caller
    # can see a unit's description, load/active/sub states, boot setting,
    # fragment path and main PID in one shot. ``systemctl show`` is preferred
    # over parsing ``systemctl status`` text: it prints stable ``Key=Value``
    # lines. Every value stays the raw string systemd printed (``MainPID`` is
    # ``"0"`` for a stopped unit, not an int) -- the dict keeps plain string
    # keys because the property set is a fixed tool vocabulary, the agreed
    # dynamic-key exception to the "facts return TypedDicts" rule (like
    # ``CpuInfo``). A bare name is normalized with ``unit_name``.
    #
    # SimulatedHost seam: ``systemd_unit_properties`` maps a full unit name to
    # its property dict; an absent unit reads as {} (the real command prints
    # nothing for a unit systemd cannot load). The scope flags are ignored by
    # the single system-scope store -- a documented simulation approximation;
    # the real transport renders them faithfully.

    @classmethod
    def command(
        cls,
        unit: str,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
    ) -> str:
        """The ``systemctl show`` command for a unit's curated properties.

        """
        base = _systemctl_cmd(user_mode, machine, user_name)
        props = ",".join(_UNIT_PROPERTIES)
        return f"{base} show {shlex.quote(unit_name(unit))} --property={props}"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, str]:
        """Parse ``Key=Value`` property lines into a raw dict. Pure/testable.

        Each line splits on the first ``=``; a line without one is skipped. Empty output
          (a unit systemd cannot load) reads as {}.
        """
        properties: dict[str, str] = {}
        for line in output:
            key, sep, value = line.strip().partition("=")
            if sep:
                properties[key] = value
        return properties

    @classmethod
    async def process(
        cls,
        host: Host,
        unit: str,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
    ) -> dict[str, str]:
        state = getattr(host, "systemd_unit_properties", None)
        if state is not None:
            # SimulatedHost seam: copy the unit's property dict so callers
            # never mutate the simulated state.
            return dict(state.get(unit_name(unit), {}))
        # Real transport: `systemctl show` over asyncssh.
        stdout = await host.run_shell(cls.command(unit, user_mode, machine, user_name))
        return cls.parse(stdout.splitlines())


class SystemdUnitStatus:
    """A unit's full ``systemctl show`` status, as raw property strings.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `unit` | `str` | Name of the systemd unit to query; a bare name without a unit suffix gets `.service` appended. | <em>required</em> |
    | `user_mode` | `bool` | Query the per-user systemd manager (`systemctl --user`) instead of the system manager. | `False` |
    | `machine` | <code>str &#124; None</code> | Optional remote hostname passed as `--machine=<machine>`; with `user_name` it becomes `--machine=<user>@<machine>`. | `None` |
    | `user_name` | <code>str &#124; None</code> | Optional user passed as `--machine=<user>@<machine>`, or `--machine=<user>@.host` when `machine` is `None`. | `None` |

    Unlike [``SystemdUnitProperties``][reemote.modules.systemd.systemd.SystemdUnitProperties], which requests a curated subset, this reads every property systemd
      exposes for one unit. Values stay raw strings; multiline ``Exec*`` values are
      preserved with embedded newlines.

    **Commands:**

    ```bash
    systemctl show <unit>
    ```

    **Returns:**

    ``dict[str, str]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        A companion to [`SystemdUnitProperties`][reemote.modules.systemd.systemd.SystemdUnitProperties] rather than a reshape of it: existing callers keep the
          curated map while callers that need Ansible's full ``status`` return can read
          every property in one command. A bare name is normalized with ``unit_name``.
        SimulatedHost seam: ``systemd_unit_status`` maps a full unit name to its complete property
          dict; an absent unit reads as {}. The read copies the dict. Scope flags are
          ignored by the single simulated store.

        Transport uses ``run_shell`` transport.
    """

    # A companion to ``SystemdUnitProperties`` rather than a reshape of it:
    # existing callers keep the curated map while callers that need Ansible's
    # full ``status`` return can read every property in one command. A bare name
    # is normalized with ``unit_name``.
    #
    # SimulatedHost seam: ``systemd_unit_status`` maps a full unit name to its
    # complete property dict; an absent unit reads as {}. The read copies the
    # dict. Scope flags are ignored by the single simulated store.

    @classmethod
    def command(
        cls,
        unit: str,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
    ) -> str:
        """The ``systemctl show`` command for a unit's complete status.

        """
        base = _systemctl_cmd(user_mode, machine, user_name)
        return f"{base} show {shlex.quote(unit_name(unit))}"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, str]:
        """Parse full ``systemctl show`` output, including multiline ``Exec*``.

        ``Exec*`` properties may span lines inside ``{ ... }``. Only those keys continue onto
          following lines, so an ordinary description that merely starts with ``{`` cannot
          swallow the rest of the status map.
        """
        properties: dict[str, str] = {}
        current_key: str | None = None
        continuation: list[str] = []
        for line in output:
            if current_key is not None:
                continuation.append(line)
                if line.rstrip().endswith("}"):
                    properties[current_key] = "\n".join(continuation).strip()
                    current_key = None
                    continuation = []
                continue

            key, sep, value = line.partition("=")
            if not sep:
                continue
            if key.startswith("Exec") and value.lstrip().startswith("{"):
                if value.rstrip().endswith("}"):
                    properties[key] = value.strip()
                else:
                    current_key = key
                    continuation = [value]
            else:
                properties[key] = value.strip()
        return properties

    @classmethod
    async def process(
        cls,
        host: Host,
        unit: str,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
    ) -> dict[str, str]:
        state = getattr(host, "systemd_unit_status", None)
        if state is not None:
            # SimulatedHost seam: copy the complete property dict.
            return dict(state.get(unit_name(unit), {}))
        stdout = await host.run_shell(cls.command(unit, user_mode, machine, user_name))
        return cls.parse(stdout.splitlines())


class SystemdFailedUnit(TypedDict):
    """``SystemdFailedUnit`` response fields.

    Returned by [`SystemdFailedUnits`][reemote.modules.systemd.systemd.SystemdFailedUnits].

    Attributes:
        unit (str): The failed unit's full name (e.g. ``httpd.service``).
        load (str): The unit's load state (``loaded``, ``not-found``, ...).
        active (str): The unit's active state (``failed`` for a failed unit).
        sub (str): The unit's sub-state (``failed``, ``dead``, ...).
        description (str): The unit's description, the table's trailing column.

    Note: Implementation details
        One row of ``systemctl --failed`` ([`SystemdFailedUnits`][reemote.modules.systemd.systemd.SystemdFailedUnits]' entry), as a plain dict so equality against a
          literal and ``json.dumps`` both work. Every value stays the raw string the table
          printed.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One row of ``systemctl --failed`` (``SystemdFailedUnits``' entry), as a
    # plain dict so equality against a literal and ``json.dumps`` both work.
    # Every value stays the raw string the table printed.

    unit: str
    load: str
    active: str
    sub: str
    description: str


class SystemdFailedUnits:
    """The failed systemd units, as a list of ``SystemdFailedUnit`` dicts.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `user_mode` | `bool` | Query the per-user systemd manager (`systemctl --user`) instead of the system manager. | `False` |
    | `machine` | <code>str &#124; None</code> | Optional remote hostname passed as `--machine=<machine>`; with `user_name` it becomes `--machine=<user>@<machine>`. | `None` |
    | `user_name` | <code>str &#124; None</code> | Optional user passed as `--machine=<user>@<machine>`, or `--machine=<user>@.host` when `machine` is `None`. | `None` |

    **Commands:**

    ```bash
    systemctl --failed --no-legend --no-pager
    ```

    **Returns:**

    ``list[SystemdFailedUnit]``

    ::: reemote.modules.systemd.systemd.SystemdFailedUnit
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``--no-legend`` drops the header and the footer count, so every non-blank line is a
          row. Each row splits into at most five fields (``split(None, 4)``) so the description
          keeps its internal spaces; a row with fewer than four columns is skipped. A
          healthy host prints nothing and reads as [].
        SimulatedHost seam: ``systemd_failed_units`` holds the already-parsed list of entries; the read
          copies each dict so callers never mutate the simulated state. The scope flags
          are ignored by the single store -- a documented approximation; the real
          transport renders them faithfully.

        Transport uses ``run_shell`` transport.
    """

    # A reemote original: ``systemctl --failed --no-legend --no-pager`` prints
    # one row per failed unit -- ``UNIT LOAD ACTIVE SUB DESCRIPTION`` -- with
    # a leading ``\u25cf`` bullet on the unit name. ``--no-legend`` drops the
    # header and the footer count, so every non-blank line is a row. Each row
    # splits into at most five fields (``split(None, 4)``) so the description
    # keeps its internal spaces; a row with fewer than four columns is
    # skipped. A healthy host prints nothing and reads as [].
    #
    # SimulatedHost seam: ``systemd_failed_units`` holds the already-parsed
    # list of entries; the read copies each dict so callers never mutate the
    # simulated state. The scope flags are ignored by the single store -- a
    # documented approximation; the real transport renders them faithfully.

    @classmethod
    def command(
        cls,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
    ) -> str:
        """The ``systemctl --failed`` command for the failed-unit table.

        """
        base = _systemctl_cmd(user_mode, machine, user_name)
        return f"{base} --failed --no-legend --no-pager"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[SystemdFailedUnit]:
        """Parse ``systemctl --failed`` rows into entry dicts. Pure/testable.

        The leading bullet is stripped, then the row splits into five fields (the
          description keeps its spaces); a short row is skipped.
        """
        units: list[SystemdFailedUnit] = []
        for line in output:
            row = line.strip()
            if not row:
                continue
            if row.startswith("\u25cf"):
                row = row[1:].strip()
            parts = row.split(None, 4)
            if len(parts) < 4:
                continue
            units.append(
                {
                    "unit": parts[0],
                    "load": parts[1],
                    "active": parts[2],
                    "sub": parts[3],
                    "description": parts[4] if len(parts) > 4 else "",
                }
            )
        return units

    @classmethod
    async def process(
        cls,
        host: Host,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
    ) -> list[SystemdFailedUnit]:
        state = getattr(host, "systemd_failed_units", None)
        if state is not None:
            # SimulatedHost seam: copy each entry dict (a TypedDict IS a plain
            # dict at runtime) so callers never mutate the simulated state.
            return [cast("SystemdFailedUnit", dict(entry)) for entry in state]
        # Real transport: `systemctl --failed` over asyncssh.
        stdout = await host.run_shell(cls.command(user_mode, machine, user_name))
        return cls.parse(stdout.splitlines())


class SystemdTimer(TypedDict):
    """``SystemdTimer`` response fields.

    Returned by [`SystemdTimers`][reemote.modules.systemd.systemd.SystemdTimers].

    Attributes:
        active_state (str): The timer's ``ActiveState`` (``active``, ``inactive``).
        unit_file_state (str): The timer's ``UnitFileState`` (``enabled``, ...).
        next_elapse_usec (int | None): The next elapse time in microseconds since
            the epoch, or None when systemd reports ``0``/empty (no next run) or a
            non-integer timestamp string.
        last_trigger_usec (int | None): The last trigger time in microseconds since
            the epoch, or None when the timer has never fired (``0``/empty) or systemd
            renders the property as a date string.

    Note: Implementation details
        One ``*.timer`` unit ([`SystemdTimers`][reemote.modules.systemd.systemd.SystemdTimers]' entry). The two timestamps are the only converted
          values: systemd's ``...USec`` properties are integer microseconds, and
          ``0``/empty means "never"/"not scheduled", mapped to None so a caller can
          test it directly. Some systemd versions render a timestamp property as a
          locale-formatted date string instead of the raw integer; that
          non-machine-readable form maps to None too (never raises).

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One ``*.timer`` unit (``SystemdTimers``' entry). The two timestamps are
    # the only converted values: systemd's ``...USec`` properties are integer
    # microseconds, and ``0``/empty means "never"/"not scheduled", mapped to
    # None so a caller can test it directly. Some systemd versions render a
    # timestamp property as a locale-formatted date string instead of the raw
    # integer; that non-machine-readable form maps to None too (never raises).

    active_state: str
    unit_file_state: str
    next_elapse_usec: int | None
    last_trigger_usec: int | None


class SystemdTimers:
    """The ``*.timer`` units and their schedule, as a dict of unit -> ``SystemdTimer``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `user_mode` | `bool` | Query the per-user systemd manager (`systemctl --user`) instead of the system manager. | `False` |
    | `machine` | <code>str &#124; None</code> | Optional remote hostname passed as `--machine=<machine>`; with `user_name` it becomes `--machine=<user>@<machine>`. | `None` |
    | `user_name` | <code>str &#124; None</code> | Optional user passed as `--machine=<user>@<machine>`, or `--machine=<user>@.host` when `machine` is `None`. | `None` |

    **Commands:**

    ```bash
    systemctl show '*.timer' --property=Id,ActiveState,UnitFileState,NextElapseUSecRealtime,LastTriggerUSec
    ```

    **Returns:**

    ``dict[str, SystemdTimer]``

    ::: reemote.modules.systemd.systemd.SystemdTimer
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``systemctl list-timers`` prints a human-readable table whose
          ``NEXT``/``LEFT`` columns are relative, locale-formatted strings -- fragile to
          parse. This uses the machine-readable ``systemctl show '*.timer'`` instead (a documented
          deviation): it prints blank-line-separated ``Key=Value`` blocks, one per timer, with
          the absolute ``...USec`` microsecond timestamps. A block's ``Id`` keys the entry;
          ``0``/empty timestamps map to None, as does a locale-formatted date string
          some systemd versions print instead of the raw integer (e.g. ``LastTriggerUSec=Sat 2026-11-07 05:52:09 CET``).
        SimulatedHost seam: ``systemd_timers`` maps a timer unit name to its entry dict; the read
          copies each dict. The scope flags are ignored by the single store -- a
          documented approximation.

        Transport uses ``run_shell`` transport.
    """

    # A reemote original. The proposal suggested ``systemctl list-timers``
    # but that prints a human-readable table whose ``NEXT``/``LEFT`` columns
    # are relative, locale-formatted strings -- fragile to parse. This uses
    # the machine-readable ``systemctl show '*.timer'`` instead (a documented
    # deviation): it prints blank-line-separated ``Key=Value`` blocks, one per
    # timer, with the absolute ``...USec`` microsecond timestamps. A block's
    # ``Id`` keys the entry; ``0``/empty timestamps map to None, as does a
    # locale-formatted date string some systemd versions print instead of the
    # raw integer (e.g. ``LastTriggerUSec=Sat 2026-11-07 05:52:09 CET``).
    #
    # SimulatedHost seam: ``systemd_timers`` maps a timer unit name to its
    # entry dict; the read copies each dict. The scope flags are ignored by
    # the single store -- a documented approximation.

    @classmethod
    def command(
        cls,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
    ) -> str:
        """The ``systemctl show '*.timer'`` command for the timer schedule.

        """
        base = _systemctl_cmd(user_mode, machine, user_name)
        props = "Id,ActiveState,UnitFileState,NextElapseUSecRealtime,LastTriggerUSec"
        return f"{base} show {shlex.quote('*.timer')} --property={props}"

    @staticmethod
    def _usec(value: str | None) -> int | None:
        """Convert a ``...USec`` property to an int, or None when it carries none.

        ``0``/empty map to None. Some systemd versions render a timestamp property as a
          locale-formatted date string (e.g. ``LastTriggerUSec=Sat 2026-11-07 05:52:09 CET``) instead of the raw microsecond
          integer; that human-readable form is not machine-readable, so it maps to None too
          rather than raising ``ValueError``.
        """
        if not value or not value.isdigit():
            return None
        return int(value) or None

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, SystemdTimer]:
        """Parse blank-line-separated ``show`` blocks into unit entries. Pure.

        Each block's ``Id`` keys the entry; a block without one is skipped. The two
          ``...USec`` timestamps convert to int (``0``/empty/non-integer -> None).
        """
        timers: dict[str, SystemdTimer] = {}
        block: dict[str, str] = {}

        def flush() -> None:
            unit = block.get("Id")
            if unit:
                timers[unit] = {
                    "active_state": block.get("ActiveState", ""),
                    "unit_file_state": block.get("UnitFileState", ""),
                    "next_elapse_usec": cls._usec(block.get("NextElapseUSecRealtime")),
                    "last_trigger_usec": cls._usec(block.get("LastTriggerUSec")),
                }
            block.clear()

        for line in output:
            stripped = line.strip()
            if not stripped:
                flush()
                continue
            key, sep, value = stripped.partition("=")
            if sep:
                block[key] = value
        flush()
        return timers

    @classmethod
    async def process(
        cls,
        host: Host,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
    ) -> dict[str, SystemdTimer]:
        state = getattr(host, "systemd_timers", None)
        if state is not None:
            # SimulatedHost seam: copy each entry dict so callers never mutate
            # the simulated state.
            return {unit: cast("SystemdTimer", dict(info)) for unit, info in state.items()}
        # Real transport: `systemctl show '*.timer'` over asyncssh.
        stdout = await host.run_shell(cls.command(user_mode, machine, user_name))
        return cls.parse(stdout.splitlines())


class SystemdUnitFile(TypedDict):
    """``SystemdUnitFile`` response fields.

    Returned by [`SystemdUnitFiles`][reemote.modules.systemd.systemd.SystemdUnitFiles].

    Attributes:
        state (str): The unit file's state (``enabled``, ``disabled``, ``static``, ``masked``,
            ``generated``, ``transient``, ...).
        preset (str): The unit file's preset policy (``enabled``, ``disabled``), or the empty
            string when the table prints no preset column.

    Note: Implementation details
        One row of ``systemctl list-unit-files`` ([`SystemdUnitFiles`][reemote.modules.systemd.systemd.SystemdUnitFiles]' entry). Both values stay raw strings; ``preset`` is
          "" when the row carries only a state (older systemd, or a unit with no preset
          policy).

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One row of ``systemctl list-unit-files`` (``SystemdUnitFiles``' entry).
    # Both values stay raw strings; ``preset`` is "" when the row carries only
    # a state (older systemd, or a unit with no preset policy).

    state: str
    preset: str


class SystemdUnitFiles:
    """The installed unit files and their state/preset, as a dict of unit -> ``SystemdUnitFile``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `user_mode` | `bool` | Query the per-user systemd manager (`systemctl --user`) instead of the system manager. | `False` |
    | `machine` | <code>str &#124; None</code> | Optional remote hostname passed as `--machine=<machine>`; with `user_name` it becomes `--machine=<user>@<machine>`. | `None` |
    | `user_name` | <code>str &#124; None</code> | Optional user passed as `--machine=<user>@<machine>`, or `--machine=<user>@.host` when `machine` is `None`. | `None` |
    | `global_scope` | `bool` | Query the all-users unit-file scope (`systemctl --global`) instead of a running manager; cannot be combined with `user_mode`, `machine` or `user_name`. | `False` |

    **Commands:**

    ```bash
    systemctl list-unit-files --no-legend --no-pager
    systemctl --global list-unit-files --no-legend --no-pager
    ```

    **Returns:**

    ``dict[str, SystemdUnitFile]``

    ::: reemote.modules.systemd.systemd.SystemdUnitFile
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Each row's first token is validated against ``_UNIT_NAME_RE`` so a stray summary line
          (``2 unit files listed.``) never becomes a key; the second token is the state and the optional
          third the preset ("" when absent). This is the boot-time view -- unlike
          [`SystemdEnabled`][reemote.modules.systemd.systemd.SystemdEnabled] (which collapses to a bool) it keeps the raw state, so
          ``masked``/``static``/ ``generated`` stay distinguishable. The ``preset`` operation reads it.
        SimulatedHost seam: ``systemd_unit_files`` maps a unit name to its entry dict; the read
          copies each dict. The scope flags are ignored by the single store -- a
          documented approximation.

        Transport uses ``run_shell`` transport. ``parse`` works by matching rows with ``_UNIT_NAME_RE``.
    """

    # A reemote original: ``list-unit-files --no-legend --no-pager`` prints
    # ``UNIT FILE STATE PRESET`` rows (the header/footer legend suppressed).
    # Each row's first token is validated against ``_UNIT_NAME_RE`` so a
    # stray summary line (``2 unit files listed.``) never becomes a key; the
    # second token is the state and the optional third the preset ("" when
    # absent). This is the boot-time view -- unlike ``SystemdEnabled`` (which
    # collapses to a bool) it keeps the raw state, so ``masked``/``static``/
    # ``generated`` stay distinguishable. The ``preset`` operation reads it.
    #
    # SimulatedHost seam: ``systemd_unit_files`` maps a unit name to its entry
    # dict; the read copies each dict. The scope flags are ignored by the
    # single store -- a documented approximation.

    @classmethod
    def command(
        cls,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
        global_scope: bool = False,
    ) -> str:
        """The ``systemctl list-unit-files`` command for the state/preset table.

        """
        base = _systemctl_cmd(user_mode, machine, user_name, global_scope)
        return f"{base} list-unit-files --no-legend --no-pager"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, SystemdUnitFile]:
        """Parse ``list-unit-files`` rows into unit -> state/preset. Pure.

        A row whose first token is not a unit name (the footer count) is skipped; the
          preset column is "" when the row carries only a state.
        """
        files: dict[str, SystemdUnitFile] = {}
        for line in output:
            parts = line.split()
            if not parts or not _UNIT_NAME_RE.match(parts[0]):
                continue
            files[parts[0]] = {
                "state": parts[1] if len(parts) > 1 else "",
                "preset": parts[2] if len(parts) > 2 else "",
            }
        return files

    @classmethod
    async def process(
        cls,
        host: Host,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
        global_scope: bool = False,
    ) -> dict[str, SystemdUnitFile]:
        _validate_global_scope(
            global_scope, user_mode=user_mode, machine=machine, user_name=user_name
        )
        state = getattr(host, "systemd_unit_files", None)
        if state is not None:
            # SimulatedHost seam: copy each entry dict so callers never mutate
            # the simulated state.
            return {unit: cast("SystemdUnitFile", dict(info)) for unit, info in state.items()}
        # Real transport: `systemctl list-unit-files` over asyncssh.
        stdout = await host.run_shell(cls.command(user_mode, machine, user_name, global_scope))
        return cls.parse(stdout.splitlines())


class SystemdVersionInfo(TypedDict):
    """``SystemdVersionInfo`` response fields.

    Returned by [`SystemdVersion`][reemote.modules.systemd.systemd.SystemdVersion].

    Attributes:
        version (int | None): The upstream systemd integer version (e.g. ``255``),
            or None when ``systemctl --version`` could not be read or parsed.
        release (str): The distribution release string in parentheses (e.g.
            ``255.4-1ubuntu8.6``), or the empty string when absent.
        features (str): The compiled-in feature flags line (e.g. ``+PAM +AUDIT +SELINUX ...``), or the
            empty string when absent.

    Note: Implementation details
        The parsed ``systemctl --version`` banner ([`SystemdVersion`][reemote.modules.systemd.systemd.SystemdVersion]'s entry). ``version`` is the only converted
          value (the upstream integer); the release and features stay raw strings.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # The parsed ``systemctl --version`` banner (``SystemdVersion``'s entry).
    # ``version`` is the only converted value (the upstream integer); the
    # release and features stay raw strings.

    version: int | None
    release: str
    features: str


class SystemdVersion:
    """The systemd release and compiled-in features, as a ``SystemdVersionInfo`` dict.

    **Commands:**

    ```bash
    systemctl --version
    ```

    **Returns:**

    ::: reemote.modules.systemd.systemd.SystemdVersionInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The first line is matched by ``_SYSTEMD_VERSION_RE`` (the integer version and the
          parenthesised release); the second line is kept verbatim as ``features``. Empty or
          unparseable output reads as {version: None, release: "", features: ""}. The
          version is global to the machine, so this fact takes no scope flags.
        SimulatedHost seam: ``systemd_version`` holds the entry dict (default {} -> version None,
          a simulated host whose systemctl could not be read); the read normalizes a
          partial dict to the full three-key shape.

        Transport uses ``run_shell`` transport. ``parse`` works by matching rows with ``_SYSTEMD_VERSION_RE``.
    """

    # A reemote original: ``systemctl --version`` prints ``systemd 255
    # (255.4-1ubuntu8.6)`` on the first line and the ``+PAM +AUDIT ...``
    # feature flags on the second. The first line is matched by
    # ``_SYSTEMD_VERSION_RE`` (the integer version and the parenthesised
    # release); the second line is kept verbatim as ``features``. Empty or
    # unparseable output reads as {version: None, release: "", features: ""}.
    # The version is global to the machine, so this fact takes no scope flags.
    #
    # SimulatedHost seam: ``systemd_version`` holds the entry dict (default
    # {} -> version None, a simulated host whose systemctl could not be read);
    # the read normalizes a partial dict to the full three-key shape.

    #: Shell used to gather the systemd version banner over SSH.
    COMMAND = "systemctl --version"

    @classmethod
    def parse(cls, output: Iterable[str]) -> SystemdVersionInfo:
        """Parse the ``systemctl --version`` banner into the info dict. Pure.

        The first line yields the integer version and release; the second the features.
          Empty/unmatched output reads as version None.
        """
        lines = [line.strip() for line in output]
        version: int | None = None
        release = ""
        features = ""
        if lines:
            matches = _SYSTEMD_VERSION_RE.match(lines[0])
            if matches:
                version = int(matches.group(1))
                release = matches.group(2)
            if len(lines) > 1:
                features = lines[1]
        return {"version": version, "release": release, "features": features}

    @classmethod
    async def process(cls, host: Host) -> SystemdVersionInfo:
        state = getattr(host, "systemd_version", None)
        if state is not None:
            # SimulatedHost seam: normalize a (possibly partial/empty) dict to
            # the full shape so an empty default reads as version None.
            return {
                "version": state.get("version"),
                "release": state.get("release", ""),
                "features": state.get("features", ""),
            }
        # Real transport: `systemctl --version` over asyncssh.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class SystemdSystemState:
    """The system manager's overall health word (``running``, ``degraded``, ...).

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `user_mode` | `bool` | Query the per-user systemd manager (`systemctl --user`) instead of the system manager. | `False` |
    | `machine` | <code>str &#124; None</code> | Optional remote hostname passed as `--machine=<machine>`; with `user_name` it becomes `--machine=<user>@<machine>`. | `None` |
    | `user_name` | <code>str &#124; None</code> | Optional user passed as `--machine=<user>@<machine>`, or `--machine=<user>@.host` when `machine` is `None`. | `None` |

    **Commands:**

    ```bash
    systemctl is-system-running || true
    ```

    **Returns:**

    ``str``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The ``|| true`` swallows that exit so a degraded host still answers in the prepare
          phase rather than failing it. The first non-blank line is the answer; empty
          output (no systemd, or a failed read) reads as ``unknown``. This scalar fact
          deliberately maps empty to ``unknown`` rather than the house scalar template's ""
          -- the word is a health verdict and ``unknown`` is the meaningful "could not tell"
          answer (a documented deviation from the ``Hostname``/``Kernel`` empty-string default).
        SimulatedHost seam: ``systemd_system_state`` holds the word (default "" -> ``unknown``). The scope
          flags are ignored by the single store -- a documented approximation.

        Transport uses ``run_shell`` transport.
    """

    # A reemote original: ``systemctl is-system-running`` prints one word --
    # ``running``, ``degraded`` (a unit failed), ``maintenance``, ``starting``
    # or ``stopping`` -- and exits non-zero for anything but ``running``. The
    # ``|| true`` swallows that exit so a degraded host still answers in the
    # prepare phase rather than failing it. The first non-blank line is the
    # answer; empty output (no systemd, or a failed read) reads as ``unknown``.
    # This scalar fact deliberately maps empty to ``unknown`` rather than the
    # house scalar template's "" -- the word is a health verdict and
    # ``unknown`` is the meaningful "could not tell" answer (a documented
    # deviation from the ``Hostname``/``Kernel`` empty-string default).
    #
    # SimulatedHost seam: ``systemd_system_state`` holds the word (default ""
    # -> ``unknown``). The scope flags are ignored by the single store -- a
    # documented approximation.

    @classmethod
    def command(
        cls,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
    ) -> str:
        """The ``systemctl is-system-running`` command for the health word.

        """
        base = _systemctl_cmd(user_mode, machine, user_name)
        return f"{base} is-system-running || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str:
        """Return the first non-blank health word, or ``unknown``. Pure.

        """
        for line in output:
            word = line.strip()
            if word:
                return word
        return "unknown"

    @classmethod
    async def process(
        cls,
        host: Host,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
    ) -> str:
        state = getattr(host, "systemd_system_state", None)
        if state is not None:
            # SimulatedHost seam: the empty default reads as ``unknown``.
            return state or "unknown"
        # Real transport: `systemctl is-system-running` over asyncssh.
        stdout = await host.run_shell(cls.command(user_mode, machine, user_name))
        return cls.parse(stdout.splitlines())


class SystemdDependencies:
    """A unit's dependency edges, as a dict of property -> list of unit names.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `unit` | `str` | Name of the systemd unit to query; a bare name without a unit suffix gets `.service` appended. | <em>required</em> |
    | `user_mode` | `bool` | Query the per-user systemd manager (`systemctl --user`) instead of the system manager. | `False` |
    | `machine` | <code>str &#124; None</code> | Optional remote hostname passed as `--machine=<machine>`; with `user_name` it becomes `--machine=<user>@<machine>`. | `None` |
    | `user_name` | <code>str &#124; None</code> | Optional user passed as `--machine=<user>@<machine>`, or `--machine=<user>@.host` when `machine` is `None`. | `None` |

    **Commands:**

    ```bash
    systemctl show <unit> --property=Requires,Wants,After,Before,Conflicts
    ```

    **Returns:**

    ``dict[str, list[str]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Each value splits into a list (an empty value yields []). Only the five known
          keys are kept, so a stray line never adds an edge. The dict stays plain
          (``dict[str, list[str]]``): the keys are a fixed property vocabulary and the values are name
          lists, the agreed scalar-list-projection exception (like ``Ipv4Addrs``). A bare name
          is normalized with ``unit_name``.
        SimulatedHost seam: ``systemd_dependencies`` maps a full unit name to its property -> list
          dict; an absent unit reads as {}. The read copies each list. The scope flags
          are ignored by the single store -- a documented approximation.

        Transport uses ``run_shell`` transport.
    """

    # A reemote original: ``systemctl show`` prints the five dependency
    # properties (``_DEPENDENCY_PROPERTIES``) as whitespace-separated unit
    # lists -- ``Requires=network.target`` etc. Each value splits into a list
    # (an empty value yields []). Only the five known keys are kept, so a
    # stray line never adds an edge. The dict stays plain (``dict[str,
    # list[str]]``): the keys are a fixed property vocabulary and the values
    # are name lists, the agreed scalar-list-projection exception (like
    # ``Ipv4Addrs``). A bare name is normalized with ``unit_name``.
    #
    # SimulatedHost seam: ``systemd_dependencies`` maps a full unit name to its
    # property -> list dict; an absent unit reads as {}. The read copies each
    # list. The scope flags are ignored by the single store -- a documented
    # approximation.

    @classmethod
    def command(
        cls,
        unit: str,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
    ) -> str:
        """The ``systemctl show`` command for a unit's dependency properties.

        """
        base = _systemctl_cmd(user_mode, machine, user_name)
        props = ",".join(_DEPENDENCY_PROPERTIES)
        return f"{base} show {shlex.quote(unit_name(unit))} --property={props}"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, list[str]]:
        """Parse the dependency ``Key=Value`` lines into unit lists. Pure.

        Only the five ``_DEPENDENCY_PROPERTIES`` keys are kept; each value splits on whitespace (an empty
          value yields []).
        """
        deps: dict[str, list[str]] = {}
        for line in output:
            key, sep, value = line.strip().partition("=")
            if sep and key in _DEPENDENCY_PROPERTIES:
                deps[key] = value.split()
        return deps

    @classmethod
    async def process(
        cls,
        host: Host,
        unit: str,
        user_mode: bool = False,
        machine: str | None = None,
        user_name: str | None = None,
    ) -> dict[str, list[str]]:
        state = getattr(host, "systemd_dependencies", None)
        if state is not None:
            # SimulatedHost seam: copy each unit-name list so callers never
            # mutate the simulated state.
            return {key: list(units) for key, units in state.get(unit_name(unit), {}).items()}
        # Real transport: `systemctl show` over asyncssh.
        stdout = await host.run_shell(cls.command(unit, user_mode, machine, user_name))
        return cls.parse(stdout.splitlines())


# --- Operations --------------------------------------------------------------


@dataclass(frozen=True)
class SystemctlCommand(Command):
    """One ``systemctl <action> [<unit>]`` invocation, with an optional scope.

    ``action`` is one of ``daemon-reload`` (no unit), ``start``, ``stop``, ``restart``, ``reload``, ``reload-or-try-restart``,
      ``reset-failed``, ``enable``, ``disable``, ``mask``, ``unmask``, ``preset`` or ``preset-all``. The scope
      flags (``user_mode``/``machine``/``user_name``/``global_scope``) render the ``systemctl`` base exactly as
      the ``_systemctl_cmd`` helper does. ``global_scope`` is valid only for unit-file actions and cannot
      be combined with ``now`` or a manager-specific scope. ``no_block`` and ``force`` are
      common systemctl options rendered before the action, and ``now`` adds ``--now`` to
      an ``enable``/``disable`` so the boot setting change also starts/stops the unit
      immediately. Every flag defaults to the plain system-scope rendering, so existing
      descriptors are unchanged.

    Yielded by [`service`][reemote.modules.systemd.systemd.service] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``unit``, ``user_mode``, ``machine``, ``user_name``, ``now``, ``global_scope``,
      ``no_block``, ``force``.
    """

    action: str
    unit: str | None = None  # None for daemon-reload / preset-all
    user_mode: bool = False
    machine: str | None = None
    user_name: str | None = None
    now: bool = False
    global_scope: bool = False
    no_block: bool = False
    force: bool = False

    def shell(self) -> str:
        if self.global_scope:
            if self.action not in _GLOBAL_UNIT_FILE_ACTIONS:
                raise ValueError(
                    f"global_scope is not supported for systemctl {self.action}"
                )
            if self.now:
                raise ValueError("now is not supported with global_scope")
        parts = [
            _systemctl_cmd(
                self.user_mode, self.machine, self.user_name, self.global_scope
            )
        ]
        if self.no_block:
            parts.append("--no-block")
        if self.force:
            parts.append("--force")
        parts.append(self.action)
        if self.now:
            parts.append("--now")
        if self.unit is not None:
            parts.append(shlex.quote(self.unit))
        return " ".join(parts)


async def service(
    ctx: OpContext,
    service: str,
    running: bool | None = True,
    restarted: bool = False,
    reloaded: bool = False,
    enabled: bool | None = None,
    daemon_reload: bool = False,
    reset_failed: bool = False,
    soft_reload: bool = False,
    now: bool = False,
    user_mode: bool = False,
    machine: str | None = None,
    user_name: str | None = None,
    sleep: int | None = None,
    no_block: bool = False,
    force: bool = False,
    global_scope: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage the state of a systemd unit.

    Args:
        ctx (OpContext): Execution context for the operation.
        service (str): Name of the unit (``httpd`` or ``httpd.service``; a bare name gets
            ``.service`` appended, any other systemd suffix such as ``.timer`` is kept).
        running (bool | None, optional): Whether the unit should be running
            (``True``), stopped (``False``), or left exactly as it is (``None``) --
            Ansible's ``state: omit``. Defaults to True.
        restarted (bool, optional): Whether to restart the unit (only if it is
            already running). Defaults to False.
        reloaded (bool, optional): Whether to reload the unit (only if it is already
            running). Defaults to False.
        enabled (bool | None, optional): Whether the unit should be enabled on boot;
            ``None`` leaves the boot setting alone. Defaults to None.
        daemon_reload (bool, optional): Reload the systemd daemon to read updated
            unit files before anything else, only while the unit is reload-pending --
            its loaded fragment changed, or a unit file or drop-in now shadows it.
            Idempotent, so a converged run yields no reload. Defaults to False.
        reset_failed (bool, optional): Clear a ``failed`` state with ``reset-failed`` before
            starting/restarting. Defaults to False.
        soft_reload (bool, optional): When ``reloaded`` is set, use ``reload-or-try-restart`` instead of
            ``reload`` so a unit without a reload handler is restarted instead. Defaults to
            False.
        now (bool, optional): When ``enabled`` changes, add ``--now`` so the
            enable/disable also starts/stops the unit immediately. Defaults to False.
        user_mode (bool, optional): Use the per-user systemd manager (``systemctl --user``).
            Defaults to False.
        machine (str | None, optional): Connect to a named machine's systemd
            (``--machine=<machine>``). Defaults to None.
        user_name (str | None, optional): Connect to a specific user's systemd
            session (``--machine=<user>@<machine>`` or ``<user>@.host``). Defaults to None.
        sleep (int | None, optional): Seconds to pause between the stop and the
            start of a ``restarted`` unit, splitting the restart into ``systemctl stop`` / ``sleep N`` /
            ``systemctl start`` instead of one ``systemctl restart``. Helps around badly-behaving init scripts
            that exit immediately after stopping but have not actually stopped. Honored
            on the restart path only -- a plain start, stop, reload or enable is
            unaffected. Defaults to None.
        no_block (bool, optional): Add ``--no-block`` so systemctl returns after enqueueing
            each job instead of waiting for it. Defaults to False.
        force (bool, optional): Add ``--force`` to let systemctl override conflicting
            existing symlinks. Defaults to False.
        global_scope (bool, optional): Manage only the all-users unit-file enable
            state with ``systemctl --global``. Runtime options are not supported in this scope, so
            ``running`` must be ``None`` and the restart/reload/reload-daemon/reset options
            must be unset. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    systemctl --user
    systemctl stop
    sleep N
    systemctl start
    systemctl restart
    ```

    Generated systemctl commands; with ``sleep`` the restart is three of them --
      ``stop``, the raw ``sleep N`` and ``start``.

    Descriptor types yielded on changes: ``SystemctlCommand``, ``StringCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, systemd

        # Start and enable a unit  ->  systemctl start httpd.service; systemctl enable httpd.service
        # (now=True adds --now to the enable, so the boot change also starts the unit)
        yield op(
            systemd.service,
            name="Ensure httpd running and enabled",
            service="httpd",
            running=True,
            enabled=True,
            sudo=True,
        )

        # Stop and disable  ->  systemctl stop snmpd.service; systemctl disable snmpd.service
        yield op(
            systemd.service,
            name="Take snmpd down",
            service="snmpd",
            running=False,
            enabled=False,
            sudo=True,
        )

        # Manage only the boot setting and leave the running state exactly as
        # it is (Ansible's ``state: omit`` + ``enabled:``)
        # ->  systemctl disable snmpd.service, only if it is enabled
        yield op(
            systemd.service,
            name="Take snmpd off boot, leave it running",
            service="snmpd",
            running=None,
            enabled=False,
            sudo=True,
        )

        # Re-read unit files and restart a running unit with a pause: sleep splits
        # the restart into stop / sleep / start instead of one restart command
        # ->  systemctl daemon-reload; systemctl stop myapp.service; sleep 5; systemctl start myapp.service
        yield op(
            systemd.service,
            name="Reload unit files and restart myapp",
            service="myapp",
            daemon_reload=True,
            restarted=True,
            sleep=5,
            sudo=True,
        )

        # Reload a running unit; soft_reload=True would ask for reload-or-try-restart
        # so a unit without a reload handler is restarted instead
        yield op(
            systemd.service,
            name="Reload nginx",
            service="nginx",
            reloaded=True,
            sudo=True,
        )

        # A per-user manager runs as the login user, so no escalation is needed;
        # machine/user_name scope the same call for another host or user
        # ->  systemctl --user start syncthing.service
        yield op(
            systemd.service,
            name="Run the login user's syncthing",
            service="syncthing",
            user_mode=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`SystemdServiceState`][reemote.modules.systemd.systemd.SystemdServiceState], [`SystemdServiceEnabled`][reemote.modules.systemd.systemd.SystemdServiceEnabled], [`SystemdNeedDaemonReload`][reemote.modules.systemd.systemd.SystemdNeedDaemonReload].
        Early-return gates skip yielding when ``global_scope`` or ``enabled is None`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``SystemctlCommand`` then ``StringCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # Manages a unit's lifecycle (``running``/``restarted``/
    # ``reloaded``/``enabled``/``daemon_reload`` plus the ``user_mode``/
    # ``machine``/``user_name`` scope), with three reemote extensions:
    # ``reset_failed`` clears a failed state first, ``soft_reload`` swaps
    # ``reload`` for ``reload-or-try-restart``, and ``now`` adds ``--now`` to
    # the enable/disable. A fourth, ``sleep``, is Ansible's own option: it
    # replaces the single restart with stop / ``sleep N`` / start, and is inert
    # on every other path (``systemctl restart`` already waits for the stop
    # job). An arbitrary ``command`` verb is
    # deliberately dropped -- ``service`` already accepts any unit suffix and
    # the dedicated operations cover the rest -- so that keyword is absorbed
    # by ``**kwargs`` with no effect.
    #
    # ``daemon_reload`` is gated on the ``SystemdNeedDaemonReload`` read (the
    # reload is yielded only while the unit's loaded fragment is stale or a
    # newly installed file shadows it),
    # while ``restarted``/``reloaded`` are stateless (always yield when set,
    # like any non-idempotent operation);
    # ``running`` and ``enabled`` compare against the
    # ``SystemdServiceState``/``SystemdServiceEnabled`` facts and yield only
    # when the unit differs from the request; ``running=None`` skips the
    # start/stop branch entirely (issue #63, the mirror of ``enabled=None``
    # and of ``openrc.service``'s sentinel), so the state fact is still read
    # -- ``reset_failed``/``restarted``/``reloaded`` gate on it -- but no
    # start or stop is issued and the reason records the unit as left alone.
    # A unit counts as running only when its ``ActiveState`` is ``active``, so
    # a ``start`` is issued for an ``activating`` unit too. Manager scope is
    # forwarded to runtime facts and commands; unit-file scope is forwarded only
    # to the enabled fact and unit-file commands. The commands need root: flag the request
    # ``sudo=True`` (a ``--user`` manager runs as the login user, so user-mode
    # requests usually need no escalation).
    unit = unit_name(service)
    reasons: list[str] = []
    _validate_global_scope(
        global_scope, user_mode=user_mode, machine=machine, user_name=user_name
    )
    manager_scope = {
        "user_mode": user_mode,
        "machine": machine,
        "user_name": user_name,
    }
    unit_file_scope = {**manager_scope, "global_scope": global_scope}
    command_scope = {**unit_file_scope, "no_block": no_block, "force": force}

    if global_scope:
        if (
            running is not None
            or restarted
            or reloaded
            or daemon_reload
            or reset_failed
            or soft_reload
            or now
            or sleep is not None
        ):
            raise ValueError(
                "global_scope supports only the enabled unit-file state; "
                "set running=None and leave runtime options unset"
            )
        if enabled is None:
            ctx.reason = f"{unit} unit-file state left alone"
            return
        is_enabled = await ctx.facts.get(
            SystemdServiceEnabled, unit, **unit_file_scope
        )
        if enabled and not is_enabled:
            ctx.changed = True
            ctx.reason = f"{unit} not enabled globally, will enable"
            yield SystemctlCommand(action="enable", unit=unit, **command_scope)
        elif not enabled and is_enabled:
            ctx.changed = True
            ctx.reason = f"{unit} enabled globally, will disable"
            yield SystemctlCommand(action="disable", unit=unit, **command_scope)
        else:
            ctx.reason = f"{unit} already {'enabled' if enabled else 'disabled'} globally"
        return

    # State-gated (issues #50 and #75): systemd invalidates its cached
    # fragment on ``daemon-reload``, so a converged run answers ``no`` and the
    # reload -- the whole point of which is a real on-disk unit-file change --
    # is skipped. The gate reads both halves of "changed": the
    # ``NeedDaemonReload`` staleness property, and the load roots compared
    # against what the manager loaded, because a newly added override of an
    # already-loaded unit leaves the property saying ``no`` (the packaged
    # fragment it describes was never touched). This is what lets a handler
    # request stay ``daemon_reload=True, restarted=True`` without breaking
    # convergence.
    if daemon_reload and await ctx.facts.get(
        SystemdNeedDaemonReload, unit, **manager_scope
    ):
        ctx.changed = True
        reasons.append("daemon-reload")
        yield SystemctlCommand(action="daemon-reload", **command_scope)

    state = await ctx.facts.get(SystemdServiceState, unit, **manager_scope)
    is_running = state == "active"

    # Clear a failed state before any start/restart (a failed unit otherwise
    # refuses to start until reset-failed runs).
    if reset_failed and state == "failed":
        ctx.changed = True
        reasons.append(f"{unit} failed, will reset-failed")
        yield SystemctlCommand(action="reset-failed", unit=unit, **command_scope)

    if running is False:
        if is_running:
            ctx.changed = True
            reasons.append(f"{unit} running, will stop")
            yield SystemctlCommand(action="stop", unit=unit, **command_scope)
        else:
            reasons.append(f"{unit} already stopped")
    elif running is True:
        if not is_running:
            ctx.changed = True
            reasons.append(f"{unit} not running ({state}), will start")
            yield SystemctlCommand(action="start", unit=unit, **command_scope)
        else:
            reasons.append(f"{unit} already running")
    else:
        reasons.append(f"{unit} active state left alone")

    # Only restart/reload a unit that is already running (a stopped one was
    # just started above, or is meant to stay stopped).
    if restarted and is_running:
        ctx.changed = True
        if sleep is None:
            reasons.append(f"{unit} will restart")
            yield SystemctlCommand(action="restart", unit=unit, **command_scope)
        else:
            # Ansible's ``sleep``: split the restart into stop, pause, start.
            # ``systemctl restart`` is synchronous -- systemd waits for the
            # stop job before starting -- so this only matters for the SysV
            # wrappers (and the init scripts behind them) that report a stop
            # they have not finished; the pause is a raw ``sleep``, so it rides
            # the request's own elevation like every other command here.
            reasons.append(f"{unit} will restart (stop, sleep {sleep}s, start)")
            yield SystemctlCommand(action="stop", unit=unit, **command_scope)
            yield StringCommand(f"sleep {sleep}")
            yield SystemctlCommand(action="start", unit=unit, **command_scope)

    if reloaded and is_running:
        ctx.changed = True
        action = "reload-or-try-restart" if soft_reload else "reload"
        reasons.append(f"{unit} will {action}")
        yield SystemctlCommand(action=action, unit=unit, **command_scope)

    if enabled is not None:
        is_enabled = await ctx.facts.get(
            SystemdServiceEnabled, unit, **unit_file_scope
        )
        if enabled and not is_enabled:
            ctx.changed = True
            reasons.append(f"{unit} not enabled, will enable")
            yield SystemctlCommand(action="enable", unit=unit, now=now, **command_scope)
        elif not enabled and is_enabled:
            ctx.changed = True
            reasons.append(f"{unit} enabled, will disable")
            yield SystemctlCommand(action="disable", unit=unit, now=now, **command_scope)
        else:
            reasons.append(f"{unit} already {'enabled' if enabled else 'disabled'}")

    ctx.reason = "; ".join(reasons)


async def daemon_reload(
    ctx: OpContext,
    user_mode: bool = False,
    machine: str | None = None,
    user_name: str | None = None,
    unit: str | None = None,
    no_block: bool = False,
    force: bool = False,
    global_scope: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Reload the systemd daemon to read unit file changes.

    Args:
        ctx (OpContext): Execution context for the operation.
        user_mode (bool, optional): Use the per-user systemd manager (``systemctl --user``).
            Defaults to False.
        machine (str | None, optional): Connect to a named machine's systemd
            (``--machine=<machine>``). Defaults to None.
        user_name (str | None, optional): Connect to a specific user's systemd
            session. Defaults to None.
        unit (str | None, optional): Make the reload state-gated -- yield only while
            this unit is reload-pending (its loaded fragment changed on disk, or a unit
            file or drop-in now shadows it). A bare name gets ``.service`` appended, any
            other systemd suffix is kept. Defaults to None.
        no_block (bool, optional): Add ``--no-block``. Defaults to False.
        force (bool, optional): Add ``--force``. Defaults to False.
        global_scope (bool, optional): Unsupported for daemon reload; retained so an
            invalid request raises ``ValueError`` instead of being silently absorbed by
            ``**kwargs``. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    systemctl --user
    systemctl daemon-reload
    ```

    A single ``systemctl daemon-reload`` command -- always with no ``unit``, only while it is
      reload-pending with one.

    Descriptor types yielded on changes: ``SystemctlCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, systemd

        # Pick up changed unit files  ->  systemctl daemon-reload
        # (stateless: no fact is read, every run plans the reload -- use this
        #  form when something other than a managed unit file changed)
        yield op(systemd.daemon_reload, name="Reload systemd daemon", sudo=True)

        # The state-gated form of a unit whose file a files.install just wrote
        # ->  systemctl daemon-reload, but only while the unit is reload-pending
        # (a converged run yields nothing and reports no change)
        yield op(
            systemd.daemon_reload,
            name="Reload if firewall.unit is stale",
            unit="firewall",
            sudo=True,
        )

        # The per-user manager needs no escalation  ->  systemctl --user daemon-reload
        yield op(
            systemd.daemon_reload,
            name="Reload the login user's manager",
            user_mode=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`SystemdNeedDaemonReload`][reemote.modules.systemd.systemd.SystemdNeedDaemonReload].
        Early-return gates skip yielding when ``not await ctx.facts.get(SystemdNeedDaemonReload, unit, **scope)`` holds, leaving ``ctx.changed`` unset for
          that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``daemon-reload``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``SystemctlCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # Two contracts, split by ``unit``. With none the operation stays
    # stateless and non-idempotent -- the baseline's behavior, kept for
    # callers who want the unconditional reload (a deliberate statelessness
    # like ``iptables.zero``, documented as such): it reads no fact and always
    # yields one ``daemon-reload`` command. With a unit it becomes
    # state-gated the way ``mask`` and ``reset_failed`` are: read
    # ``SystemdNeedDaemonReload`` and yield only while a reload is pending for
    # the unit, so the idempotent companion of a unit-file ``files.install``
    # converges to no change -- including the override case, where a real
    # systemd keeps answering ``NeedDaemonReload=no`` for a unit file it has
    # never seen. Needs root for a
    # system manager: flag the request ``sudo=True``.
    if global_scope:
        raise ValueError("global_scope is not supported for daemon-reload")
    scope = {
        "user_mode": user_mode,
        "machine": machine,
        "user_name": user_name,
    }
    command_scope = {**scope, "no_block": no_block, "force": force}
    if unit is not None:
        unit = unit_name(unit)
        if not await ctx.facts.get(SystemdNeedDaemonReload, unit, **scope):
            ctx.reason = f"{unit} not reload-pending, nothing to do"
            return
        ctx.changed = True
        ctx.reason = f"{unit} reload-pending, will daemon-reload"
    else:
        ctx.changed = True
        ctx.reason = "daemon-reload"
    yield SystemctlCommand(action="daemon-reload", **command_scope)


# --- systemd.mask / systemd.reset_failed -------------------------------------


async def mask(
    ctx: OpContext,
    unit: str,
    masked: bool = True,
    user_mode: bool = False,
    machine: str | None = None,
    user_name: str | None = None,
    no_block: bool = False,
    force: bool = False,
    global_scope: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Mask or unmask a systemd unit so it cannot be started.

    Args:
        ctx (OpContext): Execution context for the operation.
        unit (str): Name of the unit (``httpd`` or ``httpd.service``; a bare name gets ``.service``
            appended, any other systemd suffix is kept).
        masked (bool, optional): Whether the unit should be masked (``True``) or
            unmasked (``False``). Defaults to True.
        user_mode (bool, optional): Use the per-user systemd manager (``systemctl --user``).
            Defaults to False.
        machine (str | None, optional): Connect to a named machine's systemd
            (``--machine=<machine>``). Defaults to None.
        user_name (str | None, optional): Connect to a specific user's systemd
            session. Defaults to None.
        no_block (bool, optional): Add ``--no-block``. Defaults to False.
        force (bool, optional): Add ``--force``. Defaults to False.
        global_scope (bool, optional): Use ``systemctl --global`` for the all-users unit-file mask
            state. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    systemctl --user
    systemctl --global
    systemctl mask
    ```

    A single ``systemctl mask``/``unmask`` command, only when the unit's mask state differs from the
      request.

    Descriptor types yielded on changes: ``SystemctlCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, systemd

        # Mask a unit so nothing can start it  ->  systemctl mask unneeded.service
        # (idempotent: yielded only while the UnitFileState is not already masked)
        yield op(systemd.mask, name="Mask unneeded", unit="unneeded", sudo=True)

        # Unmask it again  ->  systemctl unmask unneeded.service
        yield op(
            systemd.mask,
            name="Unmask unneeded",
            unit="unneeded",
            masked=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`SystemdUnitFiles`][reemote.modules.systemd.systemd.SystemdUnitFiles], [`SystemdUnitProperties`][reemote.modules.systemd.systemd.SystemdUnitProperties].
        Descriptors are constructed in code order (``SystemctlCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original. Bidirectional and idempotent: read the unit's
    # ``UnitFileState`` from ``SystemdUnitProperties`` and yield ``mask`` only
    # when the unit is not already masked, ``unmask`` only when it is. Global
    # scope reads the same state from ``SystemdUnitFiles`` instead, because
    # ``systemctl --global show`` is unsupported. A unit systemd cannot load
    # counts as unmasked -- ``mask`` still applies. Masking needs root for a
    # system manager: flag the request ``sudo=True``.
    unit = unit_name(unit)
    _validate_global_scope(
        global_scope, user_mode=user_mode, machine=machine, user_name=user_name
    )
    manager_scope = {
        "user_mode": user_mode,
        "machine": machine,
        "user_name": user_name,
    }
    unit_file_scope = {**manager_scope, "global_scope": global_scope}
    command_scope = {**unit_file_scope, "no_block": no_block, "force": force}
    if global_scope:
        files = await ctx.facts.get(SystemdUnitFiles, **unit_file_scope)
        entry = files.get(unit)
        is_masked = entry is not None and entry["state"] == "masked"
    else:
        properties = await ctx.facts.get(SystemdUnitProperties, unit, **manager_scope)
        is_masked = properties.get("UnitFileState") == "masked"

    if masked and not is_masked:
        ctx.changed = True
        ctx.reason = f"{unit} not masked, will mask"
        yield SystemctlCommand(action="mask", unit=unit, **command_scope)
    elif not masked and is_masked:
        ctx.changed = True
        ctx.reason = f"{unit} masked, will unmask"
        yield SystemctlCommand(action="unmask", unit=unit, **command_scope)
    else:
        ctx.reason = f"{unit} already {'masked' if masked else 'unmasked'}"


async def reset_failed(
    ctx: OpContext,
    unit: str,
    user_mode: bool = False,
    machine: str | None = None,
    user_name: str | None = None,
    no_block: bool = False,
    force: bool = False,
    global_scope: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Clear a systemd unit's ``failed`` state with ``reset-failed``.

    Args:
        ctx (OpContext): Execution context for the operation.
        unit (str): Name of the unit (a bare name gets ``.service`` appended, any other
            systemd suffix is kept).
        user_mode (bool, optional): Use the per-user systemd manager (``systemctl --user``).
            Defaults to False.
        machine (str | None, optional): Connect to a named machine's systemd
            (``--machine=<machine>``). Defaults to None.
        user_name (str | None, optional): Connect to a specific user's systemd
            session. Defaults to None.
        no_block (bool, optional): Add ``--no-block``. Defaults to False.
        force (bool, optional): Add ``--force``. Defaults to False.
        global_scope (bool, optional): Unsupported for runtime state; retained so an
            invalid request raises ``ValueError`` instead of being silently absorbed by
            ``**kwargs``. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    systemctl --user
    systemctl reset-failed
    ```

    A single ``systemctl reset-failed`` command, only when the unit's ``ActiveState`` is ``failed``.

    Descriptor types yielded on changes: ``SystemctlCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, systemd

        # Clear a failed state  ->  systemctl reset-failed myapp.service
        # (only issued while the unit's ActiveState is failed; to reset and start
        #  in one step use systemd.service with reset_failed=True)
        yield op(systemd.reset_failed, name="Reset myapp", unit="myapp", sudo=True)
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`SystemdServiceState`][reemote.modules.systemd.systemd.SystemdServiceState].
        Descriptors are constructed in code order (``SystemctlCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original. The enhanced ``service`` keeps a ``reset_failed``
    # flag, and this standalone operation covers the reset-only case.
    # Idempotent: read
    # ``SystemdServiceState`` and yield ``reset-failed`` only when the unit is
    # ``failed`` -- any other state is left alone (the real command is a no-op
    # then). The scope flags are forwarded to both the fact read and the
    # descriptor. Needs root for a system manager: flag the request
    # ``sudo=True``.
    if global_scope:
        raise ValueError("global_scope is not supported for reset-failed")
    unit = unit_name(unit)
    scope = {
        "user_mode": user_mode,
        "machine": machine,
        "user_name": user_name,
    }
    command_scope = {**scope, "no_block": no_block, "force": force}
    state = await ctx.facts.get(SystemdServiceState, unit, **scope)

    if state == "failed":
        ctx.changed = True
        ctx.reason = f"{unit} failed, will reset-failed"
        yield SystemctlCommand(action="reset-failed", unit=unit, **command_scope)
    else:
        ctx.reason = f"{unit} not failed ({state}), nothing to reset"


# --- systemd file operations -------------------------------------------------
#
# ``dropin``/``tmpfiles``/``sysusers``/``timer`` write root-owned config under
# ``/etc``. They share the spool-transfer + elevated-install pattern
# (``dnf.repo``): an unprivileged scp spools the content to a dest-derived
# ``/tmp`` path, then elevated ``sh -c`` installs it ``0644`` and removes the
# spool. ``dropin`` and ``timer`` also support ``global_scope`` (the
# all-users unit-file tree; ``timer`` manages only the file there, since no
# manager reload can be chained); ``tmpfiles``/``sysusers`` have no global
# systemctl scope. None accepts
# ``user_mode``/``machine``/``user_name``, because these paths are the local
# manager's; per-user config is a ``files.edit`` recipe (documented deviation,
# avoiding the tilde-expansion seam pitfall). The config file's base name is the
# ``filename`` parameter, not ``name``: ``name`` is an ``op()`` meta-parameter
# (the plan label) the driver consumes and never forwards, so an operation
# parameter called ``name`` would be unreachable through ``op()`` -- a
# necessary deviation from the proposal's ``name`` wording.


def _spool_path(dest: str) -> str:
    """The deterministic ``/tmp`` spool path the systemd file ops upload to.

    ``dropin``, ``tmpfiles``, ``sysusers`` and ``timer`` all spool through the same ``SystemdFileUploadCommand``/``SystemdFileInstallCommand``
      pair, so they share this helper -- one spool per managed file, never two requests
      clobbering one another's upload. The name is derived from the managed path
      (``sha1(dest)[:16]``) rather than fixed, so it stays identical across the two deploy phases (a
      per-materialization temp name would diverge and trip the determinism guard) while
      two different files get two different spools. The content lands *inside* a
      sha1-derived ``/tmp`` directory rather than at the top level of ``/tmp``, and the
      elevated install ``rm -rf``s the whole directory afterwards, so no leftover file
      lands in ``/tmp``. The directory is still world-writable ``/tmp`` so the
      *unprivileged* scp can write it; on a multi-tenant host the ``/tmp`` spool is
      still a symlink-race exposure (the trade-off every spool-and-install operation
      here makes).

    Args:
        dest (str): The ``dest`` parameter.
    """

    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-systemd-{digest}/systemd.conf"


class _SystemdConfFile:
    """The current content of one systemd config file, or None when absent.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Target-host path of the systemd configuration file to read. | <em>required</em> |

    A private, in-namespace stand-in for [`files.FileContents`][reemote.modules.files.files.FileContents]: the file operations must compare the
      content they would write against what is already on disk, but the
      zero-cross-module-import invariant forbids reaching into the ``files`` namespace for
      its ``FileContents`` fact -- the ``git._DirectoryExists`` / [`dnf.DnfRepoFile`][reemote.modules.dnf.dnf.DnfRepoFile] pattern of an in-namespace fact instead
      of a cross-module import. It reads the *same* ``remote_files`` seam [`files.FileContents`][reemote.modules.files.files.FileContents] does (so a
      simulated write reads back here), and on the real transport runs the same
      marker-then-``cat`` probe, so an existing-but-empty file stays distinguishable
      from a missing one (None). Not exported: it is an idempotence helper for the file
      operations, not part of the public fact surface.

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
    """

    #: Marker printed before the ``cat``'d content, only when ``test -e``
    #: passes, so ``process`` can tell an existing (possibly empty) file from
    #: a missing one (no marker on stdout).
    MARKER = "#reemote-systemd-conf"

    @classmethod
    def command(cls, path: str) -> str:
        """Shell printing ``MARKER`` then the file's content, only if it exists.

        """
        quoted = shlex.quote(path)
        return f"test -e {quoted} && {{ printf '{cls.MARKER}\\n'; cat -- {quoted}; }}"

    @classmethod
    async def process(cls, host: Host, path: str) -> str | None:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            # SimulatedHost seam (shared with files.FileContents): decode the
            # content the simulated remote filesystem holds at the path.
            data = remote_files.get(path)
            return data.decode("utf-8") if data is not None else None
        # Real transport: cat the file over asyncssh behind the marker, so a
        # missing file (no marker) reads as None rather than empty content.
        stdout = await host.run_shell(cls.command(path))
        prefix = f"{cls.MARKER}\n"
        if not stdout.startswith(prefix):
            return None
        return stdout[len(prefix) :]


@dataclass(frozen=True)
class SystemdFileUploadCommand(TransferCommand):
    """Spool systemd config content to a ``/tmp`` path on the target.

    The first half of the file operations' write direction and a *non-shell*
      descriptor: it copies the content over the connection's scp channel via ``Host.upload_file``
      rather than running shell text, so it has no ``shell()`` and its loggable form is the
      ``__str__`` rendering ``command_shell`` falls back to. Like ``DnfRepoUploadCommand`` the content is the text the
      operation writes (a plain ``str`` -- hashable and identical across phases),
      wrapped in a fresh ``io.BytesIO`` only at transfer time. The copy rides as the login user
      (transfers are unprivileged, so the request's ``sudo`` does not apply), which is
      why the spool path is world-writable ``/tmp`` rather than the root-owned ``/etc``
      directory.

    Yielded by [`dropin`][reemote.modules.systemd.systemd.dropin] when a change is planned.

    Dataclass fields: ``content``, ``dest``.
    """

    content: str  # the config text the operation writes
    dest: str  # spool path on the target host

    def __str__(self) -> str:
        return f"scp <systemd conf> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        # scp does not create parent directories, and the spool now lives
        # inside a sha1-derived /tmp directory rather than at the top level,
        # so mkdir -p it first. Unprivileged: /tmp is world-writable, so the
        # login user can create the directory, and a transfer never elevates.
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class SystemdFileInstallCommand(Command):
    """Install the spooled config file ``0644``, then remove the spool dir.

    The second half of the file operations' write direction and the elevated one:
      writing under ``/etc`` needs root, so the request is flagged ``sudo=True`` and the whole
      sequence is wrapped in ``sh -c`` -- a bare ``sudo`` prefix would elevate only the
      first command of the ``&&`` chain and leave the cleanup running as the login
      user, whereas ``sudo sh -c '...'`` runs every step as root. The sequence creates the
      destination directory (``mkdir -p`` -- a drop-in's ``<unit>.d`` or the all-users user unit
      tree may not exist yet), copies the spooled content over the target file, chmods
      it ``0644`` and removes the whole sha1-derived ``/tmp`` spool directory -- the
      ``DnfRepoInstallCommand`` pattern. All paths are shell-quoted.

    Yielded by [`dropin`][reemote.modules.systemd.systemd.dropin] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``spool``, ``dest``.
    """

    spool: str  # where SystemdFileUploadCommand wrote the content
    dest: str  # the /etc/... config path

    def shell(self) -> str:
        spool = shlex.quote(self.spool)
        dest = shlex.quote(self.dest)
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        # The spool file lives inside a sha1-derived /tmp directory; remove
        # the whole directory so no leftover lands in /tmp.
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        inner = (
            f"mkdir -p {parent} && "
            f"cp {spool} {dest} && "
            f"chmod 0644 {dest} && rm -rf {spool_dir}"
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class SystemdFileRemoveCommand(Command):
    """``rm -f <path>``: delete a systemd config file.

    The removal mutation ``dropin``/``tmpfiles``/``sysusers``/``timer`` yield for ``present=False``, only when
      the ``_SystemdConfFile`` fact reports the file present. ``rm -f`` tolerates an absent path, and
      deleting under ``/etc`` needs root, so flag the request ``sudo=True`` (or ``su=True``). The
      path is shell-quoted.

    Yielded by [`dropin`][reemote.modules.systemd.systemd.dropin] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``.
    """

    path: str

    def shell(self) -> str:
        return f"rm -f {shlex.quote(self.path)}"


@dataclass(frozen=True)
class SystemdTmpfilesCommand(Command):
    """``systemd-tmpfiles --create <path>``: apply a tmpfiles.d config.

    The apply step ``tmpfiles(present=True)`` yields after writing the config, so the declared
      files/directories are created immediately rather than at the next boot. Needs
      root: flag the request ``sudo=True``. The path is shell-quoted.

    Yielded by [`tmpfiles`][reemote.modules.systemd.systemd.tmpfiles] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``.
    """

    path: str

    def shell(self) -> str:
        return f"systemd-tmpfiles --create {shlex.quote(self.path)}"


@dataclass(frozen=True)
class SystemdSysusersCommand(Command):
    """``systemd-sysusers <path>``: apply a sysusers.d config.

    The apply step ``sysusers(present=True)`` yields after writing the config, so the declared
      users/groups are created immediately rather than at the next boot. Needs root:
      flag the request ``sudo=True``. The path is shell-quoted.

    Yielded by [`sysusers`][reemote.modules.systemd.systemd.sysusers] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``.
    """

    path: str

    def shell(self) -> str:
        return f"systemd-sysusers {shlex.quote(self.path)}"


async def dropin(
    ctx: OpContext,
    unit: str,
    filename: str,
    content: str,
    present: bool = True,
    daemon_reload: bool | None = None,
    restart: bool = False,
    no_block: bool = False,
    force: bool = False,
    global_scope: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Add/remove/update a systemd unit drop-in configuration file.

    Args:
        ctx (OpContext): Execution context for the operation.
        unit (str): The unit the drop-in extends (a bare name gets ``.service`` appended,
            any other systemd suffix is kept).
        filename (str): The drop-in name; the file is ``/etc/systemd/system/<unit>.d/<filename>.conf`` (or ``/etc/systemd/user/<unit>.d/<filename>.conf`` with
            ``global_scope``) and ``.conf`` is appended when missing.
        content (str): The drop-in's text content (the ``[Service]``/... override
            sections).
        present (bool, optional): Whether the drop-in file should exist. Defaults to
            True.
        daemon_reload (bool | None, optional): Reload the systemd daemon after a
            write/removal so the change takes effect. ``None`` defaults to True for
            system scope and False for global scope. Global scope cannot reload a
            manager, so an explicit True is rejected. Defaults to None.
        restart (bool, optional): Restart the unit after a write so the new drop-in
            is applied to the running process. Defaults to False.
        no_block (bool, optional): Add ``--no-block`` to the systemctl commands. Defaults
            to False.
        force (bool, optional): Add ``--force`` to the systemctl commands. Defaults to
            False.
        global_scope (bool, optional): Manage only the all-users unit-file tree
            under ``/etc/systemd/user``. No manager reload or restart is emitted; the change takes
            effect on a subsequent user-manager reload/login. Cannot be combined with
            ``user_mode``, ``machine`` or ``user_name``. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The spool transfer + elevated install (and, outside global scope, daemon-reload /
      restart) when the content differs, or a removal (+ daemon-reload outside global
      scope) when ``present=False`` and the file exists.

    Descriptor types yielded on changes: ``SystemdFileUploadCommand``, ``SystemdFileInstallCommand``, ``SystemdFileRemoveCommand``, ``SystemctlCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, systemd

        # Write a drop-in: the text is spooled to /tmp over scp, installed 0644 at
        # /etc/systemd/system/httpd.service.d/override.conf, then daemon-reloaded
        # (daemon_reload defaults to True), so the request needs sudo
        yield op(
            systemd.dropin,
            name="Give httpd more file descriptors",
            unit="httpd",
            filename="override",
            content="[Service]\\nLimitNOFILE=4096\\n",
            sudo=True,
        )

        # Apply the override to the running process as well (chains a restart)
        yield op(
            systemd.dropin,
            name="Harden sshd",
            unit="sshd",
            filename="harden",
            content="[Service]\\nProtectSystem=strict\\n",
            restart=True,
            sudo=True,
        )

        # Remove the drop-in again -- rm -f plus a daemon-reload
        yield op(
            systemd.dropin,
            name="Drop the httpd override",
            unit="httpd",
            filename="override",
            content="",  # required argument, unused when present=False
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_SystemdConfFile``.
        Early-return gates skip yielding when ``not present`` or ``current == content`` or ``current is None`` holds,
          leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``SystemdFileUploadCommand`` then ``SystemdFileInstallCommand`` then ``SystemdFileRemoveCommand``
          then ``SystemctlCommand``) and their ``shell()``/``transfer()`` methods render command lines when the
          driver materializes the plan, so value validation inside ``shell()`` fires at
          render time. Requests elevate command execution with ``sudo``/``su``/``doas``
          while transfers stay unprivileged.
    """

    # A reemote original. Idempotent through ``_SystemdConfFile`` (the
    # in-namespace content fact -- namespaces never import each other's
    # operations/facts): ``present=True`` writes only when the content differs
    # from what is already there, then chains ``daemon-reload`` (so systemd
    # re-reads the unit) and an optional ``restart`` (so the running process
    # picks up the override); ``present=False`` removes the file when it exists
    # and reloads. The write yields a ``SystemdFileUploadCommand`` transfer
    # spooling the text to ``/tmp`` over scp, then a ``SystemdFileInstallCommand``
    # running the elevated ``mkdir -p``/``cp``/``chmod 0644``/``rm`` install (the
    # ``dnf.repo`` pattern). ``global_scope`` switches the managed tree to
    # ``/etc/systemd/user`` but cannot chain a manager reload or restart because
    # ``systemctl --global`` supports unit-file operations only; per-user
    # home-directory drop-ins remain a ``files.edit`` recipe. Writing/removing
    # needs root: flag the request ``sudo=True`` (the transfer stays unprivileged
    # regardless).
    if global_scope:
        _validate_global_scope(
            global_scope,
            user_mode=kwargs.get("user_mode", False),
            machine=kwargs.get("machine"),
            user_name=kwargs.get("user_name"),
        )
    if global_scope and (restart or daemon_reload is True):
        raise ValueError(
            "global_scope drop-ins cannot chain daemon-reload or restart"
        )
    reload_manager = not global_scope if daemon_reload is None else daemon_reload
    unit = unit_name(unit)
    if not filename.endswith(".conf"):
        filename = f"{filename}.conf"
    config_root = "/etc/systemd/user" if global_scope else "/etc/systemd/system"
    path = f"{config_root}/{unit}.d/{filename}"
    command_scope = {"no_block": no_block, "force": force}
    current = await ctx.facts.get(_SystemdConfFile, path)

    if not present:
        if current is None:
            ctx.reason = f"drop-in already absent ({path})"
            return
        ctx.changed = True
        ctx.reason = f"drop-in {path} present, will remove"
        yield SystemdFileRemoveCommand(path=path)
        if reload_manager:
            yield SystemctlCommand(action="daemon-reload", **command_scope)
        return

    if current == content:
        ctx.reason = f"drop-in already up to date ({path})"
        return

    ctx.changed = True
    ctx.reason = f"drop-in {path} missing or differs from the desired content"
    spool = _spool_path(path)
    yield SystemdFileUploadCommand(content=content, dest=spool)
    yield SystemdFileInstallCommand(spool=spool, dest=path)
    if reload_manager:
        yield SystemctlCommand(action="daemon-reload", **command_scope)
    if restart:
        yield SystemctlCommand(action="restart", unit=unit, **command_scope)


async def tmpfiles(
    ctx: OpContext,
    filename: str,
    content: str,
    present: bool = True,
    global_scope: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Add/remove/update a ``tmpfiles.d`` configuration file.

    Args:
        ctx (OpContext): Execution context for the operation.
        filename (str): The config name; the file is ``/etc/tmpfiles.d/<filename>.conf`` and ``.conf`` is appended
            when missing.
        content (str): The tmpfiles.d text content (the type/path/mode/... rows).
        present (bool, optional): Whether the config file should exist. Defaults to
            True.
        global_scope (bool, optional): Unsupported; tmpfiles.d configuration is
            system-scope only. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The spool transfer + elevated install + ``systemd-tmpfiles --create`` when the content differs, or a
      removal when ``present=False`` and the file exists.

    Descriptor types yielded on changes: ``SystemdFileUploadCommand``, ``SystemdFileInstallCommand``, ``SystemdTmpfilesCommand``, ``SystemdFileRemoveCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, systemd

        # Declare a runtime directory: installs /etc/tmpfiles.d/myapp.conf 0644,
        # then applies it at once with systemd-tmpfiles --create <path>
        yield op(
            systemd.tmpfiles,
            name="Create the myapp runtime directory",
            filename="myapp",
            content="d /run/myapp 0755 root root -\\n",
            sudo=True,
        )

        # Remove the config file (runtime files it already created stay in place)
        yield op(
            systemd.tmpfiles,
            name="Remove the myapp tmpfiles config",
            filename="myapp",
            content="",  # required argument, unused when present=False
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_SystemdConfFile``.
        Early-return gates skip yielding when ``not present`` or ``current == content`` or ``current is None`` holds,
          leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``SystemdFileUploadCommand`` then ``SystemdFileInstallCommand`` then ``SystemdTmpfilesCommand``
          then ``SystemdFileRemoveCommand``) and their ``shell()``/``transfer()`` methods render command lines when the
          driver materializes the plan, so value validation inside ``shell()`` fires at
          render time. Requests elevate command execution with ``sudo``/``su``/``doas``
          while transfers stay unprivileged.
    """

    # A reemote original. Idempotent through ``_SystemdConfFile``:
    # ``present=True`` writes only when the content differs, then applies it
    # with ``systemd-tmpfiles --create <path>`` so the declared files and
    # directories are created immediately rather than at the next boot;
    # ``present=False`` removes the config file only (already-created runtime
    # files are not cleaned up -- ``systemd-tmpfiles --remove`` is a separate
    # concern). The write uses the same spool-transfer + elevated-install
    # pattern as ``dropin``. System-scope only (``/etc/tmpfiles.d``); writing
    # and applying need root: flag the request ``sudo=True``.
    if global_scope:
        raise ValueError("global_scope is not supported for tmpfiles")
    if not filename.endswith(".conf"):
        filename = f"{filename}.conf"
    path = f"/etc/tmpfiles.d/{filename}"
    current = await ctx.facts.get(_SystemdConfFile, path)

    if not present:
        if current is None:
            ctx.reason = f"tmpfiles config already absent ({path})"
            return
        ctx.changed = True
        ctx.reason = f"tmpfiles config {path} present, will remove"
        yield SystemdFileRemoveCommand(path=path)
        return

    if current == content:
        ctx.reason = f"tmpfiles config already up to date ({path})"
        return

    ctx.changed = True
    ctx.reason = f"tmpfiles config {path} missing or differs from the desired content"
    spool = _spool_path(path)
    yield SystemdFileUploadCommand(content=content, dest=spool)
    yield SystemdFileInstallCommand(spool=spool, dest=path)
    yield SystemdTmpfilesCommand(path=path)


async def sysusers(
    ctx: OpContext,
    filename: str,
    content: str,
    present: bool = True,
    global_scope: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Add/remove/update a ``sysusers.d`` configuration file.

    Args:
        ctx (OpContext): Execution context for the operation.
        filename (str): The config name; the file is ``/etc/sysusers.d/<filename>.conf`` and ``.conf`` is appended
            when missing.
        content (str): The sysusers.d text content (the type/name/id/... rows).
        present (bool, optional): Whether the config file should exist. Defaults to
            True.
        global_scope (bool, optional): Unsupported; sysusers.d configuration is
            system-scope only. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The spool transfer + elevated install + ``systemd-sysusers`` when the content differs, or a
      removal when ``present=False`` and the file exists.

    Descriptor types yielded on changes: ``SystemdFileUploadCommand``, ``SystemdFileInstallCommand``, ``SystemdSysusersCommand``, ``SystemdFileRemoveCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, systemd

        # Declare a system user: installs /etc/sysusers.d/myapp.conf 0644, then
        # applies it at once with systemd-sysusers <path>
        yield op(
            systemd.sysusers,
            name="Create the myapp system user",
            filename="myapp",
            content='u myapp - "My App" /nonexistent /sbin/nologin\\n',
            sudo=True,
        )

        # Remove the config file only -- systemd-sysusers has no removal verb, so
        # the account it created is left alone (delete it with server.user)
        yield op(
            systemd.sysusers,
            name="Remove the myapp sysusers config",
            filename="myapp",
            content="",  # required argument, unused when present=False
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_SystemdConfFile``.
        Early-return gates skip yielding when ``not present`` or ``current == content`` or ``current is None`` holds,
          leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``SystemdFileUploadCommand`` then ``SystemdFileInstallCommand`` then ``SystemdSysusersCommand``
          then ``SystemdFileRemoveCommand``) and their ``shell()``/``transfer()`` methods render command lines when the
          driver materializes the plan, so value validation inside ``shell()`` fires at
          render time. Requests elevate command execution with ``sudo``/``su``/``doas``
          while transfers stay unprivileged.
    """

    # A reemote original. Idempotent through ``_SystemdConfFile``:
    # ``present=True`` writes only when the content differs, then applies it
    # with ``systemd-sysusers <path>`` so the declared users and groups are
    # created immediately rather than at the next boot; ``present=False``
    # removes the config file only -- it does NOT delete the users/groups it
    # created (``systemd-sysusers`` has no removal verb; deleting accounts is a
    # ``server.user``/``userdel`` concern, documented deviation). The write uses
    # the same spool-transfer + elevated-install pattern as ``dropin``.
    # System-scope only (``/etc/sysusers.d``); writing and applying need root:
    # flag the request ``sudo=True``.
    if global_scope:
        raise ValueError("global_scope is not supported for sysusers")
    if not filename.endswith(".conf"):
        filename = f"{filename}.conf"
    path = f"/etc/sysusers.d/{filename}"
    current = await ctx.facts.get(_SystemdConfFile, path)

    if not present:
        if current is None:
            ctx.reason = f"sysusers config already absent ({path})"
            return
        ctx.changed = True
        ctx.reason = f"sysusers config {path} present, will remove"
        yield SystemdFileRemoveCommand(path=path)
        return

    if current == content:
        ctx.reason = f"sysusers config already up to date ({path})"
        return

    ctx.changed = True
    ctx.reason = f"sysusers config {path} missing or differs from the desired content"
    spool = _spool_path(path)
    yield SystemdFileUploadCommand(content=content, dest=spool)
    yield SystemdFileInstallCommand(spool=spool, dest=path)
    yield SystemdSysusersCommand(path=path)


# --- systemd.timer -----------------------------------------------------------


def _timer_unit_name(unit: str) -> str:
    """Normalize a timer name to a validated ``.timer`` unit name.

    Args:
        unit (str): The ``unit`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
        TypeError: When an argument has an unsupported type.
    """
    if not isinstance(unit, str):
        raise TypeError("unit must be a string")
    if not unit:
        raise ValueError("unit must be a non-empty systemd timer unit name")
    if unit.endswith(".timer"):
        name = unit
    elif unit.endswith(_UNIT_SUFFIXES):
        raise ValueError(f"unit must name a .timer unit, got {unit!r}")
    else:
        name = f"{unit}.timer"
    if not _UNIT_NAME_RE.fullmatch(name):
        raise ValueError(f"invalid systemd timer unit name: {unit!r}")
    return name


def _single_line(value: str, field: str) -> str:
    """Validate one rendered unit-file field value without line breaks.

    Args:
        value (str): The ``value`` parameter.
        field (str): The ``field`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
        TypeError: When an argument has an unsupported type.
    """
    if not isinstance(value, str):
        raise TypeError(f"{field} must be a string")
    if any(char in value for char in "\r\n\x00"):
        raise ValueError(f"{field} must be a single line without NUL bytes")
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field} must not be empty")
    if stripped.endswith("\\"):
        raise ValueError(f"{field} must not end with a backslash")
    return stripped


def _render_timer(
    on_calendar: str | tuple[str, ...],
    persistent: bool,
    description: str | None,
) -> str:
    """Render a [Timer] unit file from its typed fields.

    Args:
        on_calendar (str | tuple[str, ...]): The ``on_calendar`` parameter.
        persistent (bool): The ``persistent`` parameter.
        description (str | None): The ``description`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
        TypeError: When an argument has an unsupported type.
    """
    if not isinstance(persistent, bool):
        raise TypeError("persistent must be a bool")
    if isinstance(on_calendar, str):
        calendars = (on_calendar,)
    elif isinstance(on_calendar, tuple):
        if not on_calendar:
            raise ValueError("on_calendar must contain at least one schedule")
        calendars = on_calendar
    else:
        raise TypeError("on_calendar must be a string or a tuple of strings")
    lines: list[str] = []
    if description is not None:
        lines.extend(
            ["[Unit]", f"Description={_single_line(description, 'description')}", ""]
        )
    lines.append("[Timer]")
    for entry in calendars:
        if not isinstance(entry, str):
            raise TypeError("on_calendar entries must be strings")
        lines.append(f"OnCalendar={_single_line(entry, 'on_calendar')}")
    lines.append(f"Persistent={'true' if persistent else 'false'}")
    lines.extend(["", "[Install]", "WantedBy=timers.target", ""])
    return "\n".join(lines)


async def timer(
    ctx: OpContext,
    unit: str,
    on_calendar: str | tuple[str, ...] | None = None,
    persistent: bool = False,
    description: str | None = None,
    present: bool = True,
    daemon_reload: bool | None = None,
    no_block: bool = False,
    force: bool = False,
    global_scope: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Add/remove/update a systemd ``.timer`` unit file.

    Args:
        ctx (OpContext): Execution context for the operation.
        unit (str): The timer unit name (``backup`` gets ``.timer`` appended; an explicit
            ``.timer`` suffix is kept, any other systemd suffix is rejected).
        on_calendar (str | tuple[str, ...] | None, optional): The systemd calendar
            expression, or a tuple of expressions rendered as one ``OnCalendar=`` line each.
            Required when ``present=True``; ignored when ``present=False``. Defaults to None.
        persistent (bool, optional): Whether missed runs are caught up after
            downtime (``Persistent=true`` or ``Persistent=false``). Defaults to False.
        description (str | None, optional): Optional single-line ``[Unit]`` ``Description=``
            value. Defaults to None.
        present (bool, optional): Whether the timer unit file should exist. Defaults
            to True.
        daemon_reload (bool | None, optional): Reload the systemd daemon after a
            write/removal so the change takes effect. ``None`` defaults to True for
            system scope and False for global scope. Global scope cannot reload a
            manager, so an explicit True is rejected. Defaults to None.
        no_block (bool, optional): Add ``--no-block`` to the chained systemctl command.
            Defaults to False.
        force (bool, optional): Add ``--force`` to the chained systemctl command.
            Defaults to False.
        global_scope (bool, optional): Manage only the all-users unit-file tree
            under ``/etc/systemd/user``. No manager reload is emitted; the change takes effect on a
            subsequent user-manager reload/login. Cannot be combined with ``user_mode``,
            ``machine`` or ``user_name``. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The spool transfer + elevated install (and, outside global scope, daemon-reload)
      when the rendered unit file differs, or a removal (+ daemon-reload outside global
      scope) when ``present=False`` and the file exists.

    Descriptor types yielded on changes: ``SystemdFileUploadCommand``, ``SystemdFileInstallCommand``, ``SystemdFileRemoveCommand``, ``SystemctlCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        TypeError: When an argument has an unsupported type.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, systemd

        # Write /etc/systemd/system/backup.timer 0644 from typed fields, then
        # daemon-reload (daemon_reload defaults to True), so the request needs sudo
        yield op(
            systemd.timer,
            name="Schedule the nightly backup",
            unit="backup",
            on_calendar="*-*-* 02:00:00",
            persistent=True,
            description="Nightly backup",
            sudo=True,
        )

        # A tuple renders one OnCalendar= line per schedule
        yield op(
            systemd.timer,
            name="Refresh the cache on weekdays and at the weekend",
            unit="cache-refresh.timer",
            on_calendar=("Mon..Fri *-*-* 06:00:00", "Sat,Sun *-*-* 12:00:00"),
            persistent=True,
            sudo=True,
        )

        # Remove the timer unit file again -- rm -f plus a daemon-reload
        yield op(
            systemd.timer,
            name="Drop the backup timer",
            unit="backup",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_SystemdConfFile``.
        Early-return gates skip yielding when ``not present`` or ``current == content`` or ``current is None`` holds,
          leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``SystemdFileUploadCommand`` then ``SystemdFileInstallCommand`` then ``SystemdFileRemoveCommand``
          then ``SystemctlCommand``) and their ``shell()``/``transfer()`` methods render command lines when the
          driver materializes the plan, so value validation inside ``shell()`` fires at
          render time. Requests elevate command execution with ``sudo``/``su``/``doas``
          while transfers stay unprivileged.
    """

    # A reemote original. The unit file is rendered from typed ``on_calendar``
    # and ``persistent`` fields and made idempotent through ``_SystemdConfFile``
    # (the same in-namespace content fact the drop-in/tmpfiles/sysusers writers
    # use). A changed write yields the spool-transfer + elevated-install pair and
    # chains daemon-reload so systemd re-reads the timer; removal deletes the
    # file and reloads. ``global_scope`` manages the all-users tree under
    # ``/etc/systemd/user`` and cannot chain a manager reload because
    # ``systemctl --global`` supports unit-file operations only. Flag the
    # request ``sudo=True`` for the root-owned install/removal.
    if not isinstance(present, bool):
        raise TypeError("present must be a bool")
    if not isinstance(persistent, bool):
        raise TypeError("persistent must be a bool")
    if daemon_reload is not None and not isinstance(daemon_reload, bool):
        raise TypeError("daemon_reload must be a bool or None")
    if global_scope:
        _validate_global_scope(
            global_scope,
            user_mode=kwargs.get("user_mode", False),
            machine=kwargs.get("machine"),
            user_name=kwargs.get("user_name"),
        )
    if global_scope and daemon_reload is True:
        raise ValueError("global_scope timers cannot chain daemon-reload")
    reload_manager = not global_scope if daemon_reload is None else daemon_reload
    unit = _timer_unit_name(unit)
    config_root = "/etc/systemd/user" if global_scope else "/etc/systemd/system"
    path = f"{config_root}/{unit}"
    command_scope = {"no_block": no_block, "force": force}

    if present:
        if on_calendar is None:
            raise ValueError("systemd.timer requires on_calendar unless present=False")
        content = _render_timer(on_calendar, persistent, description)
    else:
        content = ""

    current = await ctx.facts.get(_SystemdConfFile, path)

    if not present:
        if current is None:
            ctx.reason = f"timer already absent ({path})"
            return
        ctx.changed = True
        ctx.reason = f"timer {path} present, will remove"
        yield SystemdFileRemoveCommand(path=path)
        if reload_manager:
            yield SystemctlCommand(action="daemon-reload", **command_scope)
        return

    if current == content:
        ctx.reason = f"timer already up to date ({path})"
        return

    ctx.changed = True
    ctx.reason = f"timer {path} missing or differs from the desired content"
    spool = _spool_path(path)
    yield SystemdFileUploadCommand(content=content, dest=spool)
    yield SystemdFileInstallCommand(spool=spool, dest=path)
    if reload_manager:
        yield SystemctlCommand(action="daemon-reload", **command_scope)


# --- systemd.preset ----------------------------------------------------------


async def preset(
    ctx: OpContext,
    unit: str | None = None,
    all_units: bool = False,
    user_mode: bool = False,
    machine: str | None = None,
    user_name: str | None = None,
    no_block: bool = False,
    force: bool = False,
    global_scope: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Apply a unit's preset policy (enable/disable per the vendor preset).

    Args:
        ctx (OpContext): Execution context for the operation.
        unit (str | None, optional): The unit to preset (a bare name gets ``.service``
            appended). Required unless ``all_units=True``. Defaults to None.
        all_units (bool, optional): Apply presets to every unit (``systemctl preset-all``) instead of
            a single unit. Defaults to False.
        user_mode (bool, optional): Use the per-user systemd manager (``systemctl --user``).
            Defaults to False.
        machine (str | None, optional): Connect to a named machine's systemd
            (``--machine=<machine>``). Defaults to None.
        user_name (str | None, optional): Connect to a specific user's systemd
            session. Defaults to None.
        no_block (bool, optional): Add ``--no-block``. Defaults to False.
        force (bool, optional): Add ``--force``. Defaults to False.
        global_scope (bool, optional): Use ``systemctl --global`` for the all-users unit-file
            preset policy. Cannot be combined with ``user_mode``, ``machine`` or ``user_name``. Defaults
            to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    systemctl preset-all
    systemctl --user
    systemctl --global
    systemctl preset <unit>
    ```

    A ``systemctl preset <unit>`` command only when the unit's state differs from its preset policy, or a
      stateless ``systemctl preset-all`` when ``all_units=True``.

    Descriptor types yielded on changes: ``SystemctlCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, systemd

        # Apply one unit's vendor preset  ->  systemctl preset httpd.service
        # (idempotent: only when the unit's state differs from its preset policy)
        yield op(systemd.preset, name="Apply the httpd preset", unit="httpd", sudo=True)

        # Apply presets to every unit instead -- stateless, always runs
        # ->  systemctl preset-all
        yield op(
            systemd.preset,
            name="Reset every boot state to the vendor preset",
            all_units=True,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`SystemdUnitFiles`][reemote.modules.systemd.systemd.SystemdUnitFiles].
        Early-return gates skip yielding when ``all_units`` or ``entry is None`` holds, leaving
          ``ctx.changed`` unset for that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``preset-all``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``SystemctlCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original. ``all_units=True`` is stateless and non-idempotent
    # (like ``daemon_reload``): it always yields ``preset-all``. Otherwise the
    # operation reads ``SystemdUnitFiles`` and yields ``preset <unit>`` only
    # when the unit's current ``state`` differs from its ``preset`` policy
    # (``enabled``/``disabled``); a unit whose state already matches, or whose
    # preset is empty (no policy), is a no-op, and a unit absent from the table
    # is reported rather than preset blindly. A request with neither a unit nor
    # ``all_units`` raises ``ValueError``. The scope flags are forwarded to both
    # the fact read and the descriptor. Needs root for a system manager: flag
    # the request ``sudo=True``.
    _validate_global_scope(
        global_scope, user_mode=user_mode, machine=machine, user_name=user_name
    )
    scope = {
        "user_mode": user_mode,
        "machine": machine,
        "user_name": user_name,
        "global_scope": global_scope,
    }
    command_scope = {**scope, "no_block": no_block, "force": force}

    if all_units:
        ctx.changed = True
        ctx.reason = "preset-all"
        yield SystemctlCommand(action="preset-all", **command_scope)
        return

    if unit is None:
        raise ValueError("systemd.preset requires a unit unless all_units=True")

    unit = unit_name(unit)
    files = await ctx.facts.get(SystemdUnitFiles, **scope)
    entry = files.get(unit)
    if entry is None:
        ctx.reason = f"{unit} not found in unit files"
        return

    policy = entry["preset"]
    state = entry["state"]
    if policy in ("enabled", "disabled") and state != policy:
        ctx.changed = True
        ctx.reason = f"{unit} state {state} differs from preset {policy}, will preset"
        yield SystemctlCommand(action="preset", unit=unit, **command_scope)
    else:
        ctx.reason = f"{unit} already matches its preset ({policy or 'none'})"


__all__ = [
    "SystemctlCommand",
    "SystemdDependencies",
    "SystemdEnabled",
    "SystemdFailedUnit",
    "SystemdFailedUnits",
    "SystemdFileInstallCommand",
    "SystemdFileRemoveCommand",
    "SystemdFileUploadCommand",
    "SystemdNeedDaemonReload",
    "SystemdServiceEnabled",
    "SystemdServiceState",
    "SystemdStatus",
    "SystemdSystemState",
    "SystemdSysusersCommand",
    "SystemdTimer",
    "SystemdTimers",
    "SystemdTmpfilesCommand",
    "SystemdUnitFile",
    "SystemdUnitFiles",
    "SystemdUnitProperties",
    "SystemdUnitStatus",
    "SystemdVersion",
    "SystemdVersionInfo",
    "daemon_reload",
    "dropin",
    "mask",
    "preset",
    "reset_failed",
    "service",
    "sysusers",
    "timer",
    "tmpfiles",
    "unit_name",
]