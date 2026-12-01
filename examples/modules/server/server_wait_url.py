# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: converge a web server on real hosts of every family, then wait until it serves a page.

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

The waited-for service is the web server this example provisions -- ``httpd`` on
the RedHat hosts, ``nginx`` on the Ubuntu and Alpine ones. Ubuntu and Alpine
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
once so an already-ready endpoint always succeeds. The service request is the
idempotent half: it starts and enables the unit only where the state differs, so
this run plans no service change on a converged host while the wait is planned
again.

**The start is the family's own tool.** The first request branches on the static
``host.family`` rather than guarding the host away: ``systemd.service``
(``systemctl start``/``enable``) on the Ubuntu and RedHat hosts,
``openrc.service`` (``rc-service nginx start``, ``rc-update add nginx default``)
on the Alpine one, which ships no ``systemctl``. Both carry the same name and the
same ``running``/``enabled`` arguments, so each host's sequence stays identical
in the prepare and apply phases. ``daemon_reload=True`` rides the systemd request
because ``main`` may have installed the unit moments earlier -- the gate reads
``SystemdNeedDaemonReload``, so a host whose unit files are unchanged plans no
reload at all.

**Provisioning.** The example installs its own prerequisite:
``provision_web_server`` from ``provision_server.py`` puts ``nginx`` (plus
``curl`` on Alpine, which the endpoint poll needs) on the Ubuntu and Alpine hosts
and ``httpd`` on the RedHat ones. On RedHat the deploy then installs a small
readiness document under the server's document root, so the HTTP check does not
depend on the distribution's empty-directory response.

The request stays deterministic because ``wait_url`` rebuilds its
``EndpointReady`` predicate from its arguments in both phases, and a frozen
dataclass compares by value -- so the descriptor is identical in prepare and
apply (a freshly built lambda would not be). The accepted ``status`` codes are a
tuple, never a list, because the request must stay hashable, and the unit name,
body marker and readiness URL come from ``web_server_unit``/``ready_marker``/
``web_url``, static ``host.family`` branches of the kind the ``systemd``
examples make.

Stop the server by hand (``sudo systemctl stop httpd``, ``rc-service nginx
stop``) and the same deploy shows the pair working in sequence: the service
request starts the unit, the wait polls the endpoint with ``curl`` until the page
is served again. Unlike the pytest suite -- which injects ``SimulatedHost``,
seeds its ``http_endpoints`` seam and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``): each plain ``Host`` opens
an asyncssh connection, reads the unit state for real, runs ``systemctl`` under
``sudo`` (or ``rc-service`` under the driver's passwordless ``doas -n``), and
polls the endpoint until the web server answers.

No request carries a ``when`` guard, so no step renders as ``[skipped: when
guard ...]`` in its lockstep slot: an HTTP answer is an HTTP answer on every
Linux distribution, and the ``"Alpine"``, ``"Ubuntu"`` and ``"RedHat"`` hosts all
get both the start request and the poll, and RedHat also gets the readiness-file
install that makes its poll deterministic. What differs by family is the service
tool, the unit name, the marker string, the URL and the escalator, since the
Alpine demo host ships no ``sudo`` binary. All of it reads static inventory data, never a
mutable fact, so both deploy phases decide alike.

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/server/server_wait_url.py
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
    openrc,
    run,
    server,
    systemd,
    validate_inventory,
)

# The shared provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_server`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_server import provision_web_server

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


def is_alpine(host: Host) -> bool:
    """Whether the host runs OpenRC (and escalates with ``doas``).

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- but the choice of
    service tool and escalator: the Alpine demo host has no ``systemctl`` and no
    ``sudo``, so its request is ``openrc.service`` under ``doas``, while the
    Ubuntu and RedHat hosts manage the unit through ``systemd.service`` under
    ``sudo``.
    """
    return host.family == "Alpine"


def web_server_unit(host: Host) -> str:
    """The web server this family installs and runs (static data only).

    ``httpd`` on the RHEL-family hosts, ``nginx`` on the Ubuntu and Alpine
    ones -- the units ``provision_web_server`` puts on the box.
    ``host.family`` is inventory data, so the name is the same value in both
    deploy phases.
    """
    return "httpd" if host.family == "RedHat" else "nginx"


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
    """Converge the web server, then wait for it to serve the expected page.

    RedHat first installs a deterministic readiness document; every host then
    gets the service request and the HTTP poll. Each host's sequence is identical
    in the prepare and apply phases. ``web_server_unit``, ``ready_marker`` and
    ``web_url`` read only static inventory data. The service and readiness-file
    requests are elevated -- the poll itself runs ``curl`` as the login user --
    and which tool manages the unit is decided by an ``if`` on that static
    family, never by a ``when`` guard.
    """
    doas = is_alpine(host)
    unit = web_server_unit(host)
    if host.family == "RedHat":
        yield op(
            files.install,
            name="Install the readiness document",
            content=REDHAT_READY_CONTENT,
            dest=REDHAT_READY_PATH,
            mode="0644",
            sudo=True,
        )
    if doas:
        yield op(
            openrc.service,
            name="Start the web server",
            service=unit,
            running=True,
            enabled=True,
            doas=True,
        )
    else:
        yield op(
            systemd.service,
            name="Start the web server",
            service=unit,
            running=True,
            enabled=True,
            daemon_reload=True,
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


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install the family's web server (and Alpine's curl) first, so the
        # service request below has a unit to start, the poll has a daemon to
        # answer it, and RedHat has a document root for its readiness file.
        print("\n== Provisioning the web server (provision_server.py) ==")
        await provision_web_server(inventory)

        # --dry: prepare phase only. The unit state is still gathered over SSH
        # (read-only) so the plan reflects each host's real pre-deployment
        # state; nothing is started and nothing is polled -- the readiness wait
        # is simply planned, always as a change, and its loggable form names the
        # fact and predicate the apply phase will poll.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply in lockstep across hosts. RedHat first
        # installs the readiness document; every host then starts and enables the
        # unit where it differs and polls its endpoint with curl until the
        # expected content is served (or raises WaitTimeoutError after 60s).
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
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
