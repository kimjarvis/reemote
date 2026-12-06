# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline checks for every runnable example and configuration block in website.md."""

import ast
import importlib.util
import json
import re
import sys
import types
from pathlib import Path

import pytest

from reemote import (
    ApplyReport,
    Host,
    OperationRequest,
    StringCommand,
    apt,
    files,
    pip,
    run,
    systemd,
    validate_inventory,
)
from reemote.core import FactCache, OpContext
from reemote.drivers import LogEntry
from tests.simulated_host import SimulatedHost

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_DIR = REPO_ROOT / "examples" / "articles" / "website"
ARTICLE = REPO_ROOT / "docs" / "articles" / "website.md"
ALPINE_ARTICLE = REPO_ROOT / "docs" / "articles" / "alpine.md"
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
EXAMPLE_NAMES = (
    "hello",
    "operations",
    "nginx",
    "static_site",
    "web_app",
    "https",
    "website",
    "website_article_common",
)


# A stand-in roster, so the runner mechanics are proved whatever inventory
# the reader happens to have brought.
STAND_IN_INVENTORY = [{"host": "ubuntu", "family": "Ubuntu", "connection": {}}]

@pytest.fixture(scope="module")
def examples():
    """Import the real sibling scripts without reusing another article's modules."""
    saved = {name: sys.modules.get(name) for name in EXAMPLE_NAMES}
    for name in EXAMPLE_NAMES:
        sys.modules.pop(name, None)
    sys.path.insert(0, str(EXAMPLE_DIR))
    try:
        return {name: importlib.import_module(name) for name in EXAMPLE_NAMES}
    finally:
        sys.path.remove(str(EXAMPLE_DIR))
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


@pytest.fixture
def host() -> SimulatedHost:
    return SimulatedHost(
        name="web1",
        family="Ubuntu",
        extra={"site_domain": "www.example.com", "certbot_email": "ops@example.com"},
    )


def drain(factory, host: Host, **kwargs) -> list[OperationRequest]:
    requests = list(factory(host, **kwargs))
    assert requests, f"{factory.__name__} built no requests"
    assert all(isinstance(request, OperationRequest) for request in requests)
    for request in requests:
        hash(request)
    return requests


def names(requests: list[OperationRequest]) -> set[str]:
    return {request.name for request in requests}


def section(text: str, heading: str) -> str:
    return text.split(heading, 1)[1].split("\n## ", 1)[0]


def load_article_script(source: str, name: str) -> types.ModuleType:
    """Compile a fenced script after removing only its asyncio.run entrypoint."""
    tree = ast.parse(source, filename=f"website.md:{name}")
    tree.body = [
        node
        for node in tree.body
        if not (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and ast.unparse(node.value.func) == "asyncio.run"
        )
    ]
    ast.fix_missing_locations(tree)
    module = types.ModuleType(name)
    module.__file__ = str(ARTICLE)
    exec(compile(tree, module.__file__, "exec"), module.__dict__)  # noqa: S102
    return module


def test_canonical_section_is_copied_verbatim_from_alpine():
    heading = "## Try the canonical example first"
    website = ARTICLE.read_text(encoding="utf-8")
    alpine = ALPINE_ARTICLE.read_text(encoding="utf-8")
    assert section(website, heading).strip() == section(alpine, heading).strip()
    assert "## What is reemote?" not in website
    assert not (REPO_ROOT / "design" / "articles" / "website.md").exists()
    assert "This article sets up a website" in website.split("## ", 1)[0]
    assert "ordinary Python code" in website.split("## ", 1)[0]


def test_all_python_fences_parse_and_every_script_is_indexed():
    text = ARTICLE.read_text(encoding="utf-8")
    blocks = PYTHON_FENCE.findall(text)
    assert len(blocks) >= 8
    for index, block in enumerate(blocks):
        ast.parse(block, filename=f"website.md:python-{index}")

    for name in EXAMPLE_NAMES:
        if name in {"website", "website_article_common"}:
            continue
        assert f"[`{name}.py`]" in text, name
        assert f"examples/articles/website/{name}.py" in text, name
        tree = ast.parse((EXAMPLE_DIR / f"{name}.py").read_text(encoding="utf-8"))
        assert any(
            isinstance(node, ast.If)
            and ast.unparse(node.test) == "__name__ == '__main__'"
            for node in tree.body
        ), name


