# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the gpg module not covered by the fixture harness.

The fact shell commands and parsers (``GpgKey``, ``GpgKeyDetails``,
``GpgKeyrings``, ``GpgKeys``, ``GpgSecretKeys``, ``GpgTrust``, ``GpgVerify``)
and the operation idempotence, quoting, validation and elevation of
``gpg.key``, ``gpg.dearmor``, ``gpg.import_key``, ``gpg.export_key``,
``gpg.delete_key``, ``gpg.gen_key``, ``gpg.trust`` and ``gpg.refresh_keys``
live in the YAML fixtures under ``tests/fixtures/modules/gpg/``.

What remains here is what the fixture harness cannot model: fact input
validation and ``SimulatedHost`` seams with copy semantics, ``gather_fact``
fan-out, the pure keyid/spool helpers and private keyring probe, structural
command-descriptor rendering and elevation, unknown ``**kwargs`` absorption,
``send_command`` seam mutators, end-to-end ``run`` / ``run_prepare`` +
``run_apply`` convergence with dry-run and determinism guards, and the
``gen_key`` ``real_name`` meta-parameter collision regression.

``asyncio_mode = "auto"`` lets the async tests below run without decorators.
"""

import hashlib
import io
import shlex

import pytest

from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    DeterminismError,
    command_shell,
    format_log,
    format_plan,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import Host
from reemote.modules import gpg
from reemote.modules.gpg.gpg import (
    GpgDearmorCommand,
    GpgDeleteKeyCommand,
    GpgExportCommand,
    GpgGenKeyCommand,
    GpgImportCommand,
    GpgImportUploadCommand,
    GpgKey,
    GpgKeyDeleteKeysCommand,
    GpgKeyDetails,
    GpgKeyEmptyCleanupCommand,
    GpgKeyInstallCommand,
    GpgKeyRemoveCommand,
    GpgKeyrings,
    GpgKeys,
    GpgKeyUploadCommand,
    GpgRefreshKeysCommand,
    GpgSecretKeys,
    GpgTrust,
    GpgTrustCommand,
    GpgVerify,
    _clean_keyid,
    _import_spool_path,
    _key_spool_path,
    _KeyringFileExists,
    _matches_keyid,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Returns fixed stdout from ``run_shell`` instead of connecting."""

    def __init__(self, stdout: str):
        super().__init__(name="canned")
        self._stdout = stdout
        self.last_shell: str | None = None

    async def run_shell(self, shell: str) -> str:
        self.last_shell = shell
        return self._stdout


def _key_entries(fact: dict) -> list[dict]:
    """Normalize a baseline id-keyed key-fact dict to reemote entry lists.

    The baseline keys keys (and their subkeys) by id; reemote returns a list of
    entries each carrying its ``id``, with subkeys as a list of their own
    entries (the ``apt.AptKeys`` retyping precedent).
    """
    entries = []
    for key_id, details in fact.items():
        entry = {"id": key_id, **details}
        if "subkeys" in details:
            entry["subkeys"] = [
                {"id": sub_id, **sub} for sub_id, sub in details["subkeys"].items()
            ]
        entries.append(entry)
    return entries


def _keyring_entries(fact: dict) -> list[dict]:
    """Normalize a baseline path-keyed GpgKeyrings fact dict to entry lists."""
    return [
        {"path": path, "format": details["format"], "keys": _key_entries(details["keys"])}
        for path, details in fact.items()
    ]


def _keyrings_command(search_locations: str) -> str:
    # The ``command`` field of the baseline's gpg.GpgKeyrings fixtures verbatim;
    # every fixture differs only in its quoted directory list.
    return (
        f"find {search_locations}"
        " -type f \\( -name '*.gpg' -o -name '*.kbx' \\) 2>/dev/null"
        " -exec sh -c 'home=$(mktemp -d) || exit;"
        ' trap "rm -rf \"$home\"" 0; echo "KEYRING:$1";'
        ' GNUPGHOME="$home" gpg --list-keys --with-colons --keyring "$1"'
        " --no-default-keyring 2>/dev/null || true' _ {} \\; ;"
        f" find {search_locations}"
        " -type f -name '*.asc' 2>/dev/null"
        " -exec sh -c 'echo \"KEYRING:$1\"; gpg --with-colons \"$1\" 2>/dev/null || true' _ {} \\;"
    )


def test_gpg_key_command_rejects_empty_src():
    """An empty src raises ValueError instead of reading a bare gpg stream."""
    with pytest.raises(ValueError, match="non-empty path"):
        GpgKey.command("")


@pytest.mark.parametrize(
    "src",
    [
        "https://download.docker.com/linux/debian/gpg",
        "http://keys.example.com/key.asc",
    ],
)
def test_gpg_key_command_rejects_urls(src):
    """The baseline's wget/curl URL branch is dropped: URL srcs raise ValueError."""
    with pytest.raises(ValueError, match="not a URL"):
        GpgKey.command(src)


async def test_gpg_key_rejects_empty_src_on_simulated_host():
    """The simulated path validates identically: empty src raises."""
    host = SimulatedHost(name="web1")
    with pytest.raises(ValueError, match="non-empty path"):
        await GpgKey.process(host, "")


async def test_gpg_key_rejects_url_on_simulated_host():
    """The simulated path validates identically: URL src raises."""
    host = SimulatedHost(name="web1")
    with pytest.raises(ValueError, match="not a URL"):
        await GpgKey.process(host, "https://download.docker.com/linux/debian/gpg")


async def test_gpg_key_seam_is_keyed_by_src():
    """The seam answers per src path; an unseeded path reads as []."""
    entries = _key_entries(
        {"8D81803C0EBFCD88": {"validity": "-", "length": 4096, "subkeys": {}}}
    )
    host = SimulatedHost(name="web1", gpg_key={"/some/key/file": entries})
    assert await GpgKey.process(host, "/some/key/file") == entries
    assert await GpgKey.process(host, "/other/key.gpg") == []


async def test_gpg_key_seam_returns_copies():
    """Mutating a seam answer (entries and subkey dicts) never touches state."""
    entries = _key_entries(
        {
            "8D81803C0EBFCD88": {
                "validity": "-",
                "length": 4096,
                "subkeys": {"7EA0A9C3F273FCD8": {"validity": "-", "length": 4096}},
                "uid": "Docker Release (CE deb) <docker@docker.com>",
            }
        }
    )
    host = SimulatedHost(name="web1", gpg_key={"/some/key/file": entries})
    answer = await GpgKey.process(host, "/some/key/file")
    answer[0]["uid"] = "mutated"
    answer[0]["subkeys"][0]["length"] = 1
    answer[0]["subkeys"].append({"id": "X", "validity": "-", "length": 1})
    answer.clear()
    assert await GpgKey.process(host, "/some/key/file") == entries


async def test_gpg_key_gather_fact_forwards_src():
    """gather_fact fans out over hosts, forwarding the src argument."""
    entries = _key_entries(
        {"8D81803C0EBFCD88": {"validity": "-", "length": 4096, "subkeys": {}}}
    )
    host1 = SimulatedHost(name="web1", gpg_key={"/some/key/file": entries})
    host2 = SimulatedHost(name="web2")
    keys = await gather_fact([host1, host2], GpgKey, "/some/key/file")
    assert keys == {"web1": entries, "web2": []}


# The ``fact`` fields of the baseline's ``gpg.GpgKeys/keys.json`` (the secret-key
# fixtures carry the identical fact dicts) and ``keys_keyring.json``.
KEYS_FACT = {
    "3B4FE6ACC0B21F32": {
        "validity": "-",
        "length": 4096,
        "subkeys": {},
        "fingerprint": "790BC7277767219C42C86F933B4FE6ACC0B21F32",
        "uid_hash": "B7A02867A0C1D32B594B36C00E20C8C57E397748",
        "uid": "Ubuntu Archive Automatic Signing Key (2012) <ftpmaster@ubuntu.com>",
    },
    "D94AA3F0EFE21092": {
        "validity": "-",
        "length": 4096,
        "subkeys": {},
        "fingerprint": "843938DF228D22F7B3742BC0D94AA3F0EFE21092",
        "uid_hash": "77355A0B96082B2694009775B6490C605BD16B6F",
        "uid": "Ubuntu CD Image Automatic Signing Key (2012) <cdimage@ubuntu.com>",
    },
    "8D81803C0EBFCD88": {
        "validity": "-",
        "length": 4096,
        "subkeys": {"7EA0A9C3F273FCD8": {"validity": "-", "length": 4096}},
        "uid_hash": "",
        "uid": "Docker Release (CE deb) <docker@docker.com>",
    },
    "871920D1991BC93C": {
        "validity": "-",
        "length": 4096,
        "subkeys": {},
        "fingerprint": "F6ECB3762474EDA9D21B7022871920D1991BC93C",
        "uid_hash": "BE438F08F546424C0EA810FD722053597EB5127B",
        "uid": "Ubuntu Archive Automatic Signing Key (2018) <ftpmaster@ubuntu.com>",
    },
}


KEYS_KEYRING_FACT = {
    key_id: KEYS_FACT[key_id]
    for key_id in ("3B4FE6ACC0B21F32", "D94AA3F0EFE21092", "871920D1991BC93C")
}


async def test_gpg_keys_seam_returns_state():
    """The seam answers from gpg_keys, bypassing the shell entirely."""
    entries = _key_entries(KEYS_FACT)
    host = SimulatedHost(name="web1", gpg_keys=entries)
    assert await GpgKeys.process(host) == entries
    assert await GpgKeys.process(host, "/some/keyring") == entries


async def test_gpg_keys_seam_returns_copies():
    """Mutating a seam answer (entries and subkey dicts) never touches state."""
    entries = _key_entries(KEYS_FACT)
    host = SimulatedHost(name="web1", gpg_keys=entries)
    answer = await GpgKeys.process(host)
    answer[2]["subkeys"][0]["length"] = 1
    answer[0]["uid"] = "mutated"
    answer.pop()
    assert await GpgKeys.process(host) == entries


