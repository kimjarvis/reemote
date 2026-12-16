# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure a sysctl setting (baseline server.sysctl parity).

This is a *usage* example, not part of the library. It is reemote's
strict-parity demonstration of the baseline's ``server.sysctl`` operation,
built from generic primitives: the persist half is a file edit fully
expressible with the ``files.edit`` content-transform primitive plus the
elevated ``files.move`` -- the two-run recipe shape ``server_op_locale.py``
used before ``server.locale`` was ported as a native spool-and-install
operation -- and the runtime half is a single
``sysctl key=value`` shell line this example defines itself over the
public raw ``StringCommand`` descriptor. The native ``sysctl`` module
(``sysctl.setting`` / ``sysctl.conf``) now supersedes this recipe for
everyday use; the recipe stays as the demonstration that the baseline's
semantics are expressible without a bespoke operation.

the baseline's ``server.sysctl(key, value, persist=False,
persist_file="/etc/sysctl.conf")`` normalizes ``value`` (a list joins with
spaces for the shell; digits become ints so the fact comparison matches),
reads the ``Sysctl`` fact for the key, runs ``sysctl 'key'='value'`` only
when the live value differs, and -- independently of that comparison --
ensures the line ``key = value`` in the persist file through ``files.line``
(match ``key[[:space:]]*=[[:space:]]*value``, replace with ``key = value``,
append when absent). The recipe mirrors all of that:

1. Two fact SNAPSHOTS: ``gather_fact`` reads ``Sysctl`` for the one key and
   ``FileContents`` of ``/etc/sysctl.conf`` from every host in the inventory
   (read-only SSH). The pure ``sysctl_persist_edit`` function performs the baseline's
   ``files.line`` lookup with a Python regex over the content -- reemote
   ships no grep-style ``FindInFile`` fact, and ``FileContents`` plus local
   parsing is its content-read convention.
2. Two independent skip gates on the frozen snapshots, matching the baseline's
   two independent decisions: the runtime gate (``sysctl_needed``) is
   the baseline's ``existing_value != value`` fact comparison on the normalized
   value; the persist gate compares the transformed content against the
   file's current text (the baseline's ``files.line`` no-ops when the exact
   ``key = value`` line is already present). A host can need either half,
   both or neither.
3. Run 1 applies the runtime value: the demo-side ``sysctl_set`` operation
   yields ``sysctl key=value`` (each side shell-quoted, the baseline's
   ``QuoteString`` parity), flagged with the family's escalator. reemote ships no
   generic "run a shell command" operation, so this example defines the
   stateless one-liner itself; the snapshot gate upstream decides whether
   it runs at all.
4. Run 2 spools: ``files.edit`` writes the desired sysctl.conf content to
   ``/tmp/sysctl.conf`` (login-user-writable). Each host's transform is
   built ONCE by the ``make_transform`` factory closing over the frozen
   desired content -- a stable callable across both phases, the
   determinism-safe split shown in
   ``examples/core/composition/two_deploy_split.py``.
5. Run 3 installs: ``files.move`` moves the spool file into ``/etc`` with
   ``overwrite=True``, elevated with the family's own tool. The edit and the
   move cannot share
   one deploy: ``files.move`` validates ``src`` in the prepare phase too,
   and prepare never sends, so the spool file must really exist first.

Deliberate deviations from the baseline, decided at migration time:

