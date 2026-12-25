# Manage Crontab on servers in Python

Crontab is the per-user table that tells the cron daemon which commands to run and when; system cron files under `/etc/cron.d` add an explicit user column for centrally managed jobs. Reemote is a pure-Python configuration-management library that manages those schedules as ordinary Python operations: it reads the current table, previews changes, applies only differences, and preserves unrelated entries. This article starts with the canonical Reemote quickstart, then builds persistent, real-host examples for creating, updating, inspecting, and removing cron jobs.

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

Unlike the throwaway-container quickstart, the migration examples below reuse the same Ubuntu, RedHat and Alpine hosts, so repeated runs demonstrate convergence against persistent host state.

## Crontab in brief

A standard user crontab line has five schedule fields followed by a command:

```text
minute hour day-of-month month day-of-week command
*      *    *            *      *          /usr/local/bin/task.sh
```

The fields accept wildcards, numbers, steps, ranges, and comma-separated lists. For example, `*/10 * * * *` runs every ten minutes, `0 2 * * *` runs at 02:00 daily, and `0,30 * * * 1-5` runs twice an hour on weekdays. Cron nicknames such as `@daily` and `@reboot` replace all five fields. System cron files use the same syntax but require a user between the schedule and command:

```text
0 2 * * * root /usr/local/bin/backup.sh
```

Cron does not provide an interactive login environment. Use absolute paths, redirect output when it matters, and make sure the cron daemon is installed and running. A job scheduled while the machine is off does not automatically catch up unless another scheduler provides that behavior.

The [crontab module](https://reemote.org/modules/crontab/) manages user tables and system cron files. A user-table request follows the connection identity and any privilege flags; a system-file request carries an explicit `user` argument. In both cases, `cron_name` writes a stable `# reemote-name=...` marker, so changing a command or schedule updates the named entry rather than creating a duplicate.

## Inventory for the crontab hosts

The examples use every SSH host in the repository's inventory, whatever its `family`. Save an equivalent inventory as `inventory.json`:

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
    "tags": ["ubuntu_host", "apt_package_manager"]
  }
]
```

Replace the address, user, and key path with your own. Verify the host key and populate `~/.ssh/known_hosts` rather than disabling host-key checking. Each login needs passwordless privilege escalation for the root-owned script/log and `/etc/cron.d` examples — `sudo` on Ubuntu and RedHat, `doas` on the sudo-less Alpine host — while the user-crontab examples run unprivileged as that same login. See the [SSH connector reference](https://reemote.org/connectors/ssh/) for connection options.

## Runnable examples for every inventory host

Clone the repository and edit its `inventory.json`, or replace that file with the inventory above:

```bash
git clone https://github.com/kimjarvis/reemote.git
cd reemote
```

The scripts under [`examples/articles/crontab/`](https://github.com/kimjarvis/reemote/tree/main/examples/articles/crontab/) load that inventory whole: every family takes part, and an inventory that happens to hold no hosts is a clean no-op rather than an error. Mutating scripts preview by default and require `--apply`.

The shared module [`crontab_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/crontab_article_common.py) provisions each family before any example reads or writes it. A `PROVISIONERS` table picks the cron provider per family — `cron` through `apt.packages` on Ubuntu, `cronie` through `dnf.packages` on RedHat, and the BusyBox `crontab` applet through `apk.packages` on Alpine — and installs it with that family's escalation tool. Provisioning installs the provider package only; it never starts, stops or swaps a cron daemon on the demo hosts. Everywhere else, an elevated request spells escalation as `**privilege_kwargs(host.family)`, which yields `sudo=True` on Ubuntu and RedHat and `doas=True` on Alpine, so the same deploy body works on all three. Because `family` is static inventory data, the plan and the apply see identical requests.

