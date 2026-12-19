# Worked example — an nginx role, migrated end to end

A complete Phase 0→7 pass over a small but realistic role, producing the
**five-artifact deliverable set** the new design requires:

1. `src/reemote/roles/nginx.py` — the role module (library code);
2. an edit to `src/reemote/roles/__init__.py` — the explicit re-export;
3. `examples/roles/nginx.py` — a standalone runnable example program;
4. `docs/roles/nginx.md` (+ a `zensical.toml` `Roles:` nav row) — modelled on
   [`docs/roles/apache.md`](../../../docs/roles/apache.md);
5. `tests/roles/test_nginx.py` — an offline wave test through `run_waves`.

It exercises four constructs at once: a **handler that becomes a
`checkpoint`**, **defaults + host_vars that become a typed `VarsSet`**, a
**validated Jinja2 template rendered control-side**, and a **`lineinfile` on a
protected file that becomes a `files.transform`**.

Phase 0 decisions: target = CentOS Stream 9 only (single-OS role, so no
`include_vars` OS dispatch); default path only; the role publishes nothing, so
its factory returns `None`; real-host runs need approval.

## The role (Phase 1 input)

```
roles/webserver/
├── defaults/main.yml
├── tasks/main.yml
├── handlers/main.yml
└── templates/nginx.conf.j2
```

`defaults/main.yml`:

```yaml
nginx_listen_port: 8080
nginx_server_name: example.com
nginx_worker_connections: 1024
```

`tasks/main.yml`:

```yaml
- name: Install nginx
  ansible.builtin.dnf:
    name: nginx
    state: present
  notify: Restart nginx

- name: Deploy nginx.conf
  ansible.builtin.template:
    src: nginx.conf.j2
    dest: /etc/nginx/nginx.conf
    mode: "0644"
    validate: nginx -t -c %s
  notify: Reload nginx

- name: Hide nginx version
  ansible.builtin.lineinfile:
    path: /etc/nginx/conf.d/tuning.conf
    line: "server_tokens off;"
    create: yes
    mode: "0644"
  notify: Reload nginx

- name: Start and enable nginx
  ansible.builtin.service:
    name: nginx
    state: started
    enabled: yes
```

`handlers/main.yml`:

```yaml
- name: Restart nginx
  ansible.builtin.service: {name: nginx, state: restarted}
- name: Reload nginx
  ansible.builtin.service: {name: nginx, state: reloaded}
```

`templates/nginx.conf.j2` (abridged; the module carries it verbatim):

```nginx
user nginx;
worker_processes auto;
events { worker_connections {{ nginx_worker_connections }}; }
http {
    include /etc/nginx/conf.d/*.conf;
    server {
        listen {{ nginx_listen_port }};
        server_name {{ nginx_server_name }};
        location / { root /usr/share/nginx/html; index index.html; }
    }
}
```

## Phase 1 — role at a glance

- 4 tasks, 2 handlers. Fan-in: Install → **Restart**; Deploy + Hide →
  **Reload**. Handlers fire end-of-play, deduplicated per host.
- Variables: 3 defaults, overridable per host (`host_vars`). The template
  consumes **only static variables** — no registered facts — so the role needs
  **no `fact`/`act` barrier** at all; its only barrier is the handler
  `checkpoint`.
- No loops, no `register`, no OS dispatch, no opt-in branches.
- Shape changes needed: handler → `checkpoint` + `changed_hosts` (recipe 1),
  host_vars → `<Role>Vars` (recipe 2), template → control-side `_render`
  (recipe 4), validate hook → `files.install(validate=…)` (recipe 5),
  lineinfile → `files.transform` (recipe 6).

**The key shape change from the old skill.** This role used to be a standalone
program that called `run()` **three times** — the play body, then a restart
handler, then a reload handler — with two Python-side `changed_hosts` reads
between them. Under the wave model it is **one `run_waves` pass**: the handler
is a `checkpoint` *inside* the per-host generator, and the driver, not the
program, sequences the waves.

## Phase 2 — coverage table

