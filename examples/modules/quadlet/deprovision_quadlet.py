# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the rootless Quadlet user after the quadlet examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_quadlet.py``, reversing its two actions on every systemd host and
clearing the rootful sources the examples write::

    systemctl stop web.service            # from quadlet_service.py
    podman rm -f systemd-web
    rm -f /etc/containers/systemd/web.container
    systemctl stop nginx.service          # from quadlet_unit.py
    podman rm -f systemd-nginx
    rm -f /etc/containers/systemd/nginx.container
    loginctl disable-linger admin         # the linger enable
    userdel -r admin                      # the account and its /home/admin

Each step is elevated, so the driver prefixes it with the family's escalator --
``sudo`` on Ubuntu and RedHat, ``doas -n`` on Alpine.

``provision_quadlet`` creates the ``admin`` principal with ``server.user``
(``create_home=True``, so ``/home/admin`` came with it) and turns lingering on
with one elevated ``loginctl`` action; nothing else -- no unit file, no
repository. The teardown is the same pair flipped: the linger flag
first (``loginctl disable-linger`` is idempotent on an already-lingering-less
user, and it must run while the account still exists for systemd to find its
row), then one ``server.user`` request with ``present=False`` and
``remove_home=True``, which is fact-gated on the same ``Users`` fact the
creator read -- a host without the account sends nothing. Removing the user
also retires its ``systemd --user`` manager's runtime tree (``/run/user/<uid>``
dies with the last session) and, with it, anything the rootless examples left
under ``~/.config/containers/systemd``: the home flag takes the whole
``/home/admin`` directory, Quadlet units included.

There is no package table to reverse here, and the one package the module does install is
deliberately **kept**: ``provision_generator`` puts ``podman`` on the host because the
Quadlet generator ships inside it, and that runtime is shared baseline infrastructure --
the ``podman`` and ``buildx`` example suites drive the same binary, their own boundary
teardowns (``podman/deprovision_podman_runtime.py`` and ``buildx/deprovision_podman.py``)
own its removal, and uninstalling a package is far more disruptive than the account this
script added. Removing it here would also re-create the very drift that left the roster
without a generator.

The Quadlet *sources* the examples write are a different case, and this helper does
remove them -- one level deeper than the file alone. :data:`EXAMPLE_SOURCE_FILES`
names the two files the suite leaves in the rootful generator directory --
``nginx.container`` from ``quadlet_unit.py`` and ``web.container`` from
``quadlet_service.py``. A leftover source is not inert once the runtime is back: the
next ``daemon-reload`` compiles each into a real service, and ``nginx.container``
generates an ``nginx.service`` that **shadows the distro nginx package unit**, which
the Ubuntu demo hosts carry (disabled, preset ``enabled``). Nor is the source alone
the live thing: the unit the generator had already emitted keeps running after the
file goes, and its container keeps publishing ``8080:80`` (issue #125 finding 22 -- a
teardown that only deleted the file left the generated units ``active`` and squatting
on ``:8080``). So :func:`remove_example_units` retires each source in three fact-gated
steps -- stop and disable the generated ``.service``, force-remove the ``systemd-``
container it started, then delete the source -- and each removal chains the
daemon-reload that retires the generated unit for good. Keeping podman installed
therefore stays this helper's job: it is the only teardown that runs at the suite
boundary, while the scripts that write the files are individual examples. Every
request is gated on what the host actually holds (the generated-unit state, the
container listing, the source contents) and elevated with the family's own tool, so a
host missing any of it sends nothing and a clean host is safe to run against. Rootless
leftovers need no equivalent pass: the ``remove_home=True`` below already takes
``~/.config/containers/systemd`` with the home.

The same family scope applies as everywhere else in the suite: provisioning only ran on
the families that boot systemd -- an OpenRC host has no ``loginctl`` to flip and the
quadlet examples never created the account there -- so the teardown reverses the steps
over exactly those entries and contacts nothing else. What the family decides within them
is only *how* each step is elevated, taken from the escalator table the provisioner
exports rather than a second copy of it.

The module is runnable on its own::

    uv run python examples/modules/quadlet/deprovision_quadlet.py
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
    podman,
    quadlet,
    run,
    server,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_quadlet import QUADLET_USER, elevated, is_systemd_entry, privilege_kwargs

# The mirror of the provisioner's LINGER_COMMAND with loginctl's verb flipped,
# wrapped in an ``id`` guard so a host where the account was never created (or
# is already gone) answers exit 0 having changed nothing -- loginctl on a
# unknown user would raise. Disabling a lingering-less user is a no-op.
LINGER_DISABLE_COMMAND = (
    f"sh -c 'if id {QUADLET_USER} >/dev/null 2>&1; then "
    f"loginctl disable-linger {QUADLET_USER}; fi'"
)

