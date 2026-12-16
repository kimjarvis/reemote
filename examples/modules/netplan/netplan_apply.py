# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: activate the netplan configuration with ``netplan.apply``.

Read the target hosts from the inventory file named by ``--inventory`` (e.g.
``inventory.json``) and validate it up front with ``validate_inventory``. Every
request carries ``when=is_netplan_host`` -- the ``Ubuntu`` family only, from
``SUPPORTED_FAMILIES`` in ``provision_netplan.py`` -- and ``sudo=True``. The
script prints each Ubuntu host's configured renderer (the read-only
``NetplanRenderer`` fact, gathered with ``gather_fact``), then plans and applies
a single ``netplan.apply`` request.

``netplan.apply`` is the module's one **stateless** operation: it reads no fact,
always reports a change and always runs, because "the running stack already
matches the disk" is not cheap to observe -- ``netplan status`` is newer than the
generator and reports runtime state, not a hash of it. That is why the namespace
splits writing from applying: ``config`` never applies by itself, so a deploy
expresses the sequencing by yielding ``apply`` as its own request right after
the write, and an unchanged re-run costs one harmless re-render.

The example asks for the **rollback window** (``use_try=True``, ``timeout=30``),
which runs ``netplan try --timeout 30`` instead of ``netplan apply``: netplan
reverts the configuration unless the change is confirmed on the host (or with
``SIGUSR1``/``SIGINT`` from a second channel) within the window. That rollback
is the example's own undo -- it leaves the running stack as it found it. Omitting
``use_try`` gives the direct apply, which is what a scripted re-activation of an
already-known-good configuration wants.

