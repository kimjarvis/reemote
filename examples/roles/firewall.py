# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``firewall`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.firewall`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``firewall`` role mapping (``allowed_tcp_ports``, ``additional_rules``,
   ``state`` and the rest of the :class:`~reemote.roles.firewall.FirewallVars`
   fields) is bound under the bare field names, the call-site
   ``FIREWALL_OVERRIDES`` below wins over them, and a bad value raises before
   any host is contacted.
3. Build the deploy -- ``firewall(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: its ``creates=`` gate, its first-run flush and its
   configure checkpoint are barriers *inside* the body, not separate ``run()``
   calls. ``run_waves`` owns the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

The call-site ``overrides`` channel
-----------------------------------

``FIREWALL_OVERRIDES`` (a trimmed TCP port list and one ``8080 -> 80`` forward)
is handed to ``resolve_vars`` and wins over the inventory's ``firewall`` role
mapping for every host. Overrides and the inventory mapping both use the
model's bare field names -- there is no key prefix anywhere -- so
``roles.firewall.allowed_tcp_ports`` in the inventory and
``allowed_tcp_ports`` here set the same field. Precedence is model defaults <
inventory role mapping < these overrides. The shipped ``inventory.json`` carries
no ``firewall`` role mapping, so these overrides decide the rule set: ports 22,
80 and 443 stay open and host traffic to ``8080`` is redirected to ``80``.

Installing and running
----------------------

The role renders its ``firewall.bash`` script control-side with Jinja2, so it
needs the template extra::

    pip install "reemote[templates]"

Run it with::

    uv run python examples/roles/firewall.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep
-- ``run_waves`` plans the package request, parks on the ``FileExists`` barrier
and stops (``barrier: ... -> unknown until run``), gathering facts over SSH but
applying nothing. A converged rerun is the honest preview: run the whole
program a second time and it reports no change and queues no restart, because
the package is installed, the script and the unit file are byte-identical, the
mode matches, and the unit is running and enabled with no daemon reload pending.

One caution before you run it against a live machine: the role *is* a firewall.
On a host that has never run it, the first pass flushes the current rules and
installs one that drops everything except the ports you opened -- keep your SSH
port (``22`` by default) in ``allowed_tcp_ports``.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave. On a RedHat host every task
is the same request except the package one, which ``dnf.packages`` carries in
place of ``apt.packages`` -- exactly what Ansible's generic ``package:`` module
resolved to there.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the host back too. The role's
own switches cannot do it: ``state: "stopped"`` and ``enabled: False`` are the
most an inverse run can ask, and they leave both the unit and the script
installed. The pass is explicit, in the order that keeps the unit removable.

The service goes first -- ``running=False`` before ``enabled=False`` in the same
request -- because a unit that is still active owns the ruleset the script
installed, and because disabling it is what stops ``/etc/firewall.bash`` running
again at the next boot. Then the demo's own nat redirects are deleted: one
``iptables -t nat -D`` per forwarded port per chain, the exact inverse of the
two ``-I`` lines the script rendered, matched against the loaded ruleset rather
than assumed -- so a host that never carried them plans nothing. Then the unit
file, then the script, then ``systemd.daemon_reload`` so the manager forgets a
unit whose file is gone.

The redirects are the one part of the ruleset worth removing by hand: they
rewrite traffic for services that never asked for it, so the next postinst that
binds ``8080`` finds its port answering on the redirected ``80`` instead. The
rest of the loaded ruleset is left exactly as the demo left it. The
pre-deployment rules are unknowable -- the role itself flushed them on its first
run, which is why its ``flush_rules_and_chains`` default exists -- and reemote
has no snapshot to write back. Issuing ``iptables -F`` would not restore the
earlier state either: the demo's script sets the chains' policies to ``DROP``,
so clearing the rules without replacing those policies with a default accept
would lock out the very SSH session running the undo. What survives is the
filter half of the ruleset, not the software: on the next boot nothing
re-applies it, and the distribution's own firewall takes over again.

``iptables`` itself stays. It is the one package the role's generic
``package:`` task names, it is preinstalled on some of the target families, and
the host's own firewall service needs it, so removing it would be the kind of
shared-toolchain teardown this corpus declines everywhere else.
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    VarsSet,
    files,
    iptables,
    op,
    resolve_vars,
    run,
    run_waves,
    systemd,
    validate_inventory,
)
from reemote.roles import FirewallVars, firewall
from reemote.roles.firewall import (
    FIREWALL_SCRIPT,
    FIREWALL_UNIT,
    SERVICE_NAME,
    TARGET_FAMILIES,
)

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names (``allowed_tcp_ports``,
# ``forwarded_tcp_ports``) -- the same names the inventory's ``firewall`` role
# mapping uses -- and win over it for every host. A forwarded port is the same
# ``{src, dest}`` mapping the role's own variable took; ``resolve_vars``
# validates it into a frozen ``ForwardedPort``, so the tuple stays hashable and
# an unquoted YAML int port becomes the string the script renders.
FIREWALL_OVERRIDES = {
    "allowed_tcp_ports": ("22", "80", "443"),
    "forwarded_tcp_ports": ({"src": 8080, "dest": 80},),
}


def undo_firewall(
    vars_set: VarsSet[FirewallVars],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Build the undo deploy: stop the unit, delete the redirects, remove the files.

    The factory closes over the same resolved variables the apply used, so each
    delete names exactly the rule the script inserted: one ``iptables -t nat -D``
    per forwarded port per chain, the twin of the template's ``-I`` pair. Every
    delete gates on the ``IptablesRules`` fact, so a host that never carried the
    rule -- a preview-only host, or one whose rules a reboot dropped -- plans
    nothing.

    No barrier: the forwarded ports come from the resolved vars, and the two
    paths and the unit name are the role's frozen constants. Each operation
    gates itself on host state except the ``daemon_reload``, which keeps the
    baseline's unconditional form -- the only kind that still reloads when the
    plan is materialized before anything is applied. So a host the demo only
    previewed sends that reload and nothing else.
    """

    def deploy(host: Host) -> Generator[OperationRequest]:
        if host.family not in TARGET_FAMILIES:
            return
        forwarded = vars_set.for_host(host)
        yield op(
            systemd.service,
            name="Stop and disable the firewall service.",
            service=SERVICE_NAME,
            running=False,
            enabled=False,
            sudo=True,
        )
        # The template's nat half inverted: the same match spec, deleted from
        # both chains. ``extras`` carries the ``--dport`` text verbatim -- a
        # forwarded port is the role's free string, so a range must render as
        # the script wrote it -- and ``to_ports`` renders as the canonical
        # ``--to-ports`` the fact compares.
        for protocol, ports in (
            ("tcp", forwarded.forwarded_tcp_ports),
            ("udp", forwarded.forwarded_udp_ports),
        ):
            for port in ports:
                yield op(
                    iptables.rule,
                    name=f"Delete the {protocol} {port.src} redirect from PREROUTING.",
                    chain="PREROUTING",
                    jump="REDIRECT",
                    table="nat",
                    protocol=protocol,
                    extras=f"--dport {port.src}",
                    to_ports=port.dest,
                    present=False,
                    sudo=True,
                )
                yield op(
                    iptables.rule,
                    name=f"Delete the {protocol} {port.src} redirect from OUTPUT.",
                    chain="OUTPUT",
                    jump="REDIRECT",
                    table="nat",
                    protocol=protocol,
                    extras=f"--dport {port.src}",
                    to_ports=port.dest,
                    out_interface="lo",
                    present=False,
                    sudo=True,
                )
        yield op(
            files.file,
            name="Remove the firewall unit file.",
            path=FIREWALL_UNIT,
            present=False,
            sudo=True,
        )
        yield op(
            files.file,
            name="Remove the firewall script.",
            path=FIREWALL_SCRIPT,
            present=False,
            sudo=True,
        )
        yield op(
            systemd.daemon_reload,
            name="Reload systemd after removing the firewall unit.",
            sudo=True,
        )

    return deploy


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the two families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    # The same resolution the apply used -- the deletes must name the very
    # redirects the script inserted. ``main`` validated these variables before
    # any host was contacted, so a raise here means the apply never ran.
    vars_set = resolve_vars(
        FirewallVars, "firewall", inventory, overrides=FIREWALL_OVERRIDES
    )
    await run(entries, undo_firewall(vars_set))
    print(
        "\n== Undo pass: the firewall unit stopped, its nat redirects deleted, "
        "its file and its script removed =="
    )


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

        # Resolve the role's variables before any host is contacted: the
        # inventory's firewall role mappings, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            FirewallVars, "firewall", inventory, overrides=FIREWALL_OVERRIDES
        )
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = firewall(vars_set)

        # Dry preview: one wave deep. Facts are still gathered over SSH
        # (read-only) so the plan reflects each host's real pre-deployment
        # state, but the run parks on the FileExists barrier and applies nothing.
        # run_waves owns the hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH, each barrier closing its own wave.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        demo_ok = True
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
    except (ValueError, TypeError) as exc:
        # A rejected role variable (pydantic's ValidationError is a ValueError)
        # or a malformed custom template path. Both are raised before the
        # configure wave is built, so nothing is half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including the
        # body's own raise when the first-run flush exits non-zero. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded unit file re-applies a demo firewall at the next boot.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
