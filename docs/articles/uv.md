# Managing Python on servers using Python

uv is a fast Python package and project manager: it installs interpreters, creates virtual environments, resolves dependencies and keeps command-line tools in isolated environments. Reemote is a pure-Python configuration-management library whose [uv module](https://reemote.org/modules/uv/) manages those interpreters, environments, packages and tools on remote hosts. Its [two-phase run](https://reemote.org/drivers/) reads facts, previews the work and then applies operations over [SSH](https://reemote.org/connectors/ssh/) or a [container connection](https://reemote.org/connectors/docker/). We will start with the canonical container example, then build a Python environment on persistent Ubuntu servers, inspect it, repeat the deploy to check convergence and remove the tutorial's state.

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

Unlike the throwaway-container quickstart, the examples below reuse the same Ubuntu hosts, so repeated runs demonstrate convergence against persistent host state. The existing-container demonstration mentioned above belongs to the [Alpine walkthrough](https://reemote.org/articles/alpine/); here, SSH provides the persistent connection target.

## Inventory for real Ubuntu hosts

The examples use real servers from `inventory.json`, not an implicit localhost or a new container. These are two Ubuntu machines in the lab inventory. Save an equivalent array with your own addresses and login details:

```json
[
  {
    "host": "ubuntu24",
    "family": "Ubuntu",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.114",
      "username": "supervisor",
      "key_path": "~/.ssh/id_ed25519"
    }
  },
  {
    "host": "ubuntu22",
    "family": "Ubuntu",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.115",
      "username": "supervisor",
      "key_path": "~/.ssh/id_ed25519"
    }
  }
]
```

Verify the host fingerprints and populate `~/.ssh/known_hosts`; leave host-key checking enabled. The [host reference](https://reemote.org/hosts/) describes the connection schema. The examples select **every** entry with `family: Ubuntu`, regardless of its name, and reject container connections. An empty Ubuntu selection is a successful no-op.

Use systemd-based Ubuntu servers with working apt repositories, passwordless sudo and outbound HTTPS to the Ubuntu repositories, Snap Store, Python download servers and PyPI. The bootstrap installs `snapd`, CA certificates and the `astral-uv` classic snap. `/snap/bin` must be on the SSH login's non-interactive `PATH`; the uv facts and commands invoke `uv` by name. This tutorial deliberately uses one installation method: it ensures the snap even if some other uv installation already exists. Avoid mixing installations whose binaries shadow one another.

Only bootstrap operations use sudo. Managed Python downloads and CLI tools belong to the **SSH login**, while application packages belong to the explicitly named virtual environment. Reemote itself needs Python 3.13+ on the controller, not on the target; the target Python we install is the application runtime.

Reserve `/tmp/reemote-uv-article` and the login's `pycowsay` tool exclusively for this lab. Do not use an account with a pre-existing `pycowsay` installation you need to preserve. Cleanup removes that tool and the whole lab tree; it retains uv, snapd, CA certificates and managed interpreters, which other applications may share. `/tmp` survives successive deploys, but not necessarily a reboot or a temporary-file cleaner. Use a dedicated persistent application directory for a production deployment.

## Runnable examples for the inventory Ubuntu hosts

Clone the repository, configure `inventory.json`, and install the local project:

```bash
git clone https://github.com/kimjarvis/reemote.git
cd reemote
uv sync
```

Keep the files under [`examples/articles/uv/`](https://github.com/kimjarvis/reemote/tree/main/examples/articles/uv/) together. All accept `--inventory /path/to/inventory.json`; otherwise they load the repository inventory, independently of the current working directory. Mutating scripts preview by default. `--apply` authorizes all of that script's stages, including any missing prerequisites. Inspection changes nothing of its own: it applies the bootstrap prerequisite, then only reads.

| Example | Article concept |
| --- | --- |
| [`uv_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_hello.py) | The canonical writes on persistent SSH hosts |
| [`uv_bootstrap.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_bootstrap.py) | Install uv before asking it questions |
| [`uv_python.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_python.py) | A managed Python series, with optional patch updates |
| [`uv_environment.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_environment.py) | An explicit application virtual environment |
| [`uv_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_packages.py) | Pinned libraries or a remote requirements file |
| [`uv_tools.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_tools.py) | A CLI tool isolated from application dependencies |
| [`uv_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_inspect.py) | All five uv facts and a baseline check |
| [`uv_maintenance.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_maintenance.py) | Explicit shell setup or account-wide tool upgrades |
| [`uv_cleanup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_cleanup.py) | Remove only the reserved tutorial state |

The shared [`uv_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_article_common.py) owns the paths, version requests, inventory loader and staged driver. Every later script carries its own prerequisites: `uv_packages.py --apply` can bootstrap a bare supported server without an earlier manual run, `uv_cleanup.py` leads its removals with the same three stages, and `uv_inspect.py` applies them before the first fact read -- on a host with no `uv`, the read-only gather is what fails, not any deploy.

There is a useful limit to previewing a dependency chain. A missing uv binary cannot answer `uv python list`, and a missing virtual environment cannot answer a scoped package query. The driver therefore previews stages in order and, without `--apply`, **stops at the first changed stage**. It does not pretend later stages have already run. With `--apply`, each stage is previewed and applied before the next reads the resulting host state. This is not one fleet-wide transaction: if a later download fails, completed stages remain, and a rerun converges from there.

## What uv manages, and what Reemote adds

I find the workflow easier to reason about when three kinds of state stay separate: the interpreter, an application's dependencies and the tools an operator runs. uv manages all three, but they are not the same environment.

A uv-managed Python is a downloaded distribution, independent of the operating system's Python packages. A virtual environment uses an interpreter while isolating its installed libraries. A uv tool has its own virtual environment and exposes executables through the login's tool-bin directory; installing a tool does not make its Python modules importable in the application's environment.

uv also supports `pyproject.toml` projects, `uv.lock`, workspaces, script dependency metadata and project synchronisation. **The current Reemote uv module does not wrap `uv init`, `uv add`, `uv lock`, `uv sync` or `uv run`.** Its package operation uses the pip-compatible interface. Installing a tuple of packages is not a lockfile deployment and does not remove unrelated packages already installed in that environment.

The [module reference](https://reemote.org/modules/uv/) provides the full schemas. Its main facts answer these questions:

| Fact | Answer |
| --- | --- |
| `uv.Info` | uv version, executable and resolved tool, tool-bin, Python and cache directories |
| `uv.Pythons` | Installed or discovered interpreters: key, implementation, version, path and whether uv manages them |
| `uv.AvailablePythons` | The downloadable interpreter catalogue known to the installed uv build |
| `uv.Packages` | Package names and versions for the selected environment; pass its path explicitly |
| `uv.Tools` | Installed tool names, versions and exposed entrypoints |

`Info` returns a record; the other four return lists of records. `AvailablePythons` is not a list of installed interpreters and does not promise that every future Python release is known to an old uv binary. A missing `uv` executable is an error, not an empty inventory.

The operations mirror those boundaries: `uv.pythons` ensures or removes interpreters, `uv.venv` creates or removes environments, `uv.packages` manages libraries, and `uv.tools` manages isolated executables. `uv.tools_update_shell` exposes the tool-bin directory to future shells; `uv.tools_upgrade_all` requests an account-wide upgrade. The examples also use [apt](https://reemote.org/modules/apt/), [systemd](https://reemote.org/modules/systemd/) and [snap](https://reemote.org/modules/snap/) for bootstrap, and [files](https://reemote.org/modules/files/) for directories and content. `op()` supplies labels, privilege settings and family guards; tuples keep operation arguments hashable and stable between preview and apply.

## Keep the canonical writes, change the connection

The first SSH example repeats the two content writes under the reserved lab directory. A second apply sees the content left by the first and sends no write commands. This makes the persistent-state distinction visible before any package downloads are involved.

```python
# uv_hello.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the canonical pair of content writes on persistent Ubuntu SSH hosts.

Two ``files.install`` requests write a greeting and the host name into the
reserved lab directory at mode ``0644``, guarded ``when=is_ubuntu``. It is the
article's baseline single-stage deploy, run through the same preview-first
``execute`` the other stages share.

Run it with::

    uv run python examples/articles/uv/uv_hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import LAB, execute, is_ubuntu, load_inventory, parser


def deploy(host):
    yield op(files.install, name="Write a greeting",
             content="Hello from reemote!\n", dest=f"{LAB}/hello.txt",
             mode="0644", when=is_ubuntu)
    yield op(files.install, name="Record the host name",
             content=f"written on {host.name}\n", dest=f"{LAB}/host.txt",
             mode="0644", when=is_ubuntu)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), (("hello", deploy),),
                         apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

## Install uv before gathering uv facts

The bootstrap separates package installation, socket activation and uv installation. The apt stage asks for presence without refreshing the package index on every run. A freshly provisioned machine still needs usable repository metadata; repair an unavailable or stale mirror before retrying a failed package install.

```python
# uv_bootstrap.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install uv through Snap on systemd-based Ubuntu servers.

Three dependency-ordered stages bring up the tool: ``apt.packages`` installs
snapd and CA certificates, ``systemd.service`` enables and starts the snap
socket, then ``snap.package`` installs the classic uv snap. Each is
``sudo``/``when=is_ubuntu`` and runs through the stage-aware ``execute`` so a
preview stops at whichever stage still needs to change.

Run it with::

    uv run python examples/articles/uv/uv_bootstrap.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import apt, op, snap, systemd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import execute, is_ubuntu, load_inventory, parser


def install_snapd(host):
    yield op(apt.packages, name="Install snapd and CA certificates",
             packages=("snapd", "ca-certificates"), sudo=True, when=is_ubuntu)


def start_snapd(host):
    yield op(systemd.service, name="Enable the Snap socket",
             service="snapd.socket", running=True, enabled=True,
             sudo=True, when=is_ubuntu)


def deploy(host):
    yield op(snap.package, name="Install uv", packages=("astral-uv",),
             classic=True, sudo=True, when=is_ubuntu)


STAGES = (("snapd packages", install_snapd), ("snapd socket", start_snapd), ("uv", deploy))


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), STAGES, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

The [snap module](https://reemote.org/modules/snap/) ensures `astral-uv` is installed with classic confinement. That gives the tool access to ordinary user directories; it is not a sandbox for untrusted dependencies. The presence request is not an exact uv version pin, and Snap's own refresh policy remains in effect.

## Choose a managed Python

Now the deploy can ask uv which interpreters exist. The default request is `3.13`, with `managed=True` implicit. Any managed `3.13.x` satisfies it; a matching system interpreter alone does not. It does not replace `/usr/bin/python3` or select a new system-wide default.

```python
# uv_python.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure a managed Python 3.13; optionally select the newest catalogued patch.

After the bootstrap stages, one ``uv.pythons`` request ensures the managed
interpreter; ``--latest`` adds the latest flag to move to the newest catalogued
patch. Both are ``when=is_ubuntu`` and run through the stage-aware ``execute``
so the snap install converges before the Python read.

Run it with::

    uv run python examples/articles/uv/uv_python.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, uv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import PYTHON, execute, is_ubuntu, load_inventory, parser
from uv_bootstrap import STAGES as BOOTSTRAP


def deploy(host):
    yield op(uv.pythons, name="Ensure managed Python", versions=(PYTHON,),
             when=is_ubuntu)


def latest_python(host):
    yield op(uv.pythons, name="Ensure newest Python patch", versions=(PYTHON,),
             latest=True, when=is_ubuntu)


STAGES = (*BOOTSTRAP, ("Python", deploy))


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--latest", action="store_true", help="install the newest catalogued patch")
    args = cli.parse_args(argv)
    stages = (*BOOTSTRAP, ("Python", latest_python if args.latest else deploy))
    return await execute(load_inventory(args.inventory), stages, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

`--latest` changes the question from “is this series installed?” to “is the newest downloadable CPython patch in this catalogue installed?” Reemote resolves that patch before installing it. Once present, a repeated request converges until the catalogue changes. It does not automatically migrate existing virtual environments to that interpreter, and it does not remove older downloads.

For tighter release control, change the shared `PYTHON` constant from `3.13` to an exact patch version you have tested. `managed=False` lets system-discovered interpreters satisfy a presence check; it does not tell uv to install a distribution package. Interpreter removal uses `present=False`, but do not remove a managed Python while environments still depend on it. The tutorial's cleanup deliberately retains it.

## Give the application its own environment

The next script ensures the directory and creates a virtual environment at `/tmp/reemote-uv-article/venv`. The interpreter request and `--managed-python` make the intended source explicit. No shell activation is required, and no package is installed into Ubuntu's system Python.

```python
# uv_environment.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create a login-owned virtual environment without changing system Python.

It chains the Python-managed stages first, then ``files.directory`` creates the
``0700`` lab and ``uv.venv`` builds the application environment on the managed
interpreter with the managed-python flag -- a venv owned by the login, never a
system-Python change. Requests run through the stage-aware ``execute`` and are
``when=is_ubuntu``.

Run it with::

    uv run python examples/articles/uv/uv_environment.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op, uv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import (
    LAB,
    PYTHON,
    VENV,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)
from uv_python import STAGES as PYTHON_STAGES


def layout(host):
    yield op(files.directory, name="Create the uv lab", path=LAB,
             mode="0700", when=is_ubuntu)


def deploy(host):
    yield op(uv.venv, name="Create the application environment", path=VENV,
             python=PYTHON, extra_args="--managed-python", when=is_ubuntu)


STAGES = (*PYTHON_STAGES, ("lab directory", layout), ("virtual environment", deploy))


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), STAGES, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

`uv.venv` converges on **existence**, not on the interpreter or creation options. Changing `python`, `seed`, `site_packages` or `link_mode` does not rebuild an existing environment. Even `clear_existing=True` is a creation flag, not a forced-recreation request once the existence gate is satisfied. To change the runtime, create a new versioned environment and switch the application deliberately, or explicitly remove and recreate a disposable environment in separate stages.

The default environment has no pip seed; uv can manage its packages without installing pip into it. Keep system site-packages excluded unless sharing the OS environment is an intentional requirement.

## Install libraries into that environment

The shared package tuple contains `six==1.17.0` and `packaging==25.0`. These small examples keep the install easy to inspect. Pins make the requested direct versions explicit; they are not a complete transitive lock or a security-update policy.

```python
# uv_packages.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install pinned libraries; --requirements demonstrates an always-run file input.

Built on the environment stages, one ``uv.packages`` request installs the
pinned library tuple into the lab venv; with ``--requirements`` it instead
stages a requirements file and installs from it, showing the always-run file-
input form. Every request is ``when=is_ubuntu`` and previewed stage by stage by
``execute``.

Run it with::

    uv run python examples/articles/uv/uv_packages.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op, uv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import (
    PACKAGES,
    REQUIREMENTS,
    VENV,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)
from uv_environment import STAGES as ENVIRONMENT


def deploy(host):
    yield op(uv.packages, name="Install application libraries", packages=PACKAGES,
             venv=VENV, when=is_ubuntu)


def requirements_file(host):
    yield op(files.install, name="Stage requirements on the target",
             content="\n".join(PACKAGES) + "\n", dest=REQUIREMENTS,
             mode="0600", when=is_ubuntu)


def requirements_install(host):
    yield op(uv.packages, name="Install requirements", requirements=REQUIREMENTS,
             venv=VENV, when=is_ubuntu)


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--requirements", action="store_true", help="install from a remote requirements file")
    args = cli.parse_args(argv)
    tail = (("libraries", deploy),)
    if args.requirements:
        tail = (("requirements file", requirements_file), ("requirements", requirements_install))
    return await execute(load_inventory(args.inventory), (*ENVIRONMENT, *tail),
                         apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

The important argument is `venv=VENV`. It selects the same environment for both the `Packages` fact and the install commands. A controller-side activated environment does not activate anything on an SSH target. Leaving `venv` unspecified delegates selection to uv's environment discovery and may target a different environment or fail when no writable virtual environment exists.

Bare names ensure presence; exact `==` pins reconcile versions, and prefix pins such as `==1.17.*` accept a matching installed version. With `latest=True`, an installed **unpinned** package is offered to uv for upgrade on every run. A pin stays a pin. `present=False` removes matching packages; removal commands use bare distribution names. The tutorial uses exact pins and omits `latest` so the second deploy can report no change.

The `--requirements` variant first installs a requirements file **on the target**, then passes its remote path to `uv.packages`. It is not a local filename and not an inline file-content argument. The content write converges, but the requirements operation runs every time and reports changed even if uv has no packages to alter. It performs an install, not an exact sync that removes extras. Use this variant when re-evaluating a requirements file is the desired policy, not as evidence of a zero-command rerun.

## Keep CLI tools separate from application packages

A CLI tool belongs in a tool environment, not in the application environment merely because both happen to use Python. This example installs a pinned `pycowsay` tool for the SSH login:

```python
# uv_tools.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install one isolated CLI tool for the SSH login, not in the application venv.

Built on the Python stages, one ``uv.tools`` request installs the pinned tool
for the login on the managed interpreter with the managed-python flag -- an
isolated tool environment, deliberately not a package in the application venv.
Requests are ``when=is_ubuntu`` and previewed stage by stage.

Run it with::

    uv run python examples/articles/uv/uv_tools.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, uv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import PYTHON, TOOLS, execute, is_ubuntu, load_inventory, parser
from uv_python import STAGES as PYTHON_STAGES


def deploy(host):
    yield op(uv.tools, name="Install the lab CLI tool", tools=TOOLS,
             python=PYTHON, extra_args="--managed-python", when=is_ubuntu)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory),
                         (*PYTHON_STAGES, ("CLI tool", deploy)), apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

`uv.Tools` will show the tool and its entrypoint; `uv.Packages` scoped to the application will still show only that environment's libraries. `python` selects the interpreter on installation. `with_packages` can add plugin dependencies to the tool environment, but **changing only `python` or `with_packages` does not trigger reconciliation of an already-installed tool**: the current fact and convergence check track the tool's name and version. Plan an explicit reinstall when changing those environment choices.

`uv.tools(latest=True)` requests an upgrade of installed unpinned tools each time. Like the package operation, pinned tools converge on their requested version instead. Tool executables normally live outside a service manager's default path, so production services should use explicit executable paths rather than depend on an interactive shell configuration.

## Inspect the result with typed facts

I want a deploy to leave something I can ask questions about, not just a successful process exit. This script gathers all five uv facts and checks the tutorial's desired versions. It applies the bootstrap stages first, because every one of those facts shells out to `uv` and a missing executable fails the read itself rather than answering empty. Each fact fans out across the hosts; the script awaits one fact type at a time. It skips the package query when the application environment is absent, so inspection still works after cleanup while uv remains installed.

```python
# uv_inspect.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read all five uv facts; --check requires the Python, package and tool baseline.

It applies the idempotent bootstrap stages first (a missing uv binary makes the
gather itself fail, and a read-only script has no later stage to install it),
then gathers the uv Info, Pythons, AvailablePythons, Tools and Packages facts,
printing JSON. ``--check`` exits non-zero until the managed Python, pinned
packages and tool baseline are all present.

Run it with::

    uv run python examples/articles/uv/uv_inspect.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import Host, files, gather_fact, uv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import (
    PACKAGES,
    PYTHON,
    TOOLS,
    VENV,
    execute,
    load_inventory,
    parser,
)
from uv_bootstrap import STAGES as BOOTSTRAP

# All five uv facts below shell out to ``uv``, and the module reports a missing
# executable as an error rather than an empty answer, so on a host that never ran
# the bootstrap the *gather* is what fails -- a read-only script has no later
# stage to install the tool in. The article's own bootstrap stages are therefore
# applied here first, ahead of any read; each is idempotent, so a host that
# already carries uv plans no change and sends nothing.


async def collect(hosts):
    info = await gather_fact(hosts, uv.Info)
    pythons = await gather_fact(hosts, uv.Pythons)
    available = await gather_fact(hosts, uv.AvailablePythons)
    tools = await gather_fact(hosts, uv.Tools)
    present = await gather_fact(hosts, files.FileExists, f"{VENV}/bin/activate")
    environments = [host for host in hosts if present[host.name]]
    packages = await gather_fact(environments, uv.Packages, VENV)
    return {
        host.name: {
            "info": info[host.name], "pythons": pythons[host.name],
            "available_pythons": available[host.name], "tools": tools[host.name],
            "venv_present": present[host.name], "packages": packages.get(host.name, []),
        }
        for host in hosts
    }


def lab_is_ready(rows):
    for row in rows.values():
        if not row["info"]["version"] or not row["venv_present"]:
            return False
        if not any(p["managed"] and (p["version"] == PYTHON or p["version"].startswith(PYTHON + "."))
                   for p in row["pythons"]):
            return False
        for wanted, entries in ((PACKAGES, row["packages"]), (TOOLS, row["tools"])):
            installed = {entry["name"]: entry["version"] for entry in entries}
            if any(installed.get(name) != version for name, version in
                   (spec.split("==", 1) for spec in wanted)):
                return False
    return bool(rows)


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument("--check", action="store_true", help="fail when the lab is incomplete")
    args = cli.parse_args(argv)
    inventory = load_inventory(args.inventory)
    if not inventory:
        print("No Ubuntu hosts in the inventory; nothing to do.")
        return {}
    await execute(inventory, BOOTSTRAP, apply_changes=True)
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        rows = await collect(hosts)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    print(json.dumps(rows, indent=2))
    if args.check and not lab_is_ready(rows):
        raise SystemExit(1)
    return rows


if __name__ == "__main__":
    asyncio.run(main())
```

Run it whenever you like: the leading bootstrap pass means a host that never had uv installed is brought up first, and on a host that already carries it that pass plans no change and sends nothing. `--check` fails if the managed Python series, virtual environment, pinned packages or pinned tool are missing. The catalogue is printed for reference, not treated as proof of installation. Connection cleanup runs even when a fact fails. This is a state check, not an application health check: a service deployment would also execute its own smoke test and readiness probe.

## Make maintenance an explicit choice

Exposing tools to a login shell and upgrading every tool have a wider scope than configuring one application. Neither happens in the baseline scripts. The maintenance script requires exactly one action flag:

```python
# uv_maintenance.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Opt-in account-wide tool maintenance; neither action is part of the baseline.

The policy is only demanded by ``--apply``: a bare invocation previews both
account-wide actions, so a reader sees what each of the two would do rather than
the script picking a side of its own.

Run it with::

    uv run python examples/articles/uv/uv_maintenance.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, uv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import execute, is_ubuntu, load_inventory, parser
from uv_bootstrap import STAGES as BOOTSTRAP


def update_shell(host):
    yield op(uv.tools_update_shell, name="Expose uv tools in future shells", when=is_ubuntu)


def upgrade_tools(host):
    yield op(uv.tools_upgrade_all, name="Upgrade all account tools", when=is_ubuntu)


async def main(argv=None):
    cli = parser(__doc__)
    choice = cli.add_mutually_exclusive_group()
    choice.add_argument("--update-shell", action="store_true", help="may edit login shell configuration")
    choice.add_argument("--upgrade-all", action="store_true", help="affects EVERY uv tool owned by the login")
    args = cli.parse_args(argv)
    if args.apply and not (args.update_shell or args.upgrade_all):
        cli.error("--apply requires --update-shell or --upgrade-all; a preview shows both")
    if args.update_shell or args.upgrade_all:
        policies = (("maintenance", upgrade_tools if args.upgrade_all else update_shell),)
    else:
        policies = (("update shell", update_shell), ("upgrade all", upgrade_tools))
    return await execute(load_inventory(args.inventory), (*BOOTSTRAP, *policies),
                         apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

`--update-shell` may edit the login's shell configuration. The operation checks the current tool-bin path and existing configuration; a fresh non-login SSH session need not reflect the edited files. It does not rewrite a running process's environment, and an unsupported login shell is reported in the reason rather than magically configured. Use a supported shell and inspect the result before relying on bare executable names.

`--upgrade-all` affects **every uv-installed tool owned by the login**, not just `pycowsay`. It always reports a change because the operation delegates upgrade decisions to uv, whose saved tool constraints still apply. Preview it on a shared account; apply it only when that account-wide maintenance is intended. It is excluded from the convergence workflow below.

## Remove the tutorial state

The cleanup uninstalls only the reserved `pycowsay` tool, removes the application environment and removes the lab directory. It leads with the bootstrap stages, because the tool removal plans against `uv tool list`: on a host where uv was never installed that read exits 127 before anything could be removed, while the venv and lab-directory removals are guarded existence probes that would only report no change. On a host that already carries uv those three stages plan nothing, so the run is the removals alone. It still retains uv, managed interpreters and the download cache; inspect any failure rather than treating it as a successful cleanup.

```python
# uv_cleanup.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove the reserved lab and pycowsay tool; retain uv and managed interpreters.

It leads with the idempotent bootstrap stages (so the tool-removal read does
not fail with exit 127 on a host that never installed uv), then ``uv.tools``
removes the lab tool and ``uv.venv`` plus ``files.directory`` drop the lab
environment and reserved directory. uv itself and any managed interpreters are
deliberately retained, and every request is ``when=is_ubuntu``.

Run it with::

    uv run python examples/articles/uv/uv_cleanup.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op, uv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import LAB, VENV, execute, is_ubuntu, load_inventory, parser
from uv_bootstrap import STAGES as BOOTSTRAP

# Tearing the lab down still asks uv what it has: the tool removal plans against
# ``uv tool list``, so on a host that never ran the bootstrap that read exits 127
# before any removal is considered. (The venv and lab-directory removals are
# guarded existence probes, so they would only report no change.) The prerequisite
# therefore leads this script's own stages, the same way it leads ``uv_python.py``;
# all three are idempotent, so a converged host sends nothing and the removals run
# unchanged.


def remove_tool(host):
    yield op(uv.tools, name="Remove the lab CLI tool", tools=("pycowsay",),
             present=False, when=is_ubuntu)


def deploy(host):
    yield op(uv.venv, name="Remove the application environment", path=VENV,
             present=False, when=is_ubuntu)
    yield op(files.directory, name="Remove the reserved uv lab", path=LAB,
             present=False, when=is_ubuntu)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory),
                         (*BOOTSTRAP, ("lab tool", remove_tool), ("lab files", deploy)),
                         apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

A second cleanup sends no commands. An unrelated tool is not a removal target. The uv installation, managed interpreters and download cache remain, as do any shell changes you explicitly requested through maintenance. This is scoped teardown, not an attempt to restore every system package to its pre-tutorial state.

## Test the examples, then check convergence

The offline suite executes the article's canonical fence and every real-host script through persistent simulated hosts. It checks the embedded code against its source files, dependency ordering, family guards, non-mutating previews, two-pass convergence, explicit maintenance behaviour, missing-environment inspection and cleanup boundaries:

```bash
uv run pytest -q tests/articles/test_uv_article_examples.py
```

First preview a complete package setup. On a bare host this will stop at the first missing prerequisite; it cannot yet show the whole future deployment:

```bash
uv run python examples/articles/uv/uv_packages.py
```

Then run the progressive sequence against the persistent Ubuntu inventory. Each apply prints a preview for each stage before sending its commands:

<!-- initial-workflow -->

```bash
uv run python examples/articles/uv/uv_hello.py --apply
uv run python examples/articles/uv/uv_bootstrap.py --apply
uv run python examples/articles/uv/uv_python.py --apply
uv run python examples/articles/uv/uv_environment.py --apply
uv run python examples/articles/uv/uv_packages.py --apply
uv run python examples/articles/uv/uv_tools.py --apply
uv run python examples/articles/uv/uv_inspect.py --check
```

Repeat the same provisioning scripts. With unchanged host state and version requests, all their operations should now report no change and send no mutating commands:

<!-- converged-workflow -->

```bash
uv run python examples/articles/uv/uv_hello.py --apply
uv run python examples/articles/uv/uv_bootstrap.py --apply
uv run python examples/articles/uv/uv_python.py --apply
uv run python examples/articles/uv/uv_environment.py --apply
uv run python examples/articles/uv/uv_packages.py --apply
uv run python examples/articles/uv/uv_tools.py --apply
```

The alternative behaviours can be previewed separately. Add `--apply` only after choosing their wider or always-run policy:

<!-- optional-workflow -->

```bash
uv run python examples/articles/uv/uv_python.py --latest
uv run python examples/articles/uv/uv_packages.py --requirements
uv run python examples/articles/uv/uv_maintenance.py --update-shell
uv run python examples/articles/uv/uv_maintenance.py --upgrade-all
```

Finally remove the reserved state, repeat removal to prove it converges, and inspect without the baseline check:

<!-- cleanup-workflow -->

```bash
uv run python examples/articles/uv/uv_cleanup.py --apply
uv run python examples/articles/uv/uv_cleanup.py --apply
uv run python examples/articles/uv/uv_inspect.py
```

Live verification on the inventory's `ubuntu26`, `ubuntu24` and `ubuntu22` SSH hosts confirmed the baseline facts, a zero-command second apply and convergent cleanup. The requirements variant was applied twice and reported changed both times. Latest-Python and maintenance actions were previewed; account-wide upgrades and shell edits were not applied. Cleanup removed the lab environment and tool while retaining uv and managed Python.

## Implementation summary

The implementation keeps the control program ordinary Python and the remote work explicit. Five uv facts describe the installation, installed interpreters, downloadable interpreters, environment packages and isolated tools. Six operations manage presence, versions, environments and maintenance. Companion apt, systemd and snap operations bootstrap the executable; file operations own the tutorial directory and requirements text. All uv work uses the SSH login's identity, and all package operations name the application environment.

Convergence has a precise boundary: pinned package and tool requests, a Python-series presence request and an existing virtual environment can all settle to zero commands. Requirements-file installs and account-wide upgrades deliberately do not. Stages make dependencies real before facts query them, inspection verifies the intended state, and cleanup removes only the reserved tutorial resources. The [uv module reference](https://reemote.org/modules/uv/) supplies the remaining parameter details; the runnable files and their tests keep this article tied to the actual API.

## References

### uv module background

- [uv documentation](https://docs.astral.sh/uv/)
- [Installing and managing Python](https://docs.astral.sh/uv/guides/install-python/)
- [Python environments and explicit interpreter selection](https://docs.astral.sh/uv/pip/environments/)
- [Managing packages with the pip interface](https://docs.astral.sh/uv/pip/packages/)
- [Installing and upgrading tools](https://docs.astral.sh/uv/guides/tools/)
- [Projects and their environments](https://docs.astral.sh/uv/guides/projects/)
- [uv command reference](https://docs.astral.sh/uv/reference/cli/)

- Reemote documentation: <https://reemote.org/>
- Source: <https://github.com/kimjarvis/reemote/tree/main>
- Install: `pip install reemote` (Python 3.13+)
- License: EPL-2.0
- Discord: [https://discord.gg/de8MqzA3E](https://discord.gg/de8MqzA3E)
