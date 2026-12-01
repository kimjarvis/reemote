# Module examples: gpg

Scripts under `examples/modules/gpg/` — one per fact or operation of the
[`gpg`](../../modules/gpg.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

No gpg example carries a `when` guard: every deploy and every gather runs
on all three families the shared `inventory.json` holds — Alpine, Ubuntu
and RedHat. Two per-family differences are handled inside the scripts.
The escalator is read from the host's static `family` (`sudo=not doas,
doas=doas`), because the Alpine demo host ships no `sudo` binary and
elevates through passwordless `doas -n`. And gpg is not part of the
Alpine base image, so each script's `main` first awaits `provision_gpg`
from the sibling `provision_gpg.py` — an idempotent install of the
family's own package (`gnupg` via `apt.packages`, `gnupg2` via
`dnf.packages`, `gnupg` via `apk.packages`) that no-ops on the Ubuntu and
RedHat demo hosts, which already carry gpg.

The read-only fact-gathering examples (`gpg_gpg_key.py` reading
`GpgKey`, `gpg_gpg_key_details.py` reading `GpgKeyDetails`,
`gpg_gpg_keyrings.py` reading `GpgKeyrings`, `gpg_gpg_keys.py`
reading `GpgKeys`, `gpg_gpg_secret_keys.py` reading `GpgSecretKeys`,
`gpg_gpg_trust.py` reading `GpgTrust`, and `gpg_gpg_verify.py` reading
`GpgVerify`, each over `gather_fact`) are not rendered here — they read a
single fact, and the facts themselves are documented on the
[`gpg` module page](../../modules/gpg.md).

## Installing a keyring from a key stream

The key operation: `gpg.key` spools a controller-side key stream over scp
and installs it as a keyring file at `dest` — dearmored on the target
when the content is ASCII-armored — idempotent on the destination's
existence without a `keyid` (the baseline's no-keyid semantics). The script
yields the same install request twice (the second a guaranteed no-op in
the apply phase through the fresh per-step existence probe); the stream
is one module-level `io.BytesIO` constant because `OperationRequest`
compares it by identity across the phases. The stream embeds the **real**
Docker Release (CE rpm) signing key, so the dearmor has valid material to
convert. The install writes under `/etc/apt/keyrings/`; the install's
`sh -c` creates the destination's parent directory itself, so the request
applies on any family once elevated — and on the demo RedHat hosts the
`sudo`-elevated write to that APT-flavored directory succeeds. The
request carries `sudo=not doas, doas=doas`, so the Alpine host reaches it
through `doas -n`; the spool transfer stays unprivileged on every host.
`main` provisions gpg first (see above) because the dearmor step inside
the install needs the `gpg` binary present.

::: gpg_key
    options:
      members: []

## Dearmoring a key file on the target

The dearmor operation: `gpg.dearmor` converts an armored key file already
on the target host to binary keyring form — both `src` and `dest` are
remote paths, no bytes move over the connection. Like the baseline's
`gpg.dearmor` it is deliberately stateless: every run converts and
reports a change. The deploy stages a **real** armored key (the Docker
Release CE rpm signing key) with a `files.put` upload to a `/tmp` spool, so
the dearmor always finds valid material; the conversion runs
`gpg --batch --yes --dearmor`, so an existing output is overwritten and
repeated sweeps converge, while a `files.file` request with
`present=False` still clears any stale `dest` first to demonstrate
explicit removal. Both that cleanup and the dearmor's output write target
`/etc/apt/keyrings/`, which the elevated `sh -c`/`rm` reach on every
family — the demo RedHat hosts' `sudo` writes there succeed, and the
Alpine host elevates through `doas`. The requests carry
`sudo=not doas, doas=doas`.

::: gpg_dearmor
    options:
      members: []

## Importing a key into the target keychain or a keyring file

The import operation: `gpg.import_key` spools a controller-side key
stream over scp and imports it into the executing user's keychain with
`gpg --batch --yes --import`. Without a `keyid` it is deliberately
non-idempotent — the fingerprint of a raw stream is unknowable
controller-side, so the two keychain requests in the script stay changed
even in the apply log; pass `keyid=...` to compare against `GpgKeys`
instead. The stream is one module-level `io.BytesIO` constant (identity
across the phases) embedding the **real** Docker Release (CE rpm) signing
key, so `gpg --import` accepts it. The keychain import writes root's
*keychain* (`~root/.gnupg`) rather than `/etc`, so it applies everywhere;
the elevated `sh -c` that removes the `/tmp` spool afterwards runs with
`sudo` on the Ubuntu and RedHat hosts and `doas -n` on Alpine.

The script's two `dest` requests import the same key into
`/tmp/docker-archive-keyring.gpg` instead
(`--no-default-keyring --keyring`), an additive merge into a keyring
*file*. They carry the key's fingerprint, so the first imports and the
second is a no-op in the apply log (idempotence against that file's
`GpgKeyrings` entry). `/tmp` keeps them applicable on every host — no
SELinux or permission story involved; a real deployment would point
`dest` at `/etc/apt/keyrings` or `/usr/share/keyrings`. Each `dest` import
uses a private, mode-`0700` `GNUPGHOME` inside the spool directory, so a
host-level `use-keyboxd` setting (as on Alpine) cannot make gpg ignore the
explicit `--keyring` file; the private home is removed with the spool. All
requests carry `sudo=not doas, doas=doas`; the spool transfer stays
unprivileged.

::: gpg_import_key
    options:
      members: []

## Exporting a key to a file on the target

The export operation: `gpg.export_key` redirects
`gpg --batch --yes --armor --export <keyid>` into `dest` on the target
host — both ends stay remote, no transfer. It is stateless: every run
exports and reports a change, and the script's second request overwrites
the first export's file. It **runs against the shared demo hosts and is
harmless there**: the key id is absent from every demo host's root
keychain, so gpg exports nothing (exit 0) and the `/tmp` destination
stays an empty file — the stateless always-changed nature on display.
The requests carry `sudo=not doas, doas=doas`;
`secret=True` would export the secret half behind a fail-fast loopback
pinentry (no passphrase parameter exists).

::: gpg_export_key
    options:
      members: []

## Deleting a key from the target keychain

The delete operation: `gpg.delete_key` resolves the keyid to the matching
entry's full fingerprint from `GpgKeys` and runs
`gpg --batch --yes --delete-keys`. Idempotent — a keyid matching nothing
reports no change; the script yields the same delete twice and the
second request's fresh per-step fact read sees the key already gone.
It **runs against the shared demo hosts**: the key id is absent from
every demo host's root keychain, so `GpgKeys` matches nothing and the
operation plans no change and sends nothing — the second-run no-op the
example is built to show; against your own hosts point the id at a
disposable key first, since a real delete is destructive. The requests
carry `sudo=not doas, doas=doas`.

::: gpg_delete_key
    options:
      members: []

## Generating a key on the target

The generation operation: `gpg.gen_key` printf-pipes a batch parameter
block (`%no-protection` fixed) into `gpg --batch --gen-key` — hashable
string fields only, no transfer. The identity parameter is `real_name`
because `name` is an `op()` meta-parameter. Idempotent on the exact uid
in `GpgKeys`; the script's second request is a no-op in the apply phase.
It **runs against the shared demo hosts and leaves a mark there**: the
first apply really generates the rsa4096 key (slow — it needs entropy)
into root's keychain on every host, and later runs are skipped by the
uid probe; clean up with `gpg.delete_key` if you run it on your own
hosts. The requests carry `sudo=not doas, doas=doas`.

::: gpg_gen_key
    options:
      members: []

## Assigning ownertrust to a key

The trust operation: `gpg.trust` printf-pipes one `<fpr>:<n>:` line into
`gpg --batch --import-ownertrust`, mapping the level name to gpg's
numeric value (ultimate=6). Idempotent against `GpgTrust` by level
*name* — a trustdb entry of 5 or 6 both satisfy `ultimate`; the script
yields the same assignment twice and the second request's fresh per-step
fact read sees it already at that level. The requests carry
`sudo=not doas, doas=doas` for root's trust database. The fingerprint is
absent from the demo keychains, so `--import-ownertrust` assigns nothing
and exits 0 — harmless on the shared hosts.

::: gpg_trust
    options:
      members: []

## Refreshing keys from the keyservers

The refresh operation: `gpg.refresh_keys` runs
`gpg --batch --refresh-keys` with the requested ids (a module-level
*tuple* — `OperationRequest` kwargs must stay hashable) or every key
without them. Stateless and network-touching: both requests in the
script stay changed even in the apply log. It **runs against the shared
demo hosts and is harmless there**: the key id is absent from every demo
root keychain, so gpg refreshes nothing and exits 0 without waiting on a
keyserver; with real keys, unreachable keyservers surface as
`CommandError`. The requests carry `sudo=not doas, doas=doas` for root's
keychain.

::: gpg_refresh_keys
    options:
      members: []