| Example | Article concept |
| --- | --- |
| [`stage_jobs.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/stage_jobs.py) | Install user scripts under `/tmp` and root-owned system script/log files |
| [`schedule.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/schedule.py) | Create recurring and multi-value schedules |
| [`special_time.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/special_time.py) | Use `@daily` and `@reboot` |
| [`seed_maintenance.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/seed_maintenance.py) | Create the original named job before updating it |
| [`update.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/update.py) | Update a named job in place |
| [`environment.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/environment.py) | Own a complete system cron file and its environment |
| [`system_cron.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/system_cron.py) | Add a keyed system job with an explicit user |
| [`inspect_crontab.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/inspect_crontab.py) | Gather structured user and system cron facts |
| [`remove.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/remove.py) | Remove the article's user jobs |
| [`remove_system.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/remove_system.py) | Remove the system job and dedicated file |

## Stage the scripts first

The user jobs below write timestamps to files under `/tmp/reemote-crontab-article`; they do not delete logs, modify backups, or require production credentials. The root system job is deliberately kept out of `/tmp`: its script lives in the root-owned `/usr/local/sbin/reemote-crontab-article` directory, and its log lives at `/var/log/reemote-crontab-article-system-backup.log`. The staging example creates the directory and log with elevated `root:root` ownership, and installs the root script with the family's escalation flag, `user="root"`, and `group="root"`. User jobs and the root system job use separate scripts and log files so ownership cannot prevent either identity from appending. Install everything before scheduling:

```python
# stage_jobs.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install harmless scripts used by the crontab article jobs.

This prerequisite example creates a root-owned script directory and installs
the ``record.sh``, ``backup.sh`` and ``startup.sh`` helpers plus a root-owned
``system_backup.sh`` and its log file. Each script only appends a timestamped
line to a log, so the article's cron entries run something harmless. It exports
``SYSTEM_COMMAND`` and the paths the system-cron examples import, and escalates
the root-owned writes with ``privilege_kwargs``.

Run it with::

    uv run python examples/articles/crontab/stage_jobs.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, files, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crontab_article_common import (
    INVENTORY,
    execute,
    parse_apply_flag,
    privilege_kwargs,
)

__all__ = [
    "ARTICLE_DIR",
    "INVENTORY",
    "ROOT_DIR",
    "ROOT_LOG_PATH",
    "ROOT_SCRIPT_PATH",
    "SCRIPTS",
    "SYSTEM_COMMAND",
    "SYSTEM_SCRIPT",
    "deploy",
    "main",
]

ARTICLE_DIR = "/tmp/reemote-crontab-article"
ROOT_DIR = "/usr/local/sbin/reemote-crontab-article"
ROOT_SCRIPT_PATH = f"{ROOT_DIR}/system_backup.sh"
ROOT_LOG_PATH = "/var/log/reemote-crontab-article-system-backup.log"
SYSTEM_COMMAND = f"{ROOT_SCRIPT_PATH} >> {ROOT_LOG_PATH} 2>&1"
SCRIPTS = {
    f"{ARTICLE_DIR}/record.sh": (
        "#!/bin/sh\n"
        "printf '%s %s\\n' \"$(date -u +%FT%TZ)\" \"$(hostname)\" "
        f">> {ARTICLE_DIR}/runs.log\n"
    ),
    f"{ARTICLE_DIR}/backup.sh": (
        "#!/bin/sh\n"
        "printf 'backup %s %s\\n' \"$(date -u +%FT%TZ)\" \"$(hostname)\" "
        f">> {ARTICLE_DIR}/backup.log\n"
    ),
    f"{ARTICLE_DIR}/startup.sh": (
        "#!/bin/sh\n"
        "printf 'startup %s %s\\n' \"$(date -u +%FT%TZ)\" \"$(hostname)\" "
        f">> {ARTICLE_DIR}/startup.log\n"
    ),
}
SYSTEM_SCRIPT = (
    "#!/bin/sh\n"
    "printf 'system backup %s %s\\n' \"$(date -u +%FT%TZ)\" \"$(hostname)\" "
    f">> {ROOT_LOG_PATH}\n"
)


def deploy(host: Host) -> Generator[OperationRequest]:
    become = privilege_kwargs(host.family)
    yield op(
        files.directory,
        name="Create root-owned system script directory",
        path=ROOT_DIR,
        user="root",
        group="root",
        mode="0755",
        **become,
    )
    for path, content in SCRIPTS.items():
        yield op(
            files.install,
            name=f"Install {path.rsplit('/', 1)[-1]}",
            content=content,
            dest=path,
            mode="0755",
        )
    yield op(
        files.install,
        name="Install root-owned system backup script",
        content=SYSTEM_SCRIPT,
        dest=ROOT_SCRIPT_PATH,
        mode="0755",
        user="root",
        group="root",
        **become,
    )
    yield op(
        files.file,
        name="Create root-owned system backup log",
        path=ROOT_LOG_PATH,
        user="root",
        group="root",
        mode="0644",
        **become,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
```

