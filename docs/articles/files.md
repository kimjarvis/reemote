# Managing files on servers with Python

Reemote is a pure-Python configuration-management library: an ordinary Python generator yields operations, typed facts read the target's state, and a [two-phase run](https://reemote.org/drivers/) prepares a plan before applying it. Its [files module](https://reemote.org/modules/files/) manages remote files, directories, links, contents, ownership and permissions over SSH or a container connection, without requiring Python on the managed host. This article starts with the canonical container quickstart, then builds a persistent file-management lab on the Ubuntu, RedHat and Alpine hosts: create a layout, transfer local content explicitly, make links, edit protected files, render Jinja2 locally, inspect the results and remove the lab.

<!-- canonical -->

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

Unlike the throwaway-container quickstart, the migration examples below reuse the same Ubuntu, RedHat and Alpine hosts, so repeated runs demonstrate convergence against persistent host state. The existing-container demonstration mentioned above belongs to the [Alpine walkthrough](https://reemote.org/articles/alpine/); this article uses SSH for that part of the workflow.

## Inventory for real hosts

The examples use real machines from the repository's SSH inventory, not an implicit localhost or a fresh container, and every family in that inventory takes part. Here is one entry per family, with host-key checking left enabled. Save an equivalent array as `inventory.json`:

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
    "host": "alpine322",
    "family": "Alpine",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.117",
      "username": "alpine",
      "key_path": "~/.ssh/id_ed25519"
    }
  }
]
```

Substitute your own address, login and key. Verify each host's fingerprint and populate `~/.ssh/known_hosts`; do not disable host-key checking to bypass a connection error. Each login needs passwordless privilege escalation for the protected-file examples (`sudo` on Ubuntu and RedHat, `doas` on the sudo-less Alpine host). The [SSH connector](https://reemote.org/connectors/ssh/) and [host reference](https://reemote.org/hosts/) describe connection and privilege settings. A root-owned file still needs an elevated write even when its parent directory is searchable by everyone.

The target needs SSH/SCP, a POSIX shell and ordinary Linux utilities such as `stat`, `chmod`, `chown`, `ln`, `sha1sum` and `sha256sum`. These examples install no packages, create no users and restart no services. They use existing `root:root` ownership. The operations send family-neutral POSIX shell text, and BusyBox on Alpine ships the same utilities, so no example needs a per-family command branch. The log under `/etc/reemote-files-article/logs` is deliberately inert lab data; an actual application's log normally belongs under `/var/log`.

Reserve **both** `/tmp/reemote-files-article` and `/etc/reemote-files-article` exclusively for this tutorial. The first belongs to the SSH login, the second to root. Do not point these scripts at existing application directories: the final cleanup removes both trees and everything inside them. Persistent hosts make convergence observable, although a reboot or temporary-file cleaner may remove the `/tmp` half.

## Runnable examples for the inventory hosts

Clone the repository, configure its `inventory.json`, and install the local rendering dependency on the control machine:

```bash
git clone https://github.com/kimjarvis/reemote.git
cd reemote
uv sync --extra templates
```

The scripts under [`examples/articles/files/`](https://github.com/kimjarvis/reemote/tree/main/examples/articles/files/) load the inventory whole: every family takes part, container connections are rejected for this lab, and `--inventory /path/to/inventory.json` is accepted. They do not depend on particular host names or inventory tags. Mutating scripts preview by default; `--apply` authorizes the write. The inspection script only reads facts. An inventory with no hosts prints a notice and makes no connections.

| Example | Article concept |
| --- | --- |
| [`files_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_hello.py) | Canonical content writes on persistent SSH hosts |
| [`files_layout.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_layout.py) | Directories, empty-file creation, ownership, permissions and optional touch |
| [`files_payload.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_payload.py) | Python local-file access, stable streams, protected installation and validation |
| [`files_links.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_links.py) | A Python loop over symlinks and a hard link |
| [`files_edits.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_edits.py) | One pure transform through `files.edit` and `files.transform` |
| [`files_templates.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_templates.py) | Local Jinja2 rendering, followed by a content install |
| [`files_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_inspect.py) | Presence, metadata, content, hashes and link facts |
| [`files_cleanup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_cleanup.py) | File, link and directory removal, confined to the lab |

The shared [`files_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_article_common.py) holds the paths, inventory loader, argument parser and preview/apply driver. It also holds the escalation choice: a `BECOME_METHODS` table names each family's tool (`sudo` for Ubuntu and RedHat, `doas` for the sudo-less Alpine host) and `privilege_kwargs(host.family)` turns it into the meta-parameters one `op()` call spreads. Because `family` is static inventory data, the prepare and apply phases build identical requests for every host. Keep the module beside the scripts when copying them. The payload and template scripts also need the accompanying [`assets/`](https://github.com/kimjarvis/reemote/tree/main/examples/articles/files/assets/) directory. Paths to local assets are resolved relative to the script, not the current working directory.

