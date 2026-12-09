# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Step 3: create a document root and install an idempotent index page.

``files.directory`` builds the ``DOCUMENT_ROOT`` and ``files.install`` writes
``PAGE`` as explicit Python data (not an implicit controller-side file path) to
``index.html``, both ``sudo``. It demonstrates the migrate article's rule that
content is passed in, not read from a template directory.

Run it with::

    uv run python examples/articles/migrate/migrate_page.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, files, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from migrate_article_common import execute, parse_apply_flag

__all__ = ["PAGE", "deploy", "main"]

DOCUMENT_ROOT = "/var/www/migrate-example"
PAGE = "<!doctype html>\n<title>Migrated Apache role</title>\n<h1>Hello from Python</h1>\n"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Content is explicit Python data, not an implicit controller-side path."""
    yield op(
        files.directory,
        name="Create document root",
        path=DOCUMENT_ROOT,
        mode="0755",
        sudo=True,
    )
    yield op(
        files.install,
        name="Install index page",
        content=PAGE,
        dest=f"{DOCUMENT_ROOT}/index.html",
        mode="0644",
        sudo=True,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
