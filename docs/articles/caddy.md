# Caddy websites with Python

Caddy is an open-source, Go-based web server built around a small, self-contained binary, a readable configuration format, and automatic HTTPS. It can serve static files, reverse-proxy applications, obtain and renew certificates, and reload configuration without dropping requests. Reemote is a pure-Python configuration-management library: your [inventory and deployment logic](https://reemote.org/guide/) are ordinary Python, while Reemote gathers facts, [previews changes, and applies idempotent operations](https://reemote.org/drivers/) over SSH or a container connector.

This article builds a Caddy website from the smallest useful deployment to a static site, a reverse proxy, and a local HTTPS endpoint. It uses Reemote's `caddy` module for the package, Caddyfile, validation, and service work, and ordinary `files` and `systemd` operations for the surrounding application pieces.

## Try the canonical example first

Install Python 3.13 or newer and Docker or Podman. The connector requires you to name the CLI explicitly; there is no default.

```bash
uv venv .venv
source .venv/bin/activate
uv pip install reemote
```

Save this as `hello.py`. It is the canonical example configured for Podman. The offline pytest suite simulates the connector, and the example was also verified live with Podman. Change both `docker_cmd` values to `"docker"` if that is your local CLI.

```python
# hello.py
import asyncio

from reemote import files, format_log, format_plan, op, run

INVENTORY = [
    {
        "host": "demo0",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "alpine:3.20",
            "docker_cmd": "podman",
        },
    },
    {
        "host": "demo1",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "alpine:3.20",
            "docker_cmd": "podman",
        },
    },
]


def deploy(host):
    yield op(
        files.install,
        name="Write a greeting",
        content="Hello from reemote!\n",
        dest="/tmp/reemote-hello.txt",
        mode="0644",
    )
    yield op(
        files.install,
        name="Record the host name",
        content=f"written on {host.name}\n",
        dest="/tmp/reemote-host.txt",
        mode="0644",
    )


async def main():
    plans, report, _ = await run(INVENTORY, deploy, dry=True)
    print("== Dry run ==")
    print(format_plan(plans))
    assert report is None

    _, report, _ = await run(INVENTORY, deploy)
    print("\n== Applied ==")
    assert report is not None
    print(format_log(report, show_commands=True))


asyncio.run(main())
```

Run it with `python hello.py`. The dry run connects to both containers and reads real state, but sends no mutating deploy commands inside them. The connector may still create, commit, and remove its temporary containers. The apply then advances through the two operations in lockstep: both hosts finish writing the greeting before either starts recording its name.

Verified output from Podman is shown below. The dry-run plan is host-major, while the apply log is step-major: both `Write a greeting` entries appear before either `Record the host name` entry.

```text
== Dry run ==
demo0: Write a greeting         [changed: content /tmp/reemote-hello.txt is absent, will install]
demo0: Record the host name     [changed: content /tmp/reemote-host.txt is absent, will install]
demo1: Write a greeting         [changed: content /tmp/reemote-hello.txt is absent, will install]
demo1: Record the host name     [changed: content /tmp/reemote-host.txt is absent, will install]

== Applied ==
demo0: Write a greeting         [changed: content /tmp/reemote-hello.txt is absent, will install]
    $ scp <files install> -> /tmp/reemote-install-2e52d4f8373a608a/content
    $ sh -c 'mkdir -p /tmp && cp /tmp/reemote-install-2e52d4f8373a608a/content /tmp/reemote-hello.txt && chmod 644 /tmp/reemote-hello.txt && rm -rf /tmp/reemote-install-2e52d4f8373a608a'
demo1: Write a greeting         [changed: content /tmp/reemote-hello.txt is absent, will install]
    $ scp <files install> -> /tmp/reemote-install-2e52d4f8373a608a/content
    $ sh -c 'mkdir -p /tmp && cp /tmp/reemote-install-2e52d4f8373a608a/content /tmp/reemote-hello.txt && chmod 644 /tmp/reemote-hello.txt && rm -rf /tmp/reemote-install-2e52d4f8373a608a'
demo0: Record the host name     [changed: content /tmp/reemote-host.txt is absent, will install]
    $ scp <files install> -> /tmp/reemote-install-8c7265455d37e471/content
    $ sh -c 'mkdir -p /tmp && cp /tmp/reemote-install-8c7265455d37e471/content /tmp/reemote-host.txt && chmod 644 /tmp/reemote-host.txt && rm -rf /tmp/reemote-install-8c7265455d37e471'
demo1: Record the host name     [changed: content /tmp/reemote-host.txt is absent, will install]
    $ scp <files install> -> /tmp/reemote-install-8c7265455d37e471/content
    $ sh -c 'mkdir -p /tmp && cp /tmp/reemote-install-8c7265455d37e471/content /tmp/reemote-host.txt && chmod 644 /tmp/reemote-host.txt && rm -rf /tmp/reemote-install-8c7265455d37e471'
```

An image identifier creates a throwaway container for each host. On close, Reemote commits it to a new image and removes the container. That makes every run start fresh; idempotence is demonstrated later against an **existing** container instead.

Unlike the throwaway-container quickstart, the Caddy examples below reuse the same Ubuntu and RedHat hosts, so repeated runs demonstrate convergence against persistent host state.

## Caddy in brief

Caddy's native configuration is JSON, but most people write a **Caddyfile**. The Caddyfile is an input format for a configuration adapter: Caddy adapts it to the same JSON structure that its core loads. That gives a short syntax for common websites without giving up the underlying JSON model.

A Caddyfile starts with a site address and contains directives below it:

```text
:80 {
    respond "Hello from Caddy!"
}
```

The `:80` address listens on plaintext HTTP without matching a particular hostname. `respond` returns a fixed response. Replacing that directive with `root * /var/www/site` and `file_server` serves files; replacing it with `reverse_proxy 127.0.0.1:8080` forwards requests to an application.

Caddy's architecture explains why those changes stay small. A single command bootstraps a core that manages configuration, while modules do the specialized work. The standard HTTP and TLS apps provide the web server, handlers, proxies, and certificate automation. Configuration reloads provision the new module graph before cleaning up the old one, so a successful reload is graceful and a failed reload leaves the previous configuration running.

For a public name such as `www.example.com`, Caddy attempts automatic HTTPS by default. That requires correct public DNS records and reachable ports 80 and 443; UDP 443 is used for HTTP/3. A bare IP address, an unreachable name, or a platform that already terminates TLS changes the certificate story. The examples here therefore begin with HTTP on `:8084` and add HTTPS with `tls internal` on `:8444` at the end, leaving `:80` and `:443` to the provisioned web server and avoiding public certificate requests.

## Inventory for the Caddy hosts

The [Caddy module](https://reemote.org/modules/caddy/) manages Debian/Ubuntu (apt) and RedHat (dnf) packages and systemd services. Save an SSH inventory for an Ubuntu or RedHat host as `inventory.json`:

```json
[
  {
    "host": "ubuntu",
    "family": "Ubuntu",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.251",
      "port": 22,
      "username": "supervisor",
      "key_path": "~/.ssh/id_ed25519"
    },
    "tags": ["caddy"]
  }
]
```

Replace the address, user, and key path with your own. The login user needs passwordless sudo for the elevated operations, or sudo credentials supplied through the [inventory's `privilege` mapping](https://reemote.org/hosts/). Verify the SSH host key and populate `~/.ssh/known_hosts` rather than disabling host-key checking. See the [SSH connector reference](https://reemote.org/connectors/ssh/) for connection options; the canonical example above uses the [Docker connector](https://reemote.org/connectors/docker/).

[`family` is required](https://reemote.org/hosts/). It is also the right eligibility test when a deploy is reused across a mixed inventory: the runnable examples select Ubuntu and RedHat entries from the repository inventory and attach `when=is_ubuntu_or_redhat` as an [eligibility guard](https://reemote.org/core/) to their family-neutral requests, with the apt-only and dnf-only steps guarded by `when=is_ubuntu` and `when=is_redhat` respectively. Alpine is left out entirely: upstream ships no Alpine Caddy package, so `caddy.packages` raises for that family.

## Runnable examples for the inventory Ubuntu and RedHat hosts

The examples live in the Reemote Git repository: <https://github.com/kimjarvis/reemote/tree/main>. Clone it after configuring your SSH inventory:

```bash
git clone https://github.com/kimjarvis/reemote.git
cd reemote
```

Replace the cloned repository's `inventory.json` with the inventory above, or edit its Ubuntu and RedHat entries. The scripts under [`examples/articles/caddy/`](https://github.com/kimjarvis/reemote/tree/main/examples/articles/caddy/) load that file, select only Ubuntu and RedHat hosts, and use `sudo` for root-owned state. Mutating scripts preview by default; add `--apply` only after reviewing the plan.

| Example | Article concept |
| --- | --- |
| [`install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/install.py) | Install the Caddy package |
| [`hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/hello.py) | Publish a minimal HTTP response |
| [`static_site.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/static_site.py) | Serve a document root |
| [`reverse_proxy.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/reverse_proxy.py) | Run a backend and proxy to it |
| [`https_site.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/https_site.py) | Add a real domain and automatic HTTPS |
| [`inspect_caddy.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/inspect_caddy.py) | Gather version, validation, and service facts |
| [`validate.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/validate.py) | Run the explicit Caddyfile validator |
| [`vendor_repo.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/vendor_repo.py) | Use Caddy's official APT repository |

Start with a read-only preview:

```bash
uv run python examples/articles/caddy/install.py
```

## Install Caddy

The first deploy installs the package, enabling EPEL first on Enterprise Linux:

```python
def deploy(host):
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=("epel-release",),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        caddy.packages,
        name="Install Caddy",
        update=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
```

[`caddy.packages`](https://reemote.org/modules/caddy/) is a focused package operation for the `caddy` package. It dispatches on the distribution family — apt on Debian/Ubuntu, dnf on RedHat — and reads that manager's installed-package fact, emitting an install only when the package is absent. `update=True` refreshes the package indexes first (`apt-get update` on Debian/Ubuntu, `dnf makecache` on RedHat); that refresh is intentionally stateless, so it reports a change on every run even after the package itself has converged. On Enterprise Linux the package lives in EPEL rather than the base repositories, so a leading `dnf.packages` request installs `epel-release` first — guarded to `is_redhat`, and skipped on Ubuntu. The two ordered requests rather than one transaction mirror the library `caddy.provision` wave (`reemote.provision.caddy.provision`), because one dnf transaction cannot see the repository file another request of the same run writes.

Run the real-host example after reviewing its preview:

```bash
uv run python examples/articles/caddy/install.py --apply
```

Ubuntu's configured repositories may carry an older Caddy than upstream. When that matters, use `vendor_repo.py` instead — the one example that stays Ubuntu-only, because it configures the Debian-family Cloudsmith APT repository. It installs the repository prerequisites, embeds a snapshot of Caddy's Cloudsmith signing key as a controller-side stream for [`apt.key`](https://reemote.org/modules/apt/), binds the stable APT source to that keyring with `signed-by` using [`apt.repo`](https://reemote.org/modules/apt/), and then calls the same `caddy.packages` operation. Its requests are guarded to `is_ubuntu`, so a RedHat host is skipped cleanly (Enterprise Linux reaches Caddy through EPEL instead). Package installation and repository configuration remain separate, inspectable steps. Update the embedded key snapshot if Caddy rotates its signing key.

## Serve a first response

Package installation alone does not describe a website. The next example repeats that install lead and then publishes a minimal Caddyfile and reconciles the service:

```python
CADDYFILE = ':8084 {\n    respond "Hello from Caddy and Reemote!"\n}\n'


def deploy(host):
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=("epel-release",),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        caddy.packages,
        name="Install Caddy",
        update=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        caddy.config,
        name="Publish the hello Caddyfile",
        content=CADDYFILE,
        reload=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        caddy.service,
        name="Ensure Caddy running and enabled",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
```

The corresponding Caddyfile is:

```text
:8084 {
    respond "Hello from Caddy and Reemote!"
}
```

[`caddy.config`](https://reemote.org/modules/caddy/) is the important safety boundary. It compares the requested content and metadata with the live file, transfers the new text to a temporary spool, and runs `caddy validate --config <spool> --adapter caddyfile` against those exact bytes. Only after validation succeeds does it install the file atomically with the requested owner, group, and mode. A syntax error therefore aborts before the live Caddyfile is replaced.

`reload=True` adds a graceful `reload-or-restart` only when the file actually changed. The final `caddy.service` request makes the unit running and enabled at boot without restarting an already-converged service.

Before applying, the script snapshots each host's `/etc/caddy/Caddyfile` and `caddy.service` state, then restores both in a `finally`, so a test run leaves the provisioned `:8085` configuration intact. The site uses `:8084` rather than `:80` so it never collides with the provisioned web server.

```bash
uv run python examples/articles/caddy/hello.py
uv run python examples/articles/caddy/hello.py --apply
curl http://127.0.0.1:8084/
```

Run the `curl` command on the managed host, or use its address from your workstation. The response should be `Hello from Caddy and Reemote!`.

## Serve static files

A static site changes the application directives, not the deployment model. The example first installs `index.html` with [`files.install`](https://reemote.org/modules/files/), then publishes this Caddyfile:

```text
:8084 {
    root * /var/www/reemote-caddy
    file_server
}
```

`root` selects the document root and `file_server` serves it. The full deploy installs Caddy, writes `/var/www/reemote-caddy/index.html`, installs the validated Caddyfile, and ensures the service is running:

```bash
uv run python examples/articles/caddy/static_site.py
uv run python examples/articles/caddy/static_site.py --apply
```

Previewing before applying is useful here because the example intentionally replaces `/etc/caddy/Caddyfile` while it runs. It snapshots the previous Caddyfile and service state first and restores both, and removes the `/var/www/reemote-caddy` tree it created, in a `finally`. If that file already contains sites you need, merge the new site block into your managed content rather than relying on the example's temporary replacement.

## Reverse-proxy an application

A reverse proxy keeps the application on an internal port and lets Caddy own the public listener. The runnable example makes that concrete: it installs Python (the `python3` deb through `apt.packages` on Ubuntu, guarded to `is_ubuntu`, or the `python3` RPM through `dnf.packages` on RedHat, guarded to `is_redhat`), writes a tiny HTTP server, installs a systemd unit for it, starts the backend, and publishes this Caddyfile:

```text
:8084 {
    reverse_proxy 127.0.0.1:8080
}
```

The backend listens only on `127.0.0.1:8080`, so it is not exposed directly; that port is free because the provisioning wave moves CrowdSec's LAPI off it. Its systemd unit uses `DynamicUser=yes`, and the deploy passes `daemon_reload=True` to [`systemd.service`](https://reemote.org/modules/systemd/); Reemote reloads systemd only when the unit files require it. The Caddy site listens on `:8084`, leaving `:80` to the provisioned web server.

Applying snapshots `/etc/caddy/Caddyfile` and the Caddy service state, and in a `finally` restores both, stops and disables `reemote-caddy-backend.service`, removes its unit and `/opt/reemote-caddy-backend/app.py`, and reloads systemd.

```bash
uv run python examples/articles/caddy/reverse_proxy.py
uv run python examples/articles/caddy/reverse_proxy.py --apply
curl http://127.0.0.1:8084/
```

The response should come from the backend: `Hello from the backend!`. In a real deployment, replace the demo source and unit with your application's own service definition. The Caddy operation stays the same.

## Add HTTPS with a real domain

HTTP is a useful intermediate step, but Caddy's signature feature is automatic HTTPS. In production, point a public DNS `A` or `AAAA` record at the host and allow TCP 80 and 443 plus UDP 443 through the firewall so Caddy can obtain a publicly trusted certificate. The runnable example instead uses `tls internal`: it serves `https://<domain>:8444`, binds neither `:80` nor `:443`, and issues a certificate from Caddy's local CA, so it can run on the shared provisioned hosts without colliding with the provisioned web server or requesting a public certificate.

The HTTPS example renders the hostname into the site address:

```python
def render_caddyfile(domain):
    return f"""https://{domain}:8444 {{
    tls internal
    root * /var/www/reemote-caddy
    file_server
}}
"""
```

For `www.example.com`, the result is:

```text
https://www.example.com:8444 {
    tls internal
    root * /var/www/reemote-caddy
    file_server
}
```

Because the address contains a hostname, Caddy selects its HTTPS server, while `tls internal` replaces public ACME issuance with a locally trusted certificate. For a real public deployment with DNS and ports 80/443 available, drop `tls internal` and use the standard `:443` site address. The script previews without a domain, but `--apply` requires `--domain` so an apply always targets the intended site name:

```bash
uv run python examples/articles/caddy/https_site.py --domain www.example.com
uv run python examples/articles/caddy/https_site.py --domain www.example.com --apply
curl -k https://www.example.com:8444/
```

Applying snapshots `/etc/caddy/Caddyfile` and the Caddy service state and restores both, and removes the `/var/www/reemote-caddy` tree it created, in a `finally`.

If a platform such as Railway terminates TLS before traffic reaches Caddy, Caddy is not the edge-facing server. In that topology, configure the Caddyfile as though it is being proxied to and disable Caddy's automatic HTTPS with the appropriate global option rather than trying to obtain a certificate that cannot succeed.

## Inspect and validate Caddy

[Reemote's Caddy facts](https://reemote.org/modules/caddy/) answer the read-only questions that surround a deploy: which version is installed, whether the current Caddyfile validates, whether the service is active, and whether it is enabled at boot. `inspect_caddy.py` gathers each fact across hosts concurrently, one fact type at a time, and prints one JSON record per host. Every fact is read over SSH, so a freshly reprovisioned Ubuntu or RedHat host that ships no `caddy` would exit 127 in the read-only gather; the script therefore first runs the library `caddy.provision` wave (`reemote.provision.caddy.provision`), the caddy namespace's own idempotent installer (apt or dnf by family, EPEL first on Enterprise Linux), before connecting:

```bash
uv run python examples/articles/caddy/inspect_caddy.py
```

For an explicit check, `validate.py` yields the stateless `caddy.validate` operation:

```python
def deploy(host):
    yield op(
        caddy.validate,
        name="Validate the live Caddyfile",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
```

Unlike a fact, this operation always runs the validator. A non-zero exit fails the apply phase instead of becoming a boolean result, which makes it suitable as a release gate:

```bash
uv run python examples/articles/caddy/validate.py --apply
```

The same validation already happens automatically before `caddy.config` replaces a live file; the explicit operation is for checking a file you did not just install.

## Why the steps stay visible

Caddy deployments differ mainly in packaging and templating choices: a container-based install, a distribution package with structured virtual-host settings, a repository-backed install with a pinned custom binary, or a downloaded binary with a generated systemd unit. Reemote covers each with the same primitives — `apt.key`/`apt.repo` plus `caddy.packages` for repository installs, `files.install` for managed files, ordinary `files` and `systemd.service` operations for a pinned binary — rather than hiding the work behind a role.

It exposes the steps as Python [`OperationRequest`](https://reemote.org/core/) objects. Package source, rendered Caddyfile content, and service state remain visible, testable values. No template engine is required for these examples, and the Caddyfile can be rendered with normal Python before either execution phase begins.

## Test the examples and check convergence

The canonical container example is copied verbatim from the Alpine article and exercised offline with simulated Docker hosts. The SSH examples select the repository's Ubuntu and RedHat inventory entries, but pytest substitutes `SimulatedHost`; the regular suite opens no network connection.

```bash
uv run pytest tests/articles/test_caddy_article_examples.py
```

The tests build and hash every request, run the package, file, Caddyfile, and service deploys to convergence in memory, check preview/apply ordering, HTTPS argument safeguards, and the restore/cleanup requests, verify the generated backend and unit, and parse the inventory and article snippets. `tests/core/test_examples.py` additionally scans every new example for mutable operation arguments and checks sibling imports.

For a live convergence check, preview first and apply only after reviewing the plan:

```bash
uv run python examples/articles/caddy/hello.py --apply
uv run python examples/articles/caddy/hello.py --apply
```

On the second run, the Caddyfile and service report no change. The apt index refresh still reports a change because `update=True` is deliberately stateless, exactly as the dnf `makecache` refresh does on RedHat. Do not run the reverse-proxy or HTTPS examples on a production host merely to test the article.

## Implementation summary

Caddy supplies the web server, Caddyfile adapter, HTTP handlers, reverse proxy, TLS automation, and graceful configuration reloads. Reemote supplies the deployment workflow around it: an SSH inventory, typed facts, a deterministic [preview/apply cycle](https://reemote.org/drivers/), package reconciliation, validated spool-and-install for the Caddyfile, and systemd service state.

The progression is deliberate. Install the package, publish one HTTP response, add static files, put an application behind `reverse_proxy`, and only then add a hostname for HTTPS with an internal certificate. Each stage is a small Python deploy with a runnable real-host example and an offline test, and each uses the same Caddy module safety properties: compare before changing, validate staged bytes, replace atomically, and reload only after a real configuration change.

## References

- Reemote documentation: <https://reemote.org/>
- Source: <https://github.com/kimjarvis/reemote/tree/main>
- Install: `pip install reemote` (Python 3.13+)
- License: EPL-2.0
- Discord: [https://discord.gg/de8MqzA3E](https://discord.gg/de8MqzA3E)
