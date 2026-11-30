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
Enterprise Linux's pip knows). A PEP 668 host still needs the third channel the
role documents: see the pip note under "Installing and running".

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
``elasticsearch_curator`` mapping to install there anyway. Note that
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
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    scoped,
    validate_inventory,
)
from reemote.roles import (
    ElasticsearchCuratorVars,
    EpelVars,
    elasticsearch_curator,
    repo_epel,
)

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


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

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


if __name__ == "__main__":
    asyncio.run(main())
