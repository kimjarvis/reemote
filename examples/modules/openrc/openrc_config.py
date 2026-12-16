# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Set and unset variables in /etc/rc.conf and service conf.d with ``openrc.config``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information (address, username and client
   key), which is exactly what JSON expresses -- and validate it up front with
   ``validate_inventory``, so a malformed file fails with an ``InventoryError`` naming
   the offending entry before any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan without touching any host).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens an
asyncssh connection from its ``connection`` data, gathers facts and runs commands for
real, and ``run`` closes those connections when it finishes. The inventory is read from
the file named by ``--inventory`` (e.g. ``inventory.json``); edit that file to target
your machines.

The example assumes the module's supporting software is already provisioned with
``provision_openrc.py --inventory inventory.json --present True``; it does not
provision it itself. OpenRC ships with Alpine, so that prerequisite is an explicit
no-op; the example only imports ``inventory_parser`` from that helper.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

``openrc.config`` is a reemote original with no baseline counterpart
(the baseline's ``openrc`` namespace ships only ``service``). It sets or unsets
one shell variable in ``/etc/rc.conf`` -- or, with ``service="<name>"``, in
that service's ``/etc/conf.d/<name>`` file -- and belongs to the
spool-and-install write family. The file's current text is read with the
``OpenrcConfigFile`` content fact, a pure transform drops every existing
assignment of the key (commented-out ones included, so no contradictory
commented line survives) and appends ``key="value"``, and when the result
differs from what is there the request yields *two* commands at two
privilege levels:

* an unprivileged scp transfer spooling the whole transformed text to a
  ``/tmp`` path derived from the managed file's sha1 -- reemote's
  transfers never elevate, which is *why* the root-owned ``/etc/rc.conf``
  cannot be written directly and the content detours through ``/tmp``;
* an elevated ``sh -c 'mkdir -p ... && cp ... && chmod 0644 ... &&
  rm -rf <spool dir>'`` installing the spooled text over the protected file
  and removing the spool directory, every step of the chain running as root.

The operation is idempotent on the transform's fixpoint: a file whose only
assignment of the key already carries the wanted value plans no change, so
re-running this script after a successful install is a no-op.

The script exercises every branch of the operation, with the changing requests
repeated to show idempotence across the two phases:

* set ``rc_parallel="YES"`` in the global ``/etc/rc.conf`` (OpenRC's parallel
  startup switch) twice, then unset ``rc_parallel`` twice (dropping every
  active and commented assignment of the key);
* set ``example_option="on"`` in the service file
  ``/etc/conf.d/reemote-example`` twice -- creating a ``conf.d`` file that was
  absent before the run -- then unset the option twice, which leaves the file
  empty rather than removing it;
* unset the same option in another absent service's ``/etc/conf.d`` file, which
  is a no-op because the file does not exist.

A read-only snapshot of every managed path captures its exact content, mode and
owner (or that it was absent) before the deploy; the snapshot fails closed with
``SnapshotError`` if a path's metadata and readable content disagree. The
cleanup run in a ``finally`` restores each pre-existing file byte for byte with
``files.install`` and removes any file the example created with ``files.file``,
so the shared hosts' config files come back exactly as the sweep found them.
The cleanup is skipped under ``--check`` so check mode makes no host changes.

Validation raises ``ValueError`` in the prepare phase before anything is
sent: the key must be a shell identifier, the service name must be an OpenRC
service name, and the value must not contain ``"``, ``\\``, ``$``, a backtick or
a newline, which would break out of the double-quoted rendering when OpenRC
sources the file.

The install writes root-owned ``/etc``, so the requests are flagged
``doas=True`` and the driver elevates that command -- the scp half stays
unprivileged regardless. ``doas`` rather than ``sudo`` because the Alpine
host has no ``sudo`` installed at all -- ``sudo sh -c`` would die with
``sh: sudo: not found`` (exit 127). ``doas`` is passwordless here: reemote
always runs ``doas -n``, which fails rather than prompts, so the host must
grant the login user a ``permit nopass`` rule in ``/etc/doas.conf`` (see
``examples/demonstrations/privilege/privilege_doas.py``); without one the
driver raises ``PrivilegeError``.

Every request also carries ``when=is_alpine``, the declarative eligibility
guard (see ``examples/demonstrations/composition/composed_when_guard.py``). Two rules
make it deterministic: the predicate reads only **static** inventory data --
``host.family``, set by the ``"family"`` key of the inventory entry -- never a
mutable fact, and it is a stable module-level function, so the prepare and
apply phases reach the same skip decision. ``when`` is a meta-parameter like
``doas``: captured on the request, never forwarded to the operation, and
skipped by the *driver*, so every host keeps the identical request schedule
(no ``if`` in the deploy body) and each request still consumes its lockstep
slot. On a host the guard rejects, the plan and the run log render the step as
``[skipped: when guard is_alpine]`` and none of its commands -- nor the
``OpenrcConfigFile`` fact behind them -- is materialized at all, so
``/etc/rc.conf`` is never even read on the systemd hosts the shared inventory
also holds. ``--check`` (``-c``) stops after the dry plan without touching any
host.

Run it with::

    uv run python examples/modules/openrc/openrc_config.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path

from reemote import (
    CommandError,
    File,
    Host,
    HostConnectionError,
    InventoryError,
    OpenrcConfigFile,
    OperationRequest,
    PrivilegeError,
    files,
    format_log,
    format_plan,
    gather_fact,
    op,
    openrc,
    run,
    validate_inventory,
)

# The OpenRC provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_openrc`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_openrc import inventory_parser

# The global setting to ensure: OpenRC's parallel startup switch, read when a
# runlevel is entered (so the edit takes effect at the next boot).
RC_PATH = "/etc/rc.conf"
RC_KEY = "rc_parallel"
RC_VALUE = "YES"

# A service whose /etc/conf.d file is created by the example, and a second
# service whose file stays absent so the absent-unset no-op branch is exercised.
SERVICE = "reemote-example"
SERVICE_PATH = f"/etc/conf.d/{SERVICE}"
SERVICE_KEY = "example_option"
SERVICE_VALUE = "on"
ABSENT_SERVICE = "reemote-example-absent"
ABSENT_PATH = f"/etc/conf.d/{ABSENT_SERVICE}"

# Every config path whose pre-deploy state is snapshotted and restored.
MANAGED_PATHS = (RC_PATH, SERVICE_PATH, ABSENT_PATH)

# One managed file's pre-deploy state: (content, mode, user, group), or None
# when the file was absent.
FileSnapshot = tuple[str, str, str, str] | None

# Per-host pre-deploy state of every path in MANAGED_PATHS, in that order.
ConfigSnapshot = tuple[FileSnapshot, ...]


class SnapshotError(RuntimeError):
    """A managed config path could not be snapshotted safely."""


def is_alpine(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Alpine"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision and the
    determinism guard holds. OpenRC itself is the reason for the guard:
    ``/etc/rc.conf`` is OpenRC's file and must not be read, let alone
    rewritten, on the systemd hosts the shared inventory also holds.
    """
    return host.family == "Alpine"


async def _snapshot_original(hosts: list[Host]) -> dict[str, ConfigSnapshot]:
    """Snapshot every managed config file, rejecting ambiguous path states.

    Each path is read through both ``OpenrcConfigFile`` (raw text) and
    ``File`` (metadata). A path whose metadata says absent but whose content
    read disagrees -- or the reverse, or a non-regular path -- raises
    ``SnapshotError`` instead of being recorded as safely restorable.
    """
    states: dict[str, list[FileSnapshot]] = {host.name: [] for host in hosts}
    for path in MANAGED_PATHS:
        contents = await gather_fact(hosts, OpenrcConfigFile, path)
        stats = await gather_fact(hosts, File, path)
        for host in hosts:
            content = contents.get(host.name)
            meta = stats.get(host.name)
            if meta is None:
                if content is not None:
                    raise SnapshotError(
                        f"{host.name}: {path} has content but no file metadata"
                    )
                states[host.name].append(None)
                continue
            if meta is False:
                raise SnapshotError(
                    f"{host.name}: {path} exists but is not a regular file"
                )
            if not isinstance(meta, dict):
                raise SnapshotError(
                    f"{host.name}: unexpected {path} metadata: {meta!r}"
                )
            if content is None:
                raise SnapshotError(
                    f"{host.name}: cannot read existing {path}; "
                    "refusing to treat it as absent"
                )
            states[host.name].append(
                (
                    content,
                    str(meta["mode"]),
                    str(meta["user"]),
                    str(meta["group"]),
                )
            )
    return {name: tuple(values) for name, values in states.items()}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Set and unset variables in rc.conf and a service conf.d file.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError),
    and identical on every host: eligibility is expressed with the
    ``when=is_alpine`` guard each request carries, not with an ``if``. The
    first request in each pair changes the file and the second is a
    guaranteed no-op in the apply phase, because the installed content is
    already visible through the fresh per-step fact cache.

    The install writes root-owned /etc, so all requests are flagged
    ``doas=True`` (the host has no ``sudo``); the scp spool half stays
    unprivileged regardless -- transfers never elevate.
    """
    yield op(
        openrc.config,
        name="Enable parallel startup",
        key=RC_KEY,
        value=RC_VALUE,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.config,
        name="Re-set rc_parallel (no-op)",
        key=RC_KEY,
        value=RC_VALUE,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.config,
        name="Unset rc_parallel, dropping commented assignments too",
        key=RC_KEY,
        value="",
        present=False,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.config,
        name="Re-unset rc_parallel (no-op)",
        key=RC_KEY,
        value="",
        present=False,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.config,
        name="Set an option in the example service conf.d file",
        key=SERVICE_KEY,
        value=SERVICE_VALUE,
        service=SERVICE,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.config,
        name="Re-set the service option (no-op)",
        key=SERVICE_KEY,
        value=SERVICE_VALUE,
        service=SERVICE,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.config,
        name="Unset the service option, leaving an empty file",
        key=SERVICE_KEY,
        value="",
        service=SERVICE,
        present=False,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.config,
        name="Re-unset the service option (no-op)",
        key=SERVICE_KEY,
        value="",
        service=SERVICE,
        present=False,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.config,
        name="Unset an option in an absent service file (no-op)",
        key=SERVICE_KEY,
        value="",
        service=ABSENT_SERVICE,
        present=False,
        doas=True,
        when=is_alpine,
    )


def build_cleanup(
    original: dict[str, ConfigSnapshot],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Cleanup factory: restore pre-existing config files and remove created ones.

    The deploy edits the managed paths and leaves the service file empty; this
    cleanup runs in a ``finally`` to restore each pre-existing file byte for
    byte (content, mode and owner captured in the snapshot) and remove any
    path that was absent before the run. A cleanup failure must not mask the
    deploy's own error.
    """

    def cleanup(host: Host) -> Generator[OperationRequest]:
        state = original.get(host.name)
        if state is None:
            return
        for path, entry in zip(MANAGED_PATHS, state):
            if entry is None:
                yield op(
                    files.file,
                    name=f"Remove the OpenRC config file created by the example ({path})",
                    path=path,
                    present=False,
                    doas=True,
                    when=is_alpine,
                )
            else:
                content, mode, user, group = entry
                yield op(
                    files.install,
                    name=f"Restore the pre-existing OpenRC config file {path}",
                    content=content,
                    dest=path,
                    mode=mode,
                    user=user,
                    group=group,
                    doas=True,
                    when=is_alpine,
                )

    return cleanup


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_alpine(host)]
        skipped = [host.name for host in all_hosts if not is_alpine(host)]
        if skipped:
            print("\n== Skipped (when guard is_alpine): " + ", ".join(skipped) + " ==")
        if not hosts:
            print("\n== No host in the 'Alpine' family; nothing to do ==")
            return
        original = await _snapshot_original(hosts)
        cleanup = build_cleanup(original)

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent. A request the ``when`` guard rejects is
        # planned as [skipped: when guard is_alpine] without materializing it,
        # so its fact is not read on that host either.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Restore rc.conf and remove the example conf.d files whatever
            # happened above -- the shared hosts must come back as the sweep
            # found them. A cleanup failure must not replace the deploy's own
            # error: print it and exit non-zero only when the deploy succeeded.
            print("\n== Cleaning up OpenRC config files ==")
            try:
                _, cleanup_report, _ = await run(inventory, cleanup)
                assert cleanup_report is not None
                print(format_log(cleanup_report))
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
    except (
        CommandError,
        HostConnectionError,
        PrivilegeError,
        SnapshotError,
    ) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command; SnapshotError reports
        # an unsafe or unreadable managed path. Print it and exit non-zero --
        # no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
