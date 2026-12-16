# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install a ``.rpm`` file already on the host, with version idempotence.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and
   parse it as JSON -- an inventory is just a list of dictionaries, which is exactly
   what JSON expresses -- then validate it up front with ``validate_inventory`` so a
   malformed file fails with an ``InventoryError`` naming the offending entry, *before*
   any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan (``--check`` stops after the plan), and the
   apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens an
asyncssh connection from its ``connection`` data, gathers facts and runs commands for
real, and ``run`` closes those connections when it finishes. The inventory is read from
the file named by ``--inventory`` (e.g. ``inventory.json``); edit it to target your
machines.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

``dnf.rpm`` installs (or with ``present=False`` removes) a ``.rpm`` file that
already exists on the *target host* -- here ``sl``, the steam-locomotive ``ls``
joke, the kind of small standalone ``.rpm`` one commonly downloads from a
mirror and installs by hand. The ``src`` is therefore a **remote** path, not a
controller-side one: upload the file first with ``files.put`` (or place it
there by any other means). Unlike the baseline -- whose ``dnf.rpm`` can also
*download* a remote ``.rpm`` mid-deploy -- reemote's ``dnf.rpm`` installs a
*binary* file that must already be on the host, so a ``src`` with a URL scheme
raises ``ValueError``; stage a URL with ``files.download_url`` (which fetches
control-side and installs a binary body
intact since #23) or, as here, on the host itself. This example stages the
file with a demo-side ``curl`` one-liner (a raw ``StringCommand``, the same
pattern as ``server_op_sysctl.py``'s ``sysctl_set`` and ``apt_deb.py``'s
``download_deb``) yielded before the install, so the ``.rpm`` really exists on
the host when ``dnf.rpm`` reads it. ``sl`` is deliberately small (~16 KB, and
its only library dependency ``ncurses-libs`` is part of the RedHat base on both
Enterprise Linux majors) so ``rpm -i`` installs it without resolving anything;
point an entry of :data:`SL_RPMS` at any standalone ``.rpm`` to install a
different package.

EPEL splits its tree by Enterprise Linux major and names the build after it, so
the payload is keyed by major rather than hardcoded: ``sl-5.02-1.el9.x86_64.rpm``
lives under ``epel/9`` and ``sl-5.02-1.el10_1.x86_64.rpm`` under ``epel/10``
(both measured against ``dl.fedoraproject.org``). ``host.family`` reads the same
``"RedHat"`` on EL9 and EL10 and a ``when`` guard sees only static inventory
data, so ``main`` reads ``server.LinuxDistribution`` once before the run and
hands each RedHat entry its major through the inventory's raw ``host.extra``
channel, which :func:`sl_stage` turns into the path and URL the requests carry.
The old hard-coded EL9 URL was not a loud failure either: ``rpm -i --test`` of
the EL9 build on the EL10 demo host exits 0, so an EL10 host quietly ends up
with an Enterprise Linux 9 package -- the silent form of an unavailable-package
bug, which is why the payload is resolved per major here.

``dnf.rpm`` reads the file's ``name``/``version`` through the ``RpmPackage``
fact, then reads the installed package of that name, and counts the package as
present only when the installed version matches the file's. It installs with
``rpm -i`` only when it does not, so re-running is a no-op. The script yields
the *same* install request twice to show that idempotence across the two
phases: the prepare phase plans both as changes (nothing is installed yet, so
both compare against the same pre-deployment state), while the apply phase
installs on the first and reports the second as a no-op, because the fresh
per-step fact cache now sees the package the first step installed. A cleanup
request then ``rm -f``s the staged ``.rpm`` -- the state a tmpreaper, a
container-image slimming step or a hand eventually puts a real host in -- and a
final ``present=False`` request removes ``sl`` anyway, because every ``dnf.rpm``
request carries ``package="sl"``, the *identity hint* that lets the presence test
fall back to the installed rpm database when the artifact no longer answers
(issue #55). Without the hint that last request would silently no-op (only the
file carried the name) and leave ``sl`` behind. Every ``dnf.rpm`` request also
carries ``version=`` with the major's rpm ``VERSION-RELEASE`` (``5.02-1.el9`` on
EL9, ``5.02-1.el10_1`` on EL10), compared verbatim, pinning the fallback further.
Both are fallbacks and never overrides -- while the file is readable its
``name``/``version`` decide, so an upgrade against a new ``.rpm`` still fires. So
the example is *self-restoring*: it leaves the shared RedHat hosts as it found
them and every run starts from the same not-installed state (the same cycle the
apt examples use to avoid sweep-ordering pollution). A cleanup pass in a
``finally`` drops the staged artifact and uninstalls the package again as a
safety net (both idempotent no-ops when the deploy already finished).

