# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install and run Prometheus' node_exporter with the ``node_exporter`` role.

Run it with::

    uv run python examples/roles/node_exporter.py

Demonstrates the ``node_exporter`` role -- the migration of
``geerlingguy.node_exporter`` -- against every host in ``inventory.json`` that
lives in the ``"Ubuntu"`` or ``"RedHat"`` OS family (both carry systemd). The
role unpacks the release tarball in
``/tmp``, moves the binary to ``/usr/local/bin``, creates the
``node_exporter`` service account, installs the ``node_exporter.service``
unit, ensures the unit is running and enabled, and verifies the metrics
endpoint answers. The variables come from the inventory through
:func:`~reemote.resolve_vars` -- the ``roles.node_exporter`` mapping below
overrides the ``NodeExporterVars`` defaults the way ``defaults/main.yml`` does
in Ansible -- and the deploy runs through
:func:`~reemote.run_waves <reemote.drivers.run_waves>`, which drives one
resumable generator per host: a ``--version`` probe (an ``act`` barrier), the
download pair (``files.unarchive`` then ``files.copy``) when the binary is
missing or stale, the account/unit/service requests, a ``checkpoint`` that
flushes the restart handler, and a ``server.HttpEndpoint`` fact that fails the
run if the exporter does not serve metrics.

Two passes demonstrate convergence: the first installs and starts everything;
the second probes the installed version, skips both download requests, and
reports no change anywhere -- and its metrics check now reads a running
exporter. The dry pass plans only the leading account request: the body then
parks on the ``--version`` probe, which ``--check`` semantics cannot answer
without contacting the host, so no further request is planned.

Prerequisite -- the service account
-----------------------------------

