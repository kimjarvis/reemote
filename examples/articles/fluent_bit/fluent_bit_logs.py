# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Replace the CPU pipeline with a parsed, filtered, filesystem-buffered log demo.

The deploy creates the log and state directories, installs a synthetic
``.jsonl`` fixture and a content-hash-named JSON parser, then
``fluent_bit.configure`` swaps in a ``tail``-input pipeline that greps
warn/error levels, adds a ``record_modifier`` and writes filesystem-buffered
``stdout``, before ``fluent_bit.service`` enables it. Everything is
``sudo``/``when=is_ubuntu_or_redhat``.

Run it with::

    uv run python examples/articles/fluent_bit/fluent_bit_logs.py
"""

import asyncio
import hashlib
import io
import sys
from pathlib import Path

from reemote import files, fluent_bit, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fluent_bit_article_common import (
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)

PARSER_TEXT = """[PARSER]
    Name article_json
    Format json
"""
PARSER_PATH = (
    "/etc/fluent-bit/reemote-parser-"
    + hashlib.sha256(PARSER_TEXT.encode()).hexdigest()
    + ".conf"
)
LOG_DIR = "/var/log/reemote-fluent-bit"
STATE_DIR = "/var/lib/reemote-fluent-bit"
SAMPLE = (
    '{"level":"info","message":"routine request"}\n'
    '{"level":"error","message":"article demo failure"}\n'
)
CONFIG = io.StringIO(f"""[SERVICE]
    Flush 1
    Daemon Off
    Log_Level info
    Parsers_File {PARSER_PATH}
    HTTP_Server On
    HTTP_Listen 127.0.0.1
    HTTP_Port 2020
    storage.path {STATE_DIR}/buffers
    storage.sync normal
    storage.checksum On
    storage.backlog.mem_limit 5M
    storage.metrics On

[INPUT]
    Name tail
    Path {LOG_DIR}/sample.jsonl
    Tag app.local
    Parser article_json
    DB {STATE_DIR}/tail.db
    Read_From_Head On
    Refresh_Interval 1
    Skip_Long_Lines On
    storage.type filesystem

[FILTER]
    Name grep
    Match app.local
    Regex level ^(warn|error)$

[FILTER]
    Name record_modifier
    Match app.local
    Record managed_by reemote

[OUTPUT]
    Name stdout
    Match app.local
    Format json_lines
    storage.total_limit_size 50M
""")


def deploy(host):
    for path in (LOG_DIR, STATE_DIR, f"{STATE_DIR}/buffers"):
        yield op(
            files.directory,
            name=f"Create {path}",
            path=path,
            user="root",
            group="root",
            mode="0755",
            sudo=True,
            when=is_ubuntu_or_redhat,
        )
    yield op(
        files.install,
        name="Install synthetic log fixture",
        content=SAMPLE,
        dest=f"{LOG_DIR}/sample.jsonl",
        mode="0644",
        user="root",
        group="root",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        files.install,
        name="Install versioned JSON parser",
        content=PARSER_TEXT,
        dest=PARSER_PATH,
        mode="0644",
        user="root",
        group="root",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        fluent_bit.configure,
        name="Configure log pipeline",
        src=CONFIG,
        validate=True,
        restart_on_change=True,
        mode="0644",
        user="root",
        group="root",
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
