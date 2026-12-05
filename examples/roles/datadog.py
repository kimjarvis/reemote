# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``datadog`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.datadog`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory and validate it up front with ``validate_inventory``.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``datadog`` role mapping (``api_key``, ``site``, ``checks`` and the rest of
   the :class:`~reemote.roles.datadog.DatadogVars` fields) is bound under the
   bare field names. The six
   probe-config variables (``system_probe_config``,
   ``network_config``, etc.) are not model fields yet: they stay top-level
   inventory keys in ``host.extra`` and are read raw by the deploy body.
3. **Await** the factory -- ``datadog(vars_set)`` is ``async def`` because it
   fetches the five signing keys control-side before returning the deploy. That
   IO runs even under ``dry`` (§6.3): this is the one role where ``--dry``
   touches the network.
4. Drive the deploy with ``run_waves``: a ``dry=True`` preview first, then the
   real apply.

Installing and running
----------------------

The role renders YAML with PyYAML, so the ``templates`` extra is required::

    uv run python examples/roles/datadog.py

Or with an explicit extra::

    pip install "reemote[templates]"
    python examples/roles/datadog.py

The control machine needs outbound HTTPS to ``s3.amazonaws.com`` (the signing
keys) and the target needs egress to ``apt.datadoghq.com`` (the agent repo).

**The shipped ``inventory.json`` has no ``datadog`` role mapping**, and the role
fails on a missing key while ``manage_config`` is true (the default, and the
``sanitize-checks`` task of the Ansible role). Rather than stopping there, the
example takes the key from the environment and otherwise runs the role's
install-only path::

    DATADOG_API_KEY=your_key uv run python examples/roles/datadog.py

With no key set, ``DATADOG_OVERRIDES`` below passes ``manage_config: False``
and ``enabled: False`` -- the install-only path without starting an
unconfigured agent. It installs the repository and the agent package, leaves
all agent units stopped and disabled, and emits no config, check or ``conf.d``
request. Supply a key to manage configuration and run the agent::

    "roles": {
        "datadog": {
            "api_key": "YOUR_DATADOG_API_KEY",
            "site": "datadoghq.eu"
        }
    }

``main`` drives the deploy twice: a ``dry=True`` preview first, then the real
apply. The dry pass still fetches the five keys (async factory IO is
unconditional) but parks at the first barrier for host state, so it plans one
wave deep. A converged rerun is the honest preview: run the whole program a
second time and it reports no change and queues no handler.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the agent back too. There is no
inverse run of the role to write: :class:`~reemote.roles.datadog.DatadogVars`
has no uninstall switch, only ``enabled`` and ``manage_config``, which stop the
work without removing anything. The pass therefore names every artifact the demo
leaves, in the order that keeps each one removable.

The units lead. ``systemd.service(running=False, enabled=False)`` on each unit the
role can start -- the three of ``DISABLED_AGENT_UNITS`` plus the sysprobe and
security agents -- so the purge below never races a running daemon and a host
that only ever ran the ``enabled: False`` path plans nothing. Then
``apt.packages(present=False, purge=True)`` retires the agent and
``datadog-signing-keys`` together: ``purge`` so the maintainer scripts run, and
``files.directory`` removes ``/etc/datadog-agent`` anyway, because a configured
run writes ``conf.d`` drop-ins and ``install_info`` that outlive the package.

The repository artifacts come last, the way every copy of this pass in the corpus
orders them: the keyring file under ``/usr/share/keyrings``, then one
``apt.repo`` removal per supported agent series. Both majors are named because
the pass cannot know which one the host's ``agent_major_version`` and
distribution read selected, and an absent source line is the no-op the operation
reports as no change.

