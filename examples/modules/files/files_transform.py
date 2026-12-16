# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: edit a root-owned file with a pure transform via files.transform.

This is a *usage* example, not part of the library. ``files.transform`` is the
root-owned sibling of ``files.edit``: it applies the same caller-supplied
*pure transform* to a file's current text, but it writes the result back
through the spool-and-install path instead of ``files.edit``'s unprivileged
scp. That is what lets it converge a protected file -- a config under ``/etc``
such as ``/etc/httpd/conf/httpd.conf`` -- in a single deploy.

Why not ``files.edit``? The put/edit transfers ride **unprivileged** scp as
the login user, so ``sudo``/``su`` do not apply to them and the target must be
writable by that user; a root-owned file is out of reach. The old recipe --
``files.edit`` into a writable path, then ``files.move(sudo=True)`` into place
-- spans TWO runs, because ``files.move`` raises on the not-yet-created spool
in the prepare phase. ``files.transform`` reads the file, transforms it and
installs the result from ONE request:

1. Read + transform: the operation reads the target's current text with the
   ``FileContents`` fact (``None`` when the file is absent) and hands it to
   ``transform``.
2. Compare: the transformed text is compared against the file's content; when
   they already match, nothing is yielded and the request reports no change.
3. Spool + install: when they differ, the write is delegated to
   ``files.install`` -- an ``InstallSpoolCommand`` transfer copies the text
   over scp to a dest-derived ``/tmp`` spool (unprivileged regardless of the
   request's ``sudo``), then an ``InstallCommand`` shell runs
   ``mkdir -p``/``cp``/optional ``chown``/``chmod``/``rm -rf`` wrapped in
   ``sh -c`` so the family escalation tool elevates every step.

The transform is a plain module-level function taking the current content
(``str``, or ``None`` when the file is absent) and returning the desired
content as a ``str``. Two rules matter, exactly as for ``files.edit``:

* It must be **idempotent** -- ``transform(transform(x)) == transform(x)`` --
  so a second run is a no-op. Here ``ensure_listen_directive`` sets the
  ``Listen`` directive's port only when it is not already the wanted value,
  preserving every other line, comment and blank line in the file.
* It must be a **stable, hashable object** -- a module-level function, never a
  lambda or closure built inside the deploy generator. ``files.transform``
  stores it in the ``OperationRequest`` kwargs, which the determinism guard
  compares by value across the prepare and apply phases; a fresh callable per
  phase would diverge and raise ``DeterminismError``.

``docs/migrating.md`` describes the transform contract and how to write one in
detail. The optional ``mode``/``user``/``group`` parameters are forwarded to
the install, so the same request that lands the edit can also set the file's
permissions and owner; idempotence stays content-only, so a mode- or owner-only
drift does not re-install (``files.file`` converges metadata).

The script transforms a demo config under ``/etc`` twice with the very same
deploy: the first run writes, the second reads the content back and reports no
change on every host. A cleanup pass then removes the demo config so the host
is left as found. Unlike the pytest suite -- which injects the test
framework's ``SimulatedHost`` via ``run``'s ``host_factory`` and never touches
the network -- this example uses the *default* factory (``Host.from_inventory``):
each plain ``Host`` lazily opens an asyncssh connection, ``cat``s the file for
real, and spools + installs the transformed content when it differs.

No ``when`` guard is carried here, and the elevation is family-aware: a stock
Alpine image ships no ``sudo`` at all -- only a passwordless ``doas`` -- so a
hard-coded ``sudo=True`` would render on the wire and fail there. Each elevated
request instead spreads ``privilege_kwargs(host.family)`` from the table below,
the spelling ``files_ini_option.py`` establishes. The requests' own commands
are family-neutral shell text, so the same deploy runs on every host in the
inventory, and plan and log show a real command (or "no change") in each host's
lockstep slot instead of a ``[skipped: when guard ...]`` line.

The script assumes the supporting software is already provisioned: run the
standalone ``provision_files.py --inventory inventory.json --present True``
first. It uses only ``files.transform`` and ``files.file`` and does not
provision anything itself. The inventory path is given by ``--inventory``
(e.g. ``inventory.json``); edit that file to target your machines. ``--check``
stops after the dry plan; a real run applies both transforms and then removes
the demo config in a cleanup pass.

Run it with::

    uv run python examples/modules/files/files_transform.py --inventory inventory.json
"""

import asyncio
import json
import re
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
    files,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_files`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_files import inventory_parser

# The root-owned file to edit: a demo config under /etc, which the login user
# cannot write directly -- only the elevated install half can. Point this at a
# real protected config (eg /etc/httpd/conf/httpd.conf) on your own hosts.
REMOTE_PATH = "/etc/reemote-transform-demo.conf"

# The port the transform converges the Listen directive to.
LISTEN_PORT = "8080"


# The escalation tool per OS family: the elevated half needs root, but a
# stock Alpine image ships no sudo at all, only a passwordless doas, so the
# sudo-only spelling that works on Ubuntu and RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def ensure_listen_directive(current: str | None) -> str:
    """Pure, idempotent transform: return content with ``Listen <port>`` set.

    Takes the file's current text (or ``None`` when it is absent) and returns
    the desired text. Any existing ``Listen`` line is rewritten to the wanted
    port; when the file already listens on it -- or has no ``Listen`` line and
    one is appended -- a second pass returns the same text, so the transform is
    a fixpoint and ``files.transform`` reports no change. Every other line,
    comment and blank line is preserved verbatim.
    """
    wanted = f"Listen {LISTEN_PORT}"
    text = current or ""
    lines = text.splitlines()
    replaced = False
    for index, line in enumerate(lines):
        if re.match(r"^\s*Listen\b", line):
            lines[index] = wanted
            replaced = True
    if not replaced:
        lines.append(wanted)
    return "\n".join(lines) + "\n"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Transform the same root-owned file twice: the second proves idempotence.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError). The
    transform is a module-level function -- the same object in both phases --
    which is what keeps the two ``OperationRequest`` values equal. Each request
    is flagged with the family's escalation tool: the scp spool transfer
    always rides as the login user, and only the install half elevates to
    overlay the ``/etc`` file.
    """
    become = privilege_kwargs(host.family)
    yield op(
        files.transform,
        name="Ensure Listen directive",
        path=REMOTE_PATH,
        transform=ensure_listen_directive,
        **become,
    )
    yield op(
        files.transform,
        name="Re-ensure Listen directive",
        path=REMOTE_PATH,
        transform=ensure_listen_directive,
        **become,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the demo config so the shared host is left as found."""
    become = privilege_kwargs(host.family)
    yield op(
        files.file,
        name="Remove demo config (cleanup)",
        path=REMOTE_PATH,
        present=False,
        **become,
    )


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

        # --dry: prepare phase only. The file is still ``cat``'d over SSH
        # (read-only) so the plan reflects each host's real pre-deployment
        # state; no content is spooled or installed.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # First real run: spool + install on every host whose content differs.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Log: transform config (first run) ==")
            assert report is not None
            print(format_log(report))

            # Second run of the SAME deploy: FileContents now reads back what the
            # first run installed, so the transform is a fixpoint and every request
            # reports no change.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Log: transform config (second run, no-op) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Cleaning up the demo config ==")
            try:
                await run(inventory, cleanup)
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
