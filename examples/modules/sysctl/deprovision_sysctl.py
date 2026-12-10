# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the sysctl examples' writes after the directory sweep.

This is a *usage* example, not part of the library. It is the teardown twin of
the directory's two operation examples and reverses exactly what they manage --
``sysctl_setting.py``'s keyed line in the legacy ``/etc/sysctl.conf`` and
``sysctl_conf.py``'s ``/etc/sysctl.d/99-reemote.conf`` drop-in -- then hands the
running kernel back to the configuration the host itself ships::

    sudo sysctl.setting vm.swappiness present=False   # drop the legacy line
    sudo sysctl.conf    present=False                 # delete the drop-in
    sudo sysctl --system                              # replay the vendor tree
    sudo tuned-adm profile <current profile>          # EL: retune (swappiness 30)
    doas sysctl -p <each remaining file>               # Alpine: BusyBox has no --system

Both removals are fact-gated, so a host the examples never reached (or a second
run of this script) plans nothing and exits 0. Neither half touches the running
kernel -- ``present=False`` removes persistence only, because a kernel parameter
cannot be "unset" -- so the replay barrier is what pulls the live values back.
It runs the host's own restore route: ``sysctl --system`` on the two
``procps``/``procps-ng`` families, then the distro tuner re-applied on a host that
has one (Enterprise Linux ships ``vm.swappiness`` in its tuned profile rather than
in any ``sysctl`` file, so the file replay alone would leave the example's value
standing), and a per-file ``sysctl -p`` loop on Alpine, whose BusyBox ``sysctl``
applet implements ``-p`` but not ``--system``. A key that no remaining config file
or tuner owns keeps its last applied value until the next boot -- the kernel's
boot-time default is not recoverable from userspace -- which the closing read-back
makes visible rather than pretending otherwise. On the demo fleet that boundary is
concrete: the Incus host hands ``fs.inotify.max_user_watches`` back to its
``/usr/lib/sysctl.d/50-incus.conf`` value, while ``vm.swappiness`` returns to 30
only on the tuned hosts and otherwise waits for a reboot.

Every request and every action carries the family's escalator
(``sudo=not doas, doas=doas``) exactly as the examples do: the Alpine demo host
ships no ``sudo`` binary and rides the driver's passwordless ``doas -n``. No
request carries a ``when`` guard -- sysctl is a universal Linux interface, so the
teardown runs on every host in the inventory.

The module is runnable on its own::

    uv run python examples/modules/sysctl/deprovision_sysctl.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    Sysctl,
    gather_action,
    gather_fact,
    op,
    run,
    sysctl,
    validate_inventory,
)

# The two files this directory's examples manage: ``sysctl.setting``'s default
# persistence file and ``sysctl.conf``'s default drop-in. Names, not content --
# the removals are keyed on the paths, and the legacy file itself stays.
LEGACY_FILE = "/etc/sysctl.conf"
DROP_IN = "/etc/sysctl.d/99-reemote.conf"

# The parameter ``sysctl_setting.py`` ensures. ``present=False`` ignores the
# value (the key's lines are removed either way), but ``setting`` requires it
# positionally, so the teardown names the same one the example writes.
KEY = "vm.swappiness"
VALUE = 10

# The keys to read back at the end: the two the examples apply plus the third
# one ``sysctl.conf``'s drop-in carries, so the handback is visible per host.
KEYS = [KEY, "net.ipv4.ip_forward", "fs.inotify.max_user_watches"]


def is_alpine(host: Host) -> bool:
    """Whether the host escalates with ``doas`` rather than ``sudo``.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- only the choice of
    elevation tool and of replay command: the Alpine demo host ships no ``sudo``
    binary and no ``sysctl --system``.
    """
    return host.family == "Alpine"


def remove_writes(host: Host) -> Generator[OperationRequest]:
    """Undo the directory's two file writes, each on its own fact gate.

    ``sysctl.setting`` with ``present=False`` drops the ``vm.swappiness`` line
    from ``/etc/sysctl.conf`` (and reloads the file's remaining lines);
    ``sysctl.conf`` with ``present=False`` removes the drop-in outright, its
    ``settings`` ignored. Both are no-ops where the file is already clean, so
    re-running the teardown converges.
    """
    doas = is_alpine(host)
    yield op(
        sysctl.setting,
        name=f"Drop {KEY} from {LEGACY_FILE}",
        key=KEY,
        value=VALUE,
        sysctl_file=LEGACY_FILE,
        present=False,
        sudo=not doas,
        doas=doas,
    )
    yield op(
        sysctl.conf,
        name=f"Remove the drop-in {DROP_IN}",
        settings=(),
        sysctl_file=DROP_IN,
        present=False,
        sudo=not doas,
        doas=doas,
    )


