# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``elasticsearch_curator`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.elasticsearch_curator`; this script is the runnable artifact
-- a plain ``main()`` that does what every reemote program does, with no shared
runner and no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``elasticsearch_curator`` role mapping (``version``, ``hosts``,
   ``http_auth``, ``config_directory``, ``cron_jobs``, ``pip_package``,
   ``pip_executable``, ``pip_extra_args`` and the rest of the
   :class:`~reemote.roles.elasticsearch_curator.ElasticsearchCuratorVars`
   fields) is bound under the bare field names -- Ansible's
   ``elasticsearch_curator_http_auth`` is ``http_auth`` here -- and a bad value
   raises before any host is contacted.
3. Build the deploy -- ``elasticsearch_curator(vars_set)`` is the role's whole
   task list, one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver a role needs: the Ubuntu 20.04 ``python3-wheel`` gate is
   a ``fact(LinuxDistribution)`` barrier and the ``~/.curator`` expansion is a
   ``fact(server.Home)`` barrier, both *inside* the body rather than in a
   gather-then-run split. ``run_waves`` owns the host connections and closes
   them itself.

The composed ``repo_epel`` prerequisite
-------------------------------------

The RedHat branch is upstream's single ``yum`` task, which carries
``enablerepo: epel`` (deviation D6). On a host that has never had the
repository ``dnf`` answers ``Error: Unknown repo: 'epel'`` and the whole deploy
fails, so this program does what the upstream README tells its operator to do
first -- compose the shipped :mod:`~reemote.roles.repo_epel` role ahead of the
curator role and let it install the repo: ``repo_epel(epel_vars)`` is a
``Deploy`` like any other, so ``yield from scoped("epel", ...)(host)`` embeds
its waves before the curator's, under an ``epel`` label in the wave tree.

The composition is guarded by ``is_redhat``, reading the static inventory entry
(the same rule a ``when`` predicate follows, so both deploy phases take the
same branch): ``repo_epel`` *raises* for a distribution outside its family
rather than returning empty, so the ``ubuntu`` host must not reach it. With
this repo's own ``inventory.json`` the ``epel`` scope therefore appears for
``web1``/``web2`` only, and the ``alpine`` host -- outside the curator role's
own family guard too -- contributes no wave at all.

The ``pip_extra_args`` prerequisite
-----------------------------------

The Ubuntu branch hits the other host-side precondition: ``python3-pip`` installs
``elasticsearch-curator`` into the *system* interpreter (deviation D8), and that
interpreter already carries a distribution-owned ``PyYAML`` which the curator's
own dependency range conflicts with. pip then aborts with ``Cannot uninstall
PyYAML 6.0.1, RECORD file not found. Hint: The package was installed by
debian`` -- a distro package pip has no manifest to remove. ``CURATOR_OVERRIDES``
therefore pass ``--ignore-installed``, the one argument that resolves the
conflict on both families' pip (and, unlike ``--break-system-packages``, one
Enterprise Linux's pip knows). A PEP 668 host needs a *different* answer -- the
marker refuses the install before pip ever reaches that conflict -- and this
program does not invent one for somebody else's hosts: it declines them. See the
channel gate below.

The PEP 668 channel gate
------------------------

An externally managed interpreter (PEP 668: Ubuntu 23.04+, Debian 12+) refuses
``pip install`` into the system site-packages, and the role is faithful to
upstream in installing into exactly that interpreter (deviation D8). The two
levers the role documents -- a virtualenv's ``pip_executable``, or
``--break-system-packages`` in ``pip_extra_args`` -- each change what a real
deployment ends up with, so the demo picks neither silently:
:func:`curator_supported` asks every target-family host's own interpreter whether
its stdlib carries the ``EXTERNALLY-MANAGED`` marker and drops the hosts that do
-- unless the entry's ``elasticsearch_curator`` mapping or the call-site
overrides supply a channel for them -- naming them in a
``== Skipped (PEP 668, no pip channel): ... ==`` line. The channel test reads
the same two inputs in the same precedence ``resolve_vars`` applies, so a site
that has set one keeps its host in the run; and a host the probe cannot answer
for is *kept*, because a decline should rest on evidence rather than on a
missing fact. Dropping the host happens before the deploy is built, so it emits
no wave, no request and no error -- the same shape the ``daemonize`` example's
capability gate has.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

Installing and running
----------------------

The role renders ``curator.yml`` with Jinja2 and PyYAML, which reemote does not
ship: install the ``reemote[templates]`` extra (or run inside this repo, whose
``dev`` group declares both). Run it with::

    uv run python examples/roles/elasticsearch_curator.py

