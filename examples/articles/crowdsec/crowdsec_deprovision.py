# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Take CrowdSec off the fleet: units, article files, packages and repositories.

This is :mod:`crowdsec_provision` in reverse, plus the drop-in the optional
enforcement step installed. It is narrower than "unconfigure the host", and the
things it leaves alone are listed below rather than hidden.

Three waves, split by ``checkpoint`` barriers so every fact is read after the
previous wave's commands have actually run -- a unit has to be down before its
package leaves, and a package before the repository that signed it:

1. ``systemd.service`` with ``running=False`` and ``enabled=False`` for the
   engine and for the firewall bouncer. Both read the unit's own state, so a
   host where the enforcement step never ran plans nothing.
2. the article's own configuration under ``/etc/crowdsec`` and the two
   ``wg-quick`` ordering drop-ins. Naming them is what makes the two families
   end up in the same state: apt can purge the packaged configuration but
   ``.local`` overrides and the article's acquisition files are not that
   package's own payload, and dnf has no purge verb at all. The bouncer's
   ``.yaml.local`` override is deliberately *not* in the list -- it carries the
   API key your secret manager placed there, and this suite never deletes a
   secret it did not write.
3. the packages, then each family's repository reversal: ``apt.repo`` scoped to
   the article's own filename (an emptied ``sources.list.d`` file is unlinked,
   not rewritten to zero bytes) plus ``files.file`` for the keyring the
   provisioner installed beside it, because a keyring is not the sources
   operation's payload; ``dnf.repo(present=False)`` removes the ``.repo`` file
   dnf built. A ``systemd.daemon_reload`` opens the wave, and only when the
   previous wave really removed a unit file, so a rerun stays zero-delta.

``epel-release`` and ``wireguard-tools`` both stay. The first is the
distribution's own extra-repository package, not something this article owns --
removing it would take the host's whole EPEL catalogue with it. The second is a
general-purpose tool, and the tunnel itself (``wg-crowdsec``) is left configured
and running, because the SSH route you are using may already depend on it.
Hub-side registrations and bouncer keys are host state on the hub's database;
revoke retired ones with ``cscli`` deliberately, as the article's convergence
section says.

Run it with::

    uv run python examples/articles/crowdsec/crowdsec_deprovision.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import apt, checkpoint, dnf, files, op, systemd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from crowdsec_article_common import (
    ACQUIS,
    ACQUIS_DIR,
    BOUNCER_DROPIN,
    CONFIG_LOCAL,
    CREDENTIALS,
    CROWDSEC_DROPIN,
    HUB_CREDENTIALS_LOCAL,
    NO_FLEET,
    eligible,
    execute,
    load_inventory,
    parser,
)
from crowdsec_bouncers import ENFORCEMENT
from crowdsec_provision import APT_REPOSITORY, KEYRING, REPO_NAME

# The engine and the bouncer the enforcement step can install. ``nftables`` --
# the other half of ``crowdsec_bouncers.ENFORCEMENT`` -- is the distribution's
# own package and stays. Requesting both is safe on a host that never ran that
# step: each manager filters the removal to what is actually installed.
REMOVED_PACKAGES = ("crowdsec", ENFORCEMENT[1])

# The units of wave 1, named without the ``.service`` suffix the fact appends.
UNITS = ("crowdsec", "crowdsec-firewall-bouncer")

# Everything the hub and bouncer steps wrote outside the packages' own payload,
# and so everything the purge leaves behind. A host that never ran one of those
# steps simply has one fewer file to remove.
OWNED_FILES = (
    CONFIG_LOCAL,
    HUB_CREDENTIALS_LOCAL,
    CREDENTIALS,
    ACQUIS,
    CROWDSEC_DROPIN,
    BOUNCER_DROPIN,
)


def deploy(host):
    """One host's teardown: units down, article files gone, packages and repos gone."""
    if not eligible(host):
        return
    for unit in UNITS:
        yield op(
            systemd.service,
            name=f"Stop {unit}",
            service=unit,
            running=False,
            enabled=False,
            sudo=True,
        )
    yield checkpoint("CrowdSec services stopped")
    for path in OWNED_FILES:
        yield op(
            files.file,
            name=f"Remove {path}",
            path=path,
            present=False,
            sudo=True,
        )
    yield op(
        files.directory,
        name=f"Remove {ACQUIS_DIR}",
        path=ACQUIS_DIR,
        present=False,
        sudo=True,
    )
    report = yield checkpoint("CrowdSec configuration removed")
    if any(entry.changed and entry.host == host.name for entry in report.log):
        yield op(systemd.daemon_reload, name="Re-read unit files", sudo=True)
    # Same request names in both branches, so a mixed fleet plans the same
    # steps in the same wave; only apt can purge configuration alongside the
    # package, which is why it is the branch that reads as the longer cleanup.
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Remove CrowdSec packages",
            packages=REMOVED_PACKAGES,
            present=False,
            purge=True,
            sudo=True,
        )
        yield op(
            apt.repo,
            name="Remove CrowdSec repository",
            src=APT_REPOSITORY,
            filename=REPO_NAME,
            present=False,
            sudo=True,
        )
        yield op(
            files.file,
            name="Remove reviewed CrowdSec signing key",
            path=KEYRING,
            present=False,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Remove CrowdSec packages",
            packages=REMOVED_PACKAGES,
            present=False,
            sudo=True,
        )
        yield op(
            dnf.repo,
            name="Remove CrowdSec repository",
            src=REPO_NAME,
            present=False,
            sudo=True,
        )


async def main(argv=None):
    args = parser(__doc__.splitlines()[0]).parse_args(argv)
    inventory = load_inventory(args.inventory)
    if not inventory:
        print(NO_FLEET)
        return
    await execute(inventory, deploy, apply_changes=args.apply)
    if args.apply:
        print(
            "Left in place on purpose: epel-release, wireguard-tools, the "
            "wg-crowdsec tunnel, the bouncer key overrides, and any hub-side "
            "machine or bouncer registrations still in the database."
        )


if __name__ == "__main__":
    asyncio.run(main())
