# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Importing asyncssh through reemote must not emit cryptography's DSA warning.

cryptography 51+ deprecates ``dsa.DSAPrivateKey``/``dsa.DSAPublicKey`` and
warns when asyncssh's ``crypto/misc.py`` touches them in its type aliases at
import time. ``reemote.hosts`` registers a narrow warnings filter so the first
real connection does not print those warnings.
"""

import subprocess
import sys


def test_asyncssh_import_dsa_warning_is_suppressed():
    """Importing asyncssh after reemote.hosts emits no DSA warning.

    The warning fires once, at asyncssh import time, and pytest resets the
    warning filters around each test, so check in a fresh interpreter.
    """
    result = subprocess.run(
        [sys.executable, "-c", "import reemote.hosts, asyncssh"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "CryptographyDeprecationWarning" not in result.stderr
    assert "DSA is deprecated" not in result.stderr
