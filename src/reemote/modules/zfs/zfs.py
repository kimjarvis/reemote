# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# ZFS pools, datasets and the datasets grouped by type, plus operations for
# managing filesystems, snapshots, volumes, clones and their properties.
#
# All property values stay raw strings, the property source column is ignored, and
# mappings are sorted by object name. Facts are phase-unaware and only read; operations
# compare those facts and yield frozen command descriptors. Each property-table read is
# two-tier: the login user first, then an elevated re-read through the host's own
# escalation tool when OpenZFS refuses the unprivileged read (``zpool get``/``zfs get``
# require root on some hosts).

import re
import warnings
from collections.abc import AsyncGenerator, Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from shlex import quote
from typing import Any

from ...commands import Command
from ...core import OpContext
from ...hosts import (
    CommandError,
    CommandNotFoundError,
    Host,
    PrivilegeUnavailableError,
)
from ...trace import load_fact

# --- Facts -------------------------------------------------------------------


#: Diagnostic fragments OpenZFS prints when the login user may not read the
#: pool/dataset property tables (e.g. Ubuntu's ``Permission denied the ZFS
#: utilities must be run as root.``). Matched case-insensitively on combined
#: stdout/stderr; an empty table is real state, never a denial.
_ZFS_DENIAL_MARKERS = (
    "permission denied",
    "operation not permitted",
    "must be run as root",
    "must be root",
    "need to be root",
    "a password is required",
    "not authorized",
)


async def _read_zfs_props(host: Host, command: str) -> str:
    """Run one ZFS property-table command, re-reading elevated on a denial.

    Two-tier read: the login user first through ``run_shell_result`` so stderr and the exit status
      stay visible. Exit 127 stays ``CommandNotFoundError`` (a missing binary must never parse as empty
      state) and any other non-zero exit that is not a denial raises ``CommandError`` instead of
      masquerading as an empty table. A denial re-reads through ``run_shell_privileged_auto`` -- the host's
      own escalation tool from the inventory's privilege data, never a literal sudo --
      so a sudo-less target does not abort. A host with nothing to elevate with is
      unobservable rather than refused: the login tier's own output stands.

    Args:
        host (Host): The ``host`` parameter.
        command (str): The ``command`` parameter.

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        CommandError: When a yielded command exits with a non-zero status.
    """
    result = await host.run_shell_result(command, tolerated_exit=True)
    if result.exit_status == 127:
        raise CommandNotFoundError(
            host.name, command, result.exit_status, result.stderr
        )
    stdout = result.stdout or ""
    stderr = result.stderr or ""
    if any(
        marker in f"{stdout}\n{stderr}".lower() for marker in _ZFS_DENIAL_MARKERS
    ):
        try:
            return await host.run_shell_privileged_auto(command)
        except PrivilegeUnavailableError:
            return stdout
    if result.exit_status != 0:
        raise CommandError(host.name, command, result.exit_status, stderr)
    return stdout


def _process_zfs_props_table(output: Iterable[str]) -> dict[str, dict[str, str]]:
    """Parse tab-separated ``name property value source`` rows.

    The source column is deliberately not part of the returned mapping; a later row
      for the same object/property replaces the earlier value.

    Args:
        output (Iterable[str]): The ``output`` parameter.
    """
    datasets: dict[str, dict[str, str]] = {}
    for raw_line in output:
        line = raw_line.rstrip("\r\n")
        if not line.strip():
            continue
        fields = line.split("\t")
        if len(fields) != 4:
            continue
        dataset, prop, value, _source = fields
        if not dataset or not prop:
            continue
        datasets.setdefault(dataset, {})[prop] = value
    return {name: datasets[name] for name in sorted(datasets)}


