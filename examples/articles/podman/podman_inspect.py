# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read rootless inventories; optionally verify both web endpoints and the generated service.

Built ``mutating=False``, ``collect`` gathers the Podman system-info, ps,
images, networks, volumes, pods and container and image inspect facts plus the
Quadlet generator, source, generated-service and linger state, printing them as
JSON. ``--check`` additionally requires the generated service active and both
loopback HTTP ports to return the expected body, and the script never deploys.

Run it with::

    uv run python examples/articles/podman/podman_inspect.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import Host, Shell, gather_fact, podman, quadlet

sys.path.insert(0, str(Path(__file__).resolve().parent))
from podman_article_common import (
    CONTAINER,
    SERVICE,
    checked,
    load_inventory,
    parser,
    preflight,
)
from podman_build import BUILT_IMAGE, PAGE


def http_command(port):
    return (
        "curl --fail --silent --show-error --max-time 5 --retry 5 "
        f"--retry-connrefused --retry-delay 1 http://127.0.0.1:{port}/"
    )


async def collect(inventory, contexts, *, check=False):
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        data = {
            "info": await gather_fact(hosts, podman.PodmanSystemInfo),
            "containers": await gather_fact(hosts, podman.PodmanPs),
            "images": await gather_fact(hosts, podman.PodmanImages),
            "networks": await gather_fact(hosts, podman.PodmanNetworks),
            "volumes": await gather_fact(hosts, podman.PodmanVolumes),
            "pods": await gather_fact(hosts, podman.PodmanPods),
            "container": await gather_fact(
                hosts, podman.PodmanContainerInspect, CONTAINER
            ),
            "built_image": await gather_fact(
                hosts, podman.PodmanImageInspect, BUILT_IMAGE
            ),
            "generator": await gather_fact(hosts, quadlet.QuadletGeneratorPath),
            "quadlet": {},
        }
        for host in hosts:
            context = contexts[host.name]
            if data["generator"][host.name]:
                data["quadlet"][host.name] = {
                    "sources": await quadlet.QuadletUnits.process(
                        host, context["source"]
                    ),
                    "services": await quadlet.QuadletGeneratedUnits.process(
                        host, (SERVICE,), user_mode=True
                    ),
                    "linger": await quadlet.UserLingerEnabled.process(
                        host, context["user"]
                    ),
                }
            if check:
                record = data["quadlet"].get(host.name, {})
                if (
                    record.get("services", {}).get(SERVICE, {}).get("active")
                    != "active"
                ):
                    raise RuntimeError(f"{host.name}: generated service is not active")
                for port, expected in (
                    (18080, "Welcome to nginx!"),
                    (18081, PAGE.strip()),
                ):
                    response = checked(
                        await Shell.process(host, command=http_command(port)),
                        host.name,
                        f"HTTP check on {port} failed",
                    )
                    if expected not in response:
                        raise RuntimeError(
                            f"{host.name}: unexpected HTTP content on {port}"
                        )
        return data
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument(
        "--check",
        action="store_true",
        help="require the complete two-service lab to respond",
    )
    args = cli.parse_args(argv)
    inventory = load_inventory(args.inventory)
    if not inventory:
        print("No Ubuntu hosts in the inventory; nothing to do.")
        return None
    contexts = await preflight(inventory, needs_quadlet=args.check)
    inventory = [entry for entry in inventory if entry["host"] in contexts]
    data = await collect(inventory, contexts, check=args.check)
    print(json.dumps(data, indent=2, sort_keys=True))
    return data


if __name__ == "__main__":
    asyncio.run(main())
