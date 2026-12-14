# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install a pinned kubectl with the ``kubectl`` role.

Run it with::

    uv run python examples/roles/kubectl.py

Demonstrates the ``kubectl`` role -- the migration of
``andrewrothstein.kubectl`` -- against every host in ``inventory.json``,
since all three families the inventory schema allows (``Ubuntu``,
``RedHat``, ``Alpine``) are targets: the tasks are family-agnostic Linux
binary management, so every family runs the identical stream. The role
installs a version-pinned ``kubectl`` binary, verified against a
``sha256`` checksum, and links the bare ``kubectl`` name beside it. The
variables come from the inventory
through :func:`~reemote.resolve_vars` -- the ``roles.kubectl`` mapping below
overrides the ``KubectlVars`` defaults the way ``defaults/main.yml`` does in
Ansible -- and the deploy runs through
:func:`~reemote.run_waves <reemote.drivers.run_waves>`, which drives one
resumable generator per host: a ``server.Arch`` fact read that picks the
mirror's architecture name, then three requests, in the task order
``files.directory``, ``files.download_url`` (a control-side, checksum-verified
fetch), ``files.link``.

The stream is identical on every family except for the tool each request asks
for (deviation D6): ``sudo`` on the Ubuntu and RedHat hosts, ``doas`` on the
Alpine one, which ships no sudo at all -- a sudo-only spelling would die there
with ``sh: sudo: not found`` (exit 127). ``become_method`` overrides the family
default (``sudo``, ``doas``, ``su`` or ``none``) and ``privilege_escalate:
false`` asks for nothing; reemote's ``doas`` is passwordless (``doas -n``), so
the Alpine host needs a ``permit nopass`` rule in ``/etc/doas.conf``.

Two passes demonstrate convergence: the first creates the directory,
installs the pinned binary and creates the symlink; the second plans the
same stream and reports no change anywhere. The dry pass previews only the
first wave: like ``ansible --check`` without facts (setup has not run), the
host's architecture is unread, so the requests that depend on it cannot be
planned yet.

The role's shipped checksum table covers the recent releases (the current
defaults). This demo installs one of them -- no ``checksums`` var needed.
To adopt a version outside the table, add a pin to the inventory mapping::

    "checksums": [{"version": "v1.20.0", "arch": "amd64",
                   "sha256": "<digest from dl.k8s.io>"}]

which is exactly what the role's own test suite does offline against the
simulated driver (``tests/roles/test_kubectl.py``).

Undoing the demo
----------------

The program does not leave a kubectl on the hosts: like the apache example's
restore pass, ``main`` ends with an undo pass in a ``finally``, so a failed or
interrupted run tears the demo down too. The pass is a plain ``run`` over the
same inventory -- the role installs no package, so the undo is the removal
direction of its own three requests: ``files.link(present=False)`` on the bare
``kubectl`` name, then ``files.file(present=False)`` on each version-suffixed
binary the demo's releases land (``<install_dir>/kubectl-<ver>``). The
install directory itself stays: ``/usr/local/bin`` ships with the host, and the
role only ever ensured it existed. Each request carries the same escalation the
install used -- the family's default become tool, ``doas`` on Alpine -- and
every one is fact-gated, so an already-clean host or a re-run plans nothing.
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
from reemote.roles import KubectlVars, kubectl
from reemote.roles.kubectl import (
    DEFAULT_BECOME_METHODS,
    TARGET_FAMILIES,
    privilege_kwargs,
)

# A second Ubuntu host so the fan-out is visible in the report tree.
INVENTORY: list[dict[str, Any]] = [
    {
        "host": "k8s-dev",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
        "tags": ["dev"],
        # The role's variables, exactly as a play's ``roles:`` entry would
        # carry them. ``resolve_vars`` binds these ``kubectl_``-prefixed keys
        # to the ``KubectlVars`` fields; the rest keep the model defaults --
        # ``privilege_escalate=true`` and the current release's shipped
        # checksum.
        "roles": {
            "kubectl": {
                "ver": "v1.37.2",
                "mirror": "https://dl.k8s.io/release",
                "install_dir": "/usr/local/bin",
            },
        },
    },
    {
        # The same role, pinned to an earlier release of the shipped table.
        "host": "k8s-ci",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.11",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
        "tags": ["ci"],
        "roles": {"kubectl": {"ver": "v1.36.6"}},
    },
    {
        # A second target family: every request is a family-agnostic files
        # operation, so this RedHat host runs the identical two-wave stream.
        "host": "legacy-db",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.12",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
    },
]


# The binaries the demo installs, in the ``kubectl-<ver>`` shape the role's
# ``get_url`` task writes: every version the inventory sample names, plus the
# model default, which the sample's first host also pins. The bare ``kubectl``
# symlink always points at one of them.
_DEFAULTS = KubectlVars()
DEMO_VERSIONS = tuple(
    dict.fromkeys(
        [
            _DEFAULTS.ver,
            *(
                entry["roles"]["kubectl"]["ver"]
                for entry in INVENTORY
                if entry.get("roles", {}).get("kubectl", {}).get("ver")
            ),
        ]
    )
)
LINK_PATH = f"{_DEFAULTS.install_dir}/kubectl"
BINARY_PATHS = tuple(
    f"{_DEFAULTS.install_dir}/kubectl-{version}" for version in DEMO_VERSIONS
)


def undo_kubectl(host: Host) -> Generator[OperationRequest]:
    """Hand everything the role installed back: the link, then the binaries.

    The link goes first so nothing briefly names an absent target, and the
    escalation is the family's own default tool -- the same ``privilege_kwargs``
    the role's three requests carry. The guard reads only ``host.family`` --
    static inventory data -- and every request is fact-gated: a host the demo
    never touched plans nothing.
    """
    if host.family not in TARGET_FAMILIES:
        return
    privilege = privilege_kwargs(DEFAULT_BECOME_METHODS.get(host.family, "sudo"))
    yield op(
        files.link,
        name=f"Remove {LINK_PATH}",
        path=LINK_PATH,
        present=False,
        **privilege,
    )
    for path in BINARY_PATHS:
        yield op(files.file, name=f"Remove {path}", path=path, present=False, **privilege)


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no target-family entries, nothing to hand back ==")
        return
    await run(entries, undo_kubectl)
    print("\n== Undo pass: pinned binaries and the kubectl link removed ==")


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
        vars_set = resolve_vars(KubectlVars, "kubectl", loaded)
    except (ValueError, TypeError) as exc:
        print(f"ERROR: invalid kubectl variables: {exc}")
        raise SystemExit(1) from exc

    inventory = loaded
    deploy = kubectl(vars_set)  # a plain factory: called, not awaited

    try:
        # Dry pass: the plan stops at the ``Arch`` gate it cannot answer
        # without contacting the host, so no request is evaluated.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("=== kubectl dry pass (wave preview) ===")
        print(report.tree())

        # First pass: the ``Arch`` read closes the first wave; the directory,
        # the checksum-pinned download and the link follow in the next.
        report, _hosts = await run_waves(inventory, deploy)
        print("=== kubectl pass 1 (install) ===")
        print(report.tree())

        # Second pass: the same stream, no change anywhere -- the version-
        # suffixed binary's content matches the pin and the link already
        # points at it.
        report, _hosts = await run_waves(inventory, deploy)
        print("=== kubectl pass 2 (idempotence) ===")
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