| # | Ansible task | reemote target | Status | Evidence |
|---|---|---|---|---|
| 1 | Install nginx (`dnf present`, notify Restart) | `op(dnf.packages, packages=("nginx",), sudo=True)`, name ∈ NOTIFY_RESTART | recipe | construct-recipes.md §1; docs/modules/dnf.md |
| 2 | Deploy nginx.conf (`template` + `validate`, notify Reload) | render in the body via `_render` + `op(files.install, validate="nginx -t -c {spool}")`, name ∈ NOTIFY_RELOAD | recipe | §4 + §5 |
| 3 | Hide nginx version (`lineinfile create=yes`, notify Reload) | `op(files.transform, transform=set_server_tokens)` + `op(files.file, mode="0644")`, name ∈ NOTIFY_RELOAD | recipe | §6 |
| 4 | Start and enable (`service started/enabled`) | `op(systemd.service, running=True, enabled=True)` — no `notify` | covered | docs/modules/systemd.md |
| H | Restart / Reload nginx (handlers) | `changed_hosts(yield checkpoint("configure done"), NOTIFY_*)` → `service_handler(…, action=…)` | recipe | §1 |
| V | defaults + host_vars | `NginxVars` (frozen pydantic) + `resolve_vars(NginxVars, "nginx_", inventory)` | recipe | §2 |

## Phase 3 — gaps

None. Every task maps onto shipped API. The historically-tracked shape gaps
(this role's old two-deploy split, the `0640` content read-back behind
`files.transform`) are gone: the barrier model collapses the split, and
`FileContents` re-reads elevated when the login user cannot. This phase now
only asks whether a **new** gap blocks *this* migration; here nothing does. For
contrast: had the role also used `synchronize` for static assets, that row would
be a genuine **GAP** (no rsync operation; stopgap: per-file `files.put`). See
[gap-analysis.md](gap-analysis.md) for the proof-and-file protocol.

## Phase 4 — deliverable set and module layout

The role module (`src/reemote/roles/nginx.py`) is laid out in the fixed order
the shipped roles use — see [`repo_epel.py`](../../../src/reemote/roles/repo_epel.py)
for the smallest and [`apache.py`](../../../src/reemote/roles/apache.py) for the
fullest:

```
module docstring   — what it does, target family, the wave stream (0..n),
                     the deliberate deviations (D1..Dn)
constants          — SERVICE, PACKAGES, the managed paths, NOTIFY_* frozensets,
                     the verbatim template text
NginxVars          — frozen pydantic model, unprefixed fields, extra="forbid"
pure helpers       — render_nginx_conf(v), set_server_tokens(current)
sub-deploys        — install(v), configure(v), handler(action, notified)
factory            — nginx(v: VarsSet[NginxVars]) -> Deploy
__all__            — ["NginxVars", "nginx"]
```

The wave stream this role produces:

```
wave 0   install + configure + the service task   (all requests, applied in
                                                   order — no barrier between
                                                   them)  ── closed by ──▶
         checkpoint("configure done")
wave 1   handler: Restart OR Reload nginx (handler), only on a host whose
         notifying request changed
```

Two waves, because install and configure share wave 0 (requests do not close
waves; the driver applies each before pulling the next) and the only barrier is
the `checkpoint`. A host outside the `"RedHat"` family returns before its first
`yield`, so it emits nothing at all and appears in no wave.

## Phase 5 — the five artifacts

### 5.1 The role module — `src/reemote/roles/nginx.py`