Run `uv run python examples/articles/crontab/stage_jobs.py`, review the plan, then repeat with `--apply`.

## Create recurring jobs

The recurring jobs are three requests in one deploy. The first runs every ten minutes, the second runs at 02:00, and the third uses tuples for comma-separated minute and weekday values:

```python
# schedule.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Schedule recurring jobs in the connected user's crontab.

Three ``crontab.crontab`` requests demonstrate the schedule vocabulary: a
``minute="*/10"`` step, a fixed ``hour=2, minute=0`` nightly job, and a weekday
job built from ``minute=(0, 30)`` and ``day_of_week=(1..5)`` tuples. Each is
keyed by ``cron_name`` so re-running updates the entry in place instead of
appending a duplicate.

Run it with::

    uv run python examples/articles/crontab/schedule.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, crontab, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crontab_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "deploy", "main"]


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        crontab.crontab,
        name="Record every ten minutes",
        command="/tmp/reemote-crontab-article/record.sh",
        cron_name="article-record",
        minute="*/10",
    )
    yield op(
        crontab.crontab,
        name="Nightly backup",
        command="/tmp/reemote-crontab-article/backup.sh",
        cron_name="article-backup",
        minute=0,
        hour=2,
    )
    yield op(
        crontab.crontab,
        name="Weekday maintenance",
        command="/tmp/reemote-crontab-article/record.sh",
        cron_name="article-weekday",
        minute=(0, 30),
        day_of_week=(1, 2, 3, 4, 5),
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
```

The resulting user-table lines are `*/10 * * * *`, `0 2 * * *`, and `0,30 * * * 1,2,3,4,5`. Each request reads the whole table and edits only its named entry. A second apply reads back the installed entries and reports no change.

## Use cron nicknames

Cron nicknames such as `@daily` and `@reboot` are passed as `special_time`. These replace the five schedule fields rather than combining with them:

```python
# special_time.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Use cron nicknames for daily and reboot jobs.

Instead of a five-field schedule, these two ``crontab.crontab`` requests pass
``special_time="@daily"`` and ``special_time="@reboot"``. The nickname is the
whole timing expression, so the operation writes ``@daily`` / ``@reboot`` lines
keyed by ``cron_name`` and the job still converges idempotently on re-run.

Run it with::

    uv run python examples/articles/crontab/special_time.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, crontab, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crontab_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "deploy", "main"]


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        crontab.crontab,
        name="Daily record",
        command="/tmp/reemote-crontab-article/record.sh",
        cron_name="article-daily",
        special_time="@daily",
    )
    yield op(
        crontab.crontab,
        name="Startup record",
        command="/tmp/reemote-crontab-article/startup.sh",
        cron_name="article-startup",
        special_time="@reboot",
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
```

`@reboot` means the cron implementation runs the job when its daemon starts after boot; it is not a replacement for a service manager when the job must remain running.

## Seed the original named job

First create the original `article-maintenance` entry explicitly. The next example changes this entry in place rather than merely adding a differently scheduled job:

```python
# seed_maintenance.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Seed the original named job that update.py changes in place.

A single ``crontab.crontab`` request installs the ``article-maintenance`` job
at 03:00 running ``record.sh``. It exists only so ``update.py`` can be shown
rewriting the same ``cron_name`` to a new time and command -- proof that keying
by name updates rather than duplicates an entry.

Run it with::

    uv run python examples/articles/crontab/seed_maintenance.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, crontab, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crontab_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "deploy", "main"]


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        crontab.crontab,
        name="Original maintenance job",
        command="/tmp/reemote-crontab-article/record.sh",
        cron_name="article-maintenance",
        minute=0,
        hour=3,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
```

Run `uv run python examples/articles/crontab/seed_maintenance.py --apply` once. A second apply converges because the marker and schedule already match.

## Update a named job

Stable names are what make updates safe. After `seed_maintenance.py` creates `article-maintenance` with `record.sh` at 03:00, this request keeps the marker and replaces both the command and schedule with `backup.sh` at 04:15:

```python
# update.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Update a named job without creating a second entry.

A single ``crontab.crontab`` request reuses the ``article-maintenance`` name
seeded by ``seed_maintenance.py`` but points it at ``backup.sh`` at 04:15.
Because the entry is keyed by ``cron_name``, the operation rewrites the
existing line in place, and running it twice reports no change -- the
counterpart proof to the seed example.

Run it with::

    uv run python examples/articles/crontab/update.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, crontab, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crontab_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "deploy", "main"]


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        crontab.crontab,
        name="Updated maintenance job",
        command="/tmp/reemote-crontab-article/backup.sh",
        cron_name="article-maintenance",
        minute=15,
        hour=4,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
```

Without `cron_name`, identity follows the command, so changing the command would create a different entry. With the marker, Reemote finds the old line, replaces it, and leaves every unrelated entry untouched.

## Own a complete system cron file

A dedicated system cron file can carry environment settings such as `PATH` and `MAILTO`. Reemote's user-table operation preserves environment lines but does not manage them individually. For a file that Reemote owns completely, `files.install` is the direct route:

```python
# environment.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Own a dedicated system cron file containing environment settings and one job.

Rather than keying a single line, this example writes the whole
``/etc/cron.d/reemote-crontab-article`` file with one elevated
``files.install``: SHELL, PATH, an empty MAILTO and a ``reemote-name`` marker
line plus a root job at 45 minutes past the hour. Owning the file wholesale
makes the environment block itself idempotent, and ``privilege_kwargs`` picks
sudo or doas per host family.

Run it with::

    uv run python examples/articles/crontab/environment.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, files, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crontab_article_common import (
    INVENTORY,
    execute,
    parse_apply_flag,
    privilege_kwargs,
)
from stage_jobs import SYSTEM_COMMAND

__all__ = ["CRON_ENV", "CRON_PATH", "INVENTORY", "deploy", "main"]

CRON_PATH = "/etc/cron.d/reemote-crontab-article"
CRON_ENV = (
    "# Environment for the Reemote crontab article; this file is exclusively managed here.\n"
    "SHELL=/bin/sh\n"
    "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
    'MAILTO=""\n'
    "# reemote-name=article-whole-file-backup\n"
    f"0 45 * * * root {SYSTEM_COMMAND}\n"
)


def deploy(host: Host) -> Generator[OperationRequest]:
    become = privilege_kwargs(host.family)
    yield op(
        files.install,
        name="Install complete system cron file",
        content=CRON_ENV,
        dest=CRON_PATH,
        mode="0644",
        **become,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
```

The filename contains only letters and hyphens, as `/etc/cron.d` conventions recommend. `MAILTO=""` suppresses mail for this demonstration. The redirection captures both standard output and errors in the root-owned `/var/log` file. The command executes the root-owned script installed by `stage_jobs.py`, never a user-writable `/tmp` path. The elevated install creates the destination directory first, so a minimal image that ships no `/etc/cron.d` yet still converges. Because this operation owns the whole file, do not point it at `/etc/crontab` or a file that other tooling edits.

