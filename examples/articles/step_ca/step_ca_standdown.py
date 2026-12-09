# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Stop and disable the CA service; the lab's teardown pass.

The same ``configure_service`` operation, asked for the opposite state:
``running=False, enabled=False``. Nothing under ``/etc/step-ca`` is deleted --
the PKI, database and unit file stay in place, so rerunning the earlier
scripts brings the lab straight back. A converged stop is as silent as the
start: once the unit is inactive and disabled the operation yields nothing.

Run it with::

    uv run python examples/articles/step_ca/step_ca_standdown.py
    uv run python examples/articles/step_ca/step_ca_standdown.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, step_ca

sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_ca_article_common import (
    CERTS_DIR,
    CONFIG_PATH,
    DATA_DIR,
    PASSWORD_FILE,
    SERVICE,
    UNIT_PATH,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(
        step_ca.configure_service,
        name="Stop and disable the CA",
        service=SERVICE,
        unit_path=UNIT_PATH,
        config_path=CONFIG_PATH,
        password_file=PASSWORD_FILE,
        data_dir=DATA_DIR,
        certs_dir=CERTS_DIR,
        running=False,
        enabled=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
