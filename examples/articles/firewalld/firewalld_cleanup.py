# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove only reserved lab objects; leave the installed daemon and policy alone.

The deploy reads the runtime and permanent ``FirewalldZones`` and the default
zone as facts, then refuses (raises) if a lab zone is the default or any zone
carries non-lab bindings or reuses ``SERVICE``. Only after those guards pass
does it unpublish ``zone_service``, remove the zones and service, conditionally
``reload``, and delete the greeting directory, all ``sudo``/``when=is_ubuntu``.

Run it with::

    uv run python examples/articles/firewalld/firewalld_cleanup.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import changed_hosts, checkpoint, fact, files, firewalld, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import (
    HELLO_DIR,
    SERVICE,
    SOURCES,
    ZONES,
    authorize_reload,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)
from firewalld_install import provision


def build_deploy(*, force_reload=False):
    def deploy(host):
        if not is_ubuntu(host):
            return
        runtime = yield fact(firewalld.FirewalldZones)
        permanent = yield fact(firewalld.FirewalldZones, permanent=True)
        default = yield fact(firewalld.FirewalldDefaultZone)
        if default in ZONES:
            raise RuntimeError("refusing to remove a lab zone used as the default")
        for records in (runtime, permanent):
            for zone, record in records.items():
                if zone in ZONES:
                    if record["interfaces"] or set(record["sources"]) - set(SOURCES):
                        raise RuntimeError(f"{zone}: non-lab bindings; refusing cleanup")
                elif SERVICE in record["services"]:
                    raise RuntimeError(f"{zone}: non-lab use of {SERVICE}; refusing cleanup")
        for zone in ZONES:
            yield op(firewalld.zone_service, name=f"Unpublish {zone}", zone=zone,
                     service=SERVICE, present=False, sudo=True, when=is_ubuntu)
            yield op(firewalld.zone, name=f"Remove {zone}", zone=zone,
                     present=False, sudo=True, when=is_ubuntu)
        yield op(firewalld.service, name="Remove the application definition", service=SERVICE,
                 present=False, sudo=True, when=is_ubuntu)
        report = yield checkpoint("Lab definitions removed")
        names = (*tuple(f"Remove {zone}" for zone in ZONES), "Remove the application definition")
        if (force_reload or host.name in changed_hosts(report, names)
                or any(zone in runtime for zone in ZONES)):
            yield op(firewalld.reload, name="Withdraw the runtime lab", sudo=True, when=is_ubuntu)
        yield op(files.directory, name="Remove the greeting directory", path=HELLO_DIR,
                 present=False, when=is_ubuntu)
    return deploy


async def main(argv=None):
    cli = parser(__doc__, reloads=True)
    args = cli.parse_args(argv)
    authorize_reload(cli, args)
    return await execute(load_inventory(args.inventory),
                         build_deploy(force_reload=args.force_reload),
                         apply_changes=args.apply, provision=provision)


if __name__ == "__main__":
    asyncio.run(main())
