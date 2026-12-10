# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Compile and run a Rust program that uses the crates installed earlier.

Two ``files.install`` requests stage a Rust source and an input file under the
work directory, then a custom ``compile_and_run`` operation -- an async
generator that always marks itself changed and yields a ``StringCommand`` --
runs ``rustc`` and the binary, which asserts the earlier fd, rg and bat crates
behave. It previews and applies through the shared ``execute``.

Run it with::

    uv run python examples/articles/rust/run_program.py
"""

import asyncio
import sys
from collections.abc import AsyncGenerator, Generator
from pathlib import Path

from reemote import (
    Command,
    Host,
    OpContext,
    OperationRequest,
    StringCommand,
    files,
    op,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from rust_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "PROGRAM", "compile_and_run", "deploy", "main"]

WORKDIR = "/tmp/reemote-rust-demo"
PROGRAM = r'''use std::env;
use std::path::PathBuf;
use std::process::Command;

fn run(binary: PathBuf, args: &[&str], dir: &str) -> String {
    let output = Command::new(binary)
        .args(args)
        .current_dir(dir)
        .output()
        .expect("failed to run installed crate");
    assert!(output.status.success(), "installed crate failed");
    String::from_utf8_lossy(&output.stdout).into_owned()
}

fn main() {
    let home = env::var("HOME").expect("HOME is not set");
    let bin = PathBuf::from(home).join(".cargo/bin");
    let dir = "/tmp/reemote-rust-demo";

    let found = run(bin.join("fd"), &["--type", "f", "notes.txt"], dir);
    assert!(found.contains("notes.txt"));

    let matches = run(
        bin.join("rg"),
        &["--no-heading", "Reemote", "notes.txt"],
        dir,
    );
    assert!(matches.contains("Reemote"));

    let rendered = run(
        bin.join("bat"),
        &["--style=plain", "--color=never", "notes.txt"],
        dir,
    );
    assert!(rendered.contains("Reemote"));

    println!("fd-find found {found}");
    println!("ripgrep matched {matches}");
    println!("bat rendered {rendered}");
}
'''


async def compile_and_run(
    ctx: OpContext, command: str, **kwargs
) -> AsyncGenerator[Command]:
    """Run the compile-and-execute command every time this operation is applied."""
    ctx.changed = True
    ctx.reason = "compile and run requested"
    yield StringCommand(command=command)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Stage the source and input, then compile and execute them on the host."""
    yield op(
        files.install,
        name="Write Rust source",
        content=PROGRAM,
        dest=f"{WORKDIR}/main.rs",
        mode="0644",
    )
    yield op(
        files.install,
        name="Write program input",
        content="Reemote runs Rust with crates installed by Cargo.\n",
        dest=f"{WORKDIR}/notes.txt",
        mode="0644",
    )
    yield op(
        compile_and_run,
        name="Compile and run Rust program",
        command=f"rustc {WORKDIR}/main.rs -o {WORKDIR}/run-demo && {WORKDIR}/run-demo",
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