* The persist edit (``files.line``'s sed/echo) is replaced by the
  ``files.edit`` transform: the generic primitive expresses the edit
  without a bespoke operation, and reemote's transfers are unprivileged,
  so root-owned ``/etc/sysctl.conf`` is written through the
  spool-and-install vehicle instead of an elevated sed/echo. The baseline's
  timestamped sed backup dance goes with it.
* The line regex escapes the key and the value literally (``re.escape``);
  the baseline interpolates them raw into a grep pattern, where the ``.`` in
  ``fs.file-max`` would match any character. The POSIX ``[[:space:]]*``
  class is translated verbatim (minus the newline -- matching is per line).
* the baseline's ``files.line`` search semantics are kept: the pattern is
  unanchored, so a commented ``# key = value`` line matches and is
  normalized (uncommented) in place, and a longer value sharing the prefix
  (``key = 1000000``) matches too. A *stale* ``key = other`` line does NOT
  match and survives beside the new line, exactly like the baseline -- the last
  assignment wins when sysctl.conf is replayed at boot.
* The desired content always ends in one trailing newline (the recipe's
  ``"\\n".join(lines) + "\\n"`` house style), so a file missing its final
  newline is rewritten once even when the line itself is already correct.
* The runtime ``sysctl`` step is stateless like the baseline's yielded command;
  the baseline's noop message ("sysctl {key} is set to {value}") becomes the
  controller-side skip, printed from the frozen snapshot.

Re-running the whole script is a no-op once the live value and the persist
line both match: the snapshot gates skip every run. Reading the settings
back without changing anything is the companion
``examples/modules/sysctl/sysctl_sysctl.py`` example's job.

The run is self-restoring: a cleanup deploy in a ``finally`` restores the
earlier live sysctl value when this run changed it, restores the earlier
``/etc/sysctl.conf`` content (or removes the file when it was absent before),
and removes any leftover spool file. ``--check`` (``-c``) stops after the
read-only dry plans; it cannot plan Run 3 (install) because prepare validates
that the spool file already exists and check mode never creates it.

**Prerequisite.** The example reads and sets sysctl values and edits
``/etc/sysctl.conf``; it needs no package from ``provision_server.py`` and
does not provision anything itself.

The hosts come from the inventory file named by ``--inventory`` (e.g.
``inventory.json``), parsed as JSON and validated with ``validate_inventory``. The snapshot gathers fan out across
**every** host -- ``gather_fact`` takes no ``when`` parameter, and there is
nothing to exclude: a sysctl key is a sysctl key on the ``"Alpine"``,
``"Ubuntu"`` and ``"RedHat"`` families alike, so no name is printed on a
``== Skipped (when guard ...) ==`` line and no request below carries a ``when``
argument. Whether a host is *pending* is decided controller-side from its
frozen snapshot, not by family.

What does differ by family is the escalator. The Alpine demo host ships no
``sudo`` binary, so ``is_alpine`` (a static ``host.family`` read, never a
mutable fact, so both deploy phases decide alike) picks ``doas`` there and
``sudo`` on the Ubuntu and RedHat hosts; ``sysctl``, ``files.move`` and the
login-user spool write all work the same either way.

Run it with::

    uv run python examples/modules/server/server_op_sysctl.py --inventory inventory.json
"""

import asyncio
import json
import re
import shlex
import sys
from collections.abc import AsyncGenerator, Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    Command,
    CommandError,
    FileContents,
    Host,
    HostConnectionError,
    InventoryError,
    OpContext,
    OperationRequest,
    PrivilegeError,
    StringCommand,
    Sysctl,
    files,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# The shared provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_server`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_server import inventory_parser

# The setting to ensure: the baseline's documented example (fs.file-max=100000),
# persisted so it survives a reboot. persist=False would keep run 1 alone.
SYSCTL_KEY = "fs.file-max"
SYSCTL_VALUE: str | int | list[str | int] = 100000
PERSIST = True

# The baseline's default persist file, and the spool path: the basename
# ("sysctl.conf") is what files.move appends to /etc, landing the target.
PERSIST_FILE = "/etc/sysctl.conf"
SPOOL_PATH = "/tmp/sysctl.conf"

# Per-host spool transforms, filled ONCE in main between the snapshots and
# run 2: each is a stable callable closing over frozen desired content, so
# both phases of run 2 pass the identical object (OperationRequest compares
# the transform by value; a fresh closure per phase raises DeterminismError).
SPOOL_TRANSFORMS: dict[str, Callable[[str | None], str]] = {}

# No ``privilege`` entry is needed: the elevated steps assume passwordless sudo
# for the login user (passwordless ``doas -n`` on the Alpine host, which has no
# sudo at all); a password would come from ``privilege`` in the inventory,
# never the op.
def is_alpine(host: Host) -> bool:
    """Whether the host escalates with ``doas`` rather than ``sudo``.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- only the choice of
    elevation tool: the Alpine demo host has no ``sudo`` binary, so
    ``sysctl key=value`` and the ``files.move`` into ``/etc`` run under the
    ``doas -n`` its ``/etc/doas.conf`` allows, while the Ubuntu and RedHat
    hosts use ``sudo``.
    """
    return host.family == "Alpine"


def _try_int(value: str | int) -> int | str:
    """``int()`` that returns its input unchanged on failure.

    The baseline's ``try_int`` -- the operation side of the same coercion the
    ``Sysctl`` fact applies to its parsed values, so ``"2000"`` and ``2000``
    compare equal against the snapshot.
    """
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


def normalize_value(value: str | int | list[str | int]) -> tuple[str, Any]:
    """The baseline's ``server.sysctl`` value normalization, verbatim.

    Returns ``(string_value, normalized)``: ``string_value`` is the shell
    spelling (a list joins its items with single spaces), ``normalized`` is
    the comparison shape for the ``Sysctl`` fact -- each item ``try_int``-ed,
    a single-item list collapsing to a scalar, a whitespace-separated string
    splitting into a list, anything else a lone ``try_int``.
    """
    string_value = (
        " ".join(f"{v}" for v in value) if isinstance(value, list) else str(value)
    )
    if isinstance(value, list):
        normalized: Any = [_try_int(v) for v in value]
        if len(normalized) == 1:
            normalized = normalized[0]
    elif isinstance(value, str) and len(value.split()) > 1:
        normalized = [_try_int(v) for v in value.split()]
    else:
        normalized = _try_int(value)
    return string_value, normalized


# The shell spelling and comparison shape of the configured value, computed
# once at import: both deploy phases see the identical strings.
STRING_VALUE, NORMALIZED_VALUE = normalize_value(SYSCTL_VALUE)


def sysctl_persist_edit(content: str | None, key: str, string_value: str) -> str:
    """Pure sysctl.conf edit: ensure the ``key = value`` line.

    Mirrors the ``files.line`` call ``server.sysctl`` makes: search line
    ``key[[:space:]]*=[[:space:]]*{string_value}``, replacement
    ``key = {string_value}``. The search-style (unanchored) pattern
    matches every line containing ``key`` = ``string_value`` with optional
    surrounding spaces -- commented lines included -- and each match is
    normalized to ``key = string_value``; with no match the line is
    appended (an absent file, ``None`` content, reads as empty, the baseline's
    echo creating it). Stale ``key = other`` lines do not match and
    survive. The key and value are escaped literally (``re.escape``), the
    documented hardening over the baseline's raw BRE interpolation. The result
    always ends in one trailing newline and the edit is a fixpoint.
    """
    pattern = re.compile(
        rf"{re.escape(key)}[ \t\r\f\v]*=[ \t\r\f\v]*{re.escape(string_value)}"
    )
    replace = f"{key} = {string_value}"
    lines = (content or "").splitlines()
    matches = [i for i, line in enumerate(lines) if pattern.search(line)]
    if not matches:
        lines.append(replace)
    else:
        for i in matches:
            lines[i] = replace
    return "\n".join(lines) + "\n"


def sysctl_needed(sysctls: dict[str, Any], key: str, normalized: Any) -> bool:
    """The baseline's change condition on the ``Sysctl`` fact snapshot.

    Apply only when the live value differs from the normalized desired
    value (an absent key reads as ``None`` and always differs) -- the fact
    comparison that makes the baseline's operation idempotent, moved to the gap
    between runs. An unknown key on a real host reads as absent too: the
    ``sysctl`` command then fails loudly rather than silently no-opping.
    """
    return sysctls.get(key) != normalized


def make_transform(content: str) -> Callable[[str | None], str]:
    """Build a spool transform returning the frozen desired ``content``.

    Called once per host between the snapshots and run 2; the returned
    callable ignores the spool file's current text (the desired content was
    already computed from the real /etc/sysctl.conf) and is trivially a
    fixpoint.
    """

    def transform(current: str | None) -> str:
        return content

    return transform


async def sysctl_set(
    ctx: OpContext, key: str, string_value: str, **kwargs
) -> AsyncGenerator[Command]:
    """Apply a live sysctl value (demo-side ``sysctl key=value`` step).

    The baseline's ``server.sysctl`` yields ``sysctl 'key'='value'`` (each side
    ``QuoteString``-ed, joined by a bare ``=``) when the fact differs;
    reemote ships no generic shell operation, so this example defines the
    stateless one-liner itself over the public raw ``StringCommand``
    descriptor. Like the baseline's step it reads no fact and always reports a
    change; the ``Sysctl`` snapshot gate upstream of it decides whether it
    runs at all. The command needs root, so the request carries the family's
    escalator (``sudo=not doas, doas=doas``: the Alpine demo host ships no
    ``sudo`` binary and elevates through the driver's passwordless
    ``doas -n``).
    ``**kwargs`` absorbs the baseline's global arguments (``op()`` already
    strips ``name``/``sudo``/``su``).
    """
    ctx.changed = True
    ctx.reason = f"will set sysctl {key} to {string_value}"
    yield StringCommand(f"sysctl {shlex.quote(key)}={shlex.quote(string_value)}")


def apply(host: Host) -> Generator[OperationRequest]:
    """Run 1: apply the live value with an elevated ``sysctl key=value``."""
    doas = is_alpine(host)
    yield op(
        sysctl_set,
        name="Set sysctl",
        key=SYSCTL_KEY,
        string_value=STRING_VALUE,
        sudo=not doas,
        doas=doas,
    )


def spool(host: Host) -> Generator[OperationRequest]:
    """Run 2: write the desired sysctl.conf content to the writable spool.

    Unprivileged on every family -- reemote transfers ride the login user --
    which is why this step needs no escalation flag at all.
    """
    yield op(
        files.edit,
        name="Spool sysctl.conf",
        path=SPOOL_PATH,
        transform=SPOOL_TRANSFORMS[host.name],
    )


def install(host: Host) -> Generator[OperationRequest]:
    """Run 3: install the spool file over /etc/sysctl.conf, elevated."""
    doas = is_alpine(host)
    yield op(
        files.move,
        name="Install sysctl.conf",
        src=SPOOL_PATH,
        dest="/etc",
        overwrite=True,
        sudo=not doas,
        doas=doas,
    )


def _shell_value(value: Any) -> str:
    """Render a Sysctl fact value as the shell spelling ``sysctl`` expects."""
    if isinstance(value, list):
        return " ".join(str(item) for item in value)
    return str(value)


def build_cleanup(
    snapshot: dict[str, tuple[Any, str | None]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Deploy factory: restore the prior live value and sysctl.conf content."""

    def cleanup_sysctl(host: Host) -> Generator[OperationRequest]:
        doas = is_alpine(host)
        entry = snapshot.get(host.name)
        if entry is None:
            return
        prior_live, prior_content = entry
        if prior_live is not None and prior_live != NORMALIZED_VALUE:
            yield op(
                sysctl_set,
                name="Restore the earlier sysctl value",
                key=SYSCTL_KEY,
                string_value=_shell_value(prior_live),
                sudo=not doas,
                doas=doas,
            )
        if not PERSIST:
            return
        desired = sysctl_persist_edit(prior_content, SYSCTL_KEY, STRING_VALUE)
        if desired == (prior_content or ""):
            return
        if prior_content is None:
            yield op(
                files.file,
                name="Remove the example sysctl.conf",
                path=PERSIST_FILE,
                present=False,
                sudo=not doas,
                doas=doas,
            )
        else:
            yield op(
                files.install,
                name="Restore the earlier sysctl.conf",
                content=prior_content,
                dest=PERSIST_FILE,
                mode="0644",
                sudo=not doas,
                doas=doas,
            )
        yield op(
            files.file,
            name="Remove the example spool file",
            path=SPOOL_PATH,
            present=False,
        )

    return cleanup_sysctl


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # The snapshots: read every host's live value for the key and its real
        # /etc/sysctl.conf (read-only sysctl / cat). The read is family-blind by
        # design -- an unprivileged ``sysctl`` and a world-readable conf file --
        # so every entry carries a snapshot and none is filtered out of the
        # fan-out.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        try:
            sysctls = await gather_fact(hosts, Sysctl, keys=[SYSCTL_KEY])
            contents = (
                await gather_fact(hosts, FileContents, PERSIST_FILE) if PERSIST else {}
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))

        # Controller-side idempotence: the baseline's two independent decisions
        # on the frozen snapshots. The persist gate holds even when the
        # live value already matches -- exactly like the baseline, whose
        # files.line half runs regardless of the runtime noop. Every host
        # carries a snapshot entry, so every host is eligible here.
        pending_apply = []
        pending_persist = []
        for entry in inventory:
            name = entry["host"]
            if name not in sysctls:
                continue
            if sysctl_needed(sysctls[name], SYSCTL_KEY, NORMALIZED_VALUE):
                pending_apply.append(entry)
            else:
                print(f"{name}: sysctl {SYSCTL_KEY} is set to {STRING_VALUE}")
            if not PERSIST:
                continue
            desired = sysctl_persist_edit(contents[name], SYSCTL_KEY, STRING_VALUE)
            if desired != (contents[name] or ""):
                SPOOL_TRANSFORMS[name] = make_transform(desired)
                pending_persist.append(entry)
        if not pending_apply and not pending_persist:
            print(f"All hosts already have {SYSCTL_KEY} = {STRING_VALUE}.")
            return

        if args.check:
            # Read-only dry plans; Run 3 cannot be planned until the spool
            # file exists, which only the apply path creates.
            if pending_apply:
                plans, _, _hosts = await run(pending_apply, apply, dry=True)
                print("\n== Run 1 plan: set sysctl (--dry) ==")
                print(format_plan(plans))
            if pending_persist:
                plans, _, _hosts = await run(pending_persist, spool, dry=True)
                print("\n== Run 2 plan: spool sysctl.conf (--dry) ==")
                print(format_plan(plans))
                print(
                    "\n--check: Run 3 (install sysctl.conf) is planned once "
                    "the spool exists in apply mode"
                )
            return

        ok = False
        try:
            # Run 1: apply the live value, elevated. The baseline's order too --
            # the runtime command precedes the persist edit.
            if pending_apply:
                plans, _, _hosts = await run(pending_apply, apply, dry=True)
                print("\n== Run 1 plan: set sysctl (--dry) ==")
                print(format_plan(plans))

                plans, report, _hosts = await run(pending_apply, apply)
                print("\n== Run 1 log: set sysctl ==")
                assert report is not None
                print(format_log(report))

            if pending_persist:
                # Run 2: spool the transformed content to /tmp/sysctl.conf,
                # unprivileged.
                plans, _, _hosts = await run(pending_persist, spool, dry=True)
                print("\n== Run 2 plan: spool sysctl.conf (--dry) ==")
                print(format_plan(plans))

                plans, report, _hosts = await run(pending_persist, spool)
                print("\n== Run 2 log: spool sysctl.conf ==")
                assert report is not None
                print(format_log(report))

                # Run 3: the spool file now really exists, so the move's
                # validation passes in the prepare phase too. Elevated: /etc
                # is root-owned.
                plans, _, _hosts = await run(pending_persist, install, dry=True)
                print("\n== Run 3 plan: install sysctl.conf (--dry) ==")
                print(format_plan(plans))

                plans, report, _hosts = await run(pending_persist, install)
                print("\n== Run 3 log: install sysctl.conf ==")
                assert report is not None
                print(format_log(report))
            ok = True
        finally:
            # Restore the earlier live value and /etc/sysctl.conf content and
            # drop any leftover spool. A cleanup failure must not replace the
            # deploy's own error: print it and exit non-zero only when the
            # deploy itself succeeded.
            print("\n== Restoring the earlier sysctl setting ==")
            snapshot = {
                name: (
                    sysctls[name].get(SYSCTL_KEY),
                    contents.get(name) if PERSIST else None,
                )
                for name in sysctls
            }
            try:
                await run(inventory, build_cleanup(snapshot))
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())