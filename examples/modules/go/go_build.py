# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Compile a Go package into a binary, idempotent against its build info.

This is a *usage* example, not part of the library. It shows how an application
drives reemote's two-phase execution model end to end over a **real SSH
transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) -- an inventory is just a list of dictionaries, each
   holding a host's name plus its SSH ``connection`` information (address,
   username and client key), which is exactly what JSON expresses -- and
   validate it up front with ``validate_inventory``, so a malformed file fails
   with an ``InventoryError`` naming the offending entry before any host is
   materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest`` objects,
   none of them guarded by a ``when`` predicate, so every host in the inventory
   runs the same ten requests.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example uses
the *default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens
an asyncssh connection from its ``connection`` data, gathers facts and runs
commands for real, and ``run`` closes those connections when it finishes. The
inventory is read from the file named by ``--inventory``; edit it there to
target your machines.

``go.build`` compiles a package into ``output_path`` with ``go build``,
idempotent against the ``GoBinaryBuildInfo`` fact: a missing binary, an
embedded compiler version that no longer matches the current toolchain, or
``force=True`` each rebuild; an up-to-date binary is a no-op. To keep the demo
self-contained and *self-restoring*, the deploy stages a small ``hello`` module
under ``/tmp`` (``files.directory`` plus three ``files.put`` transfers, including
a ``cmd/hello`` subpackage), builds the root package, re-asserts the same build
request -- the intended apply-phase no-op, since the fresh per-step fact cache
reads the binary's embedded ``go`` version back against the toolchain that just
built it (on the RedHat hosts the ``GoBinaryBuildInfo`` header caveat leaves
``go_version`` empty, so the fact treats the binary as built by an unknown
toolchain and the repeat rebuilds) -- forces a rebuild with ``tags`` and
``ldflags``, builds the subpackage through the non-default ``pkg="./cmd/hello"``,
and finally removes the whole tree with ``files.directory(present=False)``,
binary included. A separate ``cleanup`` deploy in a ``finally`` removes the tree
again if the main run fails partway, so the host is left as it found it either
way.

