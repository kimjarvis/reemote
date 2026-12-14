# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Stage a checksum-pinned local or HTTPS RPM, then install its exact version.

The artifact is operator input, so a run that names no source is a clean skip
rather than an invented plan; once a source is named, the digest and the provided
package name stay mandatory.

Run it with::

    uv run python examples/articles/dnf/dnf_article_rpm.py
"""

import asyncio
import hashlib
import re
import sys
from pathlib import Path

from reemote import dnf, files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dnf_article_common import execute, is_redhat, load_inventory, parser

RPM_PATH = "/tmp/reemote-dnf-article.rpm"
VALIDATE = "rpmkeys --checksig {spool}"


def build_deploy(*, content=b"", url=None, checksum=None, package="myapp", dependencies=()):
    def deploy(host):
        if dependencies:
            yield op(
                dnf.packages,
                name="Install the RPM's declared prerequisites",
                packages=dependencies,
                sudo=True,
                when=is_redhat,
            )
        if url:
            yield op(
                files.download_url,
                name="Stage the checksum-pinned RPM from HTTPS",
                url=url,
                checksum=checksum,
                dest=RPM_PATH,
                mode="0644",
                validate=VALIDATE,
                sudo=True,
                when=is_redhat,
            )
        else:
            yield op(
                files.install,
                name="Stage the verified local RPM bytes",
                content=content,
                dest=RPM_PATH,
                mode="0644",
                validate=VALIDATE,
                sudo=True,
                when=is_redhat,
            )
        yield op(
            dnf.rpm,
            name="Install the staged RPM",
            src=RPM_PATH,
            package=package,
            sudo=True,
            when=is_redhat,
        )

    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    source = cli.add_mutually_exclusive_group()
    source.add_argument("--rpm-file", type=Path, help="RPM on the control machine")
    source.add_argument("--url", help="immutable HTTPS RPM URL")
    cli.add_argument("--sha256", help="digest from authenticated release metadata")
    cli.add_argument("--package", help="package name provided by the RPM")
    cli.add_argument("--dependency", action="append", default=[])
    args = cli.parse_args(argv)
    if not args.rpm_file and not args.url:
        # Nothing was named, so nothing is staged or installed. The row says which
        # inputs it needs instead of exiting 2 in ``argparse`` before it can speak,
        # and it never reaches an inventory or a host.
        print("No --rpm-file or --url given; pass a source with --sha256 and "
              "--package to preview the staging and install plan.")
        return None
    if not args.sha256:
        cli.error("--sha256 is required with an RPM source")
    if not args.package:
        cli.error("--package is required with an RPM source")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", args.sha256):
        cli.error("--sha256 must be a 64-digit hexadecimal digest")
    if args.url and not args.url.startswith("https://"):
        cli.error("--url must use HTTPS")
    inventory = load_inventory(args.inventory)
    content = args.rpm_file.read_bytes() if args.rpm_file else b""
    if args.rpm_file and hashlib.sha256(content).hexdigest() != args.sha256.lower():
        cli.error("local RPM SHA-256 mismatch; no host was contacted")
    deploy = build_deploy(
        content=content,
        url=args.url,
        checksum=f"sha256:{args.sha256.lower()}",
        package=args.package,
        dependencies=tuple(args.dependency),
    )
    return await execute(inventory, deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