class ZfsPools:
    """The properties of each ZFS storage pool.

    **Commands:**

    ```bash
    zpool get -H all
    ```

    **Returns:**

    ``dict[str, dict[str, str]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Empty output reads as ``{}``, its ``default``. A root-only host (Ubuntu's zpool
          refuses non-root reads) re-reads the table elevated through the host's own
          escalation tool.

        Transport uses fact composition over sibling reads.
    """

    # Mirrors pyinfra's ``zfs.ZfsPools``: every pool/property row becomes one
    # string-valued property. pyinfra's ``requires_command = "zpool"`` gate is
    # deliberately dropped, so a missing binary exits 127 and raises
    # ``CommandNotFoundError``. Empty output reads as ``{}``, its ``default``.
    # A root-only host (Ubuntu's zpool refuses non-root reads) re-reads the
    # table elevated through the host's own escalation tool.

    #: Shell used to gather the value over SSH.
    COMMAND = "zpool get -H all"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, dict[str, str]]:
        """Parse ``zpool get -H all`` rows into a sorted property mapping.

        """
        return _process_zfs_props_table(output)

    @classmethod
    async def process(cls, host: Host) -> dict[str, dict[str, str]]:
        state = getattr(host, "zfs_pools", None)
        if state is not None:
            # SimulatedHost seam: copy both mapping levels so callers cannot
            # mutate the in-memory pool state.
            return {name: dict(state[name]) for name in sorted(state)}
        stdout = await _read_zfs_props(host, cls.COMMAND)
        return cls.parse(stdout.splitlines())


class ZfsDatasets:
    """The properties of each ZFS dataset, snapshot and volume.

    **Commands:**

    ```bash
    zfs get -H all
    ```

    **Returns:**

    ``dict[str, dict[str, str]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Empty output reads as ``{}``. A root-only host (Ubuntu's zfs refuses non-root
          reads) re-reads the table elevated through the host's own escalation tool.

        Transport uses fact composition over sibling reads.
    """

    # Mirrors pyinfra's ``zfs.ZfsDatasets`` and supplies the data for its three
    # short facts. Both pyinfra's ``requires_command = "zfs"`` gate and its
    # ``KernelModules`` precondition are deliberately dropped: the bare command
    # reports a missing binary through ``CommandNotFoundError``, while a present
    # binary with no loaded module reports its own failure rather than being
    # hidden behind an extra fact read. Empty output reads as ``{}``. A
    # root-only host (Ubuntu's zfs refuses non-root reads) re-reads the table
    # elevated through the host's own escalation tool.

    #: Shell used to gather the value over SSH.
    COMMAND = "zfs get -H all"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, dict[str, str]]:
        """Parse ``zfs get -H all`` rows into a sorted property mapping.

        """
        return _process_zfs_props_table(output)

    @classmethod
    async def process(cls, host: Host) -> dict[str, dict[str, str]]:
        state = getattr(host, "zfs_datasets", None)
        if state is not None:
            # SimulatedHost seam: the three type projections share this store,
            # so they cannot disagree with the unfiltered dataset fact.
            return {name: dict(state[name]) for name in sorted(state)}
        stdout = await _read_zfs_props(host, cls.COMMAND)
        return cls.parse(stdout.splitlines())


def _dataset_type_mapping(
    datasets: dict[str, dict[str, str]], dataset_type: str
) -> dict[str, dict[str, str]]:
    """Copy the datasets whose ``type`` property equals ``dataset_type``.

    Args:
        datasets (dict[str, dict[str, str]]): The ``datasets`` parameter.
        dataset_type (str): The ``dataset_type`` parameter.
    """
    return {
        name: dict(props)
        for name, props in sorted(datasets.items())
        if props.get("type") == dataset_type
    }


class ZfsFilesystems:
    """The ZFS datasets whose type is ``filesystem``.

    **Commands:**

    ```bash
    zfs get -H all
    ```

    **Returns:**

    ``dict[str, dict[str, str]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        In reemote a short fact composes its sibling, so this issues exactly one shell
          and has no seam of its own; simulated projections share ``zfs_datasets``.

        Transport uses fact composition over sibling reads.
    """

    # pyinfra's ``ShortFactBase`` projection over ``ZfsDatasets``. In reemote a
    # short fact composes its sibling, so this issues exactly one shell and has
    # no seam of its own; simulated projections share ``zfs_datasets``.

    @classmethod
    async def process(cls, host: Host) -> dict[str, dict[str, str]]:
        return _dataset_type_mapping(await load_fact(ZfsDatasets, host), "filesystem")


