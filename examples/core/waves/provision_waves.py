# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the wave examples' supporting software: nothing.

This is a *usage* example, not part of the library -- and, like the
composition provisioner, it installs nothing. The wave directory demonstrates
the wave driver's own vocabulary -- ``fact``, ``act``, ``checkpoint``,
``control`` and ``scoped`` barriers driven through ``run_waves`` -- and each
example installs the demo packages it needs (``nginx`` on the barrier and
handler examples, ``jq`` on the scoped, relay and typed variables ones) with
the inventory family's own package manager, then removes them again in its
own cleanup deploy. There is therefore no supporting software for this
script to install or uninstall: the suite is self-provisioning and
self-undoing, and every demo artifact is removed again before the script
that created it exits.

The script still brackets a directory sweep, in both directions, with the
same ``--inventory`` / ``--present`` interface as every other directory's
provisioner so the sweep tooling can call it uniformly:

- ``--present True`` validates the inventory, prints the roster, and reads
  one fact per host -- ``LinuxDistribution`` -- so a broken connection or an
  unresolved family fails here, before any example starts. It then probes
  the demo artifact paths (a fixed list below, kept in step with the
  scripts) and fails if any survived an earlier run.
- ``--present False`` is the teardown check after a sweep: the same probe,
  failing the bracket if any demo artifact survived a half-cleaned example.

Both directions are the same read-only probe. Nothing here mutates a host
and no request is elevated. Package presence (``nginx``, ``jq``) is printed
informationally only -- a host may carry them for reasons of its own. The
other example scripts in this directory do not call this script; they only
import utility functions such as :func:`inventory_parser` from here.

The module is importable (``from provision_waves import inventory_parser``)
and also runnable on its own. Pass the inventory file with ``--inventory``
(``-i``) and the desired state with ``--present`` (``-p``), for example::

    uv run python examples/core/waves/provision_waves.py --inventory inventory.json --present True
    uv run python examples/core/waves/provision_waves.py --inventory inventory.json --present False

The basename is deliberately ``provision_waves.py`` rather than
``install.py`` or ``provision.py``: other example directories already own
those module names, and the offline example harness imports every example in
one process, where a reused basename would resolve ``from ... import``
against the wrong directory's cached helper.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    LinuxDistribution,
    PrivilegeError,
    Shell,
    gather_action,
    gather_fact,
    validate_inventory,
)

# Families the wave examples cover. All three demo families take part in the
# scenarios; since nothing is provisioned anywhere, an entry of any other
# family is simply left out of the preflight and never contacted.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def _boolean(value: str) -> bool:
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise argparse.ArgumentTypeError(f"expected True or False, got: {value}")


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser shared by the wave examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


# The demo artifact paths the wave examples write, one entry per script that
# leaves a file or directory behind. The teardown probe below fails the
# bracket when any of them survives a completed sweep, so keep this list in
# step with the scripts: barrier_fact's drop-in, barrier_act's version
# record, checkpoint_handler's greeting, control_fetch's key spool and key
# destinations, dry_one_wave's note, role_outputs_relay's per-family relay
# markers, run_waves_report's app drop-in and state directory,
# scope_two_instances' marker, and vars_typed's two port directories. The
# nginx drop-ins live in two directories because the layout is a family
# fact: ``conf.d`` on Ubuntu and RedHat, ``http.d`` on Alpine, whose stock
# nginx.conf includes ``conf.d`` outside ``http{}`` -- both spellings are
# listed so residue is caught whichever family wrote it.
ARTIFACTS = (
    "/etc/nginx/conf.d/waves-redirect.conf",
    "/etc/nginx/http.d/waves-redirect.conf",
    "/etc/deployed-nginx-version",
    "/etc/nginx/conf.d/waves-greeting.conf",
    "/etc/nginx/http.d/waves-greeting.conf",
    "/tmp/waves-demo-keys",
    "/etc/pki/rpm-gpg/RPM-GPG-KEY-waves-demo",
    "/usr/share/keyrings/waves-demo-archive-keyring.gpg",
    "/etc/apk/keys/waves-demo@example.com.key",
    "/etc/deployed-dry-note",
    "/etc/deployed-relay-debian",
    "/etc/deployed-relay-redhat",
    "/etc/deployed-relay-alpine",
    "/etc/nginx/conf.d/waves-app.conf",
    "/etc/nginx/http.d/waves-app.conf",
    "/var/lib/waves-demo",
    "/etc/deployed-scoped-marker",
    "/srv/waves-demo-9443",
    "/srv/waves-demo-9444",
)

# One POSIX probe per host: list the artifact paths that exist and the demo
# tools present. Plain ``sh`` -- no elevation, safe on every family.
_PROBE = (
    'leftover=""; for p in ' + " ".join(ARTIFACTS) + "; "
    'do [ -e "$p" ] && leftover="$leftover $p"; done; '
    'tools=""; command -v nginx >/dev/null 2>&1 && tools="$tools nginx"; '
    'command -v jq >/dev/null 2>&1 && tools="$tools jq"; '
    'echo "leftover=${leftover:-none}; tools=${tools:-none}"'
)


def _probe_report(raw: str) -> tuple[list[str], str]:
    """Split the probe's ``leftover=...; tools=...`` line into its two fields."""
    fields = {}
    for field in raw.strip().split(";"):
        key, _, value = field.partition("=")
        fields[key.strip()] = value.strip()
    leftover = fields.get("leftover", "none")
    tools = fields.get("tools", "none")
    return (leftover.split() if leftover != "none" else []), tools


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether supporting software should be present (True) or absent (False)",
    )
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
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    hosts = [
        Host.from_inventory(entry)
        for entry in inventory
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    action = "provision" if args.present else "deprovision"
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            f"nothing to {action} =="
        )
        return

    if args.present:
        print(
            "\nNothing to install: the wave examples provision their own demo "
            "packages\n(nginx, jq) and remove them again; this bracket only "
            "preflights the fleet\nand, after a sweep, verifies the teardown."
        )
    else:
        print(
            "\nNothing to uninstall: each example's cleanup deploy removed its "
            "own demo\npackages and artifacts; this bracket only verifies that "
            "the fleet is\nclean again."
        )

    try:
        # Connectivity + family resolution, one fact per host. A failure here
        # names the host, so the sweep stops before any example runs.
        distros = await gather_fact(hosts, LinuxDistribution)
        print("\n== LinuxDistribution per host ==")
        for name, distro in distros.items():
            print(f"{name}: family={distro['family']}")

        # Teardown check after a sweep (and a harmless pre-sweep confirmation
        # that the demo paths are free): read-only, unprivileged.
        residue = await gather_action(hosts, Shell, command=_PROBE)
        print("\n== Demo artifact probe ==")
        dirty = False
        for name, result in residue.items():
            leftover, tools = _probe_report(result["stdout"])
            print(f"{name}: leftover={leftover or 'none'}; tools={tools or 'none'}")
            if leftover:
                dirty = True
                print(
                    f"  ERROR: demo artifact survived on {name}: "
                    + ", ".join(leftover),
                    file=sys.stderr,
                )
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed
        # error naming the host and the failing command. Print it -- no
        # traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if dirty:
        # An example failed to undo itself; fail the bracket so the sweep's
        # ledger records the residue instead of passing it on.
        raise SystemExit(1)
    if args.present:
        print("\n== waves examples ready ==")
    else:
        print("\n== waves teardown done ==")


if __name__ == "__main__":
    asyncio.run(main())
