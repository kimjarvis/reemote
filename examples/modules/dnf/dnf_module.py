# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Enable a dnf module stream, with stream idempotence and a clean skip.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Probe every RedHat-family host, control-side, for the PostgreSQL module
   streams it actually offers: one read-only ``gather_action`` + ``Shell``
   listing, elevated and non-interactive, ahead of the deploy (see
   ``examples/actions/deploy_action_deploy.py``).
3. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
4. Run the prepare phase to get a plan, and the apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens an
asyncssh connection from its ``connection`` data, gathers facts and runs commands for
real, and ``run`` closes those connections when it finishes. The inventory is read from
``inventory.json`` in the current working directory; edit it there to target your
machines.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

Why the probe: this example was written on CentOS Stream 9, whose AppStream
metadata carries the ``postgresql`` module with a ``16`` stream. AlmaLinux 10
(and RHEL 10) moved to DNF5 and dropped modular metadata entirely -- there
``dnf module list`` answers with an empty table, and the bare
``dnf module enable -y postgresql:16`` fails with ``missing groups or
modules: postgresql:16``. A hard-coded ``module:stream`` argument therefore
converges on EL9 and breaks on EL10. So ``main`` lists each RedHat host's
``postgresql`` streams first and per host picks the one to enable -- the
documented ``16`` when the host offers it, else the highest numeric stream it
does offer -- and a host with no streams at all is skipped cleanly rather than
deployed. The same script then enables a real stream on EL9 and exits 0 on
EL10 with every step rendered as a skip.

The probe is flagged ``sudo=True`` and carries ``-y`` because a plain listing
is not merely a read when a configured repo's vendor GPG key has not been
imported yet: only root can import it, and an unprivileged listing stalls on
that very ``Is this ok [y/N]`` prompt over a non-interactive SSH session (a
CentOS 9 host with the kubernetes repo behaves exactly so). Root plus ``-y``
imports the key and reaches the table; the listing itself changes no package
state.

``dnf.module`` manages a dnf *application stream*: with ``enabled=True`` (the
default) it enables ``module:stream`` (``dnf module enable -y <module>:<stream>``),
and with ``enabled=False`` it disables the module outright (``dnf module
disable -y <module>``), making every one of its streams inactive. Application
streams let a host install one of several parallel versions of a component --
here the PostgreSQL stream the probe picked for that host.

The operation is idempotent: enabling reads the ``DnfEnabledModules`` fact (a
list of name-and-stream entries) and is a no-op when the module is already
enabled on exactly the requested stream -- re-enabling onto a new stream when it
currently sits on a different one -- while disabling reads ``DnfDisabledModules``.
The script yields the *same* enable request twice to show that idempotence across
the two phases: the prepare phase plans both as changes (nothing is enabled yet,
so both compare against the same pre-deployment state), while the apply phase
enables on the first and reports the second as a no-op, because the fresh
per-step fact cache now sees the stream the first step enabled.

Enabling a stream writes dnf's module state under ``/etc`` and the rpm
database, so the request is flagged ``sudo=True`` and the driver elevates its
``dnf module enable`` command. Note the baseline's stream-switching caveat, inherited
unchanged: ``dnf module enable`` refuses to switch streams while packages from
the currently-active stream are installed, so remove those packages (or run
``dnf module reset``) before switching.

Every request also carries ``when=has_postgresql_stream``, the declarative
eligibility guard (see ``examples/demonstrations/composition/composed_when_guard.py``).
The predicate combines two inputs that are stable across the deploy:
``host.family`` -- static inventory data, set by the ``\"family\"`` key of the
inventory entry, since dnf only exists in the ``"RedHat"`` family -- and the
per-host probe table, which ``main`` fills once *before* the first phase and
never touches during either one. The driver skips a rejected request without
materializing it, so on the skipped hosts neither the commands nor the
``DnfEnabledModules`` fact behind them run, and plan and log render the step
as ``[skipped: when guard has_postgresql_stream]`` in its lockstep slot. The
shared ``inventory.json`` holds RedHat hosts alongside hosts in other
families, so the run visibly enables the stream on RedHat hosts that offer
one, skips an EL10-style host whose listing came back empty, and skips every
non-RedHat host.

Run it with::

    uv run python examples/modules/dnf/dnf_module.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    dnf,
    format_log,
    format_plan,
    gather_action,
    op,
    run,
    validate_inventory,
)

# The module whose stream is enabled, and the stream the CentOS 9 baseline
# documented. Shared by both requests below so they carry identical operation
# kwargs (only the log ``name`` differs), which is what makes the second a
# guaranteed no-op in the apply phase.
POSTGRESQL_MODULE = "postgresql"
POSTGRESQL_STREAM = "16"

#: Control-side listing probed once per RedHat host ahead of the deploy, and
#: non-interactively (``-y``, see the sudo note above). A host without
#: modular metadata (EL10) exits non-zero with an empty table, which parses
#: as no streams.
MODULE_LIST_COMMAND = f"dnf -y module list {POSTGRESQL_MODULE}"

