# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gate a deploy on the Quadlet generator dry-running cleanly.

``quadlet.validate`` runs the located generator against a throwaway output
directory and, with ``strict=True``, fails the command on any diagnostic so broken
Quadlet syntax aborts the deploy before a ``daemon-reload`` reaches systemd. It
reads no state and never reports a change -- it is a check, not a mutation -- and
raises ``OperationError`` when no generator is installed.

**Host prerequisite.** That refusal is what the sweep hit: the generator comes from
the ``podman`` package, which no demo host is handed over with, so the request raised
instead of linting. The script awaits ``provision_generator`` from the sibling
``provision_quadlet.py`` before its deploy, which installs Podman on each
systemd-family host through that family's package manager (idempotent, and it does not
create the ``admin`` rootless user -- ``quadlet.validate`` linted the rootful
``/etc/containers/systemd`` tree here and never touches ``~/.config``). ``OperationError``
is still caught and reported as a line, so a host whose runtime is missing answers
with the refusal rather than a traceback.

The gate exists to protect a ``daemon-reload``, and Quadlet is a systemd
generator, so the request carries ``when=is_systemd_host``: on the ``Alpine``
hosts, which boot OpenRC, there is no generator to dry-run and no daemon to
reload, so they are planned as skipped instead of raising.

The request is flagged ``sudo=True``: the dry-run also walks the
``/run/containers/systemd`` runtime root, whose parent is root-only on the
RedHat family, so an unprivileged ``strict`` gate fails a tree that is actually
clean -- it reads the traversal denials as Quadlet diagnostics (issue #117).

Run it with::

    uv run python examples/modules/quadlet/quadlet_validate.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    op,
    quadlet,
    run,
    validate_inventory,
)

# The Quadlet provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_quadlet`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_quadlet import provision_generator


def is_systemd_host(host: Host) -> bool:
    """Keep the example on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``), never a mutable fact, so
    the prepare and apply phases reach the same eligibility decision. The
    ``Alpine`` family boots OpenRC, which runs no Quadlet generator.
    """
    return host.family in {"Ubuntu", "RedHat"}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Lint the rootful Quadlet tree as root, failing the run on any diagnostic."""
    yield op(
        quadlet.validate,
        name="Lint the quadlet source tree",
        path="/etc/containers/systemd",
        strict=True,
        sudo=True,
        when=is_systemd_host,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Podman is what delivers the generator validate refuses to run without, so
        # install it before the deploy (see provision_quadlet.py).
        print("== Provisioning the podman Quadlet generator (provision_quadlet.py) ==")
        await provision_generator(inventory)
        plans, report, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (dry run) ==")
        print(format_plan(plans))
        assert report is None
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Apply log ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read inventory.json: {exc}")
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"Invalid inventory: {exc}")
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError, OperationError) as exc:
        print(f"Quadlet validation failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