async def test_gpg_keys_gather_fact_fan_out():
    """gather_fact fans out over hosts, forwarding the keyring argument."""
    entries = _key_entries(KEYS_KEYRING_FACT)
    host1 = SimulatedHost(name="web1", gpg_keys=entries)
    host2 = SimulatedHost(name="web2")
    keys = await gather_fact([host1, host2], GpgKeys, "/some/keyring")
    assert keys == {"web1": entries, "web2": []}


def test_gpg_keys_command_keyring_isolates_keyboxd_configuration():
    """A private GNUPGHOME keeps host-level use-keyboxd from ignoring --keyring;
    the temporary home is removed by the shell trap."""
    shell = GpgKeys.command("/some/keyring")
    assert shell.startswith("sh -c ")
    inner = shlex.split(shell)[2]
    assert inner == (
        "home=$(mktemp -d) || exit; "
        'trap "rm -rf \\"$home\\"" 0;'
        ' GNUPGHOME="$home" gpg --list-keys --with-colons'
        " --keyring /some/keyring --no-default-keyring"
    )


def test_gpg_keys_command_default_and_quoted_keyring():
    """Without a keyring the default keychain listing is unwrapped; an unsafe
    keyring path is shell-quoted inside the wrapped command."""
    assert GpgKeys.command() == "gpg --list-keys --with-colons"
    unsafe = "/tmp/some keyring;rm -rf.gpg"
    inner = shlex.split(GpgKeys.command(unsafe))[2]
    assert inner == (
        "home=$(mktemp -d) || exit; "
        'trap "rm -rf \\"$home\\"" 0;'
        ' GNUPGHOME="$home" gpg --list-keys --with-colons'
        f" --keyring {shlex.quote(unsafe)} --no-default-keyring"
    )


async def test_gpg_secret_keys_seam_returns_state():
    """The seam answers from gpg_secret_keys, bypassing the shell."""
    entries = _key_entries(KEYS_FACT)
    host = SimulatedHost(name="web1", gpg_secret_keys=entries)
    assert await GpgSecretKeys.process(host) == entries


async def test_gpg_secret_keys_seam_returns_copies():
    """Mutating a seam answer never touches the simulated state."""
    entries = _key_entries(KEYS_FACT)
    host = SimulatedHost(name="web1", gpg_secret_keys=entries)
    answer = await GpgSecretKeys.process(host)
    answer[2]["subkeys"][0]["length"] = 1
    answer.clear()
    assert await GpgSecretKeys.process(host) == entries


async def test_gpg_secret_keys_gather_fact_fan_out():
    """gather_fact fans out over hosts, forwarding the keyring argument."""
    entries = _key_entries(KEYS_KEYRING_FACT)
    host1 = SimulatedHost(name="web1", gpg_secret_keys=entries)
    host2 = SimulatedHost(name="web2")
    keys = await gather_fact([host1, host2], GpgSecretKeys, "/some/keyring")
    assert keys == {"web1": entries, "web2": []}


# The ``fact`` field of ``asc_only.json``.
KEYRINGS_ASC_ONLY_FACT = {
    "/etc/apt/trusted.gpg.d/debian-archive-bookworm-automatic.asc": {
        "format": "asc",
        "keys": {
            "B7C5D7D6350947F8": {
                "validity": "-",
                "length": 4096,
                "subkeys": {
                    "16E0B0B5FC11C3A7": {
                        "validity": "-",
                        "length": 4096,
                        "fingerprint": "CFD35E5D1F5CBDE15AE59C5E16E0B0B5FC11C3A7",
                    }
                },
                "fingerprint": "4D64390375060AA4D3E84D8FB7C5D7D6350947F8",
                "uid_hash": "7B1EFED0F7198D8488DD53F0E95BB93FC4D0A10C",
                "uid": "Debian Stable Release Key (12/bookworm) <debian-release@lists.debian.org>",
            }
        },
    },
    "/etc/apt/trusted.gpg.d/debian-archive-bookworm-stable.asc": {
        "format": "asc",
        "keys": {
            "4F368D5D67269BAC": {
                "validity": "-",
                "length": 4096,
                "subkeys": {
                    "D7AB25251C0A3EE3": {
                        "validity": "-",
                        "length": 4096,
                        "fingerprint": "C5691F97B9C30A5CF0A3B1F9D7AB25251C0A3EE3",
                    }
                },
                "fingerprint": "80E46CDDD2798E51FB74F84E4F368D5D67269BAC",
                "uid_hash": "BB28BDBA35F9A1A92F44E4C96A9E86FC66F9D4E6",
                "uid": "Debian Archive Automatic Signing Key (12/bookworm) <ftpmaster@debian.org>",
            }
        },
    },
}


KEYRINGS_CUSTOM_FACT = {
    "/custom/keyring/path/custom.asc": {
        "format": "asc",
        "keys": {
            "9A3B3C4D5E6F7890": {
                "validity": "-",
                "length": 4096,
                "subkeys": {},
                "fingerprint": "1234567890ABCDEF1234567890ABCDEF12345678",
                "uid_hash": "",
                "uid": "Custom Key <custom@example.com>",
            }
        },
    },
}


APT_DIRECTORIES = ["/etc/apt/trusted.gpg.d", "/etc/apt/keyrings", "/usr/share/keyrings"]


def test_gpg_keyrings_command_accepts_tuples():
    """A tuple renders like the list -- the hashable form gpg.key passes
    through FactCache.get."""
    assert GpgKeyrings.command(tuple(APT_DIRECTORIES)) == GpgKeyrings.command(
        APT_DIRECTORIES
    )
    assert GpgKeyrings.command(("/custom/keyring/path",)) == _keyrings_command(
        '"/custom/keyring/path"'
    )


@pytest.mark.parametrize("directories", [[], "", ["/ok", ""]])
def test_gpg_keyrings_command_rejects_empty_directories(directories):
    """Empty directory arguments raise ValueError, never search the cwd."""
    with pytest.raises(ValueError, match="at least one non-empty path"):
        GpgKeyrings.command(directories)


@pytest.mark.parametrize("directories", [[], ""])
async def test_gpg_keyrings_rejects_empty_directories_on_simulated_host(directories):
    """The simulated path validates identically: empty directories raise."""
    host = SimulatedHost(name="web1")
    with pytest.raises(ValueError, match="at least one non-empty path"):
        await GpgKeyrings.process(host, directories)


async def test_gpg_keyrings_seam_returns_copies():
    """Mutating a seam answer (keyrings, keys, subkeys) never touches state."""
    entries = _keyring_entries(KEYRINGS_ASC_ONLY_FACT)
    host = SimulatedHost(name="web1", gpg_keyrings=entries)
    answer = await GpgKeyrings.process(host, APT_DIRECTORIES)
    answer[0]["format"] = "mutated"
    answer[0]["keys"][0]["subkeys"][0]["length"] = 1
    answer[0]["keys"].clear()
    answer.pop()
    assert await GpgKeyrings.process(host, APT_DIRECTORIES) == entries


async def test_gpg_keyrings_gather_fact_forwards_directories():
    """gather_fact fans out over hosts, forwarding the directories argument."""
    entries = _keyring_entries(KEYRINGS_CUSTOM_FACT)
    host1 = SimulatedHost(name="web1", gpg_keyrings=entries)
    host2 = SimulatedHost(name="web2")
    keyrings = await gather_fact([host1, host2], GpgKeyrings, ["/custom/keyring/path"])
    assert keyrings == {"web1": entries, "web2": []}


TRUST_FACT = [
    {
        "fingerprint": "F8FCE1E7C282D5025B12B05E3B2CE2047E4DBF5B",
        "ownertrust": 6,
        "level": "ultimate",
    },
    {
        "fingerprint": "90BF793E5302AE071A0BA68703BBACD22001B8B0",
        "ownertrust": 4,
        "level": "full",
    },
]


async def test_gpg_trust_seam():
    """The seam answers directly, bypassing the shell."""
    host = SimulatedHost(name="web1", gpg_trust=TRUST_FACT)
    assert await GpgTrust.process(host) == TRUST_FACT


async def test_gpg_trust_seam_returns_copies():
    """Mutating a seam answer never touches the simulated state."""
    host = SimulatedHost(name="web1", gpg_trust=TRUST_FACT)
    answer = await GpgTrust.process(host)
    answer[0]["level"] = "mutated"
    answer.clear()
    assert await GpgTrust.process(host) == TRUST_FACT


async def test_gpg_trust_gather_fact_fans_out():
    """gather_fact fans out over hosts; an unseeded host reads as []."""
    host1 = SimulatedHost(name="web1", gpg_trust=TRUST_FACT)
    host2 = SimulatedHost(name="web2")
    assert await gather_fact([host1, host2], GpgTrust) == {
        "web1": TRUST_FACT,
        "web2": [],
    }


# ``gpg --list-keys --with-colons -- 3B2CE2047E4DBF5B`` for the freshly
# generated "Trust Probe" key: ultimate validity, no expiration, no subkeys.
DETAILS_KEYID = "3B2CE2047E4DBF5B"


DETAILS_FACT = {
    "id": "3B2CE2047E4DBF5B",
    "fingerprint": "F8FCE1E7C282D5025B12B05E3B2CE2047E4DBF5B",
    "validity": "u",
    "length": 2048,
    "algo": "1",
    "created": "1794067588",
    "capabilities": "escarESCA",
    "uids": ["Trust Probe <probe@example.com>"],
    "subkeys": [],
}


def test_gpg_key_details_command_rejects_empty_keyid():
    """An empty keyid raises ValueError instead of listing the whole keychain."""
    with pytest.raises(ValueError, match="non-empty key id"):
        GpgKeyDetails.command("")


async def test_gpg_key_details_rejects_empty_keyid_on_simulated_host():
    """The simulated path validates identically: empty keyid raises."""
    host = SimulatedHost(name="web1")
    with pytest.raises(ValueError, match="non-empty key id"):
        await GpgKeyDetails.process(host, "")


