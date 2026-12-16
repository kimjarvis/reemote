# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Podman and the ``admin`` Quadlet user on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``quadlet`` namespace drives Podman's Quadlet systemd generator and
the generated units, but it deliberately does not install Podman. The generator
is vendored into the ``podman`` package from the 4.4 release, so installing the
family's own ``podman`` package delivers both binaries the fact probes --
``/usr/lib/systemd/system-generators/podman-system-generator`` and
``/usr/libexec/podman/quadlet``. The ``admin`` rootless principal (with its home
and lingering) is the other shared prerequisite: ``quadlet_directory.py`` writes
``/home/admin/.config/containers/systemd`` owned by ``admin``, and
``quadlet_user_linger_enabled.py`` asks ``loginctl show-user admin -p Linger``.

The other example scripts in this directory assume Podman and the ``admin``
account are already present on their hosts and do not call this script to
provision them; they only import utility functions such as
:func:`inventory_parser`, :func:`privilege_kwargs`, :func:`run_as_kwargs` and
:func:`gather_generator_paths` from here. Run this script separately to provision
the hosts before the examples, or deprovision them afterwards. Each
host-changing example (``quadlet_unit.py``, ``quadlet_service.py``,
``quadlet_directory.py`` and ``quadlet_prune.py``) undoes its own artifacts (the
unit files and directories it writes, the service it starts, the container and
image it creates) in its own cleanup pass; the fact scripts are read-only and
``quadlet_validate.py`` is stateless.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions Podman
and the ``admin`` account; ``--present False`` (``-p False``, also accepted as
``-p=False``) reverses that installation. The deprovisioning half disables
lingering while the account still exists, deletes the account with
``remove_home=True`` (taking its home and any rootless units with it), runs each
family's package removal and then cleans Podman's runtime storage; it is
idempotent when the host is already clean. It does not restore a pre-existing
Podman installation or pre-existing containers and images -- package removal and
the storage cleanup delete Podman state on the host.

Supported families are ``Ubuntu`` and ``RedHat`` (``SUPPORTED_FAMILIES``).
Quadlet is a *systemd* generator: an OpenRC host (``Alpine``) has neither the
generator invocation nor ``loginctl``, so Alpine is not supported and entries of
any other family are left alone entirely. Recommended installation per family::

    sudo apt update && sudo apt install -y podman     # Ubuntu (Podman 4.4+)
    sudo apt-get install -y podman                    # Ubuntu (equivalent)
    sudo dnf install -y podman                        # RedHat (RHEL 9.1+ / 10)

On Ubuntu, check ``podman --version`` first: older LTS repositories can ship
Podman before 4.4. The Ubuntu 22.04 demo host pools ``podman`` 3.4.4, which
installs cleanly and carries no Quadlet generator at all; provisioning therefore
reads :class:`~reemote.QuadletGeneratorPath` back and reports the hosts without
a generator, and the generator-dependent examples (``quadlet_quadlet_lint.py``,
``quadlet_service.py`` and ``quadlet_validate.py``) plan those hosts as skipped
instead of aborting the row. On Alpine, use OpenRC service scripts
(``/etc/init.d`` with ``podman-openrc`` / ``rc-update``) rather than Quadlet.

The operations mirror the recommended commands, with the escalator taken from
the static family (``sudo`` on both supported families):

- :func:`install_podman_apt` / :func:`install_podman_dnf` install
  ``PODMAN_PACKAGES`` with ``apt.packages`` / ``dnf.packages``, elevated and
  idempotent on each manager's installed-packages fact.
- :func:`install_admin_user` creates ``admin`` with ``server.user``
  (``shell="/bin/bash"``, ``create_home=True``), idempotent on ``Users``.
- Lingering has no operation counterpart, so it rides an elevated ``Shell``
  action through ``gather_action`` (:data:`LINGER_COMMAND`).

Deprovisioning is the mirror in reverse dependency order:
:data:`LINGER_DISABLE_COMMAND` (guarded on ``id admin`` so a host without the
account is a no-op), :func:`remove_admin_user`, the family's package removal
(``apt.packages`` with ``purge=True`` on Ubuntu, ``dnf.packages`` with
``present=False`` on RedHat), and :data:`STORAGE_CLEANUP_COMMAND` (lazy-unmounts
and deletes Podman's runtime storage under ``/var/lib/containers``, which
package removal leaves behind).