The unit runs as ``User=node_exporter``, and the role's own ``server.user``
request creates that account: the operation picks its command spelling by
resolving the ``addgroup`` applet to the ``busybox`` binary, so this host --
which carries a ``/usr/bin/busybox`` binary
while ``/usr/sbin/adduser`` is still Debian's Perl script -- answers
``useradd`` rather than the applets (issue #89). Before that fix the role's
request silently missed: the rendered
``adduser -D -h /home/node_exporter -s /sbin/nologin -H node_exporter`` was the
BusyBox option set; the Perl script rejects ``-d`` as ambiguous (``debug``,
``disabled-login``, ``disabled-password``), printed its usage -- and exited 0, so
nothing raised and no account appeared. systemd then failed the unit with
``status=217/USER`` and the metrics check reported no status at
all. The example still creates the account itself, one request ahead of the
role, and still names the backend: ``busybox=False`` renders the
``useradd -d ... -s /sbin/nologin -M`` form without a probe round-trip, so the
prerequisite cannot follow a host's tooling onto the applet spellings. The role's
later request then converges on the existing account ("no change: user
node_exporter already as requested"), and a second run needs no change from
either request.

The override below pins a release, which is the deterministic choice for a
demo run. Drop the ``version`` key to reproduce the role's default
``version: latest``: the body then resolves the current release from the
GitHub API with a control-side ``files.fetch_url`` fetch before deciding
whether to download (see ``tests/roles/test_node_exporter.py`` for the same
stream exercised offline).

Undoing the demo
----------------

Like the apache example's restore pass and ``helm``'s undo, ``main`` ends with an
undo pass in a ``finally``, so a failed or interrupted run -- or one whose
metrics verification raised after every wave was applied -- still hands the host
back. The order is the teardown doctrine: the unit down and off boot, so the
exporter stops holding port 9100; the unit file removed; ``systemd.daemon_reload``
so the vanished unit stops being listed; the installed ``bin_path`` binary; the
one ``/tmp`` staging tree the tarball unpacked into, named through the role's own
:data:`~reemote.roles.node_exporter.archive_dir` formula; then the
``node_exporter`` account and its group -- the example's own prerequisite request
created the account, and ``useradd`` made the same-named primary group
with it, so both come back out, user first.

Two things the pass does not name. There is no package to remove: the role ships a
binary, and the release tarball needs no removal either -- ``files.unarchive``
spools a URL ``src`` to ``/tmp`` and deletes that spool after extracting. And
``/var/lib/node_exporter``, the textfile collector directory the sample
inventory's ``options`` point ``ExecStart`` at, is never created by anything here
(the role only writes the unit line), and the shipped ``inventory.json`` carries no
``node_exporter`` mapping at all, so on a live run even that argument is absent.
Every request but the reload is fact-gated, so a host the demo never installed on
sends only that reload, and the Alpine entry of the sample -- outside the role's
target families -- is dropped by the same guard the undo pass opens with.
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
    scoped,
    systemd,
    validate_inventory,
)
from reemote.modules import server
from reemote.roles import NodeExporterVars, node_exporter
from reemote.roles.node_exporter import SERVICE, TARGET_FAMILIES, UNIT_PATH, archive_dir

#: The account the unit's ``User=`` line names, and the shell the role gives it.
#: Both are the role's own constants -- the prerequisite has to produce exactly
#: the account the role will later check for, or the demo converges on a change.
SERVICE_USER = "node_exporter"
NOLOGIN_SHELL = "/sbin/nologin"


def is_target(host: Host) -> bool:
    """Whether the host belongs to one of the role's target families.

    Reads only the static inventory entry (``host.family``), never a fact, so the
    prerequisite request takes the same branch in the plan and the apply phase --
    and it is the same guard the role's body opens with.
    """
    return host.family in TARGET_FAMILIES


# A second target-family host so the fan-out is visible in the report tree.
INVENTORY: list[dict[str, Any]] = [
    {
        "host": "monitor1",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
        "tags": ["monitoring"],
        # The role's variables, exactly as a play's ``roles:`` entry would
        # carry them. ``resolve_vars`` binds these ``node_exporter``-prefixed
        # keys to the ``NodeExporterVars`` fields; the rest keep the
        # ``defaults/main.yml`` values the model reproduces.
        "roles": {
            "node_exporter": {
                "version": "1.8.2",
                "port": 9100,
                "options": "--collector.textfile.directory=/var/lib/node_exporter",
            },
        },
    },
    {
        # The same role on a second host, with a fixed service uid/gid --
        # the commented ``node_exporter_uid``/``node_exporter_gid`` knobs.
        "host": "monitor2",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.11",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
        "tags": ["monitoring"],
        "roles": {"node_exporter": {"version": "1.8.2", "uid": 940, "gid": 940}},
    },
    {
        # Outside the target families: the role's opening guard returns before
        # its first yield, so this host emits no request, no barrier and no
        # log line at all (Alpine has OpenRC, not systemd).
        "host": "legacy-db",
        "family": "Alpine",
        "connection": {
            "address": "192.0.2.12",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
    },
]

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names -- the same names the inventory's
# ``node_exporter`` role mapping uses -- and win over it for every host.
# Pinning the version here keeps the demo run deterministic; remove it to let
# each host resolve ``latest`` through the GitHub releases API.
NODE_EXPORTER_OVERRIDES = {
    "version": "1.8.2",
}


def load_inventory(path: str = "inventory.json") -> list[dict[str, Any]]:
    """Read the inventory JSON dumped by ``reemote hosts show``."""
    return json.loads(Path(path).read_text())


# The variables the undo runs on: the model under the demo's own call-site
# overrides, which pin the release. ``archive_dir`` therefore names the one
# staging tree the run unpacked -- it could not on a ``latest`` run, whose version
# the role resolves mid-stream from the GitHub API.
_UNDO_VARS = NodeExporterVars(**NODE_EXPORTER_OVERRIDES)
_STAGING_DIR = archive_dir(_UNDO_VARS.version, _UNDO_VARS.arch)


def undo_node_exporter(host: Host) -> Generator[OperationRequest]:
    """Hand the exporter back: unit, binary, staging tree, account.

    Service first so port 9100 is released and nothing is running from the paths
    about to be deleted, the unit file next with the reload right after it so
    systemd forgets the unit, then the installed binary and the staging tree, then
    the account with its group. The guard is the same static ``host.family`` read
    the role's body and the prerequisite request use, so the pass is one
    barrier-free wave. The ``daemon_reload`` is the one unconditional request --
    the baseline form, and the only reload that lands when the whole plan is
    materialized before anything is applied.
    """
    if not is_target(host):
        return
    yield op(
        systemd.service,
        name="Stop and disable node_exporter",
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
        name="Reload systemd after the node_exporter unit goes",
        sudo=True,
    )
    yield op(
        files.file,
        name=f"Remove {_UNDO_VARS.bin_path}",
        path=_UNDO_VARS.bin_path,
        present=False,
        sudo=True,
    )
    yield op(
        files.directory,
        name=f"Remove {_STAGING_DIR}",
        path=_STAGING_DIR,
        present=False,
        sudo=True,
    )
    # The account carries no home directory -- the prerequisite asked for
    # ``ensure_home=False`` and the role for the same (deviation D10) -- so a bare
    # ``userdel`` is the exact inverse, and ``-r`` would reach for a home that
    # this demo never made.
    yield op(
        server.user,
        name="Remove the node_exporter service account",
        user=SERVICE_USER,
        present=False,
        sudo=True,
    )
    yield op(
        server.group,
        name="Remove the node_exporter group",
        group=SERVICE_USER,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the target families the role served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no target-family entries, nothing to hand back ==")
        return
    await run(entries, undo_node_exporter)
    print(
        "\n== Undo pass: node_exporter stopped, its binary, unit and account "
        "removed =="
    )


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
        print(f"ERROR: cannot load inventory: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"ERROR: invalid inventory: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    for problem in problems:
        print(f"WARNING: {problem}")

    try:
        vars_set = resolve_vars(
            NodeExporterVars, "node_exporter", loaded,
            overrides=NODE_EXPORTER_OVERRIDES,
        )
    except (ValueError, TypeError) as exc:
        print(f"ERROR: invalid node_exporter variables: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    inventory = loaded
    deploy_role = node_exporter(vars_set)  # a plain factory: called, not awaited

    def deploy(host: Host):
        # The prerequisite, ahead of the role in the same deploy: the driver
        # applies each request before pulling the next one out of a wave, so the
        # account exists -- and the unit can start -- by the time the role's own
        # ``server.user`` and service requests run.
        yield op(
            server.user,
            name="Create the node_exporter service account",
            user=SERVICE_USER,
            shell=NOLOGIN_SHELL,
            ensure_home=False,
            busybox=False,
            sudo=True,
            when=is_target,
        )
        yield from scoped("node_exporter", deploy_role)(host)

    try:
        # Dry pass: the plan stops at the ``--version`` probe it cannot answer
        # without contacting the host, so no request is evaluated.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("=== node_exporter dry pass (wave preview) ===")
        print(report.tree())

        # First pass: the probe closes the first wave; the download pair (when
        # needed), the account requests, the unit file and the service request
        # follow; the checkpoint flushes the restart handler; the endpoint fact
        # verifies the exporter.
        report, _hosts = await run_waves(inventory, deploy)
        print("=== node_exporter pass 1 (install) ===")
        print(report.tree())

        # Second pass: the probe now reports the pinned version, both download
        # requests are skipped, and nothing else changed -- no handler runs, so
        # the only traffic is the reads and the converged checks.
        report, _hosts = await run_waves(inventory, deploy)
        print("=== node_exporter pass 2 (idempotence) ===")
        print(report.tree())
        demo_ok = True
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: deployment failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except ValueError as exc:
        # The role body's own hard error: the metrics endpoint did not answer
        # 200 with the ``Metrics`` link -- the migration of the role's
        # ``failed_when``. Every wave was already applied when it raised, which
        # is exactly why the teardown lives in a ``finally``.
        print(f"ERROR: node_exporter verification failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above -- the verification failure
        # included, since by then the exporter is installed and running -- or was
        # cut short between two waves by Ctrl-C. Broad ``Exception`` catching,
        # ``demo_ok``-gated re-raise: same contract as the helm example's undo
        # finally.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
