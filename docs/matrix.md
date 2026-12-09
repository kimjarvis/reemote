# Example Test Matrix

|  |  |
| --- | --- |
| Examples swept | 1058 |
| Corpus | 962 example programs, 38 deprovisioners, 32 provisioners, 29 shared helpers, 2 package markers (1063 files under `examples/`; the markers, the control-node helpers `app_secrets.py` and `inventory_data.py` and the container-staged `assets/app/app_runtime.py` are not runnable deploys) |
| Result | 967 passed, 83 failed, 8 timed out (merged ledger: the 8 December capture with the solo roles re-run and the 2026-12-08 failing-subset re-run folded in; the capture alone was 907 passed, 134 failed, 17 timed out) |
| Hosts | 7 hosts, 7 distinct OS releases |
| Verdicts | `.cache/sweep-1208/results.txt` |
| Per-host detail | `.cache/sweep-1208/logs/` |
| Example names | link to the file on `main` |
| Timed-out rows | 15 rows hit the 60-second budget and `modules/postgresql/deprovision_postgresql.py` and `roles/logstash.py` the 300-second one; they stand as 🕒 -- the solo 300-second re-run pass reached 133 of its 151 rows and stopped when `alma10` became unreachable, and its verdicts are not folded into these cells; the 2026-12-08 failing-subset re-run folds the rows it proved green, the rest stand |
| Mid-sweep edits | commit `aca63c4` retargeted `examples/modules/apt/apt_ppa.py` from the dead Bitcoin PPA to the deadsnakes PPA at 10:52, inside the sweep window, so that row's cell and its log name different repositories |
| Post-sweep widening | `examples/articles/files` dropped its Ubuntu-only inventory filter and `when=is_ubuntu` guards for a per-family escalator (`sudo` on Ubuntu and RedHat, `doas` on the sudo-less Alpine hosts). All eight runnable scripts were re-verified live on all seven hosts on 2026-12-08, so its cells and the totals below carry that re-run rather than the sweep window |
| Failing-subset re-run | the 151 rows the capture did not pass were re-run live on 2026-12-08 against the same seven hosts (`.cache/failrerun-1215/`), with a 600-second solo pass over the budget kills (`.cache/solo-1215/`) and three post-repair re-runs; 60 came back green and 59 of those now carry that pass's verdict and cells; 1 of those logs a plan preview with no per-host output and keeps its capture cell |

## Legend

| Cell | Meaning |
| --- | --- |
| ✅ | The example executed successfully on that OS |
| ❌ | The example did not execute successfully on that OS |
| 🕒 | The example was still running when its budget expired |
| (blank) | The example did not run on that OS: family guard, eligibility filter or skipped roster |

## Tested operating systems

| Column | Host | Observed distribution | Family |
| --- | --- | --- | --- |
| CentOS 9 | `centos9` | CentOS Stream 9 | RedHat |
| Alma 10.3 | `alma10` | AlmaLinux 10.3 (Mauve Lion) | RedHat |
| Alpine 3.22 | `alpine322` | Alpine Linux 3.22.8 | Alpine |
| Alpine 3.25 | `alpine25` | Alpine Linux v3.25 | Alpine |
| Ubuntu 22.04 | `ubuntu22` | Ubuntu 22.04.5 LTS (jammy) | Ubuntu |
| Ubuntu 24.04 | `ubuntu24` | Ubuntu 24.04.5 LTS (noble) | Ubuntu |
| Ubuntu 26.04 | `ubuntu26` | Ubuntu 26.04.1 LTS (resolute) | Ubuntu |

## Column totals

| Column | ✅ | ❌ | 🕒 | guarded |
| --- | --- | --- | --- | --- |
| CentOS 9 | 670 | 81 | 8 | 299 |
| Alma 10.3 | 682 | 81 | 8 | 287 |
| Alpine 3.22 | 295 | 78 | 8 | 677 |
| Alpine 3.25 | 296 | 78 | 8 | 676 |
| Ubuntu 22.04 | 749 | 82 | 8 | 219 |
| Ubuntu 24.04 | 750 | 82 | 8 | 218 |
| Ubuntu 26.04 | 747 | 82 | 7 | 222 |

| Family | hosts | ✅ | ❌ | 🕒 | guarded |
| --- | --- | --- | --- | --- | --- |
| RedHat | 2 | 1352 | 162 | 16 | 586 |
| Alpine | 2 | 591 | 156 | 16 | 1353 |
| Ubuntu | 3 | 2246 | 246 | 23 | 659 |

## Matrix