The module is both importable (``from provision_quadlet import provision_quadlet``)
and a standalone program. Pass the inventory file with ``--inventory`` (``-i``)
and the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/quadlet/provision_quadlet.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately
``provision_quadlet.py`` rather than ``provision.py`` or ``install.py``: other
example directories already own those module names, and the offline example
harness imports every example in one process, where a reused basename would
resolve ``from ... import`` against the wrong directory's cached helper.
"""

import argparse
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
    QuadletGeneratorPath,
    Shell,
    apt,
    dnf,
    gather_action,
    gather_fact,
    op,
    run,
    server,
    validate_inventory,
)

# Families the quadlet examples cover; an inventory entry of any other family
# is left alone entirely. Quadlet is a systemd generator, so OpenRC Alpine is
# neither provisioned nor contacted.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

# Alias kept for callers that phrase the scope as the systemd families.
SYSTEMD_FAMILIES = SUPPORTED_FAMILIES

# The rootless Quadlet principal the rootless examples manage: a dedicated
# ``admin`` user, whose ``~/.config/containers/systemd`` tree the directory
# example writes and whose linger state the linger fact example reads.
QUADLET_USER = "admin"

# The login shell the account is created with -- a real shell, so its
# ``systemd --user`` manager can start under lingering.
QUADLET_SHELL = "/bin/bash"

# Enable lingering for the account in one elevated shell so its ``systemd --user``
# manager survives logout and the rootless containers stay up. Self-guarding:
# re-enabling an already-enabled user succeeds and changes nothing. Carried by an
# elevated ``sh -c`` so the test and the enable happen in one round-trip.
LINGER_COMMAND = f"sh -c 'loginctl enable-linger {QUADLET_USER}'"

# The mirror of LINGER_COMMAND with loginctl's verb flipped, wrapped in an ``id``
# guard so a host where the account was never created (or is already gone)
# answers exit 0 having changed nothing -- loginctl on an unknown user raises.
LINGER_DISABLE_COMMAND = (
    f"sh -c 'if id {QUADLET_USER} >/dev/null 2>&1; then "
    f"loginctl disable-linger {QUADLET_USER}; fi'"
)

# The runtime whose package carries the Quadlet generator. A module-level tuple so
# the request kwargs stay hashable and identical in the prepare and apply phases.
PODMAN_PACKAGES = ("podman",)

# Runtime storage Podman creates on first use; not package payload, so package
# removal leaves it behind. Purge does not unmount a still-attached container's
# overlay ``merged`` and ``shm`` mounts, so a bare ``rm -rf`` fails with
# "Device or resource busy": detach every mount rooted under the directory,
# deepest-first, and only then remove it.
STORAGE_CLEANUP_COMMAND = (
    "sh -c 'if [ -d /var/lib/containers ]; then"
    " findmnt -rno TARGET | grep \"^/var/lib/containers/\""
    " | sort -r | xargs -r -n1 umount -l 2>/dev/null || true;"
    " rm -rf /var/lib/containers; fi'"
)

# The escalation tool per OS family. Both supported families use sudo; the
# Alpine entry is kept so the utility functions stay total for every Reemote
# family (e.g. an inventory entry the examples plan as skipped).
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The inventory ``privilege`` key naming the run-as target for each tool: the
# driver reads ``sudo_user`` only for a sudo request and ``doas_user`` only for a
# doas one, so the key must track the escalator the request carries.
RUN_AS_KEYS = {"sudo": "sudo_user", "su": "su_user", "doas": "doas_user"}


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def _boolean(value: str) -> bool:
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise argparse.ArgumentTypeError(f"expected True or False, got: {value}")


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser shared by the quadlet examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def is_systemd_entry(entry: dict[str, Any]) -> bool:
    """Whether one inventory entry names a host that boots systemd.

    Reads the static ``family`` field only, the same data the examples' guards
    read through ``host.family``, so the helper and the deploys agree.
    """
    return entry["family"] in SYSTEMD_FAMILIES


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


async def gather_generator_paths(
    entries: list[dict[str, Any]],
) -> dict[str, Any]:
    """Read :class:`QuadletGeneratorPath` on ``entries`` without provisioning.

    The read-only utility the generator-dependent examples call to settle which
    hosts actually carry a Quadlet generator: installing ``podman`` on Ubuntu
    22.04 gets 3.4.4, which predates the 4.4 vendoring and has no generator, so
    the capability must be read back rather than inferred from the family. Fresh
    ``Host`` objects are built and closed in ``finally``; the mapping keeps the
    ``None`` answers so the caller can report skipped hosts.
    """
    if not entries:
        return {}
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        return await gather_fact(hosts, QuadletGeneratorPath)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def install_podman_apt(host: Host) -> Generator[OperationRequest]:
    """Install Podman -- and with it the Quadlet generator -- via ``apt.packages``.

    The Ubuntu half of the runtime step. Branch-free, so the request sequence is
    identical in both phases, and idempotent on the ``AptPackages`` fact: a host
    that already has the deb plans no change. Installing writes the root-owned
    dpkg database, hence the elevated request.
    """
    yield op(
        apt.packages,
        name="Install podman",
        packages=PODMAN_PACKAGES,
        **privilege_kwargs(host.family),
    )


def install_podman_dnf(host: Host) -> Generator[OperationRequest]:
    """Install Podman on the RedHat half with ``dnf.packages``.

    The RPM carries the generator pair under ``/usr/lib/systemd`` and
    ``/usr/libexec/podman``. Idempotent on the installed-packages fact; the
    transaction writes the root-owned rpm database, hence the elevated request.
    """
    yield op(
        dnf.packages,
        name="Install podman",
        packages=PODMAN_PACKAGES,
        **privilege_kwargs(host.family),
    )


def remove_podman_apt(host: Host) -> Generator[OperationRequest]:
    """Purge Podman and its configuration on Ubuntu with ``apt.packages``.

    The mirror of :func:`install_podman_apt`: ``present=False`` and
    ``purge=True`` drop the package and its config trees. Fact-gated on the same
    ``AptPackages`` fact and elevated for the root-owned dpkg database.
    """
    yield op(
        apt.packages,
        name="Remove podman",
        packages=PODMAN_PACKAGES,
        present=False,
        purge=True,
        **privilege_kwargs(host.family),
    )


def remove_podman_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove Podman on RedHat with ``dnf.packages``.

    The mirror of :func:`install_podman_dnf`: ``present=False`` removes the
    package on the installed-packages fact and leaves the RPM database clean.
    """
    yield op(
        dnf.packages,
        name="Remove podman",
        packages=PODMAN_PACKAGES,
        present=False,
        **privilege_kwargs(host.family),
    )


