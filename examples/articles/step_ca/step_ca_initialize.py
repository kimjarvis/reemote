# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Initialize the CA once: password file, directories, then ``step ca init``.

The password arrives through ``files.install`` (spooled, scp'd and installed
as ``0400 step:step``) because every step command reads ``--password-file``
and the CA must never be handed a secret in argv. ``step_ca.ensure_directories``
reconciles the ``STEPPATH`` layout -- ``config`` and ``secrets`` at ``0750``,
the ``db`` at ``0700`` -- and would tighten a pre-existing password file, so a
hand-dropped one converges too. ``step_ca.initialize_ca`` then runs the
non-interactive ``step ca init`` guarded by the absence of ``ca.json``: an
initialized CA is never re-run and never overwritten, which is why this script
is safe to keep in the rerun loop. ``step ca init`` always seeds one JWK
provisioner -- here the break-glass ``admin`` -- and ACME enrollment is added
separately by the provisioners script.

Run it with::

    uv run python examples/articles/step_ca/step_ca_initialize.py
    uv run python examples/articles/step_ca/step_ca_initialize.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op, step_ca

sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_ca_article_common import (
    CA_ADDRESS,
    CA_DNS,
    CA_NAME,
    CONFIG_PATH,
    DATA_DIR,
    DEMO_PASSWORD,
    INITIAL_PROVISIONER,
    PASSWORD_FILE,
    SECRETS_DIR,
    STEPPATH,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(
        files.install,
        name="Write the CA password file",
        content=DEMO_PASSWORD,
        dest=PASSWORD_FILE,
        mode="0400",
        user="step",
        group="step",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        step_ca.ensure_directories,
        name="Reconcile the CA directories",
        config_dir=f"{STEPPATH}/config",
        secrets_dir=SECRETS_DIR,
        data_dir=DATA_DIR,
        password_file=PASSWORD_FILE,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        step_ca.initialize_ca,
        name="Initialize the certificate authority",
        ca_name=CA_NAME,
        dns_names=CA_DNS,
        address=CA_ADDRESS,
        provisioner_name=INITIAL_PROVISIONER,
        password_file=PASSWORD_FILE,
        config_path=CONFIG_PATH,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
