# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``rabbitmq`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.rabbitmq`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``rabbitmq`` role mapping (``version``, ``state``, ``enabled``, the two
   repository URL overrides and the key URLs -- the fields of
   :class:`~reemote.roles.rabbitmq.RabbitmqVars`) is bound under the bare field
   names, the call-site ``RABBITMQ_OVERRIDES`` below wins over them, and a bad
   value raises before any host is contacted.
3. Build the deploy -- ``rabbitmq(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: its ``fact`` barrier (the ``LinuxDistribution`` release
   read that derives the codename-fed repository URLs, the Erlang pin branch and
   the Ubuntu ``>= 18`` man-directory gate) and, on RedHat only, the
   ``control(files.fetch_url)`` barrier that reads the vendor signing key before
   ``dnf.key`` sit *inside* the body, not in separate ``run()`` calls.
   ``run_waves`` owns the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- the distribution read
is a ``fact`` barrier and the GPG key read is a ``control`` barrier, not
factory IO -- so ``rabbitmq(vars_set)`` is *called*, not awaited.

The call-site ``overrides`` channel
-----------------------------------

``RABBITMQ_OVERRIDES`` pins ``version="3.13.7"``, so the demonstration exercises
the *modern* branch of the upstream ``apt_pin.j2`` template (Erlang ``
1:26.2.5.9-1`` instead of the ``3.12.2`` default's ``1:25.3.2.18-1``) and the
matching ``rabbitmq-server=3.13.7-1`` apt pin / ``rabbitmq-server-3.13.7-1.el8.
noarch.rpm`` GitHub release download -- not just the stock defaults. (The
version is chosen because that revision is actually published in the vendor
``noble`` and ``jammy`` repositories; the upstream default ``3.12.2`` is no
longer there, and the next section is about the release that has no lane at
all.) Overrides and the inventory mapping both use the model's bare field names
-- there is no key prefix anywhere. Precedence is model defaults < inventory role
mapping < these overrides.

The Ubuntu lane ceiling
----------------------

The role's Debian arm always writes the two vendor ``.sources`` files, always
installs the hard-pinned ``rabbitmq-server=<version>-1``, and has no distro-archive
path, so an Ubuntu host is only servable while the vendor publishes a lane for
its release. Ubuntu 26.04 resolute has one (both ``rabbitmq-server`` and
``rabbitmq-erlang``), but the Erlang there starts at ``1:27.3.4.18``, and no
published broker version can be installed against it: the simulation
``apt-get install -s rabbitmq-server=<v>-1`` ends in
"Unable to satisfy dependencies. Reached two conflicting assignments" for
3.13.7 and for the current 4.1.8 alike, with the ``1:26.2.5.9-1`` pin staged and
without it -- the pin is inert there, because the version it names is not
published. ``rabbitmq_capable`` therefore reads each Ubuntu host's
``VERSION_CODENAME`` before the deploy and hands anything outside
:data:`RABBITMQ_VENDOR_CODENAMES` to the skip banner; because the gate runs before
``inventory`` is armed, the undo pass never sees a skipped host and no host is
left holding a half-written repository.

Installing and running
----------------------

The role renders nothing: the Erlang pin file is an f-string (the one Jinja
template upstream ships has no control flow beyond a version compare), so no
``reemote[templates]`` extra is needed. Run it with::

    uv run python examples/roles/rabbitmq.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. Between the two it runs one
extra pass on the RedHat hosts -- the Erlang pre-install the next section is
about. The dry pass is one wave deep
-- ``run_waves`` parks on the ``LinuxDistribution`` fact barrier and stops
(``barrier: LinuxDistribution -> unknown until run``), reading no further state
and applying nothing. On a *converged* rerun Ubuntu changes exactly one entry,
``Update apt cache.`` -- upstream's ``apt: update_cache=true`` task carries no
``cache_valid_time`` and reported changed on every run too (D5); everything
else no-ops by content or by the package database, and the service is already
running and enabled. A converged RedHat host changes nothing at all: the key
fetch still runs (``rpm_key`` downloaded before consulting the keyring, D6),
but the import is gated on ``RpmGpgKeys``, the download is content-idempotent,
and the install converges on the rpm database through the
``package=``/``version=`` hint even after ``/tmp`` cleaned the staged ``.rpm``.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave.

The EL10 Erlang pre-install
---------------------------

One Enterprise Linux 10 gap sits outside the role's business: EL10 ships no
``erlang`` at all -- not in BaseOS, not in AppStream, not in EPEL -- while the
broker RPM the role installs declares ``erlang >= 26.0, < 27.0``. The RedHat
arm's opening ``dnf.packages(("erlang",))`` request therefore fails on an EL10
host with ``Unable to find a match: erlang`` (GitHub issue #107, class B). The
demo answers it with a pass of its own rather than by editing the role: the
vendor's own Erlang RPM built for el10, in the 26.2 series the pinned 3.13
broker accepts, staged with ``files.download`` and installed with ``dnf.rpm``.
After it the role's erlang request reads the rpm database, reports the package
installed and emits no command, and the broker's ``rpm -i`` finds its
dependency present.

The pass is a deploy like any other, driven by ``run_waves``: it crosses the
same ``LinuxDistribution`` barrier the role does, because ``host.family`` says
``RedHat`` for EL9 and EL10 alike and only the release's major separates them.
Ubuntu hosts are stopped by the family guard before that read, and anything that
is not Enterprise Linux 10 or later -- EL9, or Fedora, which ships Erlang of its
own -- reads its release and yields nothing. The undo pass takes the vendor
package back with the others -- it installs under the same ``erlang`` name -- and
removes the staged RPM.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run tears the demo down too. The pass walks
the role's writes back in the reverse of the order it made them: the Erlang version
pin under ``/etc/apt/preferences.d``, then -- behind the same
``LinuxDistribution`` read the role opens with, through the role's own
:func:`~reemote.roles.rabbitmq.rabbitmq_plan` -- the two packages, the two deb822
repositories, and on RedHat the staged release RPMs and the imported GPG key. The
repository removals pass the plan's own URL ``signed_by`` values, which is what
takes ``/etc/apt/keyrings/erlang.asc`` and ``rabbitmq.asc`` with the ``.sources``
files they were written for.

The pin file leads the stream because it is the one artifact nameable without any
read: the drain sees a request before the barrier, and a RedHat host never had the
file, so ``files.file`` is a no-op there.

Two halves of the demo are deliberately left alone. ``/usr/share/man/man1`` is the
packaging's own directory, which the Debian arm only re-creates when a chroot-like
host has lost it -- removing it would take other packages' man pages with it. And
the service needs no request of its own: ``rabbitmq-server``'s postrm stops and
disables it, exactly as the ``nodejs`` example reasons.
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    Shell,
    StageItem,
    apt,
    dnf,
    fact,
    files,
    gather_action,
    op,
    resolve_vars,
    run_waves,
    server,
    validate_inventory,
)
from reemote.roles import RabbitmqVars, rabbitmq
from reemote.roles.rabbitmq import (
    PIN_PATH,
    RABBITMQ_KEY_ID,
    TARGET_FAMILIES,
    rabbitmq_plan,
)

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# The version pins the modern-Erlang branch of the upstream template, so the
# demonstration covers the derived pin file, the apt spec and the release RPM
# URL -- not just the stock 3.12.2 defaults. Overrides use the model's bare
# field names -- the same names the inventory's ``rabbitmq`` role mapping uses
# -- and win over it for every host.
RABBITMQ_OVERRIDES = {
    "version": "3.13.7",
}

# What the role installs, by bare name: its apt task spells the
# RabbitMQ package as ``plan.apt_spec`` (``rabbitmq-server=<v>-1``), but a
# removal wants the name -- the version pin is not needed to take it out.
ERLANG_PACKAGE = "erlang"
RABBITMQ_PACKAGE = "rabbitmq-server"

# The EL10 pre-install: the vendor Erlang RPM built for el10, in the 26.2 series
# the broker version above declares as its dependency (``erlang >= 26.0,
# < 27.0``). EL10 carries no ``erlang`` package of its own, so the role's RedHat
# erlang install has nothing to resolve there; installing this instead leaves the
# name in the rpm database, which is what that request then reads. The build is
# the ``x86_64`` one, the architecture of the demo fleet, and the names below
# spell the one artifact: its filename, the release URL, the staged path and the
# version the ``dnf.rpm`` convergence hint reads back.
ERLANG_VENDOR_RPM = "erlang-26.2.5.21-1.el10.x86_64.rpm"
ERLANG_VENDOR_URL = (
    "https://github.com/rabbitmq/erlang-rpm/releases/download/v26.2.5.21"
    f"/{ERLANG_VENDOR_RPM}"
)
ERLANG_VENDOR_RPM_PATH = f"/tmp/{ERLANG_VENDOR_RPM}"
ERLANG_VENDOR_RPM_VERSION = "26.2.5.21-1.el10"

#: The first Enterprise Linux release with no ``erlang`` package to install.
ERLANG_VENDOR_MIN_MAJOR = 10

#: The Ubuntu releases whose vendor lane can satisfy the pinned broker. The
#: Erlang the broker's ``Depends`` wants (``>= 1:26.0``, ``< 1:28.0`` for the
#: 4.1 series) is published on jammy and noble -- including the exact
#: ``1:26.2.5.9-1`` the role's ``apt_pin.j2`` pins -- but resolute's lane starts
#: at ``1:27.3.4.18`` and apt will not place it (see the module docstring).
RABBITMQ_VENDOR_CODENAMES = frozenset({"jammy", "noble"})

#: The shell command the capability gate runs on each Ubuntu host to learn its
#: codename. Sourcing ``/etc/os-release`` is the standard idiom; the variable
#: is already set and the echo prints it.
RABBITMQ_CODENAME_PROBE = '. /etc/os-release && echo "$VERSION_CODENAME"'


async def rabbitmq_capable(
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """The entries the role can serve, Ubuntu hosts on a published lane only.

    RedHat and the other families pass through untouched: the RedHat arm
    downloads a release RPM that exists for every supported Enterprise Linux, and
    a host outside ``TARGET_FAMILIES`` emits nothing at all behind the role's own
    family guard. Only an Ubuntu host on a release with no installable vendor
    lane is dropped. Returns ``None`` when the inventory holds no Ubuntu host
    (nothing to gate); otherwise the capable subset -- which the undo pass runs
    over too, since the caller arms ``inventory`` with it.
    """
    ubuntu = [e for e in entries if e.get("family") == "Ubuntu"]
    if not ubuntu:
        return None
    blocked: set[str] = set()
    hosts = [Host.from_inventory(e) for e in ubuntu]
    try:
        results = await gather_action(hosts, Shell, command=RABBITMQ_CODENAME_PROBE)
    finally:
        await asyncio.gather(*(h.aclose() for h in hosts))
    for e in ubuntu:
        result = results[e["host"]]
        stdout = (result["stdout"] if result else "").strip()
        # A missing probe result (host unreachable) is kept so the deploy
        # surfaces the real connection error.
        if result and stdout not in RABBITMQ_VENDOR_CODENAMES:
            blocked.add(e["host"])
    return [e for e in entries if e["host"] not in blocked]


# The variables the undo runs on: this demo's version pin, so the plan it
# resolves names the same staged RPM the deploy downloaded.
_UNDO_VARS = RabbitmqVars(**RABBITMQ_OVERRIDES)


def needs_vendor_erlang(info: dict[str, Any]) -> bool:
    """Whether a RedHat host's release ships no ``erlang`` to install.

    The same Enterprise Linux major read that separates Redis from Valkey: EL9
    and below resolve ``erlang`` from the distro archives, EL10 does not. Fedora
    is RedHat-family too but carries its own Erlang build, and its version
    numbering would read as a very late Enterprise Linux, so it is named out --
    ``meta/main.yml`` lists it. Any other release that will not read as a number
    is left alone: the role's own request then reports whatever that host's
    repositories say.
    """
    if str(info.get("name")) == "Fedora":
        return False
    try:
        return int(info.get("major")) >= ERLANG_VENDOR_MIN_MAJOR
    except (TypeError, ValueError):
        return False


def preinstall_erlang(host: Host) -> Generator[StageItem, Any]:
    """Stage and install the vendor Erlang RPM an EL10 host has no package for.

    The role is untouched: its RedHat arm opens with
    ``dnf.packages(("erlang",))``, which is the request EL10 cannot satisfy. Run
    this pass first and that request converges on the rpm database instead, so
    the stream the role builds is the same one it builds on EL9.

    The release read is a ``fact`` barrier, which is why the pass is a deploy of
    its own rather than two requests inlined here: only the driver may branch a
    stream on a fact, and ``host.family`` alone cannot tell EL9 from EL10.
    """
    if host.family != "RedHat":
        return
    distribution = yield fact(server.LinuxDistribution)
    if not needs_vendor_erlang(distribution):
        return
    yield op(
        files.download,
        name="Download the Erlang RPM.",
        url=ERLANG_VENDOR_URL,
        dest=ERLANG_VENDOR_RPM_PATH,
        mode="0644",
        sudo=True,
    )
    yield op(
        dnf.rpm,
        name="Install Erlang from the vendor RPM.",
        src=ERLANG_VENDOR_RPM_PATH,
        package=ERLANG_PACKAGE,
        version=ERLANG_VENDOR_RPM_VERSION,
        sudo=True,
    )


async def preinstall_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the Erlang pre-install over the RedHat entries the role will serve."""
    entries = [entry for entry in inventory if entry.get("family") == "RedHat"]
    if not entries:
        return
    report, _hosts = await run_waves(entries, preinstall_erlang)
    print("\n== Erlang pre-install pass (RedHat hosts) ==")
    print(report.tree())


def undo_rabbitmq(host: Host) -> Generator[StageItem, Any]:
    """Take the pin, the packages, the repos, the RPM and the key back.

    The static pin removal leads, then the distribution barrier feeds
    ``rabbitmq_plan`` -- the same call the body makes, so the undo names the
    artifacts the deploy actually wrote rather than guessing them here.
    """
    if host.family not in TARGET_FAMILIES:
        return
    yield op(
        files.file,
        name="Remove the Erlang version pin.",
        path=PIN_PATH,
        present=False,
        sudo=True,
    )
    distribution = yield fact(server.LinuxDistribution)
    plan = rabbitmq_plan(_UNDO_VARS, distribution, host.family)
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Remove RabbitMQ and Erlang.",
            packages=(RABBITMQ_PACKAGE, ERLANG_PACKAGE),
            present=False,
            purge=True,
            sudo=True,
        )
        yield op(
            apt.sources_file,
            name="Remove the RabbitMQ repository.",
            filename="rabbitmq",
            signed_by=plan.rabbitmq_keyring_url,
            present=False,
            sudo=True,
        )
        yield op(
            apt.sources_file,
            name="Remove the Erlang repository.",
            filename="erlang",
            signed_by=plan.erlang_keyring_url,
            present=False,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Remove RabbitMQ and Erlang.",
            packages=(plan.rpm_package, ERLANG_PACKAGE),
            present=False,
            sudo=True,
        )
        yield op(
            files.file,
            name="Remove the staged RabbitMQ RPM.",
            path=plan.rpm_path,
            present=False,
            sudo=True,
        )
        if needs_vendor_erlang(distribution):
            # The vendor package itself went with the request above -- it
            # installs under the same ``erlang`` name. This is the artifact the
            # pre-install pass staged to get it there.
            yield op(
                files.file,
                name="Remove the staged Erlang RPM.",
                path=ERLANG_VENDOR_RPM_PATH,
                present=False,
                sudo=True,
            )
        yield op(
            dnf.key,
            name="Remove the RabbitMQ signing key.",
            keyid=RABBITMQ_KEY_ID,
            present=False,
            sudo=True,
        )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the two families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run_waves(entries, undo_rabbitmq)
    print("\n== Undo pass: packages, repos, keyring, pin and RPMs removed ==")


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo finally
    # below: while it is still ``None`` no host was contacted, so there is
    # nothing to hand back. ``demo_ok`` distinguishes the two ways the program
    # can fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Capability gate (issue #120 section 3): the vendor publishes no
        # installable broker for Ubuntu 26.04 resolute, so such a host is handed
        # back before anything is written. Re-arming ``inventory`` here is what
        # keeps the undo ``finally`` below from tearing down a repository this
        # run never added.
        capable = await rabbitmq_capable(inventory)
        if capable is not None:
            served = {entry["host"] for entry in capable}
            skipped = ", ".join(
                entry["host"] for entry in inventory if entry["host"] not in served
            )
            if skipped:
                print(f"\n== Skipped (no vendor lane for the release): {skipped} ==")
            inventory = capable

        # Resolve the role's variables before any host is contacted: the
        # inventory's rabbitmq role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            RabbitmqVars, "rabbitmq", inventory, overrides=RABBITMQ_OVERRIDES
        )
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = rabbitmq(vars_set)

        # Dry preview: one wave deep. The run parks on the LinuxDistribution
        # fact barrier (the first item the body yields) and stops, reading no
        # further state and applying nothing. run_waves owns the hosts and
        # closes them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # The EL10 gap, handed back to the host's own package manager: an Erlang
        # RPM staged and installed before the deploy, so the role's RedHat
        # erlang wave finds the name installed and no-ops. On EL9 and on an
        # Ubuntu-only fleet the pass reads and plans nothing.
        await preinstall_demo(inventory)

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- the release read, then on Ubuntu the man gate, the two
        # deb822 repos and their keyrings, the Erlang pin, the cache refresh
        # and the packages; on RedHat the erlang install, the control-side key
        # fetch and import, the staged release RPM and its install. The
        # service state closes the stream on both families.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        demo_ok = True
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
    except (ValueError, TypeError) as exc:
        # A rejected role variable (pydantic's ValidationError is a ValueError)
        # or the role body's own hard error: a version that is not dotted
        # digits, a Debian host whose gathered release carries no
        # VERSION_CODENAME for the repository URLs, or a host declared into the
        # RedHat family whose gathered distribution says otherwise. Each is
        # raised before the requests it gates are built, so nothing is
        # half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded vendor repository or broker package on an otherwise clean
        # run must fail the program.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
