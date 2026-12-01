# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``crontab`` module namespace.

Re-exports everything from ``crontab.py`` so user-crontab facts and
operations, system-cron file facts (including their required ``user`` field),
and the typed command descriptors are reachable through the package name
alone. This namespace is the canonical home for everything crontab.
"""

from .crontab import (
    CronFile,
    CronFileEntries,
    CronFileEntry,
    CronFileInstallCommand,
    CronFileRemoveCommand,
    CronFiles,
    CronFileUploadCommand,
    Crontab,
    CrontabEntries,
    CrontabEntry,
    CrontabInstallCommand,
    CrontabUploadCommand,
    cron_file,
    crontab,
)

__all__ = [
    "CronFile",
    "CronFileEntries",
    "CronFileEntry",
    "CronFileInstallCommand",
    "CronFileRemoveCommand",
    "CronFileUploadCommand",
    "CronFiles",
    "Crontab",
    "CrontabEntries",
    "CrontabEntry",
    "CrontabInstallCommand",
    "CrontabUploadCommand",
    "cron_file",
    "crontab",
]