## Add a keyed system job

The alternative is `crontab.cron_file`, which reads one system file and changes one entry. This is useful when environment lines or other jobs already exist. The `user="root"` argument supplies the required system-cron user column; the escalation meta-parameter authorizes the root-owned file write — `sudo=True` on Ubuntu and RedHat, `doas=True` on Alpine:

```python
# system_cron.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage one keyed job in a root-owned system cron file.

Where ``schedule.py`` edits the user's crontab, this uses ``crontab.cron_file``
to manage a single entry inside ``/etc/cron.d/reemote-crontab-article``: a
root-owned job running the staged ``SYSTEM_COMMAND`` at 03:30, keyed by
``cron_name`` and elevated per family with ``privilege_kwargs``. The file's
presence and ownership are the operation's concern, not a separate
``files.install``.

Run it with::

    uv run python examples/articles/crontab/system_cron.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, crontab, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crontab_article_common import (
    INVENTORY,
    execute,
    parse_apply_flag,
    privilege_kwargs,
)
from stage_jobs import SYSTEM_COMMAND

__all__ = ["CRON_PATH", "INVENTORY", "deploy", "main"]

CRON_PATH = "/etc/cron.d/reemote-crontab-article"


def deploy(host: Host) -> Generator[OperationRequest]:
    become = privilege_kwargs(host.family)
    yield op(
        crontab.cron_file,
        name="Schedule root system job",
        path=CRON_PATH,
        command=SYSTEM_COMMAND,
        user="root",
        cron_name="article-system-backup",
        minute=30,
        hour=3,
        **become,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
```

`environment.py` and `system_cron.py` are alternative ownership models for the same dedicated file, not steps to run back-to-back: whole-file installation would discard a separately added entry. Run `remove_system.py` between switching models. When used with an existing environment, the keyed operation preserves those lines and adds `30 3 * * * root ...`.

## Inspect the result

`CrontabEntries` parses the connected user's table into dictionaries, including schedule fields, special times, environment assignments, and attached comments. `CronFileEntries` does the same for one system cron file and includes its `user` column. The read-only example provisions cron, then gathers both facts and closes its connections explicitly:

```python
# inspect_crontab.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read structured user-crontab and system-cron facts from real hosts.

No deploy is sent. After ``provision_cron`` it gathers the ``CrontabEntries``
fact for every host and the ``CronFileEntries`` fact for the article's
``/etc/cron.d`` file, printing each as JSON. Because a fact gather takes one
escalation spelling per host list, the elevated system-file read is issued once
per family group so sudo and doas hosts are each addressed correctly.

Run it with::

    uv run python examples/articles/crontab/inspect_crontab.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import CronFileEntries, CrontabEntries, Host, gather_fact

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crontab_article_common import INVENTORY, privilege_kwargs, provision_cron

__all__ = ["CRON_PATH", "INVENTORY", "main"]

CRON_PATH = "/etc/cron.d/reemote-crontab-article"


async def main() -> None:
    await provision_cron(INVENTORY)
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        user_tables = await gather_fact(hosts, CrontabEntries)
        # A fact gather takes one escalation spelling for its whole host list,
        # so the elevated system-file read is issued once per family group:
        # sudo on Ubuntu and RedHat, doas on the sudo-less Alpine host.
        groups: dict[str, list[Host]] = {}
        for host in hosts:
            groups.setdefault(host.family, []).append(host)
        system_files: dict[str, object] = {}
        for family, group in groups.items():
            system_files.update(
                await gather_fact(
                    group, CronFileEntries, CRON_PATH, **privilege_kwargs(family)
                )
            )
        for host in hosts:
            print(f"== {host.name}: user crontab ==")
            print(json.dumps(user_tables[host.name], indent=2))
            print(f"== {host.name}: /etc/cron.d/reemote-crontab-article ==")
            print(json.dumps(system_files[host.name], indent=2))
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
```

