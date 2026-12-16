# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure an apk repository line with ``apk.repository``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information (address, username and client
   key), which is exactly what JSON expresses -- and validate it up front with
   ``validate_inventory``, so a malformed file fails with an ``InventoryError`` naming
   the offending entry before any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan without touching any host).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens an
asyncssh connection from its ``connection`` data, gathers facts and runs commands for
real, and ``run`` closes those connections when it finishes. The inventory is read from
the file named by ``--inventory`` (e.g. ``inventory.json``); edit that file to target
your machines.

The example assumes the module's supporting software is already provisioned with
``provision_apk.py --inventory inventory.json --present True``; it does not provision
it itself. ``apk`` ships with Alpine, so that prerequisite is an explicit no-op.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

``apk.repository`` is a reemote original modeled on ``apt.repo`` --
the baseline's ``apk`` namespace ships no repository operation, so the
``ApkRepositories`` fact had no write counterpart. It ensures one line in
``/etc/apk/repositories``: the ``ApkRepositories`` fact is read first,
``src`` is parsed into the same ``url``/``tag`` entry shape, and an entry
that is already configured is a no-op. When an edit *is* due the managed
file is rewritten rather than patched in place -- the spool-and-install
pair ``apt.repo`` uses, not the baseline's ``echo >>``/``sed -i``: the
``ApkRepositoriesFile`` content fact reads the file's current text, one
pure transform adds the line exactly once (``present=True``) or drops
every line the escaped pattern matches (``present=False``), an
unprivileged scp spools the result to a ``/tmp`` path named after the
managed file, and one elevated ``sh -c`` installs it over the protected
file with mode ``0644`` and removes the spool. Because the transform works
on the real content, the file's other lines and comments survive verbatim.
A tagged ``@testing URL`` line and the bare URL are *distinct* repositories
to the presence check; an unparseable ``src`` (a lone ``@tag``, several
URLs on one line) raises ``ValueError`` in the prepare phase, before
anything is sent.

The line ensured here is the ``community`` repository -- the source of
most everyday Alpine packages beyond the minimal ``main`` set, and the
proposal's motivating case (packages like libvirt live there). Its URL is
**pinned per host, to the release that host already runs**: one read-only
``ApkRepositories`` snapshot (the fact ``apk_apk_repositories.py``
demonstrates) is taken before the deploy, the release is read out of any
versioned source the file names (``/v3.22/main``, whichever CDN mirror that
line happens to point at), and the source is rebuilt on the canonical base
as ``https://dl-cdn.alpinelinux.org/alpine/v<release>/community``. The
alias ``latest-stable`` is deliberately not used, even though it costs no
read: the alias is only safe on a host that already tracks it, and on a
fixed-release host it writes a second repository set from a *newer* Alpine
into the same file. apk then prefers the newer candidate for a shared
package name and asks for a soname no configured repository provides -- a
failure that surfaces hundreds of scripts later, in some other directory's
``apk add``, naming nothing near this file. A host whose sources name no
single release -- an ``edge`` box, or one already mixing two -- is reported
and left alone rather than pinned to a guess, and so is a host whose file
already carries the pinned URL, since the line there is exactly the one the
example would add. The presence check compares whole ``url``/``tag``
entries, but the removal below matches on the URL alone, so "already
carries" is tested as a *contains* match over every configured line, tagged
variants included: such a host has nothing to add and something to lose.

The script yields the *same* request twice to show idempotence across the
two phases: the prepare phase plans both as changes when the line is
missing (nothing is sent in prepare, so both compare against the same
pre-deployment state), while the apply phase installs on the first and
reports the second as a no-op, because the fresh per-step fact cache now
sees the line the first install added. A host the snapshot left alone yields
nothing at all -- the factory consults the frozen snapshot, never a live
fact, so both phases schedule identically. It then **reverses itself**: a
third deploy runs ``present=False`` on the same ``src``, which spools the
file text without any line the pattern matches, leaving every other line and
comment intact. That reversal is narrowed rather than blanket, because an
unconditional removal of the pinned URL would delete a repository a
fixed-release host's own base image configured: it closes over the very
mapping deploy 1 used, which holds only the hosts the snapshot found the URL
*absent* on -- exactly the set this example wrote. One ``apk.update`` follows
it, since refreshing the index is out of the operation's scope and an index
still naming a removed repository is residue of its own. A final fact read
proves the hand-back: the URL is gone from every host that got it, and the
configured list is entry-for-entry what the first snapshot read on every host
that was left alone. The reversal runs in a ``finally``, so a deploy that fails
partway still hands back any line it added, and the post-reversal proof runs
once both passes completed. ``--check`` (``-c``) stops after the dry plan: it
neither applies the line nor reverses it.

