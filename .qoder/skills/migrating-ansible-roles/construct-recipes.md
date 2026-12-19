# Construct recipes — the documented shape changes, in barrier form

A role body **can** observe facts and its own outcomes while it runs — that is
what the barrier model buys. Every recipe below moves a read that an Ansible play
took *between* steps into the deploy body as a **barrier** (`fact`, `act`,
`checkpoint`, `control`), freezes nothing at module level, and lets the wave loop
`run_waves` sequence it. This is the opposite of the barrier-free `run()` idiom
in `docs/migrating.md` (gather → snapshot → factory, two-deploy split): use that
guide for *what* a task maps to, and this file for the *role* shape.

The canonical models are the shipped roles: `src/reemote/roles/repo_epel.py`
(fact + control barriers, no handler), `src/reemote/roles/apache.py` (act + fact
+ checkpoint barriers, a handler, Jinja2), `src/reemote/roles/php.py`. Read the
relevant one before implementing a recipe.

Two rules recur:

- **A barrier must be yielded** and its result read from the `yield` expression
  (`x = yield fact(...)`). `yield` inside a generator expression is a
  `SyntaxError` (and so is `list.append(yield ...)`), so a loop of barriers is an
  explicit `for` (apache's certificate reads, D3).
- **A checkpoint closes the wave that just ended**, so it must immediately follow
  the stage it reports on.

## 1. Handlers (`notify:` + `handlers/main.yml`)

Model: `apache.py` (`configure` → `checkpoint` → `handler`).

Shape: **an in-stream checkpoint**, not a two-deploy split.

1. Give every notifying request a stable `name=`; collect the names
   (`notifying_names(plan)` returns the frozenset for this host's plan).
2. `yield from configure(plan)(host)` — the notifying stage.
3. `wave_report = yield checkpoint("configure done")` — closes the configure wave
   and hands back its `ApplyReport`, sliced to scope.
4. `notified = changed_hosts(wave_report, notifying_names(plan))`.
5. `yield from handler(plan, notified)(host)` — a sub-deploy that returns
   `service_handler(notified, (plan.service,), action=…)`.

Watch:
- The checkpoint **must immediately follow** `configure`; placed after the handler
  wave it reads the handler's entries and notifies nobody (design §4.3).
- A per-host body has exactly one verb (`restart_state`), so it yields one
  request — no `by_action` partition, no `compose` of several handler deploys
  (apache D7).
- `restarted`/`reloaded` act only on a *running* unit and keep the default
  `running=True`, which **starts a stopped unit** (faithful to Ansible's service
  module). `sleep=N` splits a restart into stop / `sleep N` / start.
- **A command/shell/script-bodied handler is an `act` barrier**, never
  `reload_handler`: the service-handler factories act only on a running unit, so
  on a stopped unit the verb is skipped and the unit is *started instead* — the
  handler's own command never runs (the NFS `reload nfs` = `command: exportfs -ra`
  counterexample). Read `changed_hosts` on the checkpoint, then
  `result = yield act(Shell, command=…, sudo=True)` on the notified host, check
  `result["exit_status"]` and raise on non-zero.
- `changed_when: false` ≈ omit the request's name from `notifying_names`.

## 2. `host_vars` / `group_vars` / role defaults

Model: `ApacheVars` / `EpelVars` + `resolve_vars`.

Shape: **a typed `<Role>Vars` model**, not `host.extra` spelunking.

1. Declare every `defaults/main.yml` knob as an **unprefixed** field on a frozen
   pydantic model (`ConfigDict(frozen=True, extra="forbid")`), sequences as
   `tuple[...]`, with a default. Add `@field_validator`s for the role's implicit
   gates (apache D8: enums as `Literal`, required `servername`/cert paths).
2. The example program resolves them: `resolve_vars(<Role>Vars, "<prefix>", inventory)` —
   precedence `model defaults < the entry's prefixed extra keys < overrides`.
   `group_vars` becomes per-host inventory extra keys (the inventory is the vars
   file); a value that must vary per host belongs there, not in `overrides`.
3. The body reads `hv = v.for_host(host)` and uses `hv.<field>`.

Watch: a variable that reaches `op()` must hash — declare sequences `tuple`, and
pydantic coerces a list from the inventory. A prefixed key naming no field raises
`RoleVarsError`; a bad value raises `ValidationError` — both before any host is
contacted. Carry an out-of-scope knob as an **inert** field rather than dropping
it, so an existing inventory still binds (apache D5: `enablerepo`, `ssl_no_log`);
pin in a test that setting it changes no request.

## 3. `include_vars` OS dispatch (`vars/RedHat.yml`, `ansible_os_family`)

Model: `apache.py` (frozen Debian constants + a family guard), `repo_epel.py`
(a `fact(LinuxDistribution)` barrier for the major version).

Two shapes:

- **Fixed single-OS target (the common case)**: freeze `vars/<OS>.yml` as module
  constants and guard the body — `if host.family != "Ubuntu": return
  <Role>Outputs(...)`. The dispatch disappears; an off-target host emits nothing
  (apache D1). Skip the fact entirely.
- **The version/major a URL or a table interpolates**: read it in-stream —
  `distro = yield fact(LinuxDistribution)`, then `major = distro["major"]`,
  `family = distro["family"]`. Verify the declared family matches the machine and
  raise on a mismatch (repo_epel). Select a frozen table by the probed value the
  way the role's `include_vars` does (apache picks `APACHE_24_VARS` vs
  `APACHE_22_VARS` from the `act` probe's version).

Watch: key on `family`, not `name`, for the coarse split; use `name`/`major` only
for finer ones. A fact barrier is a read — it runs on every pass (and a dry run
parks on it), so it must be side-effect-free.

## 4. Jinja2 templates (`template:`)

Model: `apache.py` (`render_vhosts`, `VHOSTS_TEMPLATE`), `php.py` (f-strings).

There is **no `files.template`** (a render context is unhashable). Shape:
**render control-side, inside the body**, from the vars plus whatever a barrier
returned.

1. Inline the role's `templates/*.j2` verbatim as a module constant (apache's
   `VHOSTS_TEMPLATE`), or read a custom controller-side path in the body (an
   ordinary Python read, not a `control` barrier — apache §3 costs no extra wave).