```python
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The nginx role (migrated from ``roles/webserver``), CentOS Stream 9 target.

Installs and configures nginx on RHEL-family hosts: the ``nginx`` package, a
control-side-rendered ``/etc/nginx/nginx.conf`` (validated with ``nginx -t``),
a ``server_tokens off;`` line in ``/etc/nginx/conf.d/tuning.conf``, the
service's running/enabled state, and the role's ``Restart``/``Reload nginx``
handlers. :func:`nginx` is the whole task list; :class:`NginxVars` is
``defaults/main.yml``, bound from the inventory's ``nginx_``-prefixed keys by
:func:`~reemote.rolevars.resolve_vars`.

The stream carries two waves (design doc section 5.7):

0. :func:`install` then :func:`configure` then the service task -- all
   requests, applied in order, with **no barrier between them** -- closed by
   ``checkpoint("configure done")``.
1. :func:`handler` -- ``Restart`` or ``Reload nginx (handler)``, only on a host
   whose notifying request changed.

The old standalone program called ``run()`` three times (body, restart handler,
reload handler) with two Python-side ``changed_hosts`` reads between them. Here
the handler is a ``checkpoint`` inside the per-host generator and the driver
sequences the waves, so the whole role is one ``run_waves`` pass.

Deviations from the Ansible role, all deliberate:

* the host-family guard is the body's opening ``if``, not a ``when=`` on every
  request: a host outside the ``"RedHat"`` family returns before it yields
  anything, so it emits no requests and no log entries at all.
* a redundant reload is suppressed when a restart already fires (D2): the
  restart set is subtracted from the reload set, exactly as the old program did,
  because a restart already applies the config.
* ``lineinfile create: yes`` becomes ``files.transform`` whose pure transform
  maps ``None`` (absent file) to the creation content, plus a paired
  ``files.file`` that converges the ``mode: 0644`` the transform does not own.
* the template is rendered **control-side** through :mod:`reemote.roles._render`
  (jinja2), so the role needs the ``reemote[templates]`` extra; the import is
  inside the render function so ``import reemote.roles`` stays clean without it.
* ``validate: nginx -t -c %s`` becomes ``files.install(validate="nginx -t -c
  {spool}")``: the check runs on the spool with the request's elevation and a
  failure raises ``CommandError`` before the dest is touched (atomic parity).
"""

from collections.abc import Callable, Generator
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from ..core import op
from ..handlers import changed_hosts, service_handler
from ..hosts import Host
from ..modules import dnf, files, systemd
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, checkpoint

# --- role constants (defaults/main.yml, single-OS RedHat target) ------------

SERVICE = "nginx"
PACKAGES = ("nginx",)
CONF_PATH = "/etc/nginx/nginx.conf"
TUNING_PATH = "/etc/nginx/conf.d/tuning.conf"

#: ``notify:`` lists -- the names of the notifying requests, frozen. The final
#: service task carries no ``notify`` in the role, so its name is absent.
NOTIFY_RESTART = frozenset({"Install nginx"})
NOTIFY_RELOAD = frozenset({"Deploy nginx.conf", "Hide nginx version"})

#: ``templates/nginx.conf.j2``, verbatim; rendered control-side, never in-deploy.
NGINX_CONF_TEMPLATE = """\
user nginx;
worker_processes auto;
error_log /var/log/nginx/error.log;
pid /run/nginx.pid;

events {
    worker_connections {{ nginx_worker_connections }};
}

http {
    include /etc/nginx/mime.types;
    default_type application/octet-stream;
    sendfile on;
    keepalive_timeout 65;
    include /etc/nginx/conf.d/*.conf;

    server {
        listen {{ nginx_listen_port }};
        server_name {{ nginx_server_name }};
        location / {
            root /usr/share/nginx/html;
            index index.html;
        }
    }
}
"""


# --- variables --------------------------------------------------------------


class NginxVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names carry no ``nginx_`` prefix -- the prefix passed to
    :func:`~reemote.rolevars.resolve_vars` binds ``nginx_listen_port`` in the
    inventory to :attr:`listen_port`, so an inventory written for the role needs
    no change. The model is frozen and ``extra="forbid"``, so it stays hashable
    through the deploy body and a stray key fails at resolve time.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    listen_port: int = 8080
    server_name: str = "example.com"
    worker_connections: int = 1024
    #: ``nginx_state``: what the final service task asks for.
    state: Literal["started", "stopped", "restarted", "reloaded"] = "started"
    enabled: bool = True
    packages_state: Literal["present", "latest", "absent"] = "present"


# --- pure helpers -----------------------------------------------------------


def render_nginx_conf(v: NginxVars) -> str:
    """``templates/nginx.conf.j2``, pre-rendered control-side.

    The jinja2 import is inside this function, via the single template seam, so
    that importing :mod:`reemote.roles` stays clean without the
    ``reemote[templates]`` extra (design doc section 17.4).
    """
    from ._render import jinja2_environment

    template = jinja2_environment().from_string(NGINX_CONF_TEMPLATE)
    return template.render(
        nginx_listen_port=v.listen_port,
        nginx_server_name=v.server_name,
        nginx_worker_connections=v.worker_connections,
    )


def set_server_tokens(current: str | None) -> str:
    """``lineinfile {line: "server_tokens off;", create: yes}`` as a transform.

    ``None`` (absent file) maps to the creation content, so ``create: yes``
    comes free. The result is a fixpoint: ``f(f(x)) == f(x)``.
    """
    lines = (current or "").splitlines()
    if "server_tokens off;" not in lines:
        lines.append("server_tokens off;")
    return "\n".join(lines) + "\n"


# --- helper deploys ---------------------------------------------------------


def install(v: NginxVars) -> Deploy:
    """``dnf: name=nginx state=present`` (the notifying install task)."""

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            dnf.packages,
            name="Install nginx",
            packages=PACKAGES,
            present=v.packages_state != "absent",
            latest=v.packages_state == "latest",
            sudo=True,
        )

    return deploy


def configure(v: NginxVars) -> Deploy:
    """The template, the tuning line and the service task.

    Every value the stage needs is decided before its first request is built --
    the render is a plain ``str`` and the transform is a stable callable -- so
    this deploy is a pure function of the frozen ``v``.
    """
    state = v.state

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.install,
            name="Deploy nginx.conf",
            content=render_nginx_conf(v),
            dest=CONF_PATH,
            mode="0644",
            validate="nginx -t -c {spool}",
            sudo=True,
        )
        # files.transform owns the content edit; the paired files.file converges
        # the mode:0644 the lineinfile task set, because transform idempotence is
        # content-only (a mode-only drift would not re-install).
        yield op(
            files.transform,
            name="Hide nginx version",
            path=TUNING_PATH,
            transform=set_server_tokens,
            mode="0644",
            sudo=True,
        )
        yield op(
            files.file,
            name="Set tuning.conf mode",
            path=TUNING_PATH,
            mode="0644",
            sudo=True,
        )
        # The final service task (no notify). restarted/reloaded are stateless
        # verbs; the default started is fact-gated and converges.
        yield op(
            systemd.service,
            name="Start and enable nginx",
            service=SERVICE,
            running=state != "stopped",
            restarted=state == "restarted",
            reloaded=state == "reloaded",
            enabled=v.enabled,
            sudo=True,
        )

    return deploy


def handler(action: str, notified: frozenset[str]) -> Deploy:
    """``handlers/main.yml``: one ``service_handler`` for this host's verb.

    A per-host body has exactly one verb, so there is no ``by_action`` partition
    and no ``compose`` of several handler deploys (the old program needed both
    because one shared deploy served every host). An empty ``notified`` set
    yields nothing -- the converged no-op Ansible's handler gives for free.
    """
    return service_handler(notified, (SERVICE,), action=action)


# --- the role ---------------------------------------------------------------


def nginx(v: VarsSet[NginxVars]) -> Deploy:
    """Install and configure nginx on RHEL-family hosts, and run its handler.

    Args:
        v: The role's resolved variables, one :class:`NginxVars` per host
            (``resolve_vars(NginxVars, "nginx_", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. Publishes nothing, so the
        generator returns ``None``; a composing role sequences it with
        ``yield from scoped("nginx", nginx(v))(host)``.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family != "RedHat":
            return

        # Wave 0: install, then configure, then the service task. No barrier
        # between them -- the driver applies each request before pulling the
        # next, so nginx is installed before nginx.conf is written.
        yield from install(hv)(host)
        yield from configure(hv)(host)

        # The checkpoint IS the role's notify: it reads the wave it just closed
        # and names the hosts whose notifying requests changed. It must
        # immediately follow configure; placed after the handler wave it would
        # read the handler's entries and notify nobody.
        wave_report = yield checkpoint("configure done")

        restart = changed_hosts(wave_report, NOTIFY_RESTART)
        # A restart already applies the config, so the redundant reload is
        # suppressed (D2) -- the same subtraction the old program did.
        reload = changed_hosts(wave_report, NOTIFY_RELOAD) - restart

        # Wave 1: the handler, one verb per host, only on a host that changed.
        if host.name in restart:
            yield from handler("restarted", restart)(host)
        elif host.name in reload:
            yield from handler("reloaded", reload)(host)

    return deploy


__all__ = [
    "NginxVars",
    "nginx",
]
```

