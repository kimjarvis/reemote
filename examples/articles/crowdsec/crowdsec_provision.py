# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install CrowdSec and WireGuard from each family's own repository; elevate nothing.

Provisioning is the one step of this article whose work genuinely differs by
family, so this script dispatches rather than assuming. CrowdSec publishes a
single set of packages for every distribution through packagecloud, and each
package manager names the same repository in its own grammar:

* **Ubuntu** -- ``apt`` reads one-line ``sources.list`` entries, which cannot
  carry a key, so the reviewed ASCII-armored key must land in its own
  ``/etc/apt/keyrings`` keyring first and the repository then points at it with
  ``signed-by``. Hence the ``--repo-key`` argument and the
  ``files.install``/``apt.repo`` pair below.
* **RedHat** -- ``dnf`` *constructs* the ``.repo`` file from the arguments
  ``dnf.repo`` passes it, and imports every ``gpgkey=`` URL during the
  transaction that first needs it, so the RPM half needs no key operation at
  all. It does need three key URLs: packagecloud signs the repository metadata
  with the ``/gpgkey`` key and the RPMs with two per-repository package-signing
  keys, and pointing dnf at the metadata key alone aborts the install with
  ``Error: GPG check FAILED``. The baseurl is the distribution-agnostic
  ``rpm_any`` tree rather than the ``el/$releasever`` one: CrowdSec publishes no
  EL10 directory, so the ``$releasever`` spelling resolves to nothing there.
  Enterprise Linux ships ``wireguard-tools`` from EPEL rather than a base
  repository -- on EL9 that is its only source -- so the RPM leg installs
  ``epel-release`` as a request of its own before the tools transaction: one dnf
  transaction cannot see the repository file a package of that same transaction
  writes, and the enable plans nothing on a host that already has EPEL.

Both legs then install the same two packages -- the engine and the WireGuard
userspace tools -- through :func:`crowdsec_article_common.package_manager`, under
identical request names, so a mixed fleet plans the same steps in the same wave.

Alpine is absent from the fleet entirely: the inventory loader rejects the entry
rather than contacting a host where CrowdSec ships only in ``testing`` and
``wg-quick`` has no systemd unit.

:mod:`crowdsec_deprovision` is this script's teardown twin: it removes the
``reemote-crowdsec`` repository and keyring written here along with the packages.

Run it with::

    uv run python examples/articles/crowdsec/crowdsec_provision.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import apt, dnf, files, op, wireguard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from crowdsec_article_common import (
    INTERFACE,
    NO_FLEET,
    eligible,
    execute,
    load_inventory,
    package_manager,
    parser,
)

KEYRING = "/etc/apt/keyrings/reemote-crowdsec.asc"
REPO_NAME = "reemote-crowdsec"
APT_REPOSITORY = (
    f"deb [signed-by={KEYRING}] https://packagecloud.io/crowdsec/crowdsec/any any main"
)
REPO_KEY_URL = "https://packagecloud.io/crowdsec/crowdsec/gpgkey"
DNF_REPO_BASEURL = "https://packagecloud.io/crowdsec/crowdsec/rpm_any/rpm_any/$basearch"
# packagecloud signs the repository metadata with the key above and the RPMs with
# two per-repository package-signing keys, served only at their own URLs. One
# ``gpgkey=`` line carries all three, because dnf splits the value itself and
# imports each during the transaction; the metadata key alone leaves the RPM
# signature unverifiable and the install dies on ``Error: GPG check FAILED``.
PACKAGE_KEY_URLS = (
    "https://packagecloud.io/crowdsec/crowdsec/gpgkey/crowdsec-crowdsec-C822EDD6B39954A1.pub.gpg",
    "https://packagecloud.io/crowdsec/crowdsec/gpgkey/crowdsec-crowdsec-FED78314A2468CCF.pub.gpg",
)
DNF_REPO_GPGKEY = " ".join((REPO_KEY_URL, *PACKAGE_KEY_URLS))

