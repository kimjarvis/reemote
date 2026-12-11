# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``wireguard`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.wireguard`; this script is the runnable artifact -- a plain
``main()`` with no shared runner and no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` naming the offending entry
   before any host is contacted.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``wireguard`` role mapping is bound under the bare field names
   (``interface``, ``address``, ``peers``, ``service_state`` ...), the
   call-site ``WIREGUARD_OVERRIDES`` below wins over them, and a bad value
   raises before any host is contacted.
3. Build the deploy -- ``wireguard(vars_set)`` is the role's whole task list,
   one resumable per-host generator -- and drive it with ``run_waves``. The
   role's ``wg --help`` syncconf probe, its public-key read and its
   configure-wave checkpoint are barriers *inside* the body, not separate
   ``run()`` calls; ``run_waves`` owns the connections and closes them.

Unlike the pytest suite -- which injects ``SimulatedHost`` and never touches
the network -- this example uses the default factory (``Host.from_inventory``),
so each host really installs ``wireguard``/``wireguard-tools``, generates the
interface keypair on-target, writes ``/etc/wireguard/<interface>.conf`` and
brings ``wg-quick@<interface>`` up over SSH. Edit ``inventory.json`` to target
your machines.

The variables, and why peers are typed data
-------------------------------------------

``WIREGUARD_OVERRIDES`` configures one interface (``wg0`` at
``10.112.0.1/24``) with a single demonstration peer. The Ansible role derived
every ``[Peer]`` block from ``hostvars`` across the play -- each host's
generated public key shared so every other host could render it. reemote has
no cross-host channel inside one deploy, so this role instead *publishes* each
host's public key as :class:`~reemote.roles.wireguard.WireguardOutputs`
(``out = yield from scoped("wireguard", wireguard(v))(host)``; see
``examples/roles/composing_roles.py`` for that pattern) and takes the mesh as
inventory data here. The private key is generated once on the target and never
travels to the controller, so nothing sensitive appears in the plan or the log.

An optional second ``OVERRIDES``-style tweak: set ``endpoint`` on a host to get
the ``ListenPort`` line (the migrated template gate), and a peer may omit
``allowed_ips`` to fall back to its ``address`` as a host route.

Taking the tunnel back down
---------------------------

The program ends with a teardown pass in a ``finally``: the same role, the
same driver, ``STOP_OVERRIDES`` (``service_state="stopped"``,
``service_enabled=False``). The role converges its own change -- the final
service task stops and disables ``wg-quick@wg0`` -- so the machine is left
with the package installed, the configuration and key preserved on-target,
and no live tunnel. It runs even when the demo pass is interrupted, and on an
already-stopped host the fact-gated requests report no change. Deleting
``/etc/wireguard/wg0.conf`` by hand is the only step this deliberately does
not automate: the key file beside it is the host's identity, and the role
never rotates it.

Installing and running
----------------------

The role renders the configuration with plain Python -- no template extra is
needed::

    pip install reemote

Run it with::

    uv run python examples/roles/wireguard.py

``main`` drives the demo deploy twice, exactly like an operation example -- a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep
-- ``run_waves`` plans the install requests and parks on the ``wg --help``
barrier (``barrier: wg --help -> unknown until run``), gathering state over SSH
but applying nothing. Convergence is what each apply is measured against:
re-run the demo apply against a configured host and it reports no change and
queues no handler, because the packages are in, the keypair exists, the
rendered configuration is byte-identical and the unit is running and enabled
-- the offline suite pins that rerun for both families (the RedHat pass keeps
only dnf's stateless metadata-refresh line changed, faithful to Ansible).
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.roles import WireguardVars, wireguard

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names -- the same names the inventory's
# ``wireguard`` role mapping uses -- and win over it for every host. The one
# peer is demonstration data: a well-formed public key that will simply never
# handshake. Addressing lives on the VPN overlay (``10.112.0.0/24``), not on
# any host's real network.
WIREGUARD_OVERRIDES = {
    "interface": "wg0",
    "address": "10.112.0.1/24",
    "port": 51820,
    "peers": (
        {
            "public_key": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
            "allowed_ips": ("10.112.0.2/32",),
        },
    ),
}

# The teardown pass's overrides: the two axes the demo moved, set back so the
# unit ends down and off boot exactly as a fresh machine has it.
STOP_OVERRIDES = {"service_state": "stopped", "service_enabled": False}

# What the teardown pass actually resolves with: the demo's own variables
# carried along, overlaid with the stop axes. The demo keys must come with it
# -- the role requires an address on every pass, and the interface/peers must
# match or the teardown would rewrite the configuration instead of only
# stopping the unit.
TEARDOWN_OVERRIDES = {**WIREGUARD_OVERRIDES, **STOP_OVERRIDES}


async def take_tunnel_down(inventory: list[dict]) -> None:
    """Bring every demo tunnel down with the role itself.

    The same factory and driver as the demo pass, ``TEARDOWN_OVERRIDES``
    overlaid:
    the role's final service task stops and disables ``wg-quick@<interface>``
    and its handler is suppressed for a host asked to stay stopped, so the
    teardown cannot accidentally restart the tunnel. The configuration and
    key stay on-target -- the role preserves keys by design.
    """
    stop_vars = resolve_vars(
        WireguardVars, "wireguard", inventory, overrides=TEARDOWN_OVERRIDES
    )
    report, _hosts = await run_waves(inventory, wireguard(stop_vars))
    print("\n== Wave tree (teardown pass: tunnels stopped and disabled) ==")
    print(report.tree())


async def main() -> None:
    # Read as soon as a validated inventory exists: while it is still ``None``
    # no host was contacted, so there is no tunnel to take down.
    inventory: list[dict] | None = None
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        inventory = entries
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's wireguard role mappings, overlaid with the call-site
        # overrides. A rejected value raises here (pydantic's ValidationError
        # is a ValueError), not mid-run.
        vars_set = resolve_vars(
            WireguardVars, "wireguard", inventory, overrides=WIREGUARD_OVERRIDES
        )
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = wireguard(vars_set)

        # Dry preview: one wave deep. Facts are gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state, but the
        # run parks on the ``wg --help`` barrier and applies nothing.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- install, keys, configure, checkpoint, handler.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        # Python's own message names the file and the reason; no host was
        # contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema; the
        # message names the offending entry, before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        # A rejected role variable, or the role body's own hard error: no
        # address configured, a peer with no way to derive its route, or the
        # ``wg --help`` probe failed even after the install wave. The first
        # two raise before any request is built; the third leaves only the
        # install applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print it, exit
        # non-zero, no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The teardown runs whether the demo converged, raised one of the
        # errors above, or was cut short between two waves by Ctrl-C -- an
        # interrupted pass is exactly when a tunnel may be half-up. Only the
        # ``inventory is None`` case skips it: no host was ever contacted.
        if inventory is not None:
            try:
                await take_tunnel_down(inventory)
            except Exception as exc:
                # A teardown failure gets one printed line, not a traceback;
                # a second Ctrl-C stays a ``BaseException`` and escapes.
                print(f"\nERROR: teardown pass: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
