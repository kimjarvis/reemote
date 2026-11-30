# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Assign ownertrust to a GPG key on the target host, idempotently.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, none of them guarded by a ``when`` predicate, so every host in
   the inventory runs the same two requests.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

``gpg.trust`` assigns ownertrust to a full fingerprint in the *executing
user's* trust database. One ``GpgTrustCommand`` renders a single
``sh -c`` that printf-pipes one ``<fpr>:<n>:`` line into
``gpg --batch --import-ownertrust``. ``level`` is one of ``unknown``,
``never``, ``marginal``, ``full`` or ``ultimate`` (anything else raises
``ValueError`` before a command is sent) and maps to gpg's numeric
values, ultimate=6. The request is elevated here -- ``sudo`` on the
Ubuntu and RedHat hosts, ``doas`` on Alpine -- to act on root's trust
database.

The operation is idempotent against the ``GpgTrust`` fact, compared by
level *name*: a trustdb entry of 5 or 6 both satisfy ``ultimate`` (gpg
itself exports a freshly generated own key as 6). A fingerprint already
at the requested level reports no change and sends nothing.

The deploy yields the same assignment request twice: in the prepare
phase (where nothing is sent) both plan as changes when the level
differs, but in the apply phase the second request's fresh per-step fact
read sees the assignment the first import wrote and reports it already
at that level.

No request carries a ``when`` guard: the deploy runs on every host the shared
``inventory.json`` holds -- the Alpine host, both RedHat hosts and the Ubuntu
one -- so plan and log show a line per host instead of a
``[skipped: when guard ...]`` one. What differs per family is the escalator:
the Alpine demo host ships no ``sudo`` binary at all, so its elevated trust
command needs the driver's passwordless ``doas -n``, while the Ubuntu and
RedHat hosts elevate through ``sudo``; the deploy reads the choice from the
host's static ``family``. gpg is not part of the Alpine base image, so
``main`` first awaits ``provision_gpg`` from the sibling ``provision_gpg.py``,
which installs the family's own package (``gnupg`` via ``apt.packages``,
``gnupg2`` via ``dnf.packages``, ``gnupg`` via ``apk.packages``) idempotently
-- without it the ``GpgTrust`` fact probe would raise ``CommandNotFoundError``
on that host. The fingerprint below is absent from the demo keychains, so the
import assigns ownertrust for an unknown key and gpg exits 0 -- harmless on
the shared hosts. The inventory is read from ``inventory.json`` in the current
working directory; edit it there to target your machines.

Run it with::

    uv run python examples/modules/gpg/gpg_trust.py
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
    format_log,
    format_plan,
    gpg,
    op,
    run,
    validate_inventory,
)

# The gpg provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_gpg`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_gpg import provision_gpg

# The Docker CE release key's full fingerprint -- ownertrust is always
# assigned by fingerprint, never by a short id.
FINGERPRINT = "9DC858229FC7DD38854AE2D88D81803C0EBFCD88"

def is_alpine(host: Host) -> bool:
    """Whether the host escalates with ``doas`` rather than ``sudo``.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- but the escalator
    choice: the Alpine demo host ships no ``sudo`` binary at all, so its
    elevated gpg commands need the driver's passwordless ``doas -n``, while
    the Ubuntu and RedHat hosts elevate through ``sudo``. The package that put
    ``gpg`` there in the first place is picked the same way, per family, in
    ``provision_gpg.py``.
    """
    return host.family == "Alpine"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Trust the demo key ultimately in root's trust database, twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    The second request demonstrates idempotence: its apply-phase fact
    read sees the assignment the first import wrote and reports no
    change.

    Writing root's trustdb needs elevation -- with ``doas`` on Alpine and
    ``sudo`` on the other two families, read from the host's static
    ``family`` above.
    """
    doas = is_alpine(host)
    yield op(
        gpg.trust,
        name="Trust demo GPG key ultimately",
        fingerprint=FINGERPRINT,
        level="ultimate",
        sudo=not doas,
        doas=doas,
    )
    yield op(
        gpg.trust,
        name="Trust demo GPG key ultimately (again)",
        fingerprint=FINGERPRINT,
        level="ultimate",
        sudo=not doas,
        doas=doas,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install gpg on every host of the three families before anything
        # below reads or mutates gpg state, so the example runs even on the
        # Alpine host, whose base image ships no gpg (see provision_gpg.py).
        print("\n== Provisioning gpg (provision_gpg.py) ==")
        await provision_gpg(inventory)

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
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