# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Require a registered key for SSH logins, and match sshd's own prompt.

Two requests harden sshd: ``pam_u2f.enable_pam_u2f_service`` inserts the
``pam_u2f.so`` rule into the sshd PAM stack, and a ``files.transform`` rewrites
``/etc/ssh/sshd_config`` through ``require_key_and_second_factor``, setting the
authentication methods to key plus keyboard-interactive and enabling that
prompt while leaving the rest of the file intact. Both elevate with
``privilege_kwargs``.

**Host prerequisite.** The PAM request carries ``when=can_protect_sshd``, filled by
the snapshot probe ``execute`` runs ahead of the preview: the service file has to
exist -- the operation will not invent one -- and ``pam_u2f.so`` has to be
installed, or the line denies logins instead of protecting them. A host missing
either plans ``[skipped: when guard can_protect_sshd]`` rather than failing the
batch; the sshd_config transform is not guarded, since editing that file needs
neither. Run ``install_u2f.py --apply`` first for the module.

Run it with::

    uv run python examples/articles/pam_u2f/enable_sshd.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, files, op, pam_u2f

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from pam_u2f_article_common import (
    INVENTORY,
    can_protect_sshd,
    execute,
    parse_apply_flag,
    privilege_kwargs,
)
from sync_mappings import AUTHFILE

__all__ = [
    "INVENTORY",
    "SSHD_CONFIG_PATH",
    "SSHD_RULE",
    "deploy",
    "main",
    "require_key_and_second_factor",
    "set_ssh_option",
]

SSHD_CONFIG_PATH = "/etc/ssh/sshd_config"
SSHD_RULE = f"auth required pam_u2f.so authfile={AUTHFILE} cue"


def set_ssh_option(current: str | None, option: str, value: str) -> str:
    lines = (current or "").splitlines()
    prefix = option.lower() + " "
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("#"):
            commented = stripped[1:].lstrip()
            if commented.lower().startswith(prefix) or commented.lower() == option.lower():
                lines[index] = f"{option} {value}"
                break
        elif stripped.lower().startswith(prefix):
            lines[index] = f"{option} {value}"
            break
    else:
        lines.append(f"{option} {value}")
    return "\n".join(lines) + "\n"


def require_key_and_second_factor(current: str | None) -> str:
    text = set_ssh_option(current, "AuthenticationMethods", "publickey,keyboard-interactive")
    return set_ssh_option(text, "KbdInteractiveAuthentication", "yes")


def deploy(host: Host) -> Generator[OperationRequest]:
    become = privilege_kwargs(host.family)
    yield op(
        pam_u2f.enable_pam_u2f_service,
        name="Require U2F for sshd",
        service="sshd",
        rule=SSHD_RULE,
        when=can_protect_sshd,
        **become,
    )
    yield op(
        files.transform,
        name="Require key plus second factor in sshd",
        path=SSHD_CONFIG_PATH,
        transform=require_key_and_second_factor,
        mode="0644",
        **become,
    )


async def main() -> None:
    await execute(
        deploy, apply_changes=parse_apply_flag(__doc__), protects=("sshd",)
    )


if __name__ == "__main__":
    asyncio.run(main())
