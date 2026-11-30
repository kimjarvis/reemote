# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure a resource limit (baseline server.security_limit parity).

This is a *usage* example, not part of the library. It shows reemote's
``server.security_limit`` operation, baseline ``server.security_limit``
parity for ``/etc/security/limits.conf``: the deploy ensures every host
in the inventory carries ``* soft nofile 1024``, elevated because the
limits file is root-owned and ``pam_limits`` reads it as every user.

``server.security_limit`` is a **spool-and-install** operation, and it
replaces the earlier ``files.edit`` + demo-side ``limits_install`` example
recipe that used to live in this file: the fact read, the line edit and the
install now happen inside one operation, so a single deploy suffices. In one
request it reads the raw ``/etc/security/limits.conf`` text through the
``AuthorizedKeysFile`` content fact, applies the baseline's anchored ``files.line``
lookup on the controller (the value is NOT part of the pattern, so a stale
value is normalized in place), scp's the transformed text to a deterministic
``/tmp`` spool (the transfer rides the login user -- transfers never elevate),
and installs it over ``/etc/security/limits.conf`` with an elevated ``sh -c``
(``chmod 0644``, spool removed). The log shows the family's two privilege
levels: an unprivileged ``$ scp <limits.conf> -> ...`` line followed by
``$ sudo sh -c '...'``.

The operation is idempotent at the content level -- the baseline's ``files.line``
no-op when a matching line already reads exactly the replacement: a host whose
limits.conf already carries the line plans no change, and a second run is a
no-op everywhere. One documented deviation: the desired content always ends in
one trailing newline, so a file missing its final newline is rewritten once
even when the line itself is correct. The match regex escapes domain, type and
item literally (``re.escape``), the hardening over the baseline's raw BRE
interpolation; an item prefix like ``nofilex`` matches (the baseline's ``.*$``) while
a commented-out line does not (the anchor). The ``value`` accepts both an
``int`` and a symbolic string such as ``"unlimited"`` (the baseline types it ``int``
but its own fixture passes ``"unlimited"``).

Every failure mode of the run -- an unreachable host, a rejected elevation, or
an install step that exits non-zero -- reaches ``main`` as a typed error whose
message already names the host, so ``main`` catches them and prints one line
each instead of a traceback.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``): each plain ``Host``
lazily opens an asyncssh connection, reads ``/etc/security/limits.conf`` for
real, and installs the limit with the family's own escalator where needed.

No request carries a ``when`` guard: the state this operation manages exists
on every Linux distribution, so the deploy runs on the ``"Alpine"``,
``"Ubuntu"`` and ``"RedHat"`` hosts alike and no step renders as
``[skipped: when guard ...]`` in its lockstep slot. What does differ by family
is the escalator: ``is_alpine`` reads the static ``host.family`` and each
request passes ``sudo=not doas, doas=doas``, because the Alpine demo host
ships no ``sudo`` binary at all and its elevated commands have to ride the
driver's passwordless ``doas -n``.

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/server/server_security_limit.py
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
    op,
    run,
    server,
    validate_inventory,
)

# The limit to ensure: the baseline's documented example ("Set nofile limit for
# all users"). The value is an int here; the operation also accepts a symbolic
# string such as "unlimited".
DOMAIN = "*"
LIMIT_TYPE = "soft"
ITEM = "nofile"
VALUE = 1024

def is_alpine(host: Host) -> bool:
    """Whether the host escalates with ``doas`` rather than ``sudo``.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- but the escalator
    choice: the Alpine demo host ships no ``sudo`` binary at all, so its
    elevated commands need the driver's passwordless ``doas -n``, while the
    Ubuntu and RedHat hosts elevate through ``sudo``.
    """
    return host.family == "Alpine"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure every host carries the nofile limit, elevated.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases; whether the limit line is already present -- and whether
    its value is current -- is decided inside the operation against the
    freshly gathered content fact, per phase.
    """
    doas = is_alpine(host)
    yield op(
        server.security_limit,
        name="Set nofile limit for all users",
        domain=DOMAIN,
        limit_type=LIMIT_TYPE,
        item=ITEM,
        value=VALUE,
        sudo=not doas,
        doas=doas,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # --dry: prepare phase only. The /etc/security/limits.conf text is
        # still gathered over SSH (read-only) so the plan reflects each
        # host's real pre-deployment state; nothing is uploaded or installed.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply in lockstep across hosts. Each host
        # gets its limit line set where it differs; a second run plans no
        # change.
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
    except HostConnectionError as exc:
        # A host could not be reached over SSH at all. Report it plainly --
        # naming every unreachable host -- instead of dumping an asyncssh
        # traceback, and exit non-zero so the failure is script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except PrivilegeError as exc:
        # The host was reached but rejected the ``sudo=True`` elevation -- a
        # wrong ``sudo_password``, or a run-as user the login user may not
        # become. One line naming the host; the detail stays on ``__cause__``.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except CommandError as exc:
        # The install step exited non-zero. The typed message already names
        # the host, the credential-free command and its stderr, so print
        # just that.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())