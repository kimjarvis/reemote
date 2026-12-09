# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install a pinned helm with the ``helm`` role.

Run it with::

    uv run python examples/roles/helm.py

Demonstrates the ``helm`` role -- the migration of ``geerlingguy.helm`` --
against every host in ``inventory.json`` that lives in the ``"Ubuntu"`` or
``"RedHat"`` OS family (every request is a family-agnostic ``files`` operation
plus a ``Shell`` probe, so both families run the identical stream; upstream
declares the RedHat family and never Alpine). The role installs a
version-pinned ``helm`` binary: it downloads the release tarball (verified
against a ``sha256`` checksum), extracts it and copies the ``helm`` binary into
place -- but only when the binary is absent or reports a different version.
The variables come from the inventory through
:func:`~reemote.resolve_vars` -- the ``roles.helm`` mapping below overrides the
``HelmVars`` defaults the way ``defaults/main.yml`` does in Ansible -- and the
deploy runs through :func:`~reemote.run_waves <reemote.drivers.run_waves>`,
which drives one resumable generator per host: a ``files.FileExists`` gate on
the binary path, then (when it exists) an ``act(Shell)`` ``helm version``
probe, then the two install requests -- ``files.unarchive`` (a control-side,
checksum-verified fetch and extract) and ``files.copy`` into place.

Two passes demonstrate convergence: the first installs the pinned binary; the
second reads ``helm version``, sees the wanted release and reports no change
anywhere -- it emits no install request at all. The dry pass previews only the
first wave: like ``ansible --check`` without facts (the binary's existence has
not been read), the ``FileExists`` gate is unanswered, so the requests that
depend on it cannot be planned yet.

The role's shipped checksum table covers the recent releases (the current
defaults). This demo installs one of them -- no ``checksums`` var needed. To
adopt a version outside the table, add a pin to the inventory mapping::

    "checksums": [{"version": "v3.1.0", "arch": "amd64",
                   "sha256": "<digest from get.helm.sh>"}]

which is exactly what the role's own test suite does offline against the
simulated driver (``tests/roles/test_helm.py``).

Undoing the demo
----------------

The program does not leave a helm binary on the hosts: like the apache example's
restore pass, ``main`` ends with an undo pass in a ``finally``, so a failed or
interrupted run tears the demo down too. The pass is a plain ``run`` over the
same inventory -- the role installs no package, so the undo is file removals
only: one ``files.file`` for ``bin_path`` (the installed binary, which the
``files.copy`` task created with mode 0755) and one ``files.directory`` per
staging directory the demo's releases extract into (``<staging_dir>/helm-
<version>``, derived with the role's own :func:`~reemote.roles.helm.staging_for`
formula). The tarball itself needs no removal: ``files.unarchive`` spools a URL
``src`` to ``/tmp`` and deletes that spool after extracting. Every request is
fact-gated, so an already-clean host or a re-run plans nothing, and hosts
outside the role's families receive no requests at all.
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
    validate_inventory,
)
from reemote.roles import HelmVars, helm
from reemote.roles.helm import TARGET_FAMILIES, staging_for

# A second target host (of the other family) so the fan-out is visible.
INVENTORY: list[dict[str, Any]] = [
    {
        "host": "helm-dev",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
        "tags": ["dev"],
        # The role's variables, exactly as a play's ``roles:`` entry would
        # carry them. ``resolve_vars`` binds these ``helm``-keyed fields to the
        # ``HelmVars`` model; the rest keep the defaults -- a modern release,
        # ``privilege_escalate=true`` and the shipped checksum.
        "roles": {
            "helm": {
                "version": "v4.3.2",
                "repo_path": "https://get.helm.sh",
                "bin_path": "/usr/local/bin/helm",
            },
        },
    },
    {
        # The same role, on the other target family, pinned to an earlier
        # release of the shipped table -- the stream is identical because every
        # request is a family-agnostic ``files`` operation.
        "host": "helm-ci",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.11",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
        "tags": ["ci"],
        "roles": {"helm": {"version": "v3.22.1"}},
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


# The staging directories the demo's releases extract into: the role's own
# ``staging_for`` formula over every version the inventory sample names, plus
# the model default, which the sample's first host also pins.
_DEFAULTS = HelmVars()
DEMO_VERSIONS = tuple(
    dict.fromkeys(
        [
            _DEFAULTS.version,
            *(
                entry["roles"]["helm"]["version"]
                for entry in INVENTORY
                if entry.get("roles", {}).get("helm", {}).get("version")
            ),
        ]
    )
)
STAGING_DIRS = tuple(
    staging_for(_DEFAULTS.staging_dir, version) for version in DEMO_VERSIONS
)


def undo_helm(host: Host) -> Generator[OperationRequest]:
    """Hand everything the role installed back: the binary and the staging.

    The guard reads only ``host.family`` -- static inventory data -- and every
    request is fact-gated: a host the demo never touched plans nothing.
    """
    if host.family not in TARGET_FAMILIES:
        return
    yield op(
        files.file,
        name=f"Remove {_DEFAULTS.bin_path}",
        path=_DEFAULTS.bin_path,
        present=False,
        sudo=True,
    )
    for staging in STAGING_DIRS:
        yield op(
            files.directory,
            name=f"Remove {staging}",
            path=staging,
            present=False,
            sudo=True,
        )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_helm)
    print("\n== Undo pass: installed binary and extraction staging removed ==")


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
        vars_set = resolve_vars(HelmVars, "helm", loaded)
    except (ValueError, TypeError) as exc:
        print(f"ERROR: invalid helm variables: {exc}")
        raise SystemExit(1) from exc

    inventory = loaded
    deploy = helm(vars_set)  # a plain factory: called, not awaited

    try:
        # Dry pass: the plan stops at the ``FileExists`` gate it cannot answer
        # without contacting the host, so no request is evaluated.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("=== helm dry pass (wave preview) ===")
        print(report.tree())

        # First pass: the ``FileExists`` read closes the first wave; on a
        # fresh host the checksum-pinned extract and the copy follow.
        report, _hosts = await run_waves(inventory, deploy)
        print("=== helm pass 1 (install) ===")
        print(report.tree())

        # Second pass: the same stream, no change anywhere -- the binary is
        # present and reports the pinned version, so the install requests are
        # never emitted.
        report, _hosts = await run_waves(inventory, deploy)
        print("=== helm pass 2 (idempotence) ===")
        print(report.tree())
        demo_ok = True
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: deployment failed: {exc}")
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded binary on an otherwise clean run must fail the program, a
        # teardown hiccup on a failed run must not mask it.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
