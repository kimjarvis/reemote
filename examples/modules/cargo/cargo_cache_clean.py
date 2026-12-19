# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Empty the cargo registry/git caches or a staged project's target dir.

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
   runs the same eleven requests.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example uses
the *default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens
an asyncssh connection from its ``connection`` data, gathers facts and runs
commands for real, and ``run`` closes those connections when it finishes. The
inventory is read from the file named by ``--inventory``; edit it there to
target your machines.

``cargo.cache_clean`` empties the caches cargo keeps under the user's
``$CARGO_HOME`` -- ``registry`` (downloaded crate sources and archives) and
``git`` (cached git checkouts and databases) -- or runs ``cargo clean`` on a
project directory given via ``path``. The operation is deliberately
**stateless**: unlike the design sketch -- which wanted to gate the clean on a
``CargoCacheSize`` fact that reemote does not have -- it always fires when a
direction is selected, exactly like ``dnf.clean`` and ``go.cache_clean``, so any
size or schedule gate belongs in the deploy, not the operation. The plan shows
every selected request as changed; the run log shows the shells actually sent.

The script covers both descriptors and the whole option set. It first stages a
tiny Cargo project under ``/tmp/reemote-cargo-example-project`` (``Cargo.toml``,
``src/main.rs``, a stale ``target/release/stale-artifact`` and an executable
fake ``bin/cargo`` shim) and a fake cargo home under
``/tmp/reemote-cargo-example-home`` with marker files in ``registry/`` and
``git/``. The ``path`` request then runs ``cargo clean --manifest-path
/tmp/reemote-cargo-example-project/Cargo.toml`` with the staged shim first on
its ``PATH``, removing the staged target tree -- the project-clean descriptor
that does invoke the ``cargo`` binary, without requiring cargo to be
provisioned on the host. The next
four requests exercise the cache-removal descriptor: *both* real caches (the
defaults), registry only (``clean_git=False``), git only
(``clean_registry=False``), and the staged fake home through ``cargo_home=``
(verifying the quoted ``CARGO_HOME`` prefix without touching the user's real
cache). The last request selects *neither* cache and gives no ``path`` -- the one
honest no-op the operation has, which the plan and the log both report as
``[no change: no caches or project selected]``. Each removal sits behind an
``if [ -d ]`` test, so the compound exits 0 even when a cache was never
populated, and it never touches the config file or the ``bin/`` tree.

Clearing the real caches is the disruptive half: the next
``cargo install``/``cargo build`` on that host re-downloads whatever it needs,
which costs a shared demo host some time but breaks nothing, since cargo refills
the cache on demand. The cache contents are not restored -- they are regenerable
-- but the example's own staged project and fake cargo home are removed by a
``cleanup`` deploy in a ``finally`` (skipped under ``--check``), so the host is
left clean whether the main run succeeded or failed.

No request flags ``sudo``: both cache trees belong to the *connecting user*, and
elevating would empty root's instead. The staged project and fake home live under
the user's own ``/tmp``, and ``cargo clean`` on that project is equally
unprivileged.

No request carries a ``when`` guard: the deploy runs on every host the supplied
inventory holds -- the Alpine hosts, both RedHat hosts and the Ubuntu hosts --
because ``cargo.cache_clean`` acts on the *connecting user's* ``$CARGO_HOME``
the same way on every distribution. The cache-removal shell is an
``if [ -d ]``-guarded ``rm -rf`` chain, so it works on every host; the ``path``
request does invoke ``cargo clean``, so the deploy stages a tiny executable
``cargo`` shim and prepends it to that request's ``PATH``, keeping the example
hermetic and requiring no provisioned toolchain. It only imports the shared
``inventory_parser`` utility from the sibling ``provision_cargo.py``.

