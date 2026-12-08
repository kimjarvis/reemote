# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Render a local Jinja2 template before Reemote previews or applies anything."""

import asyncio
import sys
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from files_article_common import (
    TEMPLATE_FILE,
    execute,
    load_inventory,
    parser,
    privilege_kwargs,
)

ASSETS = Path(__file__).resolve().parent / "assets"


def render_config(*, label="files-lab", port=8080, peers=("127.0.0.1", "192.0.2.10")):
    environment = Environment(
        loader=FileSystemLoader(ASSETS), undefined=StrictUndefined,
        autoescape=False, keep_trailing_newline=True, trim_blocks=True,
    )
    template = environment.get_template("app.ini.j2")
    return template.render(label=label, port=port, peers=peers)


def build_deploy(content="[app]\nlabel = files-lab\n"):
    def deploy(host):
        # The rendered file is root-owned, so both requests elevate; the
        # rendered content itself is family-independent.
        become = privilege_kwargs(host.family)
        yield op(files.install, name="Install the locally rendered configuration",
                 content=content, dest=TEMPLATE_FILE, mode="0644",
                 user="root", group="root", **become)
        yield op(files.file, name="Converge rendered-file metadata",
                 path=TEMPLATE_FILE, mode="0644", user="root", group="root",
                 **become)
    return deploy


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    content = render_config()
    return await execute(load_inventory(args.inventory), build_deploy(content),
                         apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
