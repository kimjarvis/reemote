# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: wait until the provisioned web server serves a page.

This is a *usage* example, not part of the library. It shows the HTTP half of
reemote's **waiting** design -- the primitive that replaces an Ansible ``uri``
+ ``until`` readiness task (issue #43). ``server.wait`` and
``server.wait_service`` only ask whether a *port* is listening or a *unit*
reports ``active``; neither reads an HTTP response. A daemon can hold its port
open long before it can serve requests -- a socket-activated unit owns the
listen socket while its workers come up, and an application server such as
Jenkins keeps answering ``"Please wait while"`` *while it upgrades, port already
listening*. To gate on the application rather than the socket, ``server.wait_url``
polls a readiness check built on two primitives:

* the ``HttpEndpoint`` fact, which runs ``curl -s -w '\\n%{http_code}' <url>``
  **on the host** and returns the ``{status, body}`` record, so a ``localhost``
  URL means the target's own loopback -- the daemon this deploy is waiting on,
  which the controller has no route to; and
* the ``EndpointReady`` predicate, which decides readiness from that record.

The waited-for service is the provisioned web server -- ``httpd`` on the
RedHat hosts, ``nginx`` on the Ubuntu and Alpine ones. Ubuntu and Alpine
have no index document, so ``nginx`` replies ``404`` with its ``"nginx"`` error
page (the Ubuntu build signs it ``"nginx/1.24.0 (Ubuntu)"``). The RedHat hosts
currently answer an empty ``/var/www/html`` with ``200`` and an ``"Index of /"``
autoindex, whose body is configuration-dependent. Rather than pin that output,
the example installs ``/var/www/html/reemote-ready.txt`` on RedHat and polls
that deterministic document. ``ready_marker`` therefore picks the per-family
body marker, and the accepted ``status`` is ``(200, 403, 404)``: ``nginx`` uses
``404``, the readiness document uses ``200``, and the ``403`` remains useful for
the Jenkins case this primitive was built for. Gating on the document rather
than the listening socket is the whole point: a status the daemon chose to
answer with, carrying the expected string, proves it is serving. That role's
other half -- waiting for an upgrade page to *clear* -- is the same predicate
with ``absent="Please wait while"``. Either way it is one named in-deploy
request, polled by the driver every ``interval`` seconds up to ``timeout``
(raising ``WaitTimeoutError`` and aborting the run otherwise).

``server.wait_url`` is the third specialised wait -- the HTTP counterpart to
``server.wait`` (a port) and ``server.wait_service`` (a unit): a thin
composition of the very same ``WaitForFactCommand`` descriptor those two yield,
over the ``HttpEndpoint`` fact and an ``EndpointReady`` predicate it builds from
its arguments. Like every wait it reads no facts and is always planned as a
change -- whether the endpoint is *already* ready is discovered at apply time by
the driver's poll loop, never at plan time, and a zero ``timeout`` still polls
once so an already-ready endpoint always succeeds. The only change request is
the idempotent RedHat readiness-file install, so this run plans no change on a
host that already carries it while the wait is planned again.

**Prerequisite.** This example assumes the supporting software is already
present and its web server already running: the aggregate provisioning installs
``nginx`` (plus ``curl`` on Alpine, which the endpoint poll needs) on the Ubuntu
and Alpine hosts and ``httpd`` on the RedHat ones and starts and enables the
unit; the standalone ``provision_server.py --inventory inventory.json --present
True`` installs it. On RedHat the deploy installs a small readiness document
under the server's document root, so the HTTP check does not depend on the
distribution's empty-directory response. The example does not provision or
start the server itself.

The request stays deterministic because ``wait_url`` rebuilds its
``EndpointReady`` predicate from its arguments in both phases, and a frozen
dataclass compares by value -- so the descriptor is identical in prepare and
apply (a freshly built lambda would not be). The accepted ``status`` codes are a
tuple, never a list, because the request must stay hashable, and the unit name,
body marker and readiness URL come from ``web_server_unit``/``ready_marker``/
``web_url``, static ``host.family`` branches of the kind the ``systemd``
examples make.

The wait does not start the daemon: stop the server by hand (``sudo systemctl
stop httpd``, ``rc-service nginx stop``) and the wait times out, because the
provisioned server is expected to be running. Unlike the pytest suite -- which
injects ``SimulatedHost``, seeds its ``http_endpoints`` seam and never touches
the network -- this example uses the *default* factory (``Host.from_inventory``):
each plain ``Host`` opens an asyncssh connection and polls the endpoint with
``curl`` until the web server answers.

No request carries a ``when`` guard, so no step renders as ``[skipped: when
guard ...]`` in its lockstep slot: an HTTP answer is an HTTP answer on every
Linux distribution, and the ``"Alpine"``, ``"Ubuntu"`` and ``"RedHat"`` hosts all
get the poll, and RedHat also gets the readiness-file install that makes its
poll deterministic. What differs by family is the marker string and the URL,
all read from static inventory data, never a mutable fact, so both deploy
phases decide alike.

The run is self-restoring for its own change: a cleanup deploy in a ``finally``
removes the RedHat readiness document it installed, so the shared hosts come
back as the sweep found them. The provisioned web server is left running and
enabled. ``--check`` (``-c``) stops after the read-only dry plan and skips the
cleanup because nothing is applied.

The inventory is read from the file named by ``--inventory`` (e.g. ``inventory.json``);
edit that file to target your machines.

Run it with::

    uv run python examples/modules/server/server_wait_url.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path, PurePosixPath

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    WaitTimeoutError,
    files,
    format_log,
    format_plan,
    op,
    run,
    server,
    validate_inventory,
)