The target needs a pip the role can drive. Upstream installs into the system
interpreter, and the role is faithful to that (deviation D8), so on a PEP 668
host (Ubuntu 23.04+, Debian 12+) the system pip refuses an unmanaged install
exactly as the play would: give ``pip_executable`` a virtualenv's pip, or
``pip_extra_args`` ``--break-system-packages``, in the inventory's
``elasticsearch_curator`` mapping to install there anyway. This example supplies
neither, so it declines the hosts that carry the marker (see the channel gate
above) instead of failing them; a host with no marker -- Ubuntu 22.04 and the
Enterprise Linux images here -- runs the whole demo. Note that
``pip_extra_args`` reaches only the ``elasticsearch-curator`` install, because
upstream's dependency task passes no ``extra_args``.

The call-site overrides channel
-------------------------------

``CURATOR_OVERRIDES`` below configures two cluster endpoints instead of the
default single one, so the rendered ``curator.yml`` visibly carries the
template's own flow-style list (deviation D9) rather than the packaged default,
and passes the one pip argument the demo hosts need (see the two prerequisite
sections above). Overrides use the model's bare field names and win over the
inventory's ``elasticsearch_curator`` mapping for every host. Everything else
stays default: the unpinned ``elasticsearch-curator`` install plus ``argparse``,
the ``~/.curator`` directory at ``0755``, both files at ``0644``, and the single
nightly cron entry the role ships (``minute: 0``, ``hour: 1``).

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- the two reads are
per-host barriers, not factory IO -- so ``elasticsearch_curator(vars_set)`` is
*called*, not awaited.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep:
the role's first item is the distribution read that gates the wheel request, so
it parks there (``barrier: distribution -> unknown until run``) and applies
nothing. A converged rerun is the honest preview: run the whole program a second
time and every request reports no change -- the curator package is installed, the
directory and both files match byte for byte at their modes, and the cron entry
is already in the elevated account's table. The one exception is the role's own
``argparse`` task (deviation D8): ``pip freeze``, which is what the
``PipPackages`` fact reads, does not list that backport even once it is
installed, so that request re-runs on every pass -- verified live on Ubuntu
24.04.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host (the
Ansible role has no Alpine branch) returns before its first ``yield`` and
appears in no wave.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands Curator back too. The role has
no removal variable at all -- ``state`` appears only inside each ``cron_jobs``
entry -- so the pass is explicit, and its order is the one thing worth
explaining.

Everything that needs no host read comes first, which is also the order that
keeps the host consistent at every point of the pass. The cron entry leads the
requests:
``crontab.crontab`` keys it by its ``cron_name`` marker, so the entry can be
named without knowing where its config files live, and removing it before the
binary means no schedule is ever left calling a deleted ``/usr/local/bin/curator``.
After it comes one tolerant probe -- the ``server.Which`` barrier, which asks
whether the pip executable this pass would run exists at all, so an aborted
deploy (one that never reached a host's setup wave, or one whose distro pip has
since been removed) hands back nothing pip-related there rather than raising
``command not found`` from inside the teardown and turning one fault host into
two -- then the two pip distributions: the ``elasticsearch-curator`` install and
the ``argparse`` dependency the role installed next to it, through the same
executable the install used, derived from ``pip_package`` exactly as the role
derives it, and only on the hosts the probe found that executable on. Finally, on
RedHat, the composed ``repo_epel`` prerequisite: the release package and the GPG
keys, the same pair the ``munin_node`` example hands back.

The configuration files come last because they cannot come earlier: the default
``config_directory`` is ``~/.curator``, and the ``~`` belongs to the account
``sudo`` elevates to, which is a host read. So the ``server.Home`` barrier sits
after the requests above, and the pass closes with the two files and the
directory that held them -- the role's ``resolve_directory`` does the expansion,
so an absolute ``config_directory`` override is honored instead of assumed away.

Two keeps, both deliberate. ``python3-pip`` and the Ubuntu 20.04
``python3-wheel`` are the shared toolchain every other pip example in this corpus
installs and none of them removes. And the pass never touches a host's pip
metadata beyond the two distributions it names: Curator's own dependency tree is
what pip's uninstall resolves, not something the demo recorded.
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
    crontab,
    dnf,
    fact,
    files,
    gather_action,
    op,
    pip,
    resolve_vars,
    run_waves,
    scoped,
    server,
    validate_inventory,
)
from reemote.roles import (
    ElasticsearchCuratorVars,
    EpelVars,
    elasticsearch_curator,
    repo_epel,
)
from reemote.roles.elasticsearch_curator import (
    ACTION_FILE,
    ARGPARSE_PACKAGE,
    CURATOR_FILE,
    CURATOR_PACKAGE,
    TARGET_FAMILIES,
    derive_executable,
    elevated_user,
    resolve_directory,
)
from reemote.roles.repo_epel import EPEL_KEY_IDS

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# Two endpoints make the rendered ``hosts:`` line the template's own flow-style
# list instead of the default's single entry, which is what the offline suite
# pins byte for byte (deviation D9). Overrides use the model's bare field names
# -- the same names the inventory's ``elasticsearch_curator`` role mapping uses
# -- and win over it for every host.
CURATOR_OVERRIDES = {
    "hosts": ("localhost:9200", "search.example.com:9200"),
    "pip_extra_args": "--ignore-installed",
}


