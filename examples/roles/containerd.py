# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``containerd`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.containerd`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``containerd`` role mapping (``package``, ``package_state``,
   ``service_state``, ``service_enabled``, ``config_default_write``,
   ``config_cgroup_driver_systemd`` and the ``repo_url``/``apt_*``/``yum_*``
   repository overrides of :class:`~reemote.roles.containerd.ContainerdVars`) is
   bound under the bare field names, the call-site ``CONTAINERD_OVERRIDES`` below
   wins over them, and a bad value raises before any host is contacted.
3. Build the deploy -- ``containerd(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware driver
   a role needs: its ``fact`` barrier (the ``LinuxDistribution`` release read
   that supplies the codename and URL segment), RedHat's two ``control`` fetches
   (the armored rpm key and the ``docker-ce.repo`` text), the ``act`` barrier
   running ``containerd config default``, the ``configure done`` checkpoint and
   the ``restart containerd`` handler all sit *inside* the body, not in separate
   ``run()`` calls. ``run_waves`` owns the host connections and closes them
   itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- every read is a barrier
in the body, so there is no factory IO -- which means ``containerd(vars_set)`` is
*called*, not awaited.

The call-site ``overrides`` channel
-----------------------------------

``CONTAINERD_OVERRIDES`` opens ``config_cgroup_driver_systemd``, so the
demonstration covers the interesting branch rather than a bare package install:
the probe's stdout is edited control-side -- the 12-space ``SystemdCgroup =
false`` line the dump carries is removed, and the 12-space ``…= true`` line is
written where the role's ``lineinfile`` would have put it (directly under the
``[…runc.options]`` header on a containerd 1.x daemon; at end of file on a 2.x
daemon, whose dump renames that section and no longer matches the role's
``insertafter`` regex) -- and that single ``files.install`` is the one request
that notifies the restart handler. Overrides use the model's bare field names --
the same names the inventory's ``containerd`` role mapping uses -- and win over
it for every host. Precedence is model defaults < inventory role mapping < these
overrides.

Installing and running
----------------------

The role renders nothing: its configuration file is the probe's own stdout with
two literal line edits, so no ``reemote[templates]`` extra is needed. Run it
with::

    uv run python examples/roles/containerd.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep --
``run_waves`` parks on the ``LinuxDistribution`` fact barrier and stops
(``barrier: LinuxDistribution -> unknown until run``), reading no further state
and applying nothing. A converged rerun is the honest preview: run the whole
program a second time and it reports no change and queues no restart, because the
repository and package are installed, the unit is running and enabled, the
directory exists and ``/etc/containerd/config.toml`` is byte-identical to the
transformed probe output -- so ``Copy config.toml to /etc/containerd`` changes
nothing, the checkpoint notifies nobody, and the handler wave disappears.

One thing to expect on a rerun: the reads are unconditional while the writes are
what converges. On RedHat the key and the repository text are fetched every
pass, exactly as upstream's unguarded ``rpm_key`` and ``get_url`` tasks were, and
then nothing is written, because the composed repo text already matches the file
on disk. On Ubuntu the same holds one level down -- ``apt.sources_file`` fetches
its URL ``signed_by`` key control-side before comparing the keyring -- so a
converged host downloads the key and changes no file. Both fetches are
controller-side HTTPS reads; no host command runs, and the pass reports no
change.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave.

Undoing the demo
----------------

The program does not leave containerd on the hosts: like the apache example's
restore pass, ``main`` ends with an undo pass in a ``finally``, so a failed or
interrupted run tears the demo down too. The pass is a plain ``run`` over the
same inventory, not the role -- the role converges toward the present
direction, so handing the machine back needs the removal direction of the very
operations it used: ``systemd.service`` down-and-disables ``containerd``; the
Docker CE repository goes back (Ubuntu one ``apt.sources_file`` with
``present=False``, which takes the ``docker.sources`` file *and* the
``docker.asc`` keyring its URL ``signed_by`` installed, RedHat the
``files.install``-laid ``docker-ce.repo`` as a plain file plus
``dnf.key(keyid=DOCKER_KEY_ID)`` -- the role writes that repo as a file, not a
``dnf.repo`` section); the ``containerd.io`` package is removed with the
family's own manager (``purge=True`` on apt); and one ``files.directory``
names ``/etc/containerd``, whose ``config.toml`` the role wrote. The stock
dependency pair (``python3-debian``, and the RedHat ``container-selinux``)
stays: distro-owned tools the host may well have had before, like the fluentd
example's undo leaves its dependency pair. Every request is fact-gated, so an
unsupported family, an already-clean host or a re-run plans nothing.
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
    OperationRequest,
    PrivilegeError,
    apt,
    dnf,
    files,
    op,
    resolve_vars,
    run,
    run_waves,
    systemd,
    validate_inventory,
)
from reemote.roles import ContainerdVars, containerd
from reemote.roles.containerd import (
    APT_FILENAME,
    CONFIG_DIR,
    DEFAULT_PACKAGE,
    DOCKER_KEY_ID,
    REPO_BASE,
    SERVICE,
    YUM_REPOFILE,
)

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# Opening the cgroup gate turns on the control-side edit of the probe output and
# the ``restart containerd`` handler that the resulting write notifies, so the
# demonstration exercises the whole stream -- probe barrier, checkpoint, handler
# -- and not just the package install. Overrides and the inventory mapping both
# use the model's bare field names -- there is no key prefix anywhere.
CONTAINERD_OVERRIDES = {
    "config_cgroup_driver_systemd": True,
}

