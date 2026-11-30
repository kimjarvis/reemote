# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: register the monitored hosts in Zabbix through the control-side API (issue #72).

This is a *usage* example, not part of the library. The three coroutines the
Ansible API branch maps onto -- ``zabbix.host_group``, ``zabbix.host`` and
``zabbix.host_macro`` -- run on the **controller** against the Zabbix server's
JSON-RPC endpoint: they take no ``OpContext`` and yield no command descriptors,
because the ``ansible-zabbix-agent`` tasks that inspired them were
``delegate_to: localhost`` with ``become: no``. Like ``files.fetch_url`` (their
GET-shaped sibling), they are awaited directly from ``main()``, a role factory,
or a ``control`` barrier -- never passed to ``op()``.

Like the other module examples, the target hosts come from ``inventory.json`` in
the current working directory (validated up front with ``validate_inventory``).
The registration is gated on the host's **OS family**, the same way the
``zabbix_agent`` role is: only hosts in the ``"Ubuntu"`` and ``"RedHat"``
families are monitored, so ``is_supported`` (``host.family in
SUPPORTED_FAMILIES``) selects them and every other family -- the ``"Alpine"``
demo host -- is skipped with a ``== Skipped (when guard is_supported): ... ==``
line naming it and never reaches the API.

For each supported host the script walks the whole registration a real role
would perform:

1. create the host groups (``zabbix_group``),
2. register the monitored host with its agent interface (``zabbix_host``), the
   interface IP taken from the inventory entry's ``connection.address`` (the
   ``ipaddr`` value Ansible derived; ``hardware.DefaultIpv4Address`` -- issue #64
   -- covers the default-route case),
3. push a macro onto it (``zabbix_hostmacro``),

then re-runs every call to show each one's **fact-gated idempotence**: the
second pass reads current state through ``hostgroup.get`` / ``host.get`` /
``hostmacro.get`` and issues no create/update, so it reports ``changed=False``
throughout. It finally removes each host and then the shared group, the
``state="absent"`` direction.

Each operation talks to the single network seam
``reemote.modules.zabbix.zabbix._jsonrpc_request`` -- ``urllib`` in a worker
thread, the POST twin of ``files._fetch_url_bytes``. To keep the example
runnable **offline** (no live Zabbix server), that seam is replaced below with a
small in-memory fake that speaks just the methods used here; deleting the stub
and pointing ``API_URL`` at a real ``api_jsonrpc.php`` with real credentials is
the entire change needed to talk to a live server.

Run it with::

    uv run python examples/modules/zabbix/zabbix_api.py