### 5.2 The re-export — `src/reemote/roles/__init__.py`

Add one import block and extend `__all__` to match the module's own `__all__`.
`tests/roles/test_exports.py` asserts the package `__all__` stays in lockstep
with the role modules on disk, and that no role is star-imported into the
top-level `reemote` namespace.

```python
from .apache import ApacheOutputs, ApacheVars, apache
from .nginx import NginxVars, nginx          # <-- added
from .php import PhpOutputs, PhpVars, php
from .repo_epel import EpelVars, repo_epel

__all__: list[str] = [
    "ApacheOutputs",
    "ApacheVars",
    "EpelVars",
    "NginxVars",                              # <-- added
    "PhpOutputs",
    "PhpVars",
    "apache",
    "nginx",                                  # <-- added
    "php",
    "repo_epel",
]
```

### 5.3 The runnable example — `examples/roles/nginx.py`

Modelled on [`examples/roles/apache.py`](../../../examples/roles/apache.py): a
standalone program — a long usage docstring, then an `async def main()` that
loads the inventory, resolves the variables, builds the deploy, runs a `dry=True`
preview and then the real pass, prints the wave tree after each, and maps typed
failures to `ERROR:` + exit 1. There is no shared runner.

```python
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``nginx`` role against an inventory, end to end.

The role lives in the library (:mod:`reemote.roles.nginx`); this is the runnable
artifact -- a plain ``main()`` that loads ``inventory.json``, resolves the
``nginx_``-prefixed variables, builds the deploy and drives it with
``run_waves``, with no shared runner and no framework.

Installing the role needs the template extra, because nginx.conf is rendered
control-side with Jinja2::

    pip install "reemote[templates]"

Run it with::

    uv run python examples/roles/nginx.py

The ``dry=True`` pass is a one-wave preview: it stops at the ``configure done``
checkpoint, so the install and configure requests are planned but nothing is
rendered or applied. A converged rerun is the real preview.
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.roles import NginxVars, nginx


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        vars_set = resolve_vars(NginxVars, "nginx_", inventory)
        deploy = nginx(vars_set)          # a plain sync factory: called, not awaited
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print(report.tree())              # one-wave preview
        report, _hosts = await run_waves(inventory, deploy)
        print(report.tree())              # the real apply
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
```

