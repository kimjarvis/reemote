# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: protect sudo with ``pam_u2f.enable_pam_u2f_service``.

The script reads and validates ``inventory.json`` and appends an active
``pam_u2f.so`` rule to ``/etc/pam.d/sudo`` only when no such rule exists. Existing
PAM controls and options are never rewritten.

**Host prerequisite.** Two pieces of host state have to be there before this rule can be
appended safely, and both are probed rather than assumed. The service file must exist:
the operation refuses to create one, because inventing ``/etc/pam.d/<service>`` from
nothing is how a host gets locked out. And the ``pam_u2f.so`` module must be installed:
PAM treats a module it cannot load as a failure, so an ``auth required`` line naming an
absent module denies sudo to every user, ``nouserok`` or not. So ``main`` gathers
``FileExists`` and ``PamU2fInstalled`` over every inventory host before the deploy, and
the request carries ``when=can_protect``, which reads only those two snapshots. A host
that fails either check plans ``[skipped: when guard can_protect]`` instead of failing the
run for the hosts that pass. On this inventory that is a real split: a stock Alpine image
ships no ``sudo`` package and therefore no ``/etc/pam.d/sudo`` (its ``/etc/pam.d`` holds
``chfn``, ``chpasswd``, ``chsh``, ``groupmems``, ``newusers`` and ``shadow-utils``, with
``sshd`` only on 3.22), and one Ubuntu release carries the directory but not the module --
measured, ``pam_u2f.so`` is present on alma10, centos9, ubuntu24 and ubuntu22 and absent
on ubuntu26. Naming a service the host actually protects is the operator's judgement; the
demo reports what it found and skips the rest.

WARNING: a bad PAM stack can lock out sudo or login. Keep an independent root
shell or console session open, test the rule in a second session, and understand
that remote SSH does not automatically forward a local authenticator. Edit the
rule and inventory before running; ``run`` closes every connection it opens.

Run it with::

    uv run python examples/modules/pam_u2f/pam_u2f_enable_service.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    FileExists,
    Host,
    HostConnectionError,
    InventoryError,
    OperationError,
    OperationRequest,
    PamU2fInstalled,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
    op,
    pam_u2f,
    run,
    validate_inventory,
)

# The PAM service the demo protects and the file that spells it, as constants so the
# pre-deploy probes and the request name the same service. ``enable_pam_u2f_service``
# derives the path from ``service``/``pam_dir`` the same way.
SERVICE = "sudo"
PAM_DIR = "/etc/pam.d"
SERVICE_PATH = f"{PAM_DIR}/{SERVICE}"

# The rule that is appended. ``nouserok`` is what keeps the demo from locking anybody
# out: without it, a user with no entry in the authfile fails the required line, and no
# host here has enrolled keys. The library's own example spells the rule the same way.
RULE = "auth required pam_u2f.so authfile=/etc/u2f_mappings cue nouserok"

# Whether ``SERVICE_PATH`` exists, and whether ``pam_u2f.so`` is installed, on each
# host, filled by ``main`` from the ``FileExists`` and ``PamU2fInstalled`` facts before
# any deploy runs. ``deploy`` reads only these static snapshots, so its prepare and
# apply phases agree, and offline both are empty -- the harness then plans the request
# as skipped on every host.
SERVICE_FILE: dict[str, bool] = {}
MODULE: dict[str, bool] = {}

# The escalation tool per OS family: writing the PAM stack needs root, but a
# stock Alpine image ships no sudo at all, only a passwordless doas, so the
# sudo-only spelling that works on Ubuntu and RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def can_protect(host: Host) -> bool:
    """``when`` guard: the host has both the service file and the pam_u2f module.

    Reads only the static ``SERVICE_FILE``/``MODULE`` snapshots ``main`` captured
    before the deploy -- never a mutable fact at request time -- and stays a stable
    module-level function, the two rules that keep the guard's answer identical in
    both phases. An unknown host (an offline run, where the snapshots are empty)
    reads as unready, so the request is skipped rather than sent.
    """
    return SERVICE_FILE.get(host.name) is True and MODULE.get(host.name) is True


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


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Probe the two pieces of host state *before* the deploy decides anything
        # about them: two read-only gathers, on connections this script owns and
        # closes below (``run`` closes only the ones it opens).
        hosts = [Host.from_inventory(entry) for entry in inventory]
        SERVICE_FILE.update(await gather_fact(hosts, FileExists, SERVICE_PATH))
        MODULE.update(await gather_fact(hosts, PamU2fInstalled))
        await asyncio.gather(*(host.aclose() for host in hosts))
        hosts = []
        print(f"== {SERVICE_PATH} exists, pam_u2f.so installed (the when guard) ==")
        print(
            json.dumps(
                {
                    name: {"service": SERVICE_FILE[name], "module": MODULE[name]}
                    for name in sorted(SERVICE_FILE)
                },
                indent=2,
            )
        )
        skipped = sorted(
            name for name in SERVICE_FILE if not (SERVICE_FILE[name] and MODULE[name])
        )
        if skipped:
            print(
                "== Skipped (no service file or no pam_u2f.so): "
                + ", ".join(skipped)
                + " =="
            )
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print(format_plan(plans))
        _plans, report, _hosts = await run(inventory, deploy)
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (
        CommandError,
        HostConnectionError,
        OperationError,
        PrivilegeError,
    ) as exc:
        # ``OperationError`` is the library's host-prerequisite type: the file could
        # also have gone missing between the probe and the apply. Report it as the
        # documented ``ERROR: <message>`` line rather than a traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Release the probe connections if the gather itself was interrupted.
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
