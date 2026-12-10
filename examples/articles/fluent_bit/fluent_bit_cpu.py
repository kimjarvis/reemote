# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Replace the lab host's Fluent Bit configuration with CPU-to-stdout collection.

``fluent_bit.configure`` writes an inline ``CONFIG`` with a ``cpu`` input and
``stdout`` output, running ``validate=True`` and ``restart_on_change=True`` so
an invalid file never goes live, then ``fluent_bit.service`` starts and enables
the collector. Both are ``sudo`` and guarded ``when=is_ubuntu_or_redhat``.

Run it with::

    uv run python examples/articles/fluent_bit/fluent_bit_cpu.py
"""

import asyncio
import io
import sys
from pathlib import Path

from reemote import fluent_bit, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fluent_bit_article_common import (
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)

CONFIG = io.StringIO("""[SERVICE]
    Flush 1
    Daemon Off
    Log_Level info
    HTTP_Server On
    HTTP_Listen 127.0.0.1
    HTTP_Port 2020
    storage.metrics On

[INPUT]
    Name cpu
    Tag cpu.local
    Interval_Sec 1

[OUTPUT]
    Name stdout
    Match cpu.local
""")


def deploy(host):
    yield op(
        fluent_bit.configure,
        name="Configure CPU pipeline",
        src=CONFIG,
        validate=True,
        restart_on_change=True,
        user="root",
        group="root",
        mode="0644",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        fluent_bit.service,
        name="Run Fluent Bit at boot",
        running=True,
        enabled=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