class ZfsSnapshots:
    """The ZFS datasets whose type is ``snapshot``.

    **Commands:**

    ```bash
    zfs get -H all
    ```

    **Returns:**

    ``dict[str, dict[str, str]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The shared dataset seam keeps this projection consistent with [`ZfsDatasets`][reemote.modules.zfs.zfs.ZfsDatasets].

        Transport uses fact composition over sibling reads.
    """

    # pyinfra's ``ShortFactBase`` projection over ``ZfsDatasets``. The shared
    # dataset seam keeps this projection consistent with ``ZfsDatasets``.

    @classmethod
    async def process(cls, host: Host) -> dict[str, dict[str, str]]:
        return _dataset_type_mapping(await load_fact(ZfsDatasets, host), "snapshot")


class ZfsVolumes:
    """The ZFS datasets whose type is ``volume``.

    **Commands:**

    ```bash
    zfs get -H all
    ```

    **Returns:**

    ``dict[str, dict[str, str]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The shared dataset seam keeps this projection consistent with [`ZfsDatasets`][reemote.modules.zfs.zfs.ZfsDatasets].

        Transport uses fact composition over sibling reads.
    """

    # pyinfra's ``ShortFactBase`` projection over ``ZfsDatasets``. The shared
    # dataset seam keeps this projection consistent with ``ZfsDatasets``.

    @classmethod
    async def process(cls, host: Host) -> dict[str, dict[str, str]]:
        return _dataset_type_mapping(await load_fact(ZfsDatasets, host), "volume")


# --- Operations --------------------------------------------------------------


_CREATE_ONLY_PROPERTIES = frozenset(
    {
        "casesensitivity",
        "encryption",
        "keyformat",
        "normalization",
        "pbkdf2iters",
        "utf8only",
        "volblocksize",
    }
)
_SIZE_PROPERTIES = frozenset(
    {
        "quota",
        "recordsize",
        "refquota",
        "refreservation",
        "reservation",
        "special_small_blocks",
        "volblocksize",
        "volsize",
    }
)
_SIZE_SUFFIXES = "BKMGTPEZ"
_SIZE_RE = re.compile(
    r"(?P<number>\d+(?:\.\d+)?)(?:(?P<suffix>[KMGTPEZ])(?:i?B)?|B)?",
    re.IGNORECASE,
)
_CREATE_ONLY_MISMATCH_MODES = frozenset({"fail", "warn", "ignore"})


def _normalize_property_value(value: Any) -> str:
    """Render property values using ZFS's canonical boolean spelling.

    Args:
        value (Any): The ``value`` parameter.
    """
    if isinstance(value, bool):
        return "on" if value else "off"
    return str(value)


def _normalize_size_value(prop: str, value: str | None) -> str | None:
    """Normalize human-readable size properties to byte-count strings.

    Args:
        prop (str): The ``prop`` parameter.
        value (str | None): The ``value`` parameter.
    """
    if value is None or prop not in _SIZE_PROPERTIES:
        return value
    match = _SIZE_RE.fullmatch(value)
    if not match:
        return value
    suffix = (match.group("suffix") or "B").upper()
    multiplier = 1024 ** _SIZE_SUFFIXES.index(suffix)
    return str(int(Decimal(match.group("number")) * multiplier))


def _property_values_equal(prop: str, current: str | None, requested: str) -> bool:
    """Compare a property using size normalization where ZFS supports it.

    Args:
        prop (str): The ``prop`` parameter.
        current (str | None): The ``current`` parameter.
        requested (str): The ``requested`` parameter.
    """
    return _normalize_size_value(prop, current) == _normalize_size_value(prop, requested)


def _validate_create_only_mismatch(mode: str) -> None:
    """Run the ``zfs._validate_create_only_mismatch`` helper.

    Args:
        mode (str): The ``mode`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if mode not in _CREATE_ONLY_MISMATCH_MODES:
        choices = ", ".join(sorted(_CREATE_ONLY_MISMATCH_MODES))
        raise ValueError(f"create_only_mismatch must be one of: {choices}")


def _validate_clone_options(sparse: bool | None, volume_size: str | None) -> None:
    """Run the ``zfs._validate_clone_options`` helper.

    Args:
        sparse (bool | None): The ``sparse`` parameter.
        volume_size (str | None): The ``volume_size`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if sparse or volume_size:
        raise ValueError("cannot specify sparse or volume_size when cloning")


def _handle_create_only_mismatch(
    mode: str, prop: str, current: str | None, requested: str
) -> None:
    """Apply Ansible's fail/warn/ignore policy for immutable properties.

    Args:
        mode (str): The ``mode`` parameter.
        prop (str): The ``prop`` parameter.
        current (str | None): The ``current`` parameter.
        requested (str): The ``requested`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if mode == "ignore":
        return
    message = (
        f"Property {prop} can only be set when the dataset is created, "
        f"current value {current!r} differs from requested value {requested!r}"
    )
    if mode == "fail":
        raise ValueError(message)
    warnings.warn(message, UserWarning, stacklevel=3)


