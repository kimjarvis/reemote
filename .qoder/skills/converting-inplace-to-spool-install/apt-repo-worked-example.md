# Worked example: the `apt.repo` conversion

The reference conversion for the `converting-inplace-to-spool-install` skill.
Everything below is the code as shipped in
`src/reemote/modules/apt/apt.py`; use it as a template rather than re-deriving
the shapes.

## Before — in-place (pyinfra's form)

Two shell descriptors, one per direction, and a body that yielded exactly one:

```python
@dataclass(frozen=True)
class AptRepoAddCommand(Command):
    path: str
    line: str

    def shell(self) -> str:
        inner = f"echo {shlex.quote(self.line)} >> {shlex.quote(self.path)}"
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class AptRepoRemoveCommand(Command):
    path: str
    line: str

    def shell(self) -> str:
        pattern = _repo_line_pattern(self.line).replace("/", r"\/")
        return f"sed -i {shlex.quote(f'/{pattern}/d')} {shlex.quote(self.path)}"


# body tail
if present:
    if is_present:
        ctx.reason = f'apt repo "{src}" exists'
    else:
        ctx.changed = True
        ctx.reason = f'apt repo "{src}" missing, will be added to {path}'
        yield AptRepoAddCommand(path=path, line=src)
elif is_present:
    ctx.changed = True
    ctx.reason = f'apt repo "{src}" present, will be removed from {path}'
    yield AptRepoRemoveCommand(path=path, line=src)
else:
    ctx.reason = f'apt repo "{src}" does not exist'
```

What this could never do: append a line `AptSources` cannot parse without
duplicating it on the next run (the fact always reported it absent, so `echo >>`
fired again), and it rewrote `/etc/apt/sources.list` blind.

## After — spool-and-install

Shared pattern + per-dest spool + the two pure transforms:

```python
def _repo_line_pattern(line: str) -> str:
    escaped = re.sub(r"([\.\\\+\*\?\[\^\]\$\(\)\{\}\-])", r"\\\1", line)
    return f"^.*{escaped}.*$"


def _repo_spool_path(dest: str) -> str:
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-apt-repo-{digest}/repo"


def _add_repo_line(content: str | None, line: str) -> str:
    if not content:
        return f"{line}\n"
    regex = re.compile(_repo_line_pattern(line))
    if any(regex.match(row) for row in content.splitlines()):
        return content
    separator = "" if content.endswith("\n") else "\n"
    return f"{content}{separator}{line}\n"


def _remove_repo_line(content: str | None, line: str) -> str:
    if not content:
        return content or ""
    regex = re.compile(_repo_line_pattern(line))
    kept = [row for row in content.splitlines() if regex.match(row) is None]
    if not kept:
        return ""
    new = "\n".join(kept)
    if content.endswith("\n"):
        new += "\n"
    return new
```

The pair of descriptors (`_repo_line_pattern` survives because both transforms
share it — the sed script it once fed is gone, and the seam refreshes its parsed
store through `AptSources._parse_list_line` instead). `apt.repo` had the
dest-derived spool for the concrete reason that it edits several files; the
skill now makes the derivation the standing rule for every conversion, so a
single-file operation like `apk.repository` derives its spool name from
`ApkRepositories.PATH` too rather than reintroducing a constant:

```python
@dataclass(frozen=True)
class AptRepoUploadCommand(TransferCommand):
    content: str  # the whole transformed sources text
    dest: str  # spool path on the target host (inside a sha1-derived /tmp dir)

    def __str__(self) -> str:
        return f"scp <apt sources> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        # scp does not create parent directories and the spool lives inside a
        # sha1-derived /tmp directory, so mkdir -p it first (unprivileged).
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class AptRepoInstallCommand(Command):
    spool: str
    dest: str

    def shell(self) -> str:
        spool = shlex.quote(self.spool)
        # rm -rf the whole sha1-derived spool directory, not just the file.
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        dest = shlex.quote(self.dest)
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        inner = (
            f"mkdir -p {parent} && "
            f"cp {spool} {dest} && "
            f"chmod 0644 {dest} && rm -rf {spool_dir}"
        )
        return f"sh -c {shlex.quote(inner)}"
```

The body keeps the fact stage verbatim, then adds the content stage. Note the
`(current or "")` normalisation: `_remove_repo_line(None, ...)` answers `""`, so
an absent file must compare equal to it instead of spooling an empty write, and
`return` guards replace the old if/else so the two yields sit once at the end:

```python
if present:
    if is_present:
        ctx.reason = f'apt repo "{src}" exists'
        return
elif not is_present:
    ctx.reason = f'apt repo "{src}" does not exist'
    return

current = await ctx.facts.get(AptSourcesFile, path)
new = _add_repo_line(current, src) if present else _remove_repo_line(current, src)
if new == (current or ""):
    # The fact wanted an edit the file's own text says is unnecessary.
    ctx.reason = (
        f'apt repo "{src}" is already listed in {path}'
        if present
        else f'apt repo "{src}" is not configured in {path}'
    )
    return

ctx.changed = True
spool = _repo_spool_path(path)
ctx.reason = (
    f'apt repo "{src}" missing, will be added to {path}'
    if present
    else f'apt repo "{src}" present, will be removed from {path}'
)
yield AptRepoUploadCommand(content=new, dest=spool)
yield AptRepoInstallCommand(spool=spool, dest=path)
```