# The rootful Quadlet sources the suite's examples write, in
# ``quadlet.DEFAULT_SOURCE_PATH``: ``quadlet_unit.py`` and ``quadlet_service.py``
# respectively. Listed here so the boundary teardown can retire them; a source not
# on the host is a fact-gated no-op, so the list may name a file no current example
# writes.
EXAMPLE_SOURCE_FILES = ("nginx.container", "web.container")


def remove_example_units(host: Host) -> Generator[OperationRequest]:
    """Take each example's generated unit and container down, then drop its source.

    Deleting the ``.container`` file is not the whole retirement. The unit the
    Quadlet generator had already emitted stays ``active`` after the source is gone
    (a ``daemon-reload`` unloads the generator's output but never stops a running
    service), and its container keeps publishing the port it grabbed -- so a
    teardown that only removed the file left ``web.service``/``nginx.service``
    squatting on ``:8080`` and, for the ``nginx`` source, shadowing the distro
    package unit (issue #125 finding 22). Each source therefore now goes in three
    fact-gated steps in reverse dependency order: stop and disable the generated
    ``.service`` (``quadlet.service``, which reads the generated-unit state and
    skips the disable for a generator unit that is not enableable), force-remove
    the ``systemd-`` container that unit started (``podman.container`` with
    ``present=False``), and only then delete the source (``quadlet.unit`` with
    ``present=False``, whose default ``daemon_reload=True`` retires the generated
    unit for good). Deleting under ``/etc/containers/systemd`` and the rootful
    container listing both need root, hence the family's own escalator throughout,
    and a host with none of it present yields no command at all.
    """
    privilege = privilege_kwargs(host.family)
    for filename in EXAMPLE_SOURCE_FILES:
        base = filename.removesuffix(".container")
        yield op(
            quadlet.service,
            name=f"Stop and disable the {base} quadlet service",
            unit=filename,
            state="stopped",
            enabled=False,
            **privilege,
        )
        yield op(
            podman.container,
            name=f"Remove the {base} quadlet container",
            container=f"systemd-{base}",
            present=False,
            **privilege,
        )
        yield op(
            quadlet.unit,
            name=f"Remove the {filename} quadlet source",
            filename=filename,
            present=False,
            **privilege,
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


async def deprovision_quadlet(inventory: list[dict[str, Any]]) -> None:
    """Remove the example Quadlet sources, disable the linger, drop the account.

    The mirror of ``provision_quadlet`` in reverse order, with the sources going
    first: each example's generated unit is stopped and disabled and its container
    removed before the source file is deleted, so the boundary hands the host back
    with nothing still publishing ``:8080`` (see :func:`remove_example_units`). The
    generator must be re-run while the host is still being prepared for reuse. The
    linger action then runs while the user still exists, over the systemd
    entries only (see :func:`is_systemd_entry` -- ``loginctl`` is absent on an OpenRC
    host, and no example wrote a rootful source there either). Within those, the
    action fans out one batch per OS family, because the escalator comes from the
    static family and a sudo-less Alpine cannot honor the ``sudo`` the other families
    use. Same error contract: ``HostConnectionError`` / ``PrivilegeError`` for
    transport and escalation failures, ``CommandError`` naming the host for a failing
    rm, loginctl or userdel, with the command spelled as that family's tool renders it.
    """
    entries = [entry for entry in inventory if is_systemd_entry(entry)]
    if not entries:
        return

    await run(entries, remove_example_units)

    by_family: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        by_family.setdefault(entry["family"], []).append(entry)
    for family, group in by_family.items():
        hosts = [Host.from_inventory(entry) for entry in group]
        try:
            results = await gather_action(
                hosts,
                Shell,
                command=LINGER_DISABLE_COMMAND,
                **privilege_kwargs(family),
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name,
                    elevated(LINGER_DISABLE_COMMAND, family),
                    result["exit_status"],
                    result["stderr"],
                )

    await run(entries, remove_admin_user)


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
        print("\n== No host in the inventory; nothing to deprovision ==")
        return

    skipped = [entry["host"] for entry in inventory if not is_systemd_entry(entry)]
    if skipped:
        print("== Skipped (not a systemd family): " + ", ".join(skipped) + " ==")
    if all(not is_systemd_entry(entry) for entry in inventory):
        print("\n== No systemd host in the inventory; nothing to deprovision ==")
        return

    print(f"== Deprovisioning the '{QUADLET_USER}' quadlet user (deprovision_quadlet.py) ==")
    try:
        await deprovision_quadlet(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(
        "== example quadlet units stopped, containers and sources cleared, "
        f"'{QUADLET_USER}' removed (podman kept as the shared runtime baseline) =="
    )


if __name__ == "__main__":
    asyncio.run(main())
