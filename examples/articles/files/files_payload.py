# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read a local asset with Python, then upload and install its frozen content.

The asset text is read controller-side into one ``io.BytesIO`` (created once,
not per iteration). ``files.directory`` and ``files.put`` upload it
unprivileged as the login user, while ``files.install`` converges the root-
owned script with ``validate="sh -n {spool}"`` and ``files.file`` fixes
ownership, both elevated with ``privilege_kwargs`` -- so only the protected
half escalates.

Run it with::

    uv run python examples/articles/files/files_payload.py
"""

import asyncio
import io
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from files_article_common import (
    SCRIPT_FILE,
    USER_DIR,
    execute,
    load_inventory,
    parser,
    privilege_kwargs,
)

ASSET = Path(__file__).resolve().parent / "assets/worker.sh"
DEFAULT_CONTENT = "#!/bin/sh\nprintf '%s\\n' 'Hello from the files lab'\n"


def build_deploy(content=DEFAULT_CONTENT):
    # This object is created once, not once per iteration of the deploy generator.
    source = io.BytesIO(content.encode("utf-8"))

    def deploy(host):
        # Only the protected half is elevated: the directory and the upload run
        # as the login user, while install converges the root-owned script with
        # the family's own escalation tool.
        become = privilege_kwargs(host.family)
        yield op(files.directory, name="Prepare the login-writable directory",
                 path=USER_DIR, mode="0755")
        yield op(files.put, name="Upload the in-memory stream",
                 src=source, dest=f"{USER_DIR}/worker.sh")
        yield op(files.install, name="Install the protected script",
                 content=content, dest=SCRIPT_FILE, mode="0755",
                 user="root", group="root", validate="sh -n {spool}",
                 **become)
        yield op(files.file, name="Converge script ownership and permissions",
                 path=SCRIPT_FILE, mode="0755", user="root", group="root",
                 **become)
    return deploy


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    content = ASSET.read_text(encoding="utf-8")
    deploy = build_deploy(content)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
