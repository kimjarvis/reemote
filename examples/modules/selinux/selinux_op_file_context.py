# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Relabel a file's SELinux context components with ``selinux.file_context``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and parse
   it as JSON -- an inventory is just a list of dictionaries, which is exactly what
   JSON expresses -- then validate it up front with ``validate_inventory`` so a
   malformed file fails with an ``InventoryError`` naming the offending entry, *before*
   any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``). Each plain ``Host``
lazily opens an asyncssh connection from its ``connection`` data, gathers
facts and runs commands for real, and ``run`` closes those connections when
it finishes.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

``selinux.file_context`` ports the baseline's operation of the same name and
extends it to the *full* context: the baseline only sets the type (``chcon -t``),
while here each of ``se_type``, ``se_user``, ``se_role`` and ``se_level`` is
optional, at least one must be given, and only the components that differ
from the ``FileContext`` fact are relabelled. The deploy exercises every
path in order: it labels httpd's index page with a temporary type and
repeats the request (the second a no-op through the fresh per-step fact
cache), changes the type to ``httpd_sys_content_t`` and repeats it (no-op),
then asks for the whole context on the same file; the remaining components
already match the stock ``system_u:object_r:...:s0`` label, so it
demonstrates the component-wise no-op ("already had the requested context").

``chcon`` changes the *runtime* label of existing files only -- a relabel
(``restorecon`` or a boot-time autorelabel) reverts it to whatever the
persistent fcontext database says. The durable rule is
``selinux.file_context_mapping``'s job
(``examples/modules/selinux/selinux_op_file_context_mapping.py``). Relabelling
a root-owned system path needs root, so every request is flagged ``sudo=True``
and the driver elevates its ``chcon`` command over SSH.

Every request carries ``when=is_redhat``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``\"family\"`` key of the inventory entry -- and is a stable module-level function, so
the prepare and apply phases reach the same skip decision. The driver skips a rejected
request without materializing it, so on hosts outside the ``"RedHat"`` family neither
the commands nor the facts behind them run, and plan and log render the step as
``[skipped: when guard is_redhat]`` in its lockstep slot.

The script assumes the supporting SELinux tooling is already provisioned on
its hosts: run the standalone ``provision_selinux.py --inventory inventory.json
--present True`` first. It does not provision the tooling itself. It reads the
inventory file named by ``--inventory`` (e.g. ``inventory.json``), validated
up front with ``validate_inventory``. After printing the prepare-phase plan
``--check`` stops before the apply run, so no host is changed.

Nothing is left on the host. ``main`` first probes the file and its parent
directory with the ``FileExists`` fact and records both answers in a static
snapshot; a provision pass installs the placeholder index page (whose
``mkdir -p`` creates a missing ``/var/www/html``) *only* where the probe
found it absent, so the demo's ``chcon`` always has a real target. A
restore pass driven from a ``finally`` reads only that snapshot: a file
that existed before the demo is handed back its database label through
``selinux.restorecon`` -- deliberately stateless, so it always runs --
while a provisioned file, and a provisioned directory, are simply
removed. Even an interrupted demo therefore leaves the host exactly as it
was found.