#: The probe's outcome, frozen by ``main`` before either deploy phase: host
#: name -> the ``(module, stream)`` pair to enable. Empty at import (the
#: offline harness builds the documented default request), and stable across
#: prepare and apply, so the determinism check never sees a mutating argument.
STREAMS: dict[str, tuple[str, str]] = {}


def has_postgresql_stream(host: Host) -> bool:
    """``when`` guard: a RedHat host the probe found a PostgreSQL stream on.

    Reads only stable data -- ``host.family`` from the static inventory entry
    (dnf, and every fact these requests read, only exists in the ``"RedHat"``
    family) and the pre-deployment probe table -- never a mutable fact, and
    stays a module-level function, so the prepare and apply phases reach the
    same skip decision. A non-RedHat host fails the family half; an EL10 host
    whose listing came back empty fails the probe half; both are skipped
    before their commands or facts are materialized.
    """
    return host.family == "RedHat" and host.name in STREAMS


def available_streams(stdout: str) -> tuple[str, ...]:
    """The unique stream names in a ``dnf module list postgresql`` table.

    A data row starts with the module name in its first column and the stream
    in its second; the table header, the metadata-expiration line, the
    trailing hint and an EL10 "No matching Modules to list" notice all fail
    the first-token test, and a host with no module metadata yields no rows.
    """
    found: set[str] = set()
    for line in stdout.splitlines():
        tokens = line.split()
        if (
            len(tokens) >= 2
            and tokens[0] == POSTGRESQL_MODULE
            and tokens[1] != POSTGRESQL_MODULE
        ):
            found.add(tokens[1])
    return tuple(sorted(found))


def _stream_version(stream: str) -> tuple[int, str]:
    """Sort key placing numeric streams in version order, the rest below."""
    return (int(stream), "") if stream.isdigit() else (-1, stream)


def pick_stream(streams: tuple[str, ...]) -> str | None:
    """The stream to enable: the documented ``16`` if offered, else the newest.

    ``None`` when the host offers no stream at all -- the caller's signal to
    leave the host out of the probe table (and so out of the deploy).
    """
    if not streams:
        return None
    if POSTGRESQL_STREAM in streams:
        return POSTGRESQL_STREAM
    return max(streams, key=_stream_version)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Enable the host's probed PostgreSQL stream -- twice, to show idempotence.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError),
    and identical on every host: eligibility is expressed with the
    ``when=has_postgresql_stream`` guard each request carries, not with an
    ``if``. The stream argument comes from the probe table frozen before the
    first phase -- stable data both phases agree on -- and a host the probe
    skipped still builds the documented default request, which the guard then
    rejects without materializing it.

    Enabling a stream writes dnf's module state, so both requests are
    flagged ``sudo=True`` and the driver elevates their command over SSH.
    """
    module, stream = STREAMS.get(host.name, (POSTGRESQL_MODULE, POSTGRESQL_STREAM))
    yield op(
        dnf.module,
        name=f"Enable {module} {stream} stream",
        module=module,
        stream=stream,
        sudo=True,
        when=has_postgresql_stream,
    )
    yield op(
        dnf.module,
        name=f"Re-enable {module} {stream} stream (no-op)",
        module=module,
        stream=stream,
        sudo=True,
        when=has_postgresql_stream,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Control-side probe (step 2): one read-only, elevated shell per
        # RedHat host, awaited before either deploy phase. The action fan-out
        # has no ``when``, so the family filter is a host-list filter:
        # non-RedHat hosts are never contacted here, only skipped by the
        # deploy guard. ``gather_action`` closes the connections it opened;
        # ``run`` below re-connects its own hosts.
        redhat_entries = [entry for entry in inventory if entry["family"] == "RedHat"]
        if redhat_entries:
            probe_hosts = [Host.from_inventory(entry) for entry in redhat_entries]
            probe = await gather_action(
                probe_hosts, Shell, command=MODULE_LIST_COMMAND, sudo=True
            )
            print(f"\n== Stream probe ({MODULE_LIST_COMMAND}) ==")
            for entry in redhat_entries:
                result = probe.get(entry["host"])
                streams = available_streams(result["stdout"] if result else "")
                stream = pick_stream(streams)
                if stream is None:
                    print(
                        f"{entry['host']}: no {POSTGRESQL_MODULE} streams "
                        "-- skipping this host"
                    )
                    continue
                STREAMS[entry["host"]] = (POSTGRESQL_MODULE, stream)
                print(f"{entry['host']}: {POSTGRESQL_MODULE}:{stream}")

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent. A request the ``when`` guard rejects is
        # planned as [skipped: when guard has_postgresql_stream] without
        # materializing it, so its fact is not read on that host either.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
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
        # script-visible. (The probe's own non-zero exit on a module-less host
        # is NOT this path -- it travels back in the Result.)
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
