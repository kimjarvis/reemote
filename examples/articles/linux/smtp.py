# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install an SMTP environment file from control-side SOPS secrets.

After loading SOPS-decrypted secrets on the control node (a missing secrets
file raises a clean ``SystemExit``), ``environment_content`` renders
``SMTP_USER``/``SMTP_PASSWORD`` and ``build_deploy`` issues ``files.install``
for ``/etc/reemote-smtp.env`` at mode ``0600`` followed by ``files.file`` to
re-assert that mode even when the content is current; both use
``privilege_kwargs``. The mapping is never logged.

Run it with::

    uv run python examples/articles/linux/smtp.py
"""

import asyncio
import json
import subprocess
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, files, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from app_secrets import load_secrets
from linux_article_common import (
    INVENTORY,
    execute,
    parse_apply_flag,
    privilege_kwargs,
    static_family,
)

__all__ = ["INVENTORY", "build_deploy", "environment_content", "main"]


def environment_content(secrets: dict[str, str]) -> str:
    """Render the finished environment content without logging the mapping."""
    return (
        f"SMTP_USER={secrets['smtp_user']}\n"
        f"SMTP_PASSWORD={secrets['smtp_password']}\n"
    )


def build_deploy(host: Host, secrets: dict[str, str]) -> Generator[OperationRequest]:
    """Install secret content, then enforce its mode even when already current."""
    content = environment_content(secrets)
    become = privilege_kwargs(static_family(host))
    yield op(
        files.install,
        name="Install SMTP environment",
        content=content,
        dest="/etc/reemote-smtp.env",
        mode="0600",
        **become,
    )
    yield op(
        files.file,
        name="Protect SMTP environment",
        path="/etc/reemote-smtp.env",
        mode="0600",
        **become,
    )


async def main() -> None:
    apply_changes = parse_apply_flag(__doc__)
    if not INVENTORY:
        print("No hosts in the inventory; nothing to do.")
        return
    try:
        secrets = load_secrets()
    except (OSError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        raise SystemExit(
            "Configure secrets.json and SOPS/age before running this example"
        ) from exc
    await execute(
        lambda host: build_deploy(host, secrets), apply_changes=apply_changes
    )


if __name__ == "__main__":
    asyncio.run(main())
