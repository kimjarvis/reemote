# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: run a bespoke command with environment variables set.

This is a *usage* example, not part of the library. It demonstrates the ``env``
keyword on ``action.Shell`` -- a mapping of environment variable names to
values rendered as a shell-quoted ``env K=V ...`` prefix on the command.

The escape hatch this serves: bespoke software whose configuration travels in
environment variables rather than command-line flags or config files. The
DataDog APM single-step instrumentation, for instance, reads
``DD_APM_INSTRUMENTATION_ENABLED``, ``DD_APM_INSTRUMENTATION_LIBRARIES`` and
``DD_INSTALLER_*`` from the environment of the script it runs. Without ``env``,
the only workaround was inlining ``VAR=val cmd`` into the command string --
unquoted and fragile -- or smuggling ``env`` through ``Script(interpreter=...)``.

Each key and value is shell-quoted individually, so spaces, quotes and
metacharacters are safe. An empty or ``None`` mapping leaves the command
unchanged. The prefix combines with privilege escalation: ``sudo env K=V ...``
sets the variables for the elevated command.

Actions bypass ``op()`` and the plan layer's hashing, so a plain ``dict`` is
legal here -- no ``UnhashableArgumentError`` concern.

The script runs ``printenv`` on every host of the inventory file named by
``--inventory`` (e.g. ``inventory.json``, validated with ``validate_inventory``)
-- Alpine, Ubuntu and RedHat alike -- with ``DD_SERVICE`` and ``DD_ENV`` set,
then reads the captured stdout from the ``Result``. The command is plain POSIX
and the ``env`` prefix is family-invariant, so there is no host-list filter and
no skipped family -- the de-guard-by-deletion case.

The example mutates nothing, so it has no cleanup pass and no ``--check``; it
needs no supporting software either.

Run it with::

    uv run python examples/core/actions/action_shell_env.py --inventory inventory.json
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    Shell,
    gather_action,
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

# The environment variables this demo sets. In a real migration these would be
# the DataDog APM instrumentation knobs; here we use two simple ones to prove
# the mechanism.
DD_ENV_VARS = {
    "DD_SERVICE": "my-app",
    "DD_ENV": "production",
}


def report(label: str, results: dict) -> None:
    """Print each host's Result for one action command, in inventory order."""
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
    # No family guard: printenv and the env prefix are POSIX and
    # family-invariant, so the fan-out runs on every host in the inventory.
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        # printenv with no arguments dumps the whole environment; grep for
        # the two variables we set to prove the env prefix worked.
        results = await gather_action(
            hosts,
            Shell,
            command="printenv | grep -E '^DD_(SERVICE|ENV)='",
            env=DD_ENV_VARS,
        )
    except (HostConnectionError, PrivilegeError) as exc:
        # A library-level failure (unreachable host, rejected elevation) is a
        # typed error naming the host. Print it -- no traceback -- and exit
        # non-zero. A bespoke command's own non-zero exit is NOT this path.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    report("printenv DD_SERVICE/DD_ENV (env prefix)", results)


if __name__ == "__main__":
    asyncio.run(main())
