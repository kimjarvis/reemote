# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: stage a script with files.put, then run it with server.script.

This is a *usage* example, not part of the library. It demonstrates
``server.script`` -- the namespace alias of the ``Script`` ACTION -- which
runs a script file that is ALREADY on the host. The action never transfers
anything: the transfer is a deploy's job (``files.put``), the execution is
an action's job, and the two meet outside the deploy model:

1. A deploy stages the script: ``files.put`` copies a module-level
   ``io.StringIO`` payload to ``/tmp/reemote-script-demo.sh`` on every
   inventory host. The put source is one stable stream identity across
   both phases, as ``OperationRequest`` compares a stream by identity.
   scp writes the file as the login user WITHOUT an executable bit.
2. ``gather_action(hosts, server.script, path=..., args=...)`` runs
   the staged file. Because it is not executable, the action's wrapper
   falls back to ``sh <path> <args>`` -- no chmod needed. Each argument is
   shell-quoted individually.
3. A ``Shell`` action adds the executable bit (``chmod +x``), and the same
   ``server.script`` call now executes the file DIRECTLY: the kernel
   honours its ``#!/bin/sh`` shebang. The caller does not choose the mode
   -- the wrapper tests ``-x`` per run.
4. An explicit ``interpreter="sh"`` with an ``env`` mapping overrides both
   branches: the wrapper runs ``<interpreter> <path> <args>`` regardless of
   the executable bit, and the env prefix rides on the interpreter
   invocation -- the staged script reads ``SCRIPT_GREETING`` from its
   environment and echoes it back (runs 1 and 2 echo an empty one).
5. A call against a path that does NOT exist returns an error RESULT --
   ``exit_status`` 127 with a ``server.script: no such file`` message on
   stderr -- not an exception. A missing file is the script's own outcome,
   and the caller decides what it means, exactly as for ``Shell``.

Nothing here is family-specific: ``files.put`` rides the connection's scp
channel, and ``server.script`` and ``chmod`` are plain POSIX, so the deploy
carries no ``when`` and the fan-out runs against the WHOLE host list --
Alpine, Ubuntu and RedHat alike. This is the de-guard-by-deletion case from
the per-family self-provisioning convention: no prerequisite package needs
installing and no request escalates, so there is no family to branch on.

Library-level failures still raise and are caught in ``main``:
``CommandError`` from the deploy's apply phase, ``HostConnectionError`` for
an unreachable host, ``PrivilegeError`` for a rejected elevation. Each
``gather_action`` call re-connects and closes the hosts when it finishes,
so no manual ``aclose`` is needed here.

The example undoes its own change: a cleanup deploy in a ``finally`` removes
the staged script again (``files.file`` with ``present=False``), so a run
leaves no host residue whether the demonstration succeeded or failed. A
cleanup failure is printed on its own and never replaces the original
failure, while a cleanup failure after a successful run still exits
non-zero. There is no ``--check`` here: the stage deploy and the action
runs are one demonstration, not a dry plan followed by an apply.

Run it with::

    uv run python examples/core/actions/action_script.py --inventory inventory.json
"""

import argparse
import asyncio
import io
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
    files,
    format_log,
    gather_action,
    op,
    run,
    server,
    validate_inventory,
)


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser for this example's inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser

# The script payload, created once on the control machine: a stream, never a
# local path. The same object is passed to put in every phase, so the prepare
# and apply request sequences compare equal.
SCRIPT_BODY = io.StringIO(
    "#!/bin/sh\n"
    "# Staged by reemote -- the server.script action example.\n"
    'echo "hello $1"\n'
    'echo "greeting=$SCRIPT_GREETING"\n'
)

# The environment for the explicit-interpreter run: the staged script reads
# SCRIPT_GREETING from its environment. Actions bypass ``op()`` and the plan
# layer's hashing, so a plain ``dict`` is legal here.
SCRIPT_ENV = {"SCRIPT_GREETING": "hi there"}

# Staging destination under /tmp: the unprivileged scp transfer can write it
# as the login user, and the action can run it from there.
STAGED_SCRIPT = "/tmp/reemote-script-demo.sh"


def stage_script(host: Host) -> Generator[OperationRequest]:
    """The deploy: transfer only. Running the script is the action's job."""
    yield op(
        files.put,
        name="Stage the demo script",
        src=SCRIPT_BODY,
        dest=STAGED_SCRIPT,
    )


