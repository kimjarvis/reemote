# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create the ``admin`` rootless-Quadlet user on the demo hosts before the quadlet examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for the two scripts under ``examples/modules/quadlet/`` that
operate on a named rootless user -- ``quadlet_directory.py`` (writes
``/home/admin/.config/containers/systemd`` owned by ``admin``) and
``quadlet_user_linger_enabled.py`` (asks ``loginctl show-user admin -p Linger``).
No demo host is handed over with an ``admin`` account: the inventory logs in as
another user, so a directory under ``/home/admin`` has no parent to write into
and no owner to be chowned to, and ``loginctl show-user admin`` on a nonexistent
user exits non-zero. This module creates that user (with its home) and turns on
its lingering first, so the two examples have a real principal to manage.

Provisioning is the reemote equivalent of these shell commands::

    sudo useradd -m -s /bin/bash admin       # create the user and its home
    sudo loginctl enable-linger admin        # keep its --user manager up

... with the escalator spelled per family, because a stock Alpine image ships no
sudo at all -- only a passwordless ``doas`` -- so the sudo-only spelling that
works on Ubuntu and RedHat exits 127 there.

The user is a real operation, not a shell step: :func:`install_admin_user`
yields ``server.user(user="admin", shell="/bin/bash", create_home=True,
**privilege_kwargs(host.family))``, driven by ``run`` over the default
``Host.from_inventory`` factory,
so it creates over the real SSH transport and is idempotent on the ``Users``
fact -- a host that already carries ``admin`` plans no change and sends nothing.
``create_home=True`` builds ``/home/admin`` from the system skeleton and the
operation's default ``ensure_home`` ownership leaves it owned by ``admin``, which
is exactly the parent the directory example needs. The account is created on the
families the quadlet examples target -- the ones that boot systemd (``Ubuntu`` and
``RedHat``); ``server.user`` auto-probes its BusyBox-versus-shadow backend, so no
per-family package branch is needed even there.

Lingering has no operation counterpart -- reemote's ``quadlet`` namespace reads
linger state via the ``UserLingerEnabled`` fact but does not set it -- so it rides
an elevated ``Shell`` *action* through ``gather_action`` (:data:`LINGER_COMMAND`).
The command is self-guarding (``loginctl enable-linger`` on an already-lingering
user is a harmless no-op), and it runs on every host the user step touched.
Lingering is a ``systemd-logind`` setting, so both steps are scoped to
:data:`SYSTEMD_FAMILIES`: the ``Alpine`` demo hosts boot OpenRC and carry no
``loginctl`` binary at all, so the action would end 127 there rather than
prepare anything.
Actions act immediately and cannot run inside a deploy (prepare must never send,
and the generator is re-invoked per phase), so :func:`provision_quadlet` awaits
the install deploy to completion first and only then fans the shell step out.

Provisioning is a *root* job throughout: ``useradd`` writes the root-owned
``/etc/passwd`` and ``loginctl enable-linger`` needs root to touch another user's
manager. The directory example, by contrast, manages ``admin``'s own tree, so it
attaches the run-AS section from :func:`run_as_kwargs` (``sudo_user`` on Ubuntu
and RedHat, ``doas_user`` on Alpine -- the driver reads only the key matching the
escalator the request carries) to its entries *after* this helper returns (see
that script's ``main``); call :func:`provision_quadlet` before that attach,
never after.

The module is importable (``from provision_quadlet import provision_quadlet``) and
also runnable on its own to prepare the hosts without running an example::

    uv run python examples/modules/quadlet/provision_quadlet.py

The basename is deliberately ``provision_quadlet`` rather than ``provision.py``:
the server example directory owns that module name, and the offline example
harness imports every example in one process, where a reused basename would
resolve ``from ... import`` against the wrong directory's cached helper.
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
    Shell,
    gather_action,
    op,
    run,
    server,
    validate_inventory,
)

# The rootless Quadlet principal the two examples manage: a dedicated ``admin``
# user, whose ``~/.config/containers/systemd`` tree the directory example writes
# and whose linger state the linger fact example reads.
QUADLET_USER = "admin"

# The login shell the account is created with -- a real shell, so its
# ``systemd --user`` manager can start under lingering.
QUADLET_SHELL = "/bin/bash"

# Enable lingering for the account in one elevated shell so its ``systemd --user``
# manager survives logout and the rootless containers stay up. Self-guarding:
# re-enabling an already-enabled user succeeds and changes nothing. Carried by an
# elevated ``sh -c`` so the test and the enable happen in one round-trip.
LINGER_COMMAND = f"sh -c 'loginctl enable-linger {QUADLET_USER}'"

# The OS families Quadlet applies to at all: the families whose init is systemd,
# which runs the generator and owns ``loginctl``. An OpenRC host (``Alpine``)
# neither reads ``/etc/containers/systemd`` nor ships ``loginctl``, so the
# provisioning helper contacts no host of another family -- exactly as the
# examples' own ``when=is_systemd_host`` guard scopes them.
SYSTEMD_FAMILIES = ("Ubuntu", "RedHat")