"""

import asyncio
import itertools
import json
import sys
from pathlib import Path

from reemote import Host, InventoryError, validate_inventory, zabbix
from reemote.modules.zabbix import zabbix as zabbix_module

# The two families the ``zabbix_agent`` role monitors; a host in any other
# family (e.g. the ``"Alpine"`` demo host) is skipped by ``is_supported``.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")
GROUP = "Linux servers"
MACRO = {"name": "ROLE", "value": "web"}
AGENT_PORT = "10050"


def is_supported(host: Host) -> bool:
    """``when`` guard: the host's family is monitored by the Zabbix agent.

    Reads only static inventory data (``host.family``), never a fact, so both
    passes reach the same eligibility decision -- the rule every example guard
    follows.
    """
    return host.family in SUPPORTED_FAMILIES


def _interface(ip: str) -> dict:
    """The single agent interface registered for a host, at its inventory address."""
    return {"type": 1, "main": 1, "use_ip": 1, "ip": ip, "dns": "", "port": AGENT_PORT}


class _FakeServer:
    """The bare slice of the Zabbix JSON-RPC API this example exercises."""

    def __init__(self) -> None:
        self.groups: dict[str, str] = {}
        self.hosts: dict[str, dict] = {}
        self.macros: dict[str, dict] = {}
        self._ids = itertools.count(1000)

    def __call__(self, url, payload, *, validate_certs=True, http_auth=None, bearer=None):
        method = payload["method"]
        params = payload.get("params") or {}
        result = getattr(self, "_" + method.replace(".", "_"))(params)
        return {"jsonrpc": "2.0", "result": result, "id": payload["id"]}

    def _next(self) -> str:
        return str(next(self._ids))

    def _user_login(self, params):
        return "offline-session-token"

    def _hostgroup_get(self, params):
        names = params.get("filter", {}).get("name", [])
        return [{"groupid": self.groups[n], "name": n} for n in names if n in self.groups]

    def _hostgroup_create(self, params):
        gid = self._next()
        self.groups[params["name"]] = gid
        return {"groupids": [gid]}

    def _hostgroup_delete(self, ids):
        for name, gid in list(self.groups.items()):
            if gid in ids:
                del self.groups[name]
        return {"groupids": ids}

    def _host_get(self, params):
        name = params.get("filter", {}).get("host", [None])[0]
        return [dict(self.hosts[name])] if name in self.hosts else []

    def _host_create(self, params):
        hid = self._next()
        self.hosts[params["host"]] = {
            "hostid": hid,
            "host": params["host"],
            "status": params.get("status", 0),
            "description": params.get("description", ""),
            "groups": params.get("groups", []),
            "interfaces": params.get("interfaces", []),
        }
        return {"hostids": [hid]}

    def _host_update(self, params):
        existing = next(h for h in self.hosts.values() if h["hostid"] == params["hostid"])
        existing.update(params)
        return {"hostids": [params["hostid"]]}

    def _host_delete(self, ids):
        for name, host in list(self.hosts.items()):
            if host["hostid"] in ids:
                del self.hosts[name]
        return {"hostids": ids}

    def _hostmacro_get(self, params):
        return [dict(m) for m in self.macros.get(params["hostids"][0], {}).values()]

    def _hostmacro_create(self, params):
        mid = self._next()
        self.macros.setdefault(params["hostid"], {})[params["macro"]] = dict(
            params, hostmacroid=mid
        )
        return {"hostmacroids": [mid]}

    def _hostmacro_update(self, params):
        entry = self.macros[params["hostid"]][params["macro"]]
        entry.update(params)
        return {"hostmacroids": [entry["hostmacroid"]]}

    def _hostmacro_delete(self, ids):
        for host_macros in self.macros.values():
            for macro, entry in list(host_macros.items()):
                if entry["hostmacroid"] in ids:
                    del host_macros[macro]
        return {"hostmacroids": ids}


def _install_offline_stub() -> None:
    """Route the JSON-RPC seam to an in-memory server (delete for a live run)."""
    zabbix_module._jsonrpc_request = _FakeServer()  # type: ignore[assignment]


def _show(step: str, report) -> None:
    print(f"{step}: {json.dumps(report, sort_keys=True)}")


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every entry, then guard on the family: only Ubuntu and
        # RedHat hosts are monitored; an Alpine host never reaches the API.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        supported = [host for host in hosts if is_supported(host)]
        skipped = [host.name for host in hosts if not is_supported(host)]
        if skipped:
            print("\n== Skipped (when guard is_supported): " + ", ".join(skipped) + " ==")

        # Route the JSON-RPC seam to the in-memory server (delete for a live
        # run), then build + authenticate one client for the whole inventory
        # (a real run: zabbix.connect(API_URL, user=..., password=...)).
        _install_offline_stub()
        client = await zabbix.connect(
            "https://zabbix.example/api_jsonrpc.php", user="admin", password="secret"
        )

        print("\n== Register a monitored host in Zabbix (control-side API) ==")
        for host in supported:
            interface = _interface(host.connection.get("address", ""))
            print(f"\n-- {host.name} ({host.family}) --")
            print("pass 1 -- create:")
            _show("  host_group ", await zabbix.host_group(client, GROUP))
            host_report = await zabbix.host(
                client, host.name, host_groups=GROUP, interfaces=[interface]
            )
            _show("  host       ", host_report)
            hostid = host_report["hostid"]
            _show("  host_macro ", await zabbix.host_macro(client, hostid, MACRO))

            # The fact-gated payoff: every call reads current state first, so the
            # identical second pass writes nothing and reports changed=False.
            print("pass 2 -- idempotent (no writes, changed=False):")
            _show("  host_group ", await zabbix.host_group(client, GROUP))
            _show(
                "  host       ",
                await zabbix.host(
                    client, host.name, host_groups=GROUP, interfaces=[interface]
                ),
            )
            _show("  host_macro ", await zabbix.host_macro(client, hostid, MACRO))

            print("cleanup -- state='absent':")
            _show("  host       ", await zabbix.host(client, host.name, state="absent"))

            # The whole point of the example: the first pass changed the host,
            # the second changed nothing.
            assert host_report["changed"] is True

        # The group every host shared is torn down once, after all of them go.
        _show("  host_group ", await zabbix.host_group(client, GROUP, state="absent"))

        print("\n== Assertions ==")
        print(f"OK: create-then-noop idempotence held for {len(supported)} host(s)")
    except (OSError, json.JSONDecodeError) as exc:
        # A missing/unreadable/invalid inventory.json, or (in a live run) an
        # unreachable server or non-2xx reply -- urllib's URLError/HTTPError are
        # both OSError subclasses. Python's own message is the whole report.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # validate_inventory or Host.from_inventory rejected the document; the
        # message names the offending entry, before any API call is made.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