## The read-back fact it relies on

`AptSourcesFile` is the namespace's path-generic raw-content fact (the
`DnfRepoFile` pattern) and already existed for `apt.sources_file(present=False)`;
converting `apt.repo` needed no new fact, only a second reader — check for an
existing content fact before adding one.

```python
MARKER = "#reemote-sourcesfile"

@classmethod
def command(cls, path: str) -> str:
    quoted = shlex.quote(path)
    return f"test -e {quoted} && {{ printf '{cls.MARKER}\\n'; cat -- {quoted}; }}"

@classmethod
async def process(cls, host: Host, path: str) -> str | None:
    remote_files = getattr(host, "remote_files", None)
    if remote_files is not None:  # SimulatedHost seam, duck-typed
        data = remote_files.get(path)
        return data.decode("utf-8") if data is not None else None
    stdout = await host.run_shell(cls.command(path))
    prefix = f"{cls.MARKER}\n"
    if not stdout.startswith(prefix):
        return None
    return stdout[len(prefix) :]
```

## The SimulatedHost seam

Two arms replace the old pair:

```python
case AptRepoUploadCommand(content=content, dest=dest):
    self.put_file(io.BytesIO(content.encode()), dest)
case AptRepoInstallCommand(spool=spool, dest=dest):
    self.install_apt_repo_file(spool, dest)
```

One content-based mutator replaces `add_apt_repo_line`/`remove_apt_repo_line`; it
refreshes *every* store a fact consults for the path and recomputes the parsed
`apt_sources` entries from the file text, so a repeat install cannot duplicate an
entry:

```python
def install_apt_repo_file(self, spool: str, dest: str) -> None:
    data = self.remote_files.pop(spool, None)
    if data is None:
        return                      # install without its spool changes nothing
    previous = self.remote_files.get(dest)
    if previous is not None:
        stale = self._legacy_sources_entries(previous)
        self.apt_sources[:] = [s for s in self.apt_sources if s not in stale]
    self.remote_files[dest] = data
    self.existing_files.add(dest)
    self.file_stats[dest] = {"user": "root", "group": "root",
                             "mode": 644, "size": len(data)}
    for entry in self._legacy_sources_entries(data):
        if entry not in self.apt_sources:
            self.apt_sources.append(entry)
```

## Touchpoints the conversion actually touched

| File | Change |
| --- | --- |
| `src/reemote/modules/apt/apt.py` | transforms + spool helper, 2 descriptors replacing 2, body content stage, `#` comment block, `__all__` |
| `src/reemote/modules/apt/__init__.py` | import, `__all__`, module docstring |
| `src/reemote/__init__.py` | descriptor names only |
| `src/reemote/modules/apk/apk.py`, `server/server.py` | stale `apt.repo`-as-in-place cross-reference comments |
| `tests/simulated_host.py` | imports, seam-field comment, 2 arms, 2 mutators replacing 2, sibling docstring de-reference |
| `tests/modules/apt/test_apt.py` | imports, module docstring, the whole `apt.repo` block (24 tests) |
| `examples/modules/apt/apt_repo.py` | docstring paragraphs (the yielded requests themselves were unchanged) |
| `docs/modules/apt.md` | fact overview, operations overview, `AptSourcesFile` paragraph, `apt.repo` paragraph, Example sentence |
| `docs/examples/modules/apt.md` | the `apt_repo.py` narrative |
| `docs/modules/apk.md` | one sentence on why `apk.repository` stays in place now that `apt.repo` does not |

## Assertions worth copying

```python
# rendering: the transfer never elevates, the install renders sh -c itself
assert str(upload) == f"scp <apt sources> -> {REPO_SPOOL}"
assert install.shell() == f"sh -c {shlex.quote(REPO_INSTALL_INNER)}"
assert command_shell(upload, sudo=True) == f"scp <apt sources> -> {REPO_SPOOL}"

# determinism, with the space in the DIRECTORY so the assertion proves quoting
path = "/etc/apt/sources list.d/we ird.list"
inner = shlex.split(AptRepoInstallCommand(spool=_repo_spool_path(path), dest=path).shell())[2]
assert inner.startswith("mkdir -p '/etc/apt/sources list.d' && ")

# the emptied-file removal really is a write of empty content
assert entry.commands == (
    AptRepoUploadCommand(content="", dest=LISTS_SPOOL),
    AptRepoInstallCommand(spool=LISTS_SPOOL, dest=LISTS_PATH),
)

# the log line pair, one request, two privilege levels
assert f"    $ scp <apt sources> -> {REPO_SPOOL}" in log
assert f"    $ sudo {install.shell()}" in log
```