def test_article_fragments_match_runnable_source():
    """Keep every non-canonical Python fence semantically tied to real code."""
    source = "\n".join(
        path.read_text(encoding="utf-8") for path in EXAMPLE_DIR.glob("*.py")
    )
    statements = {
        ast.dump(node, include_attributes=False) for node in ast.walk(ast.parse(source))
    }
    for block in PYTHON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))[1:]:
        for node in ast.walk(ast.parse(block)):
            if isinstance(node, ast.stmt):
                assert ast.dump(node, include_attributes=False) in statements, (
                    ast.unparse(node)
                )


def test_article_inventory_validates_and_preserves_website_metadata():
    text = ARTICLE.read_text(encoding="utf-8")
    inventory = json.loads(JSON_FENCE.findall(text)[0])
    validate_inventory(inventory)
    host = Host.from_inventory(inventory[0])
    assert host.name == "web1"
    assert host.family == "Ubuntu"
    assert host.extra["site_domain"] == "www.example.com"
    assert host.extra["certbot_email"] == "ops@example.com"
    assert '"site_kind": "app"' in text
    assert "app_domain" in text


def test_every_script_selects_only_the_repository_ubuntu_hosts(examples):
    inventory = json.loads((REPO_ROOT / "inventory.json").read_text(encoding="utf-8"))
    ubuntu = [entry for entry in inventory if entry["family"] == "Ubuntu"]
    # An inventory with no Ubuntu host is valid: the examples do nothing.
    for name, module in examples.items():
        if name not in {"website", "website_article_common"}:
            assert module.INVENTORY == ubuntu, name
            assert all(
                entry["connection"].get("connector", "ssh") == "ssh"
                for entry in module.INVENTORY
            )


def test_privileged_examples_elevate_every_request(examples, host):
    factories = (
        examples["website"].nginx_base,
        examples["website"].home_deploy,
        examples["website"].app_deploy,
        examples["website"].https_deploy,
    )
    for factory in factories:
        assert all(request.sudo.elevates() for request in drain(factory, host)), (
            factory.__name__
        )

    assert all(
        request.sudo.elevates()
        for request in drain(
            examples["website"].reload_nginx, host, changed=frozenset({host.name})
        )
    )
    assert all(
        request.sudo.elevates()
        for request in drain(
            examples["website"].restart_app, host, changed=frozenset({host.name})
        )
    )


async def test_hello_remains_unprivileged_and_converges(examples):
    module = examples["hello"]
    host = SimulatedHost(name="web1", family="Ubuntu")
    requests = drain(module.deploy, host)
    assert len(requests) == 2
    assert all(not request.sudo.elevates() for request in requests)
    assert all(request.kwargs["dest"].startswith("/tmp/") for request in requests)

    inventory = [{"host": host.name, "family": "Ubuntu", "connection": {}}]
    _, first, _ = await run(inventory, module.deploy, host_factory=lambda _: host)
    assert all(entry.changed for entry in first.log)
    _, second, _ = await run(inventory, module.deploy, host_factory=lambda _: host)
    assert all(not entry.changed for entry in second.log)
    assert host.remote_files["/tmp/reemote-hello.txt"] == b"Hello from reemote!\n"
    assert host.remote_files["/tmp/reemote-host.txt"] == b"written on web1\n"


async def test_canonical_fence_runs_dry_then_apply_with_simulated_hosts(monkeypatch):
    source = PYTHON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))[0]
    module = load_article_script(source, "website_canonical_hello")
    real_run = module.run
    calls = []

    async def simulated_run(inventory, deploy, *, dry=False):
        result = await real_run(
            inventory, deploy, host_factory=SimulatedHost.from_inventory, dry=dry
        )
        calls.append((dry, result))
        return result

    monkeypatch.setattr(module, "run", simulated_run)
    await module.main()
    assert [dry for dry, _result in calls] == [True, False]
    assert all(not host.remote_files for host in calls[0][1][2])
    assert all(
        set(host.remote_files) == {"/tmp/reemote-hello.txt", "/tmp/reemote-host.txt"}
        for host in calls[1][1][2]
    )


