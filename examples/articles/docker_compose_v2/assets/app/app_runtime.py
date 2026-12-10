# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Small Redis-backed counter; a teaching application, not a production server.

This is the container's own HTTP server, not a reemote example: ``response``
pings Redis and returns the release/environment body (and an incremented
``hits`` counter on ``/``), mapping any backend error to a ``503`` that never
leaks credentials. It is staged by ``compose_stage`` and run only inside the
built image; on the controller ``main`` short-circuits because ``redis`` is
absent.
"""

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def response(path, cache, release, environment, errors=(OSError,)):
    if path not in ("/", "/health"):
        return 404, {"status": "not found"}
    try:
        cache.ping()
        body = {"status": "ok", "release": release, "environment": environment}
        if path == "/":
            body["hits"] = cache.incr("hits")
        return 200, body
    except errors:
        # Do not return credentials or backend exception details to the client.
        return 503, {"status": "unavailable", "release": release}


def make_handler(cache, release, environment, errors=(OSError,)):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status, body = response(self.path, cache, release, environment, errors)
            data = (json.dumps(body) + "\n").encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def main():
    # Only the application container needs this dependency; the controller does not.
    try:
        import redis
    except ModuleNotFoundError:
        print(
            "redis is not installed here; app_runtime only runs inside the "
            "application container. Nothing to do on the controller."
        )
        return

    cache = redis.Redis(host="redis", socket_timeout=2, socket_connect_timeout=2)
    handler = make_handler(
        cache, os.environ["APP_RELEASE"], os.environ["APP_ENV"], (redis.RedisError,)
    )
    with ThreadingHTTPServer(("0.0.0.0", 8000), handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