def is_redhat(host: Host) -> bool:
    """Whether the host belongs to the ``"RedHat"`` family.

    Reads only the static inventory entry (``host.family``), never a fact, so
    the composed prerequisite and the ``when`` guards on its requests take the
    same branch in the prepare and apply phases.
    """
    return host.family == "RedHat"


#: The ``pip`` argument that crosses PEP 668 on a distribution whose pip knows
#: the flag -- one of the two channels the role documents, the other being an
#: explicit ``pip_executable`` pointing at a virtualenv's pip.
BREAK_SYSTEM_PACKAGES = "--break-system-packages"

#: Shell the channel gate runs on every host in the role's two families: exit 0
#: when the interpreter's own stdlib carries the PEP 668 ``EXTERNALLY-MANAGED``
#: marker -- the state in which a bare ``pip install`` into it is refused -- and
#: exit 1 when it does not. The path comes from ``sysconfig`` rather than a glob
#: because Enterprise Linux keeps its stdlib under ``/usr/lib64``, where a
#: ``/usr/lib`` glob finds no marker even once one is installed. The probe is
#: unprivileged, and a host with no ``python3`` fails it; the gate reads that as
#: "no evidence to decline", not as "externally managed".
PEP668_PROBE = (
    'python3 -c "import os, sysconfig; '
    "raise SystemExit(0 if os.path.exists(os.path.join("
    "sysconfig.get_path('stdlib'), 'EXTERNALLY-MANAGED')) else 1)"
    '"'
)


def pip_channel_is_open(entry: dict[str, Any]) -> bool:
    """Whether one inventory entry already supplies a pip channel for itself.

    The two the role documents: an explicit ``pip_executable``, or
    :data:`BREAK_SYSTEM_PACKAGES` in ``pip_extra_args``. The entry's
    ``elasticsearch_curator`` mapping is read directly and overlaid with the
    call-site ``CURATOR_OVERRIDES`` in the precedence
    :func:`~reemote.rolevars.resolve_vars` applies, because the gate runs before
    the variables are.
    """
    merged = {**(entry.get("elasticsearch_curator") or {}), **CURATOR_OVERRIDES}
    extra_args = merged.get("pip_extra_args") or ""
    return bool(merged.get("pip_executable")) or BREAK_SYSTEM_PACKAGES in extra_args


