# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install a custom SELinux policy module with ``selinux.module``.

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

``selinux.module`` is a reemote original (the baseline ships no module
operation): it manages compiled policy modules in the semodule store via a
four-state machine -- ``present`` installs (``semodule -X <priority> -i
<source>``) or re-enables a disabled instance, ``absent`` removes
(``-r``), ``enabled``/``disabled`` flip an installed instance (``-e``/
``-d``). Here a custom ``myhttpd`` package is installed at the default
priority 400. The parameter is named ``module_name`` rather than ``name``
because ``op()`` reserves ``name`` for the request label (the baseline's
``bool_name`` precedent).

Prerequisite: the script builds the compiled ``.pp`` package on the hosts
themselves with a ``Shell`` action before the demo: it writes a
``myhttpd.te`` under ``/tmp`` -- a declaration plus one allow rule, since
``checkmodule`` rejects an empty module body -- and runs ``checkmodule -M
-m`` and ``semodule_package`` elevated through one ``sh -c`` chain; a
failed build aborts the script before the demo, printing the compiler
output. The build does not install
packages: it assumes the supporting SELinux tooling is already provisioned
(``checkpolicy`` supplies ``checkmodule``/``semodule_package``); run the
standalone ``provision_selinux.py --inventory inventory.json --present
True`` first. Idempotence reads the ``Modules`` fact (``semodule -lfull``):
an instance with the same name at the same priority that is already enabled
makes ``present`` a no-op. The first deploy yields the *same* install
request twice: the prepare phase plans both as changes when the module is
absent, while the apply phase installs on the first and reports the second
as a no-op through the fresh per-step fact cache.

The ``absent``/``enabled``/``disabled`` states belong in their *own*
deploys against hosts where the module is already installed: the prepare
phase compares every request against the pre-deployment state, and
enabling or disabling a module that is not yet installed raises a
``ValueError`` there -- install first, then manage the state in a second
run (the two-deploy split ``examples/core/composition/two_deploy_split.py``
explains). The script runs that second deploy after the install: it
disables the module and repeats it (second a no-op in apply), then enables
it and repeats that (no-op), exercising both state transitions; the
``absent`` state is used by the restore pass.

``semodule`` rewrites the root-owned policy store, so all requests are
flagged ``sudo=True`` and the driver elevates their commands over SSH.

Every request carries ``when=is_redhat``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``\"family\"`` key of the inventory entry -- and is a stable module-level function, so
the prepare and apply phases reach the same skip decision. The driver skips a rejected
request without materializing it, so on hosts outside the ``"RedHat"`` family neither
the commands nor the facts behind them run, and plan and log render the step as
``[skipped: when guard is_redhat]`` in its lockstep slot.

It reads the inventory file named by ``--inventory`` (e.g. ``inventory.json``),
validated up front with ``validate_inventory``. After printing the
prepare-phase plan ``--check`` stops before the build, both apply runs and the
restore pass, so no host is changed.

Nothing is left on the host: ``main`` snapshots the ``Modules`` store
*before* building and installing -- classifying each host as ``absent``,
``enabled``, ``disabled`` or ``mixed`` -- and a restore pass driven from a
``finally`` removes the module (``semodule -r``, state ``absent``) on hosts
where it was not installed before, and re-asserts the captured ``enabled`` or
``disabled`` state on a pre-installed host (an idempotent no-op when the demo
finished). A host whose pre-existing instances disagree at different
priorities (``mixed``) is skipped by the demo and the restore alike, because
the name-keyed ``-e``/``-d`` cannot rebuild that mixture. The build sources --
the ``/tmp`` directory and ``.pp`` package -- are then deleted elevated,
whatever the demo did, so even an interrupted run leaves no module and no
stray files behind.

Run it with::

    uv run python examples/modules/selinux/selinux_module.py --inventory inventory.json
