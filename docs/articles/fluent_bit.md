# How to install and configure Fluent Bit using Python

Fluent Bit is a lightweight telemetry collector, processor and forwarder: it reads logs and metrics, turns incoming data into structured records, filters and buffers them, and routes them to outputs. Reemote is a pure-Python configuration-management library that installs packages, manages files and controls services over SSH without requiring Python on the managed host. Together they let us describe a logging deployment in ordinary Python, preview the changes, and converge persistent servers on the desired configuration.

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

Unlike the throwaway-container quickstart, the migration examples below reuse the same Ubuntu and RedHat-family hosts, so repeated runs demonstrate convergence against persistent host state. The existing-container demonstration mentioned above belongs to the [Alpine walkthrough](https://github.com/kimjarvis/reemote/blob/main/docs/articles/alpine.md); here we use SSH throughout.

## Inventory for real Ubuntu and RedHat hosts

Use dedicated lab machines or VMs with APT or DNF, systemd, SSH public-key login and passwordless `sudo` for the deployment account. The examples target Reemote's `Ubuntu` and `RedHat` OS families, with repository selection for the Ubuntu LTS releases and for CentOS Stream, Rocky Linux, AlmaLinux and RHEL 9 or 10. Fedora is not a target of this walkthrough.

Alpine is not a target either, and not as an environment caveat: the apk indexes carry no `fluent-bit` package on any current branch -- main, community and testing all answer `No matching packages found` -- and the vendor publishes no Alpine repository lane, so the collector cannot be installed there at all. Every script therefore selects the two supported families from the inventory and leaves an Alpine entry untouched.

These are persistent hosts, not containers created by the examples. The configuration scripts replace `/etc/fluent-bit/fluent-bit.conf` and can restart the collector. Back up and review any existing logging configuration before applying them; a dedicated lab avoids interrupting production collection.

Save this as `fluent-bit-inventory.json`, replacing the private addresses, usernames and key paths with your real machines:

```json
[
  {
    "host": "logs01",
    "family": "Ubuntu",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.121",
      "username": "admin",
      "key_path": "~/.ssh/id_ed25519"
    }
  },
  {
    "host": "logs02",
    "family": "RedHat",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.122",
      "username": "admin",
      "key_path": "~/.ssh/id_ed25519"
    }
  }
]
```

Keep SSH host-key verification enabled. Obtain each host's fingerprint through a trusted console or administrator, compare it during the first SSH connection, and populate `~/.ssh/known_hosts` before automation. Do not disable verification to bypass a mismatch. Confirm that `sudo -n true` succeeds for the deployment account.

The [SSH connector](https://github.com/kimjarvis/reemote/blob/main/docs/connectors/ssh.md) handles transport; `family` selects eligible hosts. All scripts load the inventory only when invoked, select its `Ubuntu` and `RedHat` entries and reject container connections. Use a dedicated inventory to avoid selecting unrelated servers. Omitting `--inventory` uses the repository's root `inventory.json`.

## Runnable example index

Clone [the Reemote repository](https://github.com/kimjarvis/reemote), install its dependencies, and run the commands below from its root. Keep your inventory and reviewed public repository key there, or pass absolute paths. Python runs on the controller, not on the managed machines.

```bash
git clone https://github.com/kimjarvis/reemote.git
cd reemote
uv sync --group dev
```

The complete scripts are in [`examples/articles/fluent_bit/`](https://github.com/kimjarvis/reemote/tree/main/examples/articles/fluent_bit/). Mutating scripts preview first and change hosts only with `--apply`. The inspection script is read-only. The sibling `fluent_bit_article_common.py` supplies inventory loading, family guards, CLI options and the runner.

| Example | What it demonstrates |
| --- | --- |
| [`fluent_bit_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_hello.py) | The canonical two operations over persistent SSH connections |
| [`fluent_bit_bootstrap.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_bootstrap.py) | Distribution facts, reviewed signing key, vendor repository and package installation |
| [`fluent_bit_cpu.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_cpu.py) | Validated CPU-to-stdout configuration and boot-enabled service |
| [`fluent_bit_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_service.py) | Explicit start, stop and restart maintenance actions |
| [`fluent_bit_logs.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_logs.py) | JSON parsing, filtering, enrichment, tail offsets and filesystem buffering |
| [`fluent_bit_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_inspect.py) | Configuration, version, plugins, service state, storage metrics and journal output |

Start with the SSH counterpart of the greeting example. Run it again after applying: unchanged files should produce no further write commands.

```bash
uv run python examples/articles/fluent_bit/fluent_bit_hello.py --inventory fluent-bit-inventory.json
uv run python examples/articles/fluent_bit/fluent_bit_hello.py --inventory fluent-bit-inventory.json --apply
```

## A Fluent Bit deployment in Python

The classic first look at Fluent Bit on an Ubuntu or RedHat machine installs the package, copies a configuration file, exercises start/stop/restart, and watches CPU records in the journal. Reemote expresses the same progression as ordinary Python against its `Ubuntu` and `RedHat` families and the vendor repository each one needs, separating deliberate maintenance actions from convergent configuration:

| Responsibility | Reemote expression used here |
| --- | --- |
| Inventory and connectivity check | SSH inventory and greeting or read-only fact script |
| Repository and package installation | `dnf.repo` or `apt.sources_file`, then `fluent_bit.install` |
| Configuration copied as root | A stable `StringIO` passed to `fluent_bit.configure` |
| Started/enabled service | `fluent_bit.service` with runtime and boot state |
| Stop/restart maintenance | Explicit service CLI actions requiring `--apply` |
| Journal verification | The inspection script's `--journal` option |

These examples use Reemote's lockstep runner: both hosts finish an operation before either advances. That is not a rolling one-host-at-a-time restart policy. Use a one-host inventory when a maintenance window requires that restriction.

### The pipeline we are managing

Fluent Bit assigns incoming records a timestamp and a tag. Inputs collect data; parsers turn formats such as JSON into fields; filters select or alter records; buffers absorb temporary output pressure; tag-and-match rules route records to destinations. A tag is routing metadata, not automatically a field in the payload. A record without a matching output has nowhere to go.

The CPU example uses input and output. The log example adds parsing, filtering and buffering. This follows [Better Stack's guide](https://betterstack.com/community/guides/logging/fluent-bit-explained/), the official [key concepts](https://docs.fluentbit.io/manual/concepts/key-concepts), and [Coralogix's configuration guide](https://coralogix.com/blog/fluent-bit-guide/). Output stays local, so no hosted logging account or credentials are required.

### The Reemote Fluent Bit module

The [`fluent_bit` module](https://github.com/kimjarvis/reemote/blob/main/docs/modules/fluent_bit.md) covers package lifecycle, classic configuration files and fragments, and daemon runtime/boot state. Its facts inspect the installed binary, configuration validity, compiled plugins and local buffer metrics. Package installation selects the native manager from distribution facts; service control selects systemd or OpenRC from the init-system fact. Here those choices are DNF on Enterprise Linux, apt on Ubuntu, and systemd on both.

Repository provisioning is separate: the module does not add vendor repositories or execute downloaded installers. Configuration is content-driven and takes seekable IO streams, not local path strings. A changed main configuration is uploaded to a spool, checked with Fluent Bit's `--dry-run`, and installed only after the check succeeds. Changed configuration starts a stopped daemon or restarts an active one; unchanged content does neither. A separate service operation still starts a daemon that someone has stopped.

These examples use classic `.conf` files, the format the module validates. The official [classic-mode documentation](https://docs.fluentbit.io/manual/administration/configuring-fluent-bit/classic-mode) announces deprecation at the end of 2026; consult the [current manual](https://docs.fluentbit.io/manual) when choosing a format for a new long-lived deployment. This article does not implement a YAML migration or claim YAML-only features.

## Install the package from the vendor repository

A default-repository assumption is not carried into this deployment. `fluent_bit_bootstrap.py` reads each host's distribution before preparing changes and freezes one repository lane per host. An Enterprise Linux host maps to a recognized distribution ID -- `centos`, `rockylinux` or `almalinux` under `https://packages.fluentbit.io/`, followed by its major release (`/9/` or `/10/`). For RHEL 9 it selects the Rocky Linux build, following the vendor's guidance that CentOS Stream dependencies can be newer than downstream RHEL dependencies. Validate that choice against your RHEL package policy; it is not a vendor-provided native RHEL build.

An Ubuntu host instead maps to `https://packages.fluentbit.io/ubuntu/<codename>`, because the vendor keys one tree per Ubuntu LTS release: `noble` on 24.04, `resolute` on 26.04. A codename is per-host runtime data, so the script reads it from that host's own `server.LinuxDistribution` facts rather than asking you to supply it. A host of any other distribution or release raises before any request is sent, and an Alpine host is never read at all.

Download the vendor's ASCII-armored public signing key from <https://packages.fluentbit.io/fluentbit.key> to the controller as `fluentbit.key`. Review its fingerprint against current vendor signing-key information through a trusted channel before proceeding. The script checks the armor header, not authenticity. The official [Red Hat and CentOS instructions](https://docs.fluentbit.io/manual/installation/downloads/linux/redhat-centos) and [Ubuntu instructions](https://docs.fluentbit.io/manual/installation/downloads/linux/ubuntu) explain the repositories, dependency differences and key updates.

Both lanes carry that same reviewed key to the host and point the repository at it, so nothing is fetched from a keyserver. On Enterprise Linux the script installs CA certificates and `curl`, copies the key to `/etc/pki/rpm-gpg/RPM-GPG-KEY-reemote-fluent-bit`, and creates `/etc/yum.repos.d/reemote-fluent-bit.repo` with a local `file://` key URL; both package and repository-metadata signature checking remain enabled. On Ubuntu it installs `ca-certificates`, copies the same armored text to `/etc/apt/keyrings/reemote-fluent-bit.asc`, and writes `/etc/apt/sources.list.d/reemote-fluent-bit.sources` whose `Signed-By` names that keyring -- the path form of `apt.sources_file`, which references the keyring verbatim instead of downloading a key, and whose `update_cache=True` rides the source write so no separate refresh request is needed. DNF and apt each consume that key when they need to establish trust; either can refresh repository metadata as part of installation. Existing base repositories remain enabled for dependencies. No unconditional full-system upgrade or cache-refresh operation is added.

```bash
uv run python examples/articles/fluent_bit/fluent_bit_bootstrap.py --inventory fluent-bit-inventory.json --repo-key fluentbit.key
uv run python examples/articles/fluent_bit/fluent_bit_bootstrap.py --inventory fluent-bit-inventory.json --repo-key fluentbit.key --apply
```

An unpinned `fluent_bit.install` ensures presence, not a continuous upgrade to the newest repository version. Repeating bootstrap with the same key and repository should leave installed packages and managed files unchanged. Remove conflicting vendor repository definitions through your normal configuration-management process before adopting this example.

## Configure CPU collection and start the service

With the package installed, set up the classic CPU-to-stdout pipeline. Both families need no family branch here: `fluent_bit.configure` and `fluent_bit.service` are family-invariant requests, guarded only by the `is_ubuntu_or_redhat` eligibility test that keeps an Alpine host out of the deploy. The CPU script creates a module-level `CONFIG = io.StringIO(...)` containing this exact configuration:

```ini
[SERVICE]
    Flush 1
    Daemon Off
    Log_Level info
    HTTP_Server On
    HTTP_Listen 127.0.0.1
    HTTP_Port 2020
    storage.metrics On

[INPUT]
    Name cpu
    Tag cpu.local
    Interval_Sec 1

[OUTPUT]
    Name stdout
    Match cpu.local
```

Its deployment body is:

```python
# fluent_bit_cpu.py: deploy
def deploy(host):
    yield op(
        fluent_bit.configure,
        name="Configure CPU pipeline",
        src=CONFIG,
        validate=True,
        restart_on_change=True,
        user="root",
        group="root",
        mode="0644",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        fluent_bit.service,
        name="Run Fluent Bit at boot",
        running=True,
        enabled=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
```

`CONFIG` is created outside `deploy`: the same stream identity is reused during prepare and apply, and the operation rewinds it before reading. The complete script imports the operations and common helper, parses the CLI, and runs this generator.

`Interval_Sec` controls sampling; `Flush` controls delivery scheduling. `Daemon Off` leaves the process in the foreground under systemd, whose journal receives stdout. Monitoring is enabled only on `127.0.0.1:2020`; no public monitoring port or firewall opening is needed. Check that this port is free on the lab hosts.

```bash
uv run python examples/articles/fluent_bit/fluent_bit_cpu.py --inventory fluent-bit-inventory.json
uv run python examples/articles/fluent_bit/fluent_bit_cpu.py --inventory fluent-bit-inventory.json --apply
uv run python examples/articles/fluent_bit/fluent_bit_inspect.py --inventory fluent-bit-inventory.json --check --journal
```

The journal should contain `cpu.local` records with CPU percentage fields. Values and timestamps depend on the host; they are not a fixed transcript. Configuration validation proves that Fluent Bit accepts the candidate configuration, not that a remote output is reachable or that records are being delivered. The inspector's `--check` exits nonzero for an absent binary, invalid configuration or inactive service.

## Start, stop and restart deliberately

The service has three ordinary actions. Keep these as explicit maintenance choices rather than stopping and restarting the daemon on every configuration run. Each command below previews only; add `--apply` to the action you intend to perform.

```bash
uv run python examples/articles/fluent_bit/fluent_bit_service.py stop --inventory fluent-bit-inventory.json
uv run python examples/articles/fluent_bit/fluent_bit_service.py start --inventory fluent-bit-inventory.json
uv run python examples/articles/fluent_bit/fluent_bit_service.py restart --inventory fluent-bit-inventory.json
```

Start and stop converge on runtime state. Restart deliberately changes an already-running service every time; it starts an inactive service. These commands leave boot enablement unchanged, so stopping the daemon does not disable it at the next boot. The configuration scripts ensure both running and enabled state. Do not include explicit restart in a zero-change convergence test.

## Extend the example to JSON logs

CPU records established the input-to-output path. `fluent_bit_logs.py` replaces that main configuration with a file-tail pipeline and a synthetic two-line log fixture. It does not install HAProxy or Docker and does not assume the presence of `/var/log/messages` or any particular application log.

The script builds the deployment in this order:

1. Create root-owned log, state and buffer directories under `/var/log/reemote-fluent-bit` and `/var/lib/reemote-fluent-bit`.
2. Install `sample.jsonl`, containing one informational record and one error record. This is a managed fixture, not a real application's growing log.
3. Install a JSON parser under `/etc/fluent-bit/`, with a filename derived from the parser content's SHA-256 digest.
4. Validate and install the main configuration, then ensure the service is running and enabled.

The parser is intentionally small:

```ini
[PARSER]
    Name article_json
    Format json
```

The main configuration references its absolute filename. Staged validation resolves relative paths from the spool directory, so a bare `parsers.conf` would be fragile. Installing the parser first makes it available to validation. Changing the parser text also changes its filename and the main configuration, triggering validation and a restart. Older parser files remain for manual cleanup after successful rollout; a failed main-file validation does not overwrite the old parser or live main configuration.

The tail input reads the synthetic log from the beginning on first discovery, uses `article_json`, tags records `app.local`, and keeps its read offsets in `/var/lib/reemote-fluent-bit/tail.db`. A grep filter keeps only `warn` and `error` levels; a record-modifier filter adds `managed_by=reemote`. The stdout output matches `app.local` and renders JSON lines. The journal should therefore show the error fixture with that additional field, but not the informational fixture as an emitted record.

Filesystem buffering is enabled on the input, with a 5 MB backlog memory budget and a 50 MB output queue limit. The tail database tracks how far a file was read; the chunk buffer holds records awaiting delivery. They solve different problems and neither implies exactly-once delivery. The output queue limit can discard older queued data when reached, and it is not a cap on the original log, SQLite database or journal. `Skip_Long_Lines On` also trades oversized-record loss for continued collection. Production retention, rotation and disk-capacity policy remain your responsibility.

```bash
uv run python examples/articles/fluent_bit/fluent_bit_logs.py --inventory fluent-bit-inventory.json
uv run python examples/articles/fluent_bit/fluent_bit_logs.py --inventory fluent-bit-inventory.json --apply
uv run python examples/articles/fluent_bit/fluent_bit_inspect.py --inventory fluent-bit-inventory.json --check --journal
```

The packaged service is expected to run as root for these root-owned state directories. If you have hardened its systemd user, configure the corresponding directory permissions and log access before applying. On Enterprise Linux, keep SELinux enforcing: investigate denied file access or binding in the journal and audit log instead of disabling policy. The examples do not alter SELinux or firewall rules.

An unchanged rerun preserves the tail database and does not replay the fixture just to produce another demonstration message. It also does not restart Fluent Bit. CPU and log scripts are alternative owners of the same main configuration: alternating them changes the pipeline each time. Choose one for steady-state operation.

## Inspect and prove convergence

`fluent_bit_inspect.py` gathers version, configuration, compiled-plugin, buffer and systemd facts concurrently across hosts, one fact type at a time. It closes connections even when a read fails. `--journal` adds a bounded, elevated read of the last 30 service-journal entries, not an unbounded follow process.

Storage metrics come from `/api/v1/storage` on each remote host's loopback interface. An empty dictionary means the endpoint or reader was unavailable, or its response was unusable; it is not proof of an empty queue or a healthy pipeline. The `--check` option checks binary/configuration/runtime state, not end-to-end delivery. Inspect the actual records and storage trends as well.

To establish the CPU pipeline from a fresh lab, use this sequence after reviewing the corresponding previews:

<!-- initial-workflow -->
```bash
uv run python examples/articles/fluent_bit/fluent_bit_bootstrap.py --inventory fluent-bit-inventory.json --repo-key fluentbit.key --apply
uv run python examples/articles/fluent_bit/fluent_bit_cpu.py --inventory fluent-bit-inventory.json --apply
```

Then switch once to the log pipeline:

<!-- log-workflow -->
```bash
uv run python examples/articles/fluent_bit/fluent_bit_logs.py --inventory fluent-bit-inventory.json --apply
```

Repeat only the chosen final pipeline, along with bootstrap if desired. This is the documented converged log workflow:

<!-- converged-workflow -->
```bash
uv run python examples/articles/fluent_bit/fluent_bit_bootstrap.py --inventory fluent-bit-inventory.json --repo-key fluentbit.key --apply
uv run python examples/articles/fluent_bit/fluent_bit_logs.py --inventory fluent-bit-inventory.json --apply
```

With unchanged inputs and host state, this repeat should send no mutating deployment commands. It is configuration convergence, not a promise that telemetry records, buffer counters or journal timestamps stop changing.

The offline suite executes the canonical snippet, every indexed example and these exact workflow sequences on persistent simulated hosts. It covers preview safety, family selection, the per-family vendor repository lanes, configuration-validation failure, service semantics, inspection cleanup and second-pass convergence:

```bash
uv run pytest tests/test_fluent_bit_article_examples.py
```

Simulation does not run a real Fluent Bit parser or prove vendor package availability. The indexed scripts provide the real-host counterparts: inspect their previews, apply to your lab, and check the journal and facts there. No new live-host verification is implied by the inherited canonical transcript above.

## References

- Reemote documentation: <https://reemote.org/>
- Source: <https://github.com/kimjarvis/reemote/tree/main>
- Install: `pip install reemote` (Python 3.13+)
- License: EPL-2.0
- Discord: [https://discord.gg/de8MqzA3E](https://discord.gg/de8MqzA3E)

## Implementation summary

The installation/configuration/service workflow is now a set of ordinary Python programs targeting the `Ubuntu` and `RedHat` OS families. Each family's vendor repository is provisioned from its own distribution facts -- DNF on Enterprise Linux, an apt deb822 source on Ubuntu -- and the same `fluent_bit.install`, configuration streams and service operations drive both; configuration streams provide CPU collection or parsed and filtered log collection, validated content changes drive service restarts, and systemd state and monitoring facts make the outcome inspectable. The same SSH hosts retain files, package state and tail offsets across runs, and the article's pytest suite checks that the final deployment converges on each family without unnecessary writes or restarts. Alpine stays out because no apk package exists to install.