## From a file task to a file operation

I find it useful to separate three questions before writing any deploy: should the path exist, what bytes should it hold, and who should be allowed to use it? Those are separate operations in Reemote, not different interpretations of one `state` parameter.

| Intent | Reemote operation | Important distinction |
| --- | --- | --- |
| Ensure or remove a directory | `files.directory` | `present=False` removes the whole tree |
| Ensure or remove a regular file; converge metadata | `files.file` | Creates a missing empty file; preserves existing content |
| Refresh timestamps deliberately | `files.file` with `touch=True` | Reports a change on every apply |
| Ensure or remove a symbolic or hard link | `files.link` | `target` is the remote target; `symbolic=False` selects a hard link |
| Upload to a login-writable destination | `files.put` | Accepts a seekable stream, not a local filename |
| Retrieve remote content | `files.get` | Writes to a caller-owned seekable stream, not a local destination filename |
| Install complete text or binary content | `files.install` | Accepts `str` or `bytes`; stages a transfer before the final write |
| Edit an existing text document | `files.edit` / `files.transform` | Direct upload versus spool-and-install |
| Copy or move within the target | `files.copy` / `files.move` | Both paths are remote, not controller-side paths |

Other specialised operations include `files.ini_option` for an INI setting, `files.htpasswd` for password-file entries, `files.flags` for Linux file attributes, and `files.download_url` and `files.unarchive` for downloaded content and archives. The [module reference](https://reemote.org/modules/files/) gives their schemas. SELinux policy belongs to the separate [selinux module](https://reemote.org/modules/selinux/); Ansible's `setype`, `seuser` and similar parameters are not interchangeable keywords on a Reemote file request.

An Ansible `owner` becomes Reemote's `user`, `state: absent` becomes `present=False`, and Ansible's `become` becomes an escalation meta-parameter on the requests that write a root-owned path: `sudo` on Ubuntu and RedHat, `doas` on Alpine. Do not pass Ansible parameter names through unchanged. `op()` supplies request metadata such as `name`, `sudo` and `when`; the selected operation supplies the filesystem behaviour. A Python loop replaces a task loop. A module-level predicate passed as `when` narrows a request to part of a fleet, which is what an Ansible `when: ansible_os_family == "Debian"` clause becomes; nothing in this lab needs one, because the file operations are family-neutral and only the escalation tool differs.

## Start with two content writes

The SSH version keeps the quickstart's greeting and host-name content, with destinations inside the lab so cleanup cannot remove another article's files. The same two operations now read the state left by their previous run.

<!-- example:files_hello.py -->

```python
# files_hello.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the canonical pair on persistent SSH hosts of every family, inside the files lab.

Two ``files.install`` requests write a greeting and the host name into the
login-writable ``USER_DIR``. Because both land in a user-owned tree, neither
request elevates and none carries a family guard, so the same deploy runs
unchanged on Ubuntu, RedHat and Alpine hosts.

Run it with::

    uv run python examples/articles/files/files_hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from files_article_common import USER_DIR, execute, load_inventory, parser


def deploy(host):
    # Both writes land in the login-writable tree, so neither needs elevation
    # and no request carries a family guard: the same deploy runs everywhere.
    yield op(files.install, name="Write a greeting",
             content="Hello from reemote!\n", dest=f"{USER_DIR}/hello.txt",
             mode="0644")
    yield op(files.install, name="Record the host name",
             content=f"written on {host.name}\n", dest=f"{USER_DIR}/host.txt",
             mode="0644")


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

```bash
uv run python examples/articles/files/files_hello.py
uv run python examples/articles/files/files_hello.py --apply
uv run python examples/articles/files/files_hello.py --apply
```

On an empty lab the first apply writes both files; the second reports no change. The default preview connects and reads facts but transfers nothing and runs no mutating deploy commands. It is not an offline syntax check. The explicit preview and apply are separate `run()` calls, so the apply performs its own prepare phase against current state.

## Directories, empty files and permissions

The layout script creates a parent and its log directory, then ensures a log file exists. It does not install an empty string over the log, because that would erase existing log content. `files.file` creates an empty file only when absent and otherwise adjusts the requested metadata.

<!-- example:files_layout.py -->

```python
# files_layout.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create directories and a non-truncating log file; --touch refreshes its mtime.

``build_deploy`` ensures the root-owned lab directory and its ``logs``
subdirectory with ``files.directory`` and an ``files.file`` log (mode ``0640``)
that never truncates, optionally ``touch``-ing its timestamp on each apply. The
directories live under root, so every request elevates with
``privilege_kwargs(host.family)`` rather than a family test.

Run it with::

    uv run python examples/articles/files/files_layout.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from files_article_common import (
    LOG_FILE,
    ROOT_DIR,
    execute,
    load_inventory,
    parser,
    privilege_kwargs,
)


def build_deploy(*, touch=False):
    def deploy(host):
        # Both directories and the log live under root, so each request needs
        # elevation -- but not a family test: the tool comes from the host's
        # own family, sudo on Ubuntu and RedHat, doas on the sudo-less Alpine.
        become = privilege_kwargs(host.family)
        for path in (ROOT_DIR, f"{ROOT_DIR}/logs"):
            yield op(files.directory, name=f"Ensure directory {path}",
                     path=path, mode="0755", user="root", group="root",
                     **become)
        yield op(files.file, name="Ensure the lab log",
                 path=LOG_FILE, mode="0640", user="root", group="root",
                 touch=touch, **become)
    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--touch", action="store_true", help="refresh timestamps on every apply")
    args = cli.parse_args(argv)
    return await execute(load_inventory(args.inventory), build_deploy(touch=args.touch),
                         apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

Use quoted octal-digit modes: `"0755"` permits directory traversal, `"0640"` permits owner read/write and group read, and `"0600"` restricts a regular file to its owner. A log file is data, not an executable; it needs no execute bit. The named users and groups must already exist. An application service account would require provisioning through the [server module](https://reemote.org/modules/server/) before assigning ownership to it.

Unlike Ansible's `state: file`, Reemote's default `files.file(present=True)` also creates a missing file. Unlike Ansible's `state: touch`, that default does **not** update an existing file's timestamps. Ask for that separately:

```bash
uv run python examples/articles/files/files_layout.py --touch
uv run python examples/articles/files/files_layout.py --touch --apply
```

The second command touches the lab log on every apply. Keep `--touch` out of a convergence check. Fixed access/modification-time parameters from an Ansible task are not provided by this operation.

`files.directory` also accepts `recursive=True`, but it is not a recursive drift audit: the current implementation compares the base directory's metadata and only then emits recursive ownership or mode changes. A child with the wrong mode can therefore be missed when its parent already matches. For a managed set, yield explicit file and directory requests with their respective modes. Recursively applying `"0755"` to a mixed tree would make ordinary files executable; symbolically specified modes also re-run rather than comparing equal to the numeric fact.

## Local files belong to your Python program

**Ansible can resolve local files; Reemote's file operations cannot.** Ansible's `copy` action can interpret `src` as a controller-side filename, search role files, and transfer the result. Reemote has no equivalent local-file lookup or role-file search. In particular, `files.copy` copies on the remote machine, and `files.put(src="./worker.sh", ...)` is not its public API: `src` must be a seekable IO object.

That is an API boundary, not a sandbox around Python. Your control-side program can use `Path.read_text()`, `Path.read_bytes()`, `open()` or any other Python library. Read once before invoking the driver, then pass the resulting string or bytes to `files.install`, or a stable stream to `files.put`. In the other direction, `files.get` fills a stream you supply; your Python code chooses whether and where to save its contents locally. Reemote never chooses a local pathname for you.

The next script reads [`assets/worker.sh`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/assets/worker.sh). It contains only a greeting:

```sh
#!/bin/sh
printf '%s\n' 'Hello from the files lab'
```

It uploads the same content to a login-owned path and installs a protected copy. `sh -n` validates the staged shell syntax without executing the script. No daemon consumes or runs it.

<!-- example:files_payload.py -->

```python
# files_payload.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read a local asset with Python, then upload and install its frozen content.

The asset text is read controller-side into one ``io.BytesIO`` (created once,
not per iteration). ``files.directory`` and ``files.put`` upload it
unprivileged as the login user, while ``files.install`` converges the root-
owned script with ``validate="sh -n {spool}"`` and ``files.file`` fixes
ownership, both elevated with ``privilege_kwargs`` -- so only the protected
half escalates.

Run it with::

    uv run python examples/articles/files/files_payload.py
"""

import asyncio
import io
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from files_article_common import (
    SCRIPT_FILE,
    USER_DIR,
    execute,
    load_inventory,
    parser,
    privilege_kwargs,
)

ASSET = Path(__file__).resolve().parent / "assets/worker.sh"
DEFAULT_CONTENT = "#!/bin/sh\nprintf '%s\\n' 'Hello from the files lab'\n"


def build_deploy(content=DEFAULT_CONTENT):
    # This object is created once, not once per iteration of the deploy generator.
    source = io.BytesIO(content.encode("utf-8"))

    def deploy(host):
        # Only the protected half is elevated: the directory and the upload run
        # as the login user, while install converges the root-owned script with
        # the family's own escalation tool.
        become = privilege_kwargs(host.family)
        yield op(files.directory, name="Prepare the login-writable directory",
                 path=USER_DIR, mode="0755")
        yield op(files.put, name="Upload the in-memory stream",
                 src=source, dest=f"{USER_DIR}/worker.sh")
        yield op(files.install, name="Install the protected script",
                 content=content, dest=SCRIPT_FILE, mode="0755",
                 user="root", group="root", validate="sh -n {spool}",
                 **become)
        yield op(files.file, name="Converge script ownership and permissions",
                 path=SCRIPT_FILE, mode="0755", user="root", group="root",
                 **become)
    return deploy


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    content = ASSET.read_text(encoding="utf-8")
    deploy = build_deploy(content)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

The factory creates one `BytesIO` before the deploy generator runs. That stream's identity survives the prepare and apply phases; constructing a new stream inside the generator would make the requests differ. `files.put` rewinds the seekable source when reading it. The string handed to `files.install` compares by value and needs no stream at the call site. For a binary artifact, read bytes and pass those bytes as `content`; do not decode an executable or archive as UTF-8.

Reading local inputs once also freezes what was previewed. Reopening an asset, fetching changing network content or inserting the current time inside a repeatedly evaluated deploy makes its desired state unstable. When the source changes, start a new invocation and review its new preview.

## Why protected files need a spool

The SSH command channel and the file-transfer channel have different privileges. `sudo=True`, or `doas=True` on the sudo-less Alpine host, elevates shell commands; it does **not** turn the SSH/SCP login into root. A direct upload to a root-owned file is still refused even when an elevated fact could read it. Do not loosen `/etc` permissions to make a transfer work.

`files.install` bridges that boundary in one operation:

1. Read the current destination. Text uses `FileContents`; binary content uses a remote digest. Compare it with the desired content and stop without uploading when it already matches.
2. Create a destination-derived directory named `/tmp/reemote-install-<digest>` as the login user, then upload the desired bytes as its `content` file. The digest comes from the destination path, not the content. Different destinations get different staging names.
3. If `validate` is set, run it against the staged file. `{spool}` and `{dest}` are replaced with shell-quoted paths; do not add another layer of quoting around these placeholders. The validation command inherits the request's elevation. In the payload example it is `sudo sh -n <spool>` on Ubuntu and RedHat, `doas -n sh -n <spool>` on Alpine.
4. Run one elevated `sh -c` chain: create the destination's parent, copy the staged content into place, apply any requested ownership, apply the mode, then remove the staging directory. Ownership precedes permissions because changing an owner can clear set-ID bits.

This is why the apply log contains an unprefixed `scp <files install> -> ...` followed by the elevated validation and install lines, each carrying the family's own prefix (`sudo sh -n ...` and `sudo sh -c ...`, or `doas -n ...` around both on Alpine). Upload, validation and install are descriptors of **one** request. A hand-built upload followed by a separate `files.move` can fail during preparation because the move's source does not exist yet. The integrated operation can plan the entire write before uploading anything.

Validation happens only when content changes. A nonzero result prevents the final install and preserves the old destination. It is not a service restart, a full semantic validator for every format, or a transaction spanning the fleet. The final write uses `cp`, not an atomic rename; a failure during copying is not promised to roll back. A failed validation or install may leave the spool behind because normal cleanup belongs to the successful install step.

There is also a security boundary worth stating plainly. The staging name is predictable, and the transfer does not guarantee a private `0700` directory and `0600` spool. A final destination mode of `"0600"` does not protect earlier staging. Do not use this example as a secure-secret-delivery recipe on a host with untrusted local users, and do not run competing deployments to the same destination concurrently. These examples contain no secrets.

Finally, content convergence is not metadata convergence. `files.install` skips the entire install when bytes already match, even if the owner or mode drifted. That is why `files_payload.py` follows the content operation with `files.file`: the second request enforces ownership and permissions without rewriting correct content. The same pairing appears in the protected-edit and template examples.

## Links and ordinary Python loops

A symlink is a pathname pointing to another pathname; a hard link is another name for the same inode. Hard links to regular files must stay on the same filesystem. A symlink can cross filesystems and can dangle. Neither is a controller-side copy.

<!-- example:files_links.py -->

```python
# files_links.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create a pair of symlinks and a same-filesystem hard link in the lab.

``files.install`` stages the root-owned release file, then two ``files.link``
requests create the ``current``/``enabled`` symlinks and a third with
``symbolic=False`` makes a same-filesystem hard link. All of these paths sit
under root, so every request elevates with ``privilege_kwargs`` and none needs
a family guard.

Run it with::

    uv run python examples/articles/files/files_links.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from files_article_common import (
    HARD_LINK,
    LINKS,
    RELEASE_FILE,
    execute,
    load_inventory,
    parser,
    privilege_kwargs,
)


def deploy(host):
    # The release and its three link names all live under root, so every
    # request elevates -- with the tool this host's family actually ships.
    become = privilege_kwargs(host.family)
    yield op(files.install, name="Stage the lab release",
             content="release = 1\n", dest=RELEASE_FILE, mode="0644",
             user="root", group="root", **become)
    for path in LINKS:
        yield op(files.link, name=f"Link {path}", path=path, target=RELEASE_FILE,
                 user="root", group="root", **become)
    yield op(files.link, name="Hard-link the release", path=HARD_LINK,
             target=RELEASE_FILE, symbolic=False, **become)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

`path` names the link and `target` names the source on the remote host. The loop creates two symlinks to one lab release; the last request creates a hard link beside it. The script stages its own source, so it runs independently of the payload example. Repeating it preserves correct links. A matching target is not a guarantee that switching `symbolic` will convert an existing link's type; remove the old link explicitly when making that kind of migration.

Leave `force` at its default `False`. A regular file occupying a requested symlink path is a conflict to investigate, not permission to delete someone's configuration. Link ownership refers to the link itself; use a separate file request to manage its target. Do not pass a symlink to `files.file` expecting it to silently follow the link.

## Edit a document without owning every line

I use `files.install` when the deploy owns the whole document, and a transform when it owns only a setting within it. That distinction is about preserving other people's state, not about which text library happens to produce the result.

Both editors read the current remote text and call a Python function with `str | None`: `None` means absent, while `""` means an existing empty file. The function returns the complete desired text. `files.edit` uploads it directly to a login-writable destination. `files.transform` delegates the result to `files.install`, gaining its spool, optional validation, mode and ownership parameters, and elevated final write.

Here the same function manages one setting in two files:

<!-- example:files_edits.py -->

```python
# files_edits.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Apply one pure text transform through direct upload and protected install.

A shared ``ensure_workers`` transform sets a single ``workers = 4`` directive
and drops duplicates. ``files.directory`` and ``files.edit`` run unprivileged
on the login-owned config, while ``files.transform`` (spool-and-install) and
``files.file`` converge the root-owned config using ``privilege_kwargs``, so
one deploy exercises both the unprivileged and elevated write paths without a
family test.

Run it with::

    uv run python examples/articles/files/files_edits.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from files_article_common import (
    ROOT_CONFIG,
    USER_CONFIG,
    USER_DIR,
    execute,
    load_inventory,
    parser,
    privilege_kwargs,
)


def ensure_workers(current: str | None) -> str:
    """Set one active workers directive, remove duplicates, retain other lines."""
    result = []
    found = False
    for line in (current or "").splitlines():
        key, separator, _ = line.strip().partition("=")
        if separator and key.strip() == "workers":
            if not found:
                result.append("workers = 4")
                found = True
        else:
            result.append(line)
    if not found:
        result.append("workers = 4")
    return "\n".join(result) + "\n"


def deploy(host):
    # The two login-owned requests need no elevation at all; the two protected
    # ones elevate with the family's tool, so one deploy covers every host.
    become = privilege_kwargs(host.family)
    yield op(files.directory, name="Prepare the login-writable directory",
             path=USER_DIR, mode="0755")
    yield op(files.edit, name="Edit the login-owned configuration",
             path=USER_CONFIG, transform=ensure_workers)
    yield op(files.transform, name="Transform the protected configuration",
             path=ROOT_CONFIG, transform=ensure_workers, mode="0600",
             user="root", group="root", **become)
    yield op(files.file, name="Keep the protected configuration private",
             path=ROOT_CONFIG, mode="0600", user="root", group="root",
             **become)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

`ensure_workers` recognises an active `workers` key on the left of `=`, replaces its first occurrence, removes further active duplicates, and appends the setting when missing. It preserves unrelated lines, comments and blank lines, while normalising line endings and the final newline. A comment such as `# workers = 1` is retained as a comment, not treated as an active directive. This is a deliberately small flat-format editor, not a parser for arbitrary INI sections or shell syntax.

Three properties make the function suitable for a two-phase deploy:

- **Pure:** no writes, commands, clock reads, random values or mutable global state. Its output depends only on the input text.
- **Idempotent:** applying it to its own output changes nothing: `ensure_workers(ensure_workers(text)) == ensure_workers(text)`.
- **Stable:** the callable is defined at module level. A fresh lambda or nested callback created inside the deploy generator has a different identity on the next phase and can fail the determinism guard.

An Ansible `lineinfile`, `replace` or managed-block task can become such a function: parse the current text, change just the owned part, then return the full document. For INI settings, the specialised `files.ini_option` is also available. Do not seed the original content with an unconditional `files.install` immediately before every edit; that would reset the file on each run and manufacture changes forever. These transforms handle a missing file themselves.

The protected file is `root:root` mode `"0600"`. `FileContents` first tries the login's read, then retries with the host's available escalation tool when access or directory traversal is denied. That read privilege comes from host/inventory configuration, not from changing SCP's identity. With a working `sudo` or, on Alpine, a working `doas`, the second run can read the private file and correctly report no change. Do not interpret an inaccessible fact as proof that a privileged file does not exist; privilege failures need investigating.

The writable `client.conf` needs no elevation. Adding `sudo=True` to its `files.edit` request would not make that editor suitable for `server.conf`: the write is still a direct upload. Use `files.transform` for the protected file and keep its explicit metadata request to repair permission-only drift.

## Render Jinja2 locally, then install text

**Ansible has a template action; Reemote has no `files.template` operation.** Ansible itself renders Jinja2 on the controller, not on the managed host. Reemote leaves that controller-side rendering to your Python program: instantiate Jinja2, load a local template, supply the context, and pass the finished string to a content operation. No template engine or Python package is needed on the target.

For an independently installed controller environment, `uv pip install jinja2` supplies the renderer. The repository command shown earlier, `uv sync --extra templates`, also provides it. Jinja2 is your rendering layer, not a template filename understood by `files.install`.

The local [`assets/app.ini.j2`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/assets/app.ini.j2) uses variables and a loop:

```jinja
# Rendered locally; this file configures no running service.
[app]
label = {{ label }}
port = {{ port }}
{% for peer in peers %}peer_{{ loop.index }} = {{ peer }}
{% endfor %}
```

<!-- example:files_templates.py -->

```python
# files_templates.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Render a local Jinja2 template before Reemote previews or applies anything.

reemote has no template operation, so ``render_config`` renders ``app.ini.j2``
with a control-side Jinja2 ``Environment`` (``StrictUndefined``, no autoescape)
before the deploy. ``files.install`` writes the rendered content to the root-
owned ``TEMPLATE_FILE`` and ``files.file`` converges its metadata, both
elevated with ``privilege_kwargs`` while the rendered text itself is family-
independent.

Run it with::

    uv run python examples/articles/files/files_templates.py
"""

import asyncio
import sys
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from files_article_common import (
    TEMPLATE_FILE,
    execute,
    load_inventory,
    parser,
    privilege_kwargs,
)

ASSETS = Path(__file__).resolve().parent / "assets"


def render_config(*, label="files-lab", port=8080, peers=("127.0.0.1", "192.0.2.10")):
    environment = Environment(
        loader=FileSystemLoader(ASSETS), undefined=StrictUndefined,
        autoescape=False, keep_trailing_newline=True, trim_blocks=True,
    )
    template = environment.get_template("app.ini.j2")
    return template.render(label=label, port=port, peers=peers)


def build_deploy(content="[app]\nlabel = files-lab\n"):
    def deploy(host):
        # The rendered file is root-owned, so both requests elevate; the
        # rendered content itself is family-independent.
        become = privilege_kwargs(host.family)
        yield op(files.install, name="Install the locally rendered configuration",
                 content=content, dest=TEMPLATE_FILE, mode="0644",
                 user="root", group="root", **become)
        yield op(files.file, name="Converge rendered-file metadata",
                 path=TEMPLATE_FILE, mode="0644", user="root", group="root",
                 **become)
    return deploy


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    content = render_config()
    return await execute(load_inventory(args.inventory), build_deploy(content),
                         apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

`FileSystemLoader` resolves the template in the controller's asset directory. `StrictUndefined` makes a missing variable fail before any connection or write. `autoescape=False` is intentional for an INI-like document; HTML escaping would alter configuration values. It is not input validation: validate or encode untrusted values according to the destination format. `keep_trailing_newline` and `trim_blocks` make the output predictable.

The dictionary-like Jinja context stays outside `op()`. The request contains only the rendered, hashable string. `main()` renders once before the preview and reuses that result for apply. For a host-dependent template, gather the required facts first, freeze a per-host snapshot, render each document, and only then construct the deploy. Do not read changing live state or render a timestamp anew inside a request sequence. The [migration guide](https://reemote.org/migrating/) covers the larger orchestration pattern.

For a small document, an f-string or a pure Python renderer is often enough; the host-name greeting already demonstrates that. For a maintained template with loops and conditionals, using Jinja2 directly keeps those existing assets usable without adding a special remote operation.

## Inspect files with facts, not mutations

Checking whether a file exists should not create it or touch its timestamp. Reemote's facts separate that observation from the operation that would enforce presence.

| Fact | Answer |
| --- | --- |
| `FileExists` | Boolean presence probe; not a content or type audit |
| `File`, `Directory`, `Link`, `Socket` | Metadata for the expected kind, `None` when absent, `False` for the wrong kind |
| `FileContents` | Complete text, including the distinction between empty and absent |
| `FileLink` | A symlink's target path, or `None` |
| `SameFile` | Whether two paths identify the same inode |
| `RemoteFileSha1`, `Sha256File`, `Sha384File`, `Md5File` | A remote content digest; choose an appropriate algorithm for the purpose |
| `DirectoryEntries` | Immediate child names and types, not recursive |
| `FindFiles`, `FindDirectories`, `FindLinks`, `FindFilesInfo` | Recursive discovery, with metadata in the last case |
| `FindInFile`, `FindInFiles` | Matching text lines within remote files |
| `FileFlags` | Linux file attributes such as immutable or append-only flags |

The stat facts expose owner, group, mode, size and timestamps. Their mode is represented by octal-looking digits such as `600`, not Python's integer value for `0o600`. The SHA-1 comparison used internally for change detection is not a substitute for authenticating an untrusted download with a trusted checksum. Listings also have platform requirements: for example, `DirectoryEntries` uses GNU `find -printf`; do not assume every BusyBox or BSD host has the same surface.

The read-only script below gathers presence for all lab files and reports detailed facts about the protected configuration, script and links. Fact fan-out is concurrent across hosts, one awaited fact call at a time.

<!-- example:files_inspect.py -->

```python
# files_inspect.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read typed file facts; --check requires the lab files and protected-file policy.

Built with ``mutating=False``, ``collect`` gathers ``files.FileExists`` for
every managed path plus ``File``, ``FileContents``, ``Directory``,
``Sha256File``, ``FileLink`` and ``SameFile`` facts, printing the combined rows
as JSON. Protected paths are read unprivileged first and retried with the
host's own escalation tool, so a mixed-family fleet needs no branching;
``--check`` exits non-zero when the lab is incomplete.

Run it with::

    uv run python examples/articles/files/files_inspect.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import Host, files, gather_fact

sys.path.insert(0, str(Path(__file__).resolve().parent))
from files_article_common import (
    HARD_LINK,
    LINKS,
    MANAGED_FILES,
    RELEASE_FILE,
    ROOT_CONFIG,
    ROOT_DIR,
    SCRIPT_FILE,
    load_inventory,
    parser,
)


async def collect(hosts):
    # Every read is a fact: the protected paths are read unprivileged first and
    # retried with whatever escalation tool the host ships, so a mixed-family
    # fleet needs no per-host branching here.
    presence = {}
    for path in MANAGED_FILES:
        presence[path] = await gather_fact(hosts, files.FileExists, path)
    metadata = await gather_fact(hosts, files.File, ROOT_CONFIG)
    content = await gather_fact(hosts, files.FileContents, ROOT_CONFIG)
    directory = await gather_fact(hosts, files.Directory, ROOT_DIR)
    digest = await gather_fact(hosts, files.Sha256File, SCRIPT_FILE)
    targets = {}
    for path in LINKS:
        targets[path] = await gather_fact(hosts, files.FileLink, path)
    same = await gather_fact(hosts, files.SameFile, RELEASE_FILE, HARD_LINK)
    return {
        host.name: {
            "present": {path: values[host.name] for path, values in presence.items()},
            "metadata": metadata[host.name], "content": content[host.name],
            "directory": directory[host.name], "sha256": digest[host.name],
            "links": {path: values[host.name] for path, values in targets.items()},
            "same_inode": same[host.name],
        }
        for host in hosts
    }


def lab_is_ready(rows):
    for row in rows.values():
        metadata = row["metadata"]
        if not all(row["present"].values()) or not isinstance(metadata, dict):
            return False
        if (metadata["user"], metadata["group"], metadata["mode"]) != ("root", "root", 600):
            return False
        if "workers = 4" not in (row["content"] or "").splitlines():
            return False
        if not row["same_inode"] or not all(
            target == RELEASE_FILE for target in row["links"].values()
        ):
            return False
    return bool(rows)


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument("--check", action="store_true", help="fail when the lab is incomplete")
    args = cli.parse_args(argv)
    inventory = load_inventory(args.inventory)
    if not inventory:
        print("No hosts in the inventory; nothing to do.")
        return {}
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        rows = await collect(hosts)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    print(json.dumps(rows, indent=2, default=str))
    if args.check and not lab_is_ready(rows):
        raise SystemExit(1)
    return rows


if __name__ == "__main__":
    asyncio.run(main())
```

`gather_fact` returns a dictionary keyed by host name and does not close the hosts it receives. The `finally` block closes them even if a probe fails. `--check` exits nonzero if the lab is incomplete, the protected configuration lacks its required directive or `root:root` mode `0600`, or the links do not identify the release. It does not claim to validate every byte of every lab file. Without `--check`, absence is ordinary report data, which makes the script useful before setup and after cleanup too.

## Remove exactly the lab state

File absence, link absence and directory absence use different operations. Removing a symlink removes its name, not its target. Removing a directory removes everything below it. The following script demonstrates all three, but confines the recursive removal to the two reserved trees.

<!-- example:files_cleanup.py -->

```python
# files_cleanup.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove only this lab's two dedicated trees. Preview before using --apply.

The deploy tears down only the lab: ``files.link`` with ``present=False`` for
the two symlink names, ``files.file`` for the log, then ``files.directory`` for
``ROOT_DIR`` and ``USER_DIR``. Removal is the phase that always needs
elevation, so each request carries ``privilege_kwargs(host.family)`` and no
family guard, letting one deploy clean every host.

Run it with::

    uv run python examples/articles/files/files_cleanup.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from files_article_common import (
    LINKS,
    LOG_FILE,
    ROOT_DIR,
    USER_DIR,
    execute,
    load_inventory,
    parser,
    privilege_kwargs,
)


def deploy(host):
    # Removal is the one phase every request needs elevation for -- the lab
    # holds root-owned paths -- and each family is elevated with its own tool.
    become = privilege_kwargs(host.family)
    for path in LINKS:
        yield op(files.link, name=f"Remove lab link {path}",
                 path=path, present=False, **become)
    yield op(files.file, name="Remove the lab log",
             path=LOG_FILE, present=False, **become)
    for path in (ROOT_DIR, USER_DIR):
        yield op(files.directory, name=f"Remove lab tree {path}",
                 path=path, present=False, **become)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

There are no globs and no attempt to infer that unrelated files are obsolete. Review the preview before applying it, and never store unrelated data in either reserved tree. A second cleanup is a no-op. Removing a hard-link name leaves any other names for that inode intact; here both names belong to the same lab tree and are removed together.

## Run the progression and prove convergence

Every mutating example can start from an empty lab. Run their previews first. When the paths and hosts are correct, apply the sequence:

<!-- apply-workflow -->

```bash
uv run python examples/articles/files/files_hello.py --apply
uv run python examples/articles/files/files_layout.py --apply
uv run python examples/articles/files/files_payload.py --apply
uv run python examples/articles/files/files_links.py --apply
uv run python examples/articles/files/files_edits.py --apply
uv run python examples/articles/files/files_templates.py --apply
uv run python examples/articles/files/files_inspect.py --check
```

Repeat this exact sequence against the same hosts. The second pass should report no changed operations and send no mutating commands. File facts still run: convergence means no corrective writes, not no network traffic. `--touch` is intentionally excluded because refreshing a timestamp is not an idempotent desired state.

After inspecting the result, preview cleanup, apply it, repeat it and inspect absence:

<!-- cleanup-workflow -->

```bash
uv run python examples/articles/files/files_cleanup.py
uv run python examples/articles/files/files_cleanup.py --apply
uv run python examples/articles/files/files_cleanup.py --apply
uv run python examples/articles/files/files_inspect.py
```

The companion [`pytest suite`](https://github.com/kimjarvis/reemote/blob/main/tests/articles/test_files_article_examples.py) exercises the canonical fence and every SSH example without connecting to real hosts. It compares the article's scripts with their runnable files, tests previews and repeated applies against persistent simulated state, checks metadata repair and transform preservation, validates the Jinja output, covers inspection and cleanup, and checks failure paths. Run it with:

```bash
uv run pytest tests/articles/test_files_article_examples.py
```

The offline suite is not evidence that a particular live host is reachable or has the right privilege policy. The runnable SSH examples provide the corresponding real-host exercise, with read-back checks instead of relying only on a successful command exit.

This sequence was also verified live against `ubuntu24`, `alma10` and `alpine322` from the inventory above -- one host per family, with passwordless `sudo` on the first two and a sudo-less `doas` login on the third. Every setup script previewed and applied successfully; the repeated sequence produced zero changed operations, while each explicit `--touch` run changed the three lab logs. Inspection passed before cleanup, the second cleanup was a no-op, and final read-back confirmed that both lab trees and their staging directories were absent on every host.

## Implementation summary

The files module separates remote observation, desired state and transport. Facts read presence, metadata, text, hashes and links. Operations use those facts to yield only the necessary commands: directories and empty files, metadata corrections, link changes, content transfers or scoped removals. The driver preserves request ordering across hosts, and a second run observes the state left by the first.

Local filenames and templates stay with ordinary Python. A local read produces bytes or text; Jinja2 produces text; a pure transform produces text from a remote snapshot. `files.put` and `files.edit` send content directly as the login user. `files.install` and `files.transform` stage it through a spool, optionally validate it, and finish with an elevated write when requested. Pair content operations with `files.file` when metadata must converge independently. That is the practical migration: replace task-language glue with Python while keeping path ownership, permissions, validation and cleanup explicit.

## References

### Files module background

- [GNU Coreutils: file permissions](https://www.gnu.org/software/coreutils/manual/html_node/File-permissions.html)
- [GNU Coreutils: symbolic and hard links](https://www.gnu.org/software/coreutils/manual/html_node/ln-invocation.html)
- [GNU Coreutils: changing file timestamps](https://www.gnu.org/software/coreutils/manual/html_node/touch-invocation.html)
- [Python pathlib: local filesystem paths](https://docs.python.org/3/library/pathlib.html)
- [Python io: text and binary streams](https://docs.python.org/3/library/io.html)
- [Jinja: environment, loaders and undefined values](https://jinja.palletsprojects.com/en/stable/api/)

- Reemote documentation: <https://reemote.org/>
- Source: <https://github.com/kimjarvis/reemote/tree/main>
- Install: `pip install reemote` (Python 3.13+)
- License: EPL-2.0
- Discord: [https://discord.gg/de8MqzA3E](https://discord.gg/de8MqzA3E)