"""

import asyncio
import json
import shlex
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    Module,
    Modules,
    OperationRequest,
    PrivilegeError,
    Shell,
    format_log,
    format_plan,
    gather_action,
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

# The module to install: a custom httpd policy compiled to a .pp package on
# the hosts before the demo runs. Shared by the install requests below so
# they carry identical operation kwargs (only the log ``name`` differs),
# which makes the second a guaranteed no-op in the apply phase.
MODULE_NAME = "myhttpd"
MODULE_SOURCE = "/tmp/myhttpd.pp"
MODULE_DIR = "/tmp/reemote-selinux-module"

# The build the demo depends on, run elevated through a ``Shell`` action:
# write a module declaration, then compile and package it at MODULE_SOURCE.
# The build steps chain with ``&&`` and fail fast -- a broken build never
# reaches the demo.
#
# ``Shell`` sends its command to ``sudo`` verbatim, and ``sudo`` execs its
# command directly rather than through a shell -- an unwrapped ``&&`` chain
# would elevate only its first command (``mkdir``) and run the source write
# and compilers unprivileged, which cannot write into the root-owned build
# directory. One ``sh -c`` wrapper elevates the whole chain.
#
# ``checkmodule`` needs more than the module header: a body-less ``.te``
# dies with "syntax error at token ''" at EOF, and the compiled module
# must reference real policy symbols, so the declaration carries one
# allow rule over types the stock targeted policy already ships.
MODULE_TE_SOURCE = (
    f"module {MODULE_NAME} 1.0;\\n"
    "require {\\n"
    "\\ttype httpd_t;\\n"
    "\\tclass file getattr;\\n"
    "}\\n"
    "allow httpd_t httpd_t:file getattr;\\n"
)

BUILD_STEPS = (
    f"mkdir -p {MODULE_DIR} && "
    f"printf {shlex.quote(MODULE_TE_SOURCE)} "
    f"> {MODULE_DIR}/{MODULE_NAME}.te && "
    f"checkmodule -M -m -o {MODULE_DIR}/{MODULE_NAME}.mod "
    f"{MODULE_DIR}/{MODULE_NAME}.te && "
    f"semodule_package -m {MODULE_DIR}/{MODULE_NAME}.mod -o {MODULE_SOURCE}"
)

BUILD_COMMAND = f"sh -c {shlex.quote(BUILD_STEPS)}"

# The module store state each RedHat host started with: "absent" (no
# myhttpd instance), "enabled" or "disabled" (every instance agrees), or
# "mixed" (instances at different priorities disagree), filled by ``main``
# from the ``Modules`` fact before any mutation. The deploys read only this
# static snapshot, so their two phases agree; offline it is empty, the demo
# deploys still build their requests and the restore builds nothing.
ORIGINAL_STATES: dict[str, str] = {}


def _module_state(modules: list[Module]) -> str:
    """Classify the host's myhttpd instances into one restorable state.

    ``absent`` when no instance exists, ``enabled`` or ``disabled`` when
    every instance agrees, and ``mixed`` when instances at different
    priorities disagree -- a mixture the name-keyed ``-e``/``-d`` cannot
    reproduce, so the demo and restore both skip it rather than flatten it.
    """
    instances = [entry for entry in modules if entry["name"] == MODULE_NAME]
    if not instances:
        return "absent"
    if all(entry["enabled"] for entry in instances):
        return "enabled"
    if not any(entry["enabled"] for entry in instances):
        return "disabled"
    return "mixed"


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family == "RedHat"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the myhttpd policy module -- twice, to show idempotence.

    Branches only on the frozen mixed-instance snapshot, so the request
    sequence is identical in the prepare and apply phases (a branch on a
    mutable fact would raise DeterminismError); a host whose pre-existing
    instances disagree is skipped so the demo cannot flatten a state the
    restore pass could not reproduce. The first request installs the
    package; the second carries the same arguments and is a guaranteed no-op
    in the apply phase, because the first install is already visible through
    the fresh per-step fact cache.

    ``semodule -i`` rewrites the policy store, so all requests are flagged
    ``sudo=True`` and the driver elevates their command over SSH.
    """
    if ORIGINAL_STATES.get(host.name) == "mixed":
        return
    yield op(
        selinux.module,
        name="Install myhttpd policy module",
        module_name=MODULE_NAME,
        state="present",
        source=MODULE_SOURCE,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.module,
        name="Re-install myhttpd (no-op)",
        module_name=MODULE_NAME,
        state="present",
        source=MODULE_SOURCE,
        sudo=True,
        when=is_redhat,
    )