To also demonstrate the call-site `overrides` channel (as `apache.py` does),
hand `resolve_vars` a mapping keyed by the model's **unprefixed** field names:

```python
NGINX_OVERRIDES = {"listen_port": 8081, "server_name": "www.example.com"}
vars_set = resolve_vars(
    NginxVars, "nginx_", inventory, overrides=NGINX_OVERRIDES
)
```

### 5.4 The docs page — `docs/roles/nginx.md` (+ nav)

Modelled section-for-section on
[`docs/roles/apache.md`](../../../docs/roles/apache.md). The skeleton:

```markdown
# nginx — nginx web-server role

| | |
| --- | --- |
| Role | `roles/webserver` (in-repo Ansible role) |
| Module | [`reemote.roles.nginx`](…/src/reemote/roles/nginx.py) |
| Example | [`examples/roles/nginx.py`](…/examples/roles/nginx.py) |
| Target | **RedHat** — hosts in the `"RedHat"` OS family |
| Variables | `nginx_`-prefixed inventory keys → [`NginxVars`](#3-variables) |
| Waves | 2 (install+configure, then the handler) |
| Outputs | none — the factory returns `None` |
| Extra deps | **`reemote[templates]`** (jinja2 renders `nginx.conf.j2`) |
| Offline test | [`tests/roles/test_nginx.py`](…/tests/roles/test_nginx.py) |

<one-paragraph what-it-does, then the barrier-stream snippet>

## 1. What it is, and where it came from   ← the coverage table (Phase 2)
## 2. Install                              ← pip install "reemote[templates]"
## 3. Variables                            ← the NginxVars field table + precedence
## 4. API                                  ← ::: reemote.roles.nginx (mkdocstrings)
## 5. Run it                               ← the standalone-program snippet + dry-pass note
## 6. What it does                         ← the wave table + ordering rules
## 7. Transcript                           ← report.tree() first pass + converged rerun
## 8. Deliberate deviations from the Ansible role   ← the D1..Dn table
## 9. Scoped out                           ← non-RedHat families, cert provisioning, …
```

