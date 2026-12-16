# Module examples: gpg

Scripts under `examples/modules/gpg/` — one per fact and one per operation of
the [`gpg`](../../modules/gpg.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The provisioning helper (`provision_gpg.py`) is not rendered here — it is the
standalone prerequisite and teardown program, not a per-fact demonstration. It
is run separately from the examples with a required inventory file
(`--inventory`, `-i`, help "inventory file", no default) and a required boolean
desired state (`--present`, `-p`): `--present True` (also `-p=True`) provisions
GnuPG, and `--present False` (also `-p=False`) uninstalls the package it
installed and returns the hosts to their previous state. Provisioning is one
idempotent package request per family: `gnupg` via `apt.packages` with
`sudo=True` on Ubuntu, `gnupg2` via `dnf.packages` with `sudo=True` on RedHat,
and `gnupg` via `apk.packages` with `doas=True` on Alpine. The Ubuntu and
RedHat demo images ship GnuPG as part of their base package-management
toolchain, so those requests no-op there; the Alpine demo base has no gpg at
all, so that is the family the helper really installs for. Deprovisioning
removes only that Alpine `gnupg` apk (`apk.packages` with `present=False` and
`doas=True`) and leaves Ubuntu and RedHat as found. The examples below assume
gpg is already present on their hosts and do not provision it themselves; they
only import utility functions such as `inventory_parser()` from the helper.
Each example removes the artifacts it creates in a `cleanup` deploy from a
`finally` (except `gpg_refresh_keys.py`, which creates no example artifacts and
therefore has no cleanup deploy).

Every example reads the inventory file named by `--inventory` (for example
`--inventory inventory.json`) and validates it up front with
`validate_inventory`; the dry-then-apply operation scripts also take
`-c`/`--check` ("Check, dry run"), which stops after the prepare-phase plan and
makes no host changes. No gpg example carries a `when` guard: every deploy and
every gather runs on all three families the shared `inventory.json` holds —
Alpine, Ubuntu and RedHat. Two per-family differences are handled inside the
scripts and by where operations act. The escalator is read from the host's
static `family` (`sudo=not doas, doas=doas`), because the Alpine demo hosts
ship no `sudo` binary and elevate through passwordless `doas -n`. And the
keychain facts read the *login user's* keychain with an unprivileged
`host.run_shell`, so keychain operations and `/tmp` writes stay unprivileged and
align their idempotence probes and cleanup with what the facts read; only the
file paths under `/etc/apt/keyrings/` in `gpg_key.py` and `gpg_dearmor.py` are
elevated. Transfers (`files.put` and the spool uploads inside `gpg.key` and
`gpg.import_key`) stay unprivileged regardless.

The key-stream examples embed the **real** Docker CE release signing key for
CentOS/rpm (fingerprint `060A61C51B558A7F742B77AAC52FEB6B621E9F35`) as a
module-level `io.BytesIO` constant, so the dearmor, import, export and delete
examples have valid material to work with and the same object is compared by
identity across the prepare and apply phases.

The read-only fact-gathering examples (`gpg_gpg_key.py` reading `GpgKey`,
`gpg_gpg_key_details.py` reading `GpgKeyDetails`, `gpg_gpg_keyrings.py` reading
`GpgKeyrings`, `gpg_gpg_keys.py` reading `GpgKeys`, `gpg_gpg_secret_keys.py`
reading `GpgSecretKeys`, `gpg_gpg_trust.py` reading `GpgTrust`, and
`gpg_gpg_verify.py` reading `GpgVerify`, each over `gather_fact`) are not
rendered here — they read a single fact, and the facts themselves are
documented on the [`gpg` module page](../../modules/gpg.md). Every one takes
the required `--inventory` argument. They fan out over the whole inventory and
print each host's result as JSON. `gpg_gpg_key.py` reads a target key file path
(a missing or unreadable file reads as `[]`);
`gpg_gpg_keys.py` and `gpg_gpg_secret_keys.py` gather both the default login
keychain and an explicit `/dev/null` keyring (exercising the `--keyring
<path> --no-default-keyring` command branch without leaving a file behind);
`gpg_gpg_keyrings.py` gathers both a list of APT keyring directories and a
single directory string (the fact's two `directories` forms);
`gpg_gpg_key_details.py` inspects the embedded key's full fingerprint (the demo
login keychain is empty, so the answer prints as JSON `null`);
`gpg_gpg_trust.py` prints the login user's ownertrust assignments; and
`gpg_gpg_verify.py` gathers both a detached `(SIGNATURE, FILE)` pair and the
`SIGNATURE`-only attached/cleartext branch (neither path exists on the demo
hosts, so both read as `{"valid": False, "status": "error"}`).

## Installing a keyring from a key stream

The key operation: `gpg.key` spools a controller-side key stream over scp
and installs it as a keyring file at `dest` — dearmored on the target when the
content is ASCII-armored, copied verbatim when `dearmor=False` or the content
is binary — idempotent on the destination's existence without a `keyid`, or on
the destination's `GpgKeyrings` entry when a `keyid` is supplied. With
`present=False` and no `keyid` it removes the whole file; with `present=False`
plus `keyid` (and `dest` or `working_dirs`) it prunes just the matching key and
removes the file once empty. The script covers every install and removal path:
two no-`keyid` installs of the embedded armored stream to
`/etc/apt/keyrings/reemote-demo.gpg` (the first installs and dearmors, the
second is a no-op); a `keyid` install there that is a no-op against the fresh
`GpgKeyrings` entry; a `keyid` install into
`/tmp/reemote-gpg-demo-keyrings/vendor.gpg` twice (installs from an absent
keyring, then no-op); a `keyid` install into
`/tmp/reemote-gpg-demo-keyrings/selective.gpg`, followed by selective removal
with `dest` and `keyid` twice (deletes the Docker key by fingerprint and prunes
the now-empty file, then no-op); selective removal with `keyid` and
`working_dirs=(KEYRING_DIR,)` twice (scans the staged `/tmp` directory,
deletes the key from `vendor.gpg` and prunes the file, then no-op); an armored
verbatim
`dearmor=False` install to `/tmp/reemote-demo-armored.asc` twice; and a
whole-file `present=False` removal of that file twice. The `/etc` requests
carry `sudo=not doas, doas=doas` (the install's `sh -c` creates the
destination's parent directory itself, so the APT-flavored path works on every
family once elevated); the `/tmp` keyrings are login-owned and stay
unprivileged, as does the spool transfer. The `cleanup` deploy removes the
`/etc` keyring (elevated), the verbatim `/tmp` file and the staged keyring
directory recursively.

::: gpg_key
    options:
      members: []

## Dearmoring a key file on the target

The dearmor operation: `gpg.dearmor` converts an armored key file already
on the target host to binary keyring form — both `src` and `dest` are
remote paths, no bytes move over the connection. Like the baseline's
`gpg.dearmor` it is deliberately stateless: every run converts and
reports a change. The deploy uploads the embedded **real** armored key to
`/tmp/reemote-demo.asc` with `files.put`, clears any stale elevated `dest`
with `files.file present=False` (showing the explicit-removal primitive), then
converts twice into `/etc/apt/keyrings/reemote-demo.gpg` (showing the
stateless overwrite) and once more into
`/tmp/reemote-gpg-dearmor-demo/reemote-demo.gpg` without escalation. The
elevated conversions and the stale-file cleanup carry `sudo=not doas,
doas=doas`; the upload and the `/tmp` conversion stay unprivileged. The
`cleanup` deploy removes the uploaded spool, the elevated keyring and the
unprivileged destination directory.

::: gpg_dearmor
    options:
      members: []

## Importing a key into the target keychain or a keyring file

The import operation: `gpg.import_key` spools a controller-side key
stream over scp and imports it with `gpg --batch --yes --import`. Every request
in the script stays unprivileged, so the keychain imports land in the *login
user's* keychain — the one the `GpgKeys` and `GpgSecretKeys` fact probes read.
Without a `keyid` it is deliberately non-idempotent — the fingerprint of a raw
stream is unknowable controller-side, so the import always runs and reports a
change; pass `keyid=...` to compare against `GpgKeys` instead. The script
imports the embedded Docker key with `keyid` twice (changed, then the
idempotent no-op), then twice without a `keyid` (both changed). It then imports
the same key with `keyid` into an explicit keyring *file* at
`/tmp/docker-archive-keyring.gpg` twice (`--no-default-keyring --keyring`, an
additive merge whose idempotence is decided against `GpgKeyrings`; changed, then
no-op; each uses a private mode-`0700` `GNUPGHOME` inside the spool directory so
a host-level `use-keyboxd` setting cannot make gpg ignore `--keyring`, and the
private home is removed with the spool). The final request passes `secret=True`
against the public key, exercising the `GpgSecretKeys` fact selection without
needing a private key stream. The `cleanup` deploy deletes the imported key
from the login keychain by full fingerprint (idempotent) and removes the `/tmp`
keyring file.

::: gpg_import_key
    options:
      members: []

## Exporting a key to a file on the target

The export operation: `gpg.export_key` redirects
`gpg --batch --yes --armor --export <keyid>` into `dest` on the target host —
both ends stay remote, no transfer (drop `armor=True` for binary output);
`secret=True` switches to `--pinentry-mode loopback --export-secret-keys` with
no passphrase parameter, so a passphrase-protected secret key fails fast. It is
stateless: every run exports and reports a change, overwriting the destination.
To make the export read real material, the deploy first imports the embedded
Docker key (a public key) into the login user's keychain with `gpg.import_key`;
every request stays unprivileged and writes under the login user's `/tmp`. The
script covers each flag: `armor=True` exported twice to
`/tmp/reemote-gpg-export-demo/reemote-demo.asc` (staged key on the first,
stateless overwrite on the second); the default `armor=False` binary export to
`.../reemote-demo.gpg`; and `secret=True` with `armor=True` to
`.../reemote-demo-secret.asc`, where the public-only key makes gpg report
nothing exported and write an empty file (exit 0), exercising the fail-fast
secret branch without manufacturing private key material. The `cleanup` deploy
deletes the staged demo key and removes the `/tmp` export directory.

::: gpg_export_key
    options:
      members: []

## Deleting a key from the target keychain

The delete operation: `gpg.delete_key` resolves the keyid to the matching
entry's full fingerprint from `GpgKeys` and runs
`gpg --batch --yes --delete-keys`; `secret=True` consults `GpgSecretKeys`
instead and deletes both halves with `--delete-secret-and-public-keys`.
Idempotent — a keyid matching nothing reports no change and sends nothing. To
demonstrate a real deletion without touching shared pre-existing state, the
deploy first imports the embedded public key into the login user's keychain
with `gpg.import_key` (unprivileged, like the deletes). It then exercises every
branch: `secret=True` while only the public half exists (the `GpgSecretKeys`
lookup finds nothing, no change), `secret=False` deleting the public key by its
resolved full fingerprint (changed), and the repeat of that delete (no-op
through the fresh per-step `GpgKeys` read). The `cleanup` deploy repeats the
idempotent public-key delete so the key is gone even if the main run failed
before deleting it.

::: gpg_delete_key
    options:
      members: []

## Generating a key on the target

The generation operation: `gpg.gen_key` printf-pipes a batch parameter
block (`Key-Type`, `Key-Length`, `Name-Real`, `Name-Email`, `Expire-Date`,
`%no-protection` fixed) into `gpg --batch --gen-key` — hashable string fields
only, no transfer. The identity parameter is `real_name` because `name` is an
`op()` meta-parameter; `algo`, `length` and `expire` default to rsa/4096/never.
Every request stays unprivileged, so the keys are generated in the login user's
keychain, and the operation is idempotent on the exact uid in `GpgKeys`. The
deploy exercises both the defaults and the pinned options, each repeated to
show idempotence: the default rsa4096 / never-expiring key for
`Reemote Demo <demo@example.com>` twice (the first generates — slow, it needs
entropy — and the second is a no-op), then a pinned `algo="rsa"`,
`length=2048`, `expire="2y"` key for
`Reemote Short-Lived <shortlived@example.com>` twice (changed, then no-op).
Because the new fingerprints are not known controller-side before generation,
`main` snapshots the target-uid fingerprints in `GpgKeys` before applying and
reads `GpgKeys` again in the `finally`; the newly generated fingerprints drive
a `cleanup` deploy that deletes each one with `gpg.delete_key(secret=True)`,
leaving any key that already carried either target uid untouched. When nothing
new was generated the cleanup deploy yields no requests.

::: gpg_gen_key
    options:
      members: []

## Assigning ownertrust to a key

The trust operation: `gpg.trust` printf-pipes one `<fpr>:<n>:` line into
`gpg --batch --import-ownertrust`, mapping the level name to gpg's numeric
value (unknown=1, never=2, marginal=3, full=4, ultimate=6; anything else raises
`ValueError` before a command is sent). Idempotent against `GpgTrust` by level
*name* — a trustdb entry of 5 or 6 both satisfy `ultimate`. To exercise trust
on a real key without touching shared pre-existing state, the deploy first
imports the embedded public key into the login user's keychain with
`gpg.import_key`; every request stays unprivileged, acting on the login user's
keychain and trust database. It then walks every trust level in sequence:
`unknown`, `never`, `marginal`, `full` and `ultimate` (each changing the
assignment in the apply phase), followed by a repeat of `ultimate` that is a
no-op through the fresh per-step `GpgTrust` read. The `cleanup` deploy deletes
the staged demo key with `gpg.delete_key`; gpg removes the key's ownertrust
entry along with it, leaving the keychain and trust database as found.

::: gpg_trust
    options:
      members: []

## Refreshing keys from the keyservers

The refresh operation: `gpg.refresh_keys` runs
`gpg --batch --refresh-keys` with the requested ids (a module-level *tuple* —
`OperationRequest` kwargs must stay hashable; `0x` prefixes are accepted) or
every key in the login user's keychain without them. Stateless and
network-touching: whether a keyserver holds an update is unknowable without
contacting it, so every request stays changed even in the apply log, and
unreachable keyservers surface as `CommandError`. Every request stays
unprivileged, acting on the login user's keychain. The deploy refreshes the
absent key id `0x0EBFCD88` twice and then refreshes every key in the keychain
once; it is harmless on the demo hosts because the id is absent and the login
keychain is empty, so gpg refreshes nothing and exits 0 without waiting on a
keyserver. The operation creates no example artifacts, so the script has no
`cleanup` deploy.

::: gpg_refresh_keys
    options:
      members: []