2. Gather any fact the template consumes **as a barrier**: `register: cert` +
   `cert.stat.exists` → `exists = yield fact(FileExists, path=CERT)`. When the
   path sits behind restricted permissions the unprivileged fact is blind — use
   an `act(Shell, command=f"test -e {shlex.quote(path)}", sudo=True)` probe
   instead (recipe 10).
3. Render with `reemote.roles._render`: `from reemote.roles._render import jinja2`
   (or `jinja2_environment()` for Ansible's whitespace defaults), imported
   **inside** the render function. A `to_nice_yaml`-heavy body uses `yaml` from
   the same seam. Freeze nothing at module level — the body renders per host from
   `hv` and the barrier results.
4. `yield op(files.install, content=rendered, dest=…, mode=…, sudo=True)`.

Watch:
- The renderer needs the `reemote[templates]` extra; a role that renders with
  plain f-strings (`php`) needs none. Importing `_render` at module scope or in
  `roles/__init__.py` would force the extra on every role — never do it.
- **Reproduce Ansible's environment**: `jinja2_environment()` sets
  `trim_blocks=True`, `lstrip_blocks=False`, `keep_trailing_newline=True`,
  `StrictUndefined`. Register the Ansible-only filters a template uses
  (`comment`, `bool`, `to_nice_yaml`) or parsing raises `TemplateAssertionError`.
- **`ansible_managed` carries a timestamp** in Ansible's default — porting it
  verbatim re-renders every run and re-fires the handler. Freeze it as a static
  context string (`"Ansible managed"`).
- **Single-variable native-type passthrough**: a template that is exactly
  `"{{ var }}"` resolves to the variable's native type (`0` stays `0`,
  `{{ x | default(500, true) }}` yields `500`). A dual-use variable that both
  gates (`when: x | bool`) and renders (`={{ x }}`) must keep its raw value for
  the render — derive a separate bool for the gate.
- A `0640` service-owned destination converges as-is (the read-back re-reads
  unreadable files elevated). The role's `assert:`/`fail:` variable gates become
  pydantic validation (recipe 2) or plain raises in the body; a type gate
  (`is mapping`) raises `TypeError` (ruff `TRY004`), which the example's `main()` maps.

## 5. `validate:` hooks on copy/template