The option coverage is deliberate: the two identical requests show the
missing/stale and no-op paths; the forced request exercises ``force=True``,
``tags`` (joined into one comma-separated ``-tags`` argument) and ``ldflags``
(one ``-ldflags`` argument, overriding ``main.version``); the subpackage build
exercises a non-default ``pkg``. Two deviations from the design sketch shape
the requests. The operation takes **no ``env`` parameter**: build-time
``GOOS``/``GOARCH``/``CGO_ENABLED`` come through reemote's ``op(env=...)``
meta-parameter, and the build descriptor wraps its whole step (``mkdir -p`` of
the output's parent, ``cd`` into the module, ``go build``) in one ``sh -c``
compound so that prefix reaches ``go build`` and not just the leading
``mkdir`` -- the log line reads ``env CGO_ENABLED=0 sh -c '...'``. And a caller
switching **target platforms** passes ``force=True`` rather than expecting a
settings comparison: ``go version -m`` records the target platform only when the
build injected it, so the operation cannot see the previous request's
``GOOS``.

No request flags ``sudo``: the module and the binaries live under ``/tmp``,
writable by the connecting user, who is also the one whose go caches the build
reads. No request carries a ``when`` guard: the deploy runs on every host the
supplied inventory holds -- both Alpine hosts, both RedHat hosts and all three
Ubuntu hosts -- because ``go build`` compiles a plain module the same way on
every distribution. Plan and log therefore show a line per host instead of a
``[skipped: when guard ...]`` one. The ``go build`` shell is not self-guarding,
so this example assumes go is already provisioned on every host: run the
standalone ``provision_go.py --inventory inventory.json --present True`` first.
It does not provision go itself -- it only imports the shared
``inventory_parser`` utility from the helper -- and it leaves the supporting
software installed.

Run it with::

    uv run python examples/modules/go/go_build.py --inventory inventory.json
"""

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
    files,
    format_log,
    format_plan,
    go,
    op,
    run,
    validate_inventory,
)

# The go provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_go`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_go import inventory_parser

# The throwaway module to build, under /tmp so no request needs root. The source
# streams are module-level ``io.BytesIO`` constants: a transfer's IO source must
# be seekable and identity-stable across the prepare and apply phases
# (``OperationRequest`` compares streams by identity, not content).
MODULE_DIR = "/tmp/reemote-go-build-demo"
GO_MOD_SRC = io.BytesIO(b"module example.com/hello\n\ngo 1.21\n")
MAIN_GO_SRC = io.BytesIO(
    b"package main\n"
    b"\n"
    b'import "fmt"\n'
    b"\n"
    b'var version = "dev"\n'
    b"\n"
    b"func main() {\n"
    b'\tfmt.Println("hello from reemote", version)\n'
    b"}\n"
)
SUB_GO_SRC = io.BytesIO(
    b"package main\n"
    b"\n"
    b'import "fmt"\n'
    b"\n"
    b"func main() {\n"
    b'\tfmt.Println("hello from the subpackage")\n'
    b"}\n"
)
# The builds write into a ``bin`` subdirectory; ``go.build`` mkdirs the output's
# parent itself, and the whole tree goes away in the final cleanup request.
BINARY_PATH = f"{MODULE_DIR}/bin/hello"
SUB_BINARY_PATH = f"{MODULE_DIR}/bin/hello-sub"

# Build-time environment through the ``op(env=...)`` meta-parameter (there is
# no per-operation ``env`` keyword): a static tuple of ``(key, value)`` pairs,
# hashable and identical in both phases, rendered by the driver as an
# ``env CGO_ENABLED=0`` prefix around the whole ``sh -c``-wrapped build.
BUILD_ENV = (("CGO_ENABLED", "0"),)
# The non-default build options: a build tag tuple (hashable) and one ldflags
# string that stamps the ``main.version`` variable above. Both are module-level
# constants so the request kwargs stay hashable and identical in both phases.
BUILD_TAGS = ("demo",)
BUILD_LDFLAGS = "-X main.version=1.2.3"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Stage the module, exercise the build options, then remove the tree.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError). The first
    five requests stage the demo module and its subpackage with the files
    operations; the sixth builds the root package, and the seventh carries the
    same arguments and is an apply-phase no-op once the binary's embedded
    compiler matches the toolchain (the fresh per-step fact cache reads
    ``go version -m`` back; on the RedHat hosts the documented
    ``GoBinaryBuildInfo`` header caveat leaves ``go_version`` empty, so the
    repeat rebuilds instead). The eighth forces a rebuild with build tags and
    ldflags, the ninth builds the ``cmd/hello`` subpackage through the non-default
    ``pkg`` argument, and the last request removes ``MODULE_DIR`` recursively --
    binaries and sources alike -- leaving the host as found so the shared-host
    example sweep is not polluted.

    No request is elevated: everything lives under the connecting user's
    ``/tmp``, and ``sudo`` would only build the binary as root.
    """
    yield op(
        files.directory,
        name="Stage the demo module",
        path=MODULE_DIR,
    )
    yield op(
        files.directory,
        name="Stage the subpackage directory",
        path=f"{MODULE_DIR}/cmd/hello",
    )
    yield op(
        files.put,
        name="Upload go.mod",
        src=GO_MOD_SRC,
        dest=f"{MODULE_DIR}/go.mod",
    )
    yield op(
        files.put,
        name="Upload main.go",
        src=MAIN_GO_SRC,
        dest=f"{MODULE_DIR}/main.go",
    )
    yield op(
        files.put,
        name="Upload cmd/hello/main.go",
        src=SUB_GO_SRC,
        dest=f"{MODULE_DIR}/cmd/hello/main.go",
    )
    yield op(
        go.build,
        name="Build the hello binary",
        src_dir=MODULE_DIR,
        output_path=BINARY_PATH,
        env=BUILD_ENV,
    )
    yield op(
        go.build,
        name="Re-run the build (idempotence check)",
        src_dir=MODULE_DIR,
        output_path=BINARY_PATH,
        env=BUILD_ENV,
    )
    yield op(
        go.build,
        name="Force a rebuild with tags and ldflags",
        src_dir=MODULE_DIR,
        output_path=BINARY_PATH,
        ldflags=BUILD_LDFLAGS,
        tags=BUILD_TAGS,
        force=True,
        env=BUILD_ENV,
    )
    yield op(
        go.build,
        name="Build the cmd/hello subpackage",
        src_dir=MODULE_DIR,
        output_path=SUB_BINARY_PATH,
        pkg="./cmd/hello",
        tags=BUILD_TAGS,
        env=BUILD_ENV,
    )
    yield op(
        files.directory,
        name="Remove the demo tree",
        path=MODULE_DIR,
        present=False,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the staged module tree again -- the self-restoring cleanup.

    ``files.directory(present=False)`` is idempotent on an absent path, so a
    host is left clean even when staging never happened or a partial run failed
    mid-way.
    """
    yield op(
        files.directory,
        name="Remove the demo tree",
        path=MODULE_DIR,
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

        # --dry: prepare phase only. The build's fact reads (GoVersion and the
        # binary's GoBinaryBuildInfo) are gathered over SSH -- both are
        # read-only -- so the plan reflects each host's real pre-deployment
        # state; nothing that mutates a host is sent. No request carries a
        # ``when`` guard, so every inventory host is planned.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            # The staging requests land first, the builds compile into /tmp, and
            # the re-run reports the apply-phase no-op against the fresh binary
            # (on the RedHat hosts the GoBinaryBuildInfo header caveat rebuilds).
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove anything the deploy left behind -- a partial failure must
            # not pollute the shared hosts. A cleanup failure must not replace
            # the deploy's own error: print it and exit non-zero only when the
            # deploy itself succeeded.
            print("\n== Cleaning up the demo tree ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, and it fails
        # before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command (a missing go
        # binary surfaces as CommandNotFoundError, a CommandError subclass).
        # Print that message -- no traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
