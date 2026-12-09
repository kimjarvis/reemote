# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install Fluent Bit on Ubuntu and RedHat hosts with a reviewed vendor key.

Nothing installs without an ASCII-armored ``--repo-key``. The script gathers
``server.LinuxDistribution`` to choose each host's lane control-side --
Enterprise Linux via ``dnf.repo`` with a ``file://`` gpgkey and reviewed key,
Ubuntu via ``apt.sources_file`` with ``signed_by`` -- each first installing
prerequisites and the reviewed key with ``files.install``, then
``fluent_bit.install``. Unsupported families, EL majors outside 9/10 or a
missing codename raise before any change.

Run it with::

    uv run python examples/articles/fluent_bit/fluent_bit_bootstrap.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import Host, apt, dnf, files, fluent_bit, gather_fact, op
from reemote.modules.server import LinuxDistribution

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fluent_bit_article_common import (
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)

# One repository id, spelled the way each manager wants it: the ``dnf.repo`` id
# and the ``apt.sources_file`` basename both come from here, so the two lanes
# name the same managed object.
REPO_ID = "reemote-fluent-bit"
EL_KEY_PATH = "/etc/pki/rpm-gpg/RPM-GPG-KEY-reemote-fluent-bit"
APT_KEY_PATH = "/etc/apt/keyrings/reemote-fluent-bit.asc"
NO_KEY = (
    "No --repo-key supplied; nothing to bootstrap. "
    "Pass --repo-key to install Fluent Bit."
)
# The vendor publishes one Enterprise Linux tree per supported distribution ID,
# and RHEL rides the Rocky Linux build (CentOS Stream dependencies can be newer
# than downstream RHEL dependencies). Ubuntu has one tree per release codename.
REPOSITORIES = {
    "centos": "centos",
    "rocky": "rockylinux",
    "almalinux": "almalinux",
    "rhel": "rockylinux",
}
SUPPORTED_MAJORS = (9, 10)


def enterprise_requests(repository, major, key_text):
    """The Enterprise Linux lane: prerequisites, reviewed key, ``dnf.repo``, package.

    The repository is ordered before the install because one ``dnf`` transaction
    cannot see the repository file another transaction of the same run writes.
    ``gpgkey`` is a ``file://`` URL so DNF trusts only the reviewed key copied
    below, with both package and metadata signature checks left enabled.
    """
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
        dest=EL_KEY_PATH,
        mode="0644",
        user="root",
        group="root",
        sudo=True,
    )
    yield op(
        dnf.repo,
        name="Add Fluent Bit repository",
        src=REPO_ID,
        description=f"Fluent Bit for Enterprise Linux {major}",
        baseurl=f"https://packages.fluentbit.io/{repository}/{major}/",
        gpgkey=f"file://{EL_KEY_PATH}",
        gpgcheck=True,
        repo_gpgcheck=True,
        enabled=True,
        sudo=True,
    )
    yield op(fluent_bit.install, name="Install Fluent Bit", sudo=True)


def ubuntu_requests(codename, key_text):
    """The Ubuntu lane: prerequisites, reviewed keyring, source file, package.

    No Ubuntu archive carries ``fluent-bit``, so the vendor repository is
    required, and it is keyed by release codename -- ``noble`` on 24.04,
    ``resolute`` on 26.04. ``apt.sources_file`` writes the deb822 file and, with
    a path-valued ``signed_by``, references that keyring verbatim instead of
    fetching a key, so the reviewed text copied above is the only trust anchor.
    ``update_cache=True`` rides the source write, so no separate refresh request
    is needed.
    """
    yield op(
        apt.packages,
        name="Install repository prerequisites",
        packages=("ca-certificates",),
        sudo=True,
    )
    yield op(
        files.install,
        name="Trust reviewed Fluent Bit public key",
        content=key_text,
        dest=APT_KEY_PATH,
        mode="0644",
        user="root",
        group="root",
        sudo=True,
    )
    yield op(
        apt.sources_file,
        name="Add Fluent Bit repository",
        filename=REPO_ID,
        types=("deb",),
        uris=(f"https://packages.fluentbit.io/ubuntu/{codename}",),
        suites=(codename,),
        components=("main",),
        signed_by=APT_KEY_PATH,
        update_cache=True,
        sudo=True,
    )
    yield op(fluent_bit.install, name="Install Fluent Bit", sudo=True)


def installer(distributions, key_text):
    """Freeze repository selection before either prepare or apply runs.

    Each host's lane is derived from its own ``server.LinuxDistribution`` read:
    an Enterprise Linux id and major select the vendor tree, an Ubuntu host
    supplies the codename its lane is named after. A codename is per-host
    runtime data, which is why the selection happens here, control-side, rather
    than inside ``deploy``: the returned generator stays branch-free per family
    and :func:`~reemote.run` can drive it without a fact barrier.
    """
    repositories = {}
    for name, distro in distributions.items():
        family = distro.get("family")
        meta = distro.get("release_meta") or {}
        if family == "RedHat":
            distro_id = meta.get("ID")
            if (
                distro_id not in REPOSITORIES
                or distro.get("major") not in SUPPORTED_MAJORS
            ):
                raise ValueError(
                    f"{name}: use RHEL, Rocky, AlmaLinux or CentOS Stream "
                    f"{SUPPORTED_MAJORS[0]} or {SUPPORTED_MAJORS[-1]}"
                )
            repositories[name] = {
                "repository": REPOSITORIES[distro_id],
                "major": distro["major"],
            }
        elif family == "Debian":
            codename = meta.get("VERSION_CODENAME")
            if not codename:
                raise ValueError(
                    f"{name}: no VERSION_CODENAME in the distribution facts "
                    f"(release_meta={meta!r}); the Fluent Bit vendor repository "
                    "is keyed by Ubuntu release codename"
                )
            repositories[name] = {"codename": str(codename)}
        else:
            raise ValueError(
                f"{name}: bootstrap supports the Ubuntu and RedHat families, "
                f"not {family or 'this distribution'}"
            )

    def deploy(host):
        if not is_ubuntu_or_redhat(host):
            return
        plan = repositories[host.name]
        if "codename" in plan:
            yield from ubuntu_requests(plan["codename"], key_text)
        else:
            yield from enterprise_requests(
                plan["repository"], plan["major"], key_text
            )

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
