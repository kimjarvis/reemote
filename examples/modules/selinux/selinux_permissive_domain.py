# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Carve a per-domain SELinux exception with ``selinux.permissive_domain``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and parse
   it as JSON -- an inventory is just a list of dictionaries, which is exactly what
   JSON expresses -- then validate it up front with ``validate_inventory`` so a
   malformed file fails with an ``InventoryError`` naming the offending entry, *before*
   any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``). Each plain ``Host``
lazily opens an asyncssh connection from its ``connection`` data, gathers
facts and runs commands for real, and ``run`` closes those connections when
it finishes.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

``selinux.permissive_domain`` is a reemote original (the baseline ships no
permissive-domain operation): it adds or removes one domain from the
permissive list -- here ``httpd_t``, the web server's domain -- so its
denials are logged but not enforced while the rest of the system stays
enforcing. When troubleshooting a service this is the safe alternative to
``selinux.mode(mode="permissive")``, which disables enforcement
*everywhere*: the exception is one domain wide, persistent (it lives in
the policy store, not the runtime mode), and auditable through the
``PermissiveDomains`` fact.

With ``present=True`` (the default) an enforcing domain is added
(``semanage permissive -a``); ``present=False`` removes it (``-d``),
returning the domain to full enforcement. Idempotence reads the
``PermissiveDomains`` fact: the deploy walks every branch in order -- it
adds the exemption and repeats the request (second a no-op in apply
through the fresh per-step fact cache), then removes the exemption and
repeats the remove (also a no-op). Leave out the remove requests (or keep
only the add pair) to keep the domain permissive while you work.

Why the undo below is belt-and-braces: ``semanage permissive -l`` -- the
fact's read -- queries the root-owned policy store, which an enforcing
host denies the login user outright; the ``PermissiveDomains`` fact
re-runs that listing elevated when the denial comes back, so the
gated removal genuinely sees the exemption the demo added. The script
still undoes through an *unconditional* elevated ``Shell`` action: if the
demo failed between the add and its own remove request, no fact-gated
step would run at all, and a bare ``-d || true`` enforces the domain
regardless of what the store lists.

``semanage permissive`` writes the root-owned policy store, so every
request is flagged ``sudo=True`` and the driver elevates its commands over
SSH.

Every request carries ``when=is_redhat``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``\"family\"`` key of the inventory entry -- and is a stable module-level function, so
the prepare and apply phases reach the same skip decision. The driver skips a rejected
request without materializing it, so on hosts outside the ``"RedHat"`` family neither
the commands nor the facts behind them run, and plan and log render the step as
``[skipped: when guard is_redhat]`` in its lockstep slot.

The script assumes the supporting SELinux tooling is already provisioned on
its hosts: run the standalone ``provision_selinux.py --inventory inventory.json
--present True`` first. It does not provision the tooling itself. It reads the
inventory file named by ``--inventory`` (e.g. ``inventory.json``), validated
up front with ``validate_inventory``. After printing the prepare-phase plan
``--check`` stops before the apply run, so no host is changed.

The host is returned to the permissive state it was found in: ``main`` first
reads the exempt list *elevated* -- one ``Shell`` action running the
``PermissiveDomains`` command with ``sudo=True`` -- and records per host
whether ``httpd_t`` was already exempt. A ``finally``-driven undo then runs
``semanage permissive -d httpd_t || true`` elevated on hosts where the domain
was enforcing before and ``semanage permissive -a httpd_t || true`` on hosts
where it was already exempt, unconditionally and without any gated fact read
in between, so even an interrupted demo returns them to the captured state.
In ``--check`` mode the read-only probe still runs, but the undo pass is
skipped because nothing was changed.

Run it with::

    uv run python examples/modules/selinux/selinux_permissive_domain.py --inventory inventory.json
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
    OperationRequest,
    PermissiveDomains,
    PrivilegeError,
    Shell,
    format_log,
    format_plan,
    gather_action,
    op,
    run,
    selinux,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_selinux`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_selinux import inventory_parser

# The domain to exempt while troubleshooting: the web server's.
PERMISSIVE_DOMAIN = "httpd_t"

# Whether the domain was already permissive before the demo ran, captured
# *elevated* by ``main`` (the policy store denies the unprivileged
# listing; the capture rides the elevated action directly instead of
# spending a connection tier on the fact's escalation). The
# undo filters on this static snapshot, and offline it is empty -- nothing
# is undone.
ORIGINAL_PRESENCE: dict[str, bool] = {}

def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family == "RedHat"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Make httpd_t permissive, then enforce it again, with repeats.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    It adds the exemption and repeats it (apply-phase no-op), then removes
    the exemption and repeats the remove (apply-phase no-op), demonstrating
    both directions of the state machine.

    ``semanage permissive`` writes the policy store, so all requests are
    flagged ``sudo=True`` and the driver elevates their commands over SSH.
    """
    yield op(
        selinux.permissive_domain,
        name="Make httpd_t permissive",
        domain=PERMISSIVE_DOMAIN,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.permissive_domain,
        name="Re-make httpd_t permissive (no-op)",
        domain=PERMISSIVE_DOMAIN,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.permissive_domain,
        name="Enforce httpd_t again",
        domain=PERMISSIVE_DOMAIN,
        present=False,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.permissive_domain,
        name="Re-enforce httpd_t again (no-op)",
        domain=PERMISSIVE_DOMAIN,
        present=False,
        sudo=True,
        when=is_redhat,
    )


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

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")

        # Capture the exempt list *elevated*: actions have no ``when``, so
        # the filtered host list is the guard. Each gather_action call
        # re-connects the hosts and closes them again when it finishes.
        ORIGINAL_PRESENCE.clear()
        probe = await gather_action(
            hosts, Shell, command=PermissiveDomains.COMMAND, sudo=True
        )
        ORIGINAL_PRESENCE.update(
            {
                name: PERMISSIVE_DOMAIN
                in PermissiveDomains.parse(result["stdout"].splitlines())
                for name, result in probe.items()
            }
        )
        print("\n== Domain already permissive (captured for the undo) ==")
        print(json.dumps(ORIGINAL_PRESENCE, indent=2))

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo runs even when the demo failed midway -- a partially
        # applied ``semanage permissive -a`` is still enforced back down. It
        # targets only the hosts whose elevated capture showed the domain
        # enforcing before, and never trusts a fact read: an unconditional
        # ``-d || true`` (absent exemption exits non-zero, which the
        # swallow turns into "already enforcing again").
        targets = [
            host for host in hosts if ORIGINAL_PRESENCE.get(host.name) is not None
        ]
        if targets and not args.check:
            print(f"\n== Restore pass (restore {PERMISSIVE_DOMAIN} permissive state) ==")
            groups = (
                (
                    "enforcing",
                    [h for h in targets if ORIGINAL_PRESENCE[h.name] is False],
                    f"semanage permissive -d {PERMISSIVE_DOMAIN} || true",
                ),
                (
                    "permissive",
                    [h for h in targets if ORIGINAL_PRESENCE[h.name] is True],
                    f"semanage permissive -a {PERMISSIVE_DOMAIN} || true",
                ),
            )
            results = {}
            try:
                for _label, group, command in groups:
                    if group:
                        results.update(
                            await gather_action(
                                group, Shell, command=command, sudo=True
                            )
                        )
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed undo leaves the domain in the wrong state -- a
                # security state change -- so it must exit non-zero even when
                # the demo itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc
            for name, result in results.items():
                print(f"{name}: exit={result['exit_status']}")


if __name__ == "__main__":
    asyncio.run(main())