async def test_gpg_key_details_seam_is_keyed_by_keyid():
    """The seam answers per keyid; an unseeded keyid reads as None."""
    host = SimulatedHost(name="web1", gpg_key_details={DETAILS_KEYID: DETAILS_FACT})
    assert await GpgKeyDetails.process(host, DETAILS_KEYID) == DETAILS_FACT
    assert await GpgKeyDetails.process(host, "DEADBEEFDEADBEEF") is None


async def test_gpg_key_details_seam_returns_copies():
    """Mutating a seam answer (dict, uids, subkeys) never touches state."""
    entry = {
        **DETAILS_FACT,
        "subkeys": [{"id": "7EA0A9C3F273FCD8", "validity": "-", "length": 4096}],
    }
    host = SimulatedHost(name="web1", gpg_key_details={DETAILS_KEYID: entry})
    answer = await GpgKeyDetails.process(host, DETAILS_KEYID)
    assert answer is not None
    answer["validity"] = "mutated"
    answer["uids"].append("mutated")
    answer["subkeys"][0]["length"] = 1
    answer["subkeys"].clear()
    assert await GpgKeyDetails.process(host, DETAILS_KEYID) == entry


async def test_gpg_key_details_gather_fact_forwards_keyid():
    """gather_fact fans out over hosts, forwarding the keyid argument."""
    host1 = SimulatedHost(name="web1", gpg_key_details={DETAILS_KEYID: DETAILS_FACT})
    host2 = SimulatedHost(name="web2")
    details = await gather_fact([host1, host2], GpgKeyDetails, DETAILS_KEYID)
    assert details == {"web1": DETAILS_FACT, "web2": None}


# ``gpg --batch --status-fd 1 --verify`` over a detached signature made by
# the Trust Probe key: a good signature, a tampered file (BADSIG) and an
# empty keyring (ERRSIG + NO_PUBKEY, exit 2 masked by the || true guard).
VERIFY_SIGNATURE = "/tmp/report.txt.sig"


VERIFY_FILE = "/tmp/report.txt"


VERIFY_GOODSIG_FACT = {
    "valid": True,
    "status": "goodsig",
    "keyid": "3B2CE2047E4DBF5B",
    "signer": "Trust Probe <probe@example.com>",
}


VERIFY_ERROR_FACT = {"valid": False, "status": "error"}


def test_gpg_verify_command_rejects_empty_signature():
    """An empty signature raises ValueError."""
    with pytest.raises(ValueError, match="non-empty path"):
        GpgVerify.command("")


async def test_gpg_verify_rejects_empty_signature_on_simulated_host():
    """The simulated path validates identically: empty signature raises."""
    host = SimulatedHost(name="web1")
    with pytest.raises(ValueError, match="non-empty path"):
        await GpgVerify.process(host, "")


async def test_gpg_verify_seam_is_keyed_by_signature():
    """The seam answers per signature path; file does not select between entries."""
    host = SimulatedHost(
        name="web1", gpg_verify={VERIFY_SIGNATURE: VERIFY_GOODSIG_FACT}
    )
    assert await GpgVerify.process(host, VERIFY_SIGNATURE) == VERIFY_GOODSIG_FACT
    assert await GpgVerify.process(host, VERIFY_SIGNATURE, VERIFY_FILE) == (
        VERIFY_GOODSIG_FACT
    )
    assert await GpgVerify.process(host, "/other.sig") == VERIFY_ERROR_FACT


async def test_gpg_verify_seam_returns_copies():
    """Mutating a seam answer never touches the simulated state."""
    host = SimulatedHost(
        name="web1", gpg_verify={VERIFY_SIGNATURE: VERIFY_GOODSIG_FACT}
    )
    answer = await GpgVerify.process(host, VERIFY_SIGNATURE)
    answer["signer"] = "mutated"
    answer["valid"] = False
    assert await GpgVerify.process(host, VERIFY_SIGNATURE) == VERIFY_GOODSIG_FACT


async def test_gpg_verify_gather_fact_forwards_signature_and_file():
    """gather_fact fans out over hosts, forwarding signature and file."""
    host1 = SimulatedHost(
        name="web1", gpg_verify={VERIFY_SIGNATURE: VERIFY_GOODSIG_FACT}
    )
    host2 = SimulatedHost(name="web2")
    results = await gather_fact(
        [host1, host2], GpgVerify, VERIFY_SIGNATURE, VERIFY_FILE
    )
    assert results == {"web1": VERIFY_GOODSIG_FACT, "web2": VERIFY_ERROR_FACT}


# A stand-in ASCII-armored GPG public key. gpg.key installs the *content* of an
# IO stream (never a path), so the tests only need opaque, stable bytes; the
# simulated host stores them verbatim at the keyring path (it models no gpg
# --dearmor conversion).
GPG_KEY_BYTES = (
    b"-----BEGIN PGP PUBLIC KEY BLOCK-----\n"
    b"mQIN reemote test key material\n"
    b"-----END PGP PUBLIC KEY BLOCK-----\n"
)


# The keyring paths of the baseline's gpg.key operation fixtures.
KEYRING_DEST = "/etc/apt/keyrings/test.gpg"


VENDOR_DEST = "/etc/apt/keyrings/vendor.gpg"


# The spool paths gpg.key uploads to, derived from the destination keyring --
# the tests spell the same call the operation makes. The spool file now lives
# inside a sha1-derived /tmp directory; the install rm -rf's the directory.
KEY_SPOOL = _key_spool_path(KEYRING_DEST)


KEY_SPOOL_DIR = KEY_SPOOL.rsplit("/", 1)[0]


# gpg.import_key's keychain spool comes from a fixed sha1 constant; with a
# dest keyring it is derived from that path (the _key_spool_path pattern).
IMPORT_SPOOL = _import_spool_path()


IMPORT_SPOOL_DIR = IMPORT_SPOOL.rsplit("/", 1)[0]


KEYRING_IMPORT_SPOOL = _import_spool_path(KEYRING_DEST)


KEYRING_IMPORT_SPOOL_DIR = KEYRING_IMPORT_SPOOL.rsplit("/", 1)[0]


# The vendor key of the baseline's remove_by_id fixture: key id ABCDEF1234567890,
# full fingerprint ABCDEF1234567890FEDCBA0987654321ABCDEF12, matched by the
# short id "0xABCDEF12" (a prefix of the existing id).
VENDOR_KEY = {
    "id": "ABCDEF1234567890",
    "validity": "-",
    "length": 4096,
    "subkeys": [],
    "fingerprint": "ABCDEF1234567890FEDCBA0987654321ABCDEF12",
    "uid_hash": "ABC123DEF456",
    "uid": "Vendor Key <vendor@example.com>",
}


VENDOR_KEYRING = {"path": VENDOR_DEST, "format": "gpg", "keys": [VENDOR_KEY]}


def test_gpg_key_upload_command_renders_as_an_unprivileged_scp():
    """The spool transfer has no shell(); it renders via __str__ and -- being a
    TransferCommand -- is never elevated, even though gpg.key's request is
    sudo=True for the install half: the log shows a plain ``scp ...``, never a
    misleading ``sudo scp ...``."""
    stream = io.BytesIO(GPG_KEY_BYTES)
    cmd = GpgKeyUploadCommand(src=stream, dest=KEY_SPOOL)
    assert not hasattr(cmd, "shell")
    assert str(cmd) == f"scp <stream> -> {KEY_SPOOL}"
    assert command_shell(cmd) == f"scp <stream> -> {KEY_SPOOL}"
    assert command_shell(cmd, sudo=True) == f"scp <stream> -> {KEY_SPOOL}"


def test_gpg_key_install_command_shell_and_elevation():
    """The install wraps mkdir, the dearmor-or-copy sniff (the baseline's
    local_file fixture command, plus ``--yes`` so an existing output is
    overwritten instead of refused), chmod and the spool cleanup in one
    ``sh -c`` so every step runs under the elevated shell. The paths are
    safe tokens, so shlex.quote leaves them unquoted; the armor marker
    carries spaces and is quoted."""
    cmd = GpgKeyInstallCommand(spool=KEY_SPOOL, dest=KEYRING_DEST)
    shell = cmd.shell()
    assert shell.startswith("sh -c ")
    inner = shlex.split(shell)[2]
    assert inner == (
        "mkdir -p /etc/apt/keyrings && "
        f"if grep -q 'BEGIN PGP PUBLIC KEY BLOCK' {KEY_SPOOL}; then "
        f"gpg --batch --yes --dearmor -o {KEYRING_DEST} {KEY_SPOOL}; "
        f"else cp {KEY_SPOOL} {KEYRING_DEST}; fi && "
        f"chmod 0644 {KEYRING_DEST} && rm -rf {KEY_SPOOL_DIR}"
    )
    assert command_shell(cmd, sudo=True).startswith("sudo sh -c ")
    assert command_shell(cmd, su=True) == f"su -c {shlex.quote(shell)}"


def test_gpg_key_install_command_no_dearmor_copies_verbatim():
    """dearmor=False drops the armor sniff entirely (the baseline's no_dearmor
    fixture: a plain cp), keeping the mkdir/chmod/cleanup chain."""
    cmd = GpgKeyInstallCommand(spool=KEY_SPOOL, dest=KEYRING_DEST, dearmor=False)
    inner = shlex.split(cmd.shell())[2]
    assert inner == (
        f"mkdir -p /etc/apt/keyrings && cp {KEY_SPOOL} {KEYRING_DEST} && "
        f"chmod 0644 {KEYRING_DEST} && rm -rf {KEY_SPOOL_DIR}"
    )
    assert "grep" not in inner


def test_gpg_key_install_command_quotes_unsafe_paths():
    """A dest carrying shell metacharacters is quoted everywhere it appears --
    the -o target, the cp destination, the chmod operand and the mkdir
    parent."""
    dest = "/etc/apt/keyrings/my key;rm.gpg"
    cmd = GpgKeyInstallCommand(spool=KEY_SPOOL, dest=dest)
    inner = shlex.split(cmd.shell())[2]
    quoted = shlex.quote(dest)
    assert f"gpg --batch --yes --dearmor -o {quoted} {KEY_SPOOL}" in inner
    assert f"cp {KEY_SPOOL} {quoted}" in inner
    assert f"chmod 0644 {quoted}" in inner
    assert "mkdir -p /etc/apt/keyrings" in inner


