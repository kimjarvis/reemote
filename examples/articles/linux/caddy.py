# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install a Caddyfile and restart Caddy only on hosts whose config changed.

``render_configs`` freezes each host's Caddyfile control-side, then
``build_caddy`` installs Caddy via the family's package operation and
``files.install`` writes ``/etc/caddy/Caddyfile``. ``main`` inspects the report
and, only for hosts where those two writes changed, runs a second ``run``
issuing ``build_restart``'s ``systemd.service`` restart; otherwise it prints
that Caddy is unchanged. Escalation comes from ``privilege_kwargs`` per family.

Run it with::

    uv run python examples/articles/linux/caddy.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    Host,
    OperationRequest,
    files,
    format_log,
    op,
    run,
    systemd,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from linux_article_common import (
    INVENTORY,
    PACKAGE_OPERATIONS,
    execute,
    parse_apply_flag,
    privilege_kwargs,
    static_family,
)

__all__ = [
    "INVENTORY",
    "build_caddy",
    "build_restart",
    "main",
    "render_caddyfile",
    "render_configs",
]


def render_caddyfile(message: str) -> str:
    """Render the short Caddy site, quoting the message as a JSON string."""
    return f":80 {{\n    respond {json.dumps(message)}\n}}\n"


def render_configs(inventory: list[dict]) -> dict[str, str]:
    """Freeze control-side rendered content before either execution phase."""
    return {
        entry["host"]: render_caddyfile(
            entry.get("welcome_message", "Hello world!")
        )
        for entry in inventory
    }


def build_caddy(configs: dict[str, str]):
    """Close over immutable rendered content, not live facts or secret values."""
    def deploy(host: Host) -> Generator[OperationRequest]:
        if host.name not in configs:
            return
        become = privilege_kwargs(static_family(host))
        yield op(
            PACKAGE_OPERATIONS[static_family(host)],
            name="Install Caddy",
            packages=("caddy",),
            **become,
        )
        yield op(
            files.install,
            name="Write Caddyfile",
            content=configs[host.name],
            dest="/etc/caddy/Caddyfile",
            mode="0644",
            **become,
        )

    return deploy


def build_restart(changed: frozenset[str], *, daemon_reload: bool = False):
    """Build a deterministic handler for the frozen set of changed hosts."""
    def restart(host: Host) -> Generator[OperationRequest]:
        if host.name in changed:
            yield op(
                systemd.service,
                name="Restart Caddy",
                service="caddy",
                restarted=True,
                daemon_reload=daemon_reload,
                **privilege_kwargs(static_family(host)),
            )

    return restart


async def main() -> None:
    apply_changes = parse_apply_flag(__doc__)
    report = await execute(
        build_caddy(render_configs(INVENTORY)), apply_changes=apply_changes
    )
    if report is None:
        return

    changed = frozenset(
        entry.host
        for entry in report.log
        if entry.changed and entry.name in {"Install Caddy", "Write Caddyfile"}
    )
    if changed:
        _, restart_report, _ = await run(
            INVENTORY, build_restart(changed)
        )
        assert restart_report is not None
        print(format_log(restart_report, show_commands=True))
    else:
        print("Caddy unchanged; no restart needed")


if __name__ == "__main__":
    asyncio.run(main())
