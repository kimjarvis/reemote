# Example Test Matrix

## Legend

| Cell | Meaning |
| --- | --- |
| ✅ | The example executed successfully on that OS |
| ❌ | The example did not execute successfully on that OS |
| 🕒 | The example was still running when its budget expired |
| ⚠️ | The example could not complete on that OS for a reason outside itself — the host lost DNS resolution mid-sweep, or state left by an earlier row (a half-configured package, a snap store proxy) or by an earlier host in the same row blocked it — not a verdict on the example |
| 🚫 | The example does not target that OS: the software is not supported or recommended on that OS family, and the example's family guard excludes it |
| (blank) | The example did not run on that OS: family guard, eligibility filter, skipped roster, or the row was killed before its log named that host |

## Tested operating systems

| Column | Host | Observed distribution | Family |
| --- | --- | --- | --- |
| CentOS 9 | `centos9` | CentOS Stream 9 | RedHat |
| Alma 10.3 | `alma10` | AlmaLinux 10.3 (Mauve Lion) | RedHat |
| Alpine 3.22 | `alpine322` | Alpine Linux 3.22.8 | Alpine |
| Alpine 3.25 | `alpine325` | Alpine Linux v3.25 | Alpine |
| Ubuntu 22.04 | `ubuntu22` | Ubuntu 22.04.5 LTS (jammy) | Ubuntu |
| Ubuntu 24.04 | `ubuntu24` | Ubuntu 24.04.5 LTS (noble) | Ubuntu |
| Ubuntu 26.04 | `ubuntu26` | Ubuntu 26.04.1 LTS (resolute) | Ubuntu |

## Matrix

### `examples/core/actions`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**action_in_deploy_guard.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/actions/action_in_deploy_guard.py) |  |  |  |  |  |  |  |
| [**action_script.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/actions/action_script.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**action_shell.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/actions/action_shell.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**action_shell_env.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/actions/action_shell_env.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**action_shell_sudo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/actions/action_shell_sudo.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**action_wait_for_connection.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/actions/action_wait_for_connection.py) |  |  |  |  |  |  |  |
| [**deploy_action_deploy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/actions/deploy_action_deploy.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/core/composition`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**composed_baseline_dedupe.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/composition/composed_baseline_dedupe.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**composed_environments.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/composition/composed_environments.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**composed_family_tag_roles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/composition/composed_family_tag_roles.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**composed_patch_window.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/composition/composed_patch_window.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**composed_per_host_roles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/composition/composed_per_host_roles.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**composed_repo_ordering.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/composition/composed_repo_ordering.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**composed_sudo_policy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/composition/composed_sudo_policy.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**composed_when_guard.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/composition/composed_when_guard.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**conf_d_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/composition/conf_d_cleanup.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**handler_restart.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/composition/handler_restart.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**two_deploy_split.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/composition/two_deploy_split.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/core/connectors`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**docker_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/connectors/docker_files.py) |  |  |  |  |  |  |  |

