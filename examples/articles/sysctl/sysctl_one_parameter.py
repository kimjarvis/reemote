# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Set one kernel parameter end to end with ``sysctl.setting``.

The example manages ``vm.swappiness`` in the legacy ``/etc/sysctl.conf``.
``sysctl.setting`` is the module's single-parameter operation, and it runs two
independent halves gated by two different facts: the runtime half compares the
live value from the ``Sysctl`` fact and applies ``sysctl -w`` only on a real
difference; the persistence half reads the file's raw text with ``SysctlFile``
and rewrites it only when the keyed line is missing or wrong. The write spools
the new text to ``/tmp`` as the login user, then one elevated ``sh -c`` installs
it root-owned ``0644`` -- claiming the owner and the SELinux context too, not
just the mode -- and a scoped ``sysctl -p`` follows.

Because the file edit is keyed rather than appended, re-running the deploy
converges: the line is replaced in place, duplicate assignments collapse, and a
third pass sends no commands at all. Both halves write or apply root-owned
state, so the request elevates -- ``sudo`` on the apt/dnf families, ``doas`` on
Alpine, chosen from the host's family.

Run it with::

    uv run python examples/articles/sysctl/sysctl_one_parameter.py
    uv run python examples/articles/sysctl/sysctl_one_parameter.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, sysctl

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sysctl_article_common import (
    SWAPPINESS_KEY,
    execute,
    load_inventory,
    parser,
    privilege_kwargs,
)

SWAPPINESS_VALUE = 10


def deploy(host):
    yield op(
        sysctl.setting,
        name="Set vm.swappiness to 10",
        key=SWAPPINESS_KEY,
        value=SWAPPINESS_VALUE,
        **privilege_kwargs(host.family),
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
