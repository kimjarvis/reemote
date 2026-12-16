# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read back the CA state with the five step_ca facts; mutate nothing.

The facts mirror what the operations reconcile:

* ``StepCaVersion`` / ``StepCliVersion`` -- the installed release of each
  binary, or ``None`` when it is absent;
* ``StepCaInitialized`` -- whether ``ca.json`` exists, the guard that makes
  initialization once-only;
* ``StepCaConfig`` -- the parsed ``ca.json`` (or ``None``), which is where the
  provisioner names and the listen address are read from;
* ``StepCaCertInfo`` -- subject, issuer and expiry of the root certificate,
  via ``step certificate inspect``.

``ca.json`` and the root key live under root-owned directories, so the
version-free reads go through the family's two-tier elevation: unprivileged
``cat``/``stat`` first, and the elevated re-read only on a refusal. Pass
``--check`` to exit nonzero until the pinned binaries, an initialized CA,
both article provisioners and an inspectable root certificate are all there.

Run it with::

    uv run python examples/articles/step_ca/step_ca_inspect.py
    uv run python examples/articles/step_ca/step_ca_inspect.py --check
"""

import asyncio
import sys
from pathlib import Path

from reemote import (
    Host,
    StepCaCertInfo,
    StepCaConfig,
    StepCaInitialized,
    StepCaVersion,
    StepCliVersion,
    gather_fact,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_ca_article_common import (
    ACME_PROVISIONER,
    CI_PROVISIONER,
    CONFIG_PATH,
    ROOT_CERT,
    STEP_VERSION,
    load_inventory,
    parser,
)


async def collect(hosts):
    """Gather every step_ca fact and align the rows per host."""
    ca_versions = await gather_fact(hosts, StepCaVersion)
    cli_versions = await gather_fact(hosts, StepCliVersion)
    initialized = await gather_fact(hosts, StepCaInitialized, config_path=CONFIG_PATH)
    configs = await gather_fact(hosts, StepCaConfig, config_path=CONFIG_PATH)
    roots = await gather_fact(hosts, StepCaCertInfo, cert_path=ROOT_CERT)
    rows = {}
    for host in hosts:
        config = configs[host.name]
        authority = (config or {}).get("authority")
        if isinstance(authority, dict):
            entries = authority.get("provisioners", [])
        else:
            entries = (config or {}).get("provisioners", [])
        rows[host.name] = {
            "step_ca_version": ca_versions[host.name],
            "step_version": cli_versions[host.name],
            "initialized": initialized[host.name],
            "provisioners": tuple(
                f"{p.get('name')} ({p.get('type')})" for p in entries
            ),
            "root": roots[host.name],
        }
    return rows


def complete(rows):
    """Whether each host carries the fully built-out lab CA."""
    wanted = {ACME_PROVISIONER, CI_PROVISIONER}
    return all(
        row["step_ca_version"] == STEP_VERSION
        and row["step_version"] == STEP_VERSION
        and row["initialized"]
        and wanted <= {name.split(" (")[0] for name in row["provisioners"]}
        and row["root"] is not None
        for row in rows.values()
    )


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument(
        "--check",
        action="store_true",
        help="exit nonzero until the lab CA is fully built out",
    )
    args = cli.parse_args(argv)
    inventory = load_inventory(args.inventory)
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        rows = await collect(hosts)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for name, row in rows.items():
        print(f"== {name} ==")
        print(f"step-ca version: {row['step_ca_version'] or '(not installed)'}")
        print(f"step version:    {row['step_version'] or '(not installed)'}")
        print(f"CA initialized:  {'yes' if row['initialized'] else 'no'}")
        print("provisioners:")
        for provisioner in row["provisioners"]:
            print(f"  {provisioner}")
        root = row["root"]
        if root is None:
            print(f"root certificate: {ROOT_CERT} not inspectable")
        else:
            print(f"root certificate: {root['subject']}")
            print(f"  expires: {root['not_after']}")

    if args.check:
        if not complete(rows):
            raise SystemExit(1)
        print("the lab CA is complete on every host")
    return rows


if __name__ == "__main__":
    asyncio.run(main())