# Each supported family's runtime install deploy -- its package manager and
# escalator frozen into one request. ``Alpine`` is absent from the table: the
# quadlet examples are scoped to the systemd families, so an OpenRC host is
# neither provisioned nor contacted.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_podman_apt,
    "RedHat": install_podman_dnf,
}

# The matching teardown deploys, one per supported family.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_podman_apt,
    "RedHat": remove_podman_dnf,
}


async def install_container_runtime(entries: list[dict[str, Any]]) -> None:
    """Install ``podman`` over ``entries``, one ``run`` per family.

    Grouped by the static ``family`` field so no host is contacted by a package
    manager it does not have, and a family with no entry is skipped. A failed
    install raises ``CommandError`` naming the host and the package command.
    """
    for family, deploy in PROVISIONERS.items():
        family_entries = [entry for entry in entries if entry["family"] == family]
        if family_entries:
            await run(family_entries, deploy)


async def remove_container_runtime(entries: list[dict[str, Any]]) -> None:
    """Remove ``podman`` over ``entries``, one ``run`` per family.

    The mirror of :func:`install_container_runtime`: each supported family runs
    its own package-removal deploy so no host is contacted by a package manager
    it does not have.
    """
    for family, deploy in DEPROVISIONERS.items():
        family_entries = [entry for entry in entries if entry["family"] == family]
        if family_entries:
            await run(family_entries, deploy)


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


