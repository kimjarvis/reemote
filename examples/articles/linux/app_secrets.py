# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Decrypt a SOPS JSON file on the control node, never on the managed host."""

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