def test_gpg_key_remove_command_shell_and_elevation():
    """The whole-file removal is the baseline's remove_file fixture command (rm -f
    with the path); a single command elevates as a whole under sudo/su."""
    cmd = GpgKeyRemoveCommand(path=KEYRING_DEST)
    assert cmd.shell() == f"rm -f {KEYRING_DEST}"
    assert command_shell(cmd, sudo=True) == f"sudo rm -f {KEYRING_DEST}"
    assert command_shell(cmd, su=True) == f"su -c {shlex.quote(cmd.shell())}"
    unsafe = "/etc/apt/keyrings/my key.gpg"
    assert GpgKeyRemoveCommand(path=unsafe).shell() == f"rm -f {shlex.quote(unsafe)}"


def test_gpg_key_delete_keys_command_shell_and_elevation():
    """The selective delete is the baseline's remove_by_id fixture command: gpg
    scoped to the one keyring with --batch --yes, deleting by full
    fingerprint. A private temporary GNUPGHOME (trap-cleaned) keeps
    use-keyboxd from hiding the explicit keyring, and the ``sh -c`` wrapper
    elevates the whole sequence."""
    cmd = GpgKeyDeleteKeysCommand(
        keyring=VENDOR_DEST, fingerprints=(VENDOR_KEY["fingerprint"],)
    )
    shell = cmd.shell()
    assert shell.startswith("sh -c ")
    inner = shlex.split(shell)[2]
    assert inner == (
        "home=$(mktemp -d) || exit; "
        'trap "rm -rf \\"$home\\"" 0;'
        ' GNUPGHOME="$home" gpg --batch --yes --no-default-keyring'
        f" --keyring {VENDOR_DEST}"
        f" --delete-keys {VENDOR_KEY['fingerprint']}"
    )
    assert command_shell(cmd, sudo=True).startswith("sudo sh -c ")
    assert command_shell(cmd, su=True) == f"su -c {shlex.quote(shell)}"


def test_gpg_key_delete_keys_command_joins_and_quotes():
    """Several fingerprints join with spaces in request order, and an unsafe
    keyring path is shell-quoted."""
    cmd = GpgKeyDeleteKeysCommand(
        keyring="/etc/apt/my keyring.gpg", fingerprints=("AAAA1111", "BBBB2222")
    )
    shell = cmd.shell()
    inner = shlex.split(shell)[2]
    assert inner == (
        "home=$(mktemp -d) || exit; "
        'trap "rm -rf \\"$home\\"" 0;'
        ' GNUPGHOME="$home" gpg --batch --yes --no-default-keyring'
        f" --keyring {shlex.quote('/etc/apt/my keyring.gpg')}"
        " --delete-keys AAAA1111 BBBB2222"
    )


def test_gpg_key_empty_cleanup_command_shell_and_elevation():
    """The pruning step is the baseline's list-or-remove pipeline wrapped in
    ``sh -c`` so the private temporary GNUPGHOME and the ``|| rm -f`` run at
    the same privilege as the listing (a bare sudo prefix would elevate only
    the gpg at the head of the pipe)."""
    cmd = GpgKeyEmptyCleanupCommand(keyring=VENDOR_DEST)
    shell = cmd.shell()
    assert shell.startswith("sh -c ")
    inner = shlex.split(shell)[2]
    assert inner == (
        "home=$(mktemp -d) || exit; "
        'trap "rm -rf \\"$home\\"" 0;'
        ' GNUPGHOME="$home" gpg --batch --no-default-keyring'
        f" --keyring {VENDOR_DEST}"
        f" --list-keys 2>/dev/null | grep -q '^pub' || rm -f {VENDOR_DEST}"
    )
    assert command_shell(cmd, sudo=True).startswith("sudo sh -c ")

    unsafe = "/etc/apt/my key;rm.gpg"
    quoted = shlex.quote(unsafe)
    unsafe_inner = shlex.split(GpgKeyEmptyCleanupCommand(keyring=unsafe).shell())[2]
    assert unsafe_inner == (
        "home=$(mktemp -d) || exit; "
        'trap "rm -rf \\"$home\\"" 0;'
        ' GNUPGHOME="$home" gpg --batch --no-default-keyring'
        f" --keyring {quoted}"
        f" --list-keys 2>/dev/null | grep -q '^pub' || rm -f {quoted}"
    )


@pytest.mark.parametrize(
    ("existing", "clean", "expected"),
    [
        ("8D81803C0EBFCD88", "8D81803C0EBFCD88", True),  # long id exact
        ("8D81803C0EBFCD88", "0EBFCD88", True),  # short id suffix
        ("ABCDEF1234567890", "ABCDEF12", True),  # prefix (upstream form)
        (
            "8D81803C0EBFCD88",
            "9DC858229FC7DD38854AE2D88D81803C0EBFCD88",
            True,
        ),  # full fingerprint ends with the id
        ("8D81803C0EBFCD88", "DEADBEEF00000000", False),  # no relation
        ("8d81803c0ebfcd88", "8D81803C0EBFCD88", True),  # case-insensitive
    ],
)
def test_matches_keyid_forms(existing, clean, expected):
    """The baseline's _matches_keyid: exact, suffix, prefix and fingerprint forms."""
    assert _matches_keyid(existing, clean) is expected


def test_clean_keyid_strips_prefix_and_uppercases():
    """The baseline's cleaning: 0x/0X prefixes dropped, the rest uppercased."""
    assert _clean_keyid("0xabcdef12") == "ABCDEF12"
    assert _clean_keyid("0Xabcdef12") == "ABCDEF12"
    assert _clean_keyid("abcdef12") == "ABCDEF12"


async def test_keyring_file_exists_seam_reads_existing_files():
    """The private probe shares the files.FileExists seam: membership in
    existing_files, no shell."""
    host = SimulatedHost(name="h", existing_files={KEYRING_DEST})
    assert await _KeyringFileExists.process(host, KEYRING_DEST) is True
    assert await _KeyringFileExists.process(host, VENDOR_DEST) is False


async def test_keyring_file_exists_real_transport_probe():
    """Over the real transport the probe is ``test -e <path> && echo yes``;
    a missing file's non-zero exit maps to an empty stdout and False."""
    present = CannedShellHost("yes\n")
    assert await _KeyringFileExists.process(present, KEYRING_DEST) is True
    assert present.last_shell == f"test -e {KEYRING_DEST} && echo yes"
    assert await _KeyringFileExists.process(CannedShellHost(""), KEYRING_DEST) is False
    unsafe = "/etc/apt/my key;rm.gpg"
    unsafe_present = CannedShellHost("yes\n")
    assert await _KeyringFileExists.process(unsafe_present, unsafe) is True
    assert unsafe_present.last_shell == f"test -e {shlex.quote(unsafe)} && echo yes"


async def test_gpg_key_op_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already strips
    the name/sudo meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h")
    stream = io.BytesIO(GPG_KEY_BYTES)
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in gpg.key(ctx, src=stream, dest=KEYRING_DEST, future_flag=True)
    ]
    assert commands == [
        GpgKeyUploadCommand(src=stream, dest=KEY_SPOOL),
        GpgKeyInstallCommand(spool=KEY_SPOOL, dest=KEYRING_DEST),
    ]


async def test_gpg_key_simulated_seam_spools_then_installs():
    """send_command maps the transfer onto remote_files (via put_file) and the
    install onto the keyring path while clearing the spool file. The keyring
    also lands in existing_files, file_stats (root, mode 644) and gpg_keyrings
    (an entry with empty keys -- key material is not modeled), so every
    consulted fact stays consistent."""
    host = SimulatedHost(name="h")
    stream = io.BytesIO(GPG_KEY_BYTES)
    await send_command(host, GpgKeyUploadCommand(src=stream, dest=KEY_SPOOL))
    assert host.remote_files[KEY_SPOOL] == GPG_KEY_BYTES
    await send_command(
        host, GpgKeyInstallCommand(spool=KEY_SPOOL, dest=KEYRING_DEST)
    )
    assert host.remote_files[KEYRING_DEST] == GPG_KEY_BYTES
    assert KEY_SPOOL not in host.remote_files
    assert KEYRING_DEST in host.existing_files
    assert host.file_stats[KEYRING_DEST] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(GPG_KEY_BYTES),
    }
    assert host.gpg_keyrings == [
        {"path": KEYRING_DEST, "format": "gpg", "keys": []}
    ]


async def test_gpg_key_simulated_seam_remove_clears_every_store():
    """The whole-file removal mutator drops the file from remote_files,
    existing_files, file_stats and gpg_keyrings together."""
    host = SimulatedHost(
        name="h",
        remote_files={VENDOR_DEST: GPG_KEY_BYTES},
        existing_files={VENDOR_DEST},
        file_stats={VENDOR_DEST: {"user": "root", "group": "root", "mode": 644, "size": 1}},
        gpg_keyrings=[VENDOR_KEYRING],
    )
    await send_command(host, GpgKeyRemoveCommand(path=VENDOR_DEST))
    assert VENDOR_DEST not in host.remote_files
    assert VENDOR_DEST not in host.existing_files
    assert VENDOR_DEST not in host.file_stats
    assert host.gpg_keyrings == []


async def test_gpg_key_simulated_seam_selective_delete_then_cleanup():
    """A selective delete drops only the named keys; the cleanup removes the
    file only once the last key is gone (a surviving key keeps the file)."""
    survivor = {
        "id": "111111111111AAAA",
        "validity": "-",
        "length": 4096,
        "fingerprint": "111111111111AAAA222222222222BBBB33333333",
    }
    keyring = {"path": VENDOR_DEST, "format": "gpg", "keys": [VENDOR_KEY, survivor]}
    host = SimulatedHost(
        name="h",
        remote_files={VENDOR_DEST: GPG_KEY_BYTES},
        existing_files={VENDOR_DEST},
        gpg_keyrings=[keyring],
    )
    await send_command(
        host,
        GpgKeyDeleteKeysCommand(
            keyring=VENDOR_DEST, fingerprints=(VENDOR_KEY["fingerprint"],)
        ),
    )
    await send_command(host, GpgKeyEmptyCleanupCommand(keyring=VENDOR_DEST))
    assert host.gpg_keyrings == [
        {"path": VENDOR_DEST, "format": "gpg", "keys": [survivor]}
    ]
    assert VENDOR_DEST in host.existing_files  # surviving key keeps the file

    await send_command(
        host,
        GpgKeyDeleteKeysCommand(
            keyring=VENDOR_DEST, fingerprints=(survivor["fingerprint"],)
        ),
    )
    await send_command(host, GpgKeyEmptyCleanupCommand(keyring=VENDOR_DEST))
    assert host.gpg_keyrings == []
    assert VENDOR_DEST not in host.existing_files
    assert VENDOR_DEST not in host.remote_files


