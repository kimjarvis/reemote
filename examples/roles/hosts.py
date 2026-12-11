# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``hosts`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.hosts`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``hosts`` role mapping (``additional_hosts``, ``file_group``,
   ``default_ipv4_address``, ``default_ipv4_hostnames``, ``hostname_content``,
   ``hosts_content`` -- the fields of :class:`~reemote.roles.hosts.HostsVars`)
   is bound under the bare field names, and a bad value raises before any host
   is contacted. No call-site ``overrides`` are passed here, so precedence is
   just model defaults < the inventory role mapping.
3. Build the deploy -- ``hosts(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: the host's own name spellings and default-route address
   the ``/etc/hosts`` entry interpolates are barriers *inside* the body, not a
   separate ``run()`` call. ``run_waves`` owns the host connections and closes
   them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

Installing and running
----------------------

The role needs no extra: it renders its two file bodies in plain Python (no
Jinja2, no YAML) and writes them with the spool-and-install family. Run it
with::

    uv run python examples/roles/hosts.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep
-- and because the role's first item on the default path is a barrier, it
parks there at once, reading no state and applying no request: ``barrier:
Hostname -> unknown until run`` where the entry line's pair is derived from
the host (deviation D10 -- a one-word ``host`` label; a second ``Fqdn``
barrier follows when the kernel name carries no dot), else ``barrier:
DefaultIpv4Address -> unknown until run``. A converged rerun is the honest
preview: run the whole program a second time and it reports no change, because
both files already hold the rendered content and their owner/group/mode
already match.

What the role manages is the two *files*; the live kernel hostname is not
changed (the new name applies on reboot), exactly like the Ansible role. The
task list is family-agnostic Linux file management, so Ubuntu, RedHat and
Alpine hosts all run it; a host outside those families emits nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave.

All four requests do need root, since ``/etc`` is root-owned, and *which*
tool they ask for is the family default (deviation D9): ``sudo`` on the Ubuntu
and RedHat hosts, ``doas`` on the Alpine one, which ships no sudo at all --
``sudo=True`` there would die with ``sh: sudo: not found`` (exit 127) before
the install ran. Set ``become_method`` (``sudo``, ``doas``, ``su`` or ``none``)
in the inventory's ``hosts`` mapping to pick another. The reemote ``doas`` is
passwordless (``doas -n``), so the Alpine host must grant the login user a
``permit nopass`` rule in ``/etc/doas.conf``; the spool transfer itself stays
unprivileged on every host.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the host back too. One request:
``/etc/hostname`` written back with the name the kernel is still answering to.

That read is the whole trick, and it is available precisely because the role is a
file manager. Its four requests are two ``files.install`` calls and their mode
companions; not one of them calls ``hostname`` or ``hostnamectl``. So
``server.Hostname`` -- ``uname -n`` -- still reports what the file held before the
demo ran, and writing it back with the role's own mode, owner and escalation tool
reproduces a stock ``/etc/hostname``. The pass returns without acting when the
read comes back empty, since an empty file is a broken one.

``/etc/hosts`` is not restored, and no pass could restore it. The role replaces the
whole body -- that is what the template task did upstream, and what
``files.install`` does here -- and nothing in the inventory records what was there
first. What the demo leaves behind is at least a complete, resolvable file: the
loopback entry, the host's own address under both its spellings, and the fixed
IPv6 block, so name resolution survives. The two spellings are the *host's*, not
the label's (deviation D10): a one-word ``host`` label would render its own name
twice and leave the kernel's ``uname -n`` unmapped -- so ``hostname -f`` stops
resolving after the demo -- and on that path the role reads the running kernel
name (``uname -n``) and, when it carries no dot, the resolver's answer
(``hostname -f``), rendering ``(fqdn, short)`` from whichever is dotted
(``ubuntu22.example.com
ubuntu22`` for the ``ubuntu22`` entry). A dotted label is already canonical and
keeps upstream's label-derived pair. A site whose ``/etc/hosts`` carried extra
entries has to restore them from its own copy, which is the general rule for this
example: run it on a host you own.

Two artifacts the pass deliberately does not chase. The file modes and ownership
are the ones the role converged (``0644``, ``root`` with the model's
``file_group``), and a stock host already agrees with that, so re-setting them
would be a no-op dressed as a repair. And the running kernel name is untouched by
the role, so there is nothing to hand back there either: a host that boots from
this pass's ``/etc/hostname`` gets the name it had before the demo.
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    StageItem,
    fact,
    files,
    op,
    resolve_vars,
    run_waves,
    server,
    validate_inventory,
)
from reemote.roles import HostsVars, hosts
from reemote.roles.hosts import (
    DEFAULT_BECOME_METHODS,
    FILE_MODE,
    HOSTNAME_PATH,
    TARGET_FAMILIES,
    privilege_kwargs,
)

# The variables the undo runs on. The demo handed ``resolve_vars``
# no ``overrides``, so the group and the escalation tool this pass asks
# for are the model's defaults -- the ones the deploy applied.
_UNDO_VARS = HostsVars()


def undo_hosts(host: Host) -> Generator[StageItem, Any]:
    """Write the running hostname back into ``/etc/hostname``.

    One barrier then one request: the name has to be read before it can
    be restored, so the pass is two waves deep and leads with the read.
    """
    if host.family not in TARGET_FAMILIES:
        return
    # ``uname -n``: the name the kernel answers to, which the role never
    # changed -- so it is still the content the file had before the demo.
    current = yield fact(server.Hostname)
    if not current:
        return
    yield op(
        files.install,
        name="Hand /etc/hostname back to the running hostname.",
        content=f"{current}\n",
        dest=HOSTNAME_PATH,
        mode=FILE_MODE,
        user="root",
        group=_UNDO_VARS.file_group,
        **privilege_kwargs(
            _UNDO_VARS.become_method or DEFAULT_BECOME_METHODS[host.family]
        ),
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the three families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat/Alpine entries, nothing to hand back ==")
        return
    await run_waves(entries, undo_hosts)
    print("\n== Undo pass: /etc/hostname restored to the running name ==")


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
        # inventory's hosts role mappings over the model defaults. A rejected
        # value -- or a key that names no field -- raises here, not mid-run.
        vars_set = resolve_vars(HostsVars, "hosts", inventory)
        # The role's whole task list: one per-host generator, barrier and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = hosts(vars_set)

        # Dry preview: one wave deep. On the default path the role's first
        # item is a barrier -- the name read the entry pair derives from
        # (D10, short labels; a second Fqdn barrier when the kernel name
        # carries no dot), else the DefaultIpv4Address read -- so the run
        # parks there before reading anything and applies no request.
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
        # A rejected role variable (pydantic's ValidationError and a RoleVarsError
        # for an unknown key in the hosts mapping are both a ValueError), or the
        # role body's own hard error: a host with no default route and no
        # default_ipv4_address/hosts_content override. The latter is raised
        # after the address barrier and before any request runs, so nothing is
        # half-applied.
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
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded /etc/hostname only surfaces at the next boot, when the
        # resolver reads it.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