Three things stay, each for a reason. ``apt-transport-https`` and ``gnupg`` are
the role's bootstrap pair, the same tooling every other HTTPS apt source on the
host needs. The ``dd-agent`` account and group are created by the agent
package's maintainer scripts, so the purge is what removes them -- the role only
ever appends secondary groups to them. And ``/etc/datadog-agent`` on a host that
ran the role before the demo may hold operator files: the directory is the whole
artifact the demo owns, so taking it is the honest limit, the same one the swap
example documents for its ``absent`` state.
"""

import asyncio
import json
import os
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
    files,
    op,
    resolve_vars,
    run,
    run_waves,
    systemd,
    validate_inventory,
)
from reemote.roles import DatadogVars, datadog
from reemote.roles.datadog import (
    AGENT_REPO_MAJORS,
    AGENT_REPOS,
    CONFIG_DIR,
    SIGNING_KEYS_PACKAGE,
    USR_SHARE_KEYRING,
)

# Call-site ``overrides``: the API key from the environment, or -- with no key
# set -- the role's install-only path. ``manage_config`` false is the
# ``datadog_manage_config: false`` spelling upstream: the repository and agent
# package are still managed, while ``enabled: False`` keeps the unconfigured
# agent stopped and disabled. Every config, check and ``conf.d`` request is
# skipped as well. The inventory's ``datadog`` role mapping still wins for any
# key not named here, and these overrides win over it.
DATADOG_API_KEY = os.environ.get("DATADOG_API_KEY", "")

DATADOG_OVERRIDES: dict[str, object] = (
    {"api_key": DATADOG_API_KEY}
    if DATADOG_API_KEY
    else {"manage_config": False, "enabled": False}
)


# Every unit the demo may have started. Named here rather than
# assembled from ``DISABLED_AGENT_UNITS``, which is the role's own list
# of units to hold stopped -- a different question from the undo's.
_UNDO_UNITS = (
    "datadog-agent",
    "datadog-agent-sysprobe",
    "datadog-agent-process",
    "datadog-agent-trace",
    "datadog-agent-security",
)
# The variables the undo runs on. The flavor is the only field it reads,
# and the demo handed ``resolve_vars`` no inventory mapping for it.
_UNDO_VARS = DatadogVars()


def undo_datadog(host: Host) -> Generator[OperationRequest]:
    """Stop the agent, then remove it, its files and its repositories.

    Five static requests and one loop: nothing here reads a fact, so
    the pass is a single wave. Each request is gated by its own
    operation -- a unit that is not there, a package the database does
    not know, a source line no file holds -- plans no change.
    """
    if host.family != "Ubuntu":
        return
    for unit in _UNDO_UNITS:
        yield op(
            systemd.service,
            name=f"Stop and disable the Datadog unit {unit}.",
            service=unit,
            running=False,
            enabled=False,
            sudo=True,
        )
    yield op(
        apt.packages,
        name="Remove the Datadog agent and its signing keys.",
        packages=(_UNDO_VARS.agent_flavor, SIGNING_KEYS_PACKAGE),
        present=False,
        purge=True,
        sudo=True,
    )
    yield op(
        files.directory,
        name="Remove the agent configuration tree.",
        path=CONFIG_DIR,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the Datadog apt keyring.",
        path=USR_SHARE_KEYRING,
        present=False,
        sudo=True,
    )
    for major in AGENT_REPO_MAJORS:
        yield op(
            apt.repo,
            name=f"Remove the Datadog repository for Agent {major}.",
            src=AGENT_REPOS[major],
            present=False,
            filename=f"ansible_datadog_{major}",
            update_cache=True,
            sudo=True,
        )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the Ubuntu entries the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if not entries:
        print("\n== Undo pass: no Ubuntu entries, nothing to hand back ==")
        return
    await run(entries, undo_datadog)
    print("\n== Undo pass: the agent, its config, its keyring and repos removed ==")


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
        print(
            "== Managed config =="
            if DATADOG_API_KEY
            else "== Install-only (no DATADOG_API_KEY; agent disabled) =="
        )

        # Resolve the role's variables before any host is contacted.
        vars_set = resolve_vars(
            DatadogVars, "datadog", inventory, overrides=DATADOG_OVERRIDES
        )

        # The factory is async: it fetches the five signing keys control-side
        # before returning the deploy. This IO runs even under dry.
        deploy = await datadog(vars_set)

        # Dry preview: one wave deep (parks at the first fact barrier).
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        demo_ok = True
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        # A rejected role variable (pydantic's ValidationError is a ValueError),
        # or the role body's own validation gate (missing api_key, scoped-out
        # apt_repo, removed gpgkey variable).
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded agent on an otherwise clean run must fail the program.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