### `examples/actions`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**action_in_deploy_guard.py**](https://github.com/kimjarvis/reemote/blob/main/examples/actions/action_in_deploy_guard.py) |  |  |  |  |  |  |  |
| [**action_script.py**](https://github.com/kimjarvis/reemote/blob/main/examples/actions/action_script.py) | ✅ | ✅ |  |  |  |  |  |
| [**action_shell.py**](https://github.com/kimjarvis/reemote/blob/main/examples/actions/action_shell.py) | ✅ | ✅ |  |  |  |  |  |
| [**action_shell_env.py**](https://github.com/kimjarvis/reemote/blob/main/examples/actions/action_shell_env.py) | ✅ | ✅ |  |  |  |  |  |
| [**action_shell_sudo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/actions/action_shell_sudo.py) | ✅ | ✅ |  |  |  |  |  |
| [**action_wait_for_connection.py**](https://github.com/kimjarvis/reemote/blob/main/examples/actions/action_wait_for_connection.py) |  |  |  |  |  |  |  |
| [**deploy_action_deploy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/actions/deploy_action_deploy.py) | ✅ | ✅ |  |  |  |  |  |
| [**deprovision_actions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/actions/deprovision_actions.py) | ✅ | ✅ |  |  |  |  |  |

### `examples/articles/alpine`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**alpine_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/alpine_article_common.py) |  |  |  |  |  |  |  |
| [**bootstrap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/bootstrap.py) |  |  | ✅ | ✅ |  |  |  |
| [**configure.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/configure.py) |  |  | ✅ | ✅ |  |  |  |
| [**fallback.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/fallback.py) |  |  | ✅ | ✅ |  |  |  |
| [**firewall.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/firewall.py) |  |  |  |  |  |  |  |
| [**hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/hello.py) |  |  | ✅ | ✅ |  |  |  |
| [**inventory_summary.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/inventory_summary.py) |  |  | ✅ | ✅ |  |  |  |
| [**restart_ssh.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/restart_ssh.py) |  |  | ✅ | ✅ |  |  |  |
| [**stage_scan.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/stage_scan.py) |  |  | ✅ | ✅ |  |  |  |

### `examples/articles/caddy`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**caddy_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/caddy_article_common.py) |  |  |  |  |  |  |  |
| [**hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**https_site.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/https_site.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**inspect_caddy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/inspect_caddy.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/install.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**reverse_proxy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/reverse_proxy.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**static_site.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/static_site.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**validate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/validate.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**vendor_repo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/vendor_repo.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/articles/crontab`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**crontab_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/crontab_article_common.py) |  |  |  |  |  |  |  |
| [**environment.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/environment.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**inspect_crontab.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/inspect_crontab.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**remove.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/remove.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**remove_system.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/remove_system.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**schedule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/schedule.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**seed_maintenance.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/seed_maintenance.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**special_time.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/special_time.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**stage_jobs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/stage_jobs.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**system_cron.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/system_cron.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**update.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/update.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/articles/crowdsec`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**crowdsec_agents.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_agents.py) |  |  |  |  |  |  |  |
| [**crowdsec_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_article_common.py) |  |  |  |  |  |  |  |
| [**crowdsec_bootstrap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_bootstrap.py) |  |  |  |  |  |  |  |
| [**crowdsec_bouncers.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_bouncers.py) |  |  |  |  |  |  |  |
| [**crowdsec_decisions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_decisions.py) |  |  |  |  |  |  |  |
| [**crowdsec_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_hello.py) |  |  |  |  |  |  |  |
| [**crowdsec_hub.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_hub.py) |  |  |  |  |  |  |  |
| [**crowdsec_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_inspect.py) |  |  |  |  |  |  |  |
| [**crowdsec_tunnel.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_tunnel.py) |  |  |  |  |  |  |  |
| [**fail2ban_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_article_common.py) |  |  |  |  |  |  |  |
| [**fail2ban_bans.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_bans.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**fail2ban_check_filters.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_check_filters.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**fail2ban_configure.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_configure.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**fail2ban_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**fail2ban_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_inspect.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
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
| [**dnf_article_rpm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_rpm.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**dnf_article_server.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_server.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_article_streams.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_streams.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_article_versions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_versions.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/articles/docker_compose_v2`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**bootstrap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/bootstrap.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**compose_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/compose_article_common.py) |  |  |  |  |  |  |  |
| [**compose_deploy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/compose_deploy.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**compose_stage.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/compose_stage.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**inspect_stack.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/inspect_stack.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**one_off.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/one_off.py) |  |  |  |  | ✅ | ✅ | ✅ |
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
| [**firewalld_advanced.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_advanced.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**firewalld_application.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_application.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**firewalld_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_article_common.py) |  |  |  |  |  |  |  |
| [**firewalld_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_cleanup.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**firewalld_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**firewalld_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_inspect.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**firewalld_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_install.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**firewalld_rules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_rules.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**firewalld_runtime.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_runtime.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**firewalld_zones.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_zones.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/articles/fluent_bit`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**fluent_bit_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_article_common.py) |  |  |  |  |  |  |  |
| [**fluent_bit_bootstrap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_bootstrap.py) |  |  |  |  |  |  |  |
| [**fluent_bit_cpu.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_cpu.py) | ✅ | ✅ |  |  |  |  |  |
| [**fluent_bit_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_hello.py) | ✅ | ✅ |  |  |  |  |  |
| [**fluent_bit_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_inspect.py) | ✅ | ✅ |  |  |  |  |  |
| [**fluent_bit_logs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_logs.py) | ✅ | ✅ |  |  |  |  |  |
| [**fluent_bit_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_service.py) | ✅ | ✅ |  |  |  |  |  |

### `examples/articles/incus`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**incus_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_article_common.py) |  |  |  |  |  |  |  |
| [**incus_bootstrap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_bootstrap.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**incus_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**incus_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_inspect.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**incus_instances.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_instances.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**incus_network.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_network.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**incus_pools.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_pools.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**incus_power.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_power.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**incus_profile.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_profile.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/articles/iptables`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**iptables_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_article_common.py) |  |  |  |  |  |  |  |
| [**iptables_baseline.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_baseline.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**iptables_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_cleanup.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**iptables_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**iptables_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_inspect.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**iptables_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_install.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**iptables_ipv6.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_ipv6.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**iptables_nat.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_nat.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**iptables_rate_limit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_rate_limit.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**iptables_rendered.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_rendered.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**iptables_services.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_services.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**iptables_snapshot.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_snapshot.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/articles/linux`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**caddy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/caddy.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**commands.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/commands.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**conditional.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/conditional.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**deploy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/deploy.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**facts.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/facts.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**linux_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/linux_article_common.py) |  |  |  |  |  |  |  |
| [**packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/packages.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**reboot.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/reboot.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**smtp.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/smtp.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/articles/logrotate`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**app_rule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/app_rule.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**inspect_logrotate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/inspect_logrotate.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**install_package.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/install_package.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**logrotate_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/logrotate_article_common.py) |  |  |  |  |  |  |  |
| [**multi_app.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/multi_app.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**remove_rules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/remove_rules.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**rotate_now.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/rotate_now.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**size_based.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/size_based.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**stage_logs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/stage_logs.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**timer_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/timer_state.py) |  |  |  |  | ✅ | ✅ | ✅ |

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
| [**configure_global.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/configure_global.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**deploy_2fa.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/deploy_2fa.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**enable_sshd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/enable_sshd.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**enable_sudo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/enable_sudo.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**exempt_accounts.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/exempt_accounts.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**inspect_u2f.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/inspect_u2f.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**install_u2f.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/install_u2f.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**pam_u2f_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/pam_u2f_article_common.py) |  |  |  |  |  |  |  |
| [**restart_sshd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/restart_sshd.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**rollback.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/rollback.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**sync_mappings.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/sync_mappings.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/articles/podman`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**podman_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_article_common.py) |  |  |  |  |  |  |  |
| [**podman_build.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_build.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**podman_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_cleanup.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_container.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_container.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**podman_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**podman_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_inspect.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**podman_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_install.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**podman_linger.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_linger.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_quadlet.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_quadlet.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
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
| [**step_ca_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**step_ca_initialize.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_initialize.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**step_ca_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_inspect.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**step_ca_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_install.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**step_ca_provisioners.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_provisioners.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**step_ca_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_service.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**step_ca_standdown.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_standdown.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/articles/sysctl`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**sysctl_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_article_common.py) |  |  |  |  |  |  |  |
| [**sysctl_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_cleanup.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**sysctl_dropin_edit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_dropin_edit.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**sysctl_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**sysctl_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_inspect.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**sysctl_network_profile.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_network_profile.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**sysctl_one_parameter.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_one_parameter.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**sysctl_security_profile.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_security_profile.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**sysctl_staged_apply.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_staged_apply.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/articles/systemd_networkd`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**systemd_networkd_activate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_activate.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**systemd_networkd_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_article_common.py) |  |  |  |  |  |  |  |
| [**systemd_networkd_bond.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_bond.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**systemd_networkd_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_cleanup.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**systemd_networkd_dhcp.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_dhcp.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**systemd_networkd_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**systemd_networkd_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_inspect.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**systemd_networkd_rendered.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_rendered.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**systemd_networkd_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_service.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**systemd_networkd_static.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_static.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/articles/tailscale`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**tailscale_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_article_common.py) |  |  |  |  |  |  |  |
| [**tailscale_connect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_connect.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**tailscale_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**tailscale_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_inspect.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**tailscale_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_install.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**tailscale_subnet_router.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_subnet_router.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**wireguard_tunnel.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/wireguard_tunnel.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/articles/uv`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**uv_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_article_common.py) |  |  |  |  |  |  |  |
| [**uv_bootstrap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_bootstrap.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**uv_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_cleanup.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**uv_environment.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_environment.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**uv_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**uv_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_inspect.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**uv_maintenance.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_maintenance.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**uv_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_packages.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**uv_python.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_python.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**uv_tools.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_tools.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/articles/website`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_website.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/deprovision_website.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/hello.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**https.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/https.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**nginx.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/nginx.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**operations.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/operations.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**static_site.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/static_site.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**web_app.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/web_app.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**website.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/website.py) |  |  |  |  |  |  |  |
| [**website_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/website_article_common.py) |  |  |  |  |  |  |  |

### `examples/demonstrations/composition`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**composed_baseline_dedupe.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/composed_baseline_dedupe.py) | ✅ | ✅ |  |  |  |  |  |
| [**composed_environments.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/composed_environments.py) | ✅ | ✅ |  |  |  |  |  |
| [**composed_family_tag_roles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/composed_family_tag_roles.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**composed_patch_window.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/composed_patch_window.py) | ✅ | ✅ |  |  |  |  |  |
| [**composed_per_host_roles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/composed_per_host_roles.py) | ✅ | ✅ |  |  |  |  |  |
| [**composed_repo_ordering.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/composed_repo_ordering.py) | ✅ | ✅ |  |  |  |  |  |
| [**composed_sudo_policy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/composed_sudo_policy.py) | ✅ | ✅ |  |  |  |  |  |
| [**composed_when_guard.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/composed_when_guard.py) | ✅ | ✅ |  |  |  |  |  |
| [**conf_d_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/conf_d_cleanup.py) | ✅ | ✅ |  |  |  |  |  |
| [**deprovision_composition.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/deprovision_composition.py) | ✅ | ✅ |  |  |  |  |  |
| [**handler_restart.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/handler_restart.py) | ✅ | ✅ |  |  |  |  |  |
| [**two_deploy_split.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/two_deploy_split.py) | ✅ | ✅ |  |  |  |  |  |

### `examples/demonstrations/connectors`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**docker_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/connectors/docker_files.py) |  |  |  |  |  |  |  |

### `examples/demonstrations/environment`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**environment_apt_proxy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/environment/environment_apt_proxy.py) |  | ✅ |  | ✅ |  |  | ✅ |

### `examples/demonstrations/privilege`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**privilege_doas.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/privilege/privilege_doas.py) | ✅ | ✅ |  |  |  |  |  |
| [**privilege_su.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/privilege/privilege_su.py) | ✅ | ✅ |  |  |  |  |  |
| [**privilege_sudo_pw.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/privilege/privilege_sudo_pw.py) | ✅ | ✅ |  |  |  |  |  |

### `examples/demonstrations/waves`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**barrier_act.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/barrier_act.py) |  |  |  |  |  |  |  |
| [**barrier_fact.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/barrier_fact.py) |  |  |  |  |  |  |  |
| [**checkpoint_handler.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/checkpoint_handler.py) |  |  |  |  |  |  |  |
| [**control_fetch.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/control_fetch.py) |  |  |  |  |  |  |  |
| [**dry_one_wave.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/dry_one_wave.py) |  |  |  |  |  |  |  |
| [**role_outputs_relay.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/role_outputs_relay.py) |  |  |  |  |  |  |  |
| [**run_waves_report.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/run_waves_report.py) |  |  |  |  |  |  |  |
| [**scope_two_instances.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/scope_two_instances.py) |  |  |  |  |  |  |  |
| [**vars_typed.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/vars_typed.py) |  |  |  |  |  |  |  |

### `examples/modules/apk`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**apk_apk_autoremovable.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_apk_autoremovable.py) |  |  | ✅ | ✅ |  |  |  |
| [**apk_apk_explicit_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_apk_explicit_packages.py) |  |  | ✅ | ✅ |  |  |  |
| [**apk_apk_package.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_apk_package.py) |  |  | ✅ | ✅ |  |  |  |
| [**apk_apk_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_apk_packages.py) |  |  | ✅ | ✅ |  |  |  |
| [**apk_apk_repositories.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_apk_repositories.py) |  |  | ✅ | ✅ |  |  |  |
| [**apk_apk_upgradable.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_apk_upgradable.py) |  |  | ✅ | ✅ |  |  |  |
| [**apk_autoremove.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_autoremove.py) |  |  | ✅ | ✅ |  |  |  |
| [**apk_hold.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_hold.py) |  |  | ✅ | ✅ |  |  |  |
| [**apk_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_packages.py) |  |  | ✅ | ✅ |  |  |  |
| [**apk_repository.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_repository.py) |  |  | ✅ | ✅ |  |  |  |
| [**apk_update.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_update.py) |  |  | ✅ | ✅ |  |  |  |
| [**apk_upgrade.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_upgrade.py) |  |  | ✅ | ✅ |  |  |  |
| [**apk_virtual.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_virtual.py) |  |  | ✅ | ✅ |  |  |  |

### `examples/modules/apt`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**apt_apt_autoremovable.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_apt_autoremovable.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_apt_held_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_apt_held_packages.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_apt_keys.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_apt_keys.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_apt_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_apt_packages.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_apt_policy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_apt_policy.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_apt_sources.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_apt_sources.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_apt_update_stamp.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_apt_update_stamp.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_apt_upgradable.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_apt_upgradable.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_auto_remove.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_auto_remove.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_autoclean.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_autoclean.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_build_dep.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_build_dep.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_clean.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_clean.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_deb.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_deb.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_dist_upgrade.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_dist_upgrade.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_fix_broken.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_fix_broken.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_key.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_mark.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_mark.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_packages.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_ppa.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_ppa.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_repo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_repo.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_simulate_operation_will_change.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_simulate_operation_will_change.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_sources_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_sources_file.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_update.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_update.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_upgrade.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_upgrade.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/modules/buildx`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**buildx_active_builder.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_active_builder.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**buildx_available.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_available.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**buildx_build.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_build.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**buildx_builder.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_builder.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**buildx_builders.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_builders.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**buildx_disk_usage.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_disk_usage.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**buildx_prune.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_prune.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**buildx_use.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_use.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**deprovision_podman.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/deprovision_podman.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**provision_podman.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/provision_podman.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/caddy`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**caddy_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_config.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**caddy_config_validation.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_config_validation.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**caddy_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_packages.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**caddy_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_service.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**caddy_service_enabled.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_service_enabled.py) |  |  |  |  |  |  |  |
| [**caddy_service_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_service_state.py) |  |  |  |  |  |  |  |
| [**caddy_validate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_validate.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**caddy_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**deploy_caddy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/deploy_caddy.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**deprovision_caddy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/deprovision_caddy.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**provision_caddy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/provision_caddy.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/cargo`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**cargo_cache_clean.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/cargo/cargo_cache_clean.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**cargo_cargo_available_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/cargo/cargo_cargo_available_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**cargo_cargo_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/cargo/cargo_cargo_config.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**cargo_cargo_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/cargo/cargo_cargo_packages.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**cargo_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/cargo/cargo_packages.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**deprovision_cargo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/cargo/deprovision_cargo.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_cargo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/cargo/provision_cargo.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/crontab`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**crontab_cron_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crontab/crontab_cron_file.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crontab_cron_file_entries.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crontab/crontab_cron_file_entries.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crontab_cron_file_raw.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crontab/crontab_cron_file_raw.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crontab_cron_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crontab/crontab_cron_files.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crontab_crontab.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crontab/crontab_crontab.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crontab_crontab_entries.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crontab/crontab_crontab_entries.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/crowdsec`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**crowdsec_acquis_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_acquis_config.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**crowdsec_bouncer.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_bouncer.py) |  |  |  |  |  |  |  |
| [**crowdsec_collections.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_collections.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**crowdsec_decisions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_decisions.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**crowdsec_hub_upgrade.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_hub_upgrade.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**crowdsec_inventory.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_inventory.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**crowdsec_machine.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_machine.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**deprovision_crowdsec.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/deprovision_crowdsec.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**provision_crowdsec.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/provision_crowdsec.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/dnf`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_dnf.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/deprovision_dnf.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_available_groups.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_available_groups.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_clean.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_clean.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_disabled_modules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_disabled_modules.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_dnf_upgradable.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_dnf_upgradable.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_enabled_modules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_enabled_modules.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_group.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_group.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_groups.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_groups.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_installed_modules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_installed_modules.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_key.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_makecache.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_makecache.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_module.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_module.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_packages.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_repo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_repo.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_repo_list.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_repo_list.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_repositories.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_repositories.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_rpm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_rpm.py) | ✅ | ✅ |  |  |  |  |  |
| [**dnf_update.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_update.py) | ✅ | ✅ |  |  |  |  |  |
| [**rpm_gpg_keys.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/rpm_gpg_keys.py) | ✅ | ✅ |  |  |  |  |  |
| [**rpm_provides.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/rpm_provides.py) | ✅ | ✅ |  |  |  |  |  |

### `examples/modules/docker_compose_v2`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_docker_compose_v2.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/deprovision_docker_compose_v2.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**docker_compose_v2_compose.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_compose.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**docker_compose_v2_project_services.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_project_services.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**docker_compose_v2_projects.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_projects.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**docker_compose_v2_pull_or_build.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_pull_or_build.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**docker_compose_v2_rendered_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_rendered_config.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**docker_compose_v2_service_exec.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_service_exec.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**docker_compose_v2_up_check.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_up_check.py) | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 |
| [**docker_compose_v2_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_version.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**provision_docker_compose_v2.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/provision_docker_compose_v2.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/modules/fail2ban`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_fail2ban.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/deprovision_fail2ban.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**ensure_ip_banned.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/ensure_ip_banned.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**ensure_ip_unbanned.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/ensure_ip_unbanned.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**fail2ban_banned_ips.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/fail2ban_banned_ips.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**fail2ban_example_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/fail2ban_example_common.py) |  |  |  |  |  |  |  |
| [**fail2ban_jail_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/fail2ban_jail_status.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**fail2ban_jails.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/fail2ban_jails.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**provision_fail2ban.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/provision_fail2ban.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**reload_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/reload_config.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/files`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/deprovision_files.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**dnf_put_get.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/dnf_put_get.py) | ✅ | ✅ |  |  |  |  |  |
| [**files_block.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_block.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_copy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_copy.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_directory.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_directory.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_directory_entries.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_directory_entries.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_download.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_download.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_edit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_edit.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_fetch_url.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_fetch_url.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_file.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_find_directories.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_find_directories.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_find_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_find_files.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_find_files_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_find_files_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_find_in_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_find_in_file.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_find_in_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_find_in_files.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_find_links.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_find_links.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_flags.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_flags.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_flags_converge.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_flags_converge.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_get.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_get.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_htpasswd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_htpasswd.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_ini_option.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_ini_option.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_install.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_link.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_link.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_md5.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_md5.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_move.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_move.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_op_directory.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_op_directory.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_op_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_op_file.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_op_link.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_op_link.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_put.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_put.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_same_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_same_file.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_sha256.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_sha256.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_sha384.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_sha384.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_socket.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_socket.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_transform.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_transform.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_unarchive.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_unarchive.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/firewalld`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**firewalld_default_zone.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_default_zone.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_firewalld_default_zone.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_firewalld_default_zone.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_firewalld_ipsets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_firewalld_ipsets.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_firewalld_policies.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_firewalld_policies.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_firewalld_services.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_firewalld_services.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_firewalld_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_firewalld_status.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_firewalld_status_password_sudo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_firewalld_status_password_sudo.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_firewalld_zones.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_firewalld_zones.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_forward.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_forward.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_forward_port.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_forward_port.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_icmp_block.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_icmp_block.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_icmp_block_inversion.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_icmp_block_inversion.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_interface.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_interface.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_ipset.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_ipset.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_lockdown.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_lockdown.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_masquerade.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_masquerade.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_panic.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_panic.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_port.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_port.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_protocol.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_protocol.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_reload.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_reload.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_rich_rule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_rich_rule.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_service.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_source.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_source.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_zone.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_zone.py) | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_zone_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_zone_service.py) | ✅ | ✅ |  |  |  |  |  |

### `examples/modules/flatpak`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**flatpak_flatpak_package.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/flatpak/flatpak_flatpak_package.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**flatpak_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/flatpak/flatpak_packages.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/flatpak/install.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/fluent_bit`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_fluent_bit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/deprovision_fluent_bit.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fluent_bit_buffer_stats.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_buffer_stats.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fluent_bit_config_check.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_config_check.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fluent_bit_configure.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_configure.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**fluent_bit_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_install.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**fluent_bit_pipeline_include.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_pipeline_include.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fluent_bit_plugins.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_plugins.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fluent_bit_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_service.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**fluent_bit_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_fluent_bit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/provision_fluent_bit.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/modules/gem`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_gem.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gem/deprovision_gem.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gem_gem_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gem/gem_gem_packages.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gem_gem_remote_versions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gem/gem_gem_remote_versions.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gem_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gem/gem_packages.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_gem.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gem/provision_gem.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/git`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**git_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_config.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_branch.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_branch.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_config.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_head_detached.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_head_detached.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_is_repo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_is_repo.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_local_commit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_local_commit.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_remote_branch_commit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_remote_branch_commit.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_remote_url.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_remote_url.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_ssh_key_configured.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_ssh_key_configured.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_status.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_submodule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_submodule.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_tag.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_tag.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_tracking_branch.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_tracking_branch.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_repo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_repo.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_repo_local_update.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_repo_local_update.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_worktree.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_worktree.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/go`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_go.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/deprovision_go.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_build.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_build.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_cache_clean.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_cache_clean.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_env.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_env.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_go_binary_build_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_go_binary_build_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_go_env.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_go_env.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_go_installed_sdks.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_go_installed_sdks.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_go_latest_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_go_latest_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_go_module_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_go_module_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_go_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_go_packages.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_go_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_go_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_packages.py) | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 |
| [**provision_go.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/provision_go.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/gpg`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_gpg.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/deprovision_gpg.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_dearmor.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_dearmor.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_delete_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_delete_key.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_export_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_export_key.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_gen_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_gen_key.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_gpg_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_gpg_key.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_gpg_key_details.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_gpg_key_details.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_gpg_keyrings.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_gpg_keyrings.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_gpg_keys.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_gpg_keys.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_gpg_secret_keys.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_gpg_secret_keys.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_gpg_trust.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_gpg_trust.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_gpg_verify.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_gpg_verify.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_import_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_import_key.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_key.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_refresh_keys.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_refresh_keys.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_trust.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_trust.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_gpg.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/provision_gpg.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/hardware`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_hardware.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/deprovision_hardware.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_block_devices.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_block_devices.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_cpu_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_cpu_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_cpus.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_cpus.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_default_ipv4_address.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_default_ipv4_address.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_disk_stats.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_disk_stats.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_dmi_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_dmi_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_ipv4_addrs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_ipv4_addrs.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_ipv6_addrs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_ipv6_addrs.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_lsblk.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_lsblk.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_memory.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_memory.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_network_devices.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_network_devices.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_smbios_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_smbios_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_swap_enabled.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_swap_enabled.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_hardware.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/provision_hardware.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/incus`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_incus.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/deprovision_incus.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**incus_ensure_instance.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_ensure_instance.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**incus_ensure_network.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_ensure_network.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**incus_ensure_profile.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_ensure_profile.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**incus_ensure_storage_pool.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_ensure_storage_pool.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**incus_incus_instances.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_incus_instances.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**incus_incus_networks.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_incus_networks.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**incus_incus_profiles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_incus_profiles.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**incus_incus_storage_pools.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_incus_storage_pools.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**provision_incus.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/provision_incus.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/modules/iptables`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_iptables.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/deprovision_iptables.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_chain.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_chain.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_flush.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_flush.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_ip6tables_chains.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_ip6tables_chains.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_ip6tables_persistence.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_ip6tables_persistence.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_ip6tables_rules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_ip6tables_rules.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_ip6tables_rules_ordered.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_ip6tables_rules_ordered.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_ip6tables_tables.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_ip6tables_tables.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_ip6tables_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_ip6tables_version.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_ip_sets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_ip_sets.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_ipset.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_ipset.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_iptables_chains.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_iptables_chains.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_iptables_modules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_iptables_modules.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_iptables_persistence.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_iptables_persistence.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_iptables_rules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_iptables_rules.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_iptables_rules_ordered.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_iptables_rules_ordered.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_iptables_rules_password_sudo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_iptables_rules_password_sudo.py) | ✅ | ✅ |  |  |  |  |  |
| [**iptables_iptables_tables.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_iptables_tables.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_iptables_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_iptables_version.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_policy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_policy.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_restore.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_restore.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_rule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_rule.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_rule_icmp.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_rule_icmp.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_save.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_save.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_zero.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_zero.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**provision_iptables.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/provision_iptables.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/logrotate`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_logrotate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/deprovision_logrotate.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**logrotate_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_config.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**logrotate_rotate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_rotate.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**logrotate_rule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_rule.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**logrotate_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_service.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**logrotate_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_status.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**logrotate_validate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_validate.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**logrotate_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_logrotate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/provision_logrotate.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/lxc`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_lxc.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/deprovision_lxc.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxc_attach.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_attach.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxc_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_config.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxc_container.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_container.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxc_lxc_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_config.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxc_lxc_config_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_config_file.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxc_lxc_config_path.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_config_path.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxc_lxc_container_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_container_info.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxc_lxc_containers.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_containers.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxc_lxc_snapshots.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_snapshots.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxc_lxc_templates.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_templates.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxc_snapshot.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_snapshot.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxc_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_state.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**provision_lxc.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/provision_lxc.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/lxd`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_lxd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/deprovision_lxd.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**lxd_container.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_container.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_image.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_image.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_image_alias.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_image_alias.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_instance.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_instance.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_instance_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_instance_config.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_instance_copy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_instance_copy.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_instance_snapshot.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_instance_snapshot.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_instance_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_instance_state.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_containers.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_containers.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_image_aliases.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_image_aliases.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_images.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_images.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_instance_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_instance_config.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_instance_snapshots.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_instance_snapshots.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_instance_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_instance_state.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_instances.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_instances.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_networks.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_networks.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_operations.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_operations.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_profiles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_profiles.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_project_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_project_config.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_projects.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_projects.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_server_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_server_info.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_server_resources.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_server_resources.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_storage_pools.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_storage_pools.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_storage_volumes.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_storage_volumes.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_network.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_network.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_operation.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_operation.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_profile.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_profile.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_project.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_project.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_storage_pool.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_storage_pool.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_storage_volume.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_storage_volume.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**provision_lxd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/provision_lxd.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/mysql`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_mysql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/deprovision_mysql.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_database.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_database.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_dump.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_dump.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_index.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_index.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_kill.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_kill.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_load.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_load.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_binary_logs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_binary_logs.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_columns.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_columns.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_connections.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_connections.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_databases.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_databases.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_engines.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_engines.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_indexes.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_indexes.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_plugins.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_plugins.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_replication.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_replication.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_status.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_tables.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_tables.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_user_grants.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_user_grants.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_users.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_users.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_variables.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_variables.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_optimize.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_optimize.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_plugin.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_plugin.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_privileges.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_privileges.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_replica.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_replica.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_role.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_role.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_sql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_sql.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_table.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_table.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_user.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_user.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_variable.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_variable.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**provision_mysql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/provision_mysql.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/netplan`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**netplan_absent.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/netplan/netplan_absent.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_apply.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/netplan/netplan_apply.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/netplan/netplan_config.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_netplan_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/netplan/netplan_netplan_config.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_netplan_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/netplan/netplan_netplan_file.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_netplan_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/netplan/netplan_netplan_files.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_netplan_renderer.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/netplan/netplan_netplan_renderer.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/modules/nftables`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**nftables_chain.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_chain.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_chains.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_chains.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_example_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_example_common.py) |  |  |  |  |  |  |  |
| [**nftables_rule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_rule.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_rules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_rules.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_ruleset.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_ruleset.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_ruleset_apply.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_ruleset_apply.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_set.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_set.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_set_elements.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_set_elements.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_sets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_sets.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_table.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_table.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_tables.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_tables.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/npm`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_npm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/deprovision_npm.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**npm_npm_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/npm_npm_packages.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**npm_outdated.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/npm_outdated.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**npm_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/npm_packages.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**provision_npm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/provision_npm.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/modules/openrc`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**openrc_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_config.py) |  |  | ✅ | ✅ |  |  |  |
| [**openrc_custom_runlevel.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_custom_runlevel.py) |  |  | ✅ | ✅ |  |  |  |
| [**openrc_ensure.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_ensure.py) |  |  | ✅ | ✅ |  |  |  |
| [**openrc_openrc_enabled.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_openrc_enabled.py) |  |  | ✅ | ✅ |  |  |  |
| [**openrc_openrc_runlevels.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_openrc_runlevels.py) |  |  | ✅ | ✅ |  |  |  |
| [**openrc_openrc_services.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_openrc_services.py) |  |  | ✅ | ✅ |  |  |  |
| [**openrc_openrc_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_openrc_status.py) |  |  | ✅ | ✅ |  |  |  |
| [**openrc_openrc_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_openrc_version.py) |  |  | ✅ | ✅ |  |  |  |
| [**openrc_runlevel.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_runlevel.py) |  |  | ✅ | ✅ |  |  |  |
| [**openrc_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_service.py) |  |  | ❌ | ❌ |  |  |  |

### `examples/modules/pam_u2f`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**pam_u2f_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_config.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**pam_u2f_configure.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_configure.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**pam_u2f_enable_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_enable_service.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**pam_u2f_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_install.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**pam_u2f_installed.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_installed.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**pam_u2f_mappings.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_mappings.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**pam_u2f_service_rule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_service_rule.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**pam_u2f_sync_mappings.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_sync_mappings.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/pip`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_pip.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pip/deprovision_pip.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**pip_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pip/pip_packages.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**pip_venv.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pip/pip_venv.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**pip_virtualenv.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pip/pip_virtualenv.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**provision_pip.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pip/provision_pip.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/pnpm`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_pnpm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/deprovision_pnpm.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**pnpm_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_install.py) | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 |
| [**pnpm_modules_up_to_date.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_modules_up_to_date.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**pnpm_outdated.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_outdated.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**pnpm_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_packages.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**pnpm_packages_op.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_packages_op.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**pnpm_run.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_run.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**pnpm_update.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_update.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**pnpm_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_version.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**provision_pnpm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/provision_pnpm.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/modules/podman`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_podman_runtime.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/deprovision_podman_runtime.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**podman_build.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_build.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_compose.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_compose.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_container.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_container.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_container_exec.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_container_exec.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_image.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_image.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_network.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_network.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_podman_container_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_container_inspect.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**podman_podman_image_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_image_inspect.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**podman_podman_images.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_images.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**podman_podman_networks.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_networks.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**podman_podman_pods.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_pods.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**podman_podman_ps.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_ps.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**podman_podman_quadlets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_quadlets.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**podman_podman_system_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_system_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**podman_podman_volumes.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_volumes.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**podman_prune.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_prune.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_volume.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_volume.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**provision_podman_runtime.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/provision_podman_runtime.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/postgresql`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_postgresql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/deprovision_postgresql.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_database.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_database.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_dump.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_dump.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_extension.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_extension.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_index.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_index.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_load.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_load.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_membership.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_membership.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_connections.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_connections.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_databases.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_databases.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_default_privileges.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_default_privileges.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_extensions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_extensions.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_indexes.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_indexes.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_privileges.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_privileges.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_publications.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_publications.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_replication.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_replication.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_role_memberships.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_role_memberships.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_roles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_roles.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_schemas.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_schemas.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_settings.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_settings.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_subscriptions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_subscriptions.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_tables.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_tables.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_tablespaces.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_tablespaces.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_privilege.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_privilege.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_publication.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_publication.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_role.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_role.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_schema.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_schema.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_setting.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_setting.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_sql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_sql.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_subscription.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_subscription.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_tablespace.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_tablespace.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**provision_postgresql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/provision_postgresql.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/quadlet`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_quadlet.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/deprovision_quadlet.py) |  |  |  |  |  |  |  |
| [**provision_quadlet.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/provision_quadlet.py) | ❌ | ❌ |  |  | ❌ | ❌ | ❌ |
| [**quadlet_directory.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_directory.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**quadlet_prune.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_prune.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**quadlet_quadlet_generated_units.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_quadlet_generated_units.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**quadlet_quadlet_generator_path.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_quadlet_generator_path.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**quadlet_quadlet_lint.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_quadlet_lint.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**quadlet_quadlet_units.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_quadlet_units.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**quadlet_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_service.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**quadlet_unit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_unit.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**quadlet_user_linger_enabled.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_user_linger_enabled.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**quadlet_validate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_validate.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/modules/ruff`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_ruff.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/deprovision_ruff.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_ruff.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/provision_ruff.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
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
| [**deprovision_rustup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/deprovision_rustup.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_rustup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/provision_rustup.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_components.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_components.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_rustup_components.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_rustup_components.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_rustup_default_toolchain.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_rustup_default_toolchain.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_rustup_targets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_rustup_targets.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_rustup_toolchains.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_rustup_toolchains.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_targets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_targets.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_toolchains.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_toolchains.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/selinux`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**selinux_autorelabel.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_autorelabel.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_boolean.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_boolean.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_booleans.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_booleans.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_config.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_file_context.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_file_context.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_file_context_mapping.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_file_context_mapping.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_login.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_login.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_mode.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_mode.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_module.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_module.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_modules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_modules.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_op_file_context.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_op_file_context.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_op_file_context_mapping.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_op_file_context_mapping.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_op_kernel_enabled.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_op_kernel_enabled.py) |  |  |  |  |  |  |  |
| [**selinux_op_mode.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_op_mode.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_permissive_domain.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_permissive_domain.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_permissive_domains.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_permissive_domains.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_port.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_port.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_restorecon.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_restorecon.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_se_boolean.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_se_boolean.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_se_login.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_se_login.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_se_port.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_se_port.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_se_ports.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_se_ports.py) | ✅ | ✅ |  |  |  |  |  |
| [**selinux_se_user.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_se_user.py) | ✅ | ✅ |  |  |  |  |  |

### `examples/modules/server`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_server.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/deprovision_server.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/provision.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_server.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/provision_server.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_arch.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_arch.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_authorized_keys.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_authorized_keys.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_date.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_date.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_env.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_env.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_etc_hosts.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_etc_hosts.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_fips_enabled.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_fips_enabled.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_fstab.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_fstab.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_group.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_group.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_group_details.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_group_details.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_groups.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_groups.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_has_gui.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_has_gui.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_home.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_home.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_hostname.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_hostname.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_init_system.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_init_system.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_kernel.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_kernel.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_kernel_modules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_kernel_modules.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_kernel_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_kernel_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_kill.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_kill.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_last.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_last.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_linux_distribution.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_linux_distribution.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_linux_gui.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_linux_gui.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_linux_name.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_linux_name.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_locales.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_locales.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_lsb_release.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_lsb_release.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_modprobe.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_modprobe.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_mount.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_mount.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_mounts.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_mounts.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_op_hostname.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_op_hostname.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_op_locale.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_op_locale.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_op_sysctl.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_op_sysctl.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_op_timezone.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_op_timezone.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_op_user.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_op_user.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_op_wait.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_op_wait.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_port.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_port.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_processes.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_processes.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_python_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_python_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_security_limit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_security_limit.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_ssh_keypair.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_ssh_keypair.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_timezone.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_timezone.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_uptime.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_uptime.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_user.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_user.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_user_authorized_keys.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_user_authorized_keys.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_users.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_users.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_wait_host.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_wait_host.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_wait_url.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_wait_url.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_which.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_which.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**wait_for_httpd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/wait_for_httpd.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/snap`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_snap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/deprovision_snap.py) | ✅ | ✅ |  |  |  |  |  |
| [**provision_snap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/provision_snap.py) | ✅ | ✅ |  |  |  |  |  |
| [**snap_options.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/snap_options.py) | ❌ | ❌ |  |  | ❌ | ❌ | ❌ |
| [**snap_package.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/snap_package.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**snap_snap_options.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/snap_snap_options.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**snap_snap_package.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/snap_snap_package.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**snap_snap_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/snap_snap_packages.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/step_ca`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_step_ca.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/deprovision_step_ca.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_step_ca.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/provision_step_ca.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_cert_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_cert_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_config.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_configure_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_configure_service.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**step_ca_ensure_directories.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_ensure_directories.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**step_ca_ensure_provisioner.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_ensure_provisioner.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**step_ca_ensure_user.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_ensure_user.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_initialize_ca.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_initialize_ca.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**step_ca_initialized.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_initialized.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_install_binaries.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_install_binaries.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_cli_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_cli_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/sysctl`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**sysctl_conf.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl/sysctl_conf.py) | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_setting.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl/sysctl_setting.py) | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_sysctl.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl/sysctl_sysctl.py) | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_sysctl_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl/sysctl_sysctl_file.py) | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_sysctl_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl/sysctl_sysctl_files.py) | ✅ | ✅ |  |  |  |  |  |

### `examples/modules/sysctl_d`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**sysctl_d_drop_in_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_drop_in_config.py) | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_d_drop_in_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_drop_in_files.py) | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_d_effective.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_effective.py) | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_d_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_file.py) | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_d_prune.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_prune.py) | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_d_reload.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_reload.py) | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_d_setting.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_setting.py) | ✅ | ✅ |  |  |  |  |  |

### `examples/modules/systemd`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_systemd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/deprovision_systemd.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_daemon_reload.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_daemon_reload.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_dropin.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_dropin.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_mask.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_mask.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_preset.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_preset.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_reset_failed.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_reset_failed.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_service.py) | ❌ | ❌ |  |  | ❌ | ❌ | ❌ |
| [**systemd_systemd_dependencies.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_dependencies.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_systemd_enabled.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_enabled.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_systemd_failed_units.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_failed_units.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_systemd_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_status.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_systemd_system_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_system_state.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_systemd_timers.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_timers.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_systemd_unit_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_unit_files.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_systemd_unit_properties.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_unit_properties.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_systemd_unit_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_unit_status.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_systemd_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_version.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_sysusers.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_sysusers.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_tmpfiles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_tmpfiles.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/systemd_journald`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**systemd_journald_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_config.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_journald_facts.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_facts.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_journald_flush.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_flush.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_journald_persistent.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_persistent.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_journald_rotate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_rotate.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_journald_vacuum.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_vacuum.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/systemd_networkd`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_systemd_networkd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/deprovision_systemd_networkd.py) | ✅ | ✅ |  |  |  |  |  |
| [**provision_systemd_networkd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/provision_systemd_networkd.py) | ✅ | ✅ |  |  |  |  |  |
| [**systemd_networkd_link_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_link_state.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**systemd_networkd_network_unit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_network_unit.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**systemd_networkd_networkd_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_networkd_config.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_networkd_networkd_links.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_networkd_links.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_networkd_networkd_unit_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_networkd_unit_file.py) |  | ✅ |  |  | ✅ | ✅ |  |
| [**systemd_networkd_networkd_units.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_networkd_units.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_networkd_reconfigure_links.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_reconfigure_links.py) |  |  |  |  | ❌ | ❌ | ❌ |
| [**systemd_networkd_reload.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_reload.py) |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/modules/tailscale`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_tailscale.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/deprovision_tailscale.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_tailscale.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/provision_tailscale.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**tailscale_configure_ip_forwarding.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_configure_ip_forwarding.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**tailscale_configure_node.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_configure_node.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**tailscale_ensure_authenticated.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_ensure_authenticated.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**tailscale_ensure_connection_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_ensure_connection_state.py) | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 |
| [**tailscale_example_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_example_common.py) |  |  |  |  |  |  |  |
| [**tailscale_tailscale_ips.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_tailscale_ips.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**tailscale_tailscale_peer_count.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_tailscale_peer_count.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**tailscale_tailscale_prefs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_tailscale_prefs.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**tailscale_tailscale_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_tailscale_status.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/ufw`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**ufw_default_policy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_default_policy.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**ufw_logging.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_logging.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**ufw_reset.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_reset.py) | ✅ | ✅ |  |  |  |  |  |
| [**ufw_rule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_rule.py) | ✅ | ✅ |  |  |  |  |  |
| [**ufw_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_state.py) | ❌ | ❌ |  |  |  |  |  |
| [**ufw_ufw_applications.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_ufw_applications.py) | ✅ | ✅ |  |  |  |  |  |
| [**ufw_ufw_rules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_ufw_rules.py) | ✅ | ✅ |  |  |  |  |  |
| [**ufw_ufw_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_ufw_status.py) | ✅ | ✅ |  |  |  |  |  |
| [**ufw_ufw_status_password_sudo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_ufw_status_password_sudo.py) | ✅ | ✅ |  |  |  |  |  |

### `examples/modules/uv`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_uv.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/deprovision_uv.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_uv.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/provision_uv.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_available_pythons.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_available_pythons.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_packages.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_packages_op.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_packages_op.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_packages_venv.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_packages_venv.py) |  |  |  |  |  |  |  |
| [**uv_pythons.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_pythons.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_pythons_op.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_pythons_op.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_tools.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_tools.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_tools_op.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_tools_op.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_tools_update_shell.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_tools_update_shell.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_tools_upgrade_all.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_tools_upgrade_all.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_venv.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_venv.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/wireguard`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**wireguard_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_config.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_configure.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_configure.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_install.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_interfaces.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_interfaces.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_keypair.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_keypair.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_manage_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_manage_service.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_peers.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_peers.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_public_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_public_key.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_service_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_service_state.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_sync_peers.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_sync_peers.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/zabbix`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**zabbix_api.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zabbix/zabbix_api.py) |  |  |  |  |  |  |  |

### `examples/modules/zfs`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_zfs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/deprovision_zfs.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**provision_zfs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/provision_zfs.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**zfs_clone.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_clone.py) |  | ✅ |  |  | ✅ | ✅ | ✅ |
| [**zfs_dataset.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_dataset.py) |  | ✅ |  |  | ✅ | ✅ | ✅ |
| [**zfs_filesystem.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_filesystem.py) |  | ✅ |  |  | ✅ | ✅ | ✅ |
| [**zfs_snapshot.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_snapshot.py) |  | ✅ |  |  | ✅ | ✅ | ✅ |
| [**zfs_volume.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_volume.py) |  | ✅ |  |  | ✅ | ✅ | ✅ |
| [**zfs_zfs_datasets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_zfs_datasets.py) |  | ✅ |  |  | ✅ | ✅ | ✅ |
| [**zfs_zfs_filesystems.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_zfs_filesystems.py) |  | ✅ |  |  | ✅ | ✅ | ✅ |
| [**zfs_zfs_pools.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_zfs_pools.py) |  | ✅ |  |  | ✅ | ✅ | ✅ |
| [**zfs_zfs_snapshots.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_zfs_snapshots.py) |  | ✅ |  |  | ✅ | ✅ | ✅ |
| [**zfs_zfs_volumes.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_zfs_volumes.py) |  | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/roles`

| Example | CentOS 9 | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**apache.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/apache.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**apache_php_fpm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/apache_php_fpm.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**aws_inspector.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/aws_inspector.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**backup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/backup.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**certbot.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/certbot.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**clamav.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/clamav.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**composer.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/composer.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**composing_roles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/composing_roles.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**containerd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/containerd.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**daemonize.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/daemonize.py) |  |  |  |  | ✅ | ✅ |  |
| [**datadog.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/datadog.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**docker.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/docker.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**dotfiles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/dotfiles.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**drush.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/drush.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**elasticsearch.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/elasticsearch.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**elasticsearch_curator.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/elasticsearch_curator.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**exim.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/exim.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**firewall.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/firewall.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**fluentd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/fluentd.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**git.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/git.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**github_users.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/github_users.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gitlab.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/gitlab.py) |  |  |  |  |  |  |  |
| [**glusterfs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/glusterfs.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**go.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/go.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**haproxy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/haproxy.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**helm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/helm.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**hosts.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/hosts.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**htpasswd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/htpasswd.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**java.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/java.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**kibana.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/kibana.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**kubectl.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/kubectl.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**kubernetes.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/kubernetes.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**logstash.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/logstash.py) | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 |
| [**mailhog.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/mailhog.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**memcached.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/memcached.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**minio.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/minio.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**munin_node.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/munin_node.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nfs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/nfs.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**nginx.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/nginx.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**node_exporter.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/node_exporter.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**nodejs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/nodejs.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**ntp.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/ntp.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**nut_client.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/nut_client.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**packer.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/packer.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**passenger.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/passenger.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**php.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**php_memcached.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_memcached.py) | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 |
| [**php_mysql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_mysql.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**php_pecl.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_pecl.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**php_pgsql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_pgsql.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**php_redis.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_redis.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**php_versions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_versions.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**php_xdebug.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_xdebug.py) |  |  |  |  | ✅ | ✅ |  |
| [**pip.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/pip.py) |  |  |  |  | ❌ | ❌ | ❌ |
| [**postfix.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/postfix.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/postgresql.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**rabbitmq.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/rabbitmq.py) | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 |  |
| [**redis.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/redis.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**repo_epel.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/repo_epel.py) | ✅ | ✅ |  |  |  |  |  |
| [**repo_remi.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/repo_remi.py) | ✅ | ✅ |  |  |  |  |  |
| [**ruby.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/ruby.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**rustup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/rustup.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**samba.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/samba.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**security.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/security.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**solr.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/solr.py) | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 | 🕒 |
| [**ssh_chroot_jail.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/ssh_chroot_jail.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**supervisor.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/supervisor.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**swap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/swap.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/systemd.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**users.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/users.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**varnish.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/varnish.py) | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**zabbix_agent.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/zabbix_agent.py) | ✅ | ✅ |  |  |  | ✅ |  |

| Cause | Examples | Hosts |
| --- | --- | --- |
| Package transaction lost to a lock an earlier killed script left running | `redis.py` | Ubuntu 24.04 |
| Service start fails after install | `docker.py`, `nginx.py`, `nut_client.py` | Ubuntu 24.04, Ubuntu 26.04 |
| Read of a tool the same run has not installed | `nodejs.py` (`npm`), `elasticsearch_curator.py` (`pip3`) | Ubuntu 26.04, Alma 10.3 |
| Host baseline has no package for the name | `rustup.py` (`E: Unable to locate package rustup`) | Ubuntu 22.04 |
| System package manager refuses the install | `elasticsearch_curator.py` (`externally-managed-environment`) | Ubuntu 26.04 |
| Vendor tool fails on the release | `composer.py` (`composer global require`), `kubernetes.py` (`kubeadm init` coredns addon) | Ubuntu 22.04, Ubuntu 26.04 |
| Undo pass aborts | `pip.py` (`colorama` RECORD file not found), `ruby.py` (`Gem::InstallError`) | Ubuntu 24.04, CentOS 9 |
| Budget expired mid-run | `logstash.py` (300s), `php_memcached.py`, `rabbitmq.py`, `solr.py` (60s) | whole roster |
| Residue a skipped directory boundary had left on the Ubuntu hosts, cleared before the re-run | `certbot.py`, `passenger.py`, `ssh_chroot_jail.py` | green on the 2026-12-08 failing-subset re-run |

## Where the failures point at an OS

| OS implicated | examples |
| --- | --- |
| Ubuntu 22.04 | 24 |
| Ubuntu 26.04 | 12 |
| Alpine 3.22 | 9 |
| Ubuntu 22.04+Ubuntu 24.04+Ubuntu 26.04 | 8 |
| Alma 10.3 | 5 |
| Ubuntu 24.04 | 5 |
| Alpine 3.25 | 4 |
| Alma 10.3+CentOS 9+Ubuntu 22.04+Ubuntu 24.04+Ubuntu 26.04 | 1 |
| Alma 10.3+Ubuntu 26.04 | 1 |
| CentOS 9 | 1 |
| CentOS 9+Ubuntu 22.04+Ubuntu 24.04+Ubuntu 26.04 | 1 |

| Example | OS implicated in its log |
| --- | --- |
| [`examples/articles/crowdsec/fail2ban_bans.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_bans.py) | Ubuntu 26.04 |
| [`examples/articles/crowdsec/fail2ban_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_inspect.py) | Ubuntu 26.04 |
| [`examples/articles/docker_compose_v2/inspect_stack.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/inspect_stack.py) | Ubuntu 24.04 |
| [`examples/articles/firewalld/firewalld_advanced.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_advanced.py) | Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/firewalld/firewalld_application.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_application.py) | Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/firewalld/firewalld_cleanup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_cleanup.py) | Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/firewalld/firewalld_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_inspect.py) | Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/firewalld/firewalld_rules.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_rules.py) | Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/firewalld/firewalld_runtime.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_runtime.py) | Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/firewalld/firewalld_zones.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_zones.py) | Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/podman/podman_cleanup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_cleanup.py) | Ubuntu 22.04 |
| [`examples/articles/podman/podman_linger.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_linger.py) | Ubuntu 22.04 |
| [`examples/articles/podman/podman_quadlet.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_quadlet.py) | Ubuntu 22.04 |
| [`examples/articles/uv/uv_cleanup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_cleanup.py) | Ubuntu 26.04 |
| [`examples/articles/uv/uv_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_inspect.py) | Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/fluent_bit/fluent_bit_configure.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_configure.py) | Alpine 3.25 |
| [`examples/modules/fluent_bit/fluent_bit_install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_install.py) | Alpine 3.25 |
| [`examples/modules/fluent_bit/fluent_bit_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_service.py) | Alpine 3.25 |
| [`examples/modules/fluent_bit/provision_fluent_bit.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/provision_fluent_bit.py) | Alpine 3.25 |
| [`examples/modules/incus/incus_ensure_instance.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_ensure_instance.py) | Ubuntu 22.04 |
| [`examples/modules/incus/incus_ensure_network.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_ensure_network.py) | Ubuntu 22.04 |
| [`examples/modules/incus/incus_ensure_profile.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_ensure_profile.py) | Ubuntu 22.04 |
| [`examples/modules/incus/incus_ensure_storage_pool.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_ensure_storage_pool.py) | Ubuntu 22.04 |
| [`examples/modules/incus/incus_incus_instances.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_incus_instances.py) | Ubuntu 22.04 |
| [`examples/modules/incus/incus_incus_networks.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_incus_networks.py) | Ubuntu 22.04 |
| [`examples/modules/incus/incus_incus_profiles.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_incus_profiles.py) | Ubuntu 22.04 |
| [`examples/modules/incus/incus_incus_storage_pools.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_incus_storage_pools.py) | Ubuntu 22.04 |
| [`examples/modules/incus/provision_incus.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/provision_incus.py) | Ubuntu 22.04 |
| [`examples/modules/lxd/deprovision_lxd.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/deprovision_lxd.py) | Ubuntu 22.04 |
| [`examples/modules/npm/npm_outdated.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/npm_outdated.py) | Ubuntu 22.04 |
| [`examples/modules/npm/npm_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/npm_packages.py) | Ubuntu 22.04 |
| [`examples/modules/npm/provision_npm.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/provision_npm.py) | Ubuntu 22.04 |
| [`examples/modules/openrc/openrc_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_service.py) | Alpine 3.22 |
| [`examples/modules/pam_u2f/pam_u2f_install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_install.py) | Ubuntu 22.04 |
| [`examples/modules/pip/pip_virtualenv.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pip/pip_virtualenv.py) | Ubuntu 22.04 |
| [`examples/modules/pnpm/pnpm_modules_up_to_date.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_modules_up_to_date.py) | Ubuntu 26.04 |
| [`examples/modules/pnpm/pnpm_outdated.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_outdated.py) | Ubuntu 26.04 |
| [`examples/modules/pnpm/pnpm_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_packages.py) | Ubuntu 26.04 |
| [`examples/modules/pnpm/pnpm_packages_op.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_packages_op.py) | Ubuntu 26.04 |
| [`examples/modules/pnpm/pnpm_run.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_run.py) | Ubuntu 24.04 |
| [`examples/modules/pnpm/pnpm_update.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_update.py) | Ubuntu 24.04 |
| [`examples/modules/pnpm/pnpm_version.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_version.py) | Ubuntu 22.04 |
| [`examples/modules/pnpm/provision_pnpm.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/provision_pnpm.py) | Ubuntu 22.04 |
| [`examples/modules/podman/podman_build.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_build.py) | Alpine 3.22 |
| [`examples/modules/podman/podman_compose.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_compose.py) | Alpine 3.22 |
| [`examples/modules/podman/podman_container.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_container.py) | Alpine 3.22 |
| [`examples/modules/podman/podman_container_exec.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_container_exec.py) | Alpine 3.22 |
| [`examples/modules/podman/podman_image.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_image.py) | Alpine 3.22 |
| [`examples/modules/podman/podman_network.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_network.py) | Alpine 3.22 |
| [`examples/modules/podman/podman_prune.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_prune.py) | Alpine 3.22 |
| [`examples/modules/podman/podman_volume.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_volume.py) | Alpine 3.22 |
| [`examples/modules/quadlet/provision_quadlet.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/provision_quadlet.py) | Ubuntu 22.04 |
| [`examples/modules/quadlet/quadlet_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_service.py) | Ubuntu 22.04 |
| [`examples/modules/quadlet/quadlet_validate.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_validate.py) | Ubuntu 22.04 |
| [`examples/modules/snap/snap_options.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/snap_options.py) | Alma 10.3 |
| [`examples/modules/step_ca/step_ca_ensure_directories.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_ensure_directories.py) | Alma 10.3 |
| [`examples/modules/step_ca/step_ca_initialize_ca.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_initialize_ca.py) | Alma 10.3 |
| [`examples/modules/systemd/systemd_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_service.py) | Alma 10.3 |
| [`examples/modules/systemd_networkd/systemd_networkd_reconfigure_links.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_reconfigure_links.py) | Ubuntu 26.04 |
| [`examples/modules/ufw/ufw_state.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_state.py) | Alma 10.3 |
| [`examples/roles/composer.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/composer.py) | Ubuntu 26.04 |
| [`examples/roles/elasticsearch_curator.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/elasticsearch_curator.py) | Alma 10.3, Ubuntu 26.04 |
| [`examples/roles/kubernetes.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/kubernetes.py) | CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/logstash.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/logstash.py) | Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/nginx.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/nginx.py) | Ubuntu 26.04 |
| [`examples/roles/nodejs.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/nodejs.py) | Ubuntu 26.04 |
| [`examples/roles/nut_client.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/nut_client.py) | Ubuntu 26.04 |
| [`examples/roles/pip.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/pip.py) | Ubuntu 24.04 |
| [`examples/roles/redis.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/redis.py) | Ubuntu 24.04 |
| [`examples/roles/ruby.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/ruby.py) | CentOS 9 |
| [`examples/roles/rustup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/rustup.py) | Ubuntu 22.04 |

