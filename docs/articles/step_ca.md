# Certification with Smallsteps step_ca in Python

`step-ca` is Smallstep's certificate authority server: a single Go binary that
issues TLS and workload certificates over ACME, driven by the `step` CLI. The
Reemote `step_ca` module installs both from pinned, checksum-verified release
archives, creates the `step` service account, initializes the authority once,
runs it as a hardened systemd service and reconciles the provisioners that
services and CI systems enroll against — all from ordinary Python generators.
Reemote is a pure-Python configuration-management library: a deploy yields
operations, typed facts are gathered from the target, and a two-phase run
previews the plan before applying it over plain SSH, with no agent and no
interpreter installed on the managed host.

This article builds a lab CA on persistent Ubuntu and RedHat hosts in the order a real
deployment happens: install the binaries, write the password file and
initialize the PKI, bring the service up, add ACME and JWK provisioners, read
the whole state back through the module's facts, and stand the lab down. Every
script under
[`examples/articles/step_ca/`](https://github.com/kimjarvis/reemote/tree/main/examples/articles/step_ca/) is runnable against the repository's
real SSH inventory and is covered by an offline pytest suite, so the
transcripts below come from the same code paths a live run executes.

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

Unlike the throwaway-container quickstart, the migration examples below reuse the same Ubuntu and RedHat hosts, so repeated runs demonstrate convergence against persistent host state.

## How a private step-ca issues certificates

A private CA earns its keep the moment internal services need TLS and manual
signing stops scaling: issuing certificates for hostnames that no public
authority can validate (`ca.lab.example`, `db.internal`), setting your own
lifetimes, and removing a hundred-odd third parties from the trust path of
your production network. `step-ca` makes the authority itself a daemon with
an HTTP API, and speaks ACME — the same protocol Let's Encrypt uses — so
existing clients like `certbot`, Caddy, Traefik and cert-manager can enroll
against it without learning anything new.

Everything the automation has to understand comes from five properties of
the tool.

- **Two binaries, one installation.** `step-ca` is the server; `step` is the
  CLI that initializes the PKI, manages provisioners and requests
  certificates. They ship as *separate* release archives with different
  internal layouts and their own SHA-256 digests, so pinning a release means
  pinning both.
- **`step ca init` builds the whole PKI in one shot.** Given a name, DNS
  names, a listen address, a provisioner name and a password file, it writes
  a root key and certificate, an intermediate signed by it, `ca.json` and an
  empty Badger database, all under `STEPPATH`. The CLI derives every path
  from that environment variable; there is no `--ca-config` flag. The root
  key never has to leave the `secrets` directory: production deployments
  move it to offline storage right after initialization and let only the
  intermediate stay online.
- **Issuance is a provisioner decision.** A provisioner is a named entry in
  `ca.json` that defines *who* may request certificates and *how* they prove
  it. ACME provisioners answer domain-control challenges (`http-01`,
  `dns-01`, `tls-alpn-01`) and give each one its own directory URL,
  `https://{ca-host}/acme/{provisioner-name}/directory`. JWK provisioners
  authenticate with a key and a password — the practical fit for CI and
  break-glass use. OIDC, SCEP and X5C cover SSO-backed users, legacy devices
  and hardware-attested chains. `step-ca` reads `ca.json` at boot, so a
  provisioner change only takes effect after the service restarts.
- **Trust is distributed, not assumed.** Every certificate chains to the
  root at `<STEPPATH>/certs/root_ca.crt`, which is not in any system trust
  store. Clients either point their CA bundle at it or install it; the
  private key protecting ACME's own HTTPS endpoint means an untrusted root
  simply fails the handshake.
- **Lifetimes are short by default.** Issued certificates default to 24
  hours, which turns certificate expiry from a 2am page into a loud,
  immediate renewal failure — and makes CA availability a real dependency
  for anything that renews.

The step-ca documentation at <https://smallstep.com/docs/step-ca/> covers
each part in more detail; the references at the end list the specific pages
this article's shape follows.

## The Reemote step_ca module

The [step_ca module](https://reemote.org/modules/step_ca/) mirrors the five questions worth
asking about an authority and the six changes worth making to one.

The facts read state without ever mutating it. `StepCaVersion` and
`StepCliVersion` report the installed release of each binary, or `None` when
it is absent. `StepCaInitialized` answers the one question that gates
everything else — does `ca.json` exist — and `StepCaConfig` returns the
parsed document, which is where provisioner names, the listen address and
the database path are read from. `StepCaCertInfo` inspects a certificate —
the root by default — and returns its subject, issuer and expiry. The
configuration and existence probes are two-tier, like the protected-file
reads elsewhere in Reemote: an unprivileged `cat`/`stat` first, and the
elevated re-read only when the login user is refused, because `ca.json`
lives under directories the CA itself owns.

The operations reconcile, in the order a build-out needs them.
`step_ca.ensure_user` creates the `step` group and system user and fixes a
drifted login shell. `step_ca.install_binaries` downloads the two pinned
archives, verifies each SHA-256 digest before unpacking, and no-ops only
when both binaries already report the requested version.
`step_ca.ensure_directories` reconciles the `STEPPATH` layout — `config` and
`secrets` at `0750`, the database at `0700` — and tightens an *existing*
password file to `0400`; it never creates one. `step_ca.initialize_ca` runs
the non-interactive `step ca init` guarded by the absence of `ca.json`, so
an initialized authority is never re-run and never overwritten.
`step_ca.configure_service` renders a hardened unit (`User=step`,
`NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict`, explicit
`ReadWritePaths`) and installs it only when the text on disk differs, then
reconciles start and boot state in one command. `step_ca.ensure_provisioner`
appends a named ACME, JWK, OIDC, SCEP or X5C provisioner when it is absent
and refuses a same-name, different-type collision instead of silently
changing a trust policy.

One contract runs through all of it: **secrets never enter an argument
list**. Every step command receives `--password-file`, the password file is
delivered by `files.install` (which spools the content over scp rather than
echoing it through a shell), OIDC client secrets are deliberately not
accepted as operation arguments, and SCEP inline-challenge secrets are
rejected outright. Plans and logs can therefore be shared without leaking
the CA.

## Building a lab CA in Python

The build-out below uses one request per concept:

- Install the download prerequisites: `op(package_manager(host), packages=("ca-certificates", "curl"), sudo=True)` — `apt.packages` on Ubuntu, `dnf.packages` on RedHat — see the [apt module](https://reemote.org/modules/apt/) and the [dnf module](https://reemote.org/modules/dnf/).
- Create the service account: `op(step_ca.ensure_user, sudo=True)`.
- Fetch the pinned binaries: `op(step_ca.install_binaries, version=..., cli_source_url=..., cli_sha256=..., ca_source_url=..., ca_sha256=..., sudo=True)`.
- Write the CA password: `op(files.install, content=..., dest=..., mode="0400", user="step", group="step", sudo=True)` — see the [files module](https://reemote.org/modules/files/).
- Reconcile the directories: `op(step_ca.ensure_directories, sudo=True)`.
- Initialize once: `op(step_ca.initialize_ca, ca_name=..., dns_names=(...), address=..., sudo=True)`.
- Run it at boot: `op(step_ca.configure_service, running=True, enabled=True, sudo=True)`.
- Enroll services and CI: `op(step_ca.ensure_provisioner, provisioner_name=..., provisioner_type=..., sudo=True)`.
- Read the state back: the `StepCaVersion`, `StepCaInitialized`, `StepCaConfig` and `StepCaCertInfo` facts via `gather_fact`.
- Stop it without deleting it: `op(step_ca.configure_service, running=False, enabled=False, sudo=True)`.

Two conventions carry through every example. Arguments passed to `op()`
must stay hashable, so `dns_names` is a tuple and the password content a
plain string; and the escalation flag belongs to the request (`sudo=True`)
while the login user stays a property of the inventory. Every request also
carries `when=is_ubuntu_or_redhat`, so a host outside those two families —
Alpine, which boots OpenRC and has no systemd unit manager for
`step_ca.configure_service` — is skipped instead of failing.

## Inventory for the step_ca host

The examples use the repository's real Ubuntu SSH host — a RedHat host is
configured identically — trimmed to the single machine that will run the
authority. Save an equivalent inventory as `inventory.json`:

```json
[
  {
    "host": "ca01",
    "family": "Ubuntu",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.251",
      "port": 22,
      "username": "supervisor",
      "key_path": "~/.ssh/id_ed25519"
    },
    "tags": ["ubuntu_host", "apt_package_manager"]
  }
]
```

Replace the address, user and key path with your own. Every managed request
writes under `/etc/step-ca`, owns a systemd unit and reloads the daemon, so
the login needs passwordless sudo; verify the host key and populate
`~/.ssh/known_hosts` rather than disabling host-key checking, as the
[SSH connector reference](https://reemote.org/connectors/ssh/) describes. Check what the
host already has before you start:

```bash
ssh supervisor@192.168.0.251 'command -v step step-ca; systemctl status step-ca.service --no-pager || true'
```

## Runnable examples for the inventory hosts

Clone the repository and edit its `inventory.json`, or replace that file with
the inventory above:

```bash
git clone https://github.com/kimjarvis/reemote.git
cd reemote
```

The scripts under
[`examples/articles/step_ca/`](https://github.com/kimjarvis/reemote/tree/main/examples/articles/step_ca/) load that inventory, select only
entries whose `family` is `Ubuntu` or `RedHat`, and use `sudo` for the root-owned state.
Mutating scripts preview by default and require `--apply`; the inspection
script is read-only. They share one helper,
[`step_ca_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_article_common.py), which pins
the release version and digests, fixes the `/etc/step-ca` layout and holds
the preview/apply driver.

| Example | Article concept |
| --- | --- |
| [`step_ca_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_hello.py) | The canonical two operations against persistent SSH hosts |
| [`step_ca_install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_install.py) | Prerequisites, the `step` account and the pinned binaries |
| [`step_ca_initialize.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_initialize.py) | Password file, directories and the once-only `step ca init` |
| [`step_ca_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_service.py) | The hardened systemd unit, started and enabled |
| [`step_ca_provisioners.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_provisioners.py) | ACME and JWK provisioners for services and CI |
| [`step_ca_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_inspect.py) | Versions, initialization, provisioners and root-certificate metadata |
| [`step_ca_standdown.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_standdown.py) | Stop and disable the CA without deleting its state |

The lab password in the helper is a demo value; a production CA provisions
`/etc/step-ca/secrets/password.txt` from a secrets manager and never carries
the file in the repository. Run a read-only preview from the repository root:

```bash
uv run python examples/articles/step_ca/step_ca_install.py
```

## Run the canonical pair on a real host

The first script is the quickstart's two `files.install` operations, kept as
the article's baseline against a persistent host: same requests, same
preview-then-apply shape, SSH instead of a container, and the same
`when=is_ubuntu_or_redhat` guard the other scripts carry, so the pair runs on
every host the loader selects.

```python
# step_ca_hello.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the canonical two operations against persistent Ubuntu and RedHat SSH hosts.

Two ``files.install`` requests write a greeting and the host name under
``/tmp`` at mode ``0644``, each guarded ``when=is_ubuntu_or_redhat`` so the
OpenRC Alpine demo host is skipped. The script runs through the shared preview-
first ``execute`` with a ``--apply`` opt-in.

Run it with::

    uv run python examples/articles/step_ca/step_ca_hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_ca_article_common import (
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(
        files.install,
        name="Write a greeting",
        content="Hello from reemote!\n",
        dest="/tmp/reemote-hello.txt",
        mode="0644",
        when=is_ubuntu_or_redhat,
    )
    yield op(
        files.install,
        name="Record the host name",
        content=f"written on {host.name}\n",
        dest="/tmp/reemote-host.txt",
        mode="0644",
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

The preview reads the host and reports what it would write, without sending a
mutating command:

```text
== Preview ==
ca01: Write a greeting         [changed: content /tmp/reemote-hello.txt is absent, will install]
ca01: Record the host name     [changed: content /tmp/reemote-host.txt is absent, will install]
Preview only; pass --apply to change the hosts.
```

## Install the binaries and the service account

Three requests, in dependency order: the family's package manager — the
[apt module](https://reemote.org/modules/apt/) on Ubuntu or the
[dnf module](https://reemote.org/modules/dnf/) on RedHat — makes
`ca-certificates` and `curl` present — the download legs of the binary
installer — then `step_ca.ensure_user` reconciles the account and
`step_ca.install_binaries` fetches the two pinned archives. The version, both
URLs and both digests are constants shared by every script, so an upgrade is
a four-line edit.

```python
# step_ca_install.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install the Smallstep binaries and service account on the lab hosts.

Three operations, in dependency order: the family's package manager --
``apt.packages`` on Ubuntu, ``dnf.packages`` on RedHat -- makes the download
prerequisites present, ``step_ca.ensure_user`` reconciles the ``step`` system
group and user, and ``step_ca.install_binaries`` fetches the two pinned,
checksum-verified release archives. Rerunning against converged hosts yields
no changes: the package manager sees the packages installed, the account exists
with the ``nologin`` shell, and both binaries already report the pinned version.

Run it with::

    uv run python examples/articles/step_ca/step_ca_install.py
    uv run python examples/articles/step_ca/step_ca_install.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, step_ca

sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_ca_article_common import (
    CA_SHA256,
    CA_URL,
    CLI_SHA256,
    CLI_URL,
    STEP_VERSION,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    package_manager,
    parser,
)


def deploy(host):
    yield op(
        package_manager(host),
        name="Install download prerequisites",
        packages=("ca-certificates", "curl"),
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        step_ca.ensure_user,
        name="Create the step service account",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        step_ca.install_binaries,
        name="Install pinned Smallstep binaries",
        version=STEP_VERSION,
        cli_source_url=CLI_URL,
        cli_sha256=CLI_SHA256,
        ca_source_url=CA_URL,
        ca_sha256=CA_SHA256,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

Nothing is installed yet on a fresh lab host, so the preview reports all
three requests as changed, and the apply issues the apt install, the two
account commands and one checksum-verified download-and-install shell.
`install_binaries` runs both archives through `sha256sum -c` before
unpacking, and re-running the script on a converged host — both binaries
already reporting `0.28.2` — yields no command at all:

```text
== Preview ==
ca01: Install download prerequisites [changed: 2 package(s) to install]
ca01: Create the step service account [changed: group will be created; user will be created]
ca01: Install pinned Smallstep binaries [changed: step and step-ca will be installed at 0.28.2]
== Applied ==
ca01: Install download prerequisites [changed: 2 package(s) to install]
    $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install ca-certificates curl
ca01: Create the step service account [changed: group will be created; user will be created]
    $ sudo groupadd --system step
    $ sudo useradd --system --gid step --shell /usr/sbin/nologin --no-create-home step
ca01: Install pinned Smallstep binaries [changed: step and step-ca will be installed at 0.28.2]
    $ sudo sh -c 'set -eu; tmp=$(mktemp -d); trap '"'"'rm -rf "$tmp"'"'"' EXIT HUP INT TERM; mkdir -p "$tmp/cli" "$tmp/ca"; curl -fsSL https://github.com/smallstep/cli/releases/download/v0.28.2/step_linux_0.28.2_amd64.tar.gz -o "$tmp/cli.tar.gz"; printf '"'"'%s  %s\n'"'"' 2908f3c7d90181eec430070b231da5c0861e37537bf8e2388d031d3bd6c7b8c6 "$tmp/cli.tar.gz" | sha256sum -c -; tar -xzf "$tmp/cli.tar.gz" -C "$tmp/cli"; curl -fsSL https://github.com/smallstep/certificates/releases/download/v0.28.2/step-ca_linux_0.28.2_amd64.tar.gz -o "$tmp/ca.tar.gz"; printf '"'"'%s  %s\n'"'"' 228541a964f8122d3c90d225f1e443fee29bc674d80d1e3a7642e3844e9512d2 "$tmp/ca.tar.gz" | sha256sum -c -; tar -xzf "$tmp/ca.tar.gz" -C "$tmp/ca"; cli_step=$(ls "$tmp"/cli/*/bin/step 2>/dev/null | head -n1); install -m 0755 "${cli_step:-$tmp/cli/step}" /usr/local/bin/step; install -m 0755 "$tmp/ca/step-ca" /usr/local/bin/step-ca'
```

## Initialize the CA once

`step ca init` needs three things in place: a readable password file, the
directory layout, and the absence of an existing `ca.json`. The script
provides all three in order, and the ordering is what makes it rerunnable —
`files.install` is content-idempotent (the password content goes over scp
into a spool, never into a shell argument), `ensure_directories` converges on
mode and ownership, and `initialize_ca` is guarded by the
`StepCaInitialized` fact.

```python
# step_ca_initialize.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Initialize the CA once: password file, directories, then ``step ca init``.

The password arrives through ``files.install`` (spooled, scp'd and installed
as ``0400 step:step``) because every step command reads ``--password-file``
and the CA must never be handed a secret in argv. ``step_ca.ensure_directories``
reconciles the ``STEPPATH`` layout -- ``config`` and ``secrets`` at ``0750``,
the ``db`` at ``0700`` -- and would tighten a pre-existing password file, so a
hand-dropped one converges too. ``step_ca.initialize_ca`` then runs the
non-interactive ``step ca init`` guarded by the absence of ``ca.json``: an
initialized CA is never re-run and never overwritten, which is why this script
is safe to keep in the rerun loop. ``step ca init`` always seeds one JWK
provisioner -- here the break-glass ``admin`` -- and ACME enrollment is added
separately by the provisioners script.

Run it with::

    uv run python examples/articles/step_ca/step_ca_initialize.py
    uv run python examples/articles/step_ca/step_ca_initialize.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op, step_ca

sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_ca_article_common import (
    CA_ADDRESS,
    CA_DNS,
    CA_NAME,
    CONFIG_PATH,
    DATA_DIR,
    DEMO_PASSWORD,
    INITIAL_PROVISIONER,
    PASSWORD_FILE,
    SECRETS_DIR,
    STEPPATH,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(
        files.install,
        name="Write the CA password file",
        content=DEMO_PASSWORD,
        dest=PASSWORD_FILE,
        mode="0400",
        user="step",
        group="step",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        step_ca.ensure_directories,
        name="Reconcile the CA directories",
        config_dir=f"{STEPPATH}/config",
        secrets_dir=SECRETS_DIR,
        data_dir=DATA_DIR,
        password_file=PASSWORD_FILE,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        step_ca.initialize_ca,
        name="Initialize the certificate authority",
        ca_name=CA_NAME,
        dns_names=CA_DNS,
        address=CA_ADDRESS,
        provisioner_name=INITIAL_PROVISIONER,
        password_file=PASSWORD_FILE,
        config_path=CONFIG_PATH,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

The first apply writes the password file at `0400 step:step`, reconciles the
three directories, then runs the initialization with `STEPPATH` derived from
the config path — and chowns the generated PKI to the service account in the
same step:

```text
== Preview ==
ca01: Write the CA password file [changed: content /etc/step-ca/secrets/password.txt is absent, will install]
ca01: Reconcile the CA directories [changed: /etc/step-ca/config will be reconciled; /etc/step-ca/secrets will be reconciled; /etc/step-ca/db will be reconciled]
ca01: Initialize the certificate authority [changed: CA will be initialized]
== Applied ==
ca01: Write the CA password file [changed: content /etc/step-ca/secrets/password.txt is absent, will install]
    $ scp <files install> -> /tmp/reemote-install-b3fa0ef2d82cd46a/content
    $ sudo sh -c 'mkdir -p /etc/step-ca/secrets && cp /tmp/reemote-install-b3fa0ef2d82cd46a/content /etc/step-ca/secrets/password.txt && chown step:step /etc/step-ca/secrets/password.txt && chmod 400 /etc/step-ca/secrets/password.txt && rm -rf /tmp/reemote-install-b3fa0ef2d82cd46a'
ca01: Reconcile the CA directories [changed: /etc/step-ca/config will be reconciled; /etc/step-ca/secrets will be reconciled; /etc/step-ca/db will be reconciled]
    $ sudo sh -c 'mkdir -p /etc/step-ca/config && chown step:step /etc/step-ca/config && chmod 750 /etc/step-ca/config'
    $ sudo sh -c 'mkdir -p /etc/step-ca/secrets && chown step:step /etc/step-ca/secrets && chmod 750 /etc/step-ca/secrets'
    $ sudo sh -c 'mkdir -p /etc/step-ca/db && chown step:step /etc/step-ca/db && chmod 700 /etc/step-ca/db'
ca01: Initialize the certificate authority [changed: CA will be initialized]
    $ sudo sh -c 'set -eu; if test -e /etc/step-ca/config/ca.json; then exit 0; fi; export STEPPATH=/etc/step-ca; /usr/local/bin/step ca init '"'"'--name=Reemote Lab CA'"'"' --dns=localhost --dns=ca.lab.example --address=localhost:9000 --provisioner=admin --password-file=/etc/step-ca/secrets/password.txt --deployment-type=standalone </dev/null; chown -R step:step /etc/step-ca'
```

On every later run the same script reports three `no change` lines and sends
nothing, because `ca.json` already exists:

```text
== Preview ==
ca01: Write the CA password file [no change: content already up to date (/etc/step-ca/secrets/password.txt)]
ca01: Reconcile the CA directories [no change: CA directories and password permissions are already reconciled]
ca01: Initialize the certificate authority [no change: CA is already initialized]
== Applied ==
ca01: Write the CA password file [no change: content already up to date (/etc/step-ca/secrets/password.txt)]
ca01: Reconcile the CA directories [no change: CA directories and password permissions are already reconciled]
ca01: Initialize the certificate authority [no change: CA is already initialized]
```

Two things the module deliberately does not do: it never generates the CA
password, and it never re-initializes or overwrites an authority. A real
`step ca init` also produces the root and intermediate keys under `secrets`
and the root certificate under `certs`; moving the root key offline after
initialization is a manual, deliberate act, not something to automate from
the same repository that can rebuild the host.

## Run the CA under systemd

`step_ca.configure_service` owns the unit file completely: it renders the
text, compares it against what is on disk, and installs it only on a real
difference. The generated unit runs as `step` and grants writes to exactly
the two directories the daemon needs — the database and the certificates —
under `ProtectSystem=strict`. Because the lab CA listens on the unprivileged
loopback port `localhost:9000`, no `AmbientCapabilities=CAP_NET_BIND_SERVICE`
grant is requested; set `bind_capability=True` when you move the authority to
`:443`.

```python
# step_ca_service.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the CA under systemd with a hardened unit.

``step_ca.configure_service`` renders the unit file itself -- ``User=step``,
``NoNewPrivileges``, ``PrivateTmp``, ``ProtectSystem=strict`` and the two
``ReadWritePaths`` for the database and certs directories -- and installs it
only when the text on disk differs. A unit change brings a ``daemon-reload``
and, since the request is ``running=True``, a restart in the same
``StepServiceCommand``; a converged host where the unit matches and the
service is active and enabled yields nothing. The default
``bind_capability=False`` is correct here because the lab CA listens on the
unprivileged loopback port; grant it only when moving to ``:443``.

Run it with::

    uv run python examples/articles/step_ca/step_ca_service.py
    uv run python examples/articles/step_ca/step_ca_service.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, step_ca

sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_ca_article_common import (
    CERTS_DIR,
    CONFIG_PATH,
    DATA_DIR,
    PASSWORD_FILE,
    SERVICE,
    UNIT_PATH,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(
        step_ca.configure_service,
        name="Run the CA under systemd",
        service=SERVICE,
        unit_path=UNIT_PATH,
        config_path=CONFIG_PATH,
        password_file=PASSWORD_FILE,
        data_dir=DATA_DIR,
        certs_dir=CERTS_DIR,
        running=True,
        enabled=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

Installing a changed unit reloads the daemon and (re)starts the service in
one shell step. A converged host — unit text identical, service active and
enabled — yields nothing:

```text
== Preview ==
ca01: Run the CA under systemd [changed: step-ca.service configuration will be reconciled]
== Applied ==
ca01: Run the CA under systemd [changed: step-ca.service configuration will be reconciled]
    $ sudo sh -c 'set -eu; tmp=$(mktemp); trap '"'"'rm -f "$tmp"'"'"' EXIT HUP INT TERM; printf '"'"'%s'"'"' '"'"'[Unit]
Description=Smallstep Certificate Authority
After=network-online.target
Wants=network-online.target

[Service]
User=step
Environment="STEPPATH=/etc/step-ca"
ExecStart="/usr/local/bin/step-ca" "/etc/step-ca/config/ca.json" "--password-file" "/etc/step-ca/secrets/password.txt"
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths="/etc/step-ca/db" "/etc/step-ca/certs"

[Install]
WantedBy=multi-user.target
'"'"' > "$tmp"; install -o root -g root -m 0644 "$tmp" /etc/systemd/system/step-ca.service'
    $ sudo sh -c 'systemctl daemon-reload && systemctl restart step-ca.service && systemctl enable step-ca.service'
```

## Add provisioners for services and CI

`step ca init` seeds a single JWK provisioner — the break-glass `admin` the
initialization script names. Enrollment needs two more. An ACME provisioner
named `internal` gives every ACME client a directory URL of its own,
`https://localhost:9000/acme/internal/directory`: point `certbot`, Caddy or
cert-manager at it and give the client the root certificate as its CA bundle
(`REQUESTS_CA_BUNDLE`, `ca_bundle`, `caBundle` respectively), since the
handshake to the CA is HTTPS and the root is in no system trust store. A JWK
provisioner named `ci` fits systems with their own identity store — CI
runners minting test certificates — and here the operation must create it,
because a brand-new JWK provisioner's encryption key is generated by the CLI
and encrypted with the password file.

```python
# step_ca_provisioners.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Add the ACME and JWK provisioners services and CI will enroll against.

``step_ca.ensure_provisioner`` reads ``ca.json`` through the elevated
two-tier path and appends the name only when it is absent, so an existing
provisioner is never overwritten -- and a same-name, different-type request
raises instead of silently corrupting the trust policy. The ACME provisioner
named ``internal`` becomes the directory URL
``https://localhost:9000/acme/internal/directory`` that certbot, Caddy or
cert-manager point at. The JWK provisioner named ``ci`` requires
``create=True`` and a ``password_file``: the CLI encrypts the new provisioner
key with it, and the CI system carries the same file. step-ca caches
provisioners at boot, so after the first apply of this script restart the
service -- ``systemd.service`` with ``restarted=True`` -- before enrolling.

Run it with::

    uv run python examples/articles/step_ca/step_ca_provisioners.py
    uv run python examples/articles/step_ca/step_ca_provisioners.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, step_ca

sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_ca_article_common import (
    ACME_PROVISIONER,
    CA_URL_BASE,
    CI_PROVISIONER,
    CONFIG_PATH,
    PASSWORD_FILE,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(
        step_ca.ensure_provisioner,
        name="Enable ACME enrollment",
        provisioner_name=ACME_PROVISIONER,
        provisioner_type="ACME",
        ca_config=CONFIG_PATH,
        ca_url=CA_URL_BASE,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        step_ca.ensure_provisioner,
        name="Add the CI JWK provisioner",
        provisioner_name=CI_PROVISIONER,
        provisioner_type="JWK",
        create=True,
        password_file=PASSWORD_FILE,
        ca_config=CONFIG_PATH,
        ca_url=CA_URL_BASE,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

`ensure_provisioner` reads `ca.json` through the two-tier fact, so the check
is against the file the daemon actually boots:

```text
== Preview ==
ca01: Enable ACME enrollment   [changed: provisioner internal will be added]
ca01: Add the CI JWK provisioner [changed: provisioner ci will be added]
== Applied ==
ca01: Enable ACME enrollment   [changed: provisioner internal will be added]
    $ sudo /usr/local/bin/step ca provisioner add internal --type=ACME --ca-config=/etc/step-ca/config/ca.json --ca-url=https://localhost:9000 --root=/etc/step-ca/certs/root_ca.crt
ca01: Add the CI JWK provisioner [changed: provisioner ci will be added]
    $ sudo /usr/local/bin/step ca provisioner add ci --type=JWK --ca-config=/etc/step-ca/config/ca.json --ca-url=https://localhost:9000 --create --root=/etc/step-ca/certs/root_ca.crt --password-file=/etc/step-ca/secrets/password.txt
```

The commands run against the configuration file, but `step-ca` caches
provisioners at boot: after the first apply, restart the service — an
`op(systemd.service, service="step-ca", restarted=True, sudo=True)` request
from the [systemd module](https://reemote.org/modules/systemd/) is the idiomatic way —
before any client enrolls. The operation never overwrites an existing name,
and requesting the wrong type for a name that exists (say ACME on `ci`)
raises locally instead of corrupting the trust policy. SCEP inline-challenge
secrets and OIDC client secrets are rejected as arguments for the same
reason the password never appears in argv: plans and logs would carry them.

## Inspect what the host actually holds

The read-only script gathers all five facts across the selected hosts and
prints one report per host. `StepCaConfig` is the interesting one: it parses
`ca.json` (or answers `None`), which is how the provisioner list below is
read — the same fact `ensure_provisioner` consults, so the report cannot
disagree with the reconciler. `StepCaCertInfo` shells out to
`step certificate inspect` on the root certificate and returns subject,
issuer and expiry. Pass `--check` to turn the whole report into an exit code
that CI can gate on:

```python
# step_ca_inspect.py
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
```

Against the fully built lab, `--check` prints the report and exits zero:

```text
== ca01 ==
step-ca version: 0.28.2
step version:    0.28.2
CA initialized:  yes
provisioners:
  admin (JWK)
  internal (ACME)
  ci (JWK)
root certificate: CN=Reemote Lab CA
  expires: 2036-12-06T12:00:00Z
the lab CA is complete on every host
```

## Stand the lab down

The teardown reuses `configure_service` with the opposite state: stop and
disable. Nothing under `/etc/step-ca` is deleted — the PKI, the database, the
unit file and the password file all stay in place, so re-running the build-out
scripts returns the lab to service, and the private material a deletion would
expose never leaves the host it was created on.

```python
# step_ca_standdown.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Stop and disable the CA service; the lab's teardown pass.

The same ``configure_service`` operation, asked for the opposite state:
``running=False, enabled=False``. Nothing under ``/etc/step-ca`` is deleted --
the PKI, database and unit file stay in place, so rerunning the earlier
scripts brings the lab straight back. A converged stop is as silent as the
start: once the unit is inactive and disabled the operation yields nothing.

Run it with::

    uv run python examples/articles/step_ca/step_ca_standdown.py
    uv run python examples/articles/step_ca/step_ca_standdown.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, step_ca

sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_ca_article_common import (
    CERTS_DIR,
    CONFIG_PATH,
    DATA_DIR,
    PASSWORD_FILE,
    SERVICE,
    UNIT_PATH,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(
        step_ca.configure_service,
        name="Stop and disable the CA",
        service=SERVICE,
        unit_path=UNIT_PATH,
        config_path=CONFIG_PATH,
        password_file=PASSWORD_FILE,
        data_dir=DATA_DIR,
        certs_dir=CERTS_DIR,
        running=False,
        enabled=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

The first pass issues one stop-and-disable command; the second converges:

```text
== Preview ==
ca01: Stop and disable the CA  [changed: step-ca.service configuration will be reconciled]
== Applied ==
ca01: Stop and disable the CA  [changed: step-ca.service configuration will be reconciled]
    $ sudo sh -c 'systemctl stop step-ca.service && systemctl disable step-ca.service'
```

```text
== Preview ==
ca01: Stop and disable the CA  [no change: step-ca.service and its unit are already configured]
== Applied ==
ca01: Stop and disable the CA  [no change: step-ca.service and its unit are already configured]
```

## Test the examples, then check convergence

The focused pytest suite imports every script, validates the inventory fence
above, runs each deploy twice against a persistent simulated host, replays the
workflows below and checks that the article's Python fences match the runnable
files:

```bash
uv run pytest -q tests/articles/test_step_ca_article_examples.py
```

For the real Ubuntu host, preview every script first, then apply the
configuration examples in this order:

<!-- initial-workflow -->

```bash
uv run python examples/articles/step_ca/step_ca_hello.py --apply
uv run python examples/articles/step_ca/step_ca_install.py --apply
uv run python examples/articles/step_ca/step_ca_initialize.py --apply
uv run python examples/articles/step_ca/step_ca_service.py --apply
uv run python examples/articles/step_ca/step_ca_provisioners.py --apply
uv run python examples/articles/step_ca/step_ca_inspect.py --check
```

Restart `step-ca.service` once after the first provisioners apply (the unit
caches its provisioners at boot), then repeat the five mutating commands.
Every command below should report no changes and send no commands:

<!-- converged-workflow -->

```bash
uv run python examples/articles/step_ca/step_ca_hello.py --apply
uv run python examples/articles/step_ca/step_ca_install.py --apply
uv run python examples/articles/step_ca/step_ca_initialize.py --apply
uv run python examples/articles/step_ca/step_ca_service.py --apply
uv run python examples/articles/step_ca/step_ca_provisioners.py --apply
```

Finish by standing the lab down and proving the stop converges too:

```bash
uv run python examples/articles/step_ca/step_ca_standdown.py --apply
uv run python examples/articles/step_ca/step_ca_standdown.py --apply
uv run python examples/articles/step_ca/step_ca_inspect.py
```

The second `step_ca_standdown.py` pass reports `no change`, and the final
inspection still lists the binaries, `ca.json` and the three provisioners —
stopped, not erased.

## Implementation summary

Reemote's step_ca support is five facts and six operations built around one
rule: the authority is initialized once and reconciled forever after.
`StepCaVersion`, `StepCliVersion`, `StepCaInitialized`, `StepCaConfig` and
`StepCaCertInfo` read the installed releases, the existence and parsed
content of `ca.json` and the identity and expiry of an issued certificate;
the configuration reads fall back to the inventory's escalation tool only
when the unprivileged read is refused, because the files belong to the `step`
account the module itself creates. `ensure_user` and `install_binaries`
produce the accounts and the pinned, digest-verified binaries;
`ensure_directories` reconciles the `STEPPATH` layout and tightens an existing
password file to `0400` without ever writing one; `initialize_ca` wraps the
non-interactive `step ca init` in an existence guard and a re-check inside
the privileged shell, closing the plan/apply race; `configure_service`
compares whole unit-file text and folds daemon reload, restart and enable
into a single command; and `ensure_provisioner` adds a named provisioner to
`ca.json`'s own parsed state rather than to a cached plan.

The practical result is a PKI workflow with no templates and no wrappers: the
release pin is four hashable arguments, the password is a `files.install`
content string that travels over scp and never through argv or a shell, and
every operation distinguishes *changed* from *reconciled already*, so a
second pass of the whole sequence sends nothing. Secrets stay out of plans
and logs by construction — password files instead of passwords, rejected
SCEP challenges, unsupported OIDC client secrets. Sequencing lives in the
deploy: yield the account, the binaries, the password, the directories, the
initialization, the service and the provisioners, and Reemote runs them in
that order across the fleet, preview first. The
[module reference](https://reemote.org/modules/step_ca/) lists the complete API, and the
[examples index](https://reemote.org/examples/) describes the shared real-host execution
contract.

## References

### Smallstep step-ca background

- [step-ca documentation home](https://smallstep.com/docs/)
- [Getting started with step-ca](https://smallstep.com/docs/step-ca/getting-started/)
- [step-ca reference](https://smallstep.com/docs/step-ca/)
- [step ca init CLI reference](https://smallstep.com/docs/step-cli/reference/ca/init/)
- [step ca provisioner add CLI reference](https://smallstep.com/docs/step-cli/reference/ca/provisioner/add/)
- [Running your own private CA and ACME server with step-ca](https://smallstep.com/blog/private-acme-server/)

- Reemote documentation: <https://reemote.org/>
- Source: <https://github.com/kimjarvis/reemote/tree/main>
- Install: `pip install reemote` (Python 3.13+)
- License: EPL-2.0
- Discord: [https://discord.gg/de8MqzA3E](https://discord.gg/de8MqzA3E)