@dataclass(frozen=True)
class ZfsDatasetCommand(Command):
    """Create, clone, update or destroy a ZFS dataset.

    Every argument is shell-quoted individually. Clones place the origin before the
      destination, and dependent destruction renders ``-R``.

    Yielded by ``_dataset_commands`` when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``dataset_name``, ``properties``, ``recursive``, ``sparse``, ``volume_size``, ``origin``,
      ``destroy_dependents``.
    """

    action: str
    dataset_name: str
    properties: tuple[tuple[str, str], ...] = ()
    recursive: bool = False
    sparse: bool = False
    volume_size: str | None = None
    origin: str | None = None
    destroy_dependents: bool = False

    def shell(self) -> str:
        if self.action == "set":
            assignments = " ".join(
                quote(f"{key}={value}") for key, value in self.properties
            )
            return f"zfs set {assignments} {quote(self.dataset_name)}"
        if self.action == "destroy":
            if self.destroy_dependents:
                recursive = " -R"
            else:
                recursive = " -r" if self.recursive else ""
            return f"zfs destroy{recursive} {quote(self.dataset_name)}"
        if self.action == "clone":
            _validate_clone_options(self.sparse, self.volume_size)
        parts = ["zfs", "clone" if self.action == "clone" else "create"]
        for key, value in self.properties:
            parts.extend(["-o", quote(f"{key}={value}")])
        if self.recursive:
            parts.append("-p")
        if self.sparse:
            parts.append("-s")
        if self.volume_size:
            parts.extend(["-V", quote(self.volume_size)])
        if self.action == "clone":
            if not self.origin:
                raise ValueError("clone command requires an origin snapshot")
            parts.append(quote(self.origin))
        parts.append(quote(self.dataset_name))
        return " ".join(parts)


@dataclass(frozen=True)
class ZfsSnapshotCommand(Command):
    """Command descriptor for ``_dataset_commands``.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``snapshot_name``, ``properties``, ``recursive``.
    """

    snapshot_name: str
    properties: tuple[tuple[str, str], ...] = ()
    recursive: bool = False

    def shell(self) -> str:
        parts = ["zfs", "snap"]
        for key, value in self.properties:
            parts.extend(["-o", quote(f"{key}={value}")])
        if self.recursive:
            parts.append("-r")
        parts.append(quote(self.snapshot_name))
        return " ".join(parts)


def _merge_properties(
    properties: Mapping[str, str] | tuple[tuple[str, str], ...] | None,
    extra_props: Mapping[str, Any],
) -> tuple[tuple[str, str], ...]:
    """Run the ``zfs._merge_properties`` helper.

    Args:
        properties (Mapping[str, str] | tuple[tuple[str, str], ...] | None): The
            ``properties`` parameter.
        extra_props (Mapping[str, Any]): The ``extra_props`` parameter.

    Raises:
        TypeError: When an argument has an unsupported type.
    """
    if properties is not None and not isinstance(properties, (Mapping, tuple)):
        raise TypeError("properties must be a mapping or tuple of (key, value) pairs")
    merged = dict(properties or {})
    merged.update(extra_props)
    return tuple(
        (str(key), _normalize_property_value(value)) for key, value in merged.items()
    )


