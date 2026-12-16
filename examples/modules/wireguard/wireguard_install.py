# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install WireGuard tools with ``wireguard.install_wireguard``.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a real SSH transport:

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``.
2. Snapshot each supported host's WireGuard tool presence and current
   ``net.ipv4.ip_forward`` value before anything changes.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan and makes no host changes).

All three reemote families are covered: Ubuntu, RedHat and Alpine. The apply
runs two branch-free passes: first ``wireguard.install_wireguard(ip_forward=False)``
installs missing tools and leaves IPv4 forwarding untouched, then
``wireguard.install_wireguard(ip_forward=True)`` enables forwarding when it is
disabled. Together they exercise both forwarding branches. Every request
elevates with the family's tool, ``sudo`` on Ubuntu and RedHat and passwordless
``doas`` on Alpine, and ``wireguard.install_wireguard`` selects apt-get, dnf or
apk on the target. It yields commands only for missing tools or disabled IPv4
forwarding, so a converged host is a no-op. Standard kernels already include
WireGuard, so only the user-space ``wg`` and ``wg-quick`` tools are installed.

The script is self-restoring. Its ``finally`` pass removes the WireGuard
packages only on hosts where the tools were originally absent (the example
installed them), and restores ``net.ipv4.ip_forward`` at runtime when the value
was originally something other than ``1``. It never uninstalls provisioned
tools, and it never edits the persistent sysctl configuration. The restore
pass skips hosts whose state was not captured and runs only after a real
apply, never under ``--check``.

This example assumes WireGuard is already provisioned on the hosts: run the
standalone ``provision_wireguard.py --inventory inventory.json --present True``
first. This example does not provision it; it only imports utility functions
such as ``inventory_parser`` from that script.

Edit the inventory file named by ``--inventory`` (e.g. ``inventory.json``) to
target your own machines before running the example.

Run it with::

    uv run python examples/modules/wireguard/wireguard_install.py --inventory inventory.json
