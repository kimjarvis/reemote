# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Put uv's tool bin directory on the PATH with ``uv tool update-shell``.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``, so
   a malformed file fails with an ``InventoryError`` before any host is
   materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, none of them guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

Unlike the pytest suite -- which injects ``SimulatedHost`` via ``run``'s
``host_factory`` and never touches the network -- this example uses the *default*
factory (``Host.from_inventory``); each ``Host`` lazily opens an asyncssh
connection and ``run`` closes it when the deploy finishes.

``uv.tools_update_shell`` is reemote's port of pyinfra's ``uv.tools_update_shell``:
it runs ``uv tool update-shell`` to add uv's tool executable directory to the
login shell's PATH, so installed tools are runnable by name. The operation is
idempotent on four reads: it resolves the tool bin directory from the
consolidated ``uv.Info`` record's ``tool_bin_dir`` (pyinfra's ``UvToolDir``) and
the ``PATH`` from ``server.Env("PATH")`` -- reemote's generalization of pyinfra's
``Path`` fact, colon-split by the operation -- and, when the directory is
*missing* from that session PATH, consults two further reads before yielding:
``server.Env("SHELL")``, whose basename has to be a login shell uv knows how to
configure, and the private ``_ToolDirConfigured`` probe -- whether both
``$HOME/.profile`` and ``$HOME/.bashrc``, the two files uv itself writes, already
name the directory. The config read is what makes the operation converge where
pyinfra's PATH-only gate cannot: a freshly opened SSH exec session never reflects
an rc-file update, so re-running the command on an already-configured host earns
uv's exit 2, "not in PATH, but the Bash configuration files are already
up-to-date" (verified live on uv 0.12.21). The script yields the same request
twice to show idempotence across the two phases; on a converged host both
requests settle to a no-op with no tool call at all. Three no-change signals are
in play on the demo inventory, and the sweep shows each one winning on a
different host: the Enterprise Linux hosts already carry the directory on the
session ``PATH``, the Ubuntu host's rc files are current while its session PATH
is not (the case the config probe settles), and the Alpine host stops earlier, on
the ``$SHELL`` gate described below. A fourth case matters too: when uv is *not*
installed the ``Info`` chain short-circuits and an unknown ``tool_bin_dir`` is
treated as "nothing to add" -- not a perpetual re-yield.

Updating the shell configuration is a per-user change, so no request carries
``sudo`` on any family.

No request carries a ``when`` guard: the deploy runs on every host the supplied
inventory holds -- the Alpine host, both RedHat hosts and the Ubuntu one
-- and each lands on whichever convergence branch its own state describes. Plan
and log therefore show two lines per host instead of a ``[skipped: when guard
...]`` one, and every host's reason says which signal settled it.

The ``$SHELL`` read is why the unguarded run is safe on Alpine: uv only edits the
rc files of a shell ``crates/uv-shell`` recognises -- bash, zsh, fish, csh, ksh --
so on the Alpine demo host, whose ``$SHELL`` is ``/bin/sh``, the command exits 2
with "the current shell could not be determined" however often it is sent
(verified live with the apk uv 0.11.19 and the standalone 0.13.10 build). The
operation reports that as no change instead of raising ``CommandError`` on uv's
error, so the tool bin directory stays off a PATH uv cannot edit there and the
deployer reads the blocking shell from the reason.

On a host where the guards do not settle, ``uv tool update-shell`` can append
PATH entries to ``$HOME/.profile`` or ``$HOME/.bashrc``; the example has no
inverse for that edit and is not self-restoring on such a host. The standalone
provisioner's ``--present False`` teardown removes the appended pair.

This example assumes uv is already provisioned on every host: run the standalone
``provision_uv.py`` with ``--inventory inventory.json --present True`` first.
The ``Info`` read that
resolves the tool bin directory runs a chain anchored on ``uv``, so a host
without uv would exit 127 and raise ``CommandNotFoundError``. This example does
not provision uv itself.

Run it with::

    uv run python examples/modules/uv/uv_tools_update_shell.py --inventory inventory.json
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
    uv,
    validate_inventory,
)

# The uv provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_uv`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_uv import inventory_parser


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the uv tool bin directory is on the PATH -- twice.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases. The first request yields ``uv tool update-shell`` only if the
    ``Info`` tool bin directory is absent from the ``Env`` PATH, the ``Env
    SHELL`` is one uv configures *and* the shell config files do not name the
    directory yet; the second carries the same (empty) arguments and converges to
    a no-op in the apply phase against the fresh per-step fact cache. Updating
    the user's shell config needs no elevation.
    """
    yield op(
        uv.tools_update_shell,
        name="Add uv tools to PATH",
    )
    yield op(
        uv.tools_update_shell,
        name="Re-run update-shell (no-op)",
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

        # --dry: prepare phase only. Both facts (Info, Env PATH) are gathered
        # over SSH and are read-only, so the plan reflects each host's real
        # pre-deployment state; no command is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print it and exit
        # non-zero -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