Add the nav entry under the matching category in `Roles:` in `zensical.toml`.
The entries are **named** inline tables (`{ "<label>" = "roles/<page>.md" }`),
and the list already holds `repo_epel`, `apache` and `php`:

```toml
      { "Roles" = [
        { "Web Servers" = [
          { "apache" = "roles/apache.md" },
          { "php" = "roles/php.md" },
          { "nginx" = "roles/nginx.md" },      # <-- added
        ] },
        { "Vendor Repositories and Platforms" = [
          { "repo_epel" = "roles/repo_epel.md" },
        ] },
      ] },
```

### 5.5 The offline test — `tests/roles/test_nginx.py`

Modelled on [`tests/roles/test_apache.py`](../../../tests/roles/test_apache.py)
and [`tests/roles/test_repo_epel.py`](../../../tests/roles/test_repo_epel.py):
persistent `SimulatedHost` objects, `run_waves(..., host_factory=factory)`, and
the two claims that carry the migration — **convergence** and **handler
gating**.

```python
from typing import Any

from reemote import run_waves
from reemote.roles import NginxVars, nginx
from reemote.rolevars import resolve_vars
from tests.simulated_host import SimulatedHost

CONF = "/etc/nginx/nginx.conf"
TUNING = "/etc/nginx/conf.d/tuning.conf"
HANDLER_RESTART = "Restart nginx (handler)"
HANDLER_RELOAD = "Reload nginx (handler)"


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """One RedHat target, one Ubuntu host the role must skip."""
    entry: dict[str, Any] = {
        "host": "web1",
        "family": "RedHat",
        "connection": {"address": "192.0.2.10", "username": "deploy"},
        "privilege": {"sudo_user": "root"},
        "nginx_listen_port": 8081,     # host_vars override
    }
    entry.update(overrides)
    return [
        entry,
        {"host": "ubu1", "family": "Ubuntu",
         "connection": {"address": "192.0.2.11", "username": "deploy"}},
    ]


def seed(host: SimulatedHost) -> None:
    """Pre-state: a stock RHEL machine with nginx not yet installed."""
    host.dnf_packages = {}
    host.remote_files = {}
    host.existing_files = set()
    host.services = {}
    host.enabled_services = set()


def make_hosts(inventory: list[dict[str, Any]]) -> dict[str, SimulatedHost]:
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") == "RedHat":
            seed(host)
        hosts[host.name] = host
    return hosts


async def run_role(inventory, hosts, *, dry: bool = False) -> Any:
    """One wave pass against the persistent hosts (state survives a rerun)."""
    v = resolve_vars(NginxVars, "nginx_", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, nginx(v), host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    return [e for e in report.merged().log if e.changed]


async def test_first_pass_installs_configures_and_restarts():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["web1"]

    assert "nginx" in host.dnf_packages
    assert b"listen 8081;" in host.remote_files[CONF]        # host_vars reached it
    assert host.remote_files[TUNING].endswith(b"server_tokens off;\n")
    assert host.services["nginx.service"] == "active"
    # Install changed -> the restart handler fired (not the reload).
    assert [e.name for e in changed_entries(report)][-1] == HANDLER_RESTART


async def test_second_pass_converges_and_handler_disappears():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    second = await run_role(inventory, hosts)     # same persistent hosts

    assert changed_entries(second) == []
    names = [e.name for e in second.merged().log]
    assert HANDLER_RESTART not in names and HANDLER_RELOAD not in names


async def test_family_guard_emits_nothing():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    assert [r for r in report.records if r.host == "ubu1"] == []


async def test_dry_stops_at_the_checkpoint():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)
    hosts_ = hosts["web1"]
    assert hosts_.dnf_packages == {}              # nothing applied
    assert any(r.barrier for r in report.records if r.host == "web1")


def test_transform_is_a_fixpoint():
    from reemote.roles.nginx import set_server_tokens
    for text in (None, "", "server_tokens off;\n", "other;\n"):
        once = set_server_tokens(text)
        assert set_server_tokens(once) == once


def test_render_uses_host_vars():
    from reemote.roles.nginx import NginxVars, render_nginx_conf
    assert "listen 8081;" in render_nginx_conf(NginxVars(listen_port=8081))
```

