# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Enroll spokes over WireGuard, validate only inventory identities, then run agents.

Across three ``execute`` waves the script registers each spoke's ``cscli lapi``
machine (``act(Shell, ...)`` guarded to create a 0600 credential file only
once), then on the hub reads ``crowdsec.CrowdSecMachines`` and validates only
names that registered from their pinned WireGuard IP, refusing unknown
machines. A final wave applies ``detection_config``. It composes ``act``,
``fact`` and ``op`` in a wave-barrier deploy rather than a plain generator.

Run it with::

    uv run python examples/articles/crowdsec/crowdsec_agents.py
"""

import asyncio
import shlex
import sys
from ipaddress import IPv4Interface
from pathlib import Path

from reemote import Shell, act, crowdsec, fact

sys.path.insert(0, str(Path(__file__).resolve().parent))
from crowdsec_article_common import (
    CREDENTIALS,
    NO_FLEET,
    detection_config,
    eligible,
    execute,
    hub_entry,
    lapi_url,
    load_inventory,
    parser,
    require_success,
    shell_command,
)


def registration_command(name, url, path=CREDENTIALS):
    """Use cscli's random password generation and 0600 output on the spoke."""
    target = shlex.quote(path)
    return shell_command(
        "set -eu; umask 077; "
        f"test ! -L {target}; "
        f"if test -e {target}; then "
        f"test -f {target} && test -s {target} && "
        f"test \"$(stat -c '%u:%g:%a' {target})\" = 0:0:600; "
        "else "
        f"cscli lapi register --machine {shlex.quote(name)} "
        f"--url {shlex.quote(url)} --file {target} >/dev/null 2>&1; "
        f"chown root:root {target}; chmod 0600 {target}; fi"
    )


def registration(host, hub):
    if eligible(host) and host.extra["crowdsec_role"] == "spoke":
        result = yield act(
            Shell,
            command=registration_command(f"reemote-{host.name}", lapi_url(hub)),
            sudo=True,
        )
        require_success(result, f"Registration on {host.name}")


def validation(host, spokes):
    if not eligible(host) or host.extra["crowdsec_role"] != "hub":
        return
    machines = yield fact(crowdsec.CrowdSecMachines, sudo=True)
    for entry in spokes:
        name = f"reemote-{entry['host']}"
        row = machines.get(name, {})
        expected_ip = str(IPv4Interface(entry["wg_address"]).ip)
        if row.get("ipAddress") != expected_ip:
            raise ValueError(
                f"{name}: registration absent or not from its pinned WireGuard IP"
            )
        if not row.get("isValidated", False):
            result = yield act(
                Shell,
                command=f"cscli machines validate {shlex.quote(name)}",
                sudo=True,
            )
            require_success(result, f"Validation of {name}")


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    inventory = load_inventory(args.inventory)
    if not inventory:
        print(NO_FLEET)
        return
    hub = hub_entry(inventory)
    spokes = [entry for entry in inventory if entry != hub]
    await execute(
        spokes, lambda host: registration(host, hub), apply_changes=args.apply
    )
    await execute(
        [hub], lambda host: validation(host, spokes), apply_changes=args.apply
    )
    await execute(
        spokes, lambda host: detection_config(host, hub), apply_changes=args.apply
    )


if __name__ == "__main__":
    asyncio.run(main())