## Limits of this capture

| Example | Outcome | why the row is narrower than its symbol |
| --- | --- | --- |
| [`examples/actions/action_in_deploy_guard.py`](https://github.com/kimjarvis/reemote/blob/main/examples/actions/action_in_deploy_guard.py) | ✅ | no per-host output |
| [`examples/actions/action_wait_for_connection.py`](https://github.com/kimjarvis/reemote/blob/main/examples/actions/action_wait_for_connection.py) | ✅ | log only names Alpine 3.25, Alpine 3.22, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/actions/deprovision_actions.py`](https://github.com/kimjarvis/reemote/blob/main/examples/actions/deprovision_actions.py) | ✅ | log only names Alma 10.3, CentOS 9 |
| [`examples/articles/alpine/alpine_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/alpine_article_common.py) | ✅ | no per-host output |
| [`examples/articles/alpine/bootstrap.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/bootstrap.py) | ✅ | roster filtered to Alpine 3.25, Alpine 3.22; plan preview only; no `--apply` |
| [`examples/articles/alpine/configure.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/configure.py) | ✅ | roster filtered to Alpine 3.25, Alpine 3.22; plan preview only; no `--apply` |
| [`examples/articles/alpine/fallback.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/fallback.py) | ✅ | log only names Alpine 3.25, Alpine 3.22 |
| [`examples/articles/alpine/firewall.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/firewall.py) | ✅ | the example skips the whole roster |
| [`examples/articles/alpine/hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/hello.py) | ✅ | roster filtered to Alpine 3.25, Alpine 3.22; plan preview only; no `--apply` |
| [`examples/articles/alpine/inventory_summary.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/inventory_summary.py) | ✅ | log only names Alpine 3.25, Alpine 3.22 |
| [`examples/articles/alpine/restart_ssh.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/restart_ssh.py) | ✅ | roster filtered to Alpine 3.25, Alpine 3.22; plan preview only; no `--apply` |
| [`examples/articles/alpine/stage_scan.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/stage_scan.py) | ✅ | roster filtered to Alpine 3.25, Alpine 3.22; plan preview only; no `--apply` |
| [`examples/articles/caddy/caddy_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/caddy_article_common.py) | ✅ | no per-host output |
| [`examples/articles/caddy/hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/hello.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/caddy/https_site.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/https_site.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/caddy/inspect_caddy.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/inspect_caddy.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/caddy/install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/install.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/caddy/reverse_proxy.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/reverse_proxy.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/caddy/static_site.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/static_site.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/caddy/validate.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/validate.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/caddy/vendor_repo.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/vendor_repo.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/crontab/crontab_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/crontab_article_common.py) | ✅ | no per-host output |
| [`examples/articles/crontab/environment.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/environment.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/crontab/inspect_crontab.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/inspect_crontab.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/crontab/remove.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/remove.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/crontab/remove_system.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/remove_system.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/crontab/schedule.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/schedule.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/crontab/seed_maintenance.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/seed_maintenance.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/crontab/special_time.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/special_time.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/crontab/stage_jobs.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/stage_jobs.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/crontab/system_cron.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/system_cron.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/crontab/update.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/update.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/crowdsec/crowdsec_agents.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_agents.py) | ✅ | the example skips the whole roster |
| [`examples/articles/crowdsec/crowdsec_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_article_common.py) | ✅ | no per-host output |
| [`examples/articles/crowdsec/crowdsec_bootstrap.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_bootstrap.py) | ✅ | the example skips the whole roster |
| [`examples/articles/crowdsec/crowdsec_bouncers.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_bouncers.py) | ✅ | the example skips the whole roster |
| [`examples/articles/crowdsec/crowdsec_decisions.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_decisions.py) | ✅ | the example skips the whole roster |
| [`examples/articles/crowdsec/crowdsec_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_hello.py) | ✅ | the example skips the whole roster |
| [`examples/articles/crowdsec/crowdsec_hub.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_hub.py) | ✅ | the example skips the whole roster |
| [`examples/articles/crowdsec/crowdsec_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_inspect.py) | ✅ | no per-host output |
| [`examples/articles/crowdsec/crowdsec_tunnel.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_tunnel.py) | ✅ | the example skips the whole roster |
| [`examples/articles/crowdsec/fail2ban_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_article_common.py) | ✅ | no per-host output |
| [`examples/articles/crowdsec/fail2ban_check_filters.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_check_filters.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/crowdsec/fail2ban_configure.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_configure.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/crowdsec/fail2ban_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_hello.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/crowdsec/fail2ban_install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_install.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/dnf/dnf_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_common.py) | ✅ | no per-host output |
| [`examples/articles/dnf/dnf_article_groups.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_groups.py) | ✅ | log only names Alma 10.3, CentOS 9; plan preview only; no `--apply` |
| [`examples/articles/dnf/dnf_article_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_hello.py) | ✅ | log only names Alma 10.3, CentOS 9; plan preview only; no `--apply` |
| [`examples/articles/dnf/dnf_article_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_inspect.py) | ✅ | log only names Alma 10.3, CentOS 9 |
| [`examples/articles/dnf/dnf_article_maintenance.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_maintenance.py) | ✅ | log only names Alma 10.3, CentOS 9; plan preview only; no `--apply` |
| [`examples/articles/dnf/dnf_article_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_packages.py) | ✅ | log only names Alma 10.3, CentOS 9; plan preview only; no `--apply` |
| [`examples/articles/dnf/dnf_article_repositories.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_repositories.py) | ✅ | log only names Alma 10.3, CentOS 9; plan preview only; no `--apply` |
| [`examples/articles/dnf/dnf_article_rpm.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_rpm.py) | ❌ | exited 2 in `argparse` at capture; the CLI now demands `--sha256` and `--package` only beside a source, so a bare run prints what it needs |
| [`examples/articles/dnf/dnf_article_server.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_server.py) | ✅ | log only names Alma 10.3, CentOS 9; plan preview only; no `--apply` |
| [`examples/articles/dnf/dnf_article_streams.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_streams.py) | ✅ | log only names Alma 10.3, CentOS 9; plan preview only; no `--apply` |
| [`examples/articles/dnf/dnf_article_versions.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/dnf/dnf_article_versions.py) | ❌ | exited 2 in `argparse` at capture; a bare run now previews the demo pin `tree=2.*` per host and `--apply` still demands an explicit `--version` |
| [`examples/articles/docker_compose_v2/bootstrap.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/bootstrap.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/docker_compose_v2/compose_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/compose_article_common.py) | ✅ | no per-host output |
| [`examples/articles/docker_compose_v2/compose_deploy.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/compose_deploy.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/docker_compose_v2/compose_stage.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/compose_stage.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/docker_compose_v2/hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/hello.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/docker_compose_v2/one_off.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/one_off.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/docker_compose_v2/remove.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/remove.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/docker_compose_v2/rolling.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/rolling.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/files/files_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/files/files_article_common.py) | ✅ | no per-host output |
| [`examples/articles/firewalld/firewalld_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_article_common.py) | ✅ | no per-host output |
| [`examples/articles/firewalld/firewalld_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_hello.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/firewalld/firewalld_install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_install.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/fluent_bit/fluent_bit_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_article_common.py) | ✅ | no per-host output |
| [`examples/articles/fluent_bit/fluent_bit_bootstrap.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_bootstrap.py) | ✅ | no per-host output |
| [`examples/articles/fluent_bit/fluent_bit_cpu.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_cpu.py) | ✅ | log only names Alma 10.3, CentOS 9; plan preview only; no `--apply` |
| [`examples/articles/fluent_bit/fluent_bit_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_hello.py) | ✅ | log only names Alma 10.3, CentOS 9; plan preview only; no `--apply` |
| [`examples/articles/fluent_bit/fluent_bit_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_inspect.py) | ✅ | log only names Alma 10.3, CentOS 9 |
| [`examples/articles/fluent_bit/fluent_bit_logs.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_logs.py) | ✅ | log only names Alma 10.3, CentOS 9; plan preview only; no `--apply` |
| [`examples/articles/fluent_bit/fluent_bit_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_service.py) | ✅ | log only names Alma 10.3, CentOS 9; plan preview only; no `--apply` |
| [`examples/articles/incus/incus_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_article_common.py) | ✅ | no per-host output |
| [`examples/articles/incus/incus_bootstrap.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_bootstrap.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/incus/incus_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_hello.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/incus/incus_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_inspect.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/incus/incus_instances.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_instances.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/incus/incus_network.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_network.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/incus/incus_pools.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_pools.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/incus/incus_power.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_power.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/incus/incus_profile.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_profile.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/iptables/iptables_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_article_common.py) | ✅ | no per-host output |
| [`examples/articles/iptables/iptables_baseline.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_baseline.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/iptables/iptables_cleanup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_cleanup.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/iptables/iptables_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_hello.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/iptables/iptables_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_inspect.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/iptables/iptables_install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_install.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/iptables/iptables_ipv6.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_ipv6.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/iptables/iptables_nat.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_nat.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/iptables/iptables_rate_limit.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_rate_limit.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/iptables/iptables_rendered.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_rendered.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/iptables/iptables_services.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_services.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/iptables/iptables_snapshot.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_snapshot.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/linux/caddy.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/caddy.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/linux/commands.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/commands.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/linux/conditional.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/conditional.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/linux/deploy.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/deploy.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/linux/facts.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/facts.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/linux/hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/hello.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/linux/linux_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/linux_article_common.py) | ✅ | no per-host output |
| [`examples/articles/linux/packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/packages.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/linux/reboot.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/reboot.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/linux/smtp.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/smtp.py) | ❌ | exited 1 at capture; requires `secrets.json` decrypted through SOPS/age on the control machine, as designed |
| [`examples/articles/logrotate/app_rule.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/app_rule.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/logrotate/inspect_logrotate.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/inspect_logrotate.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/logrotate/install_package.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/install_package.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/logrotate/logrotate_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/logrotate_article_common.py) | ✅ | no per-host output |
| [`examples/articles/logrotate/multi_app.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/multi_app.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/logrotate/remove_rules.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/remove_rules.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/logrotate/rotate_now.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/rotate_now.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/logrotate/size_based.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/size_based.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/logrotate/stage_logs.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/stage_logs.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/logrotate/timer_state.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/timer_state.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/migrate/migrate_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_article_common.py) | ✅ | no per-host output |
| [`examples/articles/migrate/migrate_configure.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_configure.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/migrate/migrate_handler.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_handler.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/migrate/migrate_install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_install.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/migrate/migrate_modules.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_modules.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/migrate/migrate_page.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_page.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/migrate/migrate_probe.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_probe.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/migrate/migrate_role.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_role.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/netplan/netplan_apply_try.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_apply_try.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/netplan/netplan_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_article_common.py) | ✅ | no per-host output |
| [`examples/articles/netplan/netplan_cleanup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_cleanup.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/netplan/netplan_dhcp.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_dhcp.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/netplan/netplan_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_hello.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/netplan/netplan_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_inspect.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/netplan/netplan_rendered.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_rendered.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/netplan/netplan_static_ip.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_static_ip.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/netplan/netplan_vlan.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_vlan.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/nftables/nftables_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_article_common.py) | ✅ | no per-host output |
| [`examples/articles/nftables/nftables_baseline.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_baseline.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/nftables/nftables_cleanup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_cleanup.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/nftables/nftables_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_hello.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/nftables/nftables_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_inspect.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/nftables/nftables_logging.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_logging.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/nftables/nftables_ports.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_ports.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/nftables/nftables_ruleset.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_ruleset.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/nftables/nftables_sets.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_sets.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/pam_u2f/configure_global.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/configure_global.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/pam_u2f/deploy_2fa.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/deploy_2fa.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/pam_u2f/enable_sshd.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/enable_sshd.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/pam_u2f/enable_sudo.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/enable_sudo.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/pam_u2f/exempt_accounts.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/exempt_accounts.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/pam_u2f/inspect_u2f.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/inspect_u2f.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/pam_u2f/install_u2f.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/install_u2f.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/pam_u2f/pam_u2f_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/pam_u2f_article_common.py) | ✅ | no per-host output |
| [`examples/articles/pam_u2f/restart_sshd.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/restart_sshd.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/pam_u2f/rollback.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/rollback.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/pam_u2f/sync_mappings.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/sync_mappings.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/podman/podman_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_article_common.py) | ✅ | no per-host output |
| [`examples/articles/podman/podman_build.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_build.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply`; verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/articles/podman/podman_cleanup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_cleanup.py) | ❌ | green on the 2026-12-08 failing-subset re-run, whose log carries no per-host evidence (plan preview only); the capture cell stands |
| [`examples/articles/podman/podman_container.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_container.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply`; verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/articles/podman/podman_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_hello.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/podman/podman_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_inspect.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/articles/podman/podman_install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_install.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/podman/podman_resources.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_resources.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply`; verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/articles/rust/extend_rustup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/extend_rustup.py) | ✅ | roster filtered to Alma 10.3, CentOS 9, Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/rust/hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/hello.py) | ✅ | roster filtered to Alma 10.3, CentOS 9, Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/rust/install_crates.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/install_crates.py) | ✅ | roster filtered to Alma 10.3, CentOS 9, Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/rust/install_rust.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/install_rust.py) | ✅ | roster filtered to Alma 10.3, CentOS 9, Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/rust/run_program.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/run_program.py) | ✅ | roster filtered to Alma 10.3, CentOS 9, Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/rust/rust_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/rust_article_common.py) | ✅ | no per-host output |
| [`examples/articles/step_ca/step_ca_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_article_common.py) | ✅ | no per-host output |
| [`examples/articles/step_ca/step_ca_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_hello.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/step_ca/step_ca_initialize.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_initialize.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/step_ca/step_ca_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_inspect.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/step_ca/step_ca_install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_install.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/step_ca/step_ca_provisioners.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_provisioners.py) | ❌ | exited 1 at capture; requires a CA already initialised by `step_ca_initialize.py`, as designed |
| [`examples/articles/step_ca/step_ca_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_service.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/step_ca/step_ca_standdown.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_standdown.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/sysctl/sysctl_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_article_common.py) | ✅ | no per-host output |
| [`examples/articles/sysctl/sysctl_cleanup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_cleanup.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/sysctl/sysctl_dropin_edit.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_dropin_edit.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/sysctl/sysctl_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_hello.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/sysctl/sysctl_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_inspect.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/sysctl/sysctl_network_profile.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_network_profile.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/sysctl/sysctl_one_parameter.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_one_parameter.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/sysctl/sysctl_security_profile.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_security_profile.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/sysctl/sysctl_staged_apply.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_staged_apply.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/systemd_networkd/systemd_networkd_activate.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_activate.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/systemd_networkd/systemd_networkd_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_article_common.py) | ✅ | no per-host output |
| [`examples/articles/systemd_networkd/systemd_networkd_bond.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_bond.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/systemd_networkd/systemd_networkd_cleanup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_cleanup.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/systemd_networkd/systemd_networkd_dhcp.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_dhcp.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/systemd_networkd/systemd_networkd_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_hello.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/systemd_networkd/systemd_networkd_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_inspect.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/systemd_networkd/systemd_networkd_rendered.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_rendered.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/systemd_networkd/systemd_networkd_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_service.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/systemd_networkd/systemd_networkd_static.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_static.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/tailscale/tailscale_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_article_common.py) | ✅ | no per-host output |
| [`examples/articles/tailscale/tailscale_connect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_connect.py) | ❌ | no per-host output |
| [`examples/articles/tailscale/tailscale_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_hello.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/tailscale/tailscale_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_inspect.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/tailscale/tailscale_install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_install.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/tailscale/tailscale_subnet_router.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_subnet_router.py) | ❌ | no per-host output |
| [`examples/articles/tailscale/wireguard_tunnel.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/wireguard_tunnel.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/uv/uv_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_article_common.py) | ✅ | no per-host output |
| [`examples/articles/uv/uv_bootstrap.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_bootstrap.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/uv/uv_environment.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_environment.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/uv/uv_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_hello.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/uv/uv_maintenance.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_maintenance.py) | ❌ | exited 2 in `argparse` at capture; a bare run now previews both account-wide policies once the bootstrap stages converge and `--apply` still demands one |
| [`examples/articles/uv/uv_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_packages.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/uv/uv_python.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_python.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/uv/uv_tools.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/uv/uv_tools.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/articles/website/deprovision_website.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/deprovision_website.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04 |
| [`examples/articles/website/hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/hello.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/website/https.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/https.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/website/nginx.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/nginx.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/website/operations.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/operations.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; plan preview only; no `--apply` |
| [`examples/articles/website/static_site.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/static_site.py) | ✅ | roster filtered to Ubuntu 26.04, Ubuntu 24.04, Ubuntu 22.04; plan preview only; no `--apply` |
| [`examples/articles/website/web_app.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/web_app.py) | ❌ | exited 1 at capture; requires `REEMOTE_APP_SECRET` in the control environment, as designed |
| [`examples/articles/website/website.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/website.py) | ✅ | no per-host output |
| [`examples/articles/website/website_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/website_article_common.py) | ✅ | no per-host output |
| [`examples/demonstrations/composition/deprovision_composition.py`](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/deprovision_composition.py) | ✅ | log only names Alma 10.3, CentOS 9 |
| [`examples/demonstrations/connectors/docker_files.py`](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/connectors/docker_files.py) | ✅ | no per-host output |
| [`examples/demonstrations/environment/environment_apt_proxy.py`](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/environment/environment_apt_proxy.py) | ✅ | log only names Alma 10.3, Alpine 3.25, Ubuntu 26.04 |
| [`examples/demonstrations/waves/barrier_act.py`](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/barrier_act.py) | ✅ | no per-host output |
| [`examples/demonstrations/waves/barrier_fact.py`](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/barrier_fact.py) | ✅ | no per-host output |
| [`examples/demonstrations/waves/checkpoint_handler.py`](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/checkpoint_handler.py) | ✅ | no per-host output |
| [`examples/demonstrations/waves/control_fetch.py`](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/control_fetch.py) | ✅ | no per-host output |
| [`examples/demonstrations/waves/dry_one_wave.py`](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/dry_one_wave.py) | ✅ | no per-host output |
| [`examples/demonstrations/waves/role_outputs_relay.py`](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/role_outputs_relay.py) | ✅ | no per-host output |
| [`examples/demonstrations/waves/run_waves_report.py`](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/run_waves_report.py) | ✅ | no per-host output |
| [`examples/demonstrations/waves/scope_two_instances.py`](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/scope_two_instances.py) | ✅ | no per-host output |
| [`examples/demonstrations/waves/vars_typed.py`](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/vars_typed.py) | ✅ | no per-host output |
| [`examples/modules/apt/apt_ppa.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_ppa.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/apt/apt_repo.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_repo.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/apt/apt_update.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_update.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/buildx/buildx_active_builder.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_active_builder.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/buildx/buildx_available.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_available.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/buildx/buildx_build.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_build.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/buildx/buildx_builder.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_builder.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/buildx/buildx_builders.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_builders.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/buildx/buildx_disk_usage.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_disk_usage.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/buildx/buildx_prune.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_prune.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/buildx/buildx_use.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_use.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/buildx/deprovision_podman.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/deprovision_podman.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/buildx/provision_podman.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/provision_podman.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/caddy/caddy_config.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_config.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/caddy/caddy_config_validation.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_config_validation.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/caddy/caddy_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_packages.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/caddy/caddy_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_service.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/caddy/caddy_service_enabled.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_service_enabled.py) | ✅ | log only names Alpine 3.25, Alpine 3.22 |
| [`examples/modules/caddy/caddy_service_state.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_service_state.py) | ✅ | log only names Alpine 3.25, Alpine 3.22 |
| [`examples/modules/caddy/caddy_validate.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_validate.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/caddy/deploy_caddy.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/deploy_caddy.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/caddy/deprovision_caddy.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/deprovision_caddy.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/caddy/provision_caddy.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/provision_caddy.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/cargo/cargo_cache_clean.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/cargo/cargo_cache_clean.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/cargo/cargo_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/cargo/cargo_packages.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/crowdsec/crowdsec_acquis_config.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_acquis_config.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/crowdsec/crowdsec_bouncer.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_bouncer.py) | ✅ | no per-host output |
| [`examples/modules/crowdsec/deprovision_crowdsec.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/deprovision_crowdsec.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/crowdsec/provision_crowdsec.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/provision_crowdsec.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/dnf/deprovision_dnf.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/deprovision_dnf.py) | ✅ | log only names Alma 10.3, CentOS 9 |
| [`examples/modules/docker_compose_v2/deprovision_docker_compose_v2.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/deprovision_docker_compose_v2.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/docker_compose_v2/docker_compose_v2_compose.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_compose.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/docker_compose_v2/docker_compose_v2_project_services.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_project_services.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/docker_compose_v2/docker_compose_v2_projects.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_projects.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/docker_compose_v2/docker_compose_v2_pull_or_build.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_pull_or_build.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/docker_compose_v2/docker_compose_v2_rendered_config.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_rendered_config.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/docker_compose_v2/docker_compose_v2_service_exec.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_service_exec.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/docker_compose_v2/docker_compose_v2_up_check.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_up_check.py) | 🕒 | budget expired at 60s |
| [`examples/modules/docker_compose_v2/docker_compose_v2_version.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_version.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/docker_compose_v2/provision_docker_compose_v2.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/provision_docker_compose_v2.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/fail2ban/deprovision_fail2ban.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/deprovision_fail2ban.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/fail2ban/fail2ban_banned_ips.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/fail2ban_banned_ips.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/fail2ban/fail2ban_example_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/fail2ban_example_common.py) | ✅ | no per-host output |
| [`examples/modules/fail2ban/fail2ban_jail_status.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/fail2ban_jail_status.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/fail2ban/fail2ban_jails.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/fail2ban_jails.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/fail2ban/provision_fail2ban.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/provision_fail2ban.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/flatpak/flatpak_flatpak_package.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/flatpak/flatpak_flatpak_package.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/flatpak/flatpak_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/flatpak/flatpak_packages.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/flatpak/install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/flatpak/install.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/fluent_bit/deprovision_fluent_bit.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/deprovision_fluent_bit.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/go/go_build.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_build.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/go/go_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_packages.py) | 🕒 | budget expired at 60s |
| [`examples/modules/iptables/deprovision_iptables.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/deprovision_iptables.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/iptables/provision_iptables.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/provision_iptables.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/lxc/deprovision_lxc.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/deprovision_lxc.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/lxc/lxc_attach.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_attach.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/lxc/lxc_config.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_config.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/lxc/lxc_container.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_container.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/lxc/lxc_lxc_config.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_config.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/lxc/lxc_lxc_config_file.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_config_file.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/lxc/lxc_lxc_config_path.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_config_path.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/lxc/lxc_lxc_container_info.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_container_info.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/lxc/lxc_lxc_containers.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_containers.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/lxc/lxc_lxc_snapshots.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_snapshots.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/lxc/lxc_lxc_templates.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_templates.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/lxc/lxc_snapshot.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_snapshot.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/lxc/lxc_state.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_state.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/lxc/provision_lxc.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/provision_lxc.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/lxd/provision_lxd.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/provision_lxd.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/mysql/deprovision_mysql.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/deprovision_mysql.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/mysql/mysql_database.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_database.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/mysql/provision_mysql.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/provision_mysql.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/nftables/nftables_example_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_example_common.py) | ✅ | no per-host output |
| [`examples/modules/npm/deprovision_npm.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/deprovision_npm.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/npm/npm_npm_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/npm_npm_packages.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/openrc/openrc_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_service.py) | ❌ | `is_alpine` |
| [`examples/modules/pam_u2f/pam_u2f_enable_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_enable_service.py) | ❌ | no per-host output |
| [`examples/modules/pip/pip_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pip/pip_packages.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/pip/pip_venv.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pip/pip_venv.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/pnpm/deprovision_pnpm.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/deprovision_pnpm.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/pnpm/pnpm_install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_install.py) | 🕒 | budget expired at 60s; no per-host output |
| [`examples/modules/podman/podman_podman_container_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_container_inspect.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/podman/podman_podman_image_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_image_inspect.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/podman/podman_podman_images.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_images.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/podman/podman_podman_networks.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_networks.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/podman/podman_podman_pods.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_pods.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/podman/podman_podman_ps.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_ps.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/podman/podman_podman_quadlets.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_quadlets.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/podman/podman_podman_system_info.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_system_info.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/podman/podman_podman_volumes.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_volumes.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/podman/provision_podman_runtime.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/provision_podman_runtime.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/postgresql/deprovision_postgresql.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/deprovision_postgresql.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/postgresql/provision_postgresql.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/provision_postgresql.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/quadlet/deprovision_quadlet.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/deprovision_quadlet.py) | ✅ | log only names Alpine 3.25, Alpine 3.22 |
| [`examples/modules/quadlet/provision_quadlet.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/provision_quadlet.py) | ❌ | skipped hosts |
| [`examples/modules/quadlet/quadlet_quadlet_generator_path.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_quadlet_generator_path.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/quadlet/quadlet_quadlet_lint.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_quadlet_lint.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/quadlet/quadlet_unit.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_unit.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/rustup/rustup_components.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_components.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/snap/deprovision_snap.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/deprovision_snap.py) | ✅ | log only names Alma 10.3, CentOS 9 |
| [`examples/modules/snap/provision_snap.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/provision_snap.py) | ✅ | log only names Alma 10.3, CentOS 9 |
| [`examples/modules/snap/snap_options.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/snap_options.py) | ❌ | `is_ubuntu_or_redhat` |
| [`examples/modules/step_ca/step_ca_ensure_provisioner.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_ensure_provisioner.py) | ❌ | no per-host output |
| [`examples/modules/systemd/deprovision_systemd.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/deprovision_systemd.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/modules/systemd/systemd_daemon_reload.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_daemon_reload.py) | ✅ | the example skips the whole roster |
| [`examples/modules/systemd/systemd_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_service.py) | ❌ | `is_systemd` |
| [`examples/modules/systemd_networkd/deprovision_systemd_networkd.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/deprovision_systemd_networkd.py) | ✅ | log only names Alma 10.3, CentOS 9 |
| [`examples/modules/systemd_networkd/provision_systemd_networkd.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/provision_systemd_networkd.py) | ✅ | log only names Alma 10.3, CentOS 9 |
| [`examples/modules/systemd_networkd/systemd_networkd_networkd_unit_file.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_networkd_unit_file.py) | ✅ | log only names Alma 10.3, Alpine 3.25, Alpine 3.22, Ubuntu 22.04, Ubuntu 24.04 |
| [`examples/modules/systemd_networkd/systemd_networkd_reconfigure_links.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_reconfigure_links.py) | ❌ | `runs_networkd` |
| [`examples/modules/tailscale/tailscale_configure_node.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_configure_node.py) | ❌ | no per-host output |
| [`examples/modules/tailscale/tailscale_ensure_authenticated.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_ensure_authenticated.py) | ❌ | no per-host output |
| [`examples/modules/tailscale/tailscale_ensure_connection_state.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_ensure_connection_state.py) | 🕒 | budget expired at 60s |
| [`examples/modules/tailscale/tailscale_example_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_example_common.py) | ✅ | no per-host output |
| [`examples/modules/ufw/ufw_state.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_state.py) | ❌ | `is_redhat` |
| [`examples/modules/uv/uv_packages_venv.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_packages_venv.py) | ✅ | no per-host output |
| [`examples/modules/wireguard/wireguard_sync_peers.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_sync_peers.py) | ✅ | verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/zabbix/zabbix_api.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zabbix/zabbix_api.py) | ✅ | log only names Alpine 3.25, Alpine 3.22 |
| [`examples/modules/zfs/deprovision_zfs.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/deprovision_zfs.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/modules/zfs/provision_zfs.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/provision_zfs.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/apache.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/apache.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/apache_php_fpm.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/apache_php_fpm.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/aws_inspector.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/aws_inspector.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/backup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/backup.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/certbot.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/certbot.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/roles/clamav.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/clamav.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/containerd.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/containerd.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/daemonize.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/daemonize.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04 |
| [`examples/roles/datadog.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/datadog.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/dotfiles.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/dotfiles.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/drush.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/drush.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/elasticsearch.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/elasticsearch.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/exim.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/exim.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/firewall.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/firewall.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/fluentd.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/fluentd.py) | ✅ | the example skips the whole roster; log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/git.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/git.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/gitlab.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/gitlab.py) | ✅ | the example skips the whole roster |
| [`examples/roles/glusterfs.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/glusterfs.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/go.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/go.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/haproxy.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/haproxy.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/helm.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/helm.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/htpasswd.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/htpasswd.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/java.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/java.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/kibana.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/kibana.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/logstash.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/logstash.py) | 🕒 | budget expired at 300s |
| [`examples/roles/mailhog.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/mailhog.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/memcached.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/memcached.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/minio.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/minio.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/munin_node.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/munin_node.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/nfs.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/nfs.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/ntp.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/ntp.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/packer.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/packer.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/passenger.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/passenger.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/roles/php.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/php_memcached.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_memcached.py) | 🕒 | budget expired at 60s |
| [`examples/roles/php_mysql.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_mysql.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/php_pecl.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_pecl.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/php_pgsql.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_pgsql.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/php_redis.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_redis.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/php_versions.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_versions.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/php_xdebug.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_xdebug.py) | ✅ | log only names Ubuntu 22.04, Ubuntu 24.04 |
| [`examples/roles/pip.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/pip.py) | ❌ | `is_ubuntu` |
| [`examples/roles/postfix.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/postfix.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/postgresql.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/postgresql.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/rabbitmq.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/rabbitmq.py) | 🕒 | budget expired at 60s; skipped hosts |
| [`examples/roles/repo_epel.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/repo_epel.py) | ✅ | log only names Alma 10.3, CentOS 9 |
| [`examples/roles/repo_remi.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/repo_remi.py) | ✅ | log only names Alma 10.3, CentOS 9 |
| [`examples/roles/samba.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/samba.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/security.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/security.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/solr.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/solr.py) | 🕒 | budget expired at 60s |
| [`examples/roles/ssh_chroot_jail.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/ssh_chroot_jail.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04; verdict and cells from the 2026-12-08 failing-subset re-run |
| [`examples/roles/supervisor.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/supervisor.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/swap.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/swap.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/systemd.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/systemd.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/users.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/users.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/varnish.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/varnish.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 26.04 |
| [`examples/roles/zabbix_agent.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/zabbix_agent.py) | ✅ | log only names Alma 10.3, CentOS 9, Ubuntu 24.04 |
