# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the Smallstep binaries on supported Linux families.

This is the wave form of ``examples/modules/step_ca/provision_step_ca.py``.
The wave reads its per-host ``present`` flag from the resolved
:class:`StepCaProvisionVars` role variables and delegates the binary install
to :func:`reemote.modules.step_ca.install_binaries`, the operation the module
exposes for pinned, checksum-verified releases. On Ubuntu and Alpine the wave
first installs ``curl`` -- the downloader the operation calls -- while RedHat
already ships it because ``rpm`` depends on it. ``run_waves`` applies each
request before pulling the next, so the package lands before the binary
install runs.

Deprovisioning mirrors that work: one elevated, guarded ``Shell`` action per
family unlinks exactly ``/usr/local/bin/step`` and
``/usr/local/bin/step-ca`` (``unlink`` touches one named entry and is guarded
with ``|| true``, so an unprovisioned host is a clean no-op), then ``curl`` is
removed on Ubuntu and Alpine. RedHat keeps its base-provided ``curl``.
Escalation is spelled per family because stock Alpine ships no ``sudo``:
``sudo`` on Ubuntu and RedHat, passwordless ``doas`` on Alpine.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``. A host outside those
families returns before its first yield and is never contacted.
"""

import os
import shlex
from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell
from reemote.core import op
from reemote.hosts import CommandError, Host
from reemote.modules import apk, apt, step_ca
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: The pinned release assets, with the same environment overrides as
#: ``step_ca_install_binaries.py`` so one exported version moves the demo and
#: the provisioning helper together.
VERSION = os.environ.get("REEMOTE_STEP_VERSION", "0.28.2")
CLI_URL = os.environ.get(
    "REEMOTE_STEP_CLI_URL",
    "https://github.com/smallstep/cli/releases/download/v{version}/step_linux_{version}_amd64.tar.gz",
)
CA_URL = os.environ.get(
    "REEMOTE_STEP_CA_URL",
    "https://github.com/smallstep/certificates/releases/download/v{version}/step-ca_linux_{version}_amd64.tar.gz",
)
CLI_SHA256 = os.environ.get(
    "REEMOTE_STEP_CLI_SHA256",
    "2908f3c7d90181eec430070b231da5c0861e37537bf8e2388d031d3bd6c7b8c6",
)
CA_SHA256 = os.environ.get(
    "REEMOTE_STEP_CA_SHA256",
    "228541a964f8122d3c90d225f1e443fee29bc674d80d1e3a7642e3844e9512d2",
)

#: Where ``step_ca.install_binaries`` links the two binaries; the release
#: archives differ in layout but the operation resolves each into ``bin_dir``.
BIN_DIR = "/usr/local/bin"

#: The packages the downloader needs, installed on the families whose base
#: image lacks ``curl``. A module-level tuple keeps the request kwargs
#: hashable and identical in both deploy phases.
CURL_PACKAGES = ("curl",)

#: The uninstall of the two linked binaries, mirroring the install's privilege:
#: elevated, because ``step_ca.install_binaries`` wrote into the root-owned
#: ``/usr/local/bin``. ``unlink`` touches exactly one named entry and fails when
#: absent, so each call is guarded and a never-provisioned host is a no-op.
BINARIES_CLEANUP_SCRIPT = (
    f"unlink {BIN_DIR}/step 2>/dev/null || true; "
    f"unlink {BIN_DIR}/step-ca 2>/dev/null || true"
)
BINARIES_CLEANUP_COMMAND = f"sh -c {shlex.quote(BINARIES_CLEANUP_SCRIPT)}"


class StepCaProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["step_ca.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether the Smallstep binaries should be installed (``True``) or removed
    #: (``False``).
    present: bool = True


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[StepCaProvisionVars]) -> Deploy:
    """Install or remove the Smallstep binaries on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`StepCaProvisionVars` per
            host (``resolve_vars(StepCaProvisionVars, "step_ca.provision",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        family = host.family
        if family not in SUPPORTED_FAMILIES:
            return

        hv = v.for_host(host)
        privileged = family != "Alpine"
        if hv.present:
            if family == "Ubuntu":
                yield op(
                    apt.packages,
                    name="Install curl",
                    packages=CURL_PACKAGES,
                    sudo=True,
                )
            elif family == "Alpine":
                yield op(
                    apk.packages,
                    name="Install curl",
                    packages=CURL_PACKAGES,
                    doas=True,
                )
            yield op(
                step_ca.install_binaries,
                name="Install Smallstep binaries",
                version=VERSION,
                cli_source_url=CLI_URL,
                cli_sha256=CLI_SHA256,
                ca_source_url=CA_URL,
                ca_sha256=CA_SHA256,
                bin_dir=BIN_DIR,
                sudo=privileged,
                doas=not privileged,
            )
            return

        result = yield act(
            Shell,
            command=BINARIES_CLEANUP_COMMAND,
            name="Remove Smallstep binaries",
            sudo=privileged,
            doas=not privileged,
        )
        _check(host, BINARIES_CLEANUP_COMMAND, result)
        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove curl",
                packages=CURL_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        elif family == "Alpine":
            yield op(
                apk.packages,
                name="Remove curl",
                packages=CURL_PACKAGES,
                present=False,
                doas=True,
            )

    return deploy


__all__ = ["StepCaProvisionVars", "provision"]