Run it with `uv run python examples/articles/crontab/inspect_crontab.py`. Unlike `run()`, `gather_fact()` does not own the hosts passed to it, which is why the `finally` block closes them. The unprivileged user-table read goes to every host in one call, while the elevated file read is issued once per family group, because a single gather carries one escalation spelling for its whole host list.

## Remove user jobs

Removal is `present=False`. Removing by the stable marker also removes its marker comment, even if the command has changed since the entry was created:

```python
# remove.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove named jobs from the connected user's crontab.

The deploy yields six ``crontab.crontab`` requests with ``present=False``, one
per article job name, so each entry is deleted by its ``cron_name`` without
matching unrelated lines. Jobs that are already absent plan no change, making
the removal safe to repeat, and it needs no elevation because it edits the
connected user's own crontab.

Run it with::

    uv run python examples/articles/crontab/remove.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, crontab, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crontab_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "deploy", "main"]


def deploy(host: Host) -> Generator[OperationRequest]:
    for name, command in (
        ("article-record", "/tmp/reemote-crontab-article/record.sh"),
        ("article-backup", "/tmp/reemote-crontab-article/backup.sh"),
        ("article-weekday", "/tmp/reemote-crontab-article/record.sh"),
        ("article-daily", "/tmp/reemote-crontab-article/record.sh"),
        ("article-startup", "/tmp/reemote-crontab-article/startup.sh"),
        ("article-maintenance", "/tmp/reemote-crontab-article/backup.sh"),
    ):
        yield op(
            crontab.crontab,
            name=f"Remove {name}",
            command=command,
            cron_name=name,
            present=False,
        )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
```

The loop is ordinary Python executed while building the deploy, so every yielded request remains explicit and deterministic. Already-absent entries report no change.

## Remove the system job and file

Removing the last entry from an otherwise empty system cron file also removes the file. This example first removes the keyed job and then explicitly removes the dedicated file, covering both the whole-file and keyed ownership models:

```python
# remove_system.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove the article's system job and its dedicated environment file.

Two elevated requests retire the system-cron state: a ``crontab.cron_file``
with ``present=False`` unkeys the root job from ``/etc/cron.d/reemote-crontab-
article``, then ``files.file`` with ``present=False`` deletes the file itself.
The shared ``SYSTEM_COMMAND`` and ``CRON_PATH`` are imported from the staging
examples so removal targets exactly what was written, escalated via
``privilege_kwargs``.

Run it with::

    uv run python examples/articles/crontab/remove_system.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, crontab, files, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crontab_article_common import (
    INVENTORY,
    execute,
    parse_apply_flag,
    privilege_kwargs,
)
from stage_jobs import SYSTEM_COMMAND
from system_cron import CRON_PATH

__all__ = ["CRON_PATH", "INVENTORY", "deploy", "main"]


def deploy(host: Host) -> Generator[OperationRequest]:
    become = privilege_kwargs(host.family)
    yield op(
        crontab.cron_file,
        name="Remove root system job",
        path=CRON_PATH,
        command=SYSTEM_COMMAND,
        user="root",
        cron_name="article-system-backup",
        present=False,
        **become,
    )
    yield op(
        files.file,
        name="Remove dedicated system cron environment",
        path=CRON_PATH,
        present=False,
        **become,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
```

If the file contains only environment lines and comments, the keyed removal leaves it in place; the following `files.file` request removes it. An already-absent file is also a no-op.

## Test the examples, then check convergence

The focused pytest suite imports every script, validates its inventory and requests, runs the canonical example against `SimulatedHost`, and applies the user and system cron examples twice. It also verifies root ownership for the system script, directory, and log; checks that root cron commands do not reference `/tmp`; proves that updates preserve unrelated lines; and confirms that the article's Python fences match the runnable files:

```bash
uv run pytest -q tests/articles/test_crontab_article_examples.py
```

For the real hosts, preview every script first, then apply the user-table examples in this order:

