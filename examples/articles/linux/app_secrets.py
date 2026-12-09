# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Decrypt a SOPS JSON file on the control node, never on the managed host.

This library exposes ``load_secrets``, which runs ``sops --decrypt`` on the
control node only when called and returns the parsed JSON mapping, rejecting
anything that is not an object; importing the module runs no external command.
The other linux scripts import it so secrets are rendered into request content
control-side and never handed a decryption tool on the target.
"""

import json
import subprocess
from pathlib import Path

SECRETS_PATH = Path(__file__).resolve().parents[3] / "secrets.json"


def load_secrets(path: Path = SECRETS_PATH) -> dict[str, str]:
    """Decrypt only when called; importing this module runs no external command."""
    decrypted = subprocess.run(
        ["sops", "--decrypt", "--output-type", "json", str(path)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    secrets = json.loads(decrypted)
    if not isinstance(secrets, dict):
        raise TypeError("SOPS secrets must be a JSON object")
    return secrets
