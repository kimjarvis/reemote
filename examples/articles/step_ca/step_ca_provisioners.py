# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Add the ACME and JWK provisioners services and CI will enroll against.

``step_ca.ensure_provisioner`` reads ``ca.json`` through the elevated
two-tier path and appends the name only when it is absent, so an existing
provisioner is never overwritten -- and a same-name, different-type request
raises instead of silently corrupting the trust policy. The ACME provisioner
named ``internal`` becomes the directory URL
``https://localhost:9000/acme/internal/directory`` that certbot, Caddy or
cert-manager point at. The JWK provisioner named ``ci`` requires
``create=True`` and a ``password_file``: the CLI encrypts the new provisioner
key with it, and the CI system carries the same file. step-ca caches
provisioners at boot, so after the first apply of this script restart the
service -- ``systemd.service`` with ``restarted=True`` -- before enrolling.

Run it with::

    uv run python examples/articles/step_ca/step_ca_provisioners.py
    uv run python examples/articles/step_ca/step_ca_provisioners.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, step_ca

sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_ca_article_common import (
    ACME_PROVISIONER,
    CA_URL_BASE,
    CI_PROVISIONER,
    CONFIG_PATH,
    PASSWORD_FILE,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(
        step_ca.ensure_provisioner,
        name="Enable ACME enrollment",
        provisioner_name=ACME_PROVISIONER,
        provisioner_type="ACME",
        ca_config=CONFIG_PATH,
        ca_url=CA_URL_BASE,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        step_ca.ensure_provisioner,
        name="Add the CI JWK provisioner",
        provisioner_name=CI_PROVISIONER,
        provisioner_type="JWK",
        create=True,
        password_file=PASSWORD_FILE,
        ca_config=CONFIG_PATH,
        ca_url=CA_URL_BASE,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