def cleanup_script(host: Host) -> Generator[OperationRequest]:
    """The cleanup deploy: remove the script this example staged with files.put.

    ``files.file`` with ``present=False`` is idempotent on an absent path, so
    the cleanup converges even if the stage deploy never ran.
    """
    yield op(
        files.file,
        name="Remove the staged demo script",
        path=STAGED_SCRIPT,
        present=False,
    )


def report(label: str, results: dict) -> None:
    """Print each host's Result for one action call, in inventory order."""
    print(f"== {label} ==")
    for name, result in results.items():
        print(f"{name}: exit={result['exit_status']} ok={result['exit_status'] == 0}")
        if result["stdout"]:
            print(f"  stdout: {result['stdout'].strip()}")
        if result["stderr"]:
            print(f"  stderr: {result['stderr'].strip()}")


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file itself is missing or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    ok = False
    try:
        # The deploy: files.put stages the script on every host, no `when`.
        # Its apply-phase join is the barrier -- every host has the file
        # before any action runs.
        _plans, apply_report, hosts = await run(inventory, stage_script)
        print("== Deploy: stage the script (files.put) ==")
        assert apply_report is not None
        print(format_log(apply_report))

        # Run 1: the staged file has NO executable bit, so the wrapper's
        # -x test falls back to `sh <path> <args>`. No chmod needed.
        via_sh = await gather_action(
            hosts, server.script, path=STAGED_SCRIPT, args=("world",)
        )

        # Make it executable, then run the SAME call again: now the file
        # executes directly and the kernel honours its #!/bin/sh shebang.
        await gather_action(hosts, Shell, command=f"chmod +x {STAGED_SCRIPT}")
        direct = await gather_action(
            hosts, server.script, path=STAGED_SCRIPT, args=("world",)
        )

        # Run 3: an explicit interpreter with an env mapping. interpreter=
        # overrides the -x test -- the wrapper runs `sh <path> <args>`
        # whether or not the file is executable -- and the env prefix rides
        # on the interpreter invocation, so the script reads SCRIPT_GREETING
        # from its environment (runs 1 and 2 echo an empty greeting).
        via_interpreter = await gather_action(
            hosts,
            server.script,
            path=STAGED_SCRIPT,
            args=("world",),
            interpreter="sh",
            env=SCRIPT_ENV,
        )

        # Run 4: a missing file is an error RESULT, not an exception: exit
        # 127 with a "server.script: no such file" message on stderr.
        missing = await gather_action(
            hosts,
            server.script,
            path="/tmp/reemote-script-does-not-exist.sh",
        )
        ok = True
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # A library-level failure is a typed error naming the host. Print
        # it -- no traceback -- and exit non-zero. The script's own non-zero
        # exit (including the missing-file 127) is NOT this path.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Self-undo: remove the staged script whatever happened above -- the
        # shared hosts must come back exactly as the sweep found them. A
        # cleanup failure must not replace the run's own error: print it and
        # exit non-zero only when the run itself succeeded.
        print("\n== Cleanup: remove the staged demo script ==")
        try:
            await run(inventory, cleanup_script)
        except Exception as exc:
            print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
            if ok:
                raise SystemExit(1) from exc

    print()
    report("server.script, not executable (runs via sh)", via_sh)
    print()
    report("server.script, executable (runs directly via shebang)", direct)
    print()
    report("server.script, explicit interpreter=sh with env", via_interpreter)
    print()
    report("server.script, missing file (exit 127, reported as data)", missing)


if __name__ == "__main__":
    asyncio.run(main())
