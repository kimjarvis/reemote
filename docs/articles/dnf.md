# Managing DNF packages with Python

DNF is the package manager used by RHEL, CentOS Stream, AlmaLinux, Rocky Linux and Fedora to resolve dependencies, install RPM packages and maintain repositories. Reemote is a pure-Python configuration-management library: ordinary Python generators describe the wanted state, typed facts read the target, and a [two-phase run](https://github.com/kimjarvis/reemote/blob/main/docs/drivers.md) previews operations before applying them over [SSH](https://github.com/kimjarvis/reemote/blob/main/docs/connectors/ssh.md) or a [container connection](https://github.com/kimjarvis/reemote/blob/main/docs/connectors/docker.md). This article starts with the canonical container quickstart, then builds real-host examples for packages, versions, groups, repositories, RPM artifacts, application streams and a small web-server baseline.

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
    print(format_log(report))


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

Unlike the throwaway-container quickstart, the migration examples below reuse the same RedHat-family hosts, so repeated runs demonstrate convergence against persistent host state. The existing-container demonstration mentioned above belongs to the [Alpine walkthrough](https://github.com/kimjarvis/reemote/blob/main/docs/articles/alpine.md); here we use SSH throughout.

## Inventory for real DNF hosts

The package examples target real SSH machines, not disposable containers. The repository inventory includes an AlmaLinux 10 host and a CentOS Stream 9 host. Save an equivalent selection as `inventory.json`, replacing the addresses and credentials with your own:

```json
[
  {
    "host": "alma10",
    "family": "RedHat",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.111",
      "username": "supervisor",
      "key_path": "~/.ssh/id_ed25519"
    }
  },
  {
    "host": "centos9",
    "family": "RedHat",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.112",
      "username": "supervisor",
      "key_path": "~/.ssh/id_ed25519"
    }
  }
]
```

Use dedicated test hosts with working DNF repositories, RPM, a POSIX shell, public-key SSH and passwordless sudo for the deployment account. Reemote does not install or require a target-side Python agent; DNF may itself depend on Python supplied by the distribution. Verify host fingerprints and populate `~/.ssh/known_hosts` rather than disabling verification. The [inventory guide](https://github.com/kimjarvis/reemote/blob/main/docs/hosts.md) describes the fields.

`RedHat` is a family selector, not a promise that every member ships the same packages. The repository IDs `baseos`, `appstream`, `crb` and the `epel-release` bootstrap below are for the documented AlmaLinux/CentOS hosts. RHEL requires its own subscription and CodeReady Builder setup. Fedora has different repository IDs and newer releases use DNF5; do not assume its commands, output formats or modularity match DNF4 on Enterprise Linux. EL10 does not provide the application-module streams used on EL8/EL9.

## Runnable example index

Clone the repository and edit its `inventory.json`, or point each script at a separate inventory with `--inventory /path/to/inventory.json`:

```bash
git clone https://github.com/kimjarvis/reemote.git
cd reemote
```

The scripts in [`examples/articles/dnf/`](https://github.com/kimjarvis/reemote/tree/main/examples/articles/dnf/) select only SSH entries whose `family` is `RedHat`. All deploy requests also carry a family guard. Except for the read-only inspection script, every entrypoint previews by default and applies only with `--apply`. The common helper resolves the inventory relative to the repository, not your current working directory.

| Example | Article concept |
| --- | --- |
| [`dnf_article_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_hello.py) | The canonical file pair on persistent SSH hosts |
| [`dnf_article_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_packages.py) | One package, a batch, and explicit removal |
| [`dnf_article_versions.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_versions.py) | Exact versions, globs and opt-in downgrades |
| [`dnf_article_groups.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_groups.py) | Named groups and two kinds of removal |
| [`dnf_article_repositories.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_repositories.py) | EPEL bootstrap, additive repositories, exclusions and a disabled vendor file |
| [`dnf_article_maintenance.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_maintenance.py) | Latest packages, cache refresh, cache cleaning and guarded system updates |
| [`dnf_article_rpm.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_rpm.py) | Local or HTTPS artifacts, checksums and staged RPM installation |
| [`dnf_article_streams.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_streams.py) | EL8/EL9-only Node.js stream enablement |
| [`dnf_article_server.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_server.py) | Packages followed by a running, enabled nginx service |
| [`dnf_article_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_inspect.py) | Installed versions, repositories, groups and available updates |

Start with the greeting and inspect the existing state:

```bash
uv run python examples/articles/dnf/dnf_article_hello.py
uv run python examples/articles/dnf/dnf_article_inspect.py
```

The greeting script is the canonical deploy adapted to SSH, so it provides a real-host counterpart to the container fence. The excerpts below are functions from the indexed scripts; their imports, argument parsing and `asyncio.run(main())` entrypoints are in those files. [`dnf_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_common.py) supplies `execute`, `load_inventory` and `is_redhat`.

## The modules and the migration model

The [DNF module](https://github.com/kimjarvis/reemote/blob/main/docs/modules/dnf.md) covers package presence and versions, repository files, RPM keys and artifacts, package groups and application streams. Its facts describe installed versions, pending upgrades, repository configuration and runtime status, and group/module membership. An operation reads the appropriate state before deciding whether it has any work to do. DNF still owns dependency resolution and repository policy for normal package transactions.

The [files module](https://github.com/kimjarvis/reemote/blob/main/docs/modules/files.md) handles the greeting and binary artifact staging. The [systemd module](https://github.com/kimjarvis/reemote/blob/main/docs/modules/systemd.md) manages running and boot-enabled services independently of package installation. The [server module](https://github.com/kimjarvis/reemote/blob/main/docs/modules/server.md) supplies distribution facts for the stream eligibility check. These are composable Python operations, not a monolithic server-setup command.

The translation from an Ansible package task is mostly a change in how desired state is expressed:

| Task intent | Reemote expression |
| --- | --- |
| `state: present` | `dnf.packages`, with `present=True` by default |
| Several package names | A tuple passed to `packages=` in one request |
| `state: absent` | `present=False` |
| `state: latest` | `latest=True` on named packages |
| A specific release | `package=VERSION-RELEASE` inside the package tuple |
| `enablerepo` / `disablerepo` | `enable_repos=` / `disable_repos=` |
| `update_cache` | `update_cache=True`, or a separate `dnf.makecache` request |
| A package group | `dnf.group`, using its displayed name without `@` |
| An application stream | `dnf.module`, then a separate package request |
| An RPM URL | Stage with `files.download`, then use `dnf.rpm` on the target path |
| Play-level privilege escalation | `sudo=True` on requests that write protected state |

This is not a parameter-for-parameter compatibility layer. Version comparisons such as `python3 >= 3.11`, automatic module resets, a dedicated security-advisory filter and Ansible's `lock_timeout` are not equivalent first-class options here. Do not copy unsupported keywords into `op()` and assume they have an effect.

## Install one package, then a batch

I start with package presence because it makes convergence visible without configuring a service. Installing nginx does not mean that nginx is running; that is a later operation.

```python
# dnf_article_packages.py: deploy
def deploy(host):
    yield op(
        dnf.packages,
        name="Install nginx",
        packages=("nginx",),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Install development tools in one transaction",
        packages=("git", "gcc", "make", "cmake", "python3-devel", "openssl-devel", "tree"),
        sudo=True,
        when=is_redhat,
    )
```

`name` labels the request; it is not the package name. `packages` is a tuple because operation arguments must remain hashable. Each operation reads installed versions and sends only its missing package names to DNF. Batching the development tools avoids one transaction per package, while the separate nginx request keeps the progression clear.

```bash
uv run python examples/articles/dnf/dnf_article_packages.py
uv run python examples/articles/dnf/dnf_article_packages.py --apply
uv run python examples/articles/dnf/dnf_article_packages.py --apply
```

On the second apply, already-present packages produce no mutating commands. DNF may install dependencies during the first transaction; the preview is Reemote's operation plan, not a complete DNF solver transaction or a guarantee that the repository can satisfy it.

Removal is the same state comparison in the other direction. After checking that nothing on the lab host relies on `tree`, use:

```bash
uv run python examples/articles/dnf/dnf_article_packages.py --remove-tree
uv run python examples/articles/dnf/dnf_article_packages.py --remove-tree --apply
```

That mode requests only `tree` with `present=False`; it is not a teardown of every package in the article. DNF's dependency-removal policy still applies. Repeating removal converges, while rerunning the install example deliberately restores `tree`.

## Select versions deliberately

The version example closes over operator-supplied values before either phase builds its requests:

```python
# dnf_article_versions.py: build_deploy
def build_deploy(*, package="tree", version="2.*", allow_downgrade=False):
    def deploy(host):
        yield op(
            dnf.packages,
            name=f"Ensure {package}={version}",
            packages=(f"{package}={version}",),
            allow_downgrade=allow_downgrade,
            sudo=True,
            when=is_redhat,
        )

    return deploy
```

For a literal pin, use the complete RPM `VERSION-RELEASE` reported by the inspection script, not the architecture or a guessed release from another distribution. The version must also still be available from the target's repositories. Set `TREE_VERSION` to that chosen value before previewing:

```bash
uv run python examples/articles/dnf/dnf_article_versions.py --package tree --version "${TREE_VERSION:?set an available VERSION-RELEASE}"
```

A quoted glob such as `--version '2.*'` is useful only where the repositories actually publish that series. It means any installed matching version satisfies the request, not “upgrade to the newest member of the series”. A literal `2` is not a minimum-version constraint. The API's `tree=VERSION-RELEASE` is translated to DNF's `tree-VERSION-RELEASE` command syntax.

`--allow-downgrade` is a separate opt-in: a mismatched installed pin takes DNF's downgrade path with `--allowerasing`, which can remove conflicting packages. Use it only after reviewing the dependency impact. It is not an RPM version lock; another deployment or administrator can still change the package later. Keep pins and `latest=True` requests for the same package out of competing deployments.

## Install package groups as groups

A package group has its own installed-state record. Passing `@Development Tools` as an ordinary package name does not give Reemote the right convergence test. Use `dnf.group` instead:

```python
# dnf_article_groups.py: build_deploy
def build_deploy(*, group="Development Tools", remove=False, remove_packages=False):
    def deploy(host):
        yield op(
            dnf.group,
            name=f"{'Remove' if remove else 'Install'} {group}",
            group=group,
            groups=("mandatory", "default"),
            present=not remove,
            remove_packages=remove_packages,
            sudo=True,
            when=is_redhat,
        )

    return deploy
```

The inspection script lists available and installed groups. Use the displayed name, including spaces and capitalization, rather than the group ID. This example requests mandatory and default members; the operation's own default is mandatory members only. Once a group is recorded as installed, changing `groups=` does not reconcile every individual member: use explicit package operations when membership must be enforced precisely.

```bash
uv run python examples/articles/dnf/dnf_article_groups.py
uv run python examples/articles/dnf/dnf_article_groups.py --apply
uv run python examples/articles/dnf/dnf_article_groups.py --remove
```

The example's `--remove` mode sets `remove_packages=False`, so it forgets the group record but retains packages. To request DNF's package-erasing group removal as well, add `--remove-packages`; review that preview before adding `--apply`. Group installation is sizeable and belongs on a build host, not automatically on every application server.

## Repositories, exclusions and trust

Enabling a repository for one transaction is different from installing its definition. The EPEL example first installs the release package from the distribution's existing repositories, then enables EPEL and CRB additively for the tools:

```python
# dnf_article_repositories.py: deploy
def deploy(host):
    yield op(
        dnf.packages,
        name="Install the EPEL repository definition",
        packages=("epel-release",),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Install monitoring tools with EPEL and CRB available",
        packages=("htop", "sysstat"),
        enable_repos=("epel", "crb"),
        exclude=("htop-debuginfo",),
        sudo=True,
        when=is_redhat,
    )
```

```bash
uv run python examples/articles/dnf/dnf_article_repositories.py
uv run python examples/articles/dnf/dnf_article_repositories.py --apply
```

`enable_repos` retains all already-enabled repositories; it does not create an unknown repository or permanently enable CRB in its file. `disable_repos` excludes named repositories for the transaction. `repos` is stricter: it disables every repository and enables only the named set, so omitting BaseOS or AppStream can break dependency resolution. The scoped cache example in the next section exercises that exclusive form.

`exclude` filters install and update transactions; it is not a request to uninstall matching packages. The small exclusion above illustrates the syntax without excluding something the example explicitly requests. A GUI-group exclusion recipe should be translated into an explicit, reviewed package set: `dnf.group` does not expose an exclusion parameter. Neither API should be used to claim that an excluded package was installed successfully.

The same script's `--mode vendor` uses `dnf.repo` to manage `/etc/yum.repos.d/reemote-article-docker.repo`. It supplies a real Docker CE base URL, a signing-key URL and `gpgcheck=True`, but leaves the file **disabled**. This demonstrates repository-file convergence without enabling a new source for unrelated upgrades or installing Docker. Review vendor support for your release and independently verify the signing-key fingerprint before enabling any third-party source. A key URL is not a trust decision; `dnf.key` can import an approved key, and supplying its key ID makes the import presence-gated.

```bash
uv run python examples/articles/dnf/dnf_article_repositories.py --mode vendor
uv run python examples/articles/dnf/dnf_article_repositories.py --mode vendor --apply
uv run python examples/articles/dnf/dnf_article_repositories.py --mode remove-vendor --apply
```

Only the uniquely named article file is removed. The EPEL release package and the host's other repository files are left alone. Keep package-signature checks enabled rather than working around a missing key by switching them off.

## Latest packages are not a cache refresh

The default maintenance recipe updates two named TLS-related packages:

```python
# dnf_article_maintenance.py: latest
def latest(host):
    yield op(
        dnf.packages,
        name="Update selected TLS packages",
        packages=("openssl", "ca-certificates"),
        latest=True,
        sudo=True,
        when=is_redhat,
    )
```

Missing packages install normally. Installed, unpinned packages update only when the pending-upgrade fact reports a candidate; a subsequent run converges until repositories offer something newer. This is not a security-advisory-only update, and processes already using old libraries may need a separately planned restart.

```bash
uv run python examples/articles/dnf/dnf_article_maintenance.py
uv run python examples/articles/dnf/dnf_article_maintenance.py --mode refresh
uv run python examples/articles/dnf/dnf_article_maintenance.py --mode clean
uv run python examples/articles/dnf/dnf_article_maintenance.py --mode upgrade
```

These previews deliberately separate four policies:

- `latest` updates only `openssl` and `ca-certificates` when needed.
- `refresh` runs `dnf.makecache` scoped to `baseos` and `appstream`; it fetches metadata, not package upgrades.
- `clean` uses `dnf.clean(what="packages")` to discard cached RPM downloads, not installed packages. It does not run autoremove.
- `upgrade` runs `dnf.update` over the whole installed system. Applying it requires **both** `--apply` and `--confirm-system-upgrade` and an appropriate maintenance window. It does not perform a distribution-release upgrade or reboot.

`dnf.makecache`, `dnf.clean` and `dnf.update` are intentionally stateless: each apply requests work again and reports a change even when DNF has little to do. `dnf.packages(update_cache=True)` similarly refreshes metadata every time. By contrast, `dnf.packages(update=True)` means a whole-system update before the package work, not an APT-style index refresh. I keep those maintenance operations out of the convergent installation baseline.

## Install a local or downloaded RPM

A URL is not a package name in this API. The RPM example composes a binary staging operation with `dnf.rpm`, which expects a path on the **target**. A local `--rpm-file` is read on the **control machine**, verified against the required SHA-256 and staged with `files.install`. A `--url` is fetched control-side by `files.download`, with the same required checksum verified on each fetch. Even a preview can contact the artifact server.

Set `RPM_FILE` or `RPM_URL`, `RPM_PACKAGE` and `RPM_SHA256` for a trusted RPM built for the selected hosts' release and architecture. Obtain the digest from authenticated release metadata, not from an untrusted download alongside the artifact. These two commands select the two branches of the same runnable example:

```bash
uv run python examples/articles/dnf/dnf_article_rpm.py --rpm-file "${RPM_FILE:?set a local RPM path}" --package "${RPM_PACKAGE:?set the provided package name}" --sha256 "${RPM_SHA256:?set the trusted SHA-256}"
uv run python examples/articles/dnf/dnf_article_rpm.py --url "${RPM_URL:?set an immutable HTTPS RPM URL}" --package "${RPM_PACKAGE:?set the provided package name}" --sha256 "${RPM_SHA256:?set the trusted SHA-256}"
```

There is deliberately no invented application download or fabricated checksum. Use a one-host inventory if an artifact cannot run on both EL9 and EL10. Append `--dependency NAME` for each prerequisite that should be installed from repositories before staging. Review first, then add `--apply` to the selected command.

The script validates changed staged bytes with `rpmkeys --checksig` before replacing `/tmp/reemote-dnf-article.rpm`. Provision the verified publisher key in the RPM keyring beforehand. RPM checksum validation is not by itself proof of a trusted publisher—unsigned RPMs can have valid digests—so the authenticated SHA-256 and your artifact approval policy remain essential.

The important limitation is that **`dnf.rpm` currently emits `rpm -i`, not `dnf install` or `rpm -U`**. It does not resolve dependencies or implement a general upgrade/downgrade transaction. Use this example for initial installation of an approved artifact with prerequisites already satisfied; publish recurring application releases in a repository and manage them with `dnf.packages`. An already-installed matching artifact version is a no-op.

The artifact is retained so a second run can compare its bytes and RPM metadata. If it did not exist during preview, the RPM step may report that it cannot yet install; apply re-reads after staging and then sees the file. That is why a preview is not an exact prediction of all later state. The `package=` hint helps identify an installed package if the staging file has been removed, but the readable RPM's own identity remains authoritative.

## Enable streams only where they exist

A DNF application module is not a Reemote Python module. On EL8/EL9, a stream selects a repository-provided version line. Enabling it does not install the application:

```python
# dnf_article_streams.py: deploy
def deploy(host):
    yield op(
        dnf.module,
        name="Enable the Node.js 20 stream",
        module="nodejs",
        stream="20",
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Install Node.js from the selected stream",
        packages=("nodejs",),
        sudo=True,
        when=is_redhat,
    )
```

```bash
uv run python examples/articles/dnf/dnf_article_streams.py
```

Before constructing the deployment, the script gathers `LinuxDistribution`, selects the supported EL8/EL9 distributions and skips EL10 and Fedora. It then reads enabled streams and refuses an already-enabled, different Node.js stream. Confirm that Node.js 20 is published and supported in the selected repositories before applying. A distribution check is not an availability or lifecycle guarantee.

No automatic reset, profile installation or stream-switch migration is hidden in the example. Existing non-modular Node.js packages also need a separate migration plan; installing a present package does not establish its stream provenance. The module operation can enable or disable a stream, but DNF decides whether a particular transition is legal.

## Put the pieces together for a web server

The final baseline installs an application runtime and diagnostics, then explicitly starts and enables nginx:

```python
# dnf_article_server.py: deploy
def deploy(host):
    yield op(
        dnf.packages,
        name="Install the web application runtime and build tools",
        packages=("nginx", "python3", "python3-pip", "python3-devel", "gcc", "postgresql-libs"),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Install diagnostic tools",
        packages=("sysstat", "net-tools", "strace", "lsof"),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        systemd.service,
        name="Start nginx and enable it at boot",
        service="nginx",
        running=True,
        enabled=True,
        sudo=True,
        when=is_redhat,
    )
```

```bash
uv run python examples/articles/dnf/dnf_article_server.py
```

Use a systemd-booted lab host with the intended nginx configuration and a free listen port before applying. This starts the distribution's nginx configuration; it does not deploy a Python application, configure TLS, open a firewall or relax SELinux. Keep those policies explicit. `postgresql-libs` supplies client libraries, not a configured database or a versioned PGDG server installation.

A larger application baseline can compose the earlier EPEL monitoring recipe with this one. Cache and process-supervision packages need their own release choices: EL9 and EL10 do not share every Redis/Valkey or Supervisor package name and service configuration. The small baseline avoids claiming that one hard-coded package list provisions every release identically.

## Inspect, test and repeat

`dnf_article_inspect.py` gathers one fact type at a time, concurrently across hosts, and closes all connections even when a read fails. It prints installed versions, configured and runtime repositories, installed/available groups and pending updates as JSON. It performs no deployment, although DNF read commands can contact repositories and refresh local metadata caches.

The offline suite imports the real scripts, runs their entrypoints with simulated hosts, executes the canonical fence and checks the article excerpts against their source functions:

```bash
uv run pytest -q tests/test_dnf_article_examples.py
uv run pytest -q tests/modules/dnf tests/test_examples.py tests/test_fact_call_arity.py
```

It covers installation/removal, exact and glob pins, opt-in downgrades, both group-removal modes, repository scoping, vendor-file preservation, pending upgrades, deliberately stateless maintenance, both RPM sources, checksum/validation failures, stream eligibility, service ordering, connection cleanup and preview-only defaults. These tests do not emulate a real dependency solver, validate an RPM signature cryptographically or guarantee today's repository availability.

For real-host convergence, start with the small baseline. Each `--apply` invocation still prints a fresh preview first; the apply then proceeds automatically. Run the commands without that flag beforehand if you need time to review:

<!-- convergence-workflow -->

```bash
uv run python examples/articles/dnf/dnf_article_hello.py --apply
uv run python examples/articles/dnf/dnf_article_packages.py --apply
uv run python examples/articles/dnf/dnf_article_hello.py --apply
uv run python examples/articles/dnf/dnf_article_packages.py --apply
uv run python examples/articles/dnf/dnf_article_inspect.py
```

The second greeting and package runs should send no mutating commands. Repeat the other stateful recipes individually after reviewing their release-specific prerequisites. Do not sweep whole-system upgrades, group erasure or service activation across a shared inventory merely to prove that a script runs. The Podman transcript above belongs to the inherited quickstart, not to these DNF deployments.

If a package operation fails, preserve its stderr and check repository reachability, package availability, signing keys and competing package-manager processes. Schedule automation around automatic updates; there is no `lock_timeout` option in these examples. Do not delete lock files or kill an RPM transaction to force progress. A failed deployment is not rolled back automatically, and DNF history is not a substitute for application backups or a tested recovery procedure.

## Implementation summary

The implementation is a set of small Python deployments sharing one SSH inventory and preview/apply runner. Package state comes from RPM facts; named-package upgrades consult pending updates; group and stream operations use their own state records. Repository files are content-managed, artifacts are staged and verified separately from installation, and service activation follows package work. Static family guards and a pre-run distribution snapshot keep release eligibility explicit.

The useful distinction is between a convergent state request and a scheduled maintenance action. Repeating package, group, file and service requests leaves an already-correct host alone. Cache refresh, cache cleaning and whole-system updates intentionally run again. Python controls composition and policy while DNF remains responsible for package transactions. The [module reference](https://github.com/kimjarvis/reemote/blob/main/docs/modules/dnf.md) documents the full API and the [guide](https://github.com/kimjarvis/reemote/blob/main/docs/guide.md) explains the execution model.

## References

### DNF and RPM background

- [DNF command reference](https://dnf.readthedocs.io/en/latest/command_ref.html)
- [DNF configuration reference](https://dnf.readthedocs.io/en/latest/conf_ref.html)
- [DNF5 documentation](https://dnf5.readthedocs.io/en/latest/)
- [EPEL getting started and distribution prerequisites](https://docs.fedoraproject.org/en-US/epel/getting-started/)
- [RPM manual and command documentation](https://rpm.org/docs/)

- Reemote documentation: <https://reemote.org/>
- Source: <https://github.com/kimjarvis/reemote/tree/main>
- Install: `pip install reemote` (Python 3.13+)
- License: EPL-2.0
- Discord: [https://discord.gg/de8MqzA3E](https://discord.gg/de8MqzA3E)