Run it with::

    uv run python examples/modules/cargo/cargo_cache_clean.py --inventory inventory.json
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
    cargo,
    files,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The cargo provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_cargo`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_cargo import inventory_parser

# The throwaway project and fake cargo home the deploy stages under /tmp, so the
# path-clean and cargo_home dimensions are exercised without touching a real
# project or mutating outside the connecting user's own home. Module-level
# strings are hashable and identical in both phases.
PROJECT_DIR = "/tmp/reemote-cargo-example-project"
FAKE_CARGO_HOME = "/tmp/reemote-cargo-example-home"
PROJECT_MANIFEST = (
    "[package]\n"
    'name = "reemote-cargo-example"\n'
    'version = "0.1.0"\n'
    'edition = "2021"\n'
)
PROJECT_MAIN = "fn main() {}\n"
STALE_ARTIFACT = "stale build artifact\n"
FAKE_REGISTRY_MARKER = "fake cached crate\n"
FAKE_GIT_MARKER = "fake cached git checkout\n"

# The fake ``cargo`` shim staged under the demo project, so the ``path``
# request exercises the real ``cargo clean --manifest-path ...`` shell without
# depending on a provisioned cargo binary. It implements the one subcommand
# the example calls: remove the project's ``target`` directory.
FAKE_CARGO_BIN = f"{PROJECT_DIR}/bin"
FAKE_CARGO_PATH = (
    f"{FAKE_CARGO_BIN}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
)
FAKE_CARGO_SCRIPT = (
    "#!/bin/sh\n"
    'if [ "$1" = "clean" ]; then shift; fi\n'
    'manifest=""\n'
    'while [ "$#" -gt 0 ]; do\n'
    '  if [ "$1" = "--manifest-path" ] && [ "$#" -gt 1 ]; then\n'
    '    manifest="$2"; shift 2\n'
    "  else\n"
    "    shift\n"
    "  fi\n"
    "done\n"
    '[ -n "$manifest" ] || exit 0\n'
    'dir=$(dirname "$manifest")\n'
    'if [ -d "$dir/target" ]; then rm -rf "$dir/target"; fi\n'
)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Stage the demo trees, then exercise both cache-clean descriptors.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError). The six
    ``files.install`` requests and one ``files.file`` chmod stage a tiny
    project, a fake cargo shim and a fake cargo home; the
    apply phase re-materializes each with a fresh fact cache, so the later
    ``cargo clean`` sees the project it just created. Every selected
    ``cargo.cache_clean`` request -- like the operation itself -- is stateless
    and reports changed on every run; the final request selects neither cache
    and no path and is the deploy-visible no-op naming itself in the reason.

    No request is elevated: the cache trees and staged ``/tmp`` paths belong to
    the connecting user, and a ``sudo`` clean would target root's trees instead.
    """
    yield op(
        files.install,
        name="Stage the demo Cargo.toml",
        content=PROJECT_MANIFEST,
        dest=f"{PROJECT_DIR}/Cargo.toml",
    )
    yield op(
        files.install,
        name="Stage the demo main.rs",
        content=PROJECT_MAIN,
        dest=f"{PROJECT_DIR}/src/main.rs",
    )
    yield op(
        files.install,
        name="Stage a stale build artifact",
        content=STALE_ARTIFACT,
        dest=f"{PROJECT_DIR}/target/release/stale-artifact",
    )
    yield op(
        files.install,
        name="Stage a fake cargo shim",
        content=FAKE_CARGO_SCRIPT,
        dest=f"{FAKE_CARGO_BIN}/cargo",
    )
    yield op(
        files.file,
        name="Make the fake cargo shim executable",
        path=f"{FAKE_CARGO_BIN}/cargo",
        mode=755,
    )
    yield op(
        files.install,
        name="Stage a fake registry cache",
        content=FAKE_REGISTRY_MARKER,
        dest=f"{FAKE_CARGO_HOME}/registry/cache/marker",
    )
    yield op(
        files.install,
        name="Stage a fake git cache",
        content=FAKE_GIT_MARKER,
        dest=f"{FAKE_CARGO_HOME}/git/checkouts/marker",
    )
    yield op(
        cargo.cache_clean,
        name="Clean the staged project's build artifacts",
        path=PROJECT_DIR,
        env=(("PATH", FAKE_CARGO_PATH),),
    )
    yield op(
        cargo.cache_clean,
        name="Clean the registry and git caches",
    )
    yield op(
        cargo.cache_clean,
        name="Clean the registry cache only",
        clean_git=False,
    )
    yield op(
        cargo.cache_clean,
        name="Clean the git cache only",
        clean_registry=False,
    )
    yield op(
        cargo.cache_clean,
        name="Clean the staged fake cargo home",
        cargo_home=FAKE_CARGO_HOME,
    )
    yield op(
        cargo.cache_clean,
        name="Select nothing (no-op)",
        clean_registry=False,
        clean_git=False,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the staged project and fake cargo home trees.

    ``files.directory(present=False)`` recursively removes each tree and is
    idempotent on an absent path, so a host is left clean even if staging never
    happened or a partial run failed mid-way.
    """
    yield op(
        files.directory,
        name="Remove the demo cargo project",
        path=PROJECT_DIR,
        present=False,
    )
    yield op(
        files.directory,
        name="Remove the fake cargo home",
        path=FAKE_CARGO_HOME,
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

        # --dry: prepare phase only. The staging probes and cache checks gather
        # facts over SSH; no staging install or cache clean is sent. No request
        # carries a ``when`` guard, so every inventory host is planned.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove the staged project and fake cargo home whatever happened
            # above -- the shared hosts must come back clean (see cleanup()). A
            # cleanup failure must not replace the deploy's own error: print it
            # and exit non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up the example trees ==")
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
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
