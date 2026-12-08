# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Render ``.network`` units on the control side instead of templating them.

A playbook ships one Jinja template plus a list of dictionaries and lets the
target render them together. Reemote has no template operation:
``network_unit`` takes the finished file text, so the rendering is an ordinary
Python function that runs where the deploy runs. The table below is the data a
template variable would have held — one row per unit, each a bare filename and
a tuple of ``(section, options)`` pairs — and ``render_unit`` turns a row into
the exact bytes the file will contain, including the header comment and the
trailing newline.

Because the render is a pure function of module-level constants, the text is
identical in the preview and the apply, which is what the determinism guard
insists on, and the same function a reader can unit-test without a host.

The group is written with ``reload=False`` on every request but the last, so
one ``networkctl reload`` follows the whole batch instead of one per file:
the reload re-reads *every* unit in the directory, so a final reload costs the
same as a reload per file and also picks up a broken sibling the moment it is
fixed. Both units ``[Match]`` absent lab devices, so nothing here changes the
running network even after an apply.

Run it with::

    uv run python examples/articles/systemd_networkd/systemd_networkd_rendered.py
    uv run python examples/articles/systemd_networkd/systemd_networkd_rendered.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, systemd_networkd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from systemd_networkd_article_common import (
    LAB_UNITS,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)

# One row per unit: ``(filename, sections)`` with ``sections`` a tuple of
# ``(section_name, options)`` and ``options`` a tuple of ``(key, value)``
# string pairs. Repeated keys (two ``Address=`` rows, several ``DNS=``) are
# ordinary repeats, exactly as the INI file spells them.
LAB_TABLE = (
    (
        LAB_UNITS[0],
        (
            ("Match", (("Name", "lab0"),)),
            (
                "Network",
                (
                    ("Address", "10.30.10.11/24"),
                    ("Address", "10.30.10.12/24"),
                    ("Gateway", "10.30.10.1"),
                    ("DNS", "1.1.1.1"),
                    ("DNS", "9.9.9.9"),
                ),
            ),
            ("Link", (("MTUBytes", "9000"),)),
        ),
    ),
    (
        LAB_UNITS[1],
        (
            ("Match", (("Name", "lab1"), ("Type", "ether"),)),
            (
                "Network",
                (
                    ("Address", "10.30.20.11/24"),
                    ("Domains", "lab.example"),
                ),
            ),
            ("Route", (("Destination", "10.31.0.0/24"), ("Gateway", "10.30.20.1"),)),
        ),
    ),
)

HEADER = "# Managed by Reemote. Rendered on the control side.\n"


def render_unit(sections):
    """Build one whole unit file's text from ``(section, options)`` pairs."""
    rows = [HEADER]
    for name, options in sections:
        rows.append(f"[{name}]\n")
        rows.extend(f"{key}={value}\n" for key, value in options)
        rows.append("\n")
    return "".join(rows).rstrip("\n") + "\n"


LAB_DOCUMENTS = tuple(
    (filename, render_unit(sections)) for filename, sections in LAB_TABLE
)


def deploy(host):
    last = len(LAB_DOCUMENTS) - 1
    for index, (filename, content) in enumerate(LAB_DOCUMENTS):
        yield op(
            systemd_networkd.network_unit,
            name=f"Render {filename}",
            filename=filename,
            content=content,
            reload=index == last,
            sudo=True,
            when=is_ubuntu_or_redhat,
        )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