After the apply (or a failure partway through it), the script runs a **resolver
self-check** over the Ubuntu hosts in a ``finally``. A baseline probe before the
apply records any host that already could not resolve; after the run the check
re-probes and repairs only hosts that regressed. ``netplan try``'s revert can
leave the generated ``/run/systemd/network/*.network`` owned root:root instead
of root:systemd-network (seen on Ubuntu 22's netplan), so networkd -- running as
User=systemd-network -- cannot read it and never hands the DNS scope back to
``resolved``; the host still pings an IP and has a route, but every lookup
fails. ``getent hosts pypi.org`` asks the resolver directly, and a regressed host
gets one ``netplan generate && networkctl reload`` (only where
``systemd-networkd`` runs) before a re-probe. A host still nameless after that
repair makes the script exit non-zero when the apply itself succeeded, so an
apply-induced resolver fault cannot leak silently to the examples that run next;
a host already nameless before the apply is left untouched and reported as a
warning. ``--check`` stops before the apply and never runs the probes.

Run the prepare phase to get a plan, and the apply phase to execute it
(``--check`` stops after the plan). This example assumes netplan is already
provisioned -- run
``provision_netplan.py --inventory inventory.json --present True`` first; the
script does not provision it and only imports utility functions from that
helper.

**This operation changes the running network stack.** Re-applying an unchanged
configuration is inert, but applying a *different* one -- especially an address
or default route on the interface carrying this very SSH session -- can sever the
connection. Point ``--inventory`` at a throwaway machine with out-of-band
console access, and read the renderer and the dry-run plan first.

Run it with::

    uv run python examples/modules/netplan/netplan_apply.py --inventory inventory.json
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
    NetplanRenderer,
    OperationRequest,
    PrivilegeError,
    Shell,
    format_log,
    format_plan,
    gather_action,
    gather_fact,
    netplan,
    op,
    run,
    validate_inventory,
)

# The resolver control: one public name the host's resolver must answer for.
# ``getent`` asks the host's NSS/DNS stack only, not an HTTP mirror, so HTTP
# egress policy cannot masquerade as a resolver fault. The read is unprivileged:
# it observes, it never changes anything.
RESOLVER_CONTROL = "pypi.org"
RESOLVER_PROBE_COMMAND = f"getent hosts {RESOLVER_CONTROL}"

# The single repair a host that regressed during the apply is given.
# ``netplan try``'s revert can leave /run/systemd/network/*.network owned
# root:root instead of root:systemd-network (seen on Ubuntu 22's netplan), which
# networkd -- running as User=systemd-network -- cannot read; ``netplan
# generate`` restores the group before ``networkctl reload`` re-reads the links
# and re-attaches the DNS scope. The short pause lets the reconfigure settle
# before the re-probe. ``is-active`` gates it: where the links belong to
# NetworkManager, touching an idle networkd is a no-op at best, so the gate
# exits non-zero with a reason instead of pretending to repair. The whole
# script is passed through ``sh -c`` because the Shell action hands a
# ``sudo=True`` command to sudo directly, which does not interpret shell
# control flow.
NETWORKD_REPAIR_SCRIPT = (
    "if systemctl is-active --quiet systemd-networkd; then "
    "netplan generate && networkctl reload && sleep 2; "
    "else "
    "echo 'systemd-networkd is not active' >&2; exit 1; "
    "fi"
)
NETWORKD_REPAIR_COMMAND = f"sh -c {shlex.quote(NETWORKD_REPAIR_SCRIPT)}"

# The netplan provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_netplan`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_netplan import SUPPORTED_FAMILIES, inventory_parser


def is_netplan_host(host: Host) -> bool:
    """``when`` guard: the host is in ``SUPPORTED_FAMILIES`` (Ubuntu only)."""
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Re-activate the configuration on disk, under a rollback window."""
    yield op(
        netplan.apply,
        name="Apply netplan configuration",
        use_try=True,
        timeout=30,
        sudo=True,
        when=is_netplan_host,
    )


async def _probe_resolver(entries: list[dict[str, Any]]) -> list[str]:
    """Return the hosts that cannot resolve :data:`RESOLVER_CONTROL` right now.

    One unprivileged ``Shell`` action fanned out over ``entries``; the exit status
    is the answer, so a non-zero result is data rather than a raised
    ``CommandError`` (only an unreachable host or a refused credential raises,
    from the fan-out itself). ``gather_action`` closes the connections it opened,
    and the ``finally`` closes every host again so a raise cannot leak a session.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=RESOLVER_PROBE_COMMAND)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return sorted(
        name for name, result in results.items() if result["exit_status"] != 0
    )


async def check_resolver(
    entries: list[dict[str, Any]], baseline_failing: set[str]
) -> list[str]:
    """Probe name service after the apply, repair regressions, report the rest.

    ``baseline_failing`` names the hosts that already could not resolve
    :data:`RESOLVER_CONTROL` before the apply ran. Those hosts are left
    untouched and reported as a warning: an example cannot fix a name service
    that was broken before it started. Only hosts that resolved before and fail
    now are repaired, with one ``netplan generate && networkctl reload``.

    Returns the regressed hosts that still cannot resolve after their one
    repair -- empty when the fleet is healthy or the regression was repaired.
    A repair command that exits non-zero is reported alongside the result;
    transport and escalation errors propagate to the caller.
    """
    failing = set(await _probe_resolver(entries))
    preexisting = sorted(failing & baseline_failing)
    if preexisting:
        print(
            f"== WARNING ({', '.join(preexisting)}): {RESOLVER_CONTROL} did not "
            "resolve before the apply either; leaving the host unchanged ==",
            file=sys.stderr,
        )
    regressed = sorted(failing - baseline_failing)
    if not regressed:
        return []
    print(
        f"== Resolver self-check: no answer for {RESOLVER_CONTROL} on "
        + ", ".join(regressed)
        + ", regenerating and reloading networkd =="
    )
    by_host = {entry["host"]: entry for entry in entries}
    repair = [by_host[name] for name in regressed]
    hosts = [Host.from_inventory(entry) for entry in repair]
    try:
        results = await gather_action(
            hosts, Shell, command=NETWORKD_REPAIR_COMMAND, sudo=True
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    repair_failures = [
        f"{name}: exit {result['exit_status']}"
        + (f" ({result['stderr'].strip()})" if result["stderr"].strip() else "")
        for name, result in sorted(results.items())
        if result["exit_status"] != 0
    ]
    if repair_failures:
        print(
            "== Resolver self-check: repair returned non-zero on "
            + "; ".join(repair_failures)
            + " ==",
            file=sys.stderr,
        )
    still = await _probe_resolver(repair)
    if not still:
        print(
            "== Resolver self-check: name service restored on "
            + ", ".join(regressed)
            + " =="
        )
        return []
    print(
        f"== WARNING ({', '.join(still)}): still cannot resolve {RESOLVER_CONTROL} "
        "after attempting to regenerate and reload networkd; lookups on this host "
        "will fail ==",
        file=sys.stderr,
    )
    return still


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Read the renderer first: a NetworkManager box and a networkd box
        # behave very differently once a configuration is applied. This is an
        # operator advisory, not a deploy branch -- the generator below stays
        # branch-free, since branching a deploy on live state trips the
        # determinism guard.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_netplan_host(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("== Skipping non-Ubuntu hosts: " + ", ".join(skipped) + " ==")

        renderers = await gather_fact(hosts, NetplanRenderer)
        for host in hosts:
            print(f"== {host.name}: renderer = {renderers[host.name] or 'networkd (default)'} ==")

        # --dry: prepare phase only. Facts are gathered over SSH (read-only) so
        # the plan reflects each host's real state; no mutating command is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ubuntu_entries = [
            entry
            for entry in inventory
            if entry.get("family") in SUPPORTED_FAMILIES
        ]
        baseline_failing: set[str] | None = None
        ok = False
        unresolved: list[str] = []
        try:
            # Record the pre-apply baseline before touching the network stack:
            # a host already without name service is a host condition, not an
            # apply-induced regression, and is left untouched below.
            if ubuntu_entries:
                baseline_failing = set(await _probe_resolver(ubuntu_entries))
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # netplan try can leave name resolution broken on the interface it
            # re-configured; repair any regression before the next example runs.
            # A self-check failure must not replace the apply error: report it
            # and exit non-zero only when the apply succeeded.
            if ubuntu_entries and baseline_failing is not None:
                print("\n== Resolver self-check ==")
                try:
                    unresolved = await check_resolver(
                        ubuntu_entries, baseline_failing
                    )
                except Exception as exc:
                    print(
                        f"\nERROR: resolver self-check: {exc}", file=sys.stderr
                    )
                    if ok:
                        raise SystemExit(1) from exc
        if ok and unresolved:
            print(
                f"\nERROR: resolver self-check: still cannot resolve "
                f"{RESOLVER_CONTROL} on " + ", ".join(unresolved),
                file=sys.stderr,
            )
            raise SystemExit(1)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
