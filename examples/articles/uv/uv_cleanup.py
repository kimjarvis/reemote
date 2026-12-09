# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove the reserved lab and pycowsay tool; retain uv and managed interpreters.

It leads with the idempotent bootstrap stages (so the tool-removal read does
not fail with exit 127 on a host that never installed uv), then ``uv.tools``
removes the lab tool and ``uv.venv`` plus ``files.directory`` drop the lab
environment and reserved directory. uv itself and any managed interpreters are
deliberately retained, and every request is ``when=is_ubuntu``.

Run it with::

    uv run python examples/articles/uv/uv_cleanup.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op, uv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import LAB, VENV, execute, is_ubuntu, load_inventory, parser
from uv_bootstrap import STAGES as BOOTSTRAP

# Tearing the lab down still asks uv what it has: the tool removal plans against
# ``uv tool list``, so on a host that never ran the bootstrap that read exits 127
# before any removal is considered. (The venv and lab-directory removals are
# guarded existence probes, so they would only report no change.) The prerequisite
# therefore leads this script's own stages, the same way it leads ``uv_python.py``;
# all three are idempotent, so a converged host sends nothing and the removals run
# unchanged.


def remove_tool(host):
    yield op(uv.tools, name="Remove the lab CLI tool", tools=("pycowsay",),
             present=False, when=is_ubuntu)


def deploy(host):
    yield op(uv.venv, name="Remove the application environment", path=VENV,
             present=False, when=is_ubuntu)
    yield op(files.directory, name="Remove the reserved uv lab", path=LAB,
             present=False, when=is_ubuntu)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory),
                         (*BOOTSTRAP, ("lab tool", remove_tool), ("lab files", deploy)),
                         apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