Run it with::

    uv run python examples/modules/selinux/selinux_op_file_context.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    FileExists,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    files,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    selinux,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_selinux`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_selinux import inventory_parser

# The file to relabel and the type httpd may serve. chcon relabels existing
# paths only, so ``main`` provisions a missing file (and its directory)
# with a placeholder index page before the demo -- and removes exactly
# what it provisioned in the restore pass.
CONTEXT_PATH = "/var/www/html/index.html"
WEB_DIR = "/var/www/html"
CONTENT_TYPE = "httpd_sys_content_t"
TEMP_TYPE = "var_t"
INDEX_HTML = "<html><body><h1>reemote selinux example</h1></body></html>\n"

# Whether each path existed before the script touched it, filled by
# ``main`` from the ``FileExists`` fact. ``provision_deploy`` and
# ``restore_deploy`` read only these static snapshots, so their phases
# agree, and offline they are empty -- neither pass builds anything.
ORIGINAL_FILE: dict[str, bool] = {}
ORIGINAL_DIR: dict[str, bool] = {}

def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family == "RedHat"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Set a temporary type, then the httpd type, then the full context.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The temporary type is set and repeated (second request a no-op in
    apply), the type is changed to ``CONTENT_TYPE`` and repeated (no-op),
    then all four context components are named on the same file -- a no-op
    once the stock user/role/level already match.

    Relabelling a root-owned path needs root, so all requests are flagged
    ``sudo=True`` and the driver elevates their ``chcon`` commands.
    """
    yield op(
        selinux.file_context,
        name=f"Label index.html {TEMP_TYPE}",
        path=CONTEXT_PATH,
        se_type=TEMP_TYPE,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.file_context,
        name=f"Re-label index.html {TEMP_TYPE} (no-op)",
        path=CONTEXT_PATH,
        se_type=TEMP_TYPE,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.file_context,
        name=f"Label index.html {CONTENT_TYPE}",
        path=CONTEXT_PATH,
        se_type=CONTENT_TYPE,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.file_context,
        name=f"Re-label index.html {CONTENT_TYPE} (no-op)",
        path=CONTEXT_PATH,
        se_type=CONTENT_TYPE,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.file_context,
        name="Ensure the full context of index.html",
        path=CONTEXT_PATH,
        se_type=CONTENT_TYPE,
        se_user="system_u",
        se_role="object_r",
        se_level="s0",
        sudo=True,
        when=is_redhat,
    )


def provision_deploy(host: Host) -> Generator[OperationRequest]:
    """Install the placeholder index page where the probe found it missing.

    Branches only on the ``ORIGINAL_FILE`` snapshot, so both phases of this
    pass agree. ``files.install`` is content-idempotent and its elevated
    install ``mkdir -p``s the parent, so one request provisions the whole
    ``/var/www/html/index.html`` target; a host that already had the file
    (or was never captured) yields nothing here.
    """
    if ORIGINAL_FILE.get(host.name) is not False:
        return
    yield op(
        files.install,
        name="Provision the index page",
        content=INDEX_HTML,
        dest=CONTEXT_PATH,
        mode="0644",
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the pre-demo state of the file and directory.

    Branches only on the snapshots, so the restore pass stays
    deterministic. A file that existed before was only *relabelled*: a
    (stateless, always-running) ``selinux.restorecon`` puts its database
    label back. A provisioned file is removed again with ``files.file``,
    and the ``/var/www/html`` directory only when the capture proved it
    missing too -- a pre-existing tree is never deleted.
    """
    existed = ORIGINAL_FILE.get(host.name)
    if existed is None:
        return
    if existed:
        yield op(
            selinux.restorecon,
            name="Restore index.html's database label",
            path=CONTEXT_PATH,
            recurse=False,
            sudo=True,
            when=is_redhat,
        )
        return
    yield op(
        files.file,
        name="Remove the provisioned index page",
        path=CONTEXT_PATH,
        present=False,
        sudo=True,
        when=is_redhat,
    )
    if ORIGINAL_DIR.get(host.name) is False:
        yield op(
            files.directory,
            name="Remove the provisioned document root",
            path=WEB_DIR,
            present=False,
            sudo=True,
            when=is_redhat,
        )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    restore_needed = False
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Probe both paths on every RedHat host *before* anything is
        # created or relabelled -- read-only ``FileExists`` gathers over the
        # inventory's own connections, which are closed below.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")
        ORIGINAL_FILE.clear()
        ORIGINAL_DIR.clear()
        ORIGINAL_FILE.update(await gather_fact(hosts, FileExists, CONTEXT_PATH))
        ORIGINAL_DIR.update(await gather_fact(hosts, FileExists, WEB_DIR))
        print("\n== Original paths (captured for the provision/restore passes) ==")
        print(json.dumps({"file": ORIGINAL_FILE, "dir": ORIGINAL_DIR}, indent=2))
        restore_needed = bool(ORIGINAL_FILE)

        # Give the demo a real target before it runs: this pass creates the
        # index page only where the probe above found it missing.
        if False in ORIGINAL_FILE.values() and not args.check:
            print("\n== Provision pass (create the demo's target) ==")
            _, provision_report, _ = await run(inventory, provision_deploy)
            assert provision_report is not None
            print(format_log(provision_report))

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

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
    finally:
        # Close the capture connections the demo's ``run`` never owned.
        await asyncio.gather(*(host.aclose() for host in hosts))
        # The undo pass runs even when the demo (or provisioning) failed
        # midway -- a partially relabelled or provisioned path is still
        # handed back.
        if restore_needed and not args.check:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed restore leaves the file or its label altered, so
                # it must exit non-zero even when the demo itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())