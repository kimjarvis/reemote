# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the example module suites with a manifest and bounded AI repair.

Each module suite is: provision its wave, run its module examples, then
deprovision its wave. ``--module NAME`` requires a module name (or ``all``).
If every step of the chosen module is already recorded as passed, nothing is
done; otherwise the named suite always starts over from its provisioning
step, discarding the module's recorded statuses so a previous error is not
resumed. ``--module all`` runs every module in alphabetical order, skipping
modules whose steps are all recorded as passed and restarting each other
module from its provisioning step (clearing its status when it starts)::

    uv run python scripts/examples.py --module all
    uv run python scripts/examples.py --module apt
    uv run python scripts/examples.py --module crowdsec
    uv run python scripts/examples.py --module buildx --inventory my_inventory.json
    uv run python scripts/examples.py --status all
    uv run python scripts/examples.py --status apt
    uv run python scripts/examples.py --reset all
    uv run python scripts/examples.py --reset apt

``--status NAME`` prints the recorded status of the named module (or of
every module for ``all``) and exits. ``--reset NAME`` discards the recorded
status of the named module (or of every module for ``all``) and exits
without running anything. Both require NAME; when neither is given,
``--module`` is required.

The manifest, retry budgets, circuit breaker, ``qoder -p`` repair invocation
and escalation bundles live in ``scripts/example_pipeline.py``; this script
only declares the module step lists and their timeouts.
"""

import argparse
import sys
from pathlib import Path

from example_pipeline import (
    ROOT,
    Step,
    cli,
    manifest_unreadable,
    reset_step_status,
    steps_all_passed,
    uv_step,
)

MODULES_DIR = ROOT / "examples" / "modules"
CORE_EXAMPLES_DIR = ROOT / "examples" / "core"

#: Files inside an example directory that are not runnable examples:
#: the suite's provisioning helper, shared example helpers and package
#: markers.
EXCLUDED = {
    "actions": {"provision_actions.py"},
    "apk": {"provision_apk.py"},
    "apt": {"provision_apt.py"},
    "buildx": {"provision_buildx.py"},
    "caddy": {"provision_caddy.py"},
    "cargo": {"provision_cargo.py"},
    "composition": {"provision_composition.py"},
    "crontab": {"provision_crontab.py"},
    "crowdsec": {
        "provision_crowdsec.py",
        "crowdsec_example_common.py",
    },
    "dnf": {"provision_dnf.py"},
    "docker_compose_v2": {"provision_docker_compose_v2.py"},
    "environment": {"provision_environment.py"},
    "fail2ban": {
        "provision_fail2ban.py",
        "fail2ban_example_common.py",
    },
    "files": {"provision_files.py"},
    "firewalld": {"provision_firewalld.py"},
    "flatpak": {"provision_flatpak.py"},
    "fluent_bit": {"provision_fluent_bit.py"},
    "gem": {"provision_gem.py"},
    "git": {"provision_git.py"},
    "go": {"provision_go.py"},
    "gpg": {"provision_gpg.py"},
    "hardware": {"provision_hardware.py"},
    "incus": {"provision_incus.py"},
    "iptables": {"provision_iptables.py"},
    "logrotate": {"provision_logrotate.py"},
    "lxc": {"provision_lxc.py"},
    "lxd": {"provision_lxd.py"},
    "mysql": {"provision_mysql.py"},
    "netplan": {"provision_netplan.py"},
    "nftables": {
        "provision_nftables.py",
        "nftables_example_common.py",
    },
    "npm": {"provision_npm.py"},
    "openrc": {"provision_openrc.py"},
    "pam_u2f": {
        "provision_pam_u2f.py",
        "pam_u2f_example_common.py",
    },
    "pip": {"provision_pip.py"},
    "pnpm": {"provision_pnpm.py"},
    "podman": {"provision_podman_runtime.py"},
    "postgresql": {"provision_postgresql.py"},
    "privilege": {"provision_privilege.py"},
    "quadlet": {"provision_quadlet.py"},
    "ruff": {"provision_ruff.py"},
    "rustup": {"provision_rustup.py"},
    "selinux": {"provision_selinux.py"},
    "server": {"provision_server.py"},
    "snap": {"provision_snap.py"},
    "step_ca": {"provision_step_ca.py"},
    "sysctl": set(),
    "sysctl_d": {"provision_sysctl_d.py"},
    "systemd": {"provision_systemd.py"},
    "systemd_journald": {"provision_systemd_journald.py"},
    "systemd_networkd": {"provision_systemd_networkd.py"},
    "tailscale": {"provision_tailscale.py"},
    "ufw": {"provision_ufw.py"},
    "uv": {"provision_uv.py"},
    "waves": {"provision_waves.py"},
    "wireguard": {"provision_wireguard.py"},
    "zfs": {"provision_zfs.py"},
}


def _suite_steps(
    module: str,
    inventory: str,
    *,
    examples_root: Path = MODULES_DIR,
    provision_script: str | None = None,
) -> tuple[Step, ...]:
    """Provision, every example in sorted order, deprovision for ``module``.

    ``examples_root`` holds ``<module>/``. The wave helpers default to
    ``examples/waves/<module>/provision.py``; the core suites pass their own
    ``examples/core/<name>/provision_<name>.py``. Provision may install
    packages, so it gets the longer timeout; the examples and deprovision
    share the default.
    """
    if provision_script is None:
        provision_script = f"examples/waves/{module}/provision.py"
    excluded = EXCLUDED[module] | {"__init__.py"}
    prefix = f"{module}."
    steps = [
        uv_step(
            f"{prefix}provision-{module}",
            provision_script,
            inventory,
            "--present",
            "True",
            timeout=900,
        )
    ]
    for path in sorted((examples_root / module).glob("*.py")):
        if path.name in excluded:
            continue
        script = path.relative_to(ROOT).as_posix()
        steps.append(uv_step(f"{prefix}{path.stem}", script, inventory))
    steps.append(
        uv_step(
            f"{prefix}deprovision-{module}",
            provision_script,
            inventory,
            "--present",
            "False",
            timeout=900,
        )
    )
    return tuple(steps)


def _core_steps(module: str, inventory: str) -> tuple[Step, ...]:
    """Suite for a core example directory under ``examples/core/``."""
    return _suite_steps(
        module,
        inventory,
        examples_root=CORE_EXAMPLES_DIR,
        provision_script=f"examples/core/{module}/provision_{module}.py",
    )


def actions_steps(inventory: str) -> tuple[Step, ...]:
    """The actions suite: provision, examples, deprovision."""
    return _core_steps("actions", inventory)


def apk_steps(inventory: str) -> tuple[Step, ...]:
    """The apk suite: provision, examples, deprovision."""
    return _suite_steps("apk", inventory)


def apt_steps(inventory: str) -> tuple[Step, ...]:
    """The apt suite: provision, its module examples, deprovision."""
    return _suite_steps("apt", inventory)


def buildx_steps(inventory: str) -> tuple[Step, ...]:
    """The buildx suite: provision, its module examples, deprovision."""
    return _suite_steps("buildx", inventory)


def caddy_steps(inventory: str) -> tuple[Step, ...]:
    """The caddy suite: provision, its module examples, deprovision."""
    return _suite_steps("caddy", inventory)


def cargo_steps(inventory: str) -> tuple[Step, ...]:
    """The cargo suite: provision, its module examples, deprovision."""
    return _suite_steps("cargo", inventory)


def composition_steps(inventory: str) -> tuple[Step, ...]:
    """The composition suite: provision, examples, deprovision."""
    return _core_steps("composition", inventory)


def crontab_steps(inventory: str) -> tuple[Step, ...]:
    """The crontab suite: provision, its module examples, deprovision."""
    return _suite_steps("crontab", inventory)


def crowdsec_steps(inventory: str) -> tuple[Step, ...]:
    """The crowdsec suite: provision, its module examples, deprovision."""
    return _suite_steps("crowdsec", inventory)


def dnf_steps(inventory: str) -> tuple[Step, ...]:
    """The dnf suite: provision, examples, deprovision."""
    return _suite_steps("dnf", inventory)


def docker_compose_v2_steps(inventory: str) -> tuple[Step, ...]:
    """The docker_compose_v2 suite: provision, examples, deprovision."""
    return _suite_steps("docker_compose_v2", inventory)


def environment_steps(inventory: str) -> tuple[Step, ...]:
    """The environment suite: provision, examples, deprovision."""
    return _core_steps("environment", inventory)


def fail2ban_steps(inventory: str) -> tuple[Step, ...]:
    """The fail2ban suite: provision, examples, deprovision."""
    return _suite_steps("fail2ban", inventory)


def files_steps(inventory: str) -> tuple[Step, ...]:
    """The files suite: provision, examples, deprovision."""
    return _suite_steps("files", inventory)


def firewalld_steps(inventory: str) -> tuple[Step, ...]:
    """The firewalld suite: provision, examples, deprovision."""
    return _suite_steps("firewalld", inventory)


def flatpak_steps(inventory: str) -> tuple[Step, ...]:
    """The flatpak suite: provision, examples, deprovision."""
    return _suite_steps("flatpak", inventory)


def fluent_bit_steps(inventory: str) -> tuple[Step, ...]:
    """The fluent_bit suite: provision, examples, deprovision."""
    return _suite_steps("fluent_bit", inventory)


def gem_steps(inventory: str) -> tuple[Step, ...]:
    """The gem suite: provision, examples, deprovision."""
    return _suite_steps("gem", inventory)


def git_steps(inventory: str) -> tuple[Step, ...]:
    """The git suite: provision, examples, deprovision."""
    return _suite_steps("git", inventory)


def go_steps(inventory: str) -> tuple[Step, ...]:
    """The go suite: provision, examples, deprovision."""
    return _suite_steps("go", inventory)


def gpg_steps(inventory: str) -> tuple[Step, ...]:
    """The gpg suite: provision, examples, deprovision."""
    return _suite_steps("gpg", inventory)


def hardware_steps(inventory: str) -> tuple[Step, ...]:
    """The hardware suite: provision, examples, deprovision."""
    return _suite_steps("hardware", inventory)


def incus_steps(inventory: str) -> tuple[Step, ...]:
    """The incus suite: provision, examples, deprovision."""
    return _suite_steps("incus", inventory)


def iptables_steps(inventory: str) -> tuple[Step, ...]:
    """The iptables suite: provision, examples, deprovision."""
    return _suite_steps("iptables", inventory)


def logrotate_steps(inventory: str) -> tuple[Step, ...]:
    """The logrotate suite: provision, examples, deprovision."""
    return _suite_steps("logrotate", inventory)


def lxc_steps(inventory: str) -> tuple[Step, ...]:
    """The lxc suite: provision, examples, deprovision."""
    return _suite_steps("lxc", inventory)


def lxd_steps(inventory: str) -> tuple[Step, ...]:
    """The lxd suite: provision, examples, deprovision."""
    return _suite_steps("lxd", inventory)


def mysql_steps(inventory: str) -> tuple[Step, ...]:
    """The mysql suite: provision, examples, deprovision."""
    return _suite_steps("mysql", inventory)


def netplan_steps(inventory: str) -> tuple[Step, ...]:
    """The netplan suite: provision, examples, deprovision."""
    return _suite_steps("netplan", inventory)


def nftables_steps(inventory: str) -> tuple[Step, ...]:
    """The nftables suite: provision, examples, deprovision."""
    return _suite_steps("nftables", inventory)


def npm_steps(inventory: str) -> tuple[Step, ...]:
    """The npm suite: provision, examples, deprovision."""
    return _suite_steps("npm", inventory)


def openrc_steps(inventory: str) -> tuple[Step, ...]:
    """The openrc suite: provision, examples, deprovision."""
    return _suite_steps("openrc", inventory)


def pam_u2f_steps(inventory: str) -> tuple[Step, ...]:
    """The pam_u2f suite: provision, examples, deprovision."""
    return _suite_steps("pam_u2f", inventory)


def pip_steps(inventory: str) -> tuple[Step, ...]:
    """The pip suite: provision, examples, deprovision."""
    return _suite_steps("pip", inventory)


def pnpm_steps(inventory: str) -> tuple[Step, ...]:
    """The pnpm suite: provision, examples, deprovision."""
    return _suite_steps("pnpm", inventory)


def podman_steps(inventory: str) -> tuple[Step, ...]:
    """The podman suite: provision, examples, deprovision."""
    return _suite_steps("podman", inventory)


def postgresql_steps(inventory: str) -> tuple[Step, ...]:
    """The postgresql suite: provision, examples, deprovision."""
    return _suite_steps("postgresql", inventory)


def privilege_steps(inventory: str) -> tuple[Step, ...]:
    """The privilege suite: provision, examples, deprovision."""
    return _core_steps("privilege", inventory)


def quadlet_steps(inventory: str) -> tuple[Step, ...]:
    """The quadlet suite: provision, examples, deprovision."""
    return _suite_steps("quadlet", inventory)


def ruff_steps(inventory: str) -> tuple[Step, ...]:
    """The ruff suite: provision, examples, deprovision."""
    return _suite_steps("ruff", inventory)


def rustup_steps(inventory: str) -> tuple[Step, ...]:
    """The rustup suite: provision, examples, deprovision."""
    return _suite_steps("rustup", inventory)


def selinux_steps(inventory: str) -> tuple[Step, ...]:
    """The selinux suite: provision, examples, deprovision."""
    return _suite_steps("selinux", inventory)


def server_steps(inventory: str) -> tuple[Step, ...]:
    """The server suite: provision, examples, deprovision."""
    return _suite_steps("server", inventory)


def snap_steps(inventory: str) -> tuple[Step, ...]:
    """The snap suite: provision, examples, deprovision."""
    return _suite_steps("snap", inventory)


def step_ca_steps(inventory: str) -> tuple[Step, ...]:
    """The step_ca suite: provision, examples, deprovision."""
    return _suite_steps("step_ca", inventory)


def sysctl_steps(inventory: str) -> tuple[Step, ...]:
    """The sysctl suite: provision, examples, deprovision."""
    return _suite_steps("sysctl", inventory)


def sysctl_d_steps(inventory: str) -> tuple[Step, ...]:
    """The sysctl_d suite: provision, examples, deprovision."""
    return _suite_steps("sysctl_d", inventory)


def systemd_steps(inventory: str) -> tuple[Step, ...]:
    """The systemd suite: provision, examples, deprovision."""
    return _suite_steps("systemd", inventory)


def systemd_journald_steps(inventory: str) -> tuple[Step, ...]:
    """The systemd_journald suite: provision, examples, deprovision."""
    return _suite_steps("systemd_journald", inventory)


def systemd_networkd_steps(inventory: str) -> tuple[Step, ...]:
    """The systemd_networkd suite: provision, examples, deprovision."""
    return _suite_steps("systemd_networkd", inventory)


def tailscale_steps(inventory: str) -> tuple[Step, ...]:
    """The tailscale suite: provision, examples, deprovision."""
    return _suite_steps("tailscale", inventory)


def ufw_steps(inventory: str) -> tuple[Step, ...]:
    """The ufw suite: provision, examples, deprovision."""
    return _suite_steps("ufw", inventory)


def uv_steps(inventory: str) -> tuple[Step, ...]:
    """The uv suite: provision, examples, deprovision."""
    return _suite_steps("uv", inventory)


def waves_steps(inventory: str) -> tuple[Step, ...]:
    """The waves suite: provision, examples, deprovision."""
    return _core_steps("waves", inventory)


def wireguard_steps(inventory: str) -> tuple[Step, ...]:
    """The wireguard suite: provision, examples, deprovision."""
    return _suite_steps("wireguard", inventory)


def zfs_steps(inventory: str) -> tuple[Step, ...]:
    """The zfs suite: provision, examples, deprovision."""
    return _suite_steps("zfs", inventory)


#: Suite name to step builder in alphabetical order; this is the order
#: ``--module all`` and ``--status all`` visit them.
MODULES = {
    "actions": actions_steps,
    "apk": apk_steps,
    "apt": apt_steps,
    "buildx": buildx_steps,
    "caddy": caddy_steps,
    "cargo": cargo_steps,
    "composition": composition_steps,
    "crontab": crontab_steps,
    "crowdsec": crowdsec_steps,
    "dnf": dnf_steps,
    "docker_compose_v2": docker_compose_v2_steps,
    "environment": environment_steps,
    "fail2ban": fail2ban_steps,
    "files": files_steps,
    "firewalld": firewalld_steps,
    "flatpak": flatpak_steps,
    "fluent_bit": fluent_bit_steps,
    "gem": gem_steps,
    "git": git_steps,
    "go": go_steps,
    "gpg": gpg_steps,
    "hardware": hardware_steps,
    "incus": incus_steps,
    "iptables": iptables_steps,
    "logrotate": logrotate_steps,
    "lxc": lxc_steps,
    "lxd": lxd_steps,
    "mysql": mysql_steps,
    "netplan": netplan_steps,
    "nftables": nftables_steps,
    "npm": npm_steps,
    "openrc": openrc_steps,
    "pam_u2f": pam_u2f_steps,
    "pip": pip_steps,
    "pnpm": pnpm_steps,
    "podman": podman_steps,
    "postgresql": postgresql_steps,
    "privilege": privilege_steps,
    "quadlet": quadlet_steps,
    "ruff": ruff_steps,
    "rustup": rustup_steps,
    "selinux": selinux_steps,
    "server": server_steps,
    "snap": snap_steps,
    "step_ca": step_ca_steps,
    "sysctl": sysctl_steps,
    "sysctl_d": sysctl_d_steps,
    "systemd": systemd_steps,
    "systemd_journald": systemd_journald_steps,
    "systemd_networkd": systemd_networkd_steps,
    "tailscale": tailscale_steps,
    "ufw": ufw_steps,
    "uv": uv_steps,
    "waves": waves_steps,
    "wireguard": wireguard_steps,
    "zfs": zfs_steps,
}


def add_module_argument(parser: argparse.ArgumentParser) -> None:
    """Add ``--module``, ``--reset`` and ``--status`` to the parser."""
    names = ", ".join(MODULES)
    parser.add_argument(
        "--module",
        choices=("all", *MODULES),
        default=None,
        metavar="NAME",
        help=(
            f"module suite to run: all or {names} "
            "(required unless --status or --reset is set)"
        ),
    )
    parser.add_argument(
        "--reset",
        default=None,
        choices=("all", *MODULES),
        metavar="NAME",
        help=(
            f"reset recorded status for all or one module ({names}), then exit"
        ),
    )
    parser.add_argument(
        "--status",
        default=None,
        choices=("all", *MODULES),
        metavar="NAME",
        help=(
            f"show recorded status for all or one module ({names}), then exit"
        ),
    )


def validate_args(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> None:
    """Require --module when neither --status nor --reset was given."""
    if args.status is None and args.reset is None and args.module is None:
        parser.error("--module is required unless --status or --reset is given")


def selected_steps(args: argparse.Namespace) -> tuple[Step, ...]:
    """The steps for ``--status``, ``--module`` or every module's steps."""
    if args.status is not None:
        names = tuple(MODULES) if args.status == "all" else (args.status,)
    elif args.module and args.module != "all":
        names = (args.module,)
    else:
        names = tuple(MODULES)
    steps: list[Step] = []
    for name in names:
        steps.extend(MODULES[name](args.inventory))
    return tuple(steps)


