# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install and remove an isolated uv CLI tool with ``uv tool``.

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

``uv.tools`` is reemote's port of pyinfra's ``uv.tool_install``/``tool_uninstall``
family: it installs, upgrades or removes isolated CLI tools, one ``uv tool
install``/``uv tool uninstall`` command per tool. The operation is idempotent on
the ``uv.Tools`` fact (``uv tool list``), and -- unlike pyinfra, whose parser
discards a versionless tool header so a local-path or git install is seen as
absent and reinstalled forever -- reemote keeps such a tool with ``version=None``
and treats a bare name matching an installed-but-versionless tool as *present*,
so the operation converges. Presence is dict membership for a bare name, not a
truthy version; a ``<pkg>==<version>`` pin is present only when an installed
version satisfies it -- verbatim for a literal pin or by ``fnmatch`` for a
wildcard one such as ``ruff==0.*`` (issue #82, the ``uv.packages`` gate
mirrored) -- and a pin is never satisfied by a versionless ``None`` header.
The script yields the *same* install request twice and the *same* removal request
twice to show idempotence across the two phases: prepare sees ruff absent before
the run and plans both install requests as changes, while apply runs the first
and reports the second as a no-op against the fresh per-step fact cache; the
removal lands at apply and its repeat is a no-op. Between the pairs it names
unpinned ``ruff`` with ``latest=True`` -- prepare sees ruff absent and plans an
install, while apply's fresh fact cache sees the installed tool and builds
``UvToolUpgradeCommand``. Installing and then removing the same tool restores a
host where the example installed it; the removal is unconditional, so on a host
that already had that tool it removes it too.

