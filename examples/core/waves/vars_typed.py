# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: typed role variables — ``resolve_vars`` precedence, tuples, typo gates.

A migrated role declares a frozen pydantic ``<Role>Vars`` model with
**unprefixed** fields and reads ``hv = v.for_host(host)`` in its body instead
of spelunking ``host.extra`` (§8). ``resolve_vars(cls, role, inventory,
overrides=...)`` resolves one model per host with a strict three-level
precedence — the model's defaults, then the inventory entry's ``role``
mapping under its ``roles`` key, then call-site overrides — and a key in the
role mapping that names no field raises ``RoleVarsError`` instead of
silently defaulting (§8.2): a misspelled variable must never leave a role
running on a value the operator meant to override.

The traps this file runs for real:

- ``list`` never reaches an ``op(...)``: an inventory JSON array binds onto a
  ``tuple[str, ...]`` field and pydantic *coerces* it, which is what keeps the
  request hashable (``UnhashableArgumentError`` is the alternative);
- a typo inside the ``demo`` role mapping (``pot``) raises ``RoleVarsError``,
  and its message names every valid field — while a top-level entry key
  outside any mapping is simply left for the raw ``host.extra`` channel;
- a bad *value* for a good field name raises pydantic's ``ValidationError`` —
  a different gate with a different fix.

The inventory is loaded from ``inventory.json`` in the current working
directory (validated up front with ``validate_inventory``), then every entry
is decorated **in memory** with a ``demo`` role mapping -- alternating
``port`` between the hosts, so one deploy body demonstrably resolves two
variable sets over SSH. The role installs the (call-site-overridden) package
with the family's own manager and escalation tool (``apt``/``dnf`` + ``sudo``,
``apk`` + passwordless ``doas``), keeps its wave shape with a ``fact``
barrier, and creates ``/srv/waves-demo-<port>`` from the resolved ``port``.

The example undoes itself: a cleanup deploy in a ``finally`` removes both
port directories and uninstalls jq again, on every family.

Run it with::

    uv run python examples/core/waves/vars_typed.py --inventory inventory.json
"""

import asyncio
import copy
import json
import sys
from collections.abc import Generator
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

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
    files,
    op,
    run,
    run_waves,
    validate_inventory,
)
from reemote.modules.server import LinuxDistribution
from reemote.rolevars import RoleVarsError, VarsSet, resolve_vars
from reemote.stages import StageItem, fact

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_waves`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_waves import inventory_parser

# The package manager and the escalation tool per OS family, selected from
# the host's static ``family``: a host is never addressed by a manager it
# does not have, and a stock Alpine image ships no ``sudo`` at all -- only a
# passwordless ``doas``.
PACKAGE_MODULES = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The two ports the demo alternates across the roster, so the resolved
# directories differ per host; cleanup removes both spellings.
PORTS = (9443, 9444)


class DemoVars(BaseModel):
    """The role's variables: frozen, forbidding unknown fields, tuple sequences."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    packages: tuple[str, ...] = ("tar",)
    port: int = 8080


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def deploy(host: Host, v: VarsSet[DemoVars]) -> Generator[StageItem]:
    """Read ``hv = v.for_host(host)`` — never ``host.extra`` by name.

    The resolved model is the role's *only* view of configuration: here every
    host carries an inventory ``demo`` mapping (packages overridden by the
    call site) whose ``port`` alternates across the roster. The ``fact``
    barrier after the first stage keeps the stream wave-shaped, like any real
    role body.
    """
    hv = v.for_host(host)
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install role packages",
        packages=hv.packages,
        **privilege_kwargs(host.family),
    )
    yield fact(LinuxDistribution, name="Which distribution")
    yield op(
        files.directory,
        name=f"Ensure port dir {hv.port}",
        path=f"/srv/waves-demo-{hv.port}",
        **privilege_kwargs(host.family),
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Undo the example: remove both port directories, uninstall jq."""
    for port in PORTS:
        yield op(
            files.directory,
            name=f"Remove port dir {port}",
            path=f"/srv/waves-demo-{port}",
            present=False,
            **privilege_kwargs(host.family),
        )
    yield op(
        PACKAGE_MODULES[host.family],
        name="Uninstall jq",
        packages=("jq",),
        present=False,
        **privilege_kwargs(host.family),
    )


def _decorated(inventory: list[dict]) -> list[dict]:
    """Deep-copied entries, each stamped with an alternating ``demo`` mapping.

    The loaded roster is treated as read-only: the copy carries the role
    mappings the demo needs, and the JSON *array* for ``packages`` is what
    exercises pydantic's coercion onto the tuple field.
    """
    entries = copy.deepcopy(inventory)
    for index, entry in enumerate(entries):
        entry["roles"] = {
            "demo": {"packages": ["jq"], "port": PORTS[index % len(PORTS)]}
        }
    return entries


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))
    if not inventory:
        print("\nEmpty inventory; nothing to do.")
        return

    decorated = _decorated(inventory)

    # Precedence, printed: defaults -> inventory role mapping -> call-site
    # overrides. Every host's packages resolve to the override tuple; the
    # ports alternate because the inventory mappings do.
    v = resolve_vars(DemoVars, "demo", decorated, overrides={"packages": ("jq",)})
    for name, model in v.values.items():
        print(f"{name}: packages={model.packages} port={model.port}")

    ok = False
    try:
        report, _hosts = await run_waves(
            decorated, lambda host: deploy(host, v)
        )
        assert report is not None
        print("\n== Wave tree: one body, two variable sets ==")
        print(report.tree())
        made = sorted(
            entry.name
            for entry in report.merged().log
            if entry.name.startswith("Ensure port dir") and entry.changed
        )
        assert made, made
        print(f"directories created from the resolved ports: {made}")
        ok = True
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed
        # error naming the host and the failing command. Print it -- no
        # traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Undo whatever landed, on every host, whatever happened above. A
        # cleanup failure must not replace the run's own error; a cleanup
        # failure after a successful run still exits non-zero.
        print("\n== Cleaning up: remove the port dirs, uninstall jq ==")
        try:
            await run(inventory, cleanup)
        except Exception as exc:
            print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
            if ok:
                raise SystemExit(1) from exc


    # The typo gate: a key in the role mapping that names no field is a
    # spelling mistake, reported with every valid name -- not silently dropped.
    bad = [
        {
            "host": "web1",
            "family": "RedHat",
            "connection": {"host": "web1.example"},
            "roles": {"demo": {"pot": 1234}},
        }
    ]
    try:
        resolve_vars(DemoVars, "demo", bad)
    except RoleVarsError as exc:
        print(f"\ntypo gate: {exc}")

    # The value gate: a real field with an impossible value is pydantic's
    # ValidationError, not RoleVarsError -- a different mistake, a different
    # message, the same fail-before-any-host-is-touched guarantee.
    # A clean role mapping (the typo above is gone), so the field check
    # passes and the overridden value is what reaches pydantic.
    wrong_type = [
        {
            "host": "web1",
            "family": "RedHat",
            "connection": {"host": "web1.example"},
            "roles": {"demo": {"port": 1234}},
        }
    ]
    try:
        resolve_vars(DemoVars, "demo", wrong_type, overrides={"port": "not-a-number"})
    except ValidationError as exc:
        first = exc.errors()[0]
        print(f"value gate: {first['loc'][0]}: {first['msg']}")


if __name__ == "__main__":
    asyncio.run(main())
