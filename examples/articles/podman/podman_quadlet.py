# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Build and supervise a rootless web service with network and volume Quadlets.

After building the site image it writes the network, volume and container
Quadlet sources (no per-file daemon reload), a ``checkpoint`` then an ``act``
runs the generator in dry-run to confirm the expected service is produced and
reloads the user manager, and a final ``quadlet.service`` request starts -- or
with ``--restart``, restarts -- the generated web service. Everything is user-
mode and ``when=is_ubuntu``.

Run it with::

    uv run python examples/articles/podman/podman_quadlet.py
"""

import asyncio
import shlex
import sys
from functools import partial
from pathlib import Path

from reemote import Shell, act, checkpoint, op, quadlet

sys.path.insert(0, str(Path(__file__).resolve().parent))
from podman_article_common import (
    PREFIX,
    QUADLET_CONTAINER,
    SERVICE,
    UNIT,
    checked,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)
from podman_build import BUILT_IMAGE
from podman_build import deploy as build_image

QUADLET_NETWORK = f"{PREFIX}-quadlet-net"
QUADLET_VOLUME = f"{PREFIX}-quadlet-cache"
SOURCES = (
    (f"{PREFIX}.network", (("Network", (("NetworkName", QUADLET_NETWORK),)),)),
    (f"{PREFIX}.volume", (("Volume", (("VolumeName", QUADLET_VOLUME),)),)),
    (
        UNIT,
        (
            ("Unit", (("Description", "Reemote rootless article web service"),)),
            (
                "Container",
                (
                    ("Image", BUILT_IMAGE),
                    ("ContainerName", QUADLET_CONTAINER),
                    ("PublishPort", "127.0.0.1:18081:80"),
                    ("Network", f"{PREFIX}.network"),
                    ("Volume", f"{PREFIX}.volume:/var/cache/nginx"),
                    ("Environment", "TZ=UTC"),
                    ("LogDriver", "journald"),
                ),
            ),
            ("Service", (("Restart", "on-failure"), ("TimeoutStartSec", "300"))),
            ("Install", (("WantedBy", "default.target"),)),
        ),
    ),
)
RELOAD = "systemctl --user daemon-reload"


def validation_command(context):
    return f"{shlex.quote(context['generator'])} --user --dryrun"


def deploy(host, context, *, restart=False):
    if not is_ubuntu(host):
        return
    yield from build_image(host, context)
    yield checkpoint(name="The site image exists")
    yield op(
        quadlet.directory,
        name="Create the user Quadlet directory",
        path=context["source"],
        mode="0755",
        when=is_ubuntu,
    )
    for filename, sections in SOURCES:
        yield op(
            quadlet.unit,
            name=f"Write {filename}",
            filename=filename,
            sections=sections,
            path=context["source"],
            user_mode=True,
            daemon_reload=False,
            when=is_ubuntu,
        )
    changes = yield checkpoint(name="All Quadlet sources are staged")
    result = yield act(
        Shell, name="Validate the user generator", command=validation_command(context)
    )
    generated = checked(result, host.name, "Quadlet validation failed")
    if SERVICE not in generated:
        raise RuntimeError(f"{host.name}: generator did not produce {SERVICE}")
    result = yield act(Shell, name="Reload the user manager", command=RELOAD)
    checked(result, host.name, "user daemon-reload failed")
    yield op(
        quadlet.service,
        name="Reconcile the generated web service",
        unit=SERVICE,
        state="restarted"
        if restart or any(entry.changed for entry in changes.log)
        else "started",
        user_mode=True,
        enabled=None,
        when=is_ubuntu,
    )


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument(
        "--restart",
        action="store_true",
        help="restart after validation, including recovery from an interrupted apply",
    )
    args = cli.parse_args(argv)
    return await execute(
        load_inventory(args.inventory),
        partial(deploy, restart=args.restart),
        apply_changes=args.apply,
        needs_quadlet=True,
        needs_linger=True,
    )


if __name__ == "__main__":
    asyncio.run(main())
