# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: manage a regular file on real hosts of every family with files.file.

This is a *usage* example, not part of the library. It drives the
``files.file`` operation through reemote's two-phase execution model:

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON -- an inventory is just a list of dictionaries, which
   is exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Write a *deploy generator* that yields ``op(...)`` requests -- the
   ``www`` account and directory prerequisites, then the ``files.file``
   ones. The generator is plain sync code -- it only describes work, it
   never touches a host.
3. Call ``run(inventory, deploy, dry=True)`` for the prepare phase: the
   operation is materialized against each host's real pre-deployment state
   (read-only fact gathering over SSH) and ``format_plan`` shows what would
   change. Nothing is sent.
4. Call ``run(inventory, deploy)`` for the real run: prepare again, then
   apply in lockstep across hosts, with ``format_log`` showing every
   command and whether it changed anything.

The operation is idempotent in exactly the ``files.directory`` shape: it
stats the path once through the ``File`` fact and yields only the commands
that close a gap. An absent file is created with ``touch``, then
``chmod``/``chown`` when ``mode``/``user``/``group`` are requested, and a
missing parent directory is ``mkdir -p``'d first (``create_remote_dir``,
on by default -- an *existing* parent is left alone, so manage its own
mode/owner with ``files.directory``, as the deploy below does). An
existing file re-runs only the
``chmod``/``chown`` whose values differ from the fact's metadata, and
``present=False`` removes a regular file with ``rm -f`` -- the primitive
``files.link``'s readlink-based check cannot provide.

The deploy first ensures the ``www`` group and user and the web-root
directory chain, then ensures the same file twice to prove idempotence:
the second file request is a guaranteed
no-op because the first request's ``touch``/``chmod``/``chown``
are visible to it through the fresh per-step fact cache -- exactly the
"act, then read" property the lockstep apply phase provides. A final
request removes a stale marker to show the ``rm -f`` branch.

``/srv/web`` and the ``www`` ownership are root-owned, so those requests
carry the family's escalation tool: the driver wraps every shell in it (the
log shows ``$ sudo touch ...`` on sudo hosts, ``$ doas -n ...`` on Alpine).
The ``www`` account is not assumed to exist: the
deploy's first two requests ensure it with ``server.group`` and
``server.user`` (a system account with a nologin shell and no home), so
the ``chown`` never fails on an unknown user -- both steps are no-ops once
the account is there. The ``/srv/web`` and ``/srv/web/conf.d`` directories
are ensured ``755`` ``www:www`` by ``files.directory`` requests: the
``File`` fact reads *unprivileged*, so every parent must stay traversable
by the login user -- a ``750`` web root would hide the file from the fact
and every run would plan a re-create. The marker lives in ``/tmp``,
writable by any login user, so its removal needs no elevation. The baseline
also offers ``force``/``force_backup`` here; reemote keeps ``force`` (a
non-file is removed with ``rm -rf`` and recreated; without it such a path
raises ``ValueError``) but deliberately drops the timestamped backup ``mv``,
whose ``datetime.now()`` would differ between the phases. The ``touch``
option is *not* used below: like the baseline's, it is deliberately
non-idempotent and would re-run the ``touch`` on every pass.

Unlike the pytest suite -- which injects the test framework's
``SimulatedHost`` via ``run``'s ``host_factory`` and never touches the
network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection, stats the file for real, and runs the shells when a gap needs
closing.