async def curator_supported(
    entries: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Entries this demo can install on, plus the host names it declines.

    Only the ``TARGET_FAMILIES`` entries are probed -- the role's family guard
    never serves the others, so they are neither declined nor contacted. An entry
    is declined when its interpreter carries the PEP 668 marker *and*
    :func:`pip_channel_is_open` answers no for it; everything else is handed back
    untouched and in order. The hosts this read builds are closed before it
    returns: a pre-run read must not leave an idle SSH session behind.
    """
    targets = [entry for entry in entries if entry.get("family") in TARGET_FAMILIES]
    if not targets:
        return entries, []
    hosts = [Host.from_inventory(entry) for entry in targets]
    try:
        results = await gather_action(hosts, Shell, command=PEP668_PROBE)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    declined = [
        entry["host"]
        for entry in targets
        if not pip_channel_is_open(entry)
        and (results.get(entry["host"]) or {}).get("exit_status") == 0
    ]
    return [entry for entry in entries if entry["host"] not in declined], declined


# The variables the undo runs on: the demo's overrides re-validated
# by the model, so the cron schedule, the config directory and the pip
# executable this pass names are the ones the deploy applied.
_UNDO_VARS = ElasticsearchCuratorVars(**CURATOR_OVERRIDES)


def undo_elasticsearch_curator(host: Host) -> Generator[StageItem, Any]:
    """Drop the cron entry, the two distributions, then the files.

    Two barriers, both deliberately late: the ``server.Which`` read that gates
    the pip removal on the executable actually being there, and the ``Home``
    read the files need. Every request that can be planned without a host read
    runs ahead of the first one, so a converged host still hands everything
    back in the first wave.
    """
    if host.family not in TARGET_FAMILIES:
        return
    pip_command = _UNDO_VARS.pip_executable or derive_executable(_UNDO_VARS.pip_package)
    for job in _UNDO_VARS.cron_jobs:
        yield op(
            crontab.crontab,
            name=f"Remove the Curator cron entry ({job.name}).",
            command=job.job,
            cron_name=job.name,
            present=False,
            sudo=True,
        )
    # The tool-presence barrier (issue #135 problem 16): the pass drives the same
    # executable the install used, and a host that never received it -- because
    # the demo aborted on another host ahead of its own setup wave, or because
    # the distro package has since been removed -- has no ``pip3`` to run. Ask
    # first, so the teardown reports "no pip to hand back" instead of raising
    # ``command not found`` and turning one fault host into two. It sits after
    # the cron entry, which needs no read to name its marker.
    has_pip = yield fact(server.Which, pip_command)
    if has_pip:
        yield op(
            pip.packages,
            name="Remove Curator and its argparse dependency.",
            packages=(CURATOR_PACKAGE, ARGPARSE_PACKAGE),
            pip=pip_command,
            present=False,
            sudo=True,
        )
    if host.family == "RedHat":
        yield op(
            dnf.packages,
            name="Remove the EPEL release package.",
            packages=("epel-release",),
            present=False,
            sudo=True,
        )
        for key_id in EPEL_KEY_IDS.values():
            yield op(
                dnf.key,
                name=f"Remove the EPEL GPG key ({key_id}).",
                keyid=key_id,
                present=False,
                sudo=True,
            )
    # ``~/.curator`` is the elevated account's home, which is a host read --
    # the same barrier the role's own configure wave waits for.
    home = yield fact(server.Home, user=elevated_user(host))
    directory = resolve_directory(_UNDO_VARS.config_directory, home)
    for file_name in (CURATOR_FILE, ACTION_FILE):
        yield op(
            files.file,
            name=f"Remove {file_name}.",
            path=f"{directory}/{file_name}",
            present=False,
            sudo=True,
        )
    yield op(
        files.directory,
        name="Remove the Curator configuration directory.",
        path=directory,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the two families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run_waves(entries, undo_elasticsearch_curator)
    print("\n== Undo pass: Curator, its files, its cron entry and EPEL removed ==")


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

        # The channel gate: a PEP 668 host this program was given no channel for
        # is declined before the deploy is built, naming the host instead of
        # carrying its refused install into the undo pass (see the docstring).
        # ``inventory`` takes the filtered list, so the undo finally below hands
        # back exactly the hosts the deploy served.
        inventory, declined = await curator_supported(inventory)
        if declined:
            print(
                "\n== Skipped (PEP 668, no pip channel): " + ", ".join(declined) + " =="
            )
        if not any(entry.get("family") in TARGET_FAMILIES for entry in inventory):
            print(
                "\n== Skipped: every Ubuntu and RedHat host in this inventory is a "
                "PEP 668 host with no pip channel =="
            )
            return

        # Resolve the role's variables before any host is contacted: the
        # inventory's elasticsearch_curator role mapping, overlaid with the
        # call-site overrides. A rejected value -- an empty ``hosts`` entry, an
        # empty ``config_directory``, a key that names no field -- raises here,
        # not mid-run.
        vars_set = resolve_vars(
            ElasticsearchCuratorVars,
            "elasticsearch_curator",
            inventory,
            overrides=CURATOR_OVERRIDES,
        )
        # The prerequisite role's variables: the stock ``/etc/yum.repos.d/
        # epel.repo``, no repo_disable, the version-derived URL and key. Nothing
        # needs overriding -- the curator role only needs the repo to exist.
        epel_vars = resolve_vars(EpelVars, "epel", inventory)

        # One per-host generator that embeds both role factories. EPEL first and
        # only on RHEL-family hosts -- repo_epel raises elsewhere -- then the
        # curator role, whose RedHat branch needs that repo to resolve
        # ``python3-pip``. The scope labels put the role in front of each line
        # of the wave tree.
        def deploy(host: Host):
            if is_redhat(host):
                yield from scoped("epel", repo_epel(epel_vars))(host)
            yield from scoped("curator", elasticsearch_curator(vars_set))(host)

        # Dry preview: one wave deep. The composed body parks on the
        # distribution read that gates the wheel request (and, on RedHat, on
        # repo_epel's own distribution read ahead of it), reading no further
        # state and applying no request. run_waves owns the hosts it
        # materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: (on RedHat) the EPEL repository wave and its key read, then
        # the setup and pip wave (the gated wheel install, the distribution's
        # pip package, then the two pip installs), the home read that closes it,
        # and the configuration wave -- the directory, both rendered files with
        # their mode companions, and one cron entry per configured job.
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
        # A rejected role variable (pydantic's ValidationError and a RoleVarsError
        # for an unknown key in the mapping are both a ValueError), or the role
        # body's own hard error: a ``~`` config_directory for an account whose
        # home directory cannot be resolved on the target. Each is raised before
        # the configuration wave is built, so nothing is half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including a
        # pip install that exited non-zero, which is how a PEP 668 host rejects
        # the unmanaged install. Print that message -- no traceback -- and exit
        # non-zero so the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded Curator install leaves a cron entry calling a binary this
        # pass deleted.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