async def test_operations_create_and_remove_converge(examples):
    module = examples["operations"]
    host = SimulatedHost(name="web1", family="Ubuntu")
    inventory = [{"host": host.name, "family": "Ubuntu", "connection": {}}]
    _, first, _ = await run(inventory, module.create_file, host_factory=lambda _: host)
    assert first.log[0].changed
    assert "/tmp/reemote-hello.txt" in host.existing_files
    _, second, _ = await run(inventory, module.create_file, host_factory=lambda _: host)
    assert not second.log[0].changed
    _, third, _ = await run(inventory, module.remove_file, host_factory=lambda _: host)
    assert third.log[0].changed
    assert "/tmp/reemote-hello.txt" not in host.existing_files
    _, fourth, _ = await run(inventory, module.remove_file, host_factory=lambda _: host)
    assert not fourth.log[0].changed


async def test_common_execute_previews_before_explicit_apply(examples, monkeypatch):
    common = examples["website_article_common"]
    monkeypatch.setattr(common, "INVENTORY", STAND_IN_INVENTORY)
    calls = []
    report = object()

    async def fake_run(inventory, deploy, dry=False):
        calls.append((inventory, deploy, dry))
        return ([], None if dry else report, [])

    monkeypatch.setattr(common, "run", fake_run)
    monkeypatch.setattr(common, "format_plan", lambda plans: "plan")
    monkeypatch.setattr(common, "format_log", lambda result: "log")

    def empty_deploy(host):
        yield from ()

    assert await common.execute(empty_deploy, apply_changes=False) is None
    assert [call[2] for call in calls] == [True]
    calls.clear()
    assert await common.execute(empty_deploy, apply_changes=True) is report
    assert [call[2] for call in calls] == [True, False]
    assert calls[0][1] is calls[1][1]
    assert common.parse_apply_flag("test", []) is False
    assert common.parse_apply_flag("test", ["--apply"]) is True


@pytest.mark.parametrize("name", ["hello", "nginx", "static_site"])
async def test_stage_mains_preview_by_default(examples, monkeypatch, name):
    module = examples[name]
    calls = []

    async def fake_execute(deploy, *, apply_changes):
        calls.append(apply_changes)

    monkeypatch.setattr(module, "execute", fake_execute)
    monkeypatch.setattr(sys, "argv", [f"{name}.py"])
    await module.main()
    assert calls == [False]


@pytest.mark.parametrize("name", ["nginx", "static_site", "web_app", "https"])
async def test_stage_mains_run_handlers_only_for_changed_hosts(
    examples, monkeypatch, name
):
    module = examples[name]
    report = ApplyReport(
        [
            LogEntry(host="web1", name=item, changed=True, reason="test")
            for item in (
                ("Write nginx site", "Write app source")
                if name == "web_app"
                else ("Write nginx site",)
            )
        ]
    )
    calls = []

    async def fake_execute(deploy, *, apply_changes):
        assert apply_changes is True
        calls.append(
            ("execute", list(deploy(SimulatedHost(name="web1", family="Ubuntu"))))
        )
        return report

    async def fake_run(inventory, deploy):
        calls.append(
            ("handler", list(deploy(SimulatedHost(name="web1", family="Ubuntu"))))
        )
        return ([], report, [])

    monkeypatch.setattr(module, "execute", fake_execute)
    monkeypatch.setattr(module, "run", fake_run)
    monkeypatch.setattr(sys, "argv", [f"{name}.py", "--apply"])
    if name == "web_app":
        monkeypatch.setattr(module, "INVENTORY", [{"site_kind": "app"}])
        monkeypatch.setattr(module, "require_secret", lambda: "test-secret")
    elif name == "https":
        monkeypatch.setattr(
            module, "parse_args", lambda: types.SimpleNamespace(apply=True, domain=None)
        )
    await module.main()
    expected_handlers = (
        ["execute", "handler", "handler"]
        if name == "web_app"
        else ["execute", "handler"]
    )
    assert [kind for kind, _ in calls] == expected_handlers
    assert calls[1][1][0].kwargs.get("reloaded") is True
    if name == "web_app":
        assert calls[2][1][0].kwargs.get("restarted") is True

    calls.clear()
    monkeypatch.setattr(module, "execute", fake_execute)

    async def unchanged_execute(deploy, *, apply_changes):
        return ApplyReport([])

    monkeypatch.setattr(module, "execute", unchanged_execute)
    await module.main()
    assert [kind for kind, _ in calls] == []


