# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: the DataDog conf.d cleanup -- ensure tracked checks, remove the rest.

This is a *usage* example, not part of the library. It is the recipe the
directory-listing facts exist for: the DataDog Ansible role's cleanup
question, "delete every ``conf.d/*/conf.yaml`` that is NOT one of the
tracked checks" -- names the deploy author does not know, so no static
deploy can enumerate them. Written as ONE deploy under ``run()`` it is doubly
illegal: the enumeration is a mutable-fact read, and branching on it after the
install steps would yield a different request sequence per phase and trip
``DeterminismError``. Like ``two_deploy_split.py``, the fix moves
the read into the gap between two complete prepare/apply cycles -- on the
``run_waves`` barrier path a single ``fact`` barrier replaces the whole split
(see the closing paragraph below).

0. ``plant_legacy_check`` -- a branch-free install of one check config this
   deploy does *not* track, standing in for the residue the role's cleanup loop
   exists to find (a check disabled in a previous revision, or configured by
   hand). Without it a host that has never seen the role has nothing stale to
   remove and the second deploy would show an empty plan.
1. ``ensure_tracked_checks`` -- a branch-free deploy that installs the
   tracked checks' ``conf.yaml`` files with ``files.install`` (the
   spool-and-install write: unprivileged scp to a ``/tmp`` spool, then an
   elevated ``sh -c`` install, so the root-owned ``/etc`` destination is
   one request). Both phases yield the same one request per check.
2. A fact SNAPSHOT taken between the runs: ``gather_fact`` fans
   ``FindFiles`` (``fname="conf.yaml"``, ``maxdepth=2`` -- exactly the
   ``conf.d/<check>/conf.yaml`` layer) out across the supported hosts and
   returns a ``{host.name: list[str]}`` mapping of what is REALLY on each
   box, tracked and legacy alike. Run 1's apply-phase join is the
   barrier: every host finished installing before any snapshot is read.
   A host without the agent's ``conf.d`` at all reads ``[]`` (the find
   is ``|| true``-guarded), not a failed read.
3. ``build_cleanup_conf_d(found)`` -- a factory closing over that frozen
   dict, returning the second deploy. For each host it subtracts the
   tracked paths from the snapshot's list and yields one ``files.file``
   ``present=False`` removal per stale path. The subtraction consults
   the snapshot, never a live fact, so the generator is a pure function
   of static input: prepare and apply resolve it identically and the
   determinism guard holds. The second run's ``dry=True`` plan is an
   honest preview of exactly what the cleanup would remove.

The trade-off is the same frozen-snapshot one as ``two_deploy_split.py``:
a check config created by something external between the snapshot and
run 2 is not seen, the no-mid-run-replanning guarantee with the boundary
at a point the script controls. Re-running the whole script stays bounded:
run 0 re-plants the untracked config and deploy 2 removes it again, run 1's
installs no-op once their content matches, and nothing else accumulates.

The same shape answers the apt legacy-``.list`` cleanup (list
``/etc/apt/sources.list.d`` with ``DirectoryEntries`` or ``FindFiles``,
subtract the managed names) -- swap the directory, the filter and the
tracked set; the two-deploy skeleton is unchanged.

``run`` closes the hosts it owns, but ``aclose`` only resets the cached
connection and ``connect`` is lazy, so ``gather_fact`` on the returned
hosts transparently re-opens them; the script closes them again
afterwards. Run 2 builds fresh hosts from the same inventory.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``), validated up front with ``validate_inventory``, and every
host in it takes part.
Nothing here is distribution-specific -- ``files.install``, ``files.file``,
``files.directory`` and ``FindFiles`` all speak POSIX paths -- so the only
per-family decision is the escalation tool: ``sudo`` on Ubuntu and RedHat, the
passwordless ``doas`` on the sudo-less Alpine hosts. All three deploys carry
``when=is_supported`` and the snapshot filters the host list the same way
(``gather_fact`` takes no ``when`` parameter), so the work stays on the families
the script knows and deploy 2's lookup defaults to empty for the others.

On the barrier path (``run_waves``) this cleanup is one stream: the ``FindFiles``
enumeration becomes ``yield fact(files.FindFiles, ...)`` inside the body, the
subtract-and-remove loop follows it there, and ``run_waves`` allows that
mid-deploy read precisely because there is no second pass to disagree with --
``examples/core/waves/barrier_fact.py`` demonstrates that fact-barrier
shape. This script keeps the two-``run()`` split for the whole-deploy
``dry=True`` preview of the removal list, which a barrier parked mid-stream
cannot offer (everything past it is ``unknown until run``). It is also the
``datadog`` role's own recipe for the same question. Freshness versus
previewability is the choice; neither idiom is the only legal one.

