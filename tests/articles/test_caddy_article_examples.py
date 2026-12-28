# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline checks for every runnable example and configuration block in caddy.md."""

import ast
import importlib
import json
import re
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from reemote import (
    CommandError,
    Host,
    OperationRequest,
    apt,
    caddy,
    run,
    validate_inventory,
)
from reemote.modules.caddy.caddy import _spool_path
from tests.simulated_host import SimulatedHost

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
EXAMPLE_DIR = REPO_ROOT / "examples" / "articles" / "caddy"
ARTICLE = REPO_ROOT / "docs" / "articles" / "caddy.md"
ALPINE_ARTICLE = REPO_ROOT / "docs" / "articles" / "alpine.md"
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
TEXT_FENCE = re.compile(r"```text\n(.*?)\n```", re.DOTALL)
EXAMPLE_NAMES = (
    "caddy_article_common",
    "hello",
    "https_site",
    "inspect_caddy",
    "install",
    "reverse_proxy",
    "static_site",
    "validate",
    "vendor_repo",
)


# A stand-in roster, so the runner mechanics are proved whatever inventory
# the reader happens to have brought.
STAND_IN_INVENTORY = [{"host": "ubuntu", "family": "Ubuntu", "connection": {}}]


def distro(family: str, name: str | None = None) -> dict:
    """A ``LinuxDistribution`` seam dict; caddy.packages dispatches on family."""
    return {
        "name": name or family,
        "family": family,
        "major": "24" if family == "Debian" else "10",
        "minor": "4" if family == "Debian" else "0",
        "release_meta": {},
    }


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
        name="ubuntu",
        family="Ubuntu",
        extra={"site_domain": "www.example.com"},
        # caddy.packages dispatches on the LinuxDistribution fact (a Debian
        # family here selects apt); the inventory ``family`` field alone does
        # not drive that read, so the simulated host must carry a distro.
        linux_distribution=distro("Debian", "Ubuntu"),
    )


@pytest.fixture
def redhat_host() -> SimulatedHost:
    return SimulatedHost(
        name="alma",
        family="RedHat",
        extra={"site_domain": "www.example.com"},
        # The RedHat family routes caddy.packages and the EPEL/Python leads
        # through dnf; presence reads the ``packages`` store, not apt.
        linux_distribution=distro("RedHat", "AlmaLinux"),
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


def applied(report) -> list:
    """The report's executed entries, dropping the when-guard skipped ones.

    Widening the examples to RedHat means each deploy now also yields a dnf
    EPEL lead (and, for the reverse proxy, a dnf Python request) that is skipped
    on an Ubuntu host. Filtering the skips keeps the executed sequence the suite
    indexes into identical to the pre-widening Ubuntu-only order.
    """
    return [entry for entry in report.log if not entry.skipped]


def section(text: str, heading: str) -> str:
    return text.split(heading, 1)[1].split("\n## ", 1)[0]


def load_article_script(source: str, name: str) -> types.ModuleType:
    """Compile a fenced script after removing only its asyncio.run entrypoint."""
    tree = ast.parse(source, filename=f"caddy.md:{name}")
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


async def apply(host: SimulatedHost, deploy):
    inventory = [{"host": host.name, "family": host.family, "connection": {}}]
    _, report, _ = await run(inventory, deploy, host_factory=lambda _entry: host)
    return report


def test_canonical_section_is_copied_verbatim_from_alpine():
    heading = "## Try the canonical example first"
    bridge = (
        "Unlike the throwaway-container quickstart, the Caddy examples below reuse "
        "the same Ubuntu and RedHat hosts, so repeated runs demonstrate convergence "
        "against persistent host state."
    )
    caddy_article = ARTICLE.read_text(encoding="utf-8")
    alpine = ALPINE_ARTICLE.read_text(encoding="utf-8")
    canonical = section(alpine, heading).strip()
    caddy_section = section(caddy_article, heading).strip()

    assert caddy_section.startswith(canonical + "\n\n")
    assert caddy_section == f"{canonical}\n\n{bridge}"
    assert caddy_article.startswith("# Caddy websites with Python\n")
    assert "Caddy is an open-source" in caddy_article.split("## ", 1)[0]
    assert "Reemote is a pure-Python" in caddy_article.split("## ", 1)[0]


async def test_canonical_example_runs_dry_then_apply(monkeypatch, capsys):
    source = PYTHON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))[0]
    module = load_article_script(source, "caddy_canonical_hello")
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
    for host in calls[1][1][2]:
        assert host.remote_files == {
            "/tmp/reemote-hello.txt": b"Hello from reemote!\n",
            "/tmp/reemote-host.txt": f"written on {host.name}\n".encode(),
        }
    assert (
        capsys.readouterr().out.strip()
        == TEXT_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))[0].strip()
    )