def _owned_prefixes(module: str) -> tuple[str, ...]:
    """Recorded id prefixes that belong to ``module`` (including old schemes)."""
    return (
        f"{module}.",
        f"{module}-",
        f"{module}_",
        f"provision-{module}",
        f"deprovision-{module}",
    )


def prepare_step(
    args: argparse.Namespace,
    state_path: Path,
    step: Step,
) -> None:
    """Clear a module's recorded status just before its first step runs."""
    owners: dict[str, str] | None = getattr(args, "_module_owners", None)
    if owners is None:
        owners = {
            module_step.id: name
            for name, builder in MODULES.items()
            for module_step in builder(args.inventory)
        }
        args._module_owners = owners
    started: set[str] | None = getattr(args, "_modules_started", None)
    if started is None:
        started = set()
        args._modules_started = started
    name = owners.get(step.id)
    if name is None or name in started:
        return
    reset_step_status(
        state_path,
        MODULES[name](args.inventory),
        f"module {name}",
        _owned_prefixes(name),
    )
    started.add(name)


def reset_scope(
    args: argparse.Namespace,
    state_path: Path,
    steps: tuple[Step, ...],
) -> tuple[Step, ...]:
    """Skip the chosen module (or each module) when all its steps passed."""
    if not state_path.exists():
        return steps
    if args.module != "all":
        if steps_all_passed(state_path, steps):
            print(
                f"[run] module {args.module} already complete; skipping",
                flush=True,
            )
            return ()
        return steps
    skipped: set[str] = set()
    for name, builder in MODULES.items():
        module_steps = builder(args.inventory)
        if steps_all_passed(state_path, module_steps):
            print(f"[run] module {name} already complete; skipping", flush=True)
            skipped.update(step.id for step in module_steps)
    return tuple(step for step in steps if step.id not in skipped)


def handle_reset(args: argparse.Namespace, state_path: Path) -> int | None:
    """``--reset NAME`` clears that module's status (or all) and exits."""
    if args.reset is None:
        return None
    if args.reset == "all":
        if state_path.exists():
            state_path.unlink()
            print("[run] cleared all step status", flush=True)
        else:
            print("[run] no recorded status to reset", flush=True)
        return 0
    if manifest_unreadable(state_path):
        print(f"manifest at {state_path} is unreadable", flush=True)
        return 1
    removed = reset_step_status(
        state_path,
        MODULES[args.reset](args.inventory),
        f"module {args.reset}",
        _owned_prefixes(args.reset),
    )
    if not removed:
        print(
            f"[run] no recorded status to reset for module {args.reset}",
            flush=True,
        )
    return 0


def main() -> int:
    """Run the selected example suites through the shared pipeline CLI."""
    return cli(
        selected_steps,
        "Run the example suites with a manifest and bounded repair.",
        add_module_argument,
        reset_scope,
        handle_reset,
        before_step=prepare_step,
        validate_args=validate_args,
    )


if __name__ == "__main__":
    sys.exit(main())
