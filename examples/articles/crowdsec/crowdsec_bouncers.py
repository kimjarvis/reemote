# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Opt-in nftables enforcement; requires a secret-store-provisioned per-host key.

Both supported families install the same two packages, each through its own
manager: the deb on Ubuntu, the vendor's RPM plus the distro ``nftables`` package
on RedHat. Everything after that -- the drop-in, the unit, the preflight -- is
family-neutral, because the bouncer binary and its configuration layout are.

Run it with::

    uv run python examples/articles/crowdsec/crowdsec_bouncers.py
"""

import asyncio
import shlex
import sys
from pathlib import Path

from reemote import Shell, act, checkpoint, files, op, systemd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from crowdsec_article_common import (
    INTERFACE,
    NO_FLEET,
    eligible,
    execute,
    hub_entry,
    lapi_url,
    load_inventory,
    package_manager,
    parser,
    require_success,
    shell_command,
)

OVERRIDE = "/etc/crowdsec/bouncers/crowdsec-firewall-bouncer.yaml.local"

# The bouncer and the enforcement backend it drives, named identically in the
# vendor's deb and RPM repositories; ``nftables`` is the distro's own package.
ENFORCEMENT = ("nftables", "crowdsec-firewall-bouncer-nftables")


def preflight_command(url, path=OVERRIDE):
    target = shlex.quote(path)
    return shell_command(
        "set -eu; "
        f"test -f {target} && test ! -L {target} && "
        f"test \"$(stat -c '%u:%g:%a' {target})\" = 0:0:600 && "
        f"grep -Fxq {shlex.quote('api_url: ' + url)} {target} && "
        f"grep -Eq '^api_key: [A-Za-z0-9+/=_-]{{32,}}$' {target}"
    )


def build_deploy(hub, restart):
    def deploy(host):
        if not eligible(host):
            return
        result = yield act(Shell, command=preflight_command(lapi_url(hub)), sudo=True)
        require_success(result, f"Bouncer secret preflight on {host.name}")
        yield op(
            package_manager(host),
            name="Install nftables remediation component",
            packages=ENFORCEMENT,
            sudo=True,
        )
        yield op(
            files.install,
            name="Order bouncer after the tunnel",
            dest="/etc/systemd/system/crowdsec-firewall-bouncer.service.d/reemote-wireguard.conf",
            content=f"[Unit]\nRequires=wg-quick@{INTERFACE}.service\nAfter=wg-quick@{INTERFACE}.service\n",
            user="root",
            group="root",
            mode="0644",
            sudo=True,
        )
        report = yield checkpoint("Bouncer installation complete")
        yield op(
            systemd.service,
            name="Run firewall bouncer",
            service="crowdsec-firewall-bouncer",
            enabled=True,
            daemon_reload=True,
            restarted=restart
            or any(entry.changed and entry.host == host.name for entry in report.log),
            sudo=True,
        )

    return deploy


async def main(argv=None):
    cli = parser(__doc__.splitlines()[0])
    cli.add_argument(
        "--ack-firewall",
        action="store_true",
        help="confirm console access and reviewed firewall integration",
    )
    cli.add_argument(
        "--reload-secrets",
        action="store_true",
        help="restart after an externally provisioned key/configuration change",
    )
    args = cli.parse_args(argv)
    if args.apply and not args.ack_firewall:
        cli.error("--apply requires --ack-firewall; enforcement can block SSH")
    inventory = load_inventory(args.inventory)
    if not inventory:
        print(NO_FLEET)
        return
    await execute(
        inventory,
        build_deploy(hub_entry(inventory), args.reload_secrets),
        apply_changes=args.apply,
    )


if __name__ == "__main__":
    asyncio.run(main())