@pytest.mark.parametrize("remove", [False, True])
async def test_operations_main_reads_facts_closes_hosts_and_selects_file_action(
    examples, monkeypatch, remove
):
    module = examples["operations"]
    monkeypatch.setattr(module, "INVENTORY", STAND_IN_INVENTORY)
    fake_host = types.SimpleNamespace()
    calls = []

    async def fake_close():
        calls.append("closed")

    fake_host.aclose = fake_close
    monkeypatch.setattr(module.Host, "from_inventory", lambda entry: fake_host)

    async def fake_fact(hosts, fact):
        assert hosts == [fake_host]
        assert fact is module.server.LinuxName
        calls.append("fact")
        return {"web1": "Ubuntu"}

    async def fake_execute(deploy, *, apply_changes):
        assert apply_changes is True
        calls.append(next(iter(deploy(fake_host))).name)

    monkeypatch.setattr(module, "gather_fact", fake_fact)
    monkeypatch.setattr(module, "execute", fake_execute)
    monkeypatch.setattr(
        sys, "argv", ["operations.py", "--apply"] + (["--remove"] if remove else [])
    )
    await module.main()
    assert calls == [
        "fact",
        "closed",
        "Remove hello file" if remove else "Create hello file",
    ]


@pytest.mark.parametrize("name", ["web_app", "https"])
@pytest.mark.parametrize("apply", [False, True])
async def test_web_app_and_https_mains_forward_secret_and_optional_domain(
    examples, monkeypatch, name, apply
):
    module = examples[name]
    calls = []
    secret_calls = []

    def require_secret():
        secret_calls.append(True)
        return "test-secret"

    async def fake_execute(deploy, *, apply_changes):
        assert apply_changes is apply
        requests = list(
            deploy(
                SimulatedHost(
                    name="web1",
                    family="Ubuntu",
                    extra={"site_kind": "app", "certbot_email": "ops@example.com"},
                )
            )
        )
        config = next(
            request for request in requests if request.name == "Write app config"
        )
        assert "test-secret" in config.kwargs["content"]
        calls.append(requests)

    monkeypatch.setattr(module, "require_secret", require_secret)
    monkeypatch.setattr(module, "execute", fake_execute)
    if name == "web_app":
        monkeypatch.setattr(module, "INVENTORY", [{"site_kind": "app"}])
        monkeypatch.setattr(module, "parse_apply_flag", lambda doc: apply)
    else:
        monkeypatch.setattr(module, "INVENTORY", [{"site_kind": "app"}])
        monkeypatch.setattr(
            module,
            "parse_args",
            lambda: types.SimpleNamespace(apply=apply, domain="app.example.com"),
        )
    await module.main()
    assert secret_calls == [True]
    assert len(calls) == 1


def test_nginx_base_orders_install_before_default_site_removal(examples, host):
    requests = drain(examples["website"].nginx_base, host)
    assert [request.func for request in requests] == [
        apt.update,
        apt.packages,
        files.link,
        systemd.service,
    ]
    assert requests[1].kwargs["packages"] == ("nginx",)
    assert requests[2].kwargs["path"] == "/etc/nginx/sites-enabled/default"
    assert requests[2].kwargs["present"] is False
    assert requests[3].kwargs["service"] == "nginx"
    assert requests[3].kwargs["running"] is True
    assert requests[3].kwargs["enabled"] is True


async def test_complete_static_and_app_deploys_converge(examples):
    module = examples["website"]
    host = SimulatedHost(
        name="web1",
        family="Ubuntu",
        extra={"site_domain": "www.example.com", "certbot_email": "ops@example.com"},
        python_versions={"python3": {"major": 3, "minor": 12, "micro": 1}},
    )
    inventory = [{"host": host.name, "family": "Ubuntu", "connection": {}}]
    for deploy in (
        module.home_deploy,
        lambda host: module.app_deploy(host, secret="test-secret"),
    ):
        await run(inventory, deploy, host_factory=lambda _: host)
        _, second, _ = await run(inventory, deploy, host_factory=lambda _: host)
        changed = [entry.name for entry in second.log if entry.changed]
        assert changed == ["Refresh apt indexes"]
        assert host.services["nginx.service"] == "active"
        assert "nginx.service" in host.enabled_services
    assert (
        host.remote_files["/var/www/www.example.com/index.html"]
        == module.INDEX_HTML.encode()
    )
    assert (
        "proxy_pass http://unix:/run/reemote-app/app.sock;"
        in host.remote_files["/etc/nginx/sites-available/www.example.com"].decode()
    )
    assert host.services["reemote-app.service"] == "active"