async def _dataset_commands(
    ctx: OpContext,
    dataset_name: str,
    present: bool,
    recursive: bool,
    sparse: bool | None,
    volume_size: str | None,
    properties: tuple[tuple[str, str], ...],
    *,
    snapshot: bool = False,
    destroy_recursive: bool | None = None,
    origin: str | None = None,
    create_only_mismatch: str = "fail",
    destroy_dependents: bool = False,
) -> AsyncGenerator[Command]:
    """Run the ``zfs._dataset_commands`` operation.

    Args:
        ctx (OpContext): Execution context for the operation.
        dataset_name (str): The ``dataset_name`` parameter.
        present (bool): The ``present`` parameter.
        recursive (bool): The ``recursive`` parameter.
        sparse (bool | None): The ``sparse`` parameter.
        volume_size (str | None): The ``volume_size`` parameter.
        properties (tuple[tuple[str, str], ...]): The ``properties`` parameter.
        snapshot (bool, optional): The ``snapshot`` parameter. Defaults to False.
        destroy_recursive (bool | None, optional): The ``destroy_recursive`` parameter. Defaults
            to None.
        origin (str | None, optional): The ``origin`` parameter. Defaults to None.
        create_only_mismatch (str, optional): The ``create_only_mismatch`` parameter. Defaults to
            'fail'.
        destroy_dependents (bool, optional): The ``destroy_dependents`` parameter. Defaults to
            False.

    **Commands yielded:**

    Descriptor types yielded on changes: ``ZfsSnapshotCommand``, ``ZfsDatasetCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
    """
    _validate_create_only_mismatch(create_only_mismatch)
    if origin and "@" in dataset_name:
        raise ValueError("cannot specify origin when operating on a snapshot")

    fact = ZfsSnapshots if snapshot else ZfsDatasets
    datasets = await ctx.facts.get(fact)
    existing = datasets.get(dataset_name)
    noop_msg = f"{dataset_name} is already {'present' if present else 'absent'}"

    if present and existing is None:
        if snapshot:
            command = ZfsSnapshotCommand(
                dataset_name, properties=properties, recursive=recursive
            )
            ctx.reason = f"{dataset_name} is absent, will create snapshot"
        elif origin:
            _validate_clone_options(sparse, volume_size)
            command = ZfsDatasetCommand(
                "clone",
                dataset_name,
                properties=properties,
                recursive=recursive,
                sparse=bool(sparse),
                volume_size=volume_size,
                origin=origin,
            )
            ctx.reason = f"{dataset_name} is absent, will clone from {origin}"
        else:
            command = ZfsDatasetCommand(
                "create",
                dataset_name,
                properties=properties,
                recursive=recursive,
                sparse=bool(sparse),
                volume_size=volume_size,
            )
            ctx.reason = f"{dataset_name} is absent, will create"
        ctx.changed = True
        yield command
        return

    if present and existing is not None:
        changed_properties: list[tuple[str, str]] = []
        warned_properties: list[str] = []
        for key, value in properties:
            current = existing.get(key)
            if key in _CREATE_ONLY_PROPERTIES:
                if not _property_values_equal(key, current, value):
                    _handle_create_only_mismatch(
                        create_only_mismatch, key, current, value
                    )
                    if create_only_mismatch == "warn":
                        warned_properties.append(key)
            elif not _property_values_equal(key, current, value):
                changed_properties.append((key, value))
        if changed_properties:
            ctx.changed = True
            ctx.reason = f"{dataset_name} properties differ, will update"
            if warned_properties:
                ctx.reason += (
                    "; create-only properties left unchanged: "
                    + ", ".join(warned_properties)
                )
            yield ZfsDatasetCommand(
                "set", dataset_name, properties=tuple(changed_properties)
            )
        elif warned_properties:
            ctx.reason = (
                f"{noop_msg}; create-only properties left unchanged: "
                + ", ".join(warned_properties)
            )
        else:
            ctx.reason = noop_msg
        return

    if not present and existing is not None:
        ctx.changed = True
        ctx.reason = f"{dataset_name} is present, will destroy"
        yield ZfsDatasetCommand(
            "destroy",
            dataset_name,
            recursive=recursive if destroy_recursive is None else destroy_recursive,
            destroy_dependents=destroy_dependents,
        )
        return

    ctx.reason = noop_msg