async def test_gpg_key_end_to_end_installs_over_run():
    """Through run(): the apply phase spools the stream by scp then installs it,
    so the simulated host holds the keyring file and the spool file is gone.
    The stream is one object captured by the deploy closure, so both phases
    pass the identical object and the determinism guard holds. The log shows
    the transfer unprivileged and only the install elevated."""
    stream = io.BytesIO(GPG_KEY_BYTES)

    def key_deploy(host):
        yield op(gpg.key, name="Add vendor GPG key", src=stream, dest=KEYRING_DEST, sudo=True)

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], key_deploy, host_factory=lambda entry: host
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        GpgKeyUploadCommand(src=stream, dest=KEY_SPOOL),
        GpgKeyInstallCommand(spool=KEY_SPOOL, dest=KEYRING_DEST),
    )
    assert host.remote_files[KEYRING_DEST] == GPG_KEY_BYTES
    assert KEY_SPOOL not in host.remote_files
    assert KEYRING_DEST in host.existing_files
    log = format_log(report, show_commands=True)
    assert f"    $ scp <stream> -> {KEY_SPOOL}" in log
    assert "    $ sudo sh -c " in log
    plan = format_plan(plans)
    assert f"install GPG key from <stream> to {KEYRING_DEST}" in plan


async def test_gpg_key_end_to_end_second_install_is_noop_in_apply():
    """Two identical installs in one deploy: the prepare plan shows both
    changed (the shared prepare cache never sees the first install), but the
    apply log's fresh per-step cache sees the installed file and reports the
    second as a no-op -- the existence idempotence observed end to end."""
    stream = io.BytesIO(GPG_KEY_BYTES)

    def key_deploy(host):
        yield op(gpg.key, name="Install once", src=stream, dest=KEYRING_DEST, sudo=True)
        yield op(gpg.key, name="Install twice", src=stream, dest=KEYRING_DEST, sudo=True)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], key_deploy)
    assert plans["h"][0].changed
    assert plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert not second.changed
    assert second.commands == ()
    assert second.reason == f"GPG keyring {KEYRING_DEST} already exists"


async def test_gpg_key_end_to_end_removal_over_run():
    """A seeded keyring file is removed through run(), and a second identical
    removal in the same deploy is a no-op in the apply log (the probe sees the
    file gone)."""

    def remove_deploy(host):
        yield op(gpg.key, name="Remove keyring", dest=KEYRING_DEST, present=False, sudo=True)
        yield op(gpg.key, name="Remove again", dest=KEYRING_DEST, present=False, sudo=True)

    host = SimulatedHost(
        name="h",
        remote_files={KEYRING_DEST: GPG_KEY_BYTES},
        existing_files={KEYRING_DEST},
    )
    runtimes, plans = await run_prepare([host], remove_deploy)
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert first.commands == (GpgKeyRemoveCommand(path=KEYRING_DEST),)
    assert not second.changed
    assert KEYRING_DEST not in host.existing_files
    assert KEYRING_DEST not in host.remote_files
    log = format_log(report, show_commands=True)
    assert f"    $ sudo rm -f {KEYRING_DEST}" in log


async def test_gpg_key_dry_run_plans_without_installing():
    """dry=True materializes the plan (changed, two commands) but sends
    nothing, so no keyring file and no spool file is written."""
    stream = io.BytesIO(GPG_KEY_BYTES)

    def key_deploy(host):
        yield op(gpg.key, name="Add vendor GPG key", src=stream, dest=KEYRING_DEST, sudo=True)

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        key_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert len(planned.commands) == 2
    assert host.remote_files == {}
    assert host.existing_files == set()


async def test_gpg_key_fresh_stream_per_phase_trips_determinism():
    """The stream is compared by identity, so a deploy that builds a new one per
    invocation diverges between the prepare and apply phases and the guard
    raises -- the reason the example hoists its stream to a module constant."""

    def key_deploy(host):
        yield op(
            gpg.key,
            name="Add vendor GPG key",
            src=io.BytesIO(GPG_KEY_BYTES),
            dest=KEYRING_DEST,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], key_deploy)
    with pytest.raises(DeterminismError):
        await run_apply(runtimes, plans=plans)


DEARMOR_SRC = "/tmp/test.asc"


DEARMOR_DEST = "/tmp/test.gpg"


def test_gpg_dearmor_command_shell_and_elevation():
    """The conversion wraps mkdir, gpg --batch --yes --dearmor (the baseline's
    basic fixture command, plus ``--yes`` so the stateless conversion
    overwrites an existing output instead of failing on it) and chmod in
    one ``sh -c`` so every step elevates together."""
    cmd = GpgDearmorCommand(src=DEARMOR_SRC, dest=DEARMOR_DEST)
    shell = cmd.shell()
    assert shell.startswith("sh -c ")
    inner = shlex.split(shell)[2]
    assert inner == (
        f"mkdir -p /tmp && gpg --batch --yes --dearmor -o {DEARMOR_DEST} {DEARMOR_SRC}"
        f" && chmod 0644 {DEARMOR_DEST}"
    )
    assert command_shell(cmd, sudo=True).startswith("sudo sh -c ")
    assert command_shell(cmd, su=True) == f"su -c {shlex.quote(shell)}"


def test_gpg_dearmor_command_quotes_unsafe_paths():
    """Both remote paths and the mkdir parent are shell-quoted."""
    cmd = GpgDearmorCommand(src="/tmp/my key.asc", dest="/tmp/out dir/key.gpg")
    inner = shlex.split(cmd.shell())[2]
    assert f"mkdir -p {shlex.quote('/tmp/out dir')}" in inner
    assert f"-o {shlex.quote('/tmp/out dir/key.gpg')} {shlex.quote('/tmp/my key.asc')}" in inner
    assert f"chmod 0644 {shlex.quote('/tmp/out dir/key.gpg')}" in inner


async def test_gpg_dearmor_op_absorbs_unknown_kwargs():
    """``**kwargs`` absorbs the baseline's global arguments (op() strips the
    name/sudo meta-parameters)."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in gpg.dearmor(
            ctx, src=DEARMOR_SRC, dest=DEARMOR_DEST, future_flag=True
        )
    ]
    assert commands == [GpgDearmorCommand(src=DEARMOR_SRC, dest=DEARMOR_DEST)]


async def test_gpg_dearmor_simulated_seam_copies_remote_content():
    """send_command maps the conversion onto a remote-to-remote copy: the src
    stays, the dest gains the bytes plus existing_files/file_stats/gpg_keyrings
    entries (the simulation models no actual dearmoring)."""
    host = SimulatedHost(name="h", remote_files={DEARMOR_SRC: GPG_KEY_BYTES})
    await send_command(host, GpgDearmorCommand(src=DEARMOR_SRC, dest=DEARMOR_DEST))
    assert host.remote_files[DEARMOR_SRC] == GPG_KEY_BYTES
    assert host.remote_files[DEARMOR_DEST] == GPG_KEY_BYTES
    assert DEARMOR_DEST in host.existing_files
    assert host.file_stats[DEARMOR_DEST]["mode"] == 644
    assert host.gpg_keyrings == [{"path": DEARMOR_DEST, "format": "gpg", "keys": []}]


async def test_gpg_dearmor_end_to_end_over_run():
    """Through run(): the stateless conversion always applies, writing the
    dest from the seeded src; the log shows the elevated sh -c chain."""

    def dearmor_deploy(host):
        yield op(
            gpg.dearmor, name="Convert key to binary", src=DEARMOR_SRC, dest=DEARMOR_DEST
        )

    host = SimulatedHost(name="h", remote_files={DEARMOR_SRC: GPG_KEY_BYTES})
    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], dearmor_deploy, host_factory=lambda entry: host
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (GpgDearmorCommand(src=DEARMOR_SRC, dest=DEARMOR_DEST),)
    assert host.remote_files[DEARMOR_DEST] == GPG_KEY_BYTES
    assert f"    $ {GpgDearmorCommand(src=DEARMOR_SRC, dest=DEARMOR_DEST).shell()}" in (
        format_log(report, show_commands=True)
    )


async def test_gpg_dearmor_dry_run_sends_nothing():
    """dry=True plans the conversion but writes no dest file."""

    def dearmor_deploy(host):
        yield op(
            gpg.dearmor, name="Convert key to binary", src=DEARMOR_SRC, dest=DEARMOR_DEST
        )

    host = SimulatedHost(name="h", remote_files={DEARMOR_SRC: GPG_KEY_BYTES})
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        dearmor_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert DEARMOR_DEST not in host.remote_files


def test_gpg_import_upload_command_renders_as_an_unprivileged_scp():
    """The import spool transfer has no shell(); it renders via __str__ and is
    never elevated, even under a sudo-flagged request."""
    stream = io.BytesIO(GPG_KEY_BYTES)
    cmd = GpgImportUploadCommand(src=stream, dest=IMPORT_SPOOL)
    assert not hasattr(cmd, "shell")
    assert str(cmd) == f"scp <stream> -> {IMPORT_SPOOL}"
    assert command_shell(cmd, sudo=True) == f"scp <stream> -> {IMPORT_SPOOL}"


def test_gpg_import_command_shell_and_elevation():
    """The import wraps gpg --batch --yes --import and the spool cleanup in one
    sh -c so both steps run at the request's privilege."""
    cmd = GpgImportCommand(spool=IMPORT_SPOOL)
    shell = cmd.shell()
    assert shell.startswith("sh -c ")
    assert shlex.split(shell)[2] == (
        f"gpg --batch --yes --import {IMPORT_SPOOL} && rm -rf {IMPORT_SPOOL_DIR}"
    )
    assert command_shell(cmd, sudo=True).startswith("sudo sh -c ")
    assert command_shell(cmd, su=True) == f"su -c {shlex.quote(shell)}"
    unsafe = "/tmp/my spool;rm.gpg"
    assert shlex.quote(unsafe) in GpgImportCommand(spool=unsafe).shell()