# The two families the role acts on; the undo pass filters on the same
# inventory key the role's own family guard reads.
FAMILIES = ("Ubuntu", "RedHat")

# The signing URL is the role's own Ubuntu derivation with the canonical
# ``ubuntu`` segment: the removal path never fetches it, only its URL form
# matters, because that is what makes the repo-named keyring managed too.
DOCKER_SIGNED_BY = f"{REPO_BASE}/ubuntu/gpg"


def undo_containerd(host: Host) -> Generator[OperationRequest]:
    """Hand everything the role installed back, in removal order.

    Unit down before the package goes (the unit file must exist for
    ``systemctl disable --now``), the repository next so no later
    transaction re-reads a dead channel, then the package and the config
    directory. The branches read only ``host.family`` -- static inventory
    data -- so the deploy is as deterministic as the role's own body, and
    every request is fact-gated: a host the demo never touched plans
    nothing.
    """
    if host.family not in FAMILIES:
        return
    yield op(
        systemd.service,
        name="Stop and disable containerd",
        service=SERVICE,
        running=False,
        enabled=False,
        sudo=True,
    )
    if host.family == "Ubuntu":
        # present=False on a URL-signed sources_file removes the .sources
        # file and the keyring the URL installed beside it.
        yield op(
            apt.sources_file,
            name="Remove the Docker CE repository",
            filename=APT_FILENAME,
            signed_by=DOCKER_SIGNED_BY,
            present=False,
            sudo=True,
        )
        yield op(
            apt.packages,
            name="Remove containerd.io",
            packages=(DEFAULT_PACKAGE,),
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        # The role lays the RedHat repo down with files.install of the
        # fetched text, not a dnf.repo section: the undo is the file, plus
        # the key its dnf.key request imported.
        yield op(
            files.file,
            name=f"Remove {YUM_REPOFILE}",
            path=YUM_REPOFILE,
            present=False,
            sudo=True,
        )
        yield op(
            dnf.key,
            name="Remove the Docker GPG key",
            keyid=DOCKER_KEY_ID,
            present=False,
            sudo=True,
        )
        yield op(
            dnf.packages,
            name="Remove containerd.io",
            packages=(DEFAULT_PACKAGE,),
            present=False,
            sudo=True,
        )
    yield op(
        files.directory,
        name=f"Remove {CONFIG_DIR}",
        path=CONFIG_DIR,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_containerd)
    print("\n== Undo pass: containerd, repository, key and config removed ==")


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo
    # finally below: while it is still ``None`` no host was contacted, so there
    # is nothing to hand back. ``demo_ok`` distinguishes the two ways the
    # program can fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        inventory = entries
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's containerd role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            ContainerdVars, "containerd", inventory, overrides=CONTAINERD_OVERRIDES
        )
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = containerd(vars_set)

        # Dry preview: one wave deep. The run parks on the LinuxDistribution
        # fact barrier (the first item the body yields) and stops, reading no
        # further state and applying nothing. run_waves owns the hosts and
        # closes them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- the release read, (on RedHat) the two control-side fetches,
        # the repo setup and the package/unit/directory install closed by the
        # probe barrier, the config write closed by the checkpoint, and the
        # restart handler it notified.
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
        # A rejected role variable (pydantic's ValidationError is a ValueError),
        # or the role body's own hard error: the gathered distribution carries no
        # VERSION_CODENAME for the repository's Suites, or a host declared into
        # the RedHat family gathers a distribution outside it. Both are raised at
        # the distribution barrier, before the requests they would gate are
        # built, so nothing is half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including the
        # ``containerd config default`` probe, whose non-zero exit the body turns
        # into a CommandError rather than silently writing an empty config. Print
        # that message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C -- and an interrupted pass is exactly when the
        # host is parked mid-install with a dead download.docker.com channel
        # that poisons every later apt transaction. Broad ``Exception`` catching,
        # ``demo_ok``-gated re-raise: same contract as the apache example's
        # restore finally -- a stranded install on an otherwise clean run must
        # fail the program, a teardown hiccup on a failed run must not mask it.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"\nERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