"""

import asyncio
import json
import shlex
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
    Shell,
    apk,
    apt,
    dnf,
    format_log,
    format_plan,
    gather_action,
    op,
    run,
    sysctl,
    validate_inventory,
    wireguard,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_wireguard`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_wireguard import SUPPORTED_FAMILIES, inventory_parser, privilege_kwargs

# What ``wireguard.install_wireguard`` installs on each family: its
# ``WireguardInstallCommand`` runs ``apt-get install -y wireguard
# wireguard-tools`` on Ubuntu, ``dnf install -y wireguard-tools`` on RedHat and
# ``apk add --no-cache wireguard-tools`` on Alpine. Module-level tuples so the
# request kwargs stay hashable.
WIREGUARD_UBUNTU_PACKAGES = ("wireguard", "wireguard-tools")
WIREGUARD_REDHAT_PACKAGES = ("wireguard-tools",)
WIREGUARD_ALPINE_PACKAGES = ("wireguard-tools",)

# A branch-free probe of the two states the operation compares against, sent
# through an explicit ``sh -c`` because elevated sudo/doas execute their command
# directly rather than through a shell. It prints one line for tool presence
# (both ``wg`` and ``wg-quick``) and one for IPv4 forwarding, tolerating a host
# without sysctl via /proc.
_PROBE_SCRIPT = (
    "if command -v wg >/dev/null 2>&1 && command -v wg-quick >/dev/null 2>&1; "
    "then printf 'tools=yes\\n'; else printf 'tools=no\\n'; fi; "
    "v=$(sysctl -n net.ipv4.ip_forward 2>/dev/null || "
    "cat /proc/sys/net/ipv4/ip_forward 2>/dev/null || true); "
    "printf 'forwarding=%s\\n' \"$v\""
)


def _shell_command(script: str) -> str:
    """Wrap a compound shell script so an elevated tool executes it via ``sh``."""
    return f"sh -c {shlex.quote(script)}"


PROBE_COMMAND = _shell_command(_PROBE_SCRIPT)

# Each host's pre-demo state, captured before the dry plan: whether WireGuard
# tools were present and the raw net.ipv4.ip_forward value. The restore deploy
# reads only these static snapshots so its two phases agree; offline they are
# empty and the restore builds nothing.
ORIGINAL_TOOLS: dict[str, bool] = {}
ORIGINAL_FORWARDING: dict[str, str] = {}


async def _shell(
    entries: list[dict[str, Any]], command: str
) -> dict[str, Any]:
    """Run one unprivileged ``Shell`` command on fresh hosts, closed in ``finally``."""
    if not entries:
        return {}
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        return await gather_action(hosts, Shell, command=command)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def _raise_on_failure(results: dict[str, Any], command: str) -> None:
    """Raise ``CommandError`` naming the first host whose command failed."""
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, command, result["exit_status"], result["stderr"])


def _parse_probe(output: str) -> tuple[bool, str]:
    """Parse the probe's ``tools=`` and ``forwarding=`` lines."""
    tools = False
    forwarding = ""
    for line in output.splitlines():
        line = line.strip()
        if line == "tools=yes":
            tools = True
        elif line.startswith("forwarding="):
            forwarding = line.removeprefix("forwarding=").strip()
    return tools, forwarding


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install WireGuard tools and enable IPv4 forwarding on this host.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases. The operation probes the host's tools and forwarding state itself
    and yields commands only where it differs from the request.
    """
    yield op(
        wireguard.install_wireguard,
        name="Install WireGuard and enable IPv4 forwarding",
        ip_forward=True,
        **privilege_kwargs(host.family),
    )


def tools_only_deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure WireGuard tools without touching IPv4 forwarding.

    Exercises the ``ip_forward=False`` branch before :func:`deploy` turns
    forwarding on: missing tools are installed, while a host that already has
    them plans no change and its forwarding state is left untouched.
    """
    yield op(
        wireguard.install_wireguard,
        name="Install WireGuard tools without IPv4 forwarding",
        ip_forward=False,
        **privilege_kwargs(host.family),
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Undo the example's changes from the snapshots taken before the demo.

    Removes the family's WireGuard packages only when the probe found them
    absent beforehand; a host that already carried the provisioned tools keeps
    them. Restores ``net.ipv4.ip_forward`` at runtime only when the original
    value was present and not ``1``, leaving sysctl persistence untouched.
    """
    if ORIGINAL_TOOLS.get(host.name) is False:
        if host.family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove example-installed WireGuard packages",
                packages=WIREGUARD_UBUNTU_PACKAGES,
                present=False,
                **privilege_kwargs(host.family),
            )
        elif host.family == "RedHat":
            yield op(
                dnf.packages,
                name="Remove example-installed WireGuard tools",
                packages=WIREGUARD_REDHAT_PACKAGES,
                present=False,
                **privilege_kwargs(host.family),
            )
        elif host.family == "Alpine":
            yield op(
                apk.packages,
                name="Remove example-installed WireGuard tools",
                packages=WIREGUARD_ALPINE_PACKAGES,
                present=False,
                **privilege_kwargs(host.family),
            )
    original_forwarding = ORIGINAL_FORWARDING.get(host.name)
    if original_forwarding and original_forwarding != "1":
        yield op(
            sysctl.setting,
            name="Restore net.ipv4.ip_forward at runtime",
            key="net.ipv4.ip_forward",
            value=original_forwarding,
            persist=False,
            reload=False,
            **privilege_kwargs(host.family),
        )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    supported: list[dict[str, Any]] = []
    restore_needed = False
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        supported = [
            entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
        ]
        unsupported = [
            entry["host"]
            for entry in inventory
            if entry.get("family") not in SUPPORTED_FAMILIES
        ]
        if unsupported:
            print(
                "\n== Skipped (unsupported family): " + ", ".join(unsupported) + " =="
            )
        if not supported:
            print(
                "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
                "nothing to install =="
            )
            return

        # Snapshot tools and IPv4 forwarding before anything changes, so the
        # restore pass undoes only what this example actually installed.
        probe = await _shell(supported, PROBE_COMMAND)
        _raise_on_failure(probe, PROBE_COMMAND)
        for entry in supported:
            name = entry["host"]
            tools, forwarding = _parse_probe(probe[name]["stdout"] or "")
            ORIGINAL_TOOLS[name] = tools
            ORIGINAL_FORWARDING[name] = forwarding
        restore_needed = any(
            ORIGINAL_TOOLS[name] is False
            or (bool(ORIGINAL_FORWARDING[name]) and ORIGINAL_FORWARDING[name] != "1")
            for name in ORIGINAL_TOOLS
        )
        print(
            "\n== Original WireGuard tools and IPv4 forwarding "
            "(captured for the restore pass) =="
        )
        print(
            json.dumps(
                {
                    name: {
                        "tools": ORIGINAL_TOOLS[name],
                        "forwarding": ORIGINAL_FORWARDING[name],
                    }
                    for name in ORIGINAL_TOOLS
                },
                indent=2,
            )
        )

        # --dry: prepare phase only. Facts are gathered over SSH (read-only) so
        # the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(supported, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # First apply pass exercises ip_forward=False: install missing
            # tools only and leave IPv4 forwarding untouched.
            plans, _, _hosts = await run(supported, tools_only_deploy, dry=True)
            print("\n== Tools-only plan (ip_forward=False, --dry) ==")
            print(format_plan(plans))
            plans, report, _hosts = await run(supported, tools_only_deploy)
            print("\n== Run log (tools-only apply phase) ==")
            assert report is not None
            print(format_log(report))

            # Second pass enables IPv4 forwarding with ip_forward=True.
            plans, report, _hosts = await run(supported, deploy)
            print("\n== Run log (forwarding apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # The restore pass runs even when the demo failed midway, handing
            # back the tools and forwarding state the snapshot found. It never
            # runs under --check (nothing was applied) and skips an empty
            # capture. A restore failure must not replace the deploy's own
            # error: print it and exit non-zero only when the deploy succeeded.
            if restore_needed:
                print("\n== Restore pass (undo the example) ==")
                try:
                    _, restore_report, _ = await run(supported, restore_deploy)
                    assert restore_report is not None
                    print(format_log(restore_report))
                except Exception as exc:
                    print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                    if ok:
                        raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