def is_systemd_entry(entry: dict[str, Any]) -> bool:
    """Whether one inventory entry names a host that boots systemd.

    Reads the static ``family`` field only, the same data the examples' guards
    read through ``host.family``, so the helper and the deploys agree.
    """
    return entry["family"] in SYSTEMD_FAMILIES


# The escalation tool per OS family: provisioning needs root, but a stock Alpine
# image ships no sudo at all, only a passwordless doas, so the sudo-only
# spelling that works on Ubuntu and RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The inventory ``privilege`` key naming the run-as target for each tool: the
# driver reads ``sudo_user`` only for a sudo request and ``doas_user`` only for a
# doas one, so the key must track the escalator the request carries.
RUN_AS_KEYS = {"sudo": "sudo_user", "su": "su_user", "doas": "doas_user"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def run_as_kwargs(family: str, user: str) -> dict[str, str]:
    """The inventory ``privilege`` section pairing with this family's tool.

    A run-AS target is honored only under the matching escalator, so an Alpine
    entry needs ``doas_user`` where an Ubuntu or RedHat entry needs
    ``sudo_user``; handing Alpine a ``sudo_user`` alongside a ``doas`` request
    would silently run the command as root instead of as ``user``.
    """
    return {RUN_AS_KEYS[BECOME_METHODS.get(family, "sudo")]: user}


def elevated(command: str, family: str) -> str:
    """``command`` as the driver will render it, for an error message.

    doas is passwordless, so its rendering carries ``-n``; sudo does not. Naming
    the real prefix keeps a reported failure readable as what actually ran.
    """
    tool = BECOME_METHODS.get(family, "sudo")
    return f"doas -n {command}" if tool == "doas" else f"sudo {command}"


def install_admin_user(host: Host) -> Generator[OperationRequest]:
    """Create the ``admin`` user with its home via ``server.user``.

    Branch-free, so the request sequence is identical in both phases. The
    request is idempotent on the ``Users`` fact: a host that already has the
    account plans no change. ``create_home=True`` gives it a ``/home/admin``
    skeleton and the operation's home-ownership step leaves it ``admin``-owned,
    which is the parent the directory example needs. Creating an account writes
    the root-owned passwd database, hence the elevated request.
    """
    yield op(
        server.user,
        name="Ensure the quadlet admin user",
        user=QUADLET_USER,
        shell=QUADLET_SHELL,
        create_home=True,
        **privilege_kwargs(host.family),
    )


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    ``gather_action`` re-connects (each deploy closed its hosts) and closes them
    again when it finishes, so fresh ``Host`` objects are built here -- one batch
    per OS family, because the escalator comes from the static family and a
    sudo-less Alpine cannot honor the ``sudo`` the other families use. An
    action's exit status is data, so a non-zero result is raised as a
    ``CommandError`` naming the host and the command as that family's tool
    renders it.
    """
    by_family: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        by_family.setdefault(entry["family"], []).append(entry)
    for family, group in by_family.items():
        hosts = [Host.from_inventory(entry) for entry in group]
        results = await gather_action(
            hosts, Shell, command=command, **privilege_kwargs(family)
        )
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name,
                    elevated(command, family),
                    result["exit_status"],
                    result["stderr"],
                )


async def provision_quadlet(inventory: list[dict[str, Any]]) -> None:
    """Create the ``admin`` user, give it a home and enable its lingering.

    The shared prerequisite the two rootless-quadlet examples await before their
    own logic: the user is created through :func:`install_admin_user` (one
    ``run`` over the systemd entries, which all ship ``useradd``), then
    linger is turned on with the elevated :data:`LINGER_COMMAND` action once the
    account exists. Both steps skip a family that does not boot systemd, so an
    all-OpenRC inventory returns without contacting a host. An unreachable host or
    a rejected escalation raises ``HostConnectionError`` / ``PrivilegeError``; a
    failed user add or a non-zero linger step raises ``CommandError`` naming the
    host and the command. Returns nothing and prints nothing; the caller owns the
    output.

    Await this *before* the example runs its own deploy or gather: the whole
    point is to make the ``admin`` principal and its ``/home/admin`` exist.
    """
    entries = [entry for entry in inventory if is_systemd_entry(entry)]
    if not entries:
        return
    await run(entries, install_admin_user)
    await _run_shell(entries, LINGER_COMMAND)


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    if not inventory:
        print("\n== No host in the inventory; nothing to provision ==")
        return

    skipped = [entry["host"] for entry in inventory if not is_systemd_entry(entry)]
    if skipped:
        print("== Skipped (not a systemd family): " + ", ".join(skipped) + " ==")
    if all(not is_systemd_entry(entry) for entry in inventory):
        print("\n== No systemd host in the inventory; nothing to provision ==")
        return

    print(f"== Provisioning the '{QUADLET_USER}' quadlet user (provision_quadlet.py) ==")
    try:
        await provision_quadlet(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== '{QUADLET_USER}' ready (home exists, linger enabled) ==")


if __name__ == "__main__":
    asyncio.run(main())