def state_deploy(host: Host) -> Generator[OperationRequest]:
    """Disable and re-enable the installed module, with repeats.

    Run as a second deploy after ``deploy`` installed the package.
    Branches only on the frozen mixed-instance snapshot: a host whose
    pre-existing instances disagree is skipped, because the name-keyed
    ``-d``/``-e`` would flatten it. On the rest, the disable pair proves
    ``-d`` and its apply-phase no-op, and the enable pair proves ``-e`` and
    its no-op.
    """
    if ORIGINAL_STATES.get(host.name) == "mixed":
        return
    yield op(
        selinux.module,
        name="Disable myhttpd policy module",
        module_name=MODULE_NAME,
        state="disabled",
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.module,
        name="Re-disable myhttpd (no-op)",
        module_name=MODULE_NAME,
        state="disabled",
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.module,
        name="Enable myhttpd policy module",
        module_name=MODULE_NAME,
        state="enabled",
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.module,
        name="Re-enable myhttpd (no-op)",
        module_name=MODULE_NAME,
        state="enabled",
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand the module store back the state the capture found.

    Branches only on the snapshot, so the restore pass stays deterministic
    across its phases. A host whose store did not carry a ``myhttpd``
    instance has it removed (state ``absent``); a host that had it installed
    gets its captured ``enabled`` or ``disabled`` state re-asserted -- the
    enable case matters when a run is interrupted after the disable step. A
    ``mixed`` host is skipped by the demo and the restore alike, because the
    name-keyed ``-e``/``-d`` cannot rebuild its per-priority mixture, and a
    host never captured yields nothing, which is what the offline harness
    drains.
    """
    original = ORIGINAL_STATES.get(host.name)
    if original is None or original == "mixed":
        return
    if original == "absent":
        yield op(
            selinux.module,
            name=f"Remove the {MODULE_NAME} module",
            module_name=MODULE_NAME,
            state="absent",
            sudo=True,
            when=is_redhat,
        )
        return
    yield op(
        selinux.module,
        name=f"Restore {MODULE_NAME} to {original}",
        module_name=MODULE_NAME,
        state=original,
        sudo=True,
        when=is_redhat,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    demo_hosts: list[Host] = []
    restore_needed = False
    raised = False
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Snapshot the module store on every RedHat host *before* anything
        # is built or installed -- a read-only ``Modules`` gather over the
        # inventory's own connections, which are closed below.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")
        ORIGINAL_STATES.clear()
        captured = await gather_fact(hosts, Modules)
        ORIGINAL_STATES.update(
            {
                name: _module_state(modules)
                for name, modules in captured.items()
            }
        )
        print("\n== Module pre-state (captured for the restore pass) ==")
        print(json.dumps(ORIGINAL_STATES, indent=2))
        mixed = [
            name for name, state in ORIGINAL_STATES.items() if state == "mixed"
        ]
        if mixed:
            print(
                "\n== Skipped (mixed enabled/disabled module instances): "
                + ", ".join(mixed)
                + " =="
            )
        restore_needed = any(
            state != "mixed" for state in ORIGINAL_STATES.values()
        )
        demo_hosts = [
            host for host in hosts if ORIGINAL_STATES.get(host.name) != "mixed"
        ]

        # Give the demo a real package: actions cannot run inside a
        # deploy, so the build rides a gather_action before it -- each
        # call reconnects the hosts and closes them again. Check mode
        # stops before any mutation, so the build is skipped there.
        if not args.check:
            print("\n== Build pass (compile myhttpd.pp on the hosts) ==")
            builds = await gather_action(demo_hosts, Shell, command=BUILD_COMMAND, sudo=True)
            for name, result in builds.items():
                print(f"{name}: exit={result['exit_status']}")
            broken = {
                name: result
                for name, result in builds.items()
                if result["exit_status"] != 0
            }
            if broken:
                # Without the package the demo could only fail confusingly in
                # ``semodule -i``, so surface the compiler output and stop;
                # the restore pass in the ``finally`` still runs.
                for name, result in broken.items():
                    print(
                        f"{name} build output:\n{result['stdout']}{result['stderr']}",
                        file=sys.stderr,
                    )
                raise SystemExit(1)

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

        # Second deploy against the now-installed module: walk the
        # disabled and enabled states with a no-op repeat each.
        state_plans, _, _hosts = await run(inventory, state_deploy, dry=True)
        print("\n== State plan (prepare phase, --dry) ==")
        print(format_plan(state_plans))
        state_plans, state_report, _hosts = await run(inventory, state_deploy)
        print("\n== State run log (apply phase) ==")
        assert state_report is not None
        print(format_log(state_report))
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        raised = True
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        raised = True
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        raised = True
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except BaseException:
        # A failed build's SystemExit, a cancellation or an unexpected error is
        # already propagating; flag it so the finally block cannot replace it
        # with a bare SystemExit.
        raised = True
        raise
    finally:
        # Close the capture connections the demo's ``run`` never owned (the
        # build's gather_action already closed and re-opened them).
        await asyncio.gather(*(host.aclose() for host in hosts))
        restore_failed = False
        # The undo pass runs even when the build or demo failed midway -- a
        # partially installed store is still handed back.
        if restore_needed and not args.check:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed restore leaves the policy store altered, so it must
                # exit non-zero even when the demo itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                restore_failed = True
        # The build sources are the script's own litter: delete them whatever
        # the store looked like before, even if the restore pass failed.
        # ``|| true`` keeps the cleanup from failing the run when a build never
        # got as far as writing them; a connection or privilege error still
        # exits non-zero below without masking an earlier failure.
        if demo_hosts and not args.check:
            try:
                await gather_action(
                    demo_hosts,
                    Shell,
                    command=f"rm -rf {MODULE_DIR} {MODULE_SOURCE} || true",
                    sudo=True,
                )
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                print(f"\nERROR: cleanup pass failed: {exc}", file=sys.stderr)
                restore_failed = True
        # A clean run with a failed restore or cleanup must exit non-zero; when
        # an exception is already propagating, let it keep its own traceback.
        if restore_failed and not raised:
            raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())