# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install and run MailHog with the ``mailhog`` role.

Run it with::

    uv run python examples/roles/mailhog.py

Demonstrates the ``mailhog`` role -- the migration of
``geerlingguy.mailhog`` -- against every host in ``inventory.json`` that
lives in the ``"Ubuntu"`` or ``"RedHat"`` OS family (every request is a
family-agnostic ``files`` operation or ``systemd.service``, so both families
run the identical stream; upstream declares RedHat and never Alpine). The
role downloads the pinned MailHog and mhsendmail release binaries into
``/opt/mailhog`` (control-side, the ``files.download`` stance) and installs
the ``mailhog.service`` systemd unit it then starts and enables. The
variables come from the inventory through
:func:`~reemote.resolve_vars` -- the ``roles.mailhog`` mapping below
overrides the ``MailhogVars`` defaults the way ``defaults/main.yml`` does in
Ansible -- and the deploy runs through
:func:`~reemote.run_waves <reemote.drivers.run_waves>`, which drives one
resumable generator per host: a ``server.Arch`` fact read that picks the
release archives' architecture suffix, then five requests, in the task order
``files.directory``, ``files.download`` x2, ``files.install`` (the rendered
unit), ``systemd.service``.

Two passes demonstrate convergence: the first creates the directory, installs
both binaries and the unit file, and starts and enables the service; the
second plans the same stream and reports no change anywhere -- including no
``daemon-reload``, because the reload is state-gated. The dry pass previews
only the first wave: like ``ansible --check`` without facts (setup has not
run), the host's architecture is unread, so the requests whose URLs depend on
it cannot be planned yet.

The binaries are fetched without a checksum pin -- exactly what the Ansible
role's ``get_url`` tasks do. To ship a different release, set ``version`` /
``mhsendmail_version`` in the inventory mapping; to mirror the archives
elsewhere, set the full ``binary_url`` / ``mhsendmail_binary_url``.

Undoing the demo
----------------

Like the apache example's restore pass and ``helm``'s undo, ``main`` ends with an
undo pass in a ``finally``, so a failed or interrupted run tears the demo down
too. The role installs no package -- it is two release binaries and one unit --
so the pass is the same list backwards, in the doctrine's order: the unit
down-and-disabled, ``/etc/systemd/system/mailhog.service`` removed, a
``systemd.daemon_reload`` so the vanished unit stops being listed, then one
``files.directory(present=False)`` over ``install_dir``, which takes both
binaries with the directory the role created. Nothing else is on the host: no
account (the unit runs as root), no config outside the tree, no repository.

The tree goes rather than the two files because the role built the directory from
nothing, and it is the directory the unit's ``ExecStart`` reads from. Its path
comes from :class:`~reemote.roles.mailhog.MailhogVars` defaults, which is what the
demo ran: the shipped ``inventory.json`` carries no ``roles.mailhog`` mapping and
``main`` passes no call-site overrides, so the sample inventory above and the
defaults agree on ``/opt/mailhog``. Every request but the reload is fact-gated, so
a host that never had MailHog sends one ``systemctl daemon-reload`` and nothing
else -- and the Alpine entry, which the family guard drops, plans nothing at all.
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
    files,
    op,
    resolve_vars,
    run,
    run_waves,
    systemd,
    validate_inventory,
)
from reemote.roles import MailhogVars, mailhog
from reemote.roles.mailhog import SERVICE, TARGET_FAMILIES, UNIT_PATH

