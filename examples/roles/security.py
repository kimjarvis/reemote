# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``security`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.security`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``security`` role mapping (``ssh_port``, ``ssh_password_authentication``,
   ``ssh_allowed_users``, the two sudoers lists, ``fail2ban_enabled``,
   ``autoupdate_enabled`` and the rest of the
   :class:`~reemote.roles.security.SecurityVars` fields) is bound under the bare
   field names, the call-site ``SECURITY_OVERRIDES`` below wins over them, and a
   bad value raises before any host is contacted.
3. Build the deploy -- ``security(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: the handler notification is a ``checkpoint`` barrier
   *inside* the body, not a second ``run()`` call. ``run_waves`` owns the host
   connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

The call-site ``overrides`` channel
-----------------------------------

``SECURITY_OVERRIDES`` below is handed to ``resolve_vars`` and wins over the
inventory's ``security`` role mapping for every host. Overrides and the inventory
mapping both use the model's bare field names -- there is no key prefix anywhere
-- so ``roles.security.ssh_usedns`` in the inventory and ``ssh_usedns`` here set
the same field. Precedence is model defaults < inventory role mapping < these
overrides.

The shipped ``inventory.json`` carries no ``security`` role mapping, so these
overrides decide the run: ``UseDNS no`` (one hardening directive worth showing)
and ``AllowUsers supervisor`` -- the login user of the demo host, which is the
point of the variable and also the safe value, because an ``AllowUsers`` line
that omits the user you connect as locks you out. Everything else stays at the
upstream defaults: port ``22``, the four ``"no"`` authentication directives,
Fail2Ban and the family's automatic-update path on, both sudoers lists empty.

Read that last sentence as the warning it is: this is the one role in the
corpus whose default settings can end your SSH session. Never change
``ssh_port`` through a role you are connected with, and keep at least one live
session open until you have logged in again from a fresh one. Leaving
``ssh_allowed_users`` and ``ssh_allowed_groups`` empty writes neither line.

Installing and running
----------------------

The role needs **no extra**: all four templated files (``jail.local``,
``fail2ban.local``, ``10periodic`` and ``50unattended-upgrades``) render as
plain f-strings, and the ``sshd_config`` and ``sudoers`` edits are pure Python
transforms of the file's text, so neither ``jinja2`` nor ``pyyaml`` is
imported (the bundled ``jail.local.j2`` is inlined; naming any other template in
``fail2ban_custom_configuration_template`` raises).

Run it with::

    uv run python examples/roles/security.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep --
``run_waves`` plans the whole configure stage (the Fail2Ban package and files,
the sshd state, the config edits, the sudoers edits, the family's autoupdate
files), parks on the ``checkpoint("configure done")`` barrier and stops
(``barrier: configure done -> unknown until run``), gathering nothing and applying
nothing. A converged rerun is the honest preview: run the whole program a second
time and it reports no change and queues no handler, because the packages are
installed, every directive line is present, each managed file carries its mode,
and every unit is running (and enabled, for Fail2Ban and RedHat's automatic-update
timer).

Hosts outside the ``"Ubuntu"``/``"RedHat"`` families emit nothing at all -- the
role's family guard is its body's opening ``if``, so such a host returns before its
first ``yield`` and appears in no wave. The Alpine entry of the shipped inventory is
therefore skipped, while the RedHat entries run the same task list on their own
tables: the ``sshd`` unit instead of ``ssh``, ``dnf`` instead of apt, and
``dnf-automatic`` with its ``automatic.conf`` edits and its two timers instead of
unattended-upgrades and the two ``apt.conf.d`` files. That Fail2Ban install names
EPEL, exactly as the upstream task's ``enablerepo: epel`` does -- upstream assumes
the repository is already configured (its README points at
``geerlingguy.repo-epel``). This script does not assume it: it composes the
shipped :func:`~reemote.roles.repo_epel.repo_epel` role ahead of ``security`` on
RedHat hosts, so the demo run installs the repository itself (the
``elasticsearch_curator`` example's pattern).

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the host back too. The role's
two gates -- ``fail2ban_enabled`` and ``autoupdate_enabled`` -- only skip work, so
an inverse run could not remove anything: the pass is explicit, and it works
through the artifacts the role *created*.

The two services are stopped and disabled first, so nothing is left running
against a configuration being deleted: Fail2Ban on both families, and the
autoupdate timer where the family has one (``dnf-automatic.timer`` on RedHat; the
Debian path has no service task, which is why the name is taken from the frozen
``FAMILIES`` profile rather than assumed). Then the packages --
``apt.packages(present=False, purge=True)`` on Ubuntu, since the two files in
``/etc/apt/apt.conf.d`` are conffiles the purge is supposed to take, plain
``dnf.packages`` on RedHat -- then the composed ``repo_epel`` prerequisite the
example ran ahead of the role, and last the four files, a purge being exactly what
leaves an EL host's ``jail.local`` behind as an orphan.

What the pass does not do is undo the edits to files the distribution owns.
``sshd_config`` and ``/etc/sudoers`` were changed line by line by
``files.transform``, and ``/etc/dnf/automatic.conf`` on RedHat the same way: the
role records nothing about the directive it replaced, because it was converging a
file it expects to manage from then on. Restoring those would mean inventing a
previous state, and the hardening it leaves in place is the strictly safer
direction to err -- a host the demo only previewed is untouched either way. The
same reasoning holds for ``dnf-automatic-install.timer``, which the role stops and
disables: whether it was enabled before the demo is a question about the
operator's host, and the answer was never recorded.

Two more keeps, both shared with the rest of this corpus. The mode companions the
role converged (``0644`` on ``sshd_config``, ``0440`` on ``sudoers``) are the
distribution's own defaults, so there is nothing to hand back. And the demo's
``restart ssh`` and ``reload fail2ban`` handlers changed no state a teardown could
name: the ssh daemon is left running exactly as the pass found it.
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
    scoped,
    systemd,
    validate_inventory,
)
from reemote.roles import (
    EpelVars,
    SecurityVars,
    repo_epel,
    security,
)
from reemote.roles.repo_epel import EPEL_KEY_IDS
from reemote.roles.security import (
    APT_CONF_DIR,
    FAIL2BAN_LOCAL_PATH,
    FAIL2BAN_PACKAGE,
    FAMILIES,
    JAIL_LOCAL_PATH,
    PERIODIC_FILE,
    UNATTENDED_FILE,
)

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names (``ssh_usedns``, ``ssh_allowed_users``)
# -- the same names the inventory's ``security`` role mapping uses -- and win
# over it for every host. Values that reach a config file verbatim are strings,
# exactly as upstream defines them (``"no"``, ``"false"``), and sequences are
# tuples or mappings of them, which ``resolve_vars`` freezes.
SECURITY_OVERRIDES = {
    "ssh_usedns": "no",
    "ssh_allowed_users": ("supervisor",),
}


def is_redhat(host: Host) -> bool:
    """Whether the host belongs to the ``"RedHat"`` family.

    Reads only the static inventory entry (``host.family``), never a fact, so
    the composed prerequisite and the ``when`` guards on its requests take the
    same branch in the prepare and apply phases.
    """
    return host.family == "RedHat"


# The variables the undo runs on: the demo's overrides re-validated
# by the model, so an ``autoupdate_package`` override is honored here
# rather than quietly reverted to the family table's default.
_UNDO_VARS = SecurityVars(**SECURITY_OVERRIDES)


def undo_security(host: Host) -> Generator[OperationRequest]:
    """Stop the services, purge the packages and EPEL, drop the files.

    Static lookups and one loop over the four paths -- no fact, no
    checkpoint, one wave. Every request is fact-gated, so a host whose
    fail2ban predates the demo keeps it.
    """
    if host.family not in FAMILIES:
        return
    profile = FAMILIES[host.family]
    yield op(
        systemd.service,
        name="Stop and disable Fail2Ban.",
        service=FAIL2BAN_PACKAGE,
        running=False,
        enabled=False,
        sudo=True,
    )
    if profile.autoupdate_service:
        yield op(
            systemd.service,
            name=f"Stop and disable {profile.autoupdate_service}.",
            service=profile.autoupdate_service,
            running=False,
            enabled=False,
            sudo=True,
        )
    packages = (
        FAIL2BAN_PACKAGE,
        _UNDO_VARS.autoupdate_package or profile.autoupdate_package,
    )
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Remove Fail2Ban and the autoupdate utility.",
            packages=packages,
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Remove Fail2Ban and the autoupdate utility.",
            packages=packages,
            present=False,
            sudo=True,
        )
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
    for path in (
        JAIL_LOCAL_PATH,
        FAIL2BAN_LOCAL_PATH,
        f"{APT_CONF_DIR}/{PERIODIC_FILE}",
        f"{APT_CONF_DIR}/{UNATTENDED_FILE}",
    ):
        yield op(
            files.file,
            name=f"Remove {path}.",
            path=path,
            present=False,
            sudo=True,
        )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the two families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_security)
    print("\n== Undo pass: Fail2Ban, the autoupdate utility and EPEL removed ==")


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

        # Resolve the role's variables before any host is contacted: the
        # inventory's security role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            SecurityVars, "security", inventory, overrides=SECURITY_OVERRIDES
        )
        # The prerequisite role's variables: the stock ``/etc/yum.repos.d/
        # epel.repo``, no repo_disable, the version-derived URL and key. Nothing
        # needs overriding -- the RedHat Fail2Ban install only needs the repo.
        epel_vars = resolve_vars(EpelVars, "epel", inventory)

        # One per-host generator embedding both role factories: EPEL first and
        # only on RedHat-family hosts (repo_epel raises elsewhere), then the
        # security role, whose RedHat Fail2Ban task names that repo. The scope
        # labels put each role in front of its lines in the wave tree.
        def deploy(host: Host):
            if is_redhat(host):
                yield from scoped("epel", repo_epel(epel_vars))(host)
            yield from scoped("security", security(vars_set))(host)

        # Dry preview: one wave deep. run_waves plans the configure stage, parks
        # on the checkpoint("configure done") barrier and stops, applying nothing
        # -- so nothing here says whether sshd will be restarted.
        # run_waves owns the hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: both waves, planned and applied in lockstep across hosts over
        # SSH -- the configure stage and the one checkpoint that selects which
        # hosts get ``Reload systemd``, ``Restart ssh`` (``Restart sshd`` on
        # RedHat) and ``Reload fail2ban``.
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
        # A rejected role variable (pydantic's ValidationError is a ValueError):
        # an unknown service or handler state, a name that is not a plain token,
        # a custom jail template. All are raised while the variables resolve, so
        # no host has been touched yet.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including a
        # rejected ``sshd -T -f`` or ``visudo -cf`` validation, which aborts that
        # edit before the file is touched.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded fail2ban keeps banning against a jail file this pass
        # deleted.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