async def test_gpg_import_key_op_absorbs_unknown_kwargs():
    """``**kwargs`` absorbs the baseline's global arguments."""
    host = SimulatedHost(name="h")
    stream = io.BytesIO(GPG_KEY_BYTES)
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in gpg.import_key(ctx, src=stream, future_flag=True)]
    spool = _import_spool_path()
    assert commands == [
        GpgImportUploadCommand(src=stream, dest=spool),
        GpgImportCommand(spool=spool),
    ]


async def test_gpg_import_key_simulated_seam_adds_a_stub_key():
    """send_command maps the pair onto spool-then-import: the spool is gone and
    a content-hash stub key lands in gpg_keys; re-importing the same bytes
    adds no duplicate."""
    host = SimulatedHost(name="h")
    stream = io.BytesIO(GPG_KEY_BYTES)
    await send_command(host, GpgImportUploadCommand(src=stream, dest=IMPORT_SPOOL))
    await send_command(host, GpgImportCommand(spool=IMPORT_SPOOL))
    assert IMPORT_SPOOL not in host.remote_files
    fingerprint = hashlib.sha256(GPG_KEY_BYTES).hexdigest().upper()[:40]
    assert host.gpg_keys == [
        {
            "id": fingerprint[-16:],
            "validity": "u",
            "length": 4096,
            "fingerprint": fingerprint,
            "subkeys": [],
        }
    ]
    await send_command(host, GpgImportUploadCommand(src=stream, dest=IMPORT_SPOOL))
    await send_command(host, GpgImportCommand(spool=IMPORT_SPOOL))
    assert len(host.gpg_keys) == 1


async def test_gpg_import_key_end_to_end_second_import_with_keyid_is_noop():
    """Two keyid-guarded imports of the same stream: the prepare plan shows
    both changed, but the apply log's fresh per-step cache sees the stub key
    the first import added (the keyid names its content-hash fingerprint)."""
    stream = io.BytesIO(GPG_KEY_BYTES)
    fingerprint = hashlib.sha256(GPG_KEY_BYTES).hexdigest().upper()[:40]

    def import_deploy(host):
        yield op(gpg.import_key, name="Import once", src=stream, keyid=fingerprint)
        yield op(gpg.import_key, name="Import twice", src=stream, keyid=fingerprint)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], import_deploy)
    assert plans["h"][0].changed
    assert plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert not second.changed
    assert second.reason == f"GPG key {fingerprint} already imported"
    log = format_log(report, show_commands=True)
    assert f"    $ scp <stream> -> {IMPORT_SPOOL}" in log


async def test_gpg_import_key_dry_run_sends_nothing():
    """dry=True plans the import but stores no spool file and no key."""
    stream = io.BytesIO(GPG_KEY_BYTES)

    def import_deploy(host):
        yield op(gpg.import_key, name="Import key", src=stream, sudo=True)

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        import_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert len(planned.commands) == 2
    assert host.remote_files == {}
    assert host.gpg_keys == []


async def test_gpg_import_key_fresh_stream_per_phase_trips_determinism():
    """A fresh stream per invocation diverges between the phases and the
    determinism guard raises."""

    def import_deploy(host):
        yield op(gpg.import_key, name="Import key", src=io.BytesIO(GPG_KEY_BYTES))

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], import_deploy)
    with pytest.raises(DeterminismError):
        await run_apply(runtimes, plans=plans)


def test_import_spool_path_is_dest_scoped():
    """With dest the spool directory derives from the keyring path, so two
    dests never share (and clobber) one spool; without it the fixed keychain
    constant is kept."""
    assert _import_spool_path() == IMPORT_SPOOL
    assert _import_spool_path(KEYRING_DEST) == KEYRING_IMPORT_SPOOL
    assert _import_spool_path(VENDOR_DEST) != KEYRING_IMPORT_SPOOL


def test_gpg_import_command_keyring_shell_and_elevation():
    """With keyring the import is scoped to that one file: mkdir the parent,
    gpg --no-default-keyring --keyring --import (an additive merge), chmod
    0644 and the spool cleanup, all in one sh -c so every step elevates."""
    cmd = GpgImportCommand(spool=KEYRING_IMPORT_SPOOL, keyring=KEYRING_DEST)
    shell = cmd.shell()
    assert shell.startswith("sh -c ")
    assert shlex.split(shell)[2] == (
        "mkdir -p /etc/apt/keyrings && "
        f"mkdir -p -m 700 {KEYRING_IMPORT_SPOOL_DIR}/gnupg && "
        f"GNUPGHOME={KEYRING_IMPORT_SPOOL_DIR}/gnupg gpg --batch --yes "
        f"--no-default-keyring --keyring {KEYRING_DEST} --import {KEYRING_IMPORT_SPOOL}"
        f" && chmod 0644 {KEYRING_DEST} && rm -rf {KEYRING_IMPORT_SPOOL_DIR}"
    )
    assert command_shell(cmd, sudo=True).startswith("sudo sh -c ")
    assert command_shell(cmd, su=True) == f"su -c {shlex.quote(shell)}"


def test_gpg_import_command_keyring_isolates_keyboxd_configuration():
    """A private GNUPGHOME keeps host-level use-keyboxd from ignoring --keyring.

    Alpine's system common.conf enables keyboxd, where gpg 2.4 ignores explicit
    --keyring files. The empty private home neither inherits that configuration
    nor enables keyboxd itself, and normal spool cleanup removes it afterwards.
    """
    cmd = GpgImportCommand(spool=KEYRING_IMPORT_SPOOL, keyring=KEYRING_DEST)
    inner = shlex.split(cmd.shell())[2]
    home = f"{KEYRING_IMPORT_SPOOL_DIR}/gnupg"
    assert f"mkdir -p -m 700 {home}" in inner
    assert f"GNUPGHOME={home} gpg --batch --yes --no-default-keyring" in inner
    assert f"--keyring {KEYRING_DEST} --import {KEYRING_IMPORT_SPOOL}" in inner
    assert f"rm -rf {KEYRING_IMPORT_SPOOL_DIR}" in inner
    # GnuPG 2.4 rejects --no-keyboxd/--no-use-keyboxd; isolation must not rely
    # on either nonexistent option.
    assert "--no-keyboxd" not in inner
    assert "--no-use-keyboxd" not in inner
    # Default-keychain imports must keep using the executing user's home.
    default_inner = shlex.split(GpgImportCommand(spool=IMPORT_SPOOL).shell())[2]
    assert "GNUPGHOME" not in default_inner
    assert "--no-default-keyring" not in default_inner


def test_gpg_import_command_keyring_quotes_unsafe_paths():
    """An unsafe keyring path is quoted in the --keyring operand, the chmod
    operand and the mkdir parent."""
    dest = "/etc/apt/keyrings/my key;rm.gpg"
    spool = _import_spool_path(dest)
    inner = shlex.split(GpgImportCommand(spool=spool, keyring=dest).shell())[2]
    quoted = shlex.quote(dest)
    assert f"--keyring {quoted} --import" in inner
    assert f"chmod 0644 {quoted}" in inner
    assert "mkdir -p /etc/apt/keyrings" in inner


async def test_gpg_import_key_simulated_seam_accumulates_into_the_keyring():
    """A keyring import appends: the seeded key survives, the stub key joins
    it, the file bytes grow by the imported body and the default keychain is
    untouched; re-importing the same bytes adds no duplicate."""
    host = SimulatedHost(
        name="h",
        gpg_keyrings=[{"path": VENDOR_DEST, "format": "gpg", "keys": [VENDOR_KEY]}],
        remote_files={VENDOR_DEST: b"existing keyring bytes"},
    )
    stream = io.BytesIO(GPG_KEY_BYTES)
    spool = _import_spool_path(VENDOR_DEST)
    await send_command(host, GpgImportUploadCommand(src=stream, dest=spool))
    await send_command(host, GpgImportCommand(spool=spool, keyring=VENDOR_DEST))
    assert spool not in host.remote_files
    fingerprint = hashlib.sha256(GPG_KEY_BYTES).hexdigest().upper()[:40]
    (entry,) = host.gpg_keyrings
    assert entry["path"] == VENDOR_DEST
    assert entry["keys"][0] == VENDOR_KEY
    assert entry["keys"][1] == {
        "id": fingerprint[-16:],
        "validity": "u",
        "length": 4096,
        "fingerprint": fingerprint,
        "subkeys": [],
    }
    merged = b"existing keyring bytes" + GPG_KEY_BYTES
    assert host.remote_files[VENDOR_DEST] == merged
    assert VENDOR_DEST in host.existing_files
    assert host.file_stats[VENDOR_DEST]["size"] == len(merged)
    assert host.gpg_keys == []
    await send_command(host, GpgImportUploadCommand(src=stream, dest=spool))
    await send_command(host, GpgImportCommand(spool=spool, keyring=VENDOR_DEST))
    assert len(entry["keys"]) == 2
    assert host.remote_files[VENDOR_DEST] == merged


async def test_gpg_import_key_simulated_seam_creates_the_keyring_entry():
    """Importing into an unseeded keyring path creates the gpg_keyrings entry
    (format from the extension) and stores the bytes."""
    host = SimulatedHost(name="h")
    stream = io.BytesIO(GPG_KEY_BYTES)
    spool = _import_spool_path(KEYRING_DEST)
    await send_command(host, GpgImportUploadCommand(src=stream, dest=spool))
    await send_command(host, GpgImportCommand(spool=spool, keyring=KEYRING_DEST))
    (entry,) = host.gpg_keyrings
    assert entry["path"] == KEYRING_DEST
    assert entry["format"] == "gpg"
    assert len(entry["keys"]) == 1
    assert host.remote_files[KEYRING_DEST] == GPG_KEY_BYTES
    assert host.gpg_keys == []


