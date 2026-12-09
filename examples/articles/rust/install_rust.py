# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install Rust and ripgrep with Reemote's barrier-aware rustup role.

Rather than hand-written ops, ``build_deploy`` resolves ``RustupVars`` from the
inventory with a ripgrep ``cargo_crates`` override before any host is contacted
and returns the shipped ``rustup`` role's deploy, run through ``execute_waves``
so the role's fact barriers are honoured. It is the role-form endpoint of the
Rust article.

Run it with::

    uv run python examples/articles/rust/install_rust.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import resolve_vars
from reemote.roles import RustupVars, rustup

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from rust_article_common import INVENTORY, execute_waves, parse_apply_flag

__all__ = ["INVENTORY", "build_deploy", "main"]

OVERRIDES = {"cargo_crates": ("ripgrep",)}


def build_deploy():
    """Resolve the role variables before any host is contacted."""
    vars_set = resolve_vars(RustupVars, "rustup", INVENTORY, overrides=OVERRIDES)
    return rustup(vars_set)


async def main() -> None:
    await execute_waves(build_deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