No ``when`` guard is carried here, and the elevation is family-aware: a stock
Alpine image ships no ``sudo`` at all -- only a passwordless ``doas`` -- so a
hard-coded ``sudo=True`` would render on the wire and fail there. Each elevated
request instead spreads ``privilege_kwargs(host.family)`` from the table below,
the spelling ``files_ini_option.py`` establishes. The account pair needs no
per-family pin: ``server.group`` and ``server.user`` probe their own backend by
resolving the ``addgroup`` applet to the busybox binary, so the Ubuntu demo
host -- which ships that binary beside Debian's ``addgroup`` -- still gets the
shadow ``groupadd`` it wants (issue #89). Every other request is
family-neutral shell text, so the same deploy runs on every host in the
inventory, and plan and log show a real command (or "no change") in each host's
lockstep slot instead of a ``[skipped: when guard ...]`` line. A cleanup pass
removes the config file, its directories and the ``www`` account so the shared
host is left as found.

The script assumes the supporting software is already provisioned: run the
standalone ``provision_files.py --inventory inventory.json --present True``
first. It uses ``server.group``, ``server.user``, ``files.directory`` and
``files.file`` and does not provision anything itself. The inventory path is
given by ``--inventory`` (e.g. ``inventory.json``); edit that file to target
your machines. ``--check`` stops after the dry plan; a real run applies the
deploy and then removes the demo artifacts in a cleanup pass.

Run it with::

    uv run python examples/modules/files/files_op_file.py --inventory inventory.json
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
    files,
    format_log,
    format_plan,
    op,
    run,
    server,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_files`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_files import inventory_parser

# The configuration file to ensure: a root-owned path and ownership, so the
# requests are elevated. The ``www`` owner is provisioned by the deploy's
# first two requests; the directory chain ahead of the file is kept
# login-user-traversable (755) so the unprivileged File fact can see it.
CONFIG_PATH = "/srv/web/conf.d/app.conf"
WEB_DIR = "/srv/web"
CONF_DIR = "/srv/web/conf.d"

# A stale marker in /tmp, writable by whatever account the inventory logs in
# as: removal needs no elevation, and files.file is the operation that can
# remove a *regular* file.
MARKER_PATH = "/tmp/reemote-marker"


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


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the www account and dirs, the same file twice, then a marker.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The first two requests provision the ``www`` group and system user the
    file requests chown to -- elevated, and no-ops once the account exists.
    The next two keep the web-root chain ``755`` ``www:www``: the ``File``
    fact reads unprivileged, so a non-traversable parent would hide the
    file and break the idempotence below. The file requests are elevated
    too: the path and the ``www`` ownership are root-owned. The octal mode
    spelling ``"640"`` normalises to the int the ``File`` fact reports, so
    a repeat reads as already in state. The removal is unprivileged -- the
    marker path is login-user writable.
    """
    become = privilege_kwargs(host.family)
    yield op(
        server.group,
        name="Ensure www group",
        group="www",
        system=True,
        **become,
    )
    yield op(
        server.user,
        name="Ensure www user",
        user="www",
        group="www",
        system=True,
        shell="/sbin/nologin",
        ensure_home=False,
        **become,
    )
    yield op(
        files.directory,
        name="Ensure web root",
        path=WEB_DIR,
        mode="755",
        user="www",
        group="www",
        **become,
    )
    yield op(
        files.directory,
        name="Ensure conf.d dir",
        path=CONF_DIR,
        mode="755",
        user="www",
        group="www",
        **become,
    )
    yield op(
        files.file,
        name="Ensure app config",
        path=CONFIG_PATH,
        mode="640",
        user="www",
        group="www",
        **become,
    )
    yield op(
        files.file,
        name="Re-ensure app config",
        path=CONFIG_PATH,
        mode="640",
        user="www",
        group="www",
        **become,
    )
    yield op(
        files.file,
        name="Remove stale marker",
        path=MARKER_PATH,
        present=False,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the demo config, its directories and the www account."""
    become = privilege_kwargs(host.family)
    yield op(
        files.file,
        name="Remove app config (cleanup)",
        path=CONFIG_PATH,
        present=False,
        **become,
    )
    yield op(
        files.directory,
        name="Remove conf.d dir (cleanup)",
        path=CONF_DIR,
        present=False,
        **become,
    )
    yield op(
        files.directory,
        name="Remove web root (cleanup)",
        path=WEB_DIR,
        present=False,
        **become,
    )
    yield op(
        server.user,
        name="Remove www user (cleanup)",
        user="www",
        present=False,
        **become,
    )
    yield op(
        server.group,
        name="Remove www group (cleanup)",
        group="www",
        present=False,
        **become,
    )
    yield op(
        files.file,
        name="Remove stale marker (cleanup)",
        path=MARKER_PATH,
        present=False,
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

        # --dry: prepare phase only. The file is still stat'ed over SSH
        # (read-only) so the plan reflects each host's real pre-deployment
        # state; no command is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts. The account
            # steps create www when missing and the directory steps keep the
            # chain traversable; the first file request runs touch/chmod/chown
            # as needed; the second sees the file in the desired state and
            # reports no change; the last removes the marker only when it is
            # there.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Cleaning up the web root and account ==")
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
        # The library already reports every host-level failure as a typed
        # error whose message names the host and the failing command. Print
        # that message -- no traceback -- and exit non-zero so the failure
        # stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
