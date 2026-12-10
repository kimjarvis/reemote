# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install the fd-find and bat crates globally with Cargo.

One ``cargo.packages`` request installs fd-find and bat into the connecting
user's Cargo home without elevation. Because ``cargo.packages`` plans against
``cargo install --list`` read over SSH, ``main`` awaits the cargo namespace's
idempotent ``provision_cargo`` helper first, so a host lacking a client still
previews rather than failing on the plan.

Run it with::

    uv run python examples/articles/rust/install_crates.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, cargo, op

# ``cargo.packages`` plans against ``cargo install --list``, and the read-only
# preview gathers that fact over SSH, so a host handed over without a client
# fails on the plan -- before any ``--apply``. The prerequisite lives with the
# tool: this awaits the cargo namespace's own ``provision_cargo`` helper, which
# installs Ubuntu's ``rustup`` deb (whose ``/usr/bin/cargo`` is a proxy into a
# downloaded toolchain) or the AppStream ``cargo`` RPM on Enterprise Linux, and
# is idempotent, so a host that already ran ``install_rust.py`` sends nothing.
# The helper lives in the cargo module example directory, so both directories go
# on sys.path: ``import provision_cargo`` has to resolve whether this script is
# run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
_CARGO_DIR = _HERE.parents[1] / "modules" / "cargo"
for _dir in (_HERE, _CARGO_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))
from provision_cargo import provision_cargo
from rust_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "deploy", "main"]

CRATES = ("fd-find", "bat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install into the connecting user's Cargo home, without elevation."""
    yield op(
        cargo.packages,
        name="Install fd-find and bat",
        packages=CRATES,
    )


async def main() -> None:
    await execute(
        deploy,
        apply_changes=parse_apply_flag(__doc__),
        provision=provision_cargo,
    )


if __name__ == "__main__":
    asyncio.run(main())