The pinned ``ruff==0.8.4`` rides through to the shell exactly as spelled for the
install (``uv tool install --no-progress --python 3.13 --with packaging==25.0
ruff==0.8.4``), while removal feeds the *bare name* to ``uv tool uninstall
--no-progress ruff`` (uv's uninstall takes a name, not a pinned requirement); a
wildcard pin such as ``ruff==0.*`` rides through shell-quoted the same way with
no translation, PEP 440's prefix being uv's own spelling. ``latest=True``
upgrades an installed unpinned tool with ``uv tool install --upgrade
--no-progress --python 3.13 --with packaging==25.0 ruff`` -- a pinned tool,
wildcard or not, stays out of that set. Installing links the tool's executables
into uv's tool bin directory, a per-user change on every family -- no request
carries ``sudo`` (``doas=True`` would only be needed to write a root-owned tool
directory).

No request carries a ``when`` guard: the deploy runs on every host the supplied
inventory holds -- the Alpine host, both RedHat hosts and the Ubuntu one
-- because ``uv tool install``/``uninstall`` address the connecting user's own uv
tool directory with the same commands on all three families. The only
conditional is the pre-run managed-Python cleanup, bound as a frozen host set
like ``uv_venv.py``, so prepare and apply still build identical sequences. Plan
and log therefore show five lines per host where a managed Python 3.13 already
existed (it is preserved) and six where the cleanup request is built, instead of
a ``[skipped: when guard ...]`` one.

A tool's isolated environment is declared, not guessed: ``python="3.13"`` picks
the interpreter uv builds the tool environment from and
``with_packages=("packaging==25.0",)`` adds a runtime requirement through a
repeatable ``--with``, so a plugin-loading CLI gets its plugins. Both ride onto
the install and onto the ``latest=True`` upgrade (which re-creates the
environment), and neither exists on ``uv tool uninstall``. Idempotence
deliberately stays keyed on name and version -- the gathered fact is the plain
``uv tool list``, which reports neither flag -- so changing only the environment
of a tool already installed at the requested version does not reinstall it;
converge on that drift with ``latest=True`` or by removing the tool first.
Because ``--python 3.13`` makes uv download its own managed 3.13 build on a host
whose system interpreter lacks it, ``main`` gathers ``Pythons`` before the run
and adds a final ``uv.pythons`` removal only on hosts that carried no uv-managed
3.13 beforehand: the interpreter this example caused to exist is removed, while
a pre-existing managed 3.13 is preserved.

This example assumes uv is already provisioned on every host: run the standalone
``provision_uv.py --inventory inventory.json --present True`` first. A host
without uv would exit 127 on the fact read and raise ``CommandNotFoundError``
before a single change
was planned. This example does not provision uv itself.

Run it with::

    uv run python examples/modules/uv/uv_tools_op.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    PythonInfo,
    Pythons,
    format_log,
    format_plan,
    gather_fact,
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

# The tool to install and remove again, pinned so the idempotence is a version
# match rather than a bare name. A module-level tuple, so the request kwargs
# stay hashable and identical across the two phases. Removal feeds uv the bare
# name (``ruff``), which the operation derives from the pin.
TOOLS = ("ruff==0.8.4",)

# The same tool unpinned, for the ``latest=True`` upgrade and removal requests:
# an upgrade may move ruff past the pinned version, and removal feeds uv bare
# names anyway.
UNPINNED_TOOLS = ("ruff",)

# The interpreter the isolated tool environment is built from, passed as
# ``uv tool install --python``; it may make uv download its own managed 3.13.
TOOL_PYTHON = "3.13"

# Extra runtime requirements for the tool environment, one repeatable
# ``--with`` each on the install and upgrade commands.
TOOL_WITH_PACKAGES = ("packaging==25.0",)


def _has_managed_python(pythons: list[PythonInfo]) -> bool:
    """Whether *pythons* already carries a uv-managed ``TOOL_PYTHON`` build."""
    parts = TOOL_PYTHON.split(".")
    return any(
        entry["managed"] and entry["version"].split(".")[: len(parts)] == parts
        for entry in pythons
    )


def make_deploy(
    cleanup_hosts: frozenset[str],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Bind the pre-run cleanup eligibility to a deploy of the tool cycle.

    ``main`` gathers ``Pythons`` before the run and puts a host in
    *cleanup_hosts* only when it carried no uv-managed ``3.13.*`` interpreter at
    that point. The returned deploy branches on that frozen snapshot -- never on
    a live fact -- so the prepare and apply phases build the same request
    sequence.
    """

    def deploy(host: Host) -> Generator[OperationRequest]:
        """Install, upgrade and remove ruff, then drop a managed 3.13.

        Branch-free apart from the frozen *cleanup_hosts* membership, so the
        request sequence is identical in the prepare and apply phases. The first
        request installs the pinned ``ruff==0.8.4`` with ``python`` and
        ``with_packages``; the second carries the same arguments and is a no-op
        in the apply phase once the first landed it. The third names unpinned
        ``ruff`` with ``latest=True``: prepare plans an install while ruff is
        absent, and apply's fresh fact cache sees the installed tool and builds
        ``UvToolUpgradeCommand``. The fourth and fifth remove the unpinned tool
        (``present=False``) and repeat the removal as a no-op. Only a host in
        *cleanup_hosts* gets the sixth request, which removes the uv-managed
        Python 3.13 the install may have downloaded.

        Installing links executables into the user's uv tool bin directory on
        every family, so no request needs elevation.
        """
        yield op(
            uv.tools,
            name="Install ruff with a Python and an extra package",
            tools=TOOLS,
            python=TOOL_PYTHON,
            with_packages=TOOL_WITH_PACKAGES,
        )
        yield op(
            uv.tools,
            name="Re-run install (no-op)",
            tools=TOOLS,
            python=TOOL_PYTHON,
            with_packages=TOOL_WITH_PACKAGES,
        )
        yield op(
            uv.tools,
            name="Upgrade unpinned ruff to latest",
            tools=UNPINNED_TOOLS,
            latest=True,
            python=TOOL_PYTHON,
            with_packages=TOOL_WITH_PACKAGES,
        )
        yield op(
            uv.tools,
            name="Remove ruff again",
            tools=UNPINNED_TOOLS,
            present=False,
        )
        yield op(
            uv.tools,
            name="Re-run removal (no-op)",
            tools=UNPINNED_TOOLS,
            present=False,
        )
        if host.name in cleanup_hosts:
            yield op(
                uv.pythons,
                name="Remove the managed Python 3.13",
                versions=(TOOL_PYTHON,),
                present=False,
            )

    return deploy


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

        # Gather Pythons control-side first: the cleanup request is built only
        # for hosts that carried no managed 3.13 before the example began, and
        # the frozen host set keeps prepare and apply sequences identical.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        try:
            pythons = await gather_fact(hosts, Pythons)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        cleanup_hosts = frozenset(
            host.name
            for host in hosts
            if not _has_managed_python(pythons[host.name])
        )
        deploy = make_deploy(cleanup_hosts)

        # --dry: prepare phase only. Facts are gathered over SSH (the
        # ``uv tool list`` read is read-only) so the plan reflects each host's
        # real pre-deployment state; no mutating command is sent.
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
