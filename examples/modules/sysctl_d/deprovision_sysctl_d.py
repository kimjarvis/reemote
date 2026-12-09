# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the sysctl_d examples' writes after the directory sweep.

This is a *usage* example, not part of the library. It is the teardown twin of the
directory's four operation examples and reverses exactly what they manage -- the
shared ``/etc/sysctl.d/50-network.conf`` drop-in written by ``sysctl_d_file.py``,
``sysctl_d_setting.py`` and reloaded by ``sysctl_d_reload.py``, plus the dedicated
``/etc/sysctl.d/reemote-example`` directory ``sysctl_d_prune.py`` owns -- and then
hands the running kernel back to the configuration the host itself ships::

    sudo sysctl_d.file   /etc/sysctl.d/50-network.conf present=False apply=False  # drop
    doas  sysctl_d.file  /etc/sysctl.d/50-network.conf present=False apply=False  # ditto
    sudo  files.directory /etc/sysctl.d/reemote-example present=False # prune's tree
    sudo  sysctl --system; tuned-adm profile <current profile>        # hand it back
    doas  sysctl -p <each remaining file>                              # BusyBox has no --system

Both removals are fact-gated, so a host the examples never reached (or a second run
of this script) plans nothing and exits 0. Neither half touches the running kernel
directly -- a kernel parameter cannot be "unset" -- so the replay barrier is what
pulls the live values back. It deliberately runs its *own* replay instead of letting
``sysctl_d.file`` reload after the removal (``apply=False``): that operation's
whole-system reload is strict, because a non-zero ``sysctl --system`` means a
drop-in was not applied, and on the demo fleet the centos9 host really does answer
exit 1 -- its ``/etc/sysctl.d/90-omnibus-gitlab-*.conf`` symlinks point into a
removed GitLab tree. A teardown must not fail on files it does not own, so the
barrier swallows the status: ``sysctl --system`` plus the distro tuner on the two
``procps``/``procps-ng`` families, and a per-file ``sysctl -p`` loop on Alpine,
whose BusyBox ``sysctl`` applet implements ``-p`` but not ``--system``. That loop
walks the same precedence the library's own BusyBox rendering does; the difference
is only the error policy.

Because Enterprise Linux ships ``vm.swappiness`` in the active tuned profile rather
than in any sysctl file, the replay re-activates the profile on the hosts that have a
tuner (``tuned-adm`` has no ``reload`` subcommand, so re-applying the active profile is
tuned's documented re-apply route); the Ubuntu demo hosts have no tuned and the Alpine
hosts none either, so that branch is skipped. A key that no remaining config file or
tuner owns keeps its last applied value until the next boot -- the kernel's boot-time
default is not recoverable from userspace -- which the closing read-back makes visible
rather than pretending otherwise. On the demo fleet that boundary is concrete: the
Incus host hands ``fs.inotify.max_user_watches`` back to its
``/usr/lib/sysctl.d/50-incus.conf`` value, ``vm.swappiness`` returns to 30 only on the
tuned hosts, and ``net.ipv4.ip_forward`` on the Alpine hosts -- which ship no file
setting it -- waits for a reboot.

Every request and every action carries the family's escalator
(``sudo=not doas, doas=doas``) exactly as the examples do: the Alpine demo host ships
no ``sudo`` binary and rides the driver's passwordless ``doas -n``. ``is_alpine``
reads **static** inventory data (``host.family``), so the prepare and apply phases
reach the same choice.

The module is runnable on its own::

    uv run python examples/modules/sysctl_d/deprovision_sysctl_d.py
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
    files,
    gather_action,
    gather_fact,
    op,
    run,
    sysctl_d,
    validate_inventory,
)

# The two paths this directory's examples own: the drop-in the write operations
# share and the dedicated pruning directory. Names, not content -- the removals are
# keyed on the paths, and ``/etc/sysctl.d`` itself is left alone.
NETWORK_DROP_IN = "/etc/sysctl.d/50-network.conf"
PRUNE_DIRECTORY = "/etc/sysctl.d/reemote-example"

# The keys to read back at the end: the two the drop-in carries plus the third one
# the Incus host's own tree owns, so the handback is visible per host.
KEYS = ["vm.swappiness", "net.ipv4.ip_forward", "fs.inotify.max_user_watches"]


def is_alpine(host: Host) -> bool:
    """Whether the host escalates with ``doas`` rather than ``sudo``.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- only the choice of
    elevation tool.
    """
    return host.family == "Alpine"


def remove_writes(host: Host) -> Generator[OperationRequest]:
    """Undo the directory's two paths, each on its own fact gate.

    ``sysctl_d.file`` with ``present=False`` deletes the drop-in, and
    ``apply=False`` leaves the whole-system reload to :func:`replay_files` so a
    vendor file this teardown does not own cannot abort the handback;
    ``files.directory`` with ``present=False`` removes the pruning directory and
    the kept file inside it (``rm -rf``). Drop-ins below that directory are not
    part of any reload walk, so no second reload follows its removal. Both are
    no-ops where the path is already gone, so re-running the teardown converges.
    """
    doas = is_alpine(host)
    yield op(
        sysctl_d.file,
        name=f"Remove the drop-in {NETWORK_DROP_IN}",
        path=NETWORK_DROP_IN,
        present=False,
        apply=False,
        sudo=not doas,
        doas=doas,
    )
    yield op(
        files.directory,
        name=f"Remove the example directory {PRUNE_DIRECTORY}",
        path=PRUNE_DIRECTORY,
        present=False,
        sudo=not doas,
        doas=doas,
    )


def _procps_replay() -> str:
    """Re-apply the host's own sysctl configuration, then its tuner.

    ``sysctl --system`` walks the vendor tree and ``/etc/sysctl.conf`` in the
    distribution's precedence order and exits non-zero for an unreadable drop-in,
    so its status is swallowed: the barrier's job is the handback, not an audit
    of files this teardown does not own -- the centos9 host's dangling GitLab
    symlinks are exactly that case. On Enterprise Linux ``vm.swappiness`` comes
    from the active tuned profile rather than any config file, so the profile is
    re-activated when the tool is present (re-applying the profile is tuned's
    documented way to push its settings back into the kernel, since ``tuned-adm``
    has no ``reload`` subcommand); a host with no tuned skips that branch.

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
    ``sysctl`` teardown uses, because the escalator and the command text both
    vary. A non-zero exit raises :class:`CommandError` naming the host; the values
    themselves are read back through the ``Sysctl`` fact by the caller, not scraped
    from this command's stdout.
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


async def deprovision_sysctl_d(inventory: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Hand every host back the configuration it shipped with.

    The barrier order mirrors the examples inverted: the two removals first (one
    deploy, both requests fact-gated), then the per-family replay that hands the
    live values back, then the read-back. Same error contract as the examples:
    ``HostConnectionError`` / ``PrivilegeError`` for transport and escalation
    failures, ``CommandError`` naming the host for a failing command.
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

    print("== Deprovisioning the sysctl_d examples (deprovision_sysctl_d.py) ==")
    try:
        live = await deprovision_sysctl_d(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    for entry in inventory:
        name = entry["host"]
        print(f"== {name}: remaining values ==")
        print(json.dumps(live[name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