Everything the deploys plant is this example's own payload, so a final cleanup
deploy in a ``finally`` undoes it: one ``files.directory`` ``present=False`` per
planted check directory removes the tracked trio and ``legacy_check`` recursively
(``rm -rf``) -- deploy 2 removes stale *files* only, so it leaves
``legacy_check``'s directory behind, and the elevated ``mkdir -p`` inside
``files.install`` created every directory here. The ``conf.d`` root itself stays:
a removal cannot tell a root this run created on an agent-less host from a real
agent's configuration root, and the latter must survive an example run.
``--check`` stops after the two install deploys' dry plans -- the snapshot and
deploy 2's removal plan presuppose the installs having run, so a plan past that
point would preview state the check run never created.

Run it with::

    uv run python examples/core/composition/conf_d_cleanup.py --inventory inventory.json
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path

from reemote import (
    CommandError,
    FindFiles,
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

# The DataDog agent's check-configuration root: each check owns a
# subdirectory holding its conf.yaml, so maxdepth=2 addresses exactly the
# conf.d/<check>/conf.yaml layer the role's cleanup loop enumerates.
CONF_D = "/etc/datadog-agent/conf.d"

# The checks this deploy manages. Everything else the snapshot finds
# under conf.d is legacy -- a check disabled in a previous revision, or
# configured by hand -- and is what deploy 2 removes.
TRACKED_CHECKS = ("cpu", "memory", "network")

# The untracked residue deploy 0 plants and deploy 2 removes.
LEGACY_CHECK = "legacy_check"

# The escalation tool per OS family: a stock Alpine image ships no ``sudo`` at
# all -- only a passwordless ``doas``, so ``sudo=True`` alone cannot protect a
# root-owned path on the whole fleet.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

#: The families this example knows how to serve; every host in the demo
#: inventory is one of them, so nothing is skipped for being unknown.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The desired content per tracked check, built once on the control
# machine: plain strs, hashable and equal across phases, so files.install
# needs no identity-stable stream. A minimal instances stub is enough to
# demonstrate the convergence; a real deploy renders its check config.
CHECK_CONF = {
    check: (
        f"# Managed by reemote -- the {check} check, conf.d cleanup example.\n"
        "init_config:\n"
        "\n"
        "instances:\n"
        "  - {}\n"
    )
    for check in TRACKED_CHECKS
}

# The untracked check's content: the same shape, but a header that says nobody
# manages it -- which is exactly why the cleanup loop deletes it.
LEGACY_CONF = (
    f"# Hand-configured {LEGACY_CHECK} check -- not in the deploy's tracked set.\n"
    "init_config:\n"
    "\n"
    "instances:\n"
    "  - {}\n"
)


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def is_supported(host: Host) -> bool:
    """``when`` guard: the host runs a family this example was written for.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. It guards both
    deploys' requests and (as a host-list filter) the ``FindFiles`` snapshot;
    the operations themselves are family-neutral, so the predicate names the
    supported set instead of one family.
    """
    return host.family in SUPPORTED_FAMILIES


def plant_legacy_check(host: Host) -> Generator[OperationRequest]:
    """Deploy 0: leave one untracked check config on the box.

    The cleanup's premise is residue the deploy does not manage. Planting it is
    the only way the example can show its removal on a host that has never seen
    the role -- and the only way the second deploy's plan stays non-empty when
    the script is re-run.
    """
    yield op(
        files.install,
        name=f"Plant untracked {LEGACY_CHECK} check config",
        content=LEGACY_CONF,
        dest=f"{CONF_D}/{LEGACY_CHECK}/conf.yaml",
        when=is_supported,
        **privilege_kwargs(host.family),
    )


def ensure_tracked_checks(host: Host) -> Generator[OperationRequest]:
    """Deploy 1: install the tracked checks' configs, branch-free.

    One ``files.install`` per tracked check -- the same request sequence
    in both phases. The spool transfer rides the connection unprivileged
    regardless of the escalation flag; the elevated install lands the content
    at the root-owned ``/etc`` destination.
    """
    for check in TRACKED_CHECKS:
        yield op(
            files.install,
            name=f"Ensure {check} check config",
            content=CHECK_CONF[check],
            dest=f"{CONF_D}/{check}/conf.yaml",
            when=is_supported,
            **privilege_kwargs(host.family),
        )


def build_cleanup_conf_d(
    found: dict[str, list[str]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Deploy 2 factory: close over the frozen post-install find snapshot.

    The returned generator subtracts the tracked paths from
    ``found.get(host.name, ())`` -- an ordinary dict lookup on a snapshot
    taken BEFORE this deploy's prepare phase -- and yields one removal
    per stale path, sorted for a stable request order. Reading the live
    ``FindFiles`` fact here instead would re-introduce the phase-dependent
    branch (deploy 1's installs change what it returns) and trip the
    determinism guard. The snapshot only covers the supported hosts, so the
    lookup defaults to empty for the others and every request also
    carries ``when=is_supported``.
    """
    tracked = frozenset(f"{CONF_D}/{check}/conf.yaml" for check in TRACKED_CHECKS)

    def cleanup_conf_d(host: Host) -> Generator[OperationRequest]:
        for stale in sorted(found.get(host.name, ())):
            if stale not in tracked:
                yield op(
                    files.file,
                    name=f"Remove stale check config {stale}",
                    path=stale,
                    present=False,
                    when=is_supported,
                    **privilege_kwargs(host.family),
                )

    return cleanup_conf_d


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Self-undo deploy: remove the check directories the deploys planted.

    ``files.directory`` with ``present=False`` removes a directory tree
    (``rm -rf``): one request per planted check directory -- the tracked trio,
    whose ``conf.yaml`` files deploy 1 wrote, and ``legacy_check``, whose file
    deploy 2 already deleted but whose directory it left behind (deploy 2
    removes files, not directories). The ``conf.d`` root itself stays: the
    script cannot tell a root it created on an agent-less host from a real
    agent's configuration root, and the latter must survive an example run.
    """
    for check in (*TRACKED_CHECKS, LEGACY_CHECK):
        yield op(
            files.directory,
            name=f"Remove {check} check directory",
            path=f"{CONF_D}/{check}",
            present=False,
            when=is_supported,
            **privilege_kwargs(host.family),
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

        # Dry plans for the two branch-free installs. --check stops here: the
        # snapshot and deploy 2's removal plan presuppose the installs having
        # run, so a plan past this point would preview state a check run never
        # created.
        plans, _, _hosts = await run(inventory, plant_legacy_check, dry=True)
        print("\n== Deploy 0 plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        plans, _, _hosts = await run(inventory, ensure_tracked_checks, dry=True)
        print("\n== Deploy 1 plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        if args.check:
            return

        ok = False
        try:
            # Run 0: plant the untracked config the cleanup is meant to find.
            plans, report, _hosts = await run(inventory, plant_legacy_check)
            print("\n== Deploy 0: plant an untracked check config ==")
            print(format_plan(plans))
            assert report is not None
            print(format_log(report))

            # Run 1: prepare + apply the tracked-check installs. Its apply-phase
            # join is the barrier guaranteeing every host finished before the
            # snapshot below. The when=is_supported guard skips an unknown family.
            plans, report, hosts = await run(inventory, ensure_tracked_checks)
            print("\n== Deploy 1: ensure tracked check configs ==")
            print(format_plan(plans))
            assert report is not None
            print(format_log(report))

            # The snapshot: one concurrent read of the real conf.d contents,
            # keyed by host name. gather_fact has no ``when`` parameter, so the
            # is_supported predicate filters the host list before the fan-out.
            # run closed these hosts, but connect is lazy, so gather_fact
            # re-opens the eligible ones; close them all again when done.
            eligible = [host for host in hosts if is_supported(host)]
            skipped = [host.name for host in hosts if not is_supported(host)]
            if skipped:
                print(
                    "\n== Skipped (when guard is_supported): "
                    + ", ".join(skipped)
                    + " =="
                )
            try:
                found = await gather_fact(
                    eligible, FindFiles, CONF_D, fname="conf.yaml", maxdepth=2
                )
            finally:
                for host in hosts:
                    await host.aclose()
            print("\n== Post-install snapshot (FindFiles conf.d/*/conf.yaml) ==")
            tracked = frozenset(
                f"{CONF_D}/{check}/conf.yaml" for check in TRACKED_CHECKS
            )
            for name, paths in sorted(found.items()):
                stale_paths = [path for path in paths if path not in tracked]
                print(f"{name}: {len(paths)} found, {len(stale_paths)} stale")
                for path in stale_paths:
                    print(f"  stale: {path}")

            # Build deploy 2 ONCE, before either of its phases: both the dry run
            # and the real run use the very same callable closing over the same
            # frozen dict -- determinism by construction, as in two_deploy_split.
            cleanup_deploy = build_cleanup_conf_d(found)

            # --dry for deploy 2: the plan is honest because the removals are
            # computed from the post-install snapshot, not pre-deployment state.
            plans, _, _hosts = await run(inventory, cleanup_deploy, dry=True)
            print("\n== Deploy 2 plan (prepare phase, --dry) ==")
            print(format_plan(plans))

            # Real run 2: remove the stale configs the snapshot enumerated.
            plans, report, _hosts = await run(inventory, cleanup_deploy)
            print("\n== Deploy 2 run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Self-undo: the planted check directories come down whether the
            # deploys above succeeded or not. A cleanup failure must not mask
            # the main failure, but a cleanup failure after a successful run
            # still exits non-zero.
            print("\n== Cleaning up: planted check directories removed ==")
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
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
