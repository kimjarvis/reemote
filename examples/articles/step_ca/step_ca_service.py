# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the CA under systemd with a hardened unit.

``step_ca.configure_service`` renders the unit file itself -- ``User=step``,
``NoNewPrivileges``, ``PrivateTmp``, ``ProtectSystem=strict`` and the two
``ReadWritePaths`` for the database and certs directories -- and installs it
only when the text on disk differs. A unit change brings a ``daemon-reload``
and, since the request is ``running=True``, a restart in the same
``StepServiceCommand``; a converged host where the unit matches and the
service is active and enabled yields nothing. The default
``bind_capability=False`` is correct here because the lab CA listens on the
unprivileged loopback port; grant it only when moving to ``:443``.

Run it with::

    uv run python examples/articles/step_ca/step_ca_service.py
    uv run python examples/articles/step_ca/step_ca_service.py --apply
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
        name="Run the CA under systemd",
        service=SERVICE,
        unit_path=UNIT_PATH,
        config_path=CONFIG_PATH,
        password_file=PASSWORD_FILE,
        data_dir=DATA_DIR,
        certs_dir=CERTS_DIR,
        running=True,
        enabled=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
