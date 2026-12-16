# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: protect sudo with ``pam_u2f.enable_pam_u2f_service``.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, and
appends an active ``pam_u2f.so`` rule to ``/etc/pam.d/sudo`` only when no such
rule exists. Existing PAM controls and options are never rewritten.

**Host prerequisite.** Two pieces of host state have to be there before this
rule can be appended safely, and both are probed rather than assumed. The
service file must exist: the operation refuses to create one, because inventing
``/etc/pam.d/<service>`` from nothing is how a host gets locked out. And the
``pam_u2f.so`` module must be installed: PAM treats a module it cannot load as
a failure, so an ``auth required`` line naming an absent module denies sudo to
every user, ``nouserok`` or not. So ``main`` gathers ``FileExists`` and
``PamU2fInstalled`` over every supported inventory host before the deploy, and
the request carries ``when=can_protect``, which reads only those two snapshots
and the family guard. A host that fails either check plans
``[skipped: when guard can_protect]`` instead of failing the run for the hosts
that pass. Naming a service the host actually protects is the operator's
judgement; the demo reports what it found and skips the rest.

This example targets the ``Ubuntu`` and ``RedHat`` families only, so hosts
outside those families (including Alpine) are named on a
``== Skipped (when guard is_supported): ... ==`` line and never contacted.

WARNING: a bad PAM stack can lock out sudo or login. Keep an independent root
shell or console session open, test the rule in a second session, and
understand that remote SSH does not automatically forward a local authenticator.
The restore pass runs from a ``finally`` after the apply attempt and restores
``/etc/pam.d/sudo`` from the pre-demo snapshot (or removes it if it was absent),
gated by the same ``can_protect`` guard so a skipped host is untouched. The
snapshot summary carries metadata only -- file content is never printed.

Run the prepare phase to get a plan; ``--check`` stops after the plan and makes
no host changes. Run it with::

    uv run python examples/modules/pam_u2f/pam_u2f_enable_service.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    FileExists,
    Host,
    InventoryError,
    OperationRequest,
    PamU2fInstalled,
    files,
    op,
    pam_u2f,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_pam_u2f`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from pam_u2f_example_common import (
    SnapshotError,
    describe_snapshot,
    gather_values,
    is_supported,
    run_example,
    snapshot_file,
)
from provision_pam_u2f import inventory_parser, privilege_kwargs

# The PAM service the demo protects and the file that spells it, as constants
# so the pre-deploy probes and the request name the same service.
# ``enable_pam_u2f_service`` derives the path from ``service``/``pam_dir`` the
# same way.
SERVICE = "sudo"
PAM_DIR = "/etc/pam.d"
SERVICE_PATH = f"{PAM_DIR}/{SERVICE}"

# The rule that is appended. ``nouserok`` is what keeps the demo from locking
# anybody out: without it, a user with no entry in the authfile fails the
# required line, and no host here has enrolled keys. The library's own example
# spells the rule the same way.
RULE = "auth required pam_u2f.so authfile=/etc/u2f_mappings cue nouserok"

# Whether ``SERVICE_PATH`` exists, whether ``pam_u2f.so`` is installed, and the
# pre-demo service file snapshot on each host, filled by ``main`` before any
# deploy runs. ``deploy`` and ``restore_deploy`` read only these static
# snapshots, so their prepare and apply phases agree, and offline all are empty
# -- the harness then plans the request as skipped on every host.
SERVICE_FILE: dict[str, bool] = {}
MODULE: dict[str, bool] = {}
PRIOR_SERVICE: dict[str, tuple[str, str, str, str] | None] = {}


def can_protect(host: Host) -> bool:
    """``when`` guard: supported family, service file present, module installed.

    Reads only the static ``SERVICE_FILE``/``MODULE`` snapshots ``main``
    captured before the deploy -- never a mutable fact at request time -- and
    stays a stable module-level function, the two rules that keep the guard's
    answer identical in both phases. An unknown host (an offline run, where the
    snapshots are empty) reads as unready, so the request is skipped rather
    than sent.
    """
    return (
        is_supported(host)
        and SERVICE_FILE.get(host.name) is True
        and MODULE.get(host.name) is True
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Require a registered key plus the usual sudo authentication."""
    yield op(
        pam_u2f.enable_pam_u2f_service,
        name="Require U2F for sudo",
        service=SERVICE,
        rule=RULE,
        pam_dir=PAM_DIR,
        when=can_protect,
        **privilege_kwargs(host.family),
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Restore or remove the PAM service file from the pre-demo snapshot.

    Gated by ``can_protect``: a host where the demo request was skipped is
    left untouched. A host whose service file was present is restored with its
    original content, mode, user and group; an absent one is removed.
    """
    state = PRIOR_SERVICE.get(host.name)
    if state is None:
        yield op(
            files.file,
            name=f"Restore {SERVICE_PATH}",
            path=SERVICE_PATH,
            present=False,
            when=can_protect,
            **privilege_kwargs(host.family),
        )
        return
    content, mode, user, group_name = state
    yield op(
        files.install,
        name=f"Restore {SERVICE_PATH}",
        content=content,
        dest=SERVICE_PATH,
        mode=mode,
        user=user,
        group=group_name,
        when=can_protect,
        **privilege_kwargs(host.family),
    )


async def main(argv: list[str] | None = None) -> None:
    global SERVICE_FILE, MODULE, PRIOR_SERVICE
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        skipped = [host.name for host in all_hosts if not is_supported(host)]
        if skipped:
            print(
                "\n== Skipped (when guard is_supported): "
                + ", ".join(skipped)
                + " =="
            )
        if not any(is_supported(host) for host in all_hosts):
            print(
                "\n== No host in the 'Ubuntu' or 'RedHat' family; "
                "nothing to do =="
            )
            return

        # Probe the two pieces of host state *before* the deploy decides
        # anything about them, and snapshot the service file for the restore
        # pass. The gather helper owns and closes its connections.
        SERVICE_FILE = await gather_values(
            inventory, FileExists, elevated=False, path=SERVICE_PATH
        )
        MODULE = await gather_values(
            inventory, PamU2fInstalled, elevated=False
        )
        print(f"== {SERVICE_PATH} exists, pam_u2f.so installed (the when guard) ==")
        print(
            json.dumps(
                {
                    name: {
                        "service": SERVICE_FILE[name],
                        "module": MODULE[name],
                    }
                    for name in SERVICE_FILE
                },
                indent=2,
                sort_keys=True,
            )
        )
        skipped_guarded = sorted(
            name
            for name in SERVICE_FILE
            if not (SERVICE_FILE[name] and MODULE[name])
        )
        if skipped_guarded:
            print(
                "== Skipped (no service file or no pam_u2f.so): "
                + ", ".join(skipped_guarded)
                + " =="
            )
        PRIOR_SERVICE = await snapshot_file(inventory, SERVICE_PATH)
        print("\n== Original pam service file (captured for the restore pass) ==")
        print(
            json.dumps(
                {
                    name: describe_snapshot(state)
                    for name, state in PRIOR_SERVICE.items()
                },
                indent=2,
                sort_keys=True,
            )
        )
    except SnapshotError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    await run_example(inventory, deploy, check=args.check, cleanup=restore_deploy)


if __name__ == "__main__":
    asyncio.run(main())
