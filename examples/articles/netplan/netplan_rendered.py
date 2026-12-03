# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Render a netplan drop-in on the control side instead of templating it.

A configuration-management deploy normally ships a template file plus a list of
dictionaries and lets the target render them together. Reemote has no template
operation on the target: ``netplan.config`` takes the finished YAML text, so the
rendering is an ordinary Python function that runs where the deploy runs. The
table below is the data a template variable would have held, and the function
turns it into the exact bytes the file will contain — including a labelled
secondary address and two default routes whose ``metric`` values decide which
gateway is preferred.

Because the render is a pure function of module-level constants, the text is
identical in the preview and the apply, which is what the determinism guard
insists on. The example writes one drop-in,
``/etc/netplan/60-reemote-lab.yaml``, for two absent lab devices marked
``optional: true``, so the file is inert until it names a real interface.

Run it with::

    uv run python examples/articles/netplan/netplan_rendered.py
    uv run python examples/articles/netplan/netplan_rendered.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import netplan, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from netplan_article_common import (
    LAB_DROPIN,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)

# (device, addresses, routes) with ``(address, label)`` and
# ``(destination, gateway, metric)`` rows. ``None`` means "omit the field".
LAB_INTERFACES = (
    (
        "lab1",
        (("10.30.10.11/24", None), ("10.30.10.12/24", "lab1:alias")),
        (("default", "10.30.10.1", 100),),
    ),
    (
        "lab2",
        (("10.30.20.11/24", None),),
        (("default", "10.30.20.1", 200), ("10.31.0.0/24", "10.30.20.254", None)),
    ),
)
NAMESERVERS = ("1.1.1.1", "9.9.9.9")


def _render_addresses(entries):
    rows = []
    for address, label in entries:
        if label is None:
            rows.append(f"        - {address}")
        else:
            rows.append(f'        - {address}:\n            label: "{label}"')
    return rows


def _render_routes(entries):
    rows = []
    for destination, gateway, metric in entries:
        rows.append(f"        - to: {destination}\n          via: {gateway}")
        if metric is not None:
            rows.append(f"          metric: {metric}")
    return rows


def _render_interface(device, addresses, routes, nameservers):
    rows = [
        f"    {device}:",
        "      dhcp4: false",
        "      dhcp6: false",
        "      optional: true",
        "      addresses:",
        *_render_addresses(addresses),
        "      routes:",
        *_render_routes(routes),
        "      nameservers:",
        "        addresses:",
    ]
    rows.extend(f"          - {server}" for server in nameservers)
    return rows


def render_document(interfaces, nameservers):
    """Build the whole drop-in text from the interface table."""
    rows = [
        "# Managed by Reemote. Rendered on the control side.",
        "network:",
        "  version: 2",
        "  renderer: networkd",
        "  ethernets:",
    ]
    for device, addresses, routes in interfaces:
        rows.extend(_render_interface(device, addresses, routes, nameservers))
    return "\n".join(rows) + "\n"


DOCUMENT = render_document(LAB_INTERFACES, NAMESERVERS)


def deploy(host):
    yield op(
        netplan.config,
        name="Render the lab addressing",
        path=LAB_DROPIN,
        content=DOCUMENT,
        mode="0600",
        sudo=True,
        when=is_ubuntu,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
