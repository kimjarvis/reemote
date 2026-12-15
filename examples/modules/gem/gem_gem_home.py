# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``gem.GemHome`` fact on real hosts, both identities.

This is a *usage* example, not part of the library. Like
``gem_gem_packages.py``, it reads a single **fact** directly over the *real SSH
transport* (asyncssh) instead of driving the two-phase execution model. The
target hosts come from the file named by ``--inventory``:

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON, then validate it up front with ``validate_inventory``
   so a malformed entry fails before any host is materialized or connected.
2. Materialize every entry as a plain ``Host`` with ``Host.from_inventory``.
   Each host lazily opens its asyncssh connection when the fact is gathered.
3. Gather ``GemHome`` twice across the inventory with ``gather_fact``: once as
   the invoking unprivileged user and once as ``root`` -- ``sudo=True`` on the
   Ubuntu and RedHat hosts, ``doas=True`` on the Alpine host, which has no
   ``sudo`` -- and print each host's answers as JSON (a host of another family
   prints a plain-text not-queried line for the elevated read instead).

``GemHome`` resolves the store ``gem install`` and ``gem uninstall`` write to.
gem's own default options win over everything else: the ``--install-dir`` value
on the ``"gem" => "..."`` line of ``gem env``'s GEM CONFIGURATION section is
read first, and ``gem env home`` -- the fallback, and the whole answer where the
host configures no such option -- is used only when that line names none. It
returns the resolved directory or ``None``.

The identity split matters on Enterprise Linux, where the rubygems package bakes
``--install-dir=/usr/local/share/gems`` in for the root identity while
``gem env home`` there answers the RPM's own ``/usr/share/gems`` (issue #132),
and the line is baked per identity rather than per host. The fact therefore
takes the request's ``sudo``/``su``/``doas`` flags and asks the identity whose
gems are being managed, exactly as the crontab reads do (issue #86); an elevated
read self-wraps its compound shell so the escalation covers the substitutions
whole. This script shows both identities side by side -- the root read requests
the same escalator ``gem.packages`` would use for a system-store mutation, and
a host of another family is left unqueried for the elevated read. Pass
``gem_bin`` to name a non-default ``gem`` executable; the script uses the
default.

This example assumes RubyGems is already provisioned on every host: run the
standalone ``provision_gem.py --inventory inventory.json --present True``
first. It does not provision RubyGems itself, is read-only and supports no
``--check`` switch.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

Run it with::

    uv run python examples/modules/gem/gem_gem_home.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    GemHome,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The gem provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_gem`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_gem import inventory_parser


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        hosts = [Host.from_inventory(entry) for entry in inventory]
        # The invoking user's store: an unprivileged read on every host.
        user_home = await gather_fact(hosts, GemHome)

        # The same fact asked of the identity the system-store mutation runs
        # as. Families escalate differently: sudo on Ubuntu/RedHat, and
        # passwordless doas on the Alpine host, which ships no sudo.
        sudo_hosts = [
            host for host in hosts if host.family in ("Ubuntu", "RedHat")
        ]
        doas_hosts = [host for host in hosts if host.family == "Alpine"]
        root_home: dict[str, str | None] = {}
        escalator_by_host: dict[str, str] = {}
        if sudo_hosts:
            root_home.update(
                await gather_fact(sudo_hosts, GemHome, sudo=True)
            )
            for host in sudo_hosts:
                escalator_by_host[host.name] = "sudo"
        if doas_hosts:
            root_home.update(
                await gather_fact(doas_hosts, GemHome, doas=True)
            )
            for host in doas_hosts:
                escalator_by_host[host.name] = "doas"
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry, before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # A failed env query, missing gem or rejected escalation is reported
        # with the host and command details already in the message.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))

    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: gem.GemHome ==")
        print(json.dumps(user_home[host.name], indent=2))
        if host.name in escalator_by_host:
            label = escalator_by_host[host.name]
            print(f"== {host.name}: gem.GemHome ({label}) ==")
            print(json.dumps(root_home[host.name], indent=2))
        else:
            print(
                f"== {host.name}: gem.GemHome (elevated) ==\n"
                "not queried (unsupported family)"
            )


if __name__ == "__main__":
    asyncio.run(main())