Note what the harness does **not** do: no import-by-path, no gather→snapshot, no
frozen `plans` dict keyed by host name, no three `run()` calls, no between-pass
bridge. The barriers inside the body are the snapshot points and the driver runs
them; the simulation's own mutators keep every store, which is why the second
pass converges.

## Phase 6 — verification

Offline (no hosts, no approval):

```bash
uv run pytest tests/roles/test_nginx.py tests/roles/test_exports.py -q
uv run ruff check .          # resolve the effective rule set with --show-settings first
uv run python examples/roles/nginx.py         # dry preview parks on the checkpoint, then applies
```

Plus the docs build if the page or nav changed (`.venv/bin/zensical build --strict`).

Real hosts (user approval first): run the example — it prints a `dry=True`
one-wave preview and reads the wave tree, then applies; then **run it again** —
no changes, no handler wave. That rerun is the
migration's idempotence claim, and `test_second_pass_converges…` asserts it
offline.

## Phase 7 — report extract

Deviations from Ansible semantics (all deliberate, all recorded in the module
docstring and the docs page's §8):

| # | Deviation | Why |
|---|---|---|
| D1 | A host outside `"RedHat"` emits **nothing at all** | the family guard is the body's opening `if`, not a `when=` on each request; the old program logged every request as `[skipped: when guard …]` |
| D2 | A redundant reload is suppressed when a restart fires | the restart set is subtracted from the reload set; Ansible would run both handlers |
| D3 | The template is the role's dependency, rendered control-side | `_render.jinja2_environment()` gives Ansible's whitespace defaults + `StrictUndefined`; needs `reemote[templates]` |
| D4 | the `dry=True` pass previews one wave deep | it parks on the `configure done` checkpoint, so handler firing is never predicted — the same honesty Ansible's check mode has |
| D5 | `lineinfile create: yes` → `transform(None)` | the pure transform produces the creation content; the paired `files.file` applies the mode the transform does not own |

## What this example does not exercise

- **`fact` / `act` / `control` barriers.** This role's only barrier is the
  handler `checkpoint`. For a version probe as an `act` barrier and a
  per-item `fact(FileExists)` loop, read
  [`src/reemote/roles/apache.py`](../../../src/reemote/roles/apache.py) with its
  doc [`docs/roles/apache.md`](../../../docs/roles/apache.md). For a
  `fact(LinuxDistribution)` + `control(files.fetch_url)` stream, read
  [`src/reemote/roles/repo_epel.py`](../../../src/reemote/roles/repo_epel.py).
- **Publishing outputs to a composing role.** `nginx` returns `None`; `apache`
  returns `ApacheOutputs` on every path (including the family-guard early
  return) so a caller can `out = yield from scoped("apache", apache(v))(host)`.
- **`include_vars` OS dispatch** (recipe 3), **build-from-source** as an
  `act(Shell)` barrier (recipe 8), **`get_url`** as `files.download_url` /
  `control(files.fetch_url)` (recipe 7), **loops over lists-of-dicts** (flatten
  to tuples). See [construct-recipes.md](construct-recipes.md).
- **F-String templating with no extra.** `php` renders its templates as plain
  f-strings and needs no `reemote[templates]`; read
  [`src/reemote/roles/php.py`](../../../src/reemote/roles/php.py) for that
  variant.