def _procps_replay() -> str:
    """Re-apply the host's own sysctl configuration, then its tuner.

    ``sysctl --system`` walks the vendor tree and ``/etc/sysctl.conf`` in the
    distribution's precedence order and exits non-zero for an unreadable drop-in,
    so its status is swallowed: the barrier's job is the handback, not an audit
    of files this teardown does not own. On Enterprise Linux ``vm.swappiness``
    comes from the active tuned profile rather than any config file, so the
    profile is re-activated when the tool is present -- re-applying the profile is
    tuned's documented way to push its settings back into the kernel, since
    ``tuned-adm`` has no ``reload`` subcommand -- and a host with no tuned (the
    Ubuntu demo hosts) skips that branch entirely.

    The body carries no quote character of its own, so the ``sh -c`` wrapper's
    ``repr`` survives the transport's own layer of quoting on every family -- an
    embedded apostrophe here is what BusyBox's ash reports as
    ``unterminated quoted string``.
    """
    return (
        "sysctl --system >/dev/null 2>&1 || true; "
        "if command -v tuned-adm >/dev/null 2>&1; then "
        "tuned-adm active | tail -1 | cut -d: -f2 | xargs tuned-adm profile "
        ">/dev/null 2>&1 || true; fi"
    )


def _busybox_replay() -> str:
    """Alpine's route: BusyBox ``sysctl`` has ``-p`` but no ``--system``.

    Every persistence file the drop-in family uses is replayed in shell glob
    order, each guarded so an absent file (or one the reload rejects) cannot
    abort the loop. The file names come from a fixed glob, so ``$f`` needs no
    quotes -- see :func:`_procps_replay`.
    """
    return (
        "for f in /etc/sysctl.conf /etc/sysctl.d/*.conf; do "
        "if [ -f $f ]; then sysctl -p $f >/dev/null 2>&1 || true; fi; "
        "done"
    )


PROCES_REPLAY = f"sh -c {_procps_replay()!r}"
BUSYBOX_REPLAY = f"sh -c {_busybox_replay()!r}"


async def replay_files(entries: list[dict[str, Any]], *, alpine: bool) -> None:
    """Fan the family's replay action out over ``entries`` and check exits.

    One elevated ``Shell`` action per family group -- the same split the
    ``server`` teardown uses for its mount storage, because the escalator and the
    command text both vary. A non-zero exit raises :class:`CommandError` naming
    the host; the values themselves are read back through the ``Sysctl`` fact by
    the caller, not scraped from this command's stdout.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    command = BUSYBOX_REPLAY if alpine else PROCES_REPLAY
    try:
        results = await gather_action(
            hosts, Shell, command=command, sudo=not alpine, doas=alpine
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            prefix = "doas " if alpine else "sudo "
            raise CommandError(
                name,
                f"{prefix}{command}",
                result["exit_status"],
                result["stderr"],
            )


async def deprovision_sysctl(inventory: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Hand every host back the configuration it shipped with.

    The barrier order mirrors the examples inverted: the two file removals first
    (one deploy, both requests fact-gated, so nothing is rewritten behind the
    replay's back), then the per-family replay action, then the read-back. Same
    error contract as the examples: ``HostConnectionError`` / ``PrivilegeError``
    for transport and escalation failures, ``CommandError`` naming the host for a
    failing command.
    """
    if not inventory:
        return {}

    await run(inventory, remove_writes)

    alpine = [entry for entry in inventory if entry.get("family") == "Alpine"]
    procps = [entry for entry in inventory if entry.get("family") != "Alpine"]
    if procps:
        await replay_files(procps, alpine=False)
    if alpine:
        await replay_files(alpine, alpine=True)

    # The read-back, gathered through the library's own fact so the report shows
    # what the replay actually restored rather than what it intended to.
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        return await gather_fact(hosts, Sysctl, keys=KEYS)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    if not inventory:
        print("\n== No host in the inventory; nothing to deprovision ==")
        return

    print("== Deprovisioning the sysctl examples (deprovision_sysctl.py) ==")
    try:
        live = await deprovision_sysctl(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    for entry in inventory:
        name = entry["host"]
        print(f"== {name}: remaining values ==")
        print(json.dumps(live[name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