async def test_complete_deploy_recovers_stopped_nginx(examples):
    module = examples["website"]
    host = SimulatedHost(
        name="web1",
        family="Ubuntu",
        extra={"site_domain": "www.example.com"},
        services={"nginx.service": "inactive"},
    )
    inventory = [{"host": host.name, "family": "Ubuntu", "connection": {}}]
    _, first, _ = await run(inventory, module.home_deploy, host_factory=lambda _: host)
    run_nginx = next(entry for entry in first.log if entry.name == "Run nginx")
    assert run_nginx.changed
    assert host.services["nginx.service"] == "active"
    assert "nginx.service" in host.enabled_services


def test_static_site_renders_content_and_nginx_configuration(examples, host):
    module = examples["website"]
    requests = drain(module.home_deploy, host)
    by_name = {request.name: request for request in requests}
    site = by_name["Write nginx site"].kwargs
    assert site["dest"] == "/etc/nginx/sites-available/www.example.com"
    assert "server_name www.example.com;" in site["content"]
    assert "listen 80;" in site["content"]
    assert "try_files $uri $uri/ =404;" in site["content"]
    page = by_name["Install landing page"].kwargs
    assert page["dest"] == "/var/www/www.example.com/index.html"
    assert page["content"] == module.INDEX_HTML
    assert page["mode"] == "0644"


@pytest.mark.parametrize("domain", ["", "bad/domain", "-bad.example", "bad domain"])
def test_site_domain_rejects_invalid_values(examples, host, domain):
    with pytest.raises(ValueError, match="invalid site domain"):
        examples["website"].site_domain(host, domain or None) if domain else examples[
            "website"
        ].site_domain(types.SimpleNamespace(name="", extra={}))


def test_app_stage_uses_builtin_pip_and_protects_the_secret(
    examples, host, monkeypatch
):
    module = examples["website"]
    monkeypatch.setenv("REEMOTE_APP_SECRET", "private-test-key")
    requests = drain(module.app_deploy, host)
    by_name = {request.name: request for request in requests}
    assert by_name["Create app virtualenv"].func is pip.venv
    assert by_name["Create app virtualenv"].kwargs["python"] == "python3"
    assert by_name["Install app dependencies"].func is pip.packages
    assert by_name["Install app dependencies"].kwargs["packages"] == (
        "flask",
        "gunicorn",
    )
    assert (
        by_name["Install app dependencies"].kwargs["pip"]
        == "/opt/reemote-app/venv/bin/pip"
    )
    config = by_name["Write app config"].kwargs
    assert config["content"] == "SECRET_KEY='private-test-key'\n"
    assert config["mode"] == "0640"
    assert config["user"] == config["group"] == "reemote-app"
    assert (
        "SECRET_KEY" not in config["content"] or "private-test-key" in config["content"]
    )
    assert (
        "EnvironmentFile=/etc/opt/reemote-app/config.py"
        in by_name["Write app unit"].kwargs["content"]
    )
    assert by_name["Run app"].func is systemd.service
    assert by_name["Run app"].kwargs["daemon_reload"] is True
    socket_group = by_name["Allow nginx through socket group"]
    assert socket_group.kwargs["groups"] == ("reemote-socket",)
    assert socket_group.kwargs["append"] is True


def test_require_secret_refuses_an_unset_environment(examples, monkeypatch):
    monkeypatch.delenv("REEMOTE_APP_SECRET", raising=False)
    with pytest.raises(SystemExit, match="REEMOTE_APP_SECRET"):
        examples["website"].require_secret()
    monkeypatch.setenv("REEMOTE_APP_SECRET", "explicit-secret")
    assert examples["website"].require_secret() == "explicit-secret"