# The shared provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_server`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_server import inventory_parser

# The endpoint each host probes for itself (host-local, so ``localhost`` is the
# target's own loopback, where its web server listens). Ubuntu and Alpine poll
# the daemon's own error page; RedHat polls a deterministic document installed
# by this deploy because its empty document root currently returns an autoindex.
WEB_URL = "http://localhost/"
REDHAT_READY_PATH = "/var/www/html/reemote-ready.txt"
REDHAT_READY_CONTENT = "reemote ready\n"
REDHAT_READY_URL = (
    f"http://localhost/{PurePosixPath(REDHAT_READY_PATH).name}"
)

# Every accepted answer proves HTTP service: nginx's 404 error page, the RedHat
# readiness document's 200, and the 403 an application such as Jenkins can return
# while it is still starting. A refused connection reports ``None`` instead, so
# the wait still fails while nothing is listening.
READY_STATUS = (200, 403, 404)


def ready_marker(host: Host) -> str:
    """A string in the document this family's deploy waits for.

    RedHat polls the readiness document installed below, whose body is fixed;
    Ubuntu and Alpine poll nginx's own ``404`` error page signed ``"nginx"``.
    Matching the expected content separates this from the port wait: it fails
    while nothing has answered over HTTP, even if the listen socket is already
    open. ``host.family`` is inventory data, so both phases pick the same marker.
    """
    return "reemote ready" if host.family == "RedHat" else "nginx"


def web_url(host: Host) -> str:
    """The deterministic HTTP endpoint for this family's readiness check."""
    return REDHAT_READY_URL if host.family == "RedHat" else WEB_URL


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the RedHat readiness document, then wait for the expected page.

    RedHat first installs a deterministic readiness document; every host then
    gets the HTTP poll. Each host's sequence is identical in the prepare and
    apply phases. ``ready_marker`` and ``web_url`` read only static inventory
    data. The readiness-file request is elevated -- the poll itself runs
    ``curl`` as the login user -- and the family is selected by an ``if`` on
    that static value, never by a ``when`` guard.
    """
    if host.family == "RedHat":
        yield op(
            files.install,
            name="Install the readiness document",
            content=REDHAT_READY_CONTENT,
            dest=REDHAT_READY_PATH,
            mode="0644",
            sudo=True,
        )
    # ``server.wait_url`` polls the ``HttpEndpoint`` fact through an
    # ``EndpointReady`` predicate built from these arguments. The accepted
    # status and the body marker say "the daemon answers over HTTP", not "the
    # port is open"; ``status`` is a tuple, never a list, so the request stays
    # hashable.
    yield op(
        server.wait_url,
        name="Wait for the web server to answer over HTTP",
        url=web_url(host),
        status=READY_STATUS,
        contains=ready_marker(host),
        timeout=60.0,
        interval=2.0,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the RedHat readiness document the deploy installed.

    Only RedHat carries a file the example adds; the provisioned web server is
    left running and enabled. The file operation is idempotent, so a host
    already cleaned up plans no change.
    """
    if host.family == "RedHat":
        yield op(
            files.file,
            name="Remove the readiness document",
            path=REDHAT_READY_PATH,
            present=False,
            sudo=True,
        )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # --dry: prepare phase only. The readiness-file install is read-only
        # planned; nothing is polled -- the wait is simply planned, always as a
        # change, and its loggable form names the fact and predicate the apply
        # phase will poll.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts. RedHat first
            # installs the readiness document; every host then polls its endpoint
            # with curl until the expected content is served (or raises
            # WaitTimeoutError after 60s).
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove the RedHat readiness document whatever happened above --
            # the shared hosts must come back as the sweep found them. A cleanup
            # failure must not replace the deploy's own error: print it and
            # exit non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up the readiness document ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except HostConnectionError as exc:
        # A host could not be reached over SSH at all. Report it plainly --
        # naming every unreachable host -- instead of dumping an asyncssh
        # traceback, and exit non-zero so the failure is script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except PrivilegeError as exc:
        # The host was reached but rejected the elevation -- a wrong
        # ``sudo_password``, a run-as user the login user may not become, or no
        # ``doas`` rule at all. One line naming the host; the detail stays on
        # ``__cause__``.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except CommandError as exc:
        # A ``systemctl``/``rc-service`` invocation exited non-zero (an unknown
        # or masked unit, for instance), or the endpoint poll found no ``curl``
        # on the target (``CommandNotFoundError``, the subclass) -- a missing
        # probe tool is a host that cannot answer the question, not an endpoint
        # that stays unready. The typed message already names the host, the
        # credential-free command and its stderr.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except WaitTimeoutError as exc:
        # The web server never answered the endpoint as requested within the
        # timeout. The message carries the host, the wait descriptor and the
        # last polled ``HttpEndpointInfo`` record -- the status and body that
        # kept failing the predicate -- which is everything worth printing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