### `examples/core/environment`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**environment_apt_proxy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/environment/environment_apt_proxy.py) |  | ✅ |  | ✅ |  |  | ✅ |
| [**environment_family_env.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/environment/environment_family_env.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/core/privilege`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**privilege_combined.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/privilege/privilege_combined.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**privilege_doas.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/privilege/privilege_doas.py) |  |  | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**privilege_su.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/privilege/privilege_su.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**privilege_sudo_pw.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/privilege/privilege_sudo_pw.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/core/waves`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**barrier_act.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/waves/barrier_act.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**barrier_fact.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/waves/barrier_fact.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**checkpoint_handler.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/waves/checkpoint_handler.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**control_fetch.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/waves/control_fetch.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**dry_one_wave.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/waves/dry_one_wave.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**role_outputs_relay.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/waves/role_outputs_relay.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**run_waves_report.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/waves/run_waves_report.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**scope_two_instances.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/waves/scope_two_instances.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**vars_typed.py**](https://github.com/kimjarvis/reemote/blob/main/examples/core/waves/vars_typed.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/quadlet`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**quadlet_directory.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_directory.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**quadlet_prune.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_prune.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**quadlet_quadlet_generated_units.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_quadlet_generated_units.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**quadlet_quadlet_generator_path.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_quadlet_generator_path.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**quadlet_quadlet_lint.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_quadlet_lint.py) | ✅ | ✅ | 🚫 | 🚫 |  | ✅ | ✅ |
| [**quadlet_quadlet_units.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_quadlet_units.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**quadlet_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_service.py) | ✅ | ✅ | 🚫 | 🚫 |  | ✅ | ✅ |
| [**quadlet_unit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_unit.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**quadlet_user_linger_enabled.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_user_linger_enabled.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**quadlet_validate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_validate.py) | ✅ | ✅ | 🚫 | 🚫 |  | ✅ | ✅ |

### `examples/modules/ruff`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**ruff_check.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_check.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ruff_check_issues.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_check_issues.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ruff_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_config.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ruff_fix.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_fix.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ruff_format.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_format.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ruff_format_diff.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_format_diff.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ruff_installed.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_installed.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ruff_path.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_path.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ruff_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/rustup`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**rustup_components.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_components.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_rustup_components.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_rustup_components.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_rustup_default_toolchain.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_rustup_default_toolchain.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_rustup_targets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_rustup_targets.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_rustup_toolchains.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_rustup_toolchains.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_targets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_targets.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_toolchains.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_toolchains.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/step_ca`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**step_ca_cert_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_cert_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_config.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_configure_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_configure_service.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**step_ca_ensure_directories.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_ensure_directories.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_ensure_provisioner.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_ensure_provisioner.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_ensure_user.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_ensure_user.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_initialize_ca.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_initialize_ca.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_initialized.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_initialized.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_install_binaries.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_install_binaries.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_cli_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_cli_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/sysctl`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_sysctl.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl/deprovision_sysctl.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_conf.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl/sysctl_conf.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_setting.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl/sysctl_setting.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_sysctl.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl/sysctl_sysctl.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_sysctl_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl/sysctl_sysctl_file.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_sysctl_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl/sysctl_sysctl_files.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/sysctl_d`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**sysctl_d_drop_in_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_drop_in_config.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**sysctl_d_drop_in_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_drop_in_files.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**sysctl_d_effective.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_effective.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**sysctl_d_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_file.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**sysctl_d_prune.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_prune.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**sysctl_d_reload.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_reload.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**sysctl_d_setting.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_setting.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |

### `examples/modules/systemd_journald`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**systemd_journald_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_config.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**systemd_journald_facts.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_facts.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**systemd_journald_flush.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_flush.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**systemd_journald_persistent.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_persistent.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**systemd_journald_persistent_disable.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_persistent_disable.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**systemd_journald_rotate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_rotate.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**systemd_journald_vacuum.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_vacuum.py) | ✅ | ✅ | 🚫 | 🚫 | ✅ | ✅ | ✅ |

### `examples/modules/systemd_networkd`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**systemd_networkd_link_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_link_state.py) | 🚫 | 🚫 | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**systemd_networkd_network_unit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_network_unit.py) | 🚫 | 🚫 | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**systemd_networkd_networkd_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_networkd_config.py) | 🚫 | 🚫 | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**systemd_networkd_networkd_links.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_networkd_links.py) | 🚫 | 🚫 | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**systemd_networkd_networkd_unit_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_networkd_unit_file.py) | 🚫 | 🚫 | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**systemd_networkd_networkd_units.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_networkd_units.py) | 🚫 | 🚫 | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**systemd_networkd_reconfigure_links.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_reconfigure_links.py) | 🚫 | 🚫 | 🚫 | 🚫 | ✅ | ✅ | ✅ |
| [**systemd_networkd_reload.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_reload.py) | 🚫 | 🚫 | 🚫 | 🚫 | ✅ | ✅ | ✅ |

### `examples/modules/tailscale`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**tailscale_configure_ip_forwarding.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_configure_ip_forwarding.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**tailscale_configure_node.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_configure_node.py) |  |  |  |  |  |  |  |
| [**tailscale_ensure_authenticated.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_ensure_authenticated.py) |  |  |  |  |  |  |  |
| [**tailscale_ensure_connection_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_ensure_connection_state.py) | ⚠️ | ⚠️ | ⚠️ | ⚠️ | ⚠️ | ⚠️ | ⚠️ |
| [**tailscale_tailscale_ips.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_tailscale_ips.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**tailscale_tailscale_peer_count.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_tailscale_peer_count.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**tailscale_tailscale_prefs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_tailscale_prefs.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**tailscale_tailscale_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_tailscale_status.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/ufw`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**ufw_default_policy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_default_policy.py) | 🚫 | 🚫 | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ufw_logging.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_logging.py) | 🚫 | 🚫 | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ufw_reset.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_reset.py) | 🚫 | 🚫 | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ufw_rule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_rule.py) | 🚫 | 🚫 | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ufw_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_state.py) | 🚫 | 🚫 | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ufw_ufw_applications.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_ufw_applications.py) | 🚫 | 🚫 | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ufw_ufw_rules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_ufw_rules.py) | 🚫 | 🚫 | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ufw_ufw_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_ufw_status.py) | 🚫 | 🚫 | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ufw_ufw_status_password_sudo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_ufw_status_password_sudo.py) | 🚫 | 🚫 | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/wireguard`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**wireguard_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_config.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**wireguard_configure.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_configure.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**wireguard_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_install.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**wireguard_interfaces.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_interfaces.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**wireguard_keypair.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_keypair.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**wireguard_manage_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_manage_service.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**wireguard_peers.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_peers.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**wireguard_public_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_public_key.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**wireguard_service_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_service_state.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**wireguard_sync_peers.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_sync_peers.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/alpine`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**alpine_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/alpine_article_common.py) |  |  |  |  |  |  |  |
| [**bootstrap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/bootstrap.py) |  |  | ✅ | ✅ |  |  |  |
| [**configure.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/configure.py) |  |  | ✅ | ✅ |  |  |  |
| [**fallback.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/fallback.py) |  |  | ✅ | ✅ |  |  |  |
| [**firewall.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/firewall.py) |  |  | ✅ | ✅ |  |  |  |
| [**hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/hello.py) |  |  | ✅ | ✅ |  |  |  |
| [**inventory_summary.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/inventory_summary.py) |  |  | ✅ | ✅ |  |  |  |
| [**restart_ssh.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/restart_ssh.py) |  |  | ✅ | ✅ |  |  |  |
| [**stage_scan.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/stage_scan.py) |  |  | ✅ | ✅ |  |  |  |

### `examples/articles/caddy`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**caddy_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/caddy_article_common.py) |  |  |  |  |  |  |  |
| [**hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/hello.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**https_site.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/https_site.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**inspect_caddy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/inspect_caddy.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/install.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**reverse_proxy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/reverse_proxy.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**static_site.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/static_site.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**validate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/validate.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**vendor_repo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/vendor_repo.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/articles/crontab`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**crontab_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/crontab_article_common.py) |  |  |  |  |  |  |  |
| [**environment.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/environment.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**inspect_crontab.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/inspect_crontab.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**remove.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/remove.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**remove_system.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/remove_system.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**schedule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/schedule.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**seed_maintenance.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/seed_maintenance.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**special_time.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/special_time.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**stage_jobs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/stage_jobs.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**system_cron.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/system_cron.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**update.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/update.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/crowdsec`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**crowdsec_agents.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_agents.py) |  | ✅ |  |  |  |  |  |
| [**crowdsec_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_article_common.py) |  |  |  |  |  |  |  |
| [**crowdsec_bouncers.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_bouncers.py) |  | ❌ |  |  |  |  |  |
| [**crowdsec_decisions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_decisions.py) |  |  |  |  |  | ✅ |  |
| [**crowdsec_deprovision.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_deprovision.py) |  | ✅ |  |  |  | ✅ |  |
| [**crowdsec_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_hello.py) |  | ✅ |  |  |  | ✅ |  |
| [**crowdsec_hub.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_hub.py) |  |  |  |  |  | ✅ |  |
| [**crowdsec_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_inspect.py) |  | ✅ |  |  |  | ✅ |  |
| [**crowdsec_provision.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_provision.py) |  | ✅ |  |  |  | ✅ |  |
| [**crowdsec_tunnel.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_tunnel.py) |  | ✅ |  |  |  | ✅ |  |
| [**fail2ban_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_article_common.py) |  |  |  |  |  |  |  |
| [**fail2ban_bans.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_bans.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**fail2ban_check_filters.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_check_filters.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**fail2ban_configure.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_configure.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**fail2ban_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**fail2ban_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_inspect.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**fail2ban_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_install.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/articles/dnf`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**dnf_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_common.py) |  |  |  |  |  |  |  |
| [**dnf_article_groups.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_groups.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_article_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_hello.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_article_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_inspect.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_article_maintenance.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_maintenance.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_article_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_packages.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_article_repositories.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_repositories.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_article_rpm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_rpm.py) |  |  |  |  |  |  |  |
| [**dnf_article_server.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_server.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_article_streams.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_streams.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_article_versions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_versions.py) | ✅ | ✅ |  |  |  |  |  |

### `examples/articles/docker_compose_v2`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**compose_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/compose_article_common.py) |  |  |  |  |  |  |  |
| [**compose_deploy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/compose_deploy.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**compose_stage.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/compose_stage.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**inspect_stack.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/inspect_stack.py) |  |  |  |  |  | ❌ |  |
| [**one_off.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/one_off.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**provision_docker_compose_v2.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/provision_docker_compose_v2.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**remove.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/remove.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**rolling.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/rolling.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/articles/files`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**files_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_article_common.py) |  |  |  |  |  |  |  |
| [**files_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_cleanup.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_edits.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_edits.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_inspect.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_layout.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_layout.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_links.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_links.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_payload.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_payload.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_templates.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_templates.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/firewalld`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**firewalld_advanced.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_advanced.py) |  |  |  |  |  |  | ❌ |
| [**firewalld_application.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_application.py) |  |  |  |  |  |  | ❌ |
| [**firewalld_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_article_common.py) |  |  |  |  |  |  |  |
| [**firewalld_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_cleanup.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**firewalld_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**firewalld_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_inspect.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**firewalld_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_install.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**firewalld_rules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_rules.py) |  |  |  |  |  |  | ❌ |
| [**firewalld_runtime.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_runtime.py) |  |  |  |  |  |  | ❌ |
| [**firewalld_zones.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_zones.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/articles/fluent_bit`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**fluent_bit_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_article_common.py) |  |  |  |  |  |  |  |
| [**fluent_bit_bootstrap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_bootstrap.py) |  |  |  |  |  |  |  |
| [**fluent_bit_cpu.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_cpu.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**fluent_bit_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_hello.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**fluent_bit_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_inspect.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**fluent_bit_logs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_logs.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**fluent_bit_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_service.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/articles/incus`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**incus_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_article_common.py) |  |  |  |  |  |  |  |
| [**incus_bootstrap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_bootstrap.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**incus_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**incus_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_inspect.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**incus_instances.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_instances.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**incus_network.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_network.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**incus_pools.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_pools.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**incus_power.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_power.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**incus_profile.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_profile.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/iptables`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**iptables_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_article_common.py) |  |  |  |  |  |  |  |
| [**iptables_baseline.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_baseline.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_cleanup.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_hello.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_inspect.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_install.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_ipv6.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_ipv6.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_nat.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_nat.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_rate_limit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_rate_limit.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_rendered.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_rendered.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_services.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_services.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_snapshot.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_snapshot.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/articles/linux`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**caddy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/caddy.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**commands.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/commands.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**conditional.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/conditional.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**deploy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/deploy.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**facts.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/facts.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**linux_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/linux_article_common.py) |  |  |  |  |  |  |  |
| [**packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/packages.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**reboot.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/reboot.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**smtp.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/smtp.py) |  |  |  |  |  |  |  |

### `examples/articles/logrotate`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**app_rule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/app_rule.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**inspect_logrotate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/inspect_logrotate.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**install_package.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/install_package.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**logrotate_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/logrotate_article_common.py) |  |  |  |  |  |  |  |
| [**multi_app.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/multi_app.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**remove_rules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/remove_rules.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rotate_now.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/rotate_now.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**size_based.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/size_based.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**stage_logs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/stage_logs.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**timer_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/timer_state.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/migrate`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**migrate_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_article_common.py) |  |  |  |  |  |  |  |
| [**migrate_configure.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_configure.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**migrate_handler.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_handler.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**migrate_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_install.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**migrate_modules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_modules.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**migrate_page.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_page.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**migrate_probe.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_probe.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**migrate_role.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_role.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/articles/netplan`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**netplan_apply_try.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_apply_try.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_article_common.py) |  |  |  |  |  |  |  |
| [**netplan_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_cleanup.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_dhcp.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_dhcp.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_inspect.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_rendered.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_rendered.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_static_ip.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_static_ip.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_vlan.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_vlan.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/articles/nftables`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**nftables_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_article_common.py) |  |  |  |  |  |  |  |
| [**nftables_baseline.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_baseline.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_cleanup.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_hello.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_inspect.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_logging.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_logging.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_ports.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_ports.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_ruleset.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_ruleset.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_sets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_sets.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/articles/pam_u2f`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**configure_global.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/configure_global.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**deploy_2fa.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/deploy_2fa.py) |  | ⚠️ |  |  |  |  |  |
| [**enable_sshd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/enable_sshd.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**enable_sudo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/enable_sudo.py) | ⚠️ | ⚠️ |  |  | ⚠️ | ⚠️ | ⚠️ |
| [**exempt_accounts.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/exempt_accounts.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**inspect_u2f.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/inspect_u2f.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**install_u2f.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/install_u2f.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**pam_u2f_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/pam_u2f_article_common.py) |  |  |  |  |  |  |  |
| [**restart_sshd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/restart_sshd.py) |  | ❌ |  |  |  |  |  |
| [**rollback.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/rollback.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sync_mappings.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/sync_mappings.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/podman`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**podman_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_article_common.py) |  |  |  |  |  |  |  |
| [**podman_build.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_build.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**podman_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_cleanup.py) |  |  |  |  |  |  |  |
| [**podman_container.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_container.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**podman_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**podman_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_inspect.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**podman_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_install.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**podman_linger.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_linger.py) |  |  |  |  | ✅ |  |  |
| [**podman_quadlet.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_quadlet.py) |  |  |  |  | ❌ | ❌ | ❌ |
| [**podman_resources.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_resources.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/articles/rust`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**extend_rustup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/extend_rustup.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/hello.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**install_crates.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/install_crates.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**install_rust.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/install_rust.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**run_program.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/run_program.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**rust_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/rust_article_common.py) |  |  |  |  |  |  |  |

### `examples/articles/step_ca`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**step_ca_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_article_common.py) |  |  |  |  |  |  |  |
| [**step_ca_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_hello.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**step_ca_initialize.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_initialize.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**step_ca_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_inspect.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**step_ca_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_install.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**step_ca_provisioners.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_provisioners.py) |  |  |  |  |  |  |  |
| [**step_ca_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_service.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**step_ca_standdown.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_standdown.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/articles/sysctl`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**sysctl_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_article_common.py) |  |  |  |  |  |  |  |
| [**sysctl_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_cleanup.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_dropin_edit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_dropin_edit.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_inspect.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_network_profile.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_network_profile.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_one_parameter.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_one_parameter.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_security_profile.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_security_profile.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_staged_apply.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_staged_apply.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/systemd_networkd`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**systemd_networkd_activate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_activate.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**systemd_networkd_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_article_common.py) |  |  |  |  |  |  |  |
| [**systemd_networkd_bond.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_bond.py) |  | ❌ |  |  |  |  |  |
| [**systemd_networkd_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_cleanup.py) |  | ❌ |  |  |  |  |  |
| [**systemd_networkd_dhcp.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_dhcp.py) |  | ❌ |  |  |  |  |  |
| [**systemd_networkd_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_hello.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_networkd_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_inspect.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_networkd_rendered.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_rendered.py) |  | ❌ |  |  |  |  |  |
| [**systemd_networkd_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_service.py) |  | ❌ |  |  |  |  |  |
| [**systemd_networkd_static.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_static.py) |  | ❌ |  |  |  |  |  |

### `examples/articles/tailscale`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**tailscale_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_article_common.py) |  |  |  |  |  |  |  |
| [**tailscale_connect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_connect.py) |  |  |  |  |  |  |  |
| [**tailscale_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_hello.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**tailscale_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_inspect.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**tailscale_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_install.py) |  | ❌ |  |  |  |  |  |
| [**tailscale_subnet_router.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_subnet_router.py) |  |  |  |  |  |  |  |
| [**wireguard_tunnel.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/wireguard_tunnel.py) |  | ❌ |  |  |  |  |  |

### `examples/articles/uv`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**uv_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_article_common.py) |  |  |  |  |  |  |  |
| [**uv_bootstrap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_bootstrap.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**uv_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_cleanup.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**uv_environment.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_environment.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**uv_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**uv_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_inspect.py) |  |  |  |  |  |  | ❌ |
| [**uv_maintenance.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_maintenance.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**uv_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_packages.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**uv_python.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_python.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**uv_tools.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_tools.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/articles/website`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_website.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/deprovision_website.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/hello.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**https.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/https.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nginx.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/nginx.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**operations.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/operations.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**static_site.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/static_site.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**web_app.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/web_app.py) |  |  |  |  |  |  |  |
| [**website.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/website.py) |  |  |  |  |  |  |  |
| [**website_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/website_article_common.py) |  |  |  |  |  |  |  |

### `examples/roles`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**apache.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/apache.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**apache_php_fpm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/apache_php_fpm.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**aws_inspector.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/aws_inspector.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**backup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/backup.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**certbot.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/certbot.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**clamav.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/clamav.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**composer.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/composer.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**composing_roles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/composing_roles.py) |  |  |  |  | 🕒 | 🕒 | 🕒 |
| [**containerd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/containerd.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**daemonize.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/daemonize.py) | ✅ |  |  |  | ✅ | ✅ |  |
| [**datadog.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/datadog.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**docker.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/docker.py) |  |  |  |  |  | ❌ |  |
| [**dotfiles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/dotfiles.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**drush.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/drush.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**elasticsearch.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/elasticsearch.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**exim.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/exim.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**firewall.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/firewall.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**fluentd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/fluentd.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**git.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/git.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**github_users.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/github_users.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**glusterfs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/glusterfs.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**go.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/go.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**haproxy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/haproxy.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**helm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/helm.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hosts.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/hosts.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**htpasswd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/htpasswd.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**java.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/java.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**kibana.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/kibana.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**kubectl.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/kubectl.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**kubernetes.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/kubernetes.py) | ✅ |  |  |  | ✅ | ✅ | ✅ |
| [**mailhog.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/mailhog.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**memcached.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/memcached.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**munin_node.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/munin_node.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nfs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/nfs.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**nginx.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/nginx.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**node_exporter.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/node_exporter.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ntp.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/ntp.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**nut_client.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/nut_client.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**packer.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/packer.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**passenger.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/passenger.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**php.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**php_memcached.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_memcached.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**php_mysql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_mysql.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**php_pecl.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_pecl.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**php_pgsql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_pgsql.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**php_redis.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_redis.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**php_versions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_versions.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**php_xdebug.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_xdebug.py) |  |  |  |  | ✅ | ✅ |  |
| [**pip.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/pip.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**postfix.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/postfix.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/postgresql.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**rabbitmq.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/rabbitmq.py) | ✅ | ✅ |  |  | ✅ | ✅ |  |
| [**redis.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/redis.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**repo_epel.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/repo_epel.py) | ✅ | ✅ |  |  |  |  |  |
| [**repo_remi.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/repo_remi.py) | ✅ | ✅ |  |  |  |  |  |
| [**ruby.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/ruby.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**rustup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/rustup.py) | ✅ | ✅ |  |  |  | ✅ | ✅ |
| [**samba.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/samba.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**security.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/security.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**solr.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/solr.py) |  |  |  |  |  |  |  |
| [**ssh_chroot_jail.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/ssh_chroot_jail.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**supervisor.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/supervisor.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**swap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/swap.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/systemd.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**users.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/users.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**varnish.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/varnish.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
