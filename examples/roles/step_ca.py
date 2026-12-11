# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run a Smallstep certificate authority with the ``step_ca`` role.

Run it with::

    uv run python examples/roles/step_ca.py

Demonstrates the ``step_ca`` role -- the migration of
``maxhoesel.smallstep.step_ca`` -- against every host in ``inventory.json``
that lives in the ``"Ubuntu"`` or ``"RedHat"`` OS family (both carry systemd).
The role installs the download prerequisites, creates the ``step`` service
account, fetches a pinned ``step``/``step-ca`` release (verifying each archive
against its published ``checksums.txt``), writes the CA password file,
reconciles the ``STEPPATH`` directory layout and the ``.step`` symlink, runs a
one-time ``step ca init``, and installs and starts the ``step-ca.service``
unit -- restarting it through the role's handler when a fresh binary lands. The
variables come from the inventory through :func:`~reemote.resolve_vars`: the
``roles.step_ca`` mapping below sets :attr:`StepCaVars.ca_name` and
:attr:`StepCaVars.root_password` (both required, mirroring the role's
``check.yml`` assertion) exactly as ``defaults/main.yml`` would in Ansible. The
deploy runs through :func:`~reemote.run_waves`, which drives one resumable
generator per host: a ``control`` ``files.fetch_url`` fetch resolves a
``"latest"`` version through the GitHub releases API, two more pull each
repository's ``checksums.txt`` so the digests are derived rather than
hand-pinned, the task requests share the next wave, and a ``checkpoint``
flushes the ``restart step-ca`` handler for the hosts whose install changed.
Hosts outside the target families (Alpine's OpenRC) emit no request, no barrier
and no log line at all -- the role's opening family guard returns before its
first ``yield``.

Pinning the release keeps the demo deterministic: drop the ``version`` key from
the overrides below to reproduce the role's default ``version: "latest"`` and
watch the ``control`` fetch resolve the concrete tag on the controller before
the download wave. ``tests/roles/test_step_ca.py`` exercises the same stream
offline against a ``SimulatedHost``, monkeypatching the control fetches.

Nothing here is undone at the end: ``step ca init`` refuses to overwrite an
initialized CA, and a live certificate authority is state you generally keep.
The offline test and the dry pass below contact no host and change nothing, so
the safe way to see the plan without approval is the ``dry=True`` preview.
"""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.roles import StepCaVars, step_ca

#: Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
#: They use the model's bare field names -- the same names a ``step_ca`` role
#: mapping in the inventory uses -- and win over it for every host. ``ca_name``
#: and ``root_password`` are required, so an inventory that omitted them still
#: resolves here; pinning ``version`` keeps the run deterministic, and the
#: ``dns_names`` tuple stands in for the ``fqdn``/address names the Ansible
#: role interpolated from facts (deviation D7).
STEP_CA_OVERRIDES: dict[str, Any] = {
    "ca_name": "Reemote Lab CA",
    "root_password": "change-me-in-your-vault",
    "version": "0.28.2",
    "arch": "amd64",
    "dns_names": ("ca.example.internal", "localhost"),
    "address": ":8443",
}


def load_inventory(path: str = "inventory.json") -> list[dict[str, Any]]:
    """Read the inventory JSON dumped by ``reemote hosts show``."""
    return json.loads(Path(path).read_text())


async def main() -> None:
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
            StepCaVars, "step_ca", loaded, overrides=STEP_CA_OVERRIDES
        )
    except (ValueError, TypeError) as exc:
        print(f"ERROR: invalid step_ca variables: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    deploy = step_ca(vars_set)  # a plain factory: called, not awaited

    try:
        # Dry pass: the plan parks on the first ``control`` fetch it cannot answer
        # without the controller reaching GitHub, so the preview shows the
        # prerequisite and account requests and stops before the download wave.
        report, _hosts = await run_waves(loaded, deploy, dry=True)
        print("=== step_ca dry pass (wave preview) ===")
        print(report.tree())

        # First pass: the control fetches resolve the version and digests; the
        # prerequisites, account, binaries, password, directories, symlink, init
        # and unit requests run; the checkpoint flushes the restart handler.
        report, _hosts = await run_waves(loaded, deploy)
        print("=== step_ca pass 1 (install) ===")
        print(report.tree())

        # Second pass: ``install_binaries`` now probes both installed versions and
        # self-silences, ``initialize_ca`` sees an existing ``ca.json`` and does
        # nothing, and the unit and directories are already reconciled -- so the
        # install name reports no change, the handler notifies nobody, and its
        # wave does not exist.
        report, _hosts = await run_waves(loaded, deploy)
        print("=== step_ca pass 2 (idempotence) ===")
        print(report.tree())
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: deployment failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except ValueError as exc:
        # The role body's own hard error: the releases API answered with no
        # usable ``tag_name``, or a checksum file lacked a well-formed digest row
        # for the wanted archive. An unreachable fetch raises OSError instead.
        print(f"ERROR: step_ca version/digest resolution failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except OSError as exc:
        # A control-side fetch (the releases API or a checksum file) could not
        # reach api.github.com/github.com; the role's retries are not reproduced
        # (deviation D2).
        print(f"ERROR: step_ca could not reach GitHub: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