def remove_admin_user(host: Host) -> Generator[OperationRequest]:
    """Delete the ``admin`` account with its home (fact-gated on ``Users``)."""
    yield op(
        server.user,
        name="Remove the quadlet admin user",
        user=QUADLET_USER,
        present=False,
        remove_home=True,
        **privilege_kwargs(host.family),
    )


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    ``gather_action`` re-connects (each deploy closed its hosts) and closes them
    again when it finishes, so fresh ``Host`` objects are built here -- one batch
    per OS family, because the escalator comes from the static family. An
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
    """Install Podman, create the ``admin`` user and enable its lingering.

    The shared prerequisite for the whole directory: the per-family runtime
    install through :func:`install_container_runtime`, the ``admin`` account
    through :func:`install_admin_user` (one ``run`` over the systemd entries,
    which all ship ``useradd``), then linger turned on with the elevated
    :data:`LINGER_COMMAND` action once the account exists. Every step is
    idempotent and skips a family that does not boot systemd, so an all-OpenRC
    inventory returns without contacting a host. An unreachable host or a
    rejected escalation raises ``HostConnectionError`` / ``PrivilegeError``; a
    failed install, user add or linger step raises ``CommandError`` naming the
    host and the command. Returns nothing and prints nothing; the caller owns the
    output.
    """
    entries = [entry for entry in inventory if is_systemd_entry(entry)]
    if not entries:
        return
    await install_container_runtime(entries)
    await run(entries, install_admin_user)
    await _run_shell(entries, LINGER_COMMAND)


async def deprovision_quadlet(inventory: list[dict[str, Any]]) -> None:
    """Remove the supporting software installed by :func:`provision_quadlet`.

    The reverse direction: disable lingering while the account still exists,
    delete the ``admin`` account with its home, remove ``podman`` per family,
    then clean Podman's runtime storage (``/var/lib/containers``). Every step is
    idempotent and skips families that do not boot systemd. The helper does not
    otherwise remove example artifacts -- the host-changing examples undo their
    own units, services, containers and images -- and it does not restore a
    pre-existing Podman installation or its containers. Same error contract:
    ``HostConnectionError`` / ``PrivilegeError`` for transport and escalation
    failures, ``CommandError`` naming the host for a failing shell or package
    step.
    """
    entries = [entry for entry in inventory if is_systemd_entry(entry)]
    if not entries:
        return
    await _run_shell(entries, LINGER_DISABLE_COMMAND)
    await run(entries, remove_admin_user)
    await remove_container_runtime(entries)
    await _run_shell(entries, STORAGE_CLEANUP_COMMAND)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether podman should be present (True) or absent (False)",
    )
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    entries = [entry for entry in inventory if is_systemd_entry(entry)]
    hosts = [entry["host"] for entry in entries]
    action = "provision" if args.present else "deprovision"
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; "
            f"nothing to {action} =="
        )
        return

    skipped = [entry["host"] for entry in inventory if not is_systemd_entry(entry)]
    if skipped:
        print("== Skipped (not a systemd family): " + ", ".join(skipped) + " ==")

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} podman and "
        f"the '{QUADLET_USER}' quadlet user on: {', '.join(hosts)} =="
    )
    paths: dict[str, Any] = {}
    try:
        if args.present:
            await provision_quadlet(inventory)
            paths = await gather_generator_paths(entries)
        else:
            await deprovision_quadlet(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        located = {name: path for name, path in paths.items() if path}
        missing = sorted(name for name in paths if not paths[name])
        if located:
            print("\n== Quadlet generator located ==")
            for name, path in located.items():
                print(f"{name}: {path}")
        if missing:
            print(
                "\n== Installed, but no Quadlet generator to run (generator-"
                "dependent examples skip these hosts): "
                + ", ".join(missing)
                + " =="
            )
        print(
            f"\n== podman installed, '{QUADLET_USER}' ready "
            "(home exists, linger enabled) =="
        )
    else:
        print(
            "== podman and the admin user removed, linger disabled, Podman "
            "runtime storage cleared =="
        )


if __name__ == "__main__":
    asyncio.run(main())