# What each family needs reachable over HTTPS before the vendor repository works.
# apt additionally needs gnupg to read the armored key and its own transport
# package; dnf does both natively, so the RPM half asks for the CA bundle alone.
PREREQUISITES = {
    "Ubuntu": ("ca-certificates", "gnupg", "apt-transport-https"),
    "RedHat": ("ca-certificates",),
}

# The Extra Packages for Enterprise Linux release package. ``dnf.packages``
# resolves the bare name through the provides fact on both majors -- from
# ``extras`` on EL10, where the image ships no ``epel.repo`` at all, and from
# ``extras-common`` on CentOS Stream 9 -- and it is idempotent the same way, so
# a host that already has EPEL enabled plans no change and the rerun stays
# zero-delta. A module-level tuple so both phases rebuild identical kwargs.
EPEL_PACKAGES = ("epel-release",)

# The engine and the tunnel's userspace tools, one transaction per family: the
# deb and the RPM both come from the vendor repository above, and on Enterprise
# Linux the tools package is the reason the EPEL enable request has to precede
# this one.
SECURITY_TOOLS = ("crowdsec", "wireguard-tools")


def build_deploy(inventory, key_bytes):
    selected = frozenset(entry["host"] for entry in inventory)

    def deploy(host):
        if not eligible(host) or host.name not in selected:
            return
        if host.family == "Ubuntu":
            yield op(
                apt.packages,
                name="Install repository prerequisites",
                packages=PREREQUISITES["Ubuntu"],
                update=True,
                cache_valid_time=3600,
                sudo=True,
            )
            # apt verifies the Release file, not each .deb, so the one key
            # packagecloud publishes for the repository is enough here.
            yield op(
                files.install,
                name="Trust reviewed CrowdSec signing key",
                content=key_bytes.decode("ascii"),
                dest=KEYRING,
                user="root",
                group="root",
                mode="0644",
                sudo=True,
            )
            yield op(
                apt.repo,
                name="Add CrowdSec repository",
                src=APT_REPOSITORY,
                filename=REPO_NAME,
                update_cache=True,
                sudo=True,
            )
        else:
            yield op(
                dnf.packages,
                name="Install repository prerequisites",
                packages=PREREQUISITES["RedHat"],
                sudo=True,
            )
            yield op(
                dnf.packages,
                name="Install EPEL repository",
                packages=EPEL_PACKAGES,
                sudo=True,
            )
            yield op(
                dnf.repo,
                name="Add CrowdSec repository",
                src=REPO_NAME,
                baseurl=DNF_REPO_BASEURL,
                description="CrowdSec repository",
                gpgkey=DNF_REPO_GPGKEY,
                repo_gpgcheck=True,
                sudo=True,
            )
        yield op(
            package_manager(host),
            name="Install native security tools",
            packages=SECURITY_TOOLS,
            sudo=True,
        )
        yield op(
            wireguard.ensure_keypair,
            name="Keep target-local WireGuard identity",
            interface=INTERFACE,
            sudo=True,
        )

    return deploy


async def main(argv=None):
    cli = parser(__doc__.splitlines()[0])
    cli.add_argument(
        "--repo-key",
        type=Path,
        help="reviewed ASCII-armored public key (required once an Ubuntu host is present)",
    )
    args = cli.parse_args(argv)
    inventory = load_inventory(args.inventory)
    if not inventory:
        print(NO_FLEET)
        return
    if args.repo_key is None:
        if any(entry["family"] == "Ubuntu" for entry in inventory):
            cli.error(
                "--repo-key is required once the fleet has an Ubuntu host "
                "(dnf imports the RPM keys from the repository file instead)"
            )
        key = b""
    else:
        key = args.repo_key.read_bytes()
        if not key.startswith(b"-----BEGIN PGP PUBLIC KEY BLOCK-----"):
            raise ValueError(
                "--repo-key must contain an ASCII-armored public signing key"
            )
    await execute(inventory, build_deploy(inventory, key), apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
