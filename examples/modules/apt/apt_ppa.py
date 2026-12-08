# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Add an Ubuntu PPA repository with ``apt-add-repository``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the target hosts from ``inventory.json`` in the current working directory -- an
   inventory is just a list of dictionaries, each holding a host's name plus its SSH
   ``connection`` information (address, username and client key), which is exactly what
   JSON expresses -- and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` naming the offending entry before any
   host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens an
asyncssh connection from its ``connection`` data, gathers facts and runs commands for
real, and ``run`` closes those connections when it finishes. The inventory is read from
``inventory.json`` in the current working directory; edit it there to target your
machines.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

``apt.ppa`` adds (or with ``present=False`` removes) an Ubuntu PPA repository,
mirroring the baseline's ``apt.ppa``. ``src`` is the full ``ppa:user/repo`` name --
here the deadsnakes Python PPA, chosen because it publishes a ``Release`` for
every supported Ubuntu codename (``jammy``, ``noble``, ``resolute``). The
operation runs ``apt-add-repository -y <src>`` (``--remove`` for
``present=False``), which requires ``software-properties-common`` on the target
host -- and does not install it. Unlike Ansible's ``apt_repository``, which
reaches for the package implicitly when the binary is missing, reemote's
``apt.ppa`` raises ``CommandNotFoundError``; the role that migrates such a task
adds the package to its dependency list (``glusterfs`` deviation D4), and this
example does the same thing one level down, as its own leading request. On a
host that already carries the binary the request is fact-gated to no change, so
the extra step costs the sweep nothing.

The operation is **idempotent**: it reads the ``AptSources`` fact, resolves
``ppa:user/repo`` to its Launchpad archive and reports a change only when the
entry is actually added or removed -- a deviation from the baseline, which reads
no fact and always re-runs ``apt-add-repository``. Reporting the real delta is
what lets an Ansible ``apt_repository`` migration use the ``register`` +
``when: ... is changed`` pattern instead of firing on every run. The script
therefore yields the add twice -- the second is a guaranteed no-op in the apply
phase, because the first add is visible to it through the fresh per-step fact
cache (in the prepare phase, where nothing is sent, both plan as changes) --
then a ``present=False`` remove, so the example is *self-restoring*: it leaves
the host's apt sources exactly as it found them. Choosing a PPA that publishes a
``Release`` for every supported codename is what keeps the sweep safe --
``run_examples.py`` runs every example over the same shared hosts, and the
baseline's Bitcoin PPA ships no ``noble`` Release, so an add stranded mid-run
made every later ``apt-get update`` exit 100 on a repository with no Release
(issue #123). A deadsnakes entry is always fetchable, so even an interrupted add
cannot poison a later apt transaction; the add-then-remove cycle still restores
the sources.

Adding a repository writes to the root-owned apt sources, so the request is
flagged ``sudo=True`` and the driver elevates its command over SSH.

The example is self-restoring for what it *adds*: the PPA is removed again at
the end. The prerequisite package is deliberately left installed, on the same
reasoning the ``ssh_chroot_jail`` example leaves its binary-list packages
behind -- it is the distribution's own tooling, and a minimal Ubuntu image
without it is exactly the host this example has to work on (issue #123 measured
``sudo: 'apt-add-repository': command not found`` on the Ubuntu 26.04 host).

Like the other apt examples, the request carries ``when=is_ubuntu``: the
predicate reads only static inventory data (``host.family``) and is a stable
module-level function, so both phases reach the same skip decision. The
driver skips a rejected request without materializing it -- the
``apt-add-repository`` command never runs on a non-Ubuntu host, where a PPA
would be meaningless even if the binary existed -- and plan and log render
``[skipped: when guard is_ubuntu]``. The shared ``inventory.json`` holds one
host in the ``"Ubuntu"`` family alongside hosts in other families, so each run
adds the PPA on the Ubuntu host and skips every other one.

Run it with::

    uv run python examples/modules/apt/apt_ppa.py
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
    apt,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The PPA to add, in full ``ppa:user/repo`` format. The deadsnakes Python PPA
# publishes a ``Release`` for every supported Ubuntu codename (jammy/noble/
# resolute), so a stranded entry never breaks a later ``apt-get update`` -- the
# reason it replaces the baseline's Bitcoin PPA (issue #123).
DEADSNAKES_PPA = "ppa:deadsnakes/ppa"

#: The package owning ``apt-add-repository``. ``apt.ppa`` shells out to that
#: binary and, by design, never installs it (``CommandNotFoundError`` is the
#: documented behaviour, the counterpart of Ansible's implicit
#: ``apt_repository`` dependency -- ``glusterfs`` role deviation D4), so the
#: example asks for it first. A host that already has it plans no change.
PPA_TOOL_PACKAGES = ("software-properties-common",)


def is_ubuntu(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision and the
    determinism guard holds. apt itself is the reason for the guard: on a
    non-Ubuntu host the request below would fail on a missing
    ``apt-add-repository`` binary, so the driver skips it instead.
    """
    return host.family == "Ubuntu"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the PPA tool, then add the PPA twice and remove it again.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The leading ``apt.packages`` request puts ``apt-add-repository`` on the
    host -- ``apt.ppa`` only runs the binary, it never installs it, so on a
    minimal image the add would abort with ``CommandNotFoundError`` before any
    source was written. It is idempotent on ``AptPackages``, so a host that
    already carries the package sends nothing and the three PPA requests below
    are the whole run. The operation is idempotent on ``AptSources``, so the
    second add is a guaranteed no-op in the apply phase -- the first add's
    source is visible to it through the fresh per-step fact cache -- while both
    plan as changes in the prepare phase, where nothing is sent. The closing
    remove leaves the host's sources as found. The deadsnakes PPA publishes a
    ``Release`` for every supported Ubuntu codename, so even a stranded add
    leaves a fetchable source -- unlike the Bitcoin PPA this example used to
    target, whose missing ``noble`` Release broke every later ``apt-get update``
    in the sweep (issue #123). Adding or removing a repository writes to the
    root-owned apt sources, so every request is flagged ``sudo=True`` and the
    driver elevates its commands over SSH.
    """
    yield op(
        apt.packages,
        name="Install the package owning apt-add-repository",
        packages=PPA_TOOL_PACKAGES,
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        apt.ppa,
        name="Add the deadsnakes ppa",
        src=DEADSNAKES_PPA,
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        apt.ppa,
        name="Add the deadsnakes ppa again",
        src=DEADSNAKES_PPA,
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        apt.ppa,
        name="Remove the deadsnakes ppa",
        src=DEADSNAKES_PPA,
        present=False,
        sudo=True,
        when=is_ubuntu,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # --dry: prepare phase only. The plan shows the changes the fact reads
        # propose (both adds, since the prepare phase mutates nothing), but no
        # command that mutates a host is sent. A request the ``when`` guard
        # rejects is planned as [skipped: when guard is_ubuntu] without
        # materializing it.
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
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())