def test_reload_and_restart_target_only_frozen_changed_hosts(examples, host):
    module = examples["website"]
    other = SimulatedHost(name="web2", family="Ubuntu")
    changed = frozenset({host.name})
    assert (
        drain(module.reload_nginx, host, changed=changed)[0].kwargs["reloaded"] is True
    )
    assert list(module.reload_nginx(other, changed=changed)) == []
    assert (
        drain(module.restart_app, host, changed=changed)[0].kwargs["restarted"] is True
    )
    assert list(module.restart_app(other, changed=changed)) == []


def test_change_helpers_ignore_unrelated_and_unchanged_entries(examples):
    module = examples["website"]
    report = ApplyReport(
        [
            LogEntry(host="web1", name="Write nginx site", changed=True, reason="test"),
            LogEntry(
                host="web2", name="Write nginx site", changed=False, reason="test"
            ),
            LogEntry(
                host="web3", name="Install landing page", changed=True, reason="test"
            ),
            LogEntry(host="web4", name="Write app source", changed=True, reason="test"),
            LogEntry(host="web5", name="Write app config", changed=True, reason="test"),
            LogEntry(host="web6", name="Write app unit", changed=True, reason="test"),
        ]
    )
    assert module.nginx_changed(report) == frozenset({"web1"})
    assert module.app_changed(report) == frozenset({"web4", "web5", "web6"})


def test_https_stage_activates_challenge_before_certbot(examples, host):
    module = examples["website"]
    requests = drain(module.https_deploy, host, domain="www.example.com")
    request_names = [request.name for request in requests]
    assert request_names.index("Install Certbot") < request_names.index(
        "Create challenge webroot"
    )
    assert request_names.index("Create challenge webroot") < request_names.index(
        "Write ACME challenge site"
    )
    assert request_names.index("Write ACME challenge site") < request_names.index(
        "Activate ACME challenge"
    )
    assert request_names.index("Activate ACME challenge") < request_names.index(
        "Request certificate"
    )
    assert request_names.index("Request certificate") < request_names.index(
        "Write nginx site"
    )
    challenge = next(
        request for request in requests if request.name == "Write ACME challenge site"
    )
    assert challenge.kwargs["dest"] == "/etc/nginx/sites-available/www.example.com-acme"
    assert "listen 80;" in challenge.kwargs["content"]
    assert "location /.well-known/acme-challenge/" in challenge.kwargs["content"]
    site = next(request for request in requests if request.name == "Write nginx site")
    assert "listen 443 ssl;" in site.kwargs["content"]
    assert site.kwargs["dest"] == "/etc/nginx/sites-available/www.example.com"
    assert (
        "/etc/letsencrypt/live/www.example.com/fullchain.pem" in site.kwargs["content"]
    )
    cert = next(
        request for request in requests if request.name == "Request certificate"
    )
    assert cert.kwargs["domain"] == "www.example.com"
    assert cert.kwargs["email"] == "ops@example.com"
    hook = next(
        request
        for request in requests
        if request.name == "Install certificate renewal hook"
    )
    assert (
        hook.kwargs["dest"] == "/etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh"
    )
    assert hook.kwargs["mode"] == "0755"
    assert "systemctl reload nginx" in hook.kwargs["content"]


@pytest.mark.parametrize(
    ("contents_match", "link_state", "should_reload"),
    [
        pytest.param(True, "correct", False, id="correct-file-and-link"),
        pytest.param(True, None, True, id="missing-enabled-link"),
        pytest.param(True, "broken", True, id="broken-enabled-link"),
        pytest.param(True, "incorrect", True, id="incorrect-enabled-link"),
        pytest.param(False, "correct", True, id="missing-or-changed-file"),
    ],
)
async def test_challenge_reload_checks_configuration_and_enabled_link(
    examples, contents_match, link_state, should_reload
):
    module = examples["website"]
    domain = "www.example.com"
    available, enabled = module.acme_paths(domain)
    expected = module.render_site(module.ACME_TEMPLATE, domain)
    host = SimulatedHost(
        name="web1",
        family="Ubuntu",
        remote_files={available: expected.encode()} if contents_match else {},
    )
    if link_state == "broken":
        host.make_link(enabled, f"/etc/nginx/sites-available/{domain}-missing")
    elif link_state == "incorrect":
        host.make_link(enabled, f"/etc/nginx/sites-available/{domain}-old")
    elif link_state == "correct":
        host.make_link(enabled, available)

    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [command async for command in module.reload_challenge(ctx, domain)]
    assert ctx.changed is should_reload
    if should_reload:
        assert commands[-1].shell() == "systemctl reload nginx"
    else:
        assert commands == []
    if link_state in {None, "broken", "incorrect"}:
        assert any(command.shell().startswith("ln -s ") for command in commands)


