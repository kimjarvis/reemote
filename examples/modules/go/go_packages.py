# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install and remove Go binaries with ``go install`` and ``rm``.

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
   runs the same eight requests -- the *arguments* of the pinned ones are
   per-host, which is not a guard: no host is skipped.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example uses
the *default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens
an asyncssh connection from its ``connection`` data, gathers facts and runs
commands for real, and ``run`` closes those connections when it finishes. The
inventory is read from the file named by ``--inventory``; edit it there to
target your machines.

``go.packages`` is reemote's port of the baseline's ``go.packages``: it installs,
upgrades or removes the ``go install`` binaries on a host, given as bare import
paths or ``<pkg>=<version>`` pins. The operation is idempotent on the
``GoPackages`` fact (the ``go version -m`` listing of the go bin directory): a
pinned request is present when an installed version satisfies the pin --
verbatim for a literal one, or by ``fnmatch`` for a wildcard such as
``staticcheck=v0.6.*`` (issue #81, mirroring ``apt.packages``' #41 and
``dnf.packages``' #80) -- while an unpinned one -- and one pinned to the special
``latest`` -- is present when the path is installed at any version, so
re-running is a no-op. The script exercises the option set: it installs one
pinned tool beside one unpinned tool, repeats the install as an apply-phase
no-op, checks a wildcard pin derived from the chosen staticcheck release,
re-asserts the unpinned half with ``latest=True`` (which reads the registry on
the modern lanes and skips the pinned half on the older ones), asserts a
single-token string request as a no-op, sends a ``packages=None`` no-op,
removes both tools and repeats the removal as a no-op. Installing and then
removing the same tools makes the deploy *self-restoring*: it leaves the host's
go bin directory as found (as long as the tools were not installed
beforehand), which matters because ``run_examples.py`` sweeps every example
over the same shared hosts. A separate ``cleanup`` deploy in a ``finally``
removes the tools again if the main run fails partway; ``--check`` plans without
installing and skips cleanup because nothing is applied.

The two tools show both presence rules.
``honnef.co/go/tools/cmd/staticcheck=<pin>`` is reemote's one user-facing pin
spelling -- shared with apt, dnf, apk and npm -- and rides through to the
install shell translated into go's own grammar as ``staticcheck@<pin>``
(pyinfra's ``@`` input spelling is deliberately not accepted);
``mvdan.cc/gofumpt`` is unpinned, so it is installed at whatever version
``@latest`` resolves to and considered present at any version afterwards. Which
version of each is asked for is read off the host's own toolchain; see the next
two paragraphs.

The pins exist because no single release builds everywhere. Each family ships a
different Go -- 1.18 on Ubuntu 22.04, 1.22 on Ubuntu 24.04, 1.26 on Ubuntu 26.04,
1.27 on Enterprise Linux, 1.27 and 1.24 on the two Alpine lanes -- and a release only
compiles against a toolchain at least as new as its own ``go`` directive: staticcheck
v0.6.1 declares Go 1.23 and imports ``go/version`` plus a ``golang.org/x/tools`` that
imports ``slices``, both Go 1.21 additions, so against jammy's 1.18 GOROOT the build
dies after the downloads with ``package go/version is not in GOROOT``, and a 1.22 host
is no better off. Conversely an older release carries a vendored
``golang.org/x/tools`` that fails to compile against the newest compiler. So
``tool_pins`` gathers the ``GoVersion`` fact once across the inventory and gives
each host the newest entry of :data:`STATICCHECK_PINS` its toolchain satisfies
-- ``v0.3.3`` on jammy, ``v0.5.1`` on Ubuntu 24.04, ``v0.6.1`` on the rest.

gofumpt is decided by the same read for a different reason: whether ``@latest`` can
be followed at all. Go 1.21 and newer treat the request as a toolchain question and
*download* a compiler new enough for the module -- on Ubuntu 24.04 the bare install
prints ``requires go >= 1.26.0; switching to go1.26.12`` -- but the Enterprise Linux
and Alpine packages set ``GOTOOLCHAIN=local``, which forbids the switch, so a 1.24
lane refuses the current release outright::

    go: mvdan.cc/gofumpt@latest: mvdan.cc/gofumpt@v0.12.0 requires go >= 1.26.0 (running go 1.24.13; GOTOOLCHAIN=local)

and Go 1.18, which predates the three-component directive the modern releases use,
cannot even parse it::

    go: mvdan.cc/gofumpt@latest (in mvdan.cc/gofumpt@v0.12.0): go.mod:3: invalid go version '1.26.0': must match format 1.23

The bare module is therefore kept only at or above :data:`GOFUMPT_LATEST_FROM`, where
``@latest`` needs neither a switch nor a compiler the host does not have, and below it
the request carries the newest entry of :data:`GOFUMPT_PINS` the toolchain satisfies
-- ``v0.9.2`` on Alpine 3.22's 1.24, ``v0.7.0`` on Ubuntu 24.04's 1.22, ``v0.4.0`` on
jammy's 1.18 -- so those hosts ask for two pinned tokens instead of one of each.
Skipping the switch is deliberate: a switched compiler lands in the user's module
cache, where the example's own removal step never reaches it, and the shared demo
hosts would accumulate a toolchain per directive bump. An unparseable version -- a
``devel`` toolchain -- keeps the newest answers, since the example has nothing to
downgrade on. Every argument is decided before the deploy runs and never inside
it, so all eight requests stay branch-free with respect to mutable facts and the
prepare/apply sequences match.

The two tools are installed by one request carrying both spellings, but each
pending package gets its own ``go install`` command. ``go install`` accepts
several arguments only when they name packages of the *same module* at the
*same version*; a batch mixing the ``staticcheck@v0.6.1`` token with the
``gofumpt@latest`` one dies before either binary is built. An all-``@latest``
batch spanning different modules is rejected too. Removal *is* batched into a
single request as a single shell: ``rm -f`` has no such rule and drops both
binaries at once.

Removal is name-based, the baseline verbatim and deliberately unlike the
version-aware removal of ``apt``/``gem``: a compiled binary carries no
per-version state, so ``rm -f`` cannot select or spare a version, and issue
#81's ``fnmatch`` gate is presence-only -- a wildcard pin requests the path on
removal exactly as a literal one does. The removal command resolves the bin
directory in the shell (``GOBIN``, else the first ``GOPATH`` entry's ``bin``
-- the fact's own guard)
and drops ``"$BINDIR"/<binary>`` for each path, where the binary name strips a
trailing Semantic-Import-Versioning ``/vN`` segment.

No request flags ``sudo``: ``go install`` and the removal both act on the
*connecting user's* go tree, and elevating them would install into root's
``GOPATH`` -- a tree the unprivileged ``GoPackages`` read never sees.
``latest=True`` queries ``GoLatestVersion`` for each installed unpinned
request's owning module and upgrades only when that registry version is not
installed; pinned requests are never upgrade candidates, so the ``latest=True``
request converges on an apply-phase no-op everywhere and exercises the registry
lookup on the lanes where gofumpt stays unpinned. A command package uses the
``module_path`` from its embedded build info, and a registry answer with no
version raises ``OperationError`` instead of blindly reinstalling.

No request carries a ``when`` guard: the deploy runs on every host the supplied
inventory holds -- both Alpine hosts, both RedHat hosts and all three Ubuntu
hosts -- because ``go install`` writes the *connecting user's* module cache and
bin directory the same way on every distribution, so neither the commands nor
the fact behind them are per-family work. Plan and log therefore show a line per
host instead of a ``[skipped: when guard ...]`` one; only the pinned version
argues differently between them, which selects a build the host can compile
rather than excusing the host from the run. The fact read is a compound command
that is self-guarding (a host without go simply answers ``[]``), but the install
shells are not, so this example assumes go is already provisioned on every host:
run the standalone ``provision_go.py --inventory inventory.json --present True``
first. It does not provision go itself -- it only imports the shared
``inventory_parser`` utility from the helper -- and it leaves the supporting
software installed. ``tool_pins`` then reads the ``GoVersion`` of the toolchain
already present, so the run handles a host whose Go is too old for the newest
release of either tool.

Run it with::

    uv run python examples/modules/go/go_packages.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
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

# The tools to install and remove again -- one ``<pkg>=<version>`` pin and one
# bare import path on the lanes that can resolve it, so the run shows both of the
# fact's presence rules in one request: each pending package gets its own
# ``go install`` command because go rejects a versioned batch spanning different
# modules, even at ``@latest``. The tokens are module-level tuples, so the request
# kwargs stay hashable and identical in the prepare and apply phases; only the
# *versions* vary, per host, from ``tool_pins`` below.
STATICCHECK_MODULE = "honnef.co/go/tools/cmd/staticcheck"
GOFUMPT_MODULE = "mvdan.cc/gofumpt"

# The Go release from which ``@latest`` resolves with no help: the newest gofumpt
# (v0.12.0) declares ``go 1.26.0``, so a compiler that already meets that needs
# neither a switch nor a newer toolchain. Go 1.21 introduced both the
# three-component directive form and ``GOTOOLCHAIN``, but a ``local`` setting -- the
# Enterprise Linux and Alpine packaging default -- declines the switch, and Go 1.18
# dies on the directive itself with ``invalid go version '1.26.0': must match
# format 1.23``, so below this pair the module is pinned.
GOFUMPT_LATEST_FROM = (1, 26)

# The gofumpt releases with the ``go`` directive each one declares, newest first, as
# read from the module proxy: v0.11.0 asks for 1.25, v0.9.2 for 1.24, v0.8.0 for
# 1.23.0, v0.7.0 for 1.22, v0.6.0 for 1.20, v0.5.0 for 1.19 and v0.4.0 for 1.18 --
# the last release that still spells its directive with two components. Module-level
# tuples, so the request kwargs stay hashable.
GOFUMPT_PINS: tuple[tuple[str, tuple[int, int]], ...] = (
    ("v0.11.0", (1, 25)),
    ("v0.9.2", (1, 24)),
    ("v0.8.0", (1, 23)),
    ("v0.7.0", (1, 22)),
    ("v0.6.0", (1, 20)),
    ("v0.5.0", (1, 19)),
    ("v0.4.0", (1, 18)),
)

# Candidate staticcheck releases with the Go toolchain each one's own ``go.mod``
# demands, newest first: v0.6.1 declares ``go 1.23`` and imports ``go/version``
# plus a ``slices``-using ``golang.org/x/tools``, v0.5.1 declares ``go 1.22.1``,
# the v0.4.x line declares ``go 1.19`` and v0.3.3 declares ``go 1.17``. The
# newest entry a host's compiler satisfies is the newest one it can build, which
# is why no single release serves the whole fleet: Ubuntu 22.04 pools Go 1.18,
# Ubuntu 24.04 ships 1.22, Ubuntu 26.04 1.26, Enterprise Linux 1.27 and Alpine 1.27
# and 1.24. Module-level tuples, so the request kwargs stay hashable and identical in
# the prepare and apply phases.
STATICCHECK_PINS: tuple[tuple[str, tuple[int, int]], ...] = (
    ("v0.6.1", (1, 23)),
    ("v0.5.1", (1, 22)),
    ("v0.4.7", (1, 19)),
    ("v0.3.3", (1, 17)),
)


def _toolchain(version: str) -> tuple[int, int] | None:
    """The host's ``major.minor`` Go pair, or ``None`` when unparseable.

    ``version`` is the ``GoVersion`` fact's field, the toolchain version with its
    ``go`` prefix stripped (``"1.22.2"``). Only the leading pair decides, so a
    patch number or an ``rc`` tail is harmless; the empty string and a ``devel``
    build's answer have no pair to read.
    """
    parts = version.split(".")[:2]
    try:
        return (int(parts[0]), int(parts[1]))
    except (IndexError, ValueError):
        return None


def _pin_for(version: str) -> str:
    """The newest staticcheck release this host's toolchain can compile.

    Walks :data:`STATICCHECK_PINS` newest-first and returns the first release
    whose ``go.mod`` directive the host meets. An unparseable version keeps the
    newest entry -- a ``devel`` toolchain is by definition current -- and a
    compiler older than every entry takes the oldest one, which is the best
    available answer rather than a guaranteed build.
    """
    numbers = _toolchain(version)
    if numbers is None:
        return STATICCHECK_PINS[0][0]
    for pin, minimum in STATICCHECK_PINS:
        if numbers >= minimum:
            return pin
    return STATICCHECK_PINS[-1][0]


def _gofumpt_for(version: str) -> str | None:
    """The gofumpt pin this host needs, or ``None`` to leave it ``@latest``.

    A toolchain at or above :data:`GOFUMPT_LATEST_FROM` already satisfies the
    current release's directive, so nothing is pinned: the request keeps its
    unpinned half, which is the presence rule the example exists to show. An older
    one cannot follow it -- ``GOTOOLCHAIN=local`` declines the switch and a pre-1.21
    compiler cannot read the directive -- so it takes the newest entry of
    :data:`GOFUMPT_PINS` it satisfies and the oldest as the floor below that.
    An unparseable version is treated as current.
    """
    numbers = _toolchain(version)
    if numbers is None or numbers >= GOFUMPT_LATEST_FROM:
        return None
    for pin, minimum in GOFUMPT_PINS:
        if numbers >= minimum:
            return pin
    return GOFUMPT_PINS[-1][0]


def _tokens_for(version: str) -> tuple[str, str]:
    """The two ``go.packages`` tokens this host's toolchain can build.

    The staticcheck pin always, and the gofumpt half either bare (unpinned,
    ``@latest``) or pinned, decided by :func:`_gofumpt_for`. A tuple, so the
    request kwargs stay hashable and identical in both deploy phases.
    """
    gofumpt = _gofumpt_for(version)
    return (
        f"{STATICCHECK_MODULE}={_pin_for(version)}",
        GOFUMPT_MODULE if gofumpt is None else f"{GOFUMPT_MODULE}={gofumpt}",
    )


async def tool_pins(inventory: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
    """Map each inventory host to the two package tokens its toolchain builds.

    One control-side ``gather_fact`` of ``GoVersion`` -- the same read the
    sibling ``go_go_version.py`` example demonstrates -- against the toolchain
    already provisioned on each host, so the answer is the compiler the deploy's
    ``go install`` will actually use. Hosts are closed here, as every
    control-side read in these examples does, and a host that answers with no
    version at all (no ``go``, which provisioning rules out) keeps the newest
    answers rather than failing the run.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        versions = await gather_fact(hosts, go.GoVersion)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return {
        entry["host"]: _tokens_for((versions.get(entry["host"]) or {}).get("version") or "")
        for entry in inventory
    }


def make_deploy(
    pins: dict[str, tuple[str, str]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Build the eight-request deploy for this inventory's toolchain tokens.

    The mapping is resolved before the deploy runs, so the generator itself
    stays branch-free with respect to mutable facts -- the request sequence and
    its arguments are identical in the prepare and apply phases, and the two
    phases send the same commands.
    """

    def deploy(host: Host) -> Generator[OperationRequest]:
        """Install both, exercise the rules, then remove them both.

        The first request installs whatever the ``GoPackages`` listing does not
        carry yet -- the two tokens as two separate ``go install`` commands,
        since go rejects the mixed batch (issue #90); its twin carries the same
        arguments and is a no-op in the apply phase once the installs landed.
        The third checks the wildcard pin derived from the host's staticcheck
        release: prepare plans ``staticcheck@v0.6.*`` (or ``v0.3.*`` on an
        older lane), apply converges on the installed version through the
        ``fnmatch`` rule. The fourth re-asserts the unpinned tool with
        ``latest=True``: on lanes where gofumpt stayed unpinned (Go 1.26+), the
        apply phase reads ``GoLatestVersion`` and converges on the installed
        newest version; on older lanes the pinned token is skipped as a pinned
        request and no registry query is made. The fifth asserts a single-token
        string request (the operation's string shorthand) as a no-op, and the
        sixth requests no packages at all -- the operation's other honest
        no-op. The seventh removes the two tools again (``present=False``) --
        one batched shell, since ``rm -f`` has no same-module rule -- and the
        eighth is its no-op repeat, leaving the go bin directory as found so the
        shared-host example sweep is not polluted.

        No request is elevated: both commands work on the connecting user's go
        tree, and ``sudo`` would install into root's ``GOPATH`` instead.
        """
        staticcheck_token, gofumpt_token = pins[host.name]
        _, _, staticcheck_version = staticcheck_token.partition("=")
        wildcard_version = staticcheck_version.rsplit(".", 1)[0] + ".*"
        wildcard = (f"{STATICCHECK_MODULE}={wildcard_version}",)
        # On a lane whose gofumpt stays unpinned, the latest=True request asks
        # for gofumpt and the apply phase reads the registry; on an older lane
        # where gofumpt is pinned, the pinned staticcheck token still exercises
        # latest=True as the "pinned requests are never upgraded" no-op.
        latest = (
            (gofumpt_token,)
            if "=" not in gofumpt_token
            else (staticcheck_token,)
        )
        yield op(
            go.packages,
            name="Install both tools",
            packages=pins[host.name],
        )
        yield op(
            go.packages,
            name="Re-run install (no-op)",
            packages=pins[host.name],
        )
        yield op(
            go.packages,
            name="Check the wildcard pin",
            packages=wildcard,
        )
        yield op(
            go.packages,
            name="Check latest=True",
            packages=latest,
            latest=True,
        )
        yield op(
            go.packages,
            name="Re-assert one tool as a string (no-op)",
            packages=staticcheck_token,
        )
        yield op(
            go.packages,
            name="Request no packages (no-op)",
            packages=None,
        )
        yield op(
            go.packages,
            name="Remove them both",
            packages=pins[host.name],
            present=False,
        )
        yield op(
            go.packages,
            name="Re-run removal (no-op)",
            packages=pins[host.name],
            present=False,
        )

    return deploy


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example tools again -- the self-restoring cleanup.

    Removal is name-based, so the unpinned paths remove whatever binaries the
    install left behind regardless of the per-host pins. A fact-gated removal,
    so it is idempotent when the deploy already removed them and cleans up a
    partial failure.
    """
    yield op(
        go.packages,
        name="Remove the example Go tools",
        packages=(STATICCHECK_MODULE, GOFUMPT_MODULE),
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

        # The tokens per host, read off the toolchain already provisioned on
        # each host: jammy's pooled golang-go is Go 1.18, which can neither
        # compile the modern staticcheck release nor resolve the modern gofumpt
        # one, and the Enterprise Linux and Alpine builds pin
        # ``GOTOOLCHAIN=local``, so a lane older than the current gofumpt
        # directive cannot switch its way out of it either (see the module
        # docstring). Resolved here, outside the deploy, so the generator stays
        # branch-free.
        pins = await tool_pins(inventory)
        print("\n== package tokens per toolchain ==")
        for entry in inventory:
            print(f"{entry['host']}: {' '.join(pins[entry['host']])}")

        # --dry: prepare phase only. Facts are still gathered over SSH (the
        # go bin directory listing is read-only) so the plan reflects each
        # host's real pre-deployment state; no command that mutates a host is
        # sent. No request carries a ``when`` guard, so every inventory host
        # is planned.
        plans, _, _hosts = await run(inventory, make_deploy(pins), dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, make_deploy(pins))
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove any tool the deploy left behind -- a partial failure must
            # not pollute the shared hosts. A cleanup failure must not replace
            # the deploy's own error: print it and exit non-zero only when the
            # deploy itself succeeded.
            print("\n== Cleaning up the example Go tools ==")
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
        # binary surfaces as CommandNotFoundError, a CommandError subclass --
        # only the *fact* read swallows it, never the install shells). Print
        # that message -- no traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