```bash
uv run python examples/articles/crontab/stage_jobs.py --apply
uv run python examples/articles/crontab/schedule.py --apply
uv run python examples/articles/crontab/special_time.py --apply
uv run python examples/articles/crontab/seed_maintenance.py --apply
uv run python examples/articles/crontab/update.py --apply
uv run python examples/articles/crontab/inspect_crontab.py
```

Before running the system-file examples or cleanup, repeat the user-table operations that should already be in their desired state:

```bash
# Every command below should report no changes.
uv run python examples/articles/crontab/schedule.py --apply
uv run python examples/articles/crontab/special_time.py --apply
uv run python examples/articles/crontab/update.py --apply
```

Do not rerun `seed_maintenance.py` during the convergence check: it deliberately restores the original 03:00 job that `update.py` replaces.

Next demonstrate both system-file ownership models. The first section owns the complete dedicated file, removes it, and then switches to the alternative keyed-entry model. The final repeated removals prove that absence is also idempotent:

```bash
# Option A: own the complete dedicated system cron file.
uv run python examples/articles/crontab/environment.py --apply
uv run python examples/articles/crontab/inspect_crontab.py
# Remove option A before demonstrating option B.
uv run python examples/articles/crontab/remove_system.py --apply
# Option B: manage one keyed entry in a system cron file.
uv run python examples/articles/crontab/system_cron.py --apply
uv run python examples/articles/crontab/inspect_crontab.py
# Prove the keyed system job is already in its desired state.
uv run python examples/articles/crontab/system_cron.py --apply
uv run python examples/articles/crontab/remove.py --apply
uv run python examples/articles/crontab/remove_system.py --apply
# Prove the user jobs and dedicated system file are already absent.
uv run python examples/articles/crontab/remove.py --apply
uv run python examples/articles/crontab/remove_system.py --apply
```

The scripts write only their own user `/tmp` logs, the root-owned script and log paths, named crontab entries, and the dedicated `/etc/cron.d/reemote-crontab-article` file. The temporary `/tmp` spools used internally by `files.install` are transfer staging only; no root cron job executes from them.

## Implementation summary

Reemote's crontab implementation combines whole-table facts with control-side keyed edits. The raw `Crontab` fact reads the invoking identity's complete table, while `CrontabEntries` exposes a structured view without issuing a second command. The user operation finds an entry by command or `# reemote-name=` marker, computes the desired whole-table text in Python, uploads it to a deterministic `/tmp` spool, and reinstalls it with `crontab`. Unrelated comments, environment lines, and entries round-trip unchanged.

System cron management follows the same spool-and-install pattern. `CronFile` and `CronFileEntries` read the complete file and its required user column; `cron_file` preserves unrelated content, installs a changed file as root with mode `0644`, and removes an otherwise empty file when its last entry is deleted. Both operations compare live state before yielding commands, so an entry already in its desired state produces no transfer or install.

The practical result is a workflow with no YAML or template files: Python yields named requests, the prepare phase previews real host state, and the apply phase changes only what differs. Stable cron names provide identity across command changes, privilege flags select the user table, and the explicit `user` column keeps system jobs unambiguous. The [module reference](https://reemote.org/modules/crontab/) contains the complete API, and the [examples index](https://reemote.org/examples/) describes the shared real-host execution contract.

## References

### Cron background

- [Crontab in Linux](https://aws.plainenglish.io/crontab-in-linux-a-complete-beginner-friendly-guide-178b13d16d30)
- [Crontab and Cron Jobs](https://blog.geekinstitute.org/2025/12/crontab-and-cron-jobs.html)
- [A Beginner's Guide to Crontab](https://medium.com/@sigmaworks/a-beginners-guide-to-crontab-81a01d75633f)

### Reemote

- Reemote documentation: <https://reemote.org/>
- Source: <https://github.com/kimjarvis/reemote/tree/main>
- Install: `pip install reemote` (Python 3.13+)
- License: EPL-2.0
- Discord: [https://discord.gg/de8MqzA3E](https://discord.gg/de8MqzA3E)