Installing a package writes to the root-owned rpm database, so the request is
flagged ``sudo=True`` and the driver elevates its ``rpm -i`` command. Because
reemote re-materializes the operation at apply time against a fresh fact
cache, the command is a plain ``rpm -i`` -- not the baseline's defensive
``rpm -q `rpm -qp <src>` ... || rpm -i <src>`` runtime check -- which also
keeps elevation correct (a ``sudo``-prefixed ``|| ...`` chain would leave its
fallback arm unprivileged).

The example assumes ``dnf`` and ``rpm`` are already present on the RedHat hosts
(run the standalone ``provision_dnf.py --inventory inventory.json --present True``
first -- an explicit no-op on RedHat); it does not provision the software itself.
``--check`` stops after the dry plan, making no host changes and running no
cleanup.

Every request also carries ``when=is_redhat``, the declarative eligibility
guard (see ``examples/demonstrations/composition/composed_when_guard.py``).
The predicate reads only **static** inventory data -- ``host.family``, set by
the ``"family"`` key of the inventory entry -- and is a stable module-level
function, so the prepare and apply phases reach the same skip decision. The
driver skips a rejected request without materializing it, so on the Alpine
and Ubuntu hosts neither the commands nor the ``RpmPackage`` fact reads
behind them run, and plan and log render the step as
``[skipped: when guard is_redhat]`` in its lockstep slot. The shared
inventory holds RedHat-family hosts alongside hosts in other families, so
the run visibly installs on the RedHat hosts and skips every other one.

Run it with::

    uv run python examples/modules/dnf/dnf_rpm.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import AsyncGenerator, Generator
from pathlib import Path
from typing import Any

from reemote import (
    Command,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OpContext,
    OperationRequest,
    PrivilegeError,
    StringCommand,
    dnf,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    server,
    validate_inventory,
)

# The dnf provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_dnf`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_dnf import inventory_parser

# The ``.rpm`` to install, as a ``(path on the target host, URL to stage it
# from, rpm VERSION-RELEASE hint)`` triple per Enterprise Linux major. A ``.rpm``
# is binary, so it is curled onto the host here (``files.download_url`` would
# fetch it control-side and install the bytes intact) before ``dnf.rpm`` reads
# it. EPEL publishes a distinct build per major -- measured December 2026 against
# dl.fedoraproject.org, whose ``epel/9`` tree carries
# ``sl-5.02-1.el9.x86_64.rpm`` and whose ``epel/10`` tree carries
# ``sl-5.02-1.el10_1.x86_64.rpm`` -- so the triple is keyed by the host's read
# major instead of hardcoded, and an EL10 host is never handed the EL9 payload.
# ``SL_DEFAULT`` serves a host with no read major (including the offline example
# drain's smoke host) and keeps the spelling this example has always shown. The
# path and version are shared by the install and removal requests below so they
# carry identical operation kwargs (only the log ``name`` and ``present``
# differ), and SL_PACKAGE is the identity hint (issue #55) they all carry, so the
# requests still converge once the cleanup step removes the staged artifact.
SL_RPMS: dict[int, tuple[str, str, str]] = {
    9: (
        "/tmp/sl-5.02-1.el9.x86_64.rpm",
        (
            "https://dl.fedoraproject.org/pub/epel/9/Everything/x86_64/Packages/s/"
            "sl-5.02-1.el9.x86_64.rpm"
        ),
        "5.02-1.el9",
    ),
    10: (
        "/tmp/sl-5.02-1.el10_1.x86_64.rpm",
        (
            "https://dl.fedoraproject.org/pub/epel/10/Everything/x86_64/Packages/s/"
            "sl-5.02-1.el10_1.x86_64.rpm"
        ),
        "5.02-1.el10_1",
    ),
}
SL_DEFAULT = 9
SL_PACKAGE = "sl"