Writing ``/etc/apk/repositories`` needs root, so the requests are flagged
``doas=True`` and the driver elevates the install command. ``doas`` rather
than ``sudo`` because the Alpine host has no ``sudo`` installed at all --
``sudo sh -c ...`` would die with ``sh: sudo: not found`` (exit 127).
Elevation reaches only the install, though: each request yields *two*
commands at different privilege levels -- the ``ApkRepoUploadCommand``
transfer rides the connection's scp channel as the *login user* (a
transfer never elevates, however the request is flagged), and the
``ApkRepoInstallCommand`` wraps its ``mkdir -p``/``cp``/``chmod``/``rm``
chain inside ``sh -c`` so every step, the spool cleanup included, runs
elevated. That asymmetry is exactly why the new text detours through
world-writable ``/tmp`` instead of being pushed straight into the
root-owned ``/etc/apk``. ``doas`` is passwordless here: reemote always runs
``doas -n``, which fails rather than prompts, so the host must grant the
login user a ``permit nopass`` rule in ``/etc/doas.conf`` (see
``examples/demonstrations/privilege/privilege_doas.py``); without one the
driver raises ``PrivilegeError``.

Every request also carries ``when=is_alpine``, the declarative eligibility
guard (see
``examples/demonstrations/composition/composed_when_guard.py``). Two rules
make it deterministic: the predicate reads only **static** inventory data --
``host.family``, set by the ``"family"`` key of the inventory entry -- never a
mutable fact, and it is a stable module-level function, so the prepare and
apply phases reach the same skip decision. ``when`` is a meta-parameter like
``doas``: captured on the request, never forwarded to the operation, and
skipped by the *driver*, so every host keeps the identical request schedule
(no ``if`` in the deploy body) and each request still consumes its lockstep
slot. On a host the guard rejects, the plan and the run log render the step
as ``[skipped: when guard is_alpine]`` and none of its commands -- nor the
``ApkRepositories`` and ``ApkRepositoriesFile`` facts behind them -- is
materialized at all: the non-Alpine hosts the shared inventory also holds
have no apk repositories file to manage, while the Alpine hosts each get their
own release-pinned line added and taken back.

Run it with::

    uv run python examples/modules/apk/apk_repository.py --inventory inventory.json
"""

import asyncio
import json
import re
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    ApkRepositories,
    ApkRepository,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    apk,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# The apk provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_apk`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_apk import inventory_parser

# The canonical CDN base the pinned line is built on. Only the release
# segment is decided per host, from that host's own configured sources, so no
# host is ever handed a repository for a release it does not run -- see the
# module docstring.
CDN_BASE = "https://dl-cdn.alpinelinux.org/alpine"

# One "/v<major>.<minor>/" segment inside a repository URL names the Alpine
# release that line serves, whichever mirror it points at.
RELEASE_RE = re.compile(r"/v(\d+\.\d+)/")


def is_alpine(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Alpine"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision and the
    determinism guard holds. apk itself is the reason for the guard: a
    non-Alpine host has no ``/etc/apk/repositories`` to manage, so the
    driver skips every request instead.
    """
    return host.family == "Alpine"


def community_source(repositories: list[ApkRepository]) -> str | None:
    """Pin the community repository to the release *repositories* name.

    The host's own configured lines decide the release: ``/v3.22/main`` and
    ``/v3.22/community`` both name 3.22, so the pinned source is
    ``https://dl-cdn.alpinelinux.org/alpine/v3.22/community``. Only the release is
    read from the file -- the base is the canonical CDN, which is why the line can
    still be a genuine addition on a host that installs from some other mirror of
    the same release. ``None`` means there is no honest answer: an ``edge`` box
    names no ``/v<release>/`` segment at all, and a host whose sources already
    name two releases must not be pinned to either of them.
    """
    releases = {
        match.group(1)
        for entry in repositories
        if (match := RELEASE_RE.search(entry["url"])) is not None
    }
    if len(releases) != 1:
        return None
    return f"{CDN_BASE}/v{next(iter(releases))}/community"


def carries_url(repositories: list[ApkRepository], src: str) -> bool:
    """Whether any configured line already names *src*, in any tag form.

    Deliberately wider than the whole-entry comparison ``apk.repository`` uses for
    presence, and deliberately the same shape as its removal: the line pattern is
    anchored with ``^.*``/``.*$``, so dropping a bare URL also drops a tagged line
    carrying it. A host already reaching the pinned URL through such a line has
    nothing to add here, and a later removal would take away a repository the host
    configured itself -- so it is left alone entirely.
    """
    return any(src in entry["url"] for entry in repositories)


