# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Stage a VM writeback profile without applying it, and apply on demand.

Databases and write-heavy hosts often want their dirty-page thresholds tuned,
but an operator may not want a fleet-wide ``sysctl -p`` in the middle of the
night. This example splits the two steps the way the modules are designed to be
composed: ``sysctl_d.file`` with ``apply=False`` writes
``/etc/sysctl.d/99-reemote-io.conf`` and nothing more, so the values arrive on
disk and take effect on the next boot (or the next explicit reload) rather than
now. The same discipline exists in the ``sysctl`` namespace as
``setting(sysctl_set=False, reload=False)`` for a single keyed line.

Pass ``--reload`` to append the second half: ``sysctl_d.reload`` is the
module's one stateless operation — it reads no fact, reports a change every
time and always yields its command, here a ``sysctl --system`` that walks the
standard directories. That is correct behaviour for an activation step and the
reason it is a separate request you schedule deliberately, not a loop body.

Run it with::

    uv run python examples/articles/sysctl/sysctl_staged_apply.py
    uv run python examples/articles/sysctl/sysctl_staged_apply.py --apply
    uv run python examples/articles/sysctl/sysctl_staged_apply.py --reload --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, sysctl_d

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sysctl_article_common import (
    IO_DROPIN,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)

IO_PROFILE = (
    ("vm.dirty_ratio", 40),
    ("vm.dirty_background_ratio", 10),
)


def build_deploy(reload_system=False):
    """Stage the drop-in; optionally follow it with an explicit system reload."""

    def deploy(host):
        yield op(
            sysctl_d.file,
            name="Stage the VM writeback profile",
            path=IO_DROPIN,
            settings=IO_PROFILE,
            apply=False,
            sudo=True,
            when=is_ubuntu,
        )
        if reload_system:
            yield op(
                sysctl_d.reload,
                name="Activate every sysctl configuration",
                sudo=True,
                when=is_ubuntu,
            )

    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument(
        "--reload",
        action="store_true",
        help="append a sysctl --system activation request after the write",
    )
    args = cli.parse_args(argv)
    await execute(
        load_inventory(args.inventory),
        build_deploy(args.reload),
        apply_changes=args.apply,
    )


if __name__ == "__main__":
    asyncio.run(main())