async def dataset(
    ctx: OpContext,
    dataset_name: str,
    present: bool = True,
    recursive: bool = False,
    sparse: bool | None = None,
    volume_size: str | int | None = None,
    properties: Mapping[str, str] | tuple[tuple[str, str], ...] | None = None,
    origin: str | None = None,
    create_only_mismatch: str = "fail",
    destroy_dependents: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Create, clone, destroy or set properties on a ZFS dataset.

    Args:
        ctx (OpContext): Execution context for the operation.
        dataset_name (str): Name of the dataset, snapshot or volume to manage.
        present (bool, optional): Whether the dataset should exist. Defaults to
            True.
        recursive (bool, optional): Create parent datasets or destroy children.
            Defaults to False.
        sparse (bool | None, optional): Create a sparse volume. Defaults to None.
        volume_size (str | int | None, optional): Size passed to ``zfs create -V``. Defaults
            to None.
        properties (Mapping[str, str] | tuple[tuple[str, str], ...] | None, optional): ZFS properties to set.
            Use tuple pairs through ``op()`` so
            requests remain hashable. Defaults to None.
        origin (str | None, optional): Snapshot to clone when the dataset is absent.
            Defaults to None.
        create_only_mismatch (str, optional): Policy for differing create-only
            properties on an existing dataset: ``fail``, ``warn`` or ``ignore``. Defaults to
            'fail'.
        destroy_dependents (bool, optional): Destroy dependent clones as well as the
            dataset with ``zfs destroy -R``. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    zfs create -V
    zfs destroy -R
    ```

    Generated ZFS dataset commands.

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """

    # pyinfra ``zfs.dataset`` parity plus Ansible's clone and property policies.
    # ``present`` compares ZfsDatasets; absent objects create or clone, existing
    # objects update only differing writable properties, and destruction requires
    # an existing object. Creation-only operation options are ignored for an
    # existing object, while create-only ZFS properties follow Ansible's
    # fail/warn/ignore policy. ``**kwargs`` deliberately carries pyinfra's
    # ``extra_props`` shorthand (chosen by the developer), and the request should
    # be flagged ``sudo=True`` because ZFS mutates pool state. Properties must be
    # reusable across phases; one-shot iterators are rejected.
    merged = _merge_properties(properties, kwargs)
    async for command in _dataset_commands(
        ctx,
        dataset_name,
        present,
        recursive,
        sparse,
        None if not volume_size else str(volume_size),
        merged,
        origin=origin,
        create_only_mismatch=create_only_mismatch,
        destroy_dependents=destroy_dependents,
    ):
        yield command


async def snapshot(
    ctx: OpContext,
    snapshot_name: str,
    present: bool = True,
    recursive: bool = False,
    properties: Mapping[str, str] | tuple[tuple[str, str], ...] | None = None,
    create_only_mismatch: str = "fail",
    destroy_dependents: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Create, destroy or set properties on a ZFS snapshot.

    Args:
        ctx (OpContext): Execution context for the operation.
        snapshot_name (str): Snapshot name, including the ``@`` separator.
        present (bool, optional): Whether the snapshot should exist. Defaults to
            True.
        recursive (bool, optional): Snapshot child datasets. Defaults to False.
        properties (Mapping[str, str] | tuple[tuple[str, str], ...] | None, optional): ZFS properties to set.
            Use tuple pairs through ``op()`` so
            requests remain hashable. Defaults to None.
        create_only_mismatch (str, optional): Policy for differing create-only
            properties on an existing snapshot: ``fail``, ``warn`` or ``ignore``. Defaults to
            'fail'.
        destroy_dependents (bool, optional): Destroy dependent clones as well as the
            snapshot with ``zfs destroy -R``. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    zfs destroy -R
    ```

    Generated ZFS snapshot commands.

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """

    # pyinfra ``zfs.snapshot`` parity: a missing snapshot uses ``zfs snap``;
    # existing snapshots and destruction delegate to the same property/destroy
    # path as ``dataset``. As in pyinfra, ``recursive`` applies only to snapshot
    # creation, never to ordinary recursive destruction; ``destroy_dependents``
    # is the separate opt-in for ``zfs destroy -R``. The request should be flagged
    # ``sudo=True``.
    merged = _merge_properties(properties, kwargs)
    async for command in _dataset_commands(
        ctx,
        snapshot_name,
        present,
        recursive,
        None,
        None,
        merged,
        snapshot=True,
        destroy_recursive=False,
        create_only_mismatch=create_only_mismatch,
        destroy_dependents=destroy_dependents,
    ):
        yield command


async def volume(
    ctx: OpContext,
    volume_name: str,
    size: str | int,
    sparse: bool = False,
    present: bool = True,
    recursive: bool = False,
    properties: Mapping[str, str] | tuple[tuple[str, str], ...] | None = None,
    create_only_mismatch: str = "fail",
    destroy_dependents: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Create, destroy or set properties on a ZFS volume.

    Args:
        ctx (OpContext): Execution context for the operation.
        volume_name (str): Name of the volume to manage.
        size (str | int): Size passed to ``zfs create -V``.
        sparse (bool, optional): Create a sparse volume. Defaults to False.
        present (bool, optional): Whether the volume should exist. Defaults to True.
        recursive (bool, optional): Create parent datasets or destroy children.
            Defaults to False.
        properties (Mapping[str, str] | tuple[tuple[str, str], ...] | None, optional): ZFS properties to set.
            Use tuple pairs through ``op()`` so
            requests remain hashable. Defaults to None.
        create_only_mismatch (str, optional): Policy for differing create-only
            properties on an existing volume: ``fail``, ``warn`` or ``ignore``. Defaults to
            'fail'.
        destroy_dependents (bool, optional): Destroy dependent clones as well as the
            volume with ``zfs destroy -R``. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    zfs create -V
    zfs destroy -R
    ```

    Generated ZFS volume commands.

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """

    # pyinfra ``zfs.volume`` parity: ``dataset`` with ``volume_size=size``. Size is
    # creation-only, so changing it does not resize an existing volume. The
    # request should be flagged ``sudo=True``.
    merged = _merge_properties(properties, kwargs)
    async for command in _dataset_commands(
        ctx,
        volume_name,
        present,
        recursive,
        sparse,
        None if not size else str(size),
        merged,
        create_only_mismatch=create_only_mismatch,
        destroy_dependents=destroy_dependents,
    ):
        yield command


async def filesystem(
    ctx: OpContext,
    fs_name: str,
    present: bool = True,
    recursive: bool = False,
    properties: Mapping[str, str] | tuple[tuple[str, str], ...] | None = None,
    origin: str | None = None,
    create_only_mismatch: str = "fail",
    destroy_dependents: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Create, destroy or set properties on a ZFS filesystem.

    Args:
        ctx (OpContext): Execution context for the operation.
        fs_name (str): Name of the filesystem to manage.
        present (bool, optional): Whether the filesystem should exist. Defaults to
            True.
        recursive (bool, optional): Create parent datasets or destroy children.
            Defaults to False.
        properties (Mapping[str, str] | tuple[tuple[str, str], ...] | None, optional): ZFS properties to set.
            Use tuple pairs through ``op()`` so
            requests remain hashable. Defaults to None.
        origin (str | None, optional): Snapshot to clone when the filesystem is
            absent. Defaults to None.
        create_only_mismatch (str, optional): Policy for differing create-only
            properties on an existing filesystem: ``fail``, ``warn`` or ``ignore``. Defaults
            to 'fail'.
        destroy_dependents (bool, optional): Destroy dependent clones as well as the
            filesystem with ``zfs destroy -R``. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    zfs destroy -R
    ```

    Generated ZFS filesystem commands.

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """

    # pyinfra ``zfs.filesystem`` parity plus Ansible's clone and property policies:
    # the dataset operation without volume-creation options. The request should be
    # flagged ``sudo=True``.
    merged = _merge_properties(properties, kwargs)
    async for command in _dataset_commands(
        ctx,
        fs_name,
        present,
        recursive,
        None,
        None,
        merged,
        origin=origin,
        create_only_mismatch=create_only_mismatch,
        destroy_dependents=destroy_dependents,
    ):
        yield command


__all__ = [
    "ZfsDatasetCommand",
    "ZfsDatasets",
    "ZfsFilesystems",
    "ZfsPools",
    "ZfsSnapshotCommand",
    "ZfsSnapshots",
    "ZfsVolumes",
    "dataset",
    "filesystem",
    "snapshot",
    "volume",
]