def build_community_deploy(
    sources: dict[str, str],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Deploy 1 factory: ensure each pinned host's own community line, twice.

    The returned generator looks up ``sources.get(host.name)`` -- a plain dict
    lookup on the snapshot taken before the deploy -- so both phases resolve the
    same ``src`` and the determinism guard holds. A host the snapshot skipped (no
    single release to pin to, or the URL already configured) has no entry and
    yields nothing at all, which a branch on a live fact could not promise. The
    requests still carry ``when=is_alpine``, so the inventory's systemd hosts stay
    skipped by the driver.

    The repositories file is root-owned, so both requests are flagged
    ``doas=True`` (the host has no ``sudo``): the driver elevates each request's
    install command over SSH with passwordless ``doas -n``, while its scp spool
    stays unprivileged.
    """

    def ensure_community(host: Host) -> Generator[OperationRequest]:
        src = sources.get(host.name)
        if src is None:
            return
        yield op(
            apk.repository,
            name="Ensure the community repository",
            src=src,
            present=True,
            doas=True,
            when=is_alpine,
        )
        yield op(
            apk.repository,
            name="Re-ensure the community repository (no-op)",
            src=src,
            present=True,
            doas=True,
            when=is_alpine,
        )

    return ensure_community


def build_restore_deploy(
    sources: dict[str, str],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Deploy 2 factory: hand back exactly the lines deploy 1 wrote.

    The same frozen mapping, so the hosts named here are precisely the hosts whose
    snapshot lacked the URL -- the reversal can never take away a repository a base
    image configured on its own. ``present=False`` spools the file text without the
    matching line; the ``apk.update`` after it refreshes the index, which the
    repository operation leaves out of scope and which would otherwise be residue
    of its own. ``apk.update`` is stateless and always runs, so it is only issued
    on a host this deploy is named for -- a host whose line was never added keeps
    its index untouched.
    """

    def restore_repositories(host: Host) -> Generator[OperationRequest]:
        src = sources.get(host.name)
        if src is None:
            return
        yield op(
            apk.repository,
            name="Drop the community repository this example added",
            src=src,
            present=False,
            doas=True,
            when=is_alpine,
        )
        yield op(
            apk.update,
            name="Refresh the apk index after the removal",
            doas=True,
            when=is_alpine,
        )

    return restore_repositories


async def _read_repositories(
    inventory: list[dict[str, Any]],
) -> dict[str, list[ApkRepository]]:
    """One unprivileged ``ApkRepositories`` pass over the Alpine hosts only.

    ``gather_fact`` has no ``when`` parameter, so the predicate filters the
    materialized hosts before the fan-out -- a skipped host is never connected,
    exactly as a skipped request is never materialized. Every connection opened
    here is closed again, whatever the gather raises.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        alpine_hosts = [host for host in hosts if is_alpine(host)]
        return await gather_fact(alpine_hosts, ApkRepositories)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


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

        # The snapshot, taken before anything is written: both the release to pin
        # and the set of hosts that need no line at all come from this one read.
        snapshot = await _read_repositories(inventory)
        skipped = sorted(
            entry["host"] for entry in inventory if entry["host"] not in snapshot
        )
        if skipped:
            print("== Skipped (when guard is_alpine): " + ", ".join(skipped) + " ==")
        if not snapshot:
            print("\n== No host in the 'Alpine' family; nothing to do ==")
            return

        sources: dict[str, str] = {}
        print("\n== Pinned per host (pre-deploy snapshot) ==")
        for name, repositories in snapshot.items():
            src = community_source(repositories)
            if src is None:
                print(f"{name}: sources name no single release; left alone")
            elif carries_url(repositories, src):
                print(f"{name}: {src} already configured; left alone")
            else:
                print(f"{name}: {src} missing, will be added and taken back")
                sources[name] = src
        if not sources:
            print("\n== Nothing to ensure; no host needs the pinned line ==")
            return

        # Build both deploys ONCE, before either phase of either run: each closes
        # over the same frozen mapping, so the two phases agree by construction.
        ensure = build_community_deploy(sources)
        restore = build_restore_deploy(sources)

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent. A request the ``when`` guard rejects is
        # planned as [skipped: when guard is_alpine] without materializing it,
        # so its fact is not read on that host either.
        plans, _, _hosts = await run(inventory, ensure, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, ensure)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # The reversal: present=False on the same src, then one index
            # refresh -- whatever happened above, so a partial apply still hands
            # the file back. A reversal failure must not replace the deploy's
            # own error: print it and exit non-zero only when the deploy itself
            # succeeded.
            print("\n== Reversing the repository change ==")
            try:
                _plans, report, _hosts = await run(inventory, restore)
                print("\n== Run log (reversal) ==")
                assert report is not None
                print(format_log(report))
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc

        # The proof, read the same way as the snapshot: the line is gone where it
        # was added, and the configured list is untouched everywhere else.
        after = await _read_repositories(inventory)
        print("\n== Post-reversal check ==")
        for name in sorted(after):
            src = sources.get(name)
            if src is None:
                assert after[name] == snapshot[name], f"{name}: left-alone host changed"
                print(f"{name}: untouched")
                continue
            assert not carries_url(after[name], src), f"{name}: {src} survived"
            print(f"{name}: {src} gone")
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