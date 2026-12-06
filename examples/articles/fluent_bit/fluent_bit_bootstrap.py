# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install Fluent Bit on EL9 RedHat-family hosts with a reviewed vendor key."""

import asyncio
import sys
from pathlib import Path

from reemote import Host, dnf, files, fluent_bit, gather_fact, op
from reemote.modules.server import LinuxDistribution

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fluent_bit_article_common import execute, is_redhat, load_inventory, parser

KEY_PATH = "/etc/pki/rpm-gpg/RPM-GPG-KEY-reemote-fluent-bit"
NO_KEY = (
    "No --repo-key supplied; nothing to bootstrap. "
    "Pass --repo-key to install Fluent Bit."
)
REPOSITORIES = {
    "centos": "centos",
    "rocky": "rockylinux",
    "almalinux": "almalinux",
    "rhel": "rockylinux",
}


def installer(distributions, key_text):
    """Freeze repository selection before either prepare or apply runs."""
    repositories = {}
    for name, distro in distributions.items():
        distro_id = distro.get("release_meta", {}).get("ID")
        if (
            distro.get("family") != "RedHat"
            or distro.get("major") != 9
            or distro_id not in REPOSITORIES
        ):
            raise ValueError(f"{name}: use RHEL, Rocky, AlmaLinux or CentOS Stream 9")
        repositories[name] = REPOSITORIES[distro_id]

    def deploy(host):
        if not is_redhat(host):
            return
        repository = repositories[host.name]
        yield op(
            dnf.packages,
            name="Install repository and monitoring prerequisites",
            packages=("ca-certificates", "curl"),
            sudo=True,
        )
        yield op(
            files.install,
            name="Trust reviewed Fluent Bit public key",
            content=key_text,
            dest=KEY_PATH,
            mode="0644",
            user="root",
            group="root",
            sudo=True,
        )
        yield op(
            dnf.repo,
            name="Add Fluent Bit repository",
            src="reemote-fluent-bit",
            description="Fluent Bit for Enterprise Linux 9",
            baseurl=f"https://packages.fluentbit.io/{repository}/9/",
            gpgkey=f"file://{KEY_PATH}",
            gpgcheck=True,
            repo_gpgcheck=True,
            enabled=True,
            sudo=True,
        )
        yield op(fluent_bit.install, name="Install Fluent Bit", sudo=True)

    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument(
        "--repo-key",
        type=Path,
        help="reviewed ASCII-armored public key (required to install)",
    )
    args = cli.parse_args(argv)
    if args.repo_key is None:
        print(NO_KEY)
        return
    key_text = args.repo_key.read_text(encoding="ascii")
    if not key_text.startswith("-----BEGIN PGP PUBLIC KEY BLOCK-----"):
        raise ValueError("--repo-key must be an ASCII-armored public signing key")
    inventory = load_inventory(args.inventory)
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        distributions = await gather_fact(hosts, LinuxDistribution)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    await execute(
        inventory, installer(distributions, key_text), apply_changes=args.apply
    )


if __name__ == "__main__":
    asyncio.run(main())