# The shape ``inventory.json`` entries take for this role: role variables in
# the ``mailhog`` mapping, keyed by the bare ``MailhogVars`` field names.
# Recognized entry keys: ``host``, ``family``, ``connection``, ``privilege``,
# ``group``, ``tags``; everything else -- here ``roles`` -- is preserved as
# host extra for ``resolve_vars`` to bind.
INVENTORY: list[dict[str, Any]] = [
    {
        "host": "dev-mail",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
        "tags": ["dev"],
        # The role's variables: the upstream defaults, spelled out. Leaving
        # any key out keeps the model default; ``install_dir`` also lands in
        # the unit's ``ExecStart`` line.
        "roles": {
            "mailhog": {
                "install_dir": "/opt/mailhog",
                "version": "1.0.0",
                "mhsendmail_version": "0.2.0",
            },
        },
    },
    {
        # The same role, on the other target family, with nothing in the
        # mapping: every default applies, and the stream is identical because
        # every request is a family-agnostic ``files`` operation or
        # ``systemd.service``.
        "host": "staging-mail",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.11",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
        "tags": ["staging"],
        "roles": {"mailhog": {}},
    },
    {
        # Outside the target families: the role's opening guard returns before
        # its first yield, so this host emits no request, no barrier and no
        # log line at all.
        "host": "legacy-db",
        "family": "Alpine",
        "connection": {
            "address": "192.0.2.12",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
    },
]


# The variables the undo runs on: the model's defaults, which are exactly what
# the demo installed -- no ``mailhog`` mapping in the shipped inventory and no
# call-site overrides, so ``install_dir`` is the path the role wrote.
_UNDO_VARS = MailhogVars()


def undo_mailhog(host: Host) -> Generator[OperationRequest]:
    """Hand MailHog back: unit off, unit file gone, install tree removed.

    Service first, because the unit has to stop before its file goes; the reload
    after both, so systemd forgets the removed unit; the tree last, since the
    running daemon executes from it. The guard reads only ``host.family`` -- static
    inventory data -- so the pass is one barrier-free wave. The reload is the
    baseline's unconditional form and stays that way deliberately: ``run``
    materializes the whole plan before it applies anything, so a ``unit=``-gated
    reload would read the pre-removal state and skip the reload this removal is
    the reason for. Every other request is fact-gated, so a host the demo never
    reached sends only that reload.
    """
    if host.family not in TARGET_FAMILIES:
        return
    yield op(
        systemd.service,
        name="Stop and disable mailhog",
        service=SERVICE,
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        files.file,
        name=f"Remove {UNIT_PATH}",
        path=UNIT_PATH,
        present=False,
        sudo=True,
    )
    yield op(
        systemd.daemon_reload,
        name="Reload systemd after the mailhog unit goes",
        sudo=True,
    )
    yield op(
        files.directory,
        name=f"Remove {_UNDO_VARS.install_dir}",
        path=_UNDO_VARS.install_dir,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_mailhog)
    print("\n== Undo pass: mailhog stopped, its unit and binaries removed ==")


def load_inventory(path: str = "inventory.json") -> list[dict[str, Any]]:
    """Read the inventory JSON dumped by ``reemote hosts show``."""
    return json.loads(Path(path).read_text())


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo finally
    # below: while it is still ``None`` no host was contacted, so there is
    # nothing to hand back. ``demo_ok`` distinguishes the two ways the program
    # can fail -- see the ``finally``.
    inventory: list[dict[str, Any]] | None = None
    demo_ok = False
    try:
        loaded = load_inventory()
        problems = validate_inventory(loaded)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: cannot load inventory: {exc}")
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"ERROR: invalid inventory: {exc}")
        raise SystemExit(1) from exc
    for problem in problems:
        print(f"WARNING: {problem}")

    try:
        vars_set = resolve_vars(MailhogVars, "mailhog", loaded)
    except (ValueError, TypeError) as exc:
        print(f"ERROR: invalid mailhog variables: {exc}")
        raise SystemExit(1) from exc

    inventory = loaded
    deploy = mailhog(vars_set)  # a plain factory: called, not awaited

    try:
        # Dry pass: the plan stops at the ``Arch`` gate it cannot answer
        # without contacting the host, so no request is evaluated.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("=== mailhog dry pass (wave preview) ===")
        print(report.tree())

        # First pass: the ``Arch`` read closes the first wave; the directory,
        # the two binary downloads, the unit file and the service request
        # follow in the next.
        report, _hosts = await run_waves(inventory, deploy)
        print("=== mailhog pass 1 (install) ===")
        print(report.tree())

        # Second pass: the same stream, no change anywhere -- the binaries'
        # content matches what the URLs serve, the unit file is already the
        # rendered text, and the service is up and enabled.
        report, _hosts = await run_waves(inventory, deploy)
        print("=== mailhog pass 2 (idempotence) ===")
        print(report.tree())
        demo_ok = True
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: deployment failed: {exc}")
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between two
        # waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the helm example's undo finally -- a
        # stranded MailHog daemon on an otherwise clean run must fail the
        # program, a teardown hiccup on a run that already failed must not mask it.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