@pytest.mark.parametrize("link_state", ["missing", "broken", "incorrect"])
async def test_complete_https_deploy_repairs_challenge_link_and_reloads(
    examples, link_state
):
    module = examples["website"]
    domain = "www.example.com"
    available, enabled = module.acme_paths(domain)
    cert = f"/etc/letsencrypt/live/{domain}/fullchain.pem"
    host = SimulatedHost(
        name="web1",
        family="Ubuntu",
        extra={
            "site_domain": domain,
            "certbot_email": "ops@example.com",
            "https": True,
        },
        existing_files={cert},
        remote_files={
            available: module.render_site(module.ACME_TEMPLATE, domain).encode()
        },
    )
    if link_state == "broken":
        host.make_link(enabled, f"/etc/nginx/sites-available/{domain}-missing")
    elif link_state == "incorrect":
        host.make_link(enabled, f"/etc/nginx/sites-available/{domain}-old")

    inventory = [{"host": host.name, "family": "Ubuntu", "connection": {}}]
    _, first, _ = await run(inventory, module.https_deploy, host_factory=lambda _: host)
    assert next(
        entry for entry in first.log if entry.name == "Activate ACME challenge"
    ).changed
    assert any(
        command.shell() == "systemctl reload nginx"
        for entry in first.log
        if entry.name == "Activate ACME challenge"
        for command in entry.commands
    )
    assert host.links[enabled] == available

    _, second, _ = await run(
        inventory, module.https_deploy, host_factory=lambda _: host
    )
    assert not next(
        entry for entry in second.log if entry.name == "Activate ACME challenge"
    ).changed
    assert [entry.name for entry in second.log if entry.changed] == [
        "Refresh apt indexes"
    ]


async def test_complete_https_deploy_converges_with_existing_certificate(examples):
    module = examples["website"]
    domain = "www.example.com"
    cert = f"/etc/letsencrypt/live/{domain}/fullchain.pem"
    host = SimulatedHost(
        name="web1",
        family="Ubuntu",
        extra={
            "site_domain": domain,
            "certbot_email": "ops@example.com",
            "https": True,
        },
        existing_files={cert},
    )
    inventory = [{"host": host.name, "family": "Ubuntu", "connection": {}}]
    _, first, _ = await run(inventory, module.https_deploy, host_factory=lambda _: host)
    _, second, _ = await run(
        inventory, module.https_deploy, host_factory=lambda _: host
    )
    assert not next(
        entry for entry in first.log if entry.name == "Request certificate"
    ).changed
    assert [entry.name for entry in second.log if entry.changed] == [
        "Refresh apt indexes"
    ]
    assert (
        host.remote_files["/etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh"]
        == module.RENEWAL_HOOK.encode()
    )


async def test_complete_https_deploy_requests_missing_certificate_once(
    examples, monkeypatch
):
    module = examples["website"]
    domain = "www.example.com"
    cert = f"/etc/letsencrypt/live/{domain}/fullchain.pem"
    host = SimulatedHost(
        name="web1",
        family="Ubuntu",
        extra={
            "site_domain": domain,
            "certbot_email": "ops@example.com",
            "https": True,
        },
    )

    async def simulated_certificate(ctx, domain, email):
        if await ctx.facts.get(module.FileExists, cert):
            ctx.reason = "certificate already present"
            return
        ctx.changed = True
        ctx.reason = "certificate requested"
        yield StringCommand("certbot certonly --webroot")

    monkeypatch.setattr(module, "certificate", simulated_certificate)
    inventory = [{"host": host.name, "family": "Ubuntu", "connection": {}}]
    _, first, _ = await run(inventory, module.https_deploy, host_factory=lambda _: host)
    assert next(
        entry for entry in first.log if entry.name == "Request certificate"
    ).changed
    # Certbot's real command creates the certificate; the simulator has no ACME client.
    host.existing_files.add(cert)
    _, second, _ = await run(
        inventory, module.https_deploy, host_factory=lambda _: host
    )
    assert not next(
        entry for entry in second.log if entry.name == "Request certificate"
    ).changed
    assert [entry.name for entry in second.log if entry.changed] == [
        "Refresh apt indexes"
    ]
    assert (
        "listen 443 ssl;"
        in host.remote_files[f"/etc/nginx/sites-available/{domain}"].decode()
    )


