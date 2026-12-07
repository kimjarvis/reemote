# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read a local asset with Python, then upload and install its frozen content."""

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
    is_ubuntu,
    load_inventory,
    parser,
)

ASSET = Path(__file__).resolve().parent / "assets/worker.sh"
DEFAULT_CONTENT = "#!/bin/sh\nprintf '%s\\n' 'Hello from the files lab'\n"


def build_deploy(content=DEFAULT_CONTENT):
    # This object is created once, not once per iteration of the deploy generator.
    source = io.BytesIO(content.encode("utf-8"))

    def deploy(host):
        yield op(files.directory, name="Prepare the login-writable directory",
                 path=USER_DIR, mode="0755", when=is_ubuntu)
        yield op(files.put, name="Upload the in-memory stream",
                 src=source, dest=f"{USER_DIR}/worker.sh", when=is_ubuntu)
        yield op(files.install, name="Install the protected script",
                 content=content, dest=SCRIPT_FILE, mode="0755",
                 user="root", group="root", validate="sh -n {spool}",
                 sudo=True, when=is_ubuntu)
        yield op(files.file, name="Converge script ownership and permissions",
                 path=SCRIPT_FILE, mode="0755", user="root", group="root",
                 sudo=True, when=is_ubuntu)
    return deploy


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    content = ASSET.read_text(encoding="utf-8")
    deploy = build_deploy(content)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
