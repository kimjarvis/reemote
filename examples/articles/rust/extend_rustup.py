# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Add a WebAssembly target to Ubuntu's rustup-managed stable toolchain.

Only Ubuntu carries rustup here (RedHat uses AppStream packages), so the deploy
issues one ``rustup.targets`` request adding the WebAssembly target to the
stable toolchain. Because ``rustup.targets`` first reads an installed-targets
fact over SSH, ``main`` awaits the rustup namespace's idempotent
``provision_rustup`` helper -- but only for the Ubuntu half of the selection --
before any preview.

Run it with::

    uv run python examples/articles/rust/extend_rustup.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, op, rustup

# ``rustup.targets`` first reads ``rustup +stable target list --installed``, and
# the read-only preview gathers that fact over SSH, so a host handed over without
# the ``rustup`` binary fails on the plan -- before any ``--apply``. The
# prerequisite lives with the tool: this awaits the rustup namespace's own
# ``provision_rustup`` helper, which installs Ubuntu's ``rustup`` deb (the package
# that owns ``/usr/bin/rustup``) and is idempotent, so a host that already ran the
# ``install_rust.py`` role sends nothing. The helper lives in the rustup module
# example directory, so both directories go on sys.path: ``import
# provision_rustup`` has to resolve whether this script is run by path or imported
# by the offline example harness. The deploy is guarded to Ubuntu, so the helper
# receives only the Ubuntu half of the selection: provisioning must not contact the
# RedHat hosts, which carry AppStream cargo/rustc and no rustup to query.
_HERE = Path(__file__).resolve().parent
_RUSTUP_DIR = _HERE.parents[1] / "modules" / "rustup"
for _dir in (_HERE, _RUSTUP_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))
from provision_rustup import provision_rustup
from rust_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "deploy", "main"]

TARGETS = ("wasm32-unknown-unknown",)


async def ensure_rustup(inventory: list[dict]) -> None:
    """Install ``rustup``, but only on the Ubuntu hosts this deploy acts on."""
    ubuntu = [entry for entry in inventory if entry["family"] == "Ubuntu"]
    await provision_rustup(ubuntu)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Only Ubuntu has rustup in this inventory; RedHat uses distro packages."""
    if host.family == "Ubuntu":
        yield op(
            rustup.targets,
            name="Add WebAssembly target",
            targets=TARGETS,
            toolchain="stable",
        )


async def main() -> None:
    await execute(
        deploy,
        apply_changes=parse_apply_flag(__doc__),
        provision=ensure_rustup,
    )


if __name__ == "__main__":
    asyncio.run(main())