def test_https_without_a_real_domain_keeps_http(examples, host):
    host.extra = {}
    requests = drain(examples["website"].https_deploy, host)
    assert "Install Certbot" not in names(requests)
    assert "Request certificate" not in names(requests)
    site = next(request for request in requests if request.name == "Write nginx site")
    assert "listen 80;" in site.kwargs["content"]


def test_https_requires_a_certbot_email(examples, host):
    host.extra = {"site_domain": "www.example.com", "https": True}
    with pytest.raises(ValueError, match="certbot_email"):
        drain(examples["website"].https_deploy, host)


async def test_certificate_operation_requests_only_a_missing_certificate(examples):
    module = examples["website"]
    calls = []

    class Facts:
        def __init__(self, exists):
            self.exists = exists

        async def get(self, fact, path):
            calls.append((fact, path))
            return self.exists

    existing = types.SimpleNamespace(facts=Facts(True), changed=False, reason="")
    assert [
        command
        async for command in module.certificate(
            existing, "www.example.com", "ops@example.com"
        )
    ] == []
    assert not existing.changed
    assert "already present" in existing.reason

    missing = types.SimpleNamespace(facts=Facts(False), changed=False, reason="")
    commands = [
        command
        async for command in module.certificate(
            missing, "www.example.com", "ops@example.com"
        )
    ]
    assert missing.changed
    assert len(commands) == 1
    assert isinstance(commands[0], StringCommand)
    assert "certbot certonly --webroot" in commands[0].shell()
    assert "-d www.example.com" in commands[0].shell()
    assert "--email ops@example.com" in commands[0].shell()
    assert calls == [
        (files.FileExists, "/etc/letsencrypt/live/www.example.com/fullchain.pem"),
        (files.FileExists, "/etc/letsencrypt/live/www.example.com/fullchain.pem"),
    ]


def test_https_selects_the_app_from_static_inventory(examples, host):
    host.extra = {"site_kind": "app", "site_domain": "app.example.com"}
    requests = drain(examples["website"].https_deploy, host, secret="test-secret")
    assert "Write app source" in names(requests)
    assert "Install landing page" not in names(requests)
    site = next(request for request in requests if request.name == "Write nginx site")
    assert "proxy_pass http://unix:/run/reemote-app/app.sock;" in site.kwargs["content"]


def test_https_cli_keeps_apply_opt_in(examples):
    parse_args = examples["https"].parse_args
    defaults = parse_args([])
    assert defaults.apply is False
    assert defaults.domain is None
    enabled = parse_args(["--apply", "--domain", "www.example.com"])
    assert enabled.apply is True
    assert enabled.domain == "www.example.com"


def test_article_index_follows_inventory_and_nav_links_website():
    text = ARTICLE.read_text(encoding="utf-8")
    assert text.index("## Inventory for real Ubuntu hosts") < text.index(
        "## Runnable examples for the inventory Ubuntu host"
    )
    index = section(text, "## Runnable examples for the inventory Ubuntu host")
    assert "git clone https://github.com/kimjarvis/reemote.git" in index
    assert "--apply" in index
    assert "tests/test_website_article_examples.py" in text
    nav = (REPO_ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    assert re.search(r"^\s+- Configuration Management 2: articles/website\.md$", nav, re.MULTILINE)


def test_retired_tutorial_examples_are_gone():
    assert not list((REPO_ROOT / "examples" / "tutorials" / "website").glob("*.py"))
    text = ARTICLE.read_text(encoding="utf-8")
    assert "examples/tutorials/website" not in text
    assert "website_0.py" not in text