async def test_gpg_import_key_dest_end_to_end_second_import_is_noop():
    """Two dest+keyid imports of the same stream: the prepare plan shows both
    changed, but the apply log's fresh per-step cache sees the stub key the
    first import added to the keyring entry (the keyid names its content-hash
    fingerprint), and the file bytes accumulate exactly once."""
    stream = io.BytesIO(GPG_KEY_BYTES)
    fingerprint = hashlib.sha256(GPG_KEY_BYTES).hexdigest().upper()[:40]

    def import_deploy(host):
        yield op(
            gpg.import_key,
            name="Import once",
            src=stream,
            keyid=fingerprint,
            dest=KEYRING_DEST,
            sudo=True,
        )
        yield op(
            gpg.import_key,
            name="Import twice",
            src=stream,
            keyid=fingerprint,
            dest=KEYRING_DEST,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], import_deploy)
    assert plans["h"][0].changed
    assert plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert not second.changed
    assert second.reason == f"GPG key {fingerprint} already imported into {KEYRING_DEST}"
    assert host.remote_files[KEYRING_DEST] == GPG_KEY_BYTES
    log = format_log(report, show_commands=True)
    assert f"    $ scp <stream> -> {KEYRING_IMPORT_SPOOL}" in log
    assert "sudo sh -c " in log


EXPORT_DEST = "/tmp/exported.gpg"


@pytest.mark.parametrize(
    ("armor", "secret", "expected"),
    [
        (False, False, "gpg --batch --yes --export ABCDEF12 > /tmp/exported.gpg"),
        (True, False, "gpg --batch --yes --armor --export ABCDEF12 > /tmp/exported.gpg"),
        (
            False,
            True,
            (
                "gpg --batch --yes --pinentry-mode loopback --export-secret-keys"
                " ABCDEF12 > /tmp/exported.gpg"
            ),
        ),
        (
            True,
            True,
            (
                "gpg --batch --yes --armor --pinentry-mode loopback --export-secret-keys"
                " ABCDEF12 > /tmp/exported.gpg"
            ),
        ),
    ],
)
def test_gpg_export_command_shell_variants(armor, secret, expected):
    """The export renders mkdir plus the redirecting gpg in one sh -c; armor
    and secret (with its fail-fast loopback pinentry) toggle their flags."""
    cmd = GpgExportCommand(keyid="ABCDEF12", dest=EXPORT_DEST, armor=armor, secret=secret)
    shell = cmd.shell()
    assert shell.startswith("sh -c ")
    assert shlex.split(shell)[2] == f"mkdir -p /tmp && {expected}"
    assert command_shell(cmd, sudo=True).startswith("sudo sh -c ")
    assert command_shell(cmd, su=True) == f"su -c {shlex.quote(shell)}"


def test_gpg_export_command_quotes_unsafe_values():
    """A keyid or dest with shell metacharacters is quoted everywhere."""
    cmd = GpgExportCommand(keyid="a b;rm", dest="/tmp/my key.gpg")
    inner = shlex.split(cmd.shell())[2]
    assert f"--export {shlex.quote('a b;rm')} > {shlex.quote('/tmp/my key.gpg')}" in inner


async def test_gpg_export_key_op_absorbs_unknown_kwargs():
    """``**kwargs`` absorbs the baseline's global arguments; armor/secret ride into
    the descriptor."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in gpg.export_key(
            ctx, keyid="ABCDEF12", dest=EXPORT_DEST, armor=True, secret=True, future_flag=1
        )
    ]
    assert commands == [
        GpgExportCommand(keyid="ABCDEF12", dest=EXPORT_DEST, armor=True, secret=True)
    ]


async def test_gpg_export_key_simulated_seam_writes_a_placeholder_file():
    """send_command stores a deterministic placeholder export (no key material
    is modeled) visible to the existence/content seams, but not gpg_keyrings."""
    host = SimulatedHost(name="h")
    await send_command(
        host, GpgExportCommand(keyid="ABCDEF12", dest=EXPORT_DEST, armor=True)
    )
    data = host.remote_files[EXPORT_DEST]
    assert b"BEGIN PGP PUBLIC KEY BLOCK" in data
    assert b"simulated export of ABCDEF12" in data
    assert EXPORT_DEST in host.existing_files
    assert host.file_stats[EXPORT_DEST]["size"] == len(data)
    assert host.gpg_keyrings == []
    await send_command(
        host, GpgExportCommand(keyid="ABCDEF12", dest=EXPORT_DEST, armor=True, secret=True)
    )
    assert b"BEGIN PGP PRIVATE KEY BLOCK" in host.remote_files[EXPORT_DEST]


async def test_gpg_export_key_end_to_end_over_run():
    """Through run(): the stateless export always applies; the log shows the
    elevated sh -c chain and a second export in the deploy stays changed."""

    def export_deploy(host):
        yield op(gpg.export_key, name="Export once", keyid="ABCDEF12", dest=EXPORT_DEST, sudo=True)
        yield op(gpg.export_key, name="Export twice", keyid="ABCDEF12", dest=EXPORT_DEST, sudo=True)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], export_deploy)
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert second.changed  # stateless: no idempotence to observe
    assert EXPORT_DEST in host.remote_files
    assert "    $ sudo sh -c " in format_log(report, show_commands=True)


async def test_gpg_export_key_dry_run_sends_nothing():
    """dry=True plans the export but writes no file."""

    def export_deploy(host):
        yield op(gpg.export_key, name="Export key", keyid="ABCDEF12", dest=EXPORT_DEST)

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        export_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert EXPORT_DEST not in host.remote_files


@pytest.mark.parametrize(
    ("secret", "action"),
    [(False, "--delete-keys"), (True, "--delete-secret-and-public-keys")],
)
def test_gpg_delete_key_command_shell_and_elevation(secret, action):
    """A single gpg invocation with --batch --yes; secret deletes both halves.
    A bare sudo prefix elevates the whole command."""
    cmd = GpgDeleteKeyCommand(fingerprint=VENDOR_KEY["fingerprint"], secret=secret)
    shell = cmd.shell()
    assert shell == f"gpg --batch --yes {action} {VENDOR_KEY['fingerprint']}"
    assert command_shell(cmd, sudo=True) == f"sudo {shell}"
    assert command_shell(cmd, su=True) == f"su -c {shlex.quote(shell)}"


async def test_gpg_delete_key_op_absorbs_unknown_kwargs():
    """``**kwargs`` absorbs the baseline's global arguments."""
    host = SimulatedHost(name="h", gpg_keys=[VENDOR_KEY])
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in gpg.delete_key(ctx, keyid="ABCDEF12", future_flag=True)]
    assert commands == [GpgDeleteKeyCommand(fingerprint=VENDOR_KEY["fingerprint"])]


async def test_gpg_delete_key_simulated_seam_prunes_keychain_and_trust():
    """A public delete drops the key from gpg_keys and its ownertrust, keeping
    the secret half; a secret delete drops both halves."""
    trust = {"fingerprint": VENDOR_KEY["fingerprint"], "ownertrust": 4, "level": "full"}
    host = SimulatedHost(
        name="h",
        gpg_keys=[VENDOR_KEY],
        gpg_secret_keys=[VENDOR_KEY],
        gpg_trust=[trust],
    )
    await send_command(
        host, GpgDeleteKeyCommand(fingerprint=VENDOR_KEY["fingerprint"])
    )
    assert host.gpg_keys == []
    assert host.gpg_secret_keys == [VENDOR_KEY]  # public-only keeps the secret
    assert host.gpg_trust == []

    host = SimulatedHost(name="h", gpg_keys=[VENDOR_KEY], gpg_secret_keys=[VENDOR_KEY])
    await send_command(
        host, GpgDeleteKeyCommand(fingerprint=VENDOR_KEY["fingerprint"], secret=True)
    )
    assert host.gpg_keys == []
    assert host.gpg_secret_keys == []


async def test_gpg_delete_key_end_to_end_second_delete_is_noop():
    """Two identical deletes: both plan changed, the apply log's fresh cache
    sees the key gone after the first."""

    def delete_deploy(host):
        yield op(gpg.delete_key, name="Delete once", keyid="ABCDEF12", sudo=True)
        yield op(gpg.delete_key, name="Delete twice", keyid="ABCDEF12", sudo=True)

    host = SimulatedHost(name="h", gpg_keys=[VENDOR_KEY])
    runtimes, plans = await run_prepare([host], delete_deploy)
    assert plans["h"][0].changed
    assert plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert not second.changed
    assert second.reason == "GPG key ABCDEF12 already absent"
    assert host.gpg_keys == []
    assert (
        f"    $ sudo gpg --batch --yes --delete-keys {VENDOR_KEY['fingerprint']}"
        in format_log(report, show_commands=True)
    )


async def test_gpg_delete_key_dry_run_sends_nothing():
    """dry=True plans the delete but the key stays."""

    def delete_deploy(host):
        yield op(gpg.delete_key, name="Delete key", keyid="ABCDEF12")

    host = SimulatedHost(name="h", gpg_keys=[VENDOR_KEY])
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        delete_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert host.gpg_keys == [VENDOR_KEY]


GEN_UID = "Kim Jarvis <kim@example.com>"


def test_gpg_gen_key_command_shell_and_elevation():
    """The batch block is printf-fed into gpg --batch --gen-key inside one
    sh -c; every parameter line is quoted and %no-protection closes it."""
    cmd = GpgGenKeyCommand(
        real_name="Kim Jarvis", email="kim@example.com", algo="rsa", length=4096, expire="never"
    )
    shell = cmd.shell()
    assert shell.startswith("sh -c ")
    inner = shlex.split(shell)[2]
    assert inner == (
        "printf '%s\\n' 'Key-Type: rsa' 'Key-Length: 4096' 'Name-Real: Kim Jarvis'"
        " 'Name-Email: kim@example.com' 'Expire-Date: never' %no-protection"
        " | gpg --batch --gen-key"
    )
    assert command_shell(cmd, sudo=True).startswith("sudo sh -c ")
    assert command_shell(cmd, su=True) == f"su -c {shlex.quote(shell)}"