def sl_stage(host: Host) -> tuple[str, str, str]:
    """The ``(path, url, version)`` triple this host's Enterprise Linux major installs.

    Reads the ``el_major`` key :func:`main` writes into the inventory entry,
    which ``Host.from_inventory`` folds into the raw ``host.extra`` channel.
    The family cannot express the choice -- it reads ``"RedHat"`` on EL9 and
    EL10 alike, and a ``when`` predicate only ever sees static inventory data --
    so the major comes from a pre-run ``server.LinuxDistribution`` read. A
    missing or unparseable value falls back to :data:`SL_DEFAULT`. The result is
    a plain tuple, so the request kwargs stay hashable and identical across the
    prepare and apply phases.
    """
    try:
        return SL_RPMS[int(host.extra["el_major"])]
    except (KeyError, TypeError, ValueError):
        return SL_RPMS[SL_DEFAULT]


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. ``rpm`` and
    ``dnf`` only exist on the RedHat hosts, so the guard keeps the installs
    (and the facts they read) off the Alpine and Ubuntu hosts.
    """
    return host.family == "RedHat"


async def download_rpm(ctx: OpContext, **kwargs) -> AsyncGenerator[Command]:
    """Stage the ``sl`` ``.rpm`` on the host (demo-side download step).

    reemote's ``dnf.rpm`` takes a *remote* path and a ``.rpm`` is binary, so the
    file must already exist on the
    target host. This example
    stages it with a stateless one-liner over the public raw ``StringCommand``
    descriptor -- the same demo-side pattern as ``server_op_sysctl.py``'s
    ``sysctl_set`` and ``apt_deb.py``'s ``download_deb``. The ``test -f ... ||
    curl`` guard downloads only when the file is absent, so a re-run is cheap;
    like the baseline's download step it reads no fact and always reports a change.
    Writing to ``/tmp`` and running ``curl`` need no root, so the request is
    *not* elevated (the ``dnf.rpm`` install that follows is). ``path`` and
    ``url`` arrive as the host's per-major pair from :func:`sl_stage`, and
    ``**kwargs`` absorbs the baseline's global arguments (``op()`` already
    strips ``name``/``sudo``/``su``).
    """
    ctx.changed = True
    ctx.reason = "will stage the sl .rpm on the host with curl"
    path, url = kwargs["path"], kwargs["url"]
    yield StringCommand(f"test -f {path} || curl -fsSL -o {path} {url}")


async def remove_staged_rpm(ctx: OpContext, **kwargs) -> AsyncGenerator[Command]:
    """Delete the staged ``.rpm`` from the host (demo-side cleanup step).

    The point of the request is to take the artifact away *while the package
    stays installed*, which is the state a tmpreaper, an image-slimming step or a
    hand eventually puts a real host in -- and the state the hinted ``dnf.rpm``
    removal below has to work from. Like the staging step it is a stateless raw
    ``StringCommand`` (``rm -f`` succeeds whether or not the file is there) and
    needs no root, since the login user created the file in ``/tmp``.
    """
    ctx.changed = True
    ctx.reason = "will remove the staged sl .rpm from the host"
    yield StringCommand(f"rm -f {kwargs['path']}")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Stage the ``sl`` ``.rpm``, install it twice, drop the artifact, then
    remove the package.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError),
    and identical on every host: eligibility is expressed with the
    ``when=is_redhat`` guard each request carries, not with an ``if``.
    The first request stages the file on the host with a demo-side ``curl``
    (``dnf.rpm`` takes a remote path, and a ``.rpm`` is binary so the file has
    to be put there before it is read);
    it is unprivileged, since writing ``/tmp`` and running ``curl`` need no
    root. The next two requests install the file's package: the first
    installs, the second carries the same arguments and is a guaranteed no-op
    in the apply phase, because the first install is already visible through
    the fresh per-step fact cache. All three carry the ``package`` identity
    hint, together with the major's ``version`` pin. The fourth request removes
    the staged ``.rpm`` itself, and the last removes the package
    (``present=False``): with the artifact gone the hinted request reads the rpm
    database instead of no-opping silently, so the example stays self-restoring
    and leaves the shared RedHat hosts as it found them.

    Installing and removing a package write to the root-owned rpm database, so
    the three ``dnf.rpm`` requests are flagged ``sudo=True`` and the driver
    elevates their commands over SSH; the staging and cleanup steps stay
    unprivileged.
    """
    path, url, version = sl_stage(host)
    yield op(
        download_rpm,
        name="Stage sl rpm on the host",
        path=path,
        url=url,
        when=is_redhat,
    )
    yield op(
        dnf.rpm,
        name="Install sl rpm",
        src=path,
        package=SL_PACKAGE,
        version=version,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.rpm,
        name="Re-install sl rpm (no-op)",
        src=path,
        package=SL_PACKAGE,
        version=version,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        remove_staged_rpm,
        name="Remove the staged sl rpm",
        path=path,
        when=is_redhat,
    )
    yield op(
        dnf.rpm,
        name="Remove sl rpm (file gone, via package=)",
        src=path,
        present=False,
        package=SL_PACKAGE,
        version=version,
        sudo=True,
        when=is_redhat,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Safety net: drop the staged ``.rpm`` and uninstall ``sl``.

    Both requests are idempotent, so this is a no-op when the deploy run
    already removed the artifact and the package: ``rm -f`` succeeds whether
    or not the file exists, and the hinted ``dnf.rpm`` removal yields no
    command when ``sl`` is absent. It restores the shared RedHat hosts if the
    deploy fails partway through.
    """
    path, _url, version = sl_stage(host)
    yield op(
        remove_staged_rpm,
        name="Remove the staged sl rpm",
        path=path,
        when=is_redhat,
    )
    yield op(
        dnf.rpm,
        name="Remove sl rpm",
        src=path,
        present=False,
        package=SL_PACKAGE,
        version=version,
        sudo=True,
        when=is_redhat,
    )


async def annotate_majors(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the inventory with each RedHat entry carrying its EL major.

    ``server.LinuxDistribution`` is gathered once, control-side, and the hosts it
    builds are closed here -- ``run`` opens its own connections afterwards, and a
    pre-run read must not leave an idle SSH session behind. Only RedHat entries
    gain the ``el_major`` key :func:`sl_stage` reads; every other entry is
    returned as it came in, and their requests are refused by ``when=is_redhat``
    anyway. A RedHat host whose read carries no usable major is left unannotated,
    so its payload falls back to :data:`SL_DEFAULT` rather than guessing.
    """
    redhat = [entry for entry in entries if entry.get("family") == "RedHat"]
    if not redhat:
        return entries
    hosts = [Host.from_inventory(entry) for entry in redhat]
    try:
        distros = await gather_fact(hosts, server.LinuxDistribution)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    annotated: list[dict[str, Any]] = []
    for entry in entries:
        major = (distros.get(entry["host"]) or {}).get("major")
        if entry.get("family") == "RedHat" and major is not None:
            entry = {**entry, "el_major": major}
        annotated.append(entry)
    return annotated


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

        # The payload is EPEL's, and EPEL publishes a distinct build per
        # Enterprise Linux major, so the major is read before either phase runs
        # and rides the entry into sl_stage. Read-only, and it costs one extra
        # connection per RedHat host.
        inventory = await annotate_majors(inventory)

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent. A request the ``when`` guard rejects is
        # planned as [skipped: when guard is_redhat] without materializing it,
        # so its fact is not read on that host either.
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
            # Drop the staged artifact and uninstall sl whatever happened above --
            # the shared hosts must come back as the sweep found them (see
            # cleanup()). A cleanup failure must not replace the run's own error:
            # print it and exit non-zero only when the run itself succeeded.
            print("\n== Cleaning up sl rpm ==")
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