def test_all_python_fences_parse_and_every_script_is_indexed():
    text = ARTICLE.read_text(encoding="utf-8")
    blocks = PYTHON_FENCE.findall(text)
    assert len(blocks) == 5
    for index, block in enumerate(blocks):
        ast.parse(block, filename=f"caddy.md:python-{index}")

    for name in EXAMPLE_NAMES:
        if name == "caddy_article_common":
            continue
        assert f"[`{name}.py`]" in text, name
        assert f"examples/articles/caddy/{name}.py" in text, name
        tree = ast.parse((EXAMPLE_DIR / f"{name}.py").read_text(encoding="utf-8"))
        assert any(
            isinstance(node, ast.If)
            and ast.unparse(node.test) == "__name__ == '__main__'"
            for node in tree.body
        ), name


def test_real_host_cli_examples_start_without_shadowing_stdlib():
    for name in EXAMPLE_NAMES:
        if name in {"caddy_article_common", "inspect_caddy"}:
            continue
        completed = subprocess.run(
            [sys.executable, str(EXAMPLE_DIR / f"{name}.py"), "--help"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr
        assert "usage:" in completed.stdout


def test_article_inventory_validates_and_caddyfile_fences_are_present():
    text = ARTICLE.read_text(encoding="utf-8")
    inventory = json.loads(JSON_FENCE.findall(text)[0])
    validate_inventory(inventory)
    host = Host.from_inventory(inventory[0])
    assert host.name == "ubuntu"
    assert host.family == "Ubuntu"

    text_fences = TEXT_FENCE.findall(text)
    assert any(
        'respond "Hello from Caddy and Reemote!"' in block for block in text_fences
    )
    assert any("root * /var/www/reemote-caddy" in block for block in text_fences)
    assert any("reverse_proxy 127.0.0.1:8080" in block for block in text_fences)
    assert any("https://www.example.com:8444 {" in block for block in text_fences)


def test_article_covers_requested_caddy_references():
    text = ARTICLE.read_text(encoding="utf-8")
    for attribution in (
        "philnewm",
        "eirikns",
        "paultibbetts",
        "wittdennis",
    ):
        assert attribution not in text, attribution


def test_article_links_reemote_apis_and_omits_peripheral_caddy_references():
    text = ARTICLE.read_text(encoding="utf-8")
    required = (
        "https://reemote.org/guide/",
        "https://reemote.org/drivers/",
        "https://reemote.org/core/",
        "https://reemote.org/hosts/",
        "https://reemote.org/modules/caddy/",
        "https://reemote.org/modules/files/",
        "https://reemote.org/modules/systemd/",
        "https://reemote.org/modules/apt/",
        "https://reemote.org/connectors/ssh/",
        "https://reemote.org/connectors/docker/",
    )
    for link in required:
        assert link in text, link

    trimmed = (
        "[Caddy quick-starts](https://caddyserver.com/docs/quick-starts)",
        "https://www.supportpro.com/blog/what-is-caddy-web-server-a-complete-beginners-guide/",
        "https://en.wikipedia.org/wiki/Caddy_(web_server)",
    )
    for reference in trimmed:
        assert reference not in text, reference


def test_article_relative_links_resolve_to_existing_docs():
    text = ARTICLE.read_text(encoding="utf-8")
    targets = re.findall(r"\[[^\]]+\]\(([^)]+)\)", text)
    for target in targets:
        if target.startswith(("https://", "http://", "#")):
            continue
        path = target.split("#", 1)[0]
        assert (ARTICLE.parent / path).resolve().is_file(), target


def test_every_script_shares_the_common_supported_inventory_binding(examples):
    common = examples["caddy_article_common"]
    for name, module in examples.items():
        assert module.INVENTORY is common.INVENTORY, name


def test_caddy_loader_keeps_only_supported_families(examples, tmp_path, monkeypatch):
    common = examples["caddy_article_common"]
    path = tmp_path / "inventory.json"
    monkeypatch.setattr(common, "INVENTORY_PATH", path)
    roster = [
        {"host": "u1", "family": "Ubuntu", "connection": {}},
        {"host": "a1", "family": "Alpine", "connection": {}},
        {"host": "r1", "family": "RedHat", "connection": {}},
    ]
    path.write_text(json.dumps(roster), encoding="utf-8")
    # An inventory with no Ubuntu/RedHat host is valid: the examples do nothing.
    assert common._load_supported_inventory() == [roster[0], roster[2]]
    # Alpine is deliberately excluded: caddy.packages raises for that family.
    path.write_text(json.dumps([roster[1]]), encoding="utf-8")
    assert common._load_supported_inventory() == []


@pytest.mark.parametrize(
    ("example_name", "expected"),
    [
        ("install", 2),
        ("hello", 4),
        ("static_site", 5),
        ("reverse_proxy", 9),
        ("https_site", 5),
        ("validate", 1),
        ("vendor_repo", 4),
    ],
)
def test_deploys_build_hashable_elevated_family_guarded_requests(
    examples, host, example_name, expected
):
    requests = drain(examples[example_name].deploy, host)
    assert len(requests) == expected
    assert all(request.sudo.elevates() for request in requests)
    common = examples["caddy_article_common"]
    allowed = {
        (common.is_ubuntu_or_redhat,),
        (common.is_redhat,),
        (common.is_ubuntu,),
    }
    assert all(request.when in allowed for request in requests)


def test_widened_deploys_carry_a_dnf_epel_lead(examples, host):
    """Every caddy-installing example enables EPEL ahead of the package on EL.

    Caddy ships in EPEL, not the base Enterprise Linux repositories, so each
    deploy leads with a dnf ``epel-release`` request guarded to RedHat; apt and
    the family-invariant files/systemd requests run on both families.
    """
    common = examples["caddy_article_common"]
    for name in ("install", "hello", "static_site", "reverse_proxy", "https_site"):
        requests = drain(examples[name].deploy, host)
        assert requests[0].func is not None
        assert requests[0].name == "Install EPEL repository"
        assert requests[0].when == (common.is_redhat,)
        assert requests[1].name == "Install Caddy"
        assert requests[1].when == (common.is_ubuntu_or_redhat,)


async def test_common_execute_previews_before_explicit_apply(examples, monkeypatch):
    common = examples["caddy_article_common"]
    monkeypatch.setattr(common, "INVENTORY", STAND_IN_INVENTORY)
    calls = []
    report = object()

    async def fake_run(inventory, deploy, *, dry=False):
        calls.append((inventory, deploy, dry))
        return ([], None if dry else report, [])

    monkeypatch.setattr(common, "run", fake_run)
    monkeypatch.setattr(common, "format_plan", lambda plans: "plan")
    monkeypatch.setattr(
        common, "format_log", lambda result, **kwargs: "log"
    )

    def empty_deploy(host):
        yield from ()

    assert await common.execute(empty_deploy, apply_changes=False) is None
    assert [call[2] for call in calls] == [True]
    calls.clear()
    assert await common.execute(empty_deploy, apply_changes=True) is report
    assert [call[2] for call in calls] == [True, False]
    assert calls[0][1] is calls[1][1]


async def test_install_converges_except_for_the_stateless_apt_refresh(examples, host):
    deploy = examples["install"].deploy
    first = await apply(host, deploy)
    second = await apply(host, deploy)

    assert applied(first)[0].changed and applied(second)[0].changed
    assert "caddy" in host.apt_packages
    assert host.caddy_version.startswith("v2.")


async def test_hello_site_installs_validated_config_and_converges(examples, host):
    deploy = examples["hello"].deploy
    first = await apply(host, deploy)
    second = await apply(host, deploy)

    assert all(entry.changed for entry in applied(first))
    assert applied(second)[0].changed  # apt update is intentionally stateless
    assert not applied(second)[1].changed
    assert not applied(second)[2].changed
    assert (
        host.remote_files["/etc/caddy/Caddyfile"]
        == examples["hello"].CADDYFILE.encode()
    )
    assert host.file_stats["/etc/caddy/Caddyfile"]["mode"] == 644
    assert host.file_stats["/etc/caddy/Caddyfile"]["group"] == "caddy"
    assert host.services["caddy.service"] == "active"
    assert "caddy.service" in host.enabled_services
    assert not any(path.startswith("/tmp/reemote-caddy-") for path in host.remote_files)


async def test_hello_validation_failure_preserves_live_config_and_service(
    examples, host
):
    caddyfile = "/etc/caddy/Caddyfile"
    previous = b':80 {\n    respond "previous"\n}\n'
    host.remote_files[caddyfile] = previous
    host.file_stats[caddyfile] = {"user": "root", "group": "caddy", "mode": 644}
    host.services["caddy.service"] = "active"
    host.enabled_services.add("caddy.service")
    host.fail_validate.add(_spool_path(caddyfile))

    with pytest.raises(CommandError, match="simulated validation failure"):
        await apply(host, examples["hello"].deploy)

    assert host.remote_files[caddyfile] == previous
    assert host.file_stats[caddyfile] == {
        "user": "root",
        "group": "caddy",
        "mode": 644,
    }
    assert host.services["caddy.service"] == "active"
    assert "caddy.service" in host.enabled_services
    assert not any(path.startswith("/tmp/reemote-caddy-") for path in host.remote_files)
    assert not any(
        "systemctl reload-or-restart caddy.service" in shell
        for shell in host.ran_shells
    )


async def test_static_site_installs_content_and_converges(examples, host):
    deploy = examples["static_site"].deploy
    first = await apply(host, deploy)
    second = await apply(host, deploy)

    assert all(entry.changed for entry in applied(first))
    assert not applied(second)[1].changed
    assert not applied(second)[2].changed
    assert not applied(second)[3].changed
    assert host.remote_files["/var/www/reemote-caddy/index.html"] == (
        examples["static_site"].INDEX_HTML.encode()
    )
    assert host.remote_files["/etc/caddy/Caddyfile"] == (
        examples["static_site"].CADDYFILE.encode()
    )


def test_reverse_proxy_backend_source_and_unit_are_valid(examples):
    module = examples["reverse_proxy"]
    ast.parse(module.APP_SOURCE)
    assert 'HTTPServer(("127.0.0.1", 8080), Handler)' in module.APP_SOURCE
    assert "DynamicUser=yes" in module.BACKEND_UNIT
    assert (
        "ExecStart=/usr/bin/python3 /opt/reemote-caddy-backend/app.py"
        in module.BACKEND_UNIT
    )
    assert "reverse_proxy 127.0.0.1:8080" in module.CADDYFILE


async def test_reverse_proxy_deploy_installs_backend_and_converges(examples, host):
    deploy = examples["reverse_proxy"].deploy
    first = await apply(host, deploy)
    second = await apply(host, deploy)

    assert all(entry.changed for entry in applied(first))
    assert not applied(second)[2].changed
    assert not applied(second)[3].changed
    assert not applied(second)[4].changed
    assert not applied(second)[5].changed
    assert not applied(second)[6].changed
    assert host.remote_files["/opt/reemote-caddy-backend/app.py"] == (
        examples["reverse_proxy"].APP_SOURCE.encode()
    )
    assert host.remote_files["/etc/systemd/system/reemote-caddy-backend.service"] == (
        examples["reverse_proxy"].BACKEND_UNIT.encode()
    )
    assert host.services["reemote-caddy-backend.service"] == "active"
    assert "reemote-caddy-backend.service" in host.enabled_services
    assert host.remote_files["/etc/caddy/Caddyfile"] == (
        examples["reverse_proxy"].CADDYFILE.encode()
    )


def test_https_renderer_rejects_metacharacters_and_uses_inventory_domain(
    examples, host
):
    module = examples["https_site"]
    assert module.render_caddyfile("www.example.com") == (
        "https://www.example.com:8444 {\n"
        "    tls internal\n"
        "    root * /var/www/reemote-caddy\n"
        "    file_server\n"
        "}\n"
    )
    with pytest.raises(ValueError, match="invalid site domain"):
        module.render_caddyfile("example.com {\n    respond bad")
    with pytest.raises(ValueError, match="invalid site domain"):
        module.render_caddyfile("example.com:80")
    # Order: EPEL lead, caddy.packages, files.install, caddy.config, service.
    request = drain(module.deploy, host)[3]
    assert request.kwargs["content"].startswith("https://www.example.com:8444 {")


def test_https_cli_previews_without_domain_but_apply_requires_one(examples):
    parse_args = examples["https_site"].parse_args
    bare = parse_args([])
    assert bare.apply is False and bare.domain is None
    preview = parse_args(["--domain", "www.example.com"])
    assert preview.apply is False
    enabled = parse_args(["--domain", "www.example.com", "--apply"])
    assert enabled.apply is True
    with pytest.raises(SystemExit):
        parse_args(["--apply"])


async def test_https_deploy_installs_named_site_and_converges(examples, host):
    deploy = lambda host: examples["https_site"].deploy(host, "www.example.com")
    first = await apply(host, deploy)
    second = await apply(host, deploy)

    assert all(entry.changed for entry in applied(first))
    assert not applied(second)[1].changed
    assert not applied(second)[2].changed
    assert not applied(second)[3].changed
    assert host.remote_files["/etc/caddy/Caddyfile"] == (
        examples["https_site"].render_caddyfile("www.example.com").encode()
    )


async def test_inspect_gathers_typed_facts_and_closes_hosts(
    examples, monkeypatch, capsys
):
    inspected = SimulatedHost(
        name="ubuntu",
        family="Ubuntu",
        caddy_version="v2.10.2 h1:example",
        services={"caddy.service": "active"},
        enabled_services={"caddy.service"},
    )
    inspected.caddy_config_validations["/etc/caddy/Caddyfile"] = {
        "valid": True,
        "warnings": [],
        "errors": [],
    }
    monkeypatch.setattr(examples["inspect_caddy"], "INVENTORY", STAND_IN_INVENTORY)
    monkeypatch.setattr(
        examples["inspect_caddy"],
        "Host",
        SimpleNamespace(from_inventory=lambda _entry: inspected),
    )
    monkeypatch.setattr(examples["inspect_caddy"], "provision_caddy", AsyncMock())
    aclose = AsyncMock(wraps=inspected.aclose)
    monkeypatch.setattr(inspected, "aclose", aclose)

    await examples["inspect_caddy"].main()

    output = capsys.readouterr().out
    assert '"host": "ubuntu"' in output
    assert '"version": "v2.10.2"' in output
    assert '"valid": true' in output
    assert '"state": "active"' in output
    assert '"enabled": true' in output
    assert aclose.await_count == 1


async def test_inspect_caddy_awaits_the_caddy_provisioner(examples, monkeypatch):
    """The read-only facts script installs Caddy before it gathers.

    Every fact is read over SSH, so on a host with no ``caddy`` the *gather* is
    what fails -- the prerequisite has to be awaited ahead of it, with the
    article's own Ubuntu selection, and it reuses the caddy namespace's helper
    rather than a private copy.
    """
    script = examples["inspect_caddy"]
    inspected = SimulatedHost(
        name="ubuntu",
        family="Ubuntu",
        caddy_version="v2.10.2 h1:example",
        services={"caddy.service": "active"},
        enabled_services={"caddy.service"},
    )
    inspected.caddy_config_validations["/etc/caddy/Caddyfile"] = {
        "valid": True,
        "warnings": [],
        "errors": [],
    }
    provision = AsyncMock()
    assert script.provision_caddy.__module__ == "provision_caddy"
    monkeypatch.setattr(script, "INVENTORY", STAND_IN_INVENTORY)
    monkeypatch.setattr(
        script, "Host", SimpleNamespace(from_inventory=lambda _entry: inspected)
    )
    monkeypatch.setattr(script, "provision_caddy", provision)

    await script.main()

    provision.assert_awaited_once_with(STAND_IN_INVENTORY)


async def test_explicit_validate_is_stateless_and_visible(examples, host):
    deploy = examples["validate"].deploy
    first = await apply(host, deploy)
    second = await apply(host, deploy)

    assert first.log[0].changed
    assert second.log[0].changed
    assert first.log[0].name == "Validate the live Caddyfile"


async def test_explicit_validate_failure_fails_apply_without_changing_config(
    examples, host
):
    caddyfile = "/etc/caddy/Caddyfile"
    invalid = b"invalid {\n"
    host.remote_files[caddyfile] = invalid
    host.fail_validate.add(caddyfile)

    with pytest.raises(CommandError, match="simulated validation failure"):
        await apply(host, examples["validate"].deploy)

    assert host.remote_files[caddyfile] == invalid


def test_vendor_repository_requests_use_the_official_source(examples, host):
    requests = drain(examples["vendor_repo"].deploy, host)
    assert [request.func for request in requests] == [
        apt.packages,
        apt.key,
        apt.repo,
        caddy.packages,
    ]
    assert {"ca-certificates", "gnupg"} <= set(requests[0].kwargs["packages"])
    key_stream = requests[1].kwargs["src"]
    assert key_stream.getvalue().startswith(b"-----BEGIN PGP PUBLIC KEY BLOCK-----\n")
    assert requests[1].kwargs["dest"] == "caddy-stable.gpg"
    assert requests[2].kwargs["src"] == (
        "deb [signed-by=/etc/apt/keyrings/caddy-stable.gpg] "
        "https://dl.cloudsmith.io/public/caddy/stable/deb/debian any-version main"
    )
    assert requests[2].kwargs["filename"] == "caddy-stable"


async def test_vendor_repository_deploy_runs_in_simulation(examples, host):
    report = await apply(host, examples["vendor_repo"].deploy)
    assert all(entry.changed for entry in report.log)
    assert "caddy" in host.apt_packages


def test_family_predicates_widen_to_redhat_and_exclude_alpine(examples):
    common = examples["caddy_article_common"]
    ubuntu = SimulatedHost(name="ubuntu", family="Ubuntu")
    redhat = SimulatedHost(name="alma", family="RedHat")
    alpine = SimulatedHost(name="alpine", family="Alpine")
    assert common.is_ubuntu_or_redhat(ubuntu) and common.is_ubuntu_or_redhat(redhat)
    assert not common.is_ubuntu_or_redhat(alpine)
    assert common.is_ubuntu(ubuntu) and not common.is_ubuntu(redhat)
    assert common.is_redhat(redhat) and not common.is_redhat(ubuntu)


async def test_install_enables_epel_and_installs_caddy_via_dnf_on_redhat(
    examples, redhat_host
):
    deploy = examples["install"].deploy
    first = await apply(redhat_host, deploy)
    assert [entry.name for entry in first.log] == [
        "Install EPEL repository",
        "Install Caddy",
    ]
    assert all(entry.changed for entry in first.log)
    assert "epel-release" in redhat_host.packages
    assert "caddy" in redhat_host.packages
    assert redhat_host.apt_packages == {}  # the dnf path never touches apt state
    second = await apply(redhat_host, deploy)
    assert not second.log[0].changed  # epel-release is now present
    assert second.log[1].changed  # the dnf makecache refresh stays stateless


async def test_reverse_proxy_installs_python_via_dnf_on_redhat(examples, redhat_host):
    report = await apply(redhat_host, examples["reverse_proxy"].deploy)
    # Only the apt Python request is ineligible on a RedHat host; the dnf twin
    # (and the EPEL lead) run, so exactly one same-named slot is skipped.
    assert {entry.name for entry in report.log if entry.skipped} == {
        "Install Python for the demo backend"
    }
    assert "python3" in redhat_host.packages
    assert "python3" not in redhat_host.apt_packages
    assert redhat_host.services["reemote-caddy-backend.service"] == "active"


async def test_vendor_repo_stays_ubuntu_only_on_a_redhat_host(examples, redhat_host):
    report = await apply(redhat_host, examples["vendor_repo"].deploy)
    assert report.log
    assert all(entry.skipped for entry in report.log)
    assert "caddy" not in redhat_host.packages