def test_gpg_gen_key_command_quotes_unsafe_parameters():
    """A name/email with shell metacharacters stays one quoted printf operand
    (the round-trip through sh -c preserves it verbatim)."""
    cmd = GpgGenKeyCommand(
        real_name="A B'c", email="e(x)@x.com", algo="rsa", length=2048, expire="1y"
    )
    inner = shlex.split(cmd.shell())[2]
    operands = shlex.split(inner.split(" | ")[0])
    assert "Name-Real: A B'c" in operands
    assert "Name-Email: e(x)@x.com" in operands
    assert "Key-Length: 2048" in operands
    assert "Expire-Date: 1y" in operands


async def test_gpg_gen_key_op_absorbs_unknown_kwargs():
    """``**kwargs`` absorbs the baseline's global arguments; algo/length/expire ride
    into the descriptor."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in gpg.gen_key(
            ctx,
            real_name="Kim Jarvis",
            email="kim@example.com",
            algo="eddsa",
            length=2048,
            expire="2y",
            future_flag=True,
        )
    ]
    assert commands == [
        GpgGenKeyCommand(
            real_name="Kim Jarvis", email="kim@example.com", algo="eddsa", length=2048, expire="2y"
        )
    ]


async def test_gpg_gen_key_name_meta_parameter_does_not_collide():
    """op() reserves ``name`` as the request label: the operation's parameter
    is ``real_name``, so a labelled request keeps both distinct -- the label
    names the plan entry while real_name reaches the batch block."""

    def gen_deploy(host):
        yield op(
            gpg.gen_key,
            name="Generate the demo key",
            real_name="Kim Jarvis",
            email="kim@example.com",
        )

    host = SimulatedHost(name="h")
    _runtimes, plans = await run_prepare([host], gen_deploy)
    (planned,) = plans["h"]
    assert planned.request.name == "Generate the demo key"
    assert planned.changed
    (cmd,) = planned.commands
    assert cmd == GpgGenKeyCommand(
        real_name="Kim Jarvis", email="kim@example.com", algo="rsa", length=4096, expire="never"
    )


async def test_gpg_gen_key_simulated_seam_creates_both_halves_and_trust():
    """send_command appends the stub key to gpg_keys and gpg_secret_keys plus
    the ultimate ownertrust a fresh own key exports; a repeat adds nothing."""
    host = SimulatedHost(name="h")
    cmd = GpgGenKeyCommand(
        real_name="Kim Jarvis", email="kim@example.com", algo="rsa", length=4096, expire="never"
    )
    await send_command(host, cmd)
    fingerprint = hashlib.sha256(GEN_UID.encode()).hexdigest().upper()[:40]
    (key,) = host.gpg_keys
    assert key["uid"] == GEN_UID
    assert key["fingerprint"] == fingerprint
    assert key["length"] == 4096
    assert host.gpg_secret_keys == [key]
    assert host.gpg_secret_keys[0] is not host.gpg_keys[0]  # separate dicts
    assert host.gpg_trust == [
        {"fingerprint": fingerprint, "ownertrust": 6, "level": "ultimate"}
    ]
    await send_command(host, cmd)
    assert len(host.gpg_keys) == 1
    assert len(host.gpg_trust) == 1


async def test_gpg_gen_key_end_to_end_second_generation_is_noop():
    """Two identical generations: both plan changed, the apply log's fresh
    cache sees the uid the first generation created."""

    def gen_deploy(host):
        yield op(gpg.gen_key, name="Gen once", real_name="Kim Jarvis", email="kim@example.com")
        yield op(gpg.gen_key, name="Gen twice", real_name="Kim Jarvis", email="kim@example.com")

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], gen_deploy)
    assert plans["h"][0].changed
    assert plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert not second.changed
    assert second.reason == f"GPG key for {GEN_UID} already exists"
    assert len(host.gpg_keys) == 1


async def test_gpg_gen_key_dry_run_sends_nothing():
    """dry=True plans the generation but the keychain stays empty."""

    def gen_deploy(host):
        yield op(gpg.gen_key, name="Gen key", real_name="Kim Jarvis", email="kim@example.com")

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        gen_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert host.gpg_keys == []


TRUST_FPR = VENDOR_KEY["fingerprint"]


def test_gpg_trust_command_shell_and_elevation():
    """One FPR:N: line printf-fed into gpg --batch --import-ownertrust inside
    one sh -c so the pipeline runs at the request's privilege."""
    cmd = GpgTrustCommand(fingerprint=TRUST_FPR, ownertrust=6)
    shell = cmd.shell()
    assert shell.startswith("sh -c ")
    inner = shlex.split(shell)[2]
    assert inner == (
        f"printf '%s:%d:\\n' {TRUST_FPR} 6 | gpg --batch --import-ownertrust"
    )
    assert command_shell(cmd, sudo=True).startswith("sudo sh -c ")
    assert command_shell(cmd, su=True) == f"su -c {shlex.quote(shell)}"


async def test_gpg_trust_op_absorbs_unknown_kwargs():
    """``**kwargs`` absorbs the baseline's global arguments."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in gpg.trust(ctx, fingerprint=TRUST_FPR, level="full", future_flag=1)
    ]
    assert commands == [GpgTrustCommand(fingerprint=TRUST_FPR, ownertrust=4)]


async def test_gpg_trust_simulated_seam_upserts_the_assignment():
    """send_command upserts the trust entry: a new fingerprint appends, an
    existing one is rewritten in place with the new value and level name."""
    host = SimulatedHost(name="h")
    await send_command(host, GpgTrustCommand(fingerprint=TRUST_FPR, ownertrust=4))
    assert host.gpg_trust == [
        {"fingerprint": TRUST_FPR, "ownertrust": 4, "level": "full"}
    ]
    await send_command(host, GpgTrustCommand(fingerprint=TRUST_FPR, ownertrust=2))
    assert host.gpg_trust == [
        {"fingerprint": TRUST_FPR, "ownertrust": 2, "level": "never"}
    ]


async def test_gpg_trust_end_to_end_second_set_is_noop():
    """Two identical trust sets: both plan changed, the apply log's fresh
    cache reads the assignment back and reports the second unchanged."""

    def trust_deploy(host):
        yield op(gpg.trust, name="Trust once", fingerprint=TRUST_FPR, level="full")
        yield op(gpg.trust, name="Trust twice", fingerprint=TRUST_FPR, level="full")

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], trust_deploy)
    assert plans["h"][0].changed
    assert plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert not second.changed
    assert second.reason == f"GPG trust for {TRUST_FPR} already full"
    assert host.gpg_trust == [
        {"fingerprint": TRUST_FPR, "ownertrust": 4, "level": "full"}
    ]


async def test_gpg_trust_dry_run_sends_nothing():
    """dry=True plans the assignment but the trustdb stays empty."""

    def trust_deploy(host):
        yield op(gpg.trust, name="Trust key", fingerprint=TRUST_FPR, level="ultimate")

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        trust_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert host.gpg_trust == []


def test_gpg_refresh_keys_command_shell_and_elevation():
    """No ids refreshes every key; named ids append in request order, each
    quoted. A single gpg invocation elevates as a whole."""
    cmd = GpgRefreshKeysCommand()
    assert cmd.shell() == "gpg --batch --refresh-keys"
    assert command_shell(cmd, sudo=True) == "sudo gpg --batch --refresh-keys"
    assert command_shell(cmd, su=True) == f"su -c {shlex.quote(cmd.shell())}"
    named = GpgRefreshKeysCommand(keyids=("ABCDEF12", "0x1234ABCD", "a b"))
    assert named.shell() == f"gpg --batch --refresh-keys ABCDEF12 0x1234ABCD {shlex.quote('a b')}"


async def test_gpg_refresh_keys_op_accepts_tuple_keyids():
    """A tuple of keyids (the hashable form) rides into the descriptor as a
    tuple; the str and list forms are covered by the fixture cases."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in gpg.refresh_keys(ctx, keyids=("ABCDEF12", "0x1234ABCD"))
    ]
    assert commands == [GpgRefreshKeysCommand(keyids=("ABCDEF12", "0x1234ABCD"))]


async def test_gpg_refresh_keys_op_absorbs_unknown_kwargs():
    """``**kwargs`` absorbs the baseline's global arguments."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in gpg.refresh_keys(ctx, future_flag=True)]
    assert commands == [GpgRefreshKeysCommand(keyids=())]


async def test_gpg_refresh_keys_simulated_seam_is_a_tolerated_noop():
    """send_command tolerates the refresh: the simulation models no key
    material updates, so every seam stays untouched."""
    host = SimulatedHost(name="h", gpg_keys=[VENDOR_KEY])
    await send_command(host, GpgRefreshKeysCommand(keyids=("ABCDEF12",)))
    assert host.gpg_keys == [VENDOR_KEY]
    assert host.remote_files == {}


async def test_gpg_refresh_keys_end_to_end_over_run():
    """Through run(): the stateless refresh always applies -- a second one in
    the deploy stays changed -- and the log shows the elevated gpg."""

    def refresh_deploy(host):
        yield op(gpg.refresh_keys, name="Refresh once", keyids=("ABCDEF12",), sudo=True)
        yield op(gpg.refresh_keys, name="Refresh twice", keyids=("ABCDEF12",), sudo=True)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], refresh_deploy)
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert second.changed
    assert "    $ sudo gpg --batch --refresh-keys ABCDEF12" in format_log(report, show_commands=True)


async def test_gpg_refresh_keys_dry_run_sends_nothing():
    """dry=True plans the refresh but sends no command."""

    def refresh_deploy(host):
        yield op(gpg.refresh_keys, name="Refresh keys")

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        refresh_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert planned.commands == (GpgRefreshKeysCommand(keyids=()),)