Shape: `files.install(validate="nginx -t -c {spool}")` (also `files.transform`,
`files.download_url`). One request yields three commands: unprivileged scp to a
dest-derived `/tmp` spool → validator on the spool (inherits the request's
elevation) → elevated install. Fail-fast makes it atomic: a non-zero validator
exit raises `CommandError` **before** the install; dest keeps its old content.

Watch: validate `{spool}` (the staged bytes), not `{dest}` — `{spool}` is
Ansible's `%s`. Placeholders are shell-quoted; an empty template raises
`ValueError`.

## 6. `lineinfile` / `replace` / `blockinfile` (protected-file edits)

Model: `apache.py` (`lineinfile_transform` on `ports.conf`).

Shape: `files.transform(path=…, transform=fn, sudo=True)` — a **pure function**
`fn(current: str | None) -> str` mapping the whole current text (None = absent)
to the whole desired text; the operation reads `FileContents`, applies the
transform, and writes back via spool-and-install only when the result differs.

| Ansible | transform body |
| --- | --- |
| `lineinfile {line}` | append the line only when not already present |
| `lineinfile {regexp, line}` | rewrite matching lines; append when none matched |
| `lineinfile {regexp, state: absent}` | drop matching lines |
| `replace {regexp, replace}` | `re.sub(regexp, replace, current)` |
| `blockinfile {block, marker}` | a `block_transform` factory (`examples/modules/files/files_block.py`) |
| `create: yes` | free — `transform(None)` produces the creation content |
| `backup: yes` | dropped (a timestamped cp is non-deterministic) |

