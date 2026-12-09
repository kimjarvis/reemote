# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create and remove a virtualenv with the ``virtualenv`` tool.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the target hosts from ``inventory.json`` in the current working directory -- an
   inventory is just a list of dictionaries, each holding a host's name plus its SSH
   ``connection`` information (address, username and client key), which is exactly what
   JSON expresses -- and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` naming the offending entry before any
   host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens an
asyncssh connection from its ``connection`` data, gathers facts and runs commands for
real, and ``run`` closes those connections when it finishes. The inventory is read from
``inventory.json`` in the current working directory; edit it there to target your
machines.

``pip.virtualenv`` is reemote's port of the baseline's ``pip.virtualenv``:
it creates, reconciles or removes a virtualenv through the standalone
``virtualenv`` tool -- ``virtualenv -p python3 <path>`` here, since
``python="python3"`` names the base interpreter (the tool takes it as
``-p``; the stdlib sibling ``pip.venv`` runs ``<python> -m venv``
instead). The two operations share one reconciliation: idempotence reads a
private guarded probe of the virtualenv's *own* interpreter, so a missing
tree yields the create, an existing tree matching the requested
interpreter at ``major.minor`` is converged, and a mismatch yields a
remove-then-create pair -- the deliberate step beyond the baseline's
existence-only check, which makes a later ``python=`` change a silent
no-op (upstream bug #2028). ``site_packages=True`` and
``always_copy=True`` would render the tool's ``--system-site-packages``
and ``--always-copy`` flags.

The script yields the *same* create request twice and the *same* removal
request twice to show that idempotence across the two phases: the prepare
phase plans both halves of each pair as changes (nothing is sent yet),
while the apply phase runs the first and reports the second as a no-op,
because the fresh per-step fact cache re-reads the probe against the
updated state. Creating and then removing the same path makes the example
*self-restoring*: it leaves the host as it found it, which matters because
``run_examples.py`` sweeps every example over the same shared hosts.

No request here needs ``sudo``: the path is the SSH user's own writable
``/tmp/reemote-pip-virtualenv-example`` tree, so the create, the probe
reads and the ``rm -rf`` removal all run unprivileged on every family
(creating under a root-owned parent would be the case for flagging the
request ``sudo=True``, or ``doas=True`` on Alpine).

No request carries a ``when`` guard: the deploy runs on every host the shared
``inventory.json`` holds -- the Alpine host, both RedHat hosts and the Ubuntu
one -- because the ``virtualenv`` command is spelled the same way on all three
families and the tree it writes belongs to the SSH user. Plan and log
therefore show four lines per host instead of a ``[skipped: when guard ...]``
one.

The tool itself is the prerequisite, and each family ships it under its own
name: Ubuntu has ``python3-virtualenv`` in the deb suite, Enterprise Linux has
the same name in EPEL (whose build needs ``python3-wheel-wheel`` from the
configured-but-disabled ``crb`` repo, so the request enables that repo
additively), and Alpine calls the apk ``py3-virtualenv`` -- plus ``py3-packaging``,
which that apk imports but does not declare, so the one-name tuple installs an
unrunnable binary (see the note on :data:`ALPINE_VIRTUALENV_PACKAGES`). So
``main`` first
drives its own idempotent prerequisite deploy -- one ``*.packages`` request,
picked per family from the host's static ``family`` inside the deploy body
(the same shape the sibling ``provision_pip.py`` uses for the stdlib wheel),
elevated with ``sudo`` on Ubuntu/RedHat and ``doas`` on the sudo-less Alpine
host -- before the deploy below reads any facts. A host still without the
binary fails the create with a plain ``CommandNotFoundError`` at apply.

Run it with::

    uv run python examples/modules/pip/pip_virtualenv.py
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
    apk,
    apt,
    dnf,
    format_log,
    format_plan,
    op,
    pip,
    run,
    validate_inventory,
)

# The example virtualenv: its own /tmp path, so it never disturbs the
# shared venv the sibling ``provision_pip.py`` maintains for the package
# example. A module-level string, so the request kwargs stay hashable and
# identical in the prepare and apply phases.
VENV_PATH = "/tmp/reemote-pip-virtualenv-example"

# The base interpreter to reconcile against: naming one is what activates
# the interpreter check -- the probe's answer for the existing tree is
# compared with this interpreter's own version at major.minor. The tool
# takes it as ``-p``.
PYTHON = "python3"

# The package that ships the ``virtualenv`` binary on Ubuntu. A module-level
# tuple, so the prerequisite request's kwargs stay hashable.
UBUNTU_VIRTUALENV_PACKAGES = ("python3-virtualenv",)

# The Enterprise Linux name -- the same spelling, carried by EPEL. Its build
# requires ``python3-wheel-wheel``, which lives in the ``crb`` repo that EL
# configures but leaves disabled, so the request enables that repo additively.
# EPEL itself is not defined on a bare EL9/EL10 host, so a leading
# ``epel-release`` install supplies the repository before the tool is asked for.
REDHAT_VIRTUALENV_PACKAGES = ("python3-virtualenv",)
REDHAT_VIRTUALENV_REPOS = ("crb",)
REDHAT_EPEL_PACKAGES = ("epel-release",)

# The Alpine apk that owns ``/usr/bin/virtualenv`` -- the ``py3-`` name the
# distro gives Python 3 site packages, not the deb/RPM spelling.
# ``py3-packaging`` joins the tuple as a workaround for an upstream apk bug:
# py3-virtualenv 21.14.13 imports ``packaging.specifiers`` while seeding wheels
# but declares only platformdirs/distlib/filelock/python-discovery, so the tool
# dies with ``ModuleNotFoundError: No module named 'packaging'`` on the first
# create. Measured identical on Alpine 3.25.0 (Python 3.14) and 3.22.8 (3.12);
# once the apk grows the dependency, the second name can be dropped again.
ALPINE_VIRTUALENV_PACKAGES = ("py3-virtualenv", "py3-packaging")


def install_virtualenv(host: Host) -> Generator[OperationRequest]:
    """Install the ``virtualenv`` tool with the family's own package manager.

    One request per host (two on RedHat), chosen from the host's static
    ``family`` -- ``apt.packages`` (``python3-virtualenv``, ``sudo=True``) on
    Ubuntu, and ``apk.packages`` (``py3-virtualenv`` and its undeclared
    ``py3-packaging`` import under ``doas=True``, since that host ships no
    ``sudo``) on Alpine. On RedHat the tool is the EPEL
    ``python3-virtualenv`` RPM, so the deploy first yields a ``dnf.packages``
    request for ``epel-release`` (EPEL is undefined on a bare EL9/EL10 host) and
    only then the tool itself, with the ``crb`` repo enabled additively through
    ``enable_repos`` for its ``python3-wheel-wheel`` build dependency; the
    separate requests let the second ``dnf`` run read the repository file the
    first installed. Reading ``host.family`` is inventory data, never a mutable
    fact, so the branch yields the same requests in both deploy phases and the
    determinism guard holds. Each manager is idempotent on its own
    installed-packages fact, so a host that already has the tool plans no change.
    Installing writes system state, hence the escalation flag on every branch.
    """
    if host.family == "Alpine":
        yield op(
            apk.packages,
            name="Install py3-virtualenv",
            packages=ALPINE_VIRTUALENV_PACKAGES,
            doas=True,
        )
    elif host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Install python3-virtualenv",
            packages=UBUNTU_VIRTUALENV_PACKAGES,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Install EPEL repository",
            packages=REDHAT_EPEL_PACKAGES,
            sudo=True,
        )
        yield op(
            dnf.packages,
            name="Install python3-virtualenv",
            packages=REDHAT_VIRTUALENV_PACKAGES,
            enable_repos=REDHAT_VIRTUALENV_REPOS,
            sudo=True,
        )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Create the virtualenv -- twice, to show idempotence -- then remove it.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The first request creates whatever the ``_VirtualenvPython`` probe does
    not find yet (``virtualenv -p python3 <path>``); the second carries the
    same arguments and is a no-op in the apply phase once the first tree
    reports the requested interpreter at major.minor. The third removes the
    tree again (``present=False``, the whole-tree ``rm -rf`` the baseline
    delegates to ``files.directory``) and the fourth is its no-op repeat,
    leaving the host as found so the shared-host example sweep is not
    polluted.

    The virtualenv lives in the SSH user's own /tmp path on every family, so no
    request needs elevation; creating under a root-owned parent would flag them
    ``sudo=True`` (``doas=True`` on Alpine).
    """
    yield op(
        pip.virtualenv,
        name="Create the example virtualenv",
        path=VENV_PATH,
        python=PYTHON,
    )
    yield op(
        pip.virtualenv,
        name="Re-run create (no-op)",
        path=VENV_PATH,
        python=PYTHON,
    )
    yield op(
        pip.virtualenv,
        name="Remove the example virtualenv again",
        path=VENV_PATH,
        present=False,
    )
    yield op(
        pip.virtualenv,
        name="Re-run removal (no-op)",
        path=VENV_PATH,
        present=False,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install the virtualenv tool before the deploy below creates the
        # tree: one idempotent package request per family, picked from the
        # host's static family, so a host that already has the tool plans no
        # change and no host is skipped.
        print("\n== Provisioning the virtualenv tool ==")
        await run(inventory, install_virtualenv)

        # --dry: prepare phase only. Facts are still gathered over SSH (the
        # guarded interpreter probe is read-only) so the plan reflects each
        # host's real pre-deployment state; no command that mutates a host
        # is sent. Nothing is guarded here, so every host of the inventory
        # gets a plan line for every request.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        # Python's own message already names the file and the reason, so
        # print just that -- no host was contacted and there is no traceback
        # worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed
        # error whose message names the host and the failing command. Print
        # that message -- no traceback -- and exit non-zero so the failure
        # stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
