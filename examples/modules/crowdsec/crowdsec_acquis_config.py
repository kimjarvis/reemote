# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install CrowdSec acquisition YAML with spool-and-install.

``acquis_config`` reads the current raw file through
``CrowdSecAcquisConfigFile`` and yields nothing when it already matches. A change
uploads the complete YAML to a destination-derived temporary spool as the login
user, then installs it under ``sudo`` and reloads CrowdSec. The transfer never
elevates; the install and reload do.

The IO streams are module-level constants so they are rewound and identical in
the prepare and apply phases. Their YAML carries a ``labels`` mapping because
from CrowdSec 1.7 an acquisition item without one is rejected -- the engine
refuses to start with ``acquis.yaml: missing labels``, so a labels-free file
would stop the service the reload at the end of this operation is meant to
refresh. The example exercises the non-default ``path`` and ``mode`` arguments
and both values of ``reload``: one demo file is installed with ``reload=True``
and mode ``0640``, and a second with ``reload=False``. Both write to
demo-scoped paths, so the host's own ``/etc/crowdsec/acquis.yaml`` is never
replaced.

This example assumes CrowdSec is already provisioned on its hosts: run the
standalone ``provision_crowdsec.py --inventory inventory.json --present True``
first. It does not install CrowdSec itself. Every request carries
``when=is_supported`` (the ``Ubuntu`` and ``RedHat`` families the standalone
provisioner serves) and elevates with the family's own tool through
``privilege_kwargs(host.family)``.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, and
snapshots both demo paths through ``CrowdSecAcquisConfigFile`` before planning.
The restore pass runs from a ``finally`` after the apply attempt: a path that
was absent is removed with ``files.file(present=False)``, a path that existed is
rewritten with its prior content via ``files.install``, and ``systemd.service``
reloads the running unit so the engine drops the demo acquisition. Both demo
paths sit outside the default acquisition files (``acquis.yaml`` and
``acquis.d``),
so the install never changes the host's own log capture.

Run the prepare phase to get a plan; ``--check`` stops after the plan and makes
no host changes. Run it with::

    uv run python examples/modules/crowdsec/crowdsec_acquis_config.py --inventory inventory.json
"""

import asyncio
import io
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CrowdSecAcquisConfigFile,
    Host,
    InventoryError,
    OperationRequest,
    crowdsec,
    files,
    op,
    systemd,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_crowdsec`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crowdsec_example_common import gather_values, is_supported, run_example
from provision_crowdsec import inventory_parser, privilege_kwargs

DEMO_PATH = "/etc/crowdsec/reemote-demo-acquis.yaml"
DEMO_MODE = "0640"
NO_RELOAD_PATH = "/etc/crowdsec/reemote-demo-acquis-no-reload.yaml"

# Two stable streams: the first exercises a non-default mode and reload=True,
# the second reload=False with the default mode. Both carry labels.
ACQUIS_CONTENT = io.BytesIO(
    b"filenames:\n  - /var/log/auth.log\n  - /var/log/syslog\nlabels:\n  type: syslog\n"
)
NO_RELOAD_CONTENT = io.BytesIO(
    b"filenames:\n  - /var/log/messages\nlabels:\n  type: syslog\n"
)

# Prior raw text per host for each demo path, filled by ``main`` (``None`` means
# the path was absent). ``restore_deploy`` reads only this static snapshot, so
# its two phases agree, and offline both mappings are empty -- the restore
# removes both demo files.
PRIOR_DEMO_CONTENT: dict[str, str | None] = {}
PRIOR_NO_RELOAD_CONTENT: dict[str, str | None] = {}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Request both demo acquisition configurations and their reload choices."""
    yield op(
        crowdsec.acquis_config,
        name="Install acquisition configuration",
        content=ACQUIS_CONTENT,
        path=DEMO_PATH,
        mode=DEMO_MODE,
        reload=True,
        when=is_supported,
        **privilege_kwargs(host.family),
    )
    yield op(
        crowdsec.acquis_config,
        name="Install acquisition configuration without reload",
        content=NO_RELOAD_CONTENT,
        path=NO_RELOAD_PATH,
        reload=False,
        when=is_supported,
        **privilege_kwargs(host.family),
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Restore both demo paths to their captured prior state and reload.

    Branches only on the pre-demo ``CrowdSecAcquisConfigFile`` snapshots -- so
    the restore pass stays deterministic across its phases. An absent path is
    removed with ``files.file(present=False)``; a path that existed is rewritten
    with its prior content at the default mode. The final ``systemd.service``
    request reloads the running unit (and is a state-gated no-op on a stopped
    one) so the engine returns to the host's original acquisition set.
    """
    prior_demo = PRIOR_DEMO_CONTENT.get(host.name)
    if prior_demo is None:
        yield op(
            files.file,
            name="Remove the demo acquisition configuration",
            path=DEMO_PATH,
            present=False,
            when=is_supported,
            **privilege_kwargs(host.family),
        )
    else:
        yield op(
            files.install,
            name="Restore the original acquisition configuration",
            content=prior_demo,
            dest=DEMO_PATH,
            mode="0644",
            user="root",
            group="root",
            when=is_supported,
            **privilege_kwargs(host.family),
        )
    prior_no_reload = PRIOR_NO_RELOAD_CONTENT.get(host.name)
    if prior_no_reload is None:
        yield op(
            files.file,
            name="Remove the no-reload demo acquisition configuration",
            path=NO_RELOAD_PATH,
            present=False,
            when=is_supported,
            **privilege_kwargs(host.family),
        )
    else:
        yield op(
            files.install,
            name="Restore the original no-reload acquisition configuration",
            content=prior_no_reload,
            dest=NO_RELOAD_PATH,
            mode="0644",
            user="root",
            group="root",
            when=is_supported,
            **privilege_kwargs(host.family),
        )
    yield op(
        systemd.service,
        name="Reload CrowdSec after the acquisition cleanup",
        service="crowdsec",
        running=None,
        reloaded=True,
        when=is_supported,
        **privilege_kwargs(host.family),
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    global PRIOR_DEMO_CONTENT, PRIOR_NO_RELOAD_CONTENT
    PRIOR_DEMO_CONTENT = await gather_values(
        inventory, CrowdSecAcquisConfigFile, path=DEMO_PATH
    )
    PRIOR_NO_RELOAD_CONTENT = await gather_values(
        inventory, CrowdSecAcquisConfigFile, path=NO_RELOAD_PATH
    )
    print("\n== Original acquisition files (captured for the restore pass) ==")
    print(
        json.dumps(
            {
                DEMO_PATH: PRIOR_DEMO_CONTENT,
                NO_RELOAD_PATH: PRIOR_NO_RELOAD_CONTENT,
            },
            indent=2,
            sort_keys=True,
        )
    )

    await run_example(inventory, deploy, check=args.check, cleanup=restore_deploy)


if __name__ == "__main__":
    asyncio.run(main())