Three laws: **pure** (no IO/clock/random/globals), **fixpoint**
(`fn(fn(x)) == fn(x)` — assert it in the test), **stable object** (a module-level
function or a factory called once in the body). Body shape: `lines = (current or
"").splitlines()` → edit only owned lines → `"\n".join(lines) + "\n"`. Pair it
with a `files.file(mode=…)` request when the role also asserts a mode (install
idempotence is content-only). `files.edit` is the same contract but writes via
*unprivileged* scp — login-writable targets only. `/etc/hosts` has its own
operation: `server.etc_hosts`. One ini option in one section: `files.ini_option`
(repo_epel's `enabled` toggle).

## 7. `get_url` / `uri` (URL downloads and content-returning GETs)

Model: `repo_epel.py` (a `control(files.fetch_url, …)` barrier feeding a key
import), `examples/modules/files/files_download_url.py`.

- **A download to a host path**: `files.download_url(url=…, dest=…, mode=…,
  checksum="sha256:<hex>", sudo=True)`. The fetch is **control-side** (opposite
  of Ansible's on-target fetch); text or binary (a non-UTF-8 body installs the
  raw bytes, sha1-idempotent — give the dest a login-readable mode like `0755`).
  Pin `checksum` in production.
- **A content-returning GET whose body feeds a per-host decision** (a signing key
  whose URL comes from a fact): `text = yield control(files.fetch_url, url)`. The
  `control` barrier awaits the helper on the **controller** and sends the text
  back; build any `io.BytesIO` in the body (one pass, so a body-built stream is
  correct — hoisting it would share one consumed stream across hosts).
- **An inventory-wide fetch** (the same URL for every host): put it in an
  `async def` factory and `await` it once there, not a per-host `control` barrier
  (which would run once per host).

Watch: `files.fetch_url` is text-only (a binary body raises `ValueError` naming
`files.download_url`). A `.rpm`/`.deb` **to install as a package** is `dnf.rpm`/
`apt.deb`; a tarball **to extract** is `files.unarchive(src=<url>, dest=…,
creates=…)` (the `creates` gate is in-operation). `rpm_key` import is a separate
`dnf.key(src=io.BytesIO(...), keyid=…)` request — key *content*, never the
downloaded path; pin `keyid=` for idempotence. `dnf.repo`/`apt.deb`/`dnf.rpm`
reject URL `src` by design. On-target HTTP → an `act(Shell, …)` barrier. The
op-level POST/headers surface stays deliberately unimplemented.

## 8. Build-from-source roles (`git:` + `command:`/`shell:` compile)

Shape: **split declarative from imperative with an `act` barrier** between two
sub-deploys, all in one body:

1. `yield from clone(plan)(host)` — `git.repo(src=…, dest=…, branch=…)` or a
   tarball source via `files.unarchive(src=<url>, dest=…, creates=…)`, plus
   config not depending on the binary and any `files.directory` the install needs.
   An opt-in flag is a `<Role>Vars` field, so the branch is a plain `if hv.build`.
2. `result = yield act(Shell, command="cd … && ./configure … && make && make
   install", sudo=True)` — the compile, in-stream. Check `result["exit_status"]`
   yourself and raise; an action interprets nothing (`failed_when` is your code).
   A long build stages a script in step 1 and runs `act(Script, path=…)`.
3. `yield from install_built(plan)(host)` — `files.link` + config referencing the
   built binary; when the role installs the artifact under a new name (Ansible
   `copy: {remote_src: true, mode, owner}`), `files.copy(src=<built>, dest=…,
   mode=…, user=…, group=…, overwrite=True, sudo=True)`.

Watch: the `act` barrier closes a wave, so the build applied before step 3 is
pulled — `files.copy` validates `src` in the wave it runs, so it must follow the
build barrier, never share a wave with the clone. `op(Shell, …)` is refused and a
`gather_action` in the body raises `ActionInDeployError` — the `act` barrier is
the in-stream form. Keep clone/symlink/config as requests; only the compile is a
barrier.

## 9. `register` + `when` (a read that gates a later task)

Shape: **a barrier feeding an `if`** — the whole reason the wave model exists.

- `register: r` + `when: r.stat.exists` → `exists = yield fact(FileExists,
  path=…)`; `if exists: yield from ...`.
- `register: r` + `when: r.stdout | match(...)` → `result = yield act(Shell,
  command=…)`; parse `result["stdout"]`.
- `register: r` + `when: r.changed` (a task gated on another's change) →
  `changed_hosts(yield checkpoint("…"), {name})`, as in recipe 1.
- `set_fact` → a local in the body (`plan = configure_plan(hv, version, …)`),
  never mutable module state.

Watch: the barrier result is fresh per pass, so the gate re-evaluates honestly on
a rerun (a converged host reads "present" and queues nothing) — this is what makes
the second-pass no-op hold without a frozen snapshot.

## 10. `stat:` / `creates:` gates on privileged paths

`files.FileExists` is an **unprivileged** `test -e` — it cannot traverse a `0700`
root- or service-owned directory (a cluster data dir, state under `/root`), so it
reports *absent* even when the file exists and a `creates:`-style gate re-fires
the action every run. The two-tier elevated read-back that fixes content writes
does **not** apply — `FileExists` has no elevated fallback.

Shape: **an elevated `act` probe** —
`result = yield act(Shell, command=f"test -e {shlex.quote(path)}", sudo=True)`;
`initialized = result["exit_status"] == 0`. When the login user *can* traverse the
path, prefer the typed `fact(FileExists, path=…)` — cheap and direct. The probe
is a read, so it runs every pass (and a dry run parks on it) — keep it
side-effect-free. Offline, seed the exact rendered shell (`"sudo test -e <path>"`)
into `host.shell_results` and flip its `exit_status` between passes the way the
real action would create the file.

## 11. `state: latest` that converges (dnf)

`apt.packages(latest=True)` is fact-gated on `AptUpgradable` in-operation — pass
it directly, a converged host is a no-op. `dnf.packages(latest=True)` upgrades
every installed, unpinned name **without checking whether an upgrade exists** (no
upgradable fact ships), so it reports changed forever.

Shape for dnf: **an `act` probe barrier feeding the flag** —
`result = yield act(Shell, command="dnf check-update", sudo=True)` (a non-zero
exit, 100, means upgrades are pending; parse `result["stdout"]` for the names);
then `yield op(dnf.packages, packages=(pkg,), latest=pkg in pending, …)`. The
*flag* is derived from the barrier, so the request is honest. Record as a
deviation that the decision is frozen from the probe's answer this pass; a package
that becomes upgradable mid-run waits for the next run.

## 12. Several signing keys into one shared keyring

Model: `examples/modules/gpg/gpg_import_key.py`; repo_epel's single-key import.

Ansible: `get_url` each key, then `gpg --no-default-keyring --keyring
/usr/share/keyrings/vendor.gpg --import`, one task per key.
`gpg.import_key(src, keyid=…, dest=…)` reproduces this **directly**: `dest` names
the keyring file and the import is **additive** (keys already in the file stay).

Shape: **one import request per key, fingerprint-pinned.** Fetch each key's bytes
control-side — a per-host URL via a `control(files.fetch_url, url)` barrier (the
body then builds `io.BytesIO(text.encode())`), an inventory-wide URL in an
`async def` factory, or plain `urllib` in the body — keeping the bodies separate,
one per key. Then one request per key: `op(gpg.import_key, src=stream,
dest=KEYRING, keyid=FINGERPRINT, sudo=True)`. `keyid` makes it idempotent against
the `GpgKeyrings` entry scoped to `dest`.

Watch: `secret=True` cannot combine with `dest` (`ValueError`). Without `keyid`
the import always reports changed — pin every key the role pins; pinning an
otherwise-CURRENT key is a deliberate, documented deviation. Additive means an
operator-added key survives (unlike `gpg.key`, which installs a keyring file
wholesale). Offline, the `import_gpg_key` seam accumulates a content-hash stub
fingerprint, not the real one — seed the real fingerprints into `gpg_keyrings` or
pass 2 re-imports.

## 13. Partial-attribute reconciliation (Ansible adjusts only what's listed)

Many Ansible modules apply **only the attributes the task lists**
(`postgresql_user(role_attr_flags=CREATEDB)` leaves the other flags untouched).
reemote operations are declarative — `postgresql.role(...)` sends every non-`None`
flag, so passing only the listed one silently **resets the unlisted ones**.

Shape: **a `fact` barrier reads the catalog, the body fills the unlisted
attributes.** `catalog = yield fact(PostgresqlRoles, …)` (after the wave that
starts the service, so the catalog reflects the reconciled baseline); create pass
skips items already present; reconcile pass takes listed attributes from the task
and unlisted ones from the catalog (or a defaults map). Re-asserting what the
object already has is a fact-resolved no-op, so a converged host is quiet. Where
an attribute has a genuine leave-alone spelling (`bypassrls=None`), pass `None`.
Record the fill as a deviation; if no faithful composition exists at all, that is
a **new gap** — prove and file it per [gap-analysis.md](gap-analysis.md).

## 14. Service-owned `0640` config — the read-back is elevated

`files.install`/`transform`/`download_url` decide idempotence by reading the
destination back with `files.FileContents`. The read is **two-tier**: the first
`cat` rides unprivileged; when the login user cannot read the file (a `0640`/`0600`
config owned by a service account) it prints an `UNREADABLE` marker and `process`
re-reads **elevated** with `sudo` (run-as/password from the inventory `privilege`).
Content idempotence therefore holds for restrictive modes.

Shape: **write the file directly — no workaround.** `op(files.install, content=…,
dest=…, mode="0640", user="svc", group="svc", sudo=True)`. No group membership,
no earlier-wave ordering, no login-readable requirement. Idempotence is still
content-only (mode/owner drift → a paired `files.file`), and the elevated re-read
needs the inventory `privilege` to actually elevate. Offline,
`SimulatedHost.login_can_read(path)` models readability from the `file_stats` mode
plus `os_users` groups — seed both to exercise the fallback.

## General construct map (barrier form)

| Ansible construct | reemote role shape |
| --- | --- |
| `template` | render control-side in the body via `_render` + `files.install` (recipe 4); needs `reemote[templates]` |
| `to_nice_yaml` filter | `yaml.safe_dump(..., default_flow_style=False, allow_unicode=True, indent=4, sort_keys=True, width=80)` from `_render` (recipe 4) |
| `file mode=0640 owner=svc` | `files.install`/`transform` directly — the two-tier elevated read-back keeps content idempotence (recipe 14) |
| `unarchive` (extract) | `files.unarchive(src, dest, creates=…, checksum=…)` — URL fetched binary control-side, `creates` gated in-operation |
| `copy remote_src=yes` | `files.copy(src, dest, overwrite=True, mode=…, user=…, group=…)` — sha1-gated remote-to-remote parity; must follow the build barrier (recipe 8) |
| `apt state=latest` | `apt.packages(latest=True)` directly (fact-gated on `AptUpgradable`) |
| `yum state=latest` | `act(Shell, "dnf check-update")` probe feeding `dnf.packages(latest=pkg in pending)` (recipe 11) |
| `apt_repository update_cache=yes` | `apt.repo(update_cache=True)` — the refresh rides the op on a real change |
| `apt_repository state=absent` (global) | `apt.repo(present=False)` — provenance-driven global removal |
| `deb822_repository` | `apt.sources_file`; a URL `signed_by` is fetched + installed in-operation |
| `apt_key` loop into one `signed-by` keyring | per-key `gpg.import_key(dest=…, keyid=…)`, fetched via a `control` barrier (recipe 12) |
| `command:`/`shell:` + `register` | `result = yield act(Shell, command=…)`; read `result["exit_status"]`/`["stdout"]` (recipes 8, 9) |
| `stat:` + `register` | `exists = yield fact(FileExists, path=…)`; a privileged path → `act(Shell, "test -e", sudo=True)` (recipes 9, 10) |
| `command:` with `creates: <path>` | `fact(FileExists, path)` barrier gating the `act`/request; a privileged path uses recipe 10's probe |
| `command:` with `chdir: <dir>` | inline it: `act(Shell, command="cd <dir> && <command>")` |
| `uri` (content-returning GET) | per-host → `control(files.fetch_url, url)` barrier; inventory-wide → an `async def` factory (recipe 7) |
| `become: yes` | `sudo=True` on `op()` (run-as user/password from inventory `privilege`) |
| `become_user: other` | no per-request override — inventory `privilege.sudo_user` only; a different user needs a separate host/pass or a gap note |
| `loop` / `with_items` (scalars) | a `for` in the body over `hv.<tuple field>`, one `op()` per item |
| `with_items` (list of dicts) | a `tuple[NestedModel, ...]` vars field (apache `vhosts`), one `op()` per item — dicts are unhashable |
| `register: r` + `when: r.changed` | `changed_hosts(yield checkpoint("…"), {name})` (recipes 1, 9) |
| `set_fact` | a local in the body (`plan = configure_plan(...)`), never mutable module state |
| `when:` on static vars | a plain `if hv.<field>` in the body, or a `when=` module-level predicate on `op()` |
| OS-family dispatch | the body's opening `if host.family != "…": return …` (recipe 3) |
| `include_tasks` / `import_tasks` / roles | sub-deploy factories + `yield from`; a whole role via `yield from scoped("label", other(v))(host)` |
| role ordering / dependencies | `yield from` order in the body (repos before packages, install before the probe that reads it) |
| `notify:` handler | `checkpoint` → `changed_hosts` → handler sub-deploy (recipe 1) |
| `tags:` / `--tags` | inventory `tags` + a `when=` guard, or run a subset in the caller's program |
| group targeting (`hosts: webservers`) | inventory `tags` + the family/tag guard in the body |
| `serial: 1` (rolling batches) | no first-class analogue — the caller slices the inventory and runs `run_waves` per batch |
| `forks` (parallelism) | free — `run_waves` is concurrent across hosts, lockstep per wave |
| `--check` / check mode | `run_waves(..., dry=True)` — a **one-wave** preview that parks on the first barrier |
| `--diff` | `report.tree()` (waves, commands and reasons, not file diffs) |
| `changed_when: false` | omit the name from `notifying_names` (the report still records changed) |
| `failed_when` / `ignore_errors` | requests are fail-fast (`CommandError` aborts); an `act` barrier's `Result` is data — check `exit_status` and raise or tolerate in the body |
| `environment:` (task env) | actions take `env=` (`act(Shell, env=…)`); operations have no env parameter — bake values into content/args |
| `reboot` + wait | `yield act(Shell, command="reboot")` then `yield act(WaitForConnection, timeout=…)`, then the next stage |
| `wait_for: port=…` | `server.wait(port=…, timeout=…)` (an in-deploy request, polls the Port fact) |
| `wait_for_connection` | `act(WaitForConnection, …)` barrier |
| `pause` / `wait_for: timeout` | `await asyncio.sleep(...)` in an `async def` factory, or a `server.wait` request |
| `assert` | a plain `raise` in the body (a `ValueError`/`TypeError` the example's `main()` maps), or pydantic validation on the vars (recipe 2) |
| `debug: var=…` | the wave tree (`report.tree()`) already prints barrier outcomes and request reasons |
| `fetch` (remote→control) | `files.get(src=…, dest=<per-host IO sink>)` |
| `cron` | `crontab.crontab(command, present=…, cron_name=…, …schedule…)` — one entry keyed by command or a `# reemote-name=` marker |
| `block`/`rescue`/`always` | no analogue — try/except around `yield from` in the body, or in the caller's program; rescue logic is your code |
| vault-encrypted vars | decrypt control-side before building the inventory; never commit secrets |
