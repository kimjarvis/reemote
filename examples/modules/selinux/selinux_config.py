# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage /etc/selinux/config with the ``selinux.config`` operation.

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

``selinux.config`` is a reemote original (the baseline ships no config
operation): it ensures the boot-time settings ``SELINUX=enforcing`` and
``SELINUXTYPE=targeted`` in ``/etc/selinux/config``. It supersedes the
``files.edit`` + ``files.move`` two-run recipe this example used to
demonstrate -- the whole spool-and-install dance is now inside the
operation, so one request in one deploy replaces the snapshot gather, the
controller-side gate and both runs. Internally the operation reads the
file's current text with the ``SelinuxConfigFile`` content fact, drops
every existing assignment of each requested key (commented ones included)
and appends ``KEY=value`` unquoted, the stock convention; a file that
already holds exactly the wanted assignments is a no-op, so re-running
the script changes nothing. When the content differs, the request sends
*two* commands: an unprivileged ``scp`` spooling the new text to a
deterministic ``/tmp`` path (reemote's transfers never elevate, which is
*why* the root-owned file cannot be written directly), then an elevated
``sh -c`` that copies it over ``/etc/selinux/config``, chmods it ``0644``
and removes the spool. The request's ``sudo=True`` applies to the install
only. A ``None`` setting is left untouched: pass just ``SELINUX`` or just
``SELINUXTYPE`` to manage one key alone. The deploy exercises both shapes:
it first ensures only ``SELINUX=permissive`` (leaving ``SELINUXTYPE``
untouched) and repeats the request as an apply-phase no-op, then ensures
both ``SELINUX=enforcing`` and ``SELINUXTYPE=targeted`` and repeats that
request as another no-op.

The settings are read when the system boots, so the edit takes effect at
the *next reboot* -- the runtime half is ``selinux.mode``'s job
(``setenforce``, see ``examples/modules/selinux/selinux_op_mode.py``), and
the ``Mode`` fact's ``config_mode`` field is how a deploy reads the
persistent setting back. **Warning**: switching a *disabled* subsystem to
enforcing additionally requires a full relabel -- request
``selinux.autorelabel`` (``examples/modules/selinux/selinux_autorelabel.py``)
before the reboot, or the boot will relabel nothing and services will fail
on unlabelled files. Changing ``SELINUXTYPE`` requires the matching policy
package to be installed.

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

The script does not leave the boot settings rewritten: ``main`` reads the
file's verbatim text through the ``SelinuxConfigFile`` fact *before* the demo
deploy runs, and a restore pass driven from a ``finally`` hands each host back
what the capture found -- the file's own ``SELINUX``/``SELINUXTYPE``
assignments re-ensured (fact-gated: a host whose original values match the
demo's final state plans nothing), or the file removed with ``files.file``
when the capture says it did not exist yet. A key the original file never
assigned stays at the demo's value, since the operation manages assignments
rather than deleting them -- stock configs always carry both keys.

Run it with::

    uv run python examples/modules/selinux/selinux_config.py --inventory inventory.json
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
    SelinuxConfigFile,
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

# The managed file. The restore pass reads the same path the operation
# manages (``selinux.config`` hard-codes it today; the constant keeps the
# capture, the restore and this script's prose naming one file).
CONFIG_PATH = "/etc/selinux/config"

# Each host's verbatim config text captured before the demo deploy ran
# (``None`` when the file did not exist), filled by ``main``.
# ``restore_deploy`` reads only this static snapshot, so its two phases
# agree, and offline it is empty -- the restore builds nothing.
ORIGINAL_TEXT: dict[str, str | None] = {}


def _setting(text: str | None, key: str) -> str | None:
    """The captured config text's active ``key=value``, or None.

    The mirror of ``selinux.config``'s drop-and-append on the read side:
    commented assignments are ignored and the last active one wins (the
    value libselinux applies). Pure text work, no facts -- the point is to
    turn the pre-deployment snapshot into the two arguments the restore
    request passes back.
    """
    value: str | None = None
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        name, sep, assigned = stripped.partition("=")
        if sep and name.strip() == key:
            value = assigned.strip()
    return value


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family == "RedHat"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Manage one key, then both keys, each repeated for idempotence.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The first pair sets only ``SELINUX`` (leaving ``SELINUXTYPE`` alone),
    the second sets both keys back to the enforcing target. The operation is
    idempotent on the file's own text: the repeat request in each pair plans
    as a change in prepare and reports a no-op in apply once the prior step's
    write is visible, and on a host whose live text already matches the file
    is left byte-for-byte unchanged.

    Writing /etc/selinux/config needs root, so all requests are flagged
    ``sudo=True`` -- the escalation covers the install command; the scp
    spool transfer always rides the connection as the login user.
    """
    yield op(
        selinux.config,
        name="Ensure SELINUX=permissive at boot",
        SELINUX="permissive",
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.config,
        name="Re-ensure SELINUX=permissive (no-op)",
        SELINUX="permissive",
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.config,
        name="Ensure SELINUX=enforcing, SELINUXTYPE=targeted at boot",
        SELINUX="enforcing",
        SELINUXTYPE="targeted",
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.config,
        name="Re-ensure SELINUX=enforcing, SELINUXTYPE=targeted (no-op)",
        SELINUX="enforcing",
        SELINUXTYPE="targeted",
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the config file the capture found.

    Branches only on ``ORIGINAL_TEXT`` -- the pre-deployment snapshot -- so
    the restore pass stays deterministic across its phases. A host whose
    file existed gets its own active ``SELINUX``/``SELINUXTYPE`` values
    re-ensured (the operation reads the live text and no-ops when they
    already match); a host whose file the demo created has it removed with
    ``files.file(present=False)`` again.
    """
    if host.name not in ORIGINAL_TEXT:
        return
    text = ORIGINAL_TEXT[host.name]
    if text is None:
        yield op(
            files.file,
            name="Remove the config file the demo created",
            path=CONFIG_PATH,
            present=False,
            sudo=True,
            when=is_redhat,
        )
        return
    boot_mode = _setting(text, "SELINUX")
    policy_type = _setting(text, "SELINUXTYPE")
    if boot_mode is not None or policy_type is not None:
        yield op(
            selinux.config,
            name="Restore the captured boot settings",
            SELINUX=boot_mode,
            SELINUXTYPE=policy_type,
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

        # Snapshot the config file's verbatim text on every RedHat host
        # *before* the demo rewrites it -- the same content fact the
        # operation itself reads, gathered read-only over connections that
        # are closed below.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")
        ORIGINAL_TEXT.clear()
        ORIGINAL_TEXT.update(
            await gather_fact(hosts, SelinuxConfigFile, CONFIG_PATH)
        )
        print("\n== Original config files (captured for the restore pass) ==")
        print(
            json.dumps(
                {
                    name: "absent" if text is None else _setting(text, "SELINUX")
                    for name, text in ORIGINAL_TEXT.items()
                },
                indent=2,
            )
        )
        restore_needed = bool(ORIGINAL_TEXT)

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
        # The undo pass runs even when the demo failed midway -- a spooled
        # config already installed is still handed back.
        if restore_needed and not args.check:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed restore leaves the boot settings altered, so it
                # must exit non-zero even when the demo itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())