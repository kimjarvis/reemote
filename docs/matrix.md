# Example Test Matrix

Every example program under `examples/`, run live against the demo hosts, with
one column per operating system that was tested. The sweep ran on 6 December
2026: 990 scripts, each executed once against the whole eight-host inventory,
with the child's exit status and stdout captured per script.

| | |
| --- | --- |
| Examples swept | 990 |
| Corpus | 905 example programs, 33 deprovisioners, 27 provisioners, 23 shared helpers, 2 package markers |
| Result | 794 passed, 194 failed, 2 timed out |
| Hosts | 8 hosts, 6 distinct OS releases |
| Verdicts | `.cache/sweep/results.txt`, with `.cache/sweep/rerun_results.txt` |
| Per-host detail | `.cache/sweep/logs/` and `.cache/sweep/rerun_logs/` |
| Example names | link to the file on `main` |
| Roles re-sweep | `examples/roles` alone was re-run on 7 December against the current seven-host inventory; that section carries its own roster |

That is every runnable example the sweep could reach: the tree it ran against
held 991 `*.py` files under `examples/` and only
`articles/docker_compose_v2/assets/app/app_runtime.py` was skipped, because it is
an application file staged into a container rather than a program to run.
`main` carries 1001 example programs now, 11 added by
later work, and every row's file is present there, so no link is dead.

## Legend

| Cell | Meaning |
| --- | --- |
| ✅ | The example executed successfully on that OS |
| ❌ | The example did not execute successfully on that OS |
| 🕒 | The example was still running when its 300-second budget expired |
| (blank) | The example is guarded from running on that OS |

A blank is a guard rather than a result. It covers the family guards
(`when=is_redhat` and its relatives, reported as
`<host>: <request> [skipped: when guard <name>]`) and an example's own
eligibility line (`== Skipped (when guard is_alpine): web1, web2 ==`), which is
also how an example says a host is unsuitable for reasons of state, not OS. One
example, `selinux_op_kernel_enabled.py`, is blank across the row: the five
non-RedHat hosts fell to the family guard and the three RedHat hosts to a
`mixed or unknown boot entries` check, so it passed having run nowhere.

The 30 scripts the sweep killed at 60 seconds were re-run solo at 300 seconds:
eight then passed, 20 failed and 2 still timed out, which is the row state below.

## Tested operating systems

Column labels come from the sweep's own `server.LinuxDistribution` capture and
not from the host names, which have drifted: `ubuntu22` now runs Ubuntu 26.04,
so two columns are Ubuntu 26.04 and the name is only a host identifier.

| Column | Host | Observed distribution | Family |
| --- | --- | --- | --- |
| CentOS 9 (web1) | `web1` | CentOS Stream 9 | RedHat |
| CentOS 9 (web2) | `web2` | CentOS Stream 9 | RedHat |
| Alma 10.3 | `alma10` | AlmaLinux 10.3 (Mauve Lion) | RedHat |
| Alpine 3.22 | `alpine322` | Alpine Linux 3.22.8 | Alpine |
| Alpine 3.24 | `alpine324` | Alpine Linux 3.24.4 | Alpine |
| Ubuntu 26.04 (ubuntu22) | `ubuntu22` | Ubuntu 26.04.1 LTS (resolute) | Ubuntu |
| Ubuntu 24.04 | `ubuntu24` | Ubuntu 24.04.5 LTS (noble) | Ubuntu |
| Ubuntu 26.04 (ubuntu26) | `ubuntu26` | Ubuntu 26.04.1 LTS (resolute) | Ubuntu |

## Column totals

| Column | ✅ | ❌ | 🕒 | guarded |
| --- | --- | --- | --- | --- |
| CentOS 9 (web1) | 737 | 190 | 2 | 61 |
| CentOS 9 (web2) | 737 | 190 | 2 | 61 |
| Alma 10.3 | 737 | 190 | 2 | 61 |
| Alpine 3.22 | 507 | 182 | 1 | 300 |
| Alpine 3.24 | 507 | 182 | 1 | 300 |
| Ubuntu 26.04 (ubuntu22) | 668 | 190 | 1 | 131 |
| Ubuntu 24.04 | 668 | 190 | 1 | 131 |
| Ubuntu 26.04 (ubuntu26) | 668 | 190 | 1 | 131 |

By family, the same numbers:

| Family | hosts | ✅ | ❌ | 🕒 | guarded |
| --- | --- | --- | --- | --- | --- |
| Ubuntu | 3 | 2004 | 570 | 3 | 393 |
| RedHat | 3 | 2211 | 570 | 6 | 183 |
| Alpine | 2 | 1014 | 364 | 2 | 600 |

## How to read a row

The sweep judges an example, not an example-on-an-OS: one script drives the
whole roster and reports one exit status. A row is therefore uniform except
where a guard blanks a column, and the matrix does not pretend to know which
OS of a failed row was at fault. Where the log does say, the section below
names it:

- 150 of the 194 failures isolate to a host or a distribution.
- 44 end in a traceback that names neither.

A cross is also not a verdict on the library. The roster is shared live state,
and issue #112's triage sorts these failures into host-baseline gaps (no
podman, caddy or bash on Alpine; package repositories with no release for the
host's codename), lost egress, inventory drift and a small number of genuine
library defects, of which the `IndexError` fixed in #114 is one.

## Matrix

### `examples/actions`

_8 examples: 8 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**action_in_deploy_guard.py**](https://github.com/kimjarvis/reemote/blob/main/examples/actions/action_in_deploy_guard.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**action_script.py**](https://github.com/kimjarvis/reemote/blob/main/examples/actions/action_script.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**action_shell.py**](https://github.com/kimjarvis/reemote/blob/main/examples/actions/action_shell.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**action_shell_env.py**](https://github.com/kimjarvis/reemote/blob/main/examples/actions/action_shell_env.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**action_shell_sudo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/actions/action_shell_sudo.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**action_wait_for_connection.py**](https://github.com/kimjarvis/reemote/blob/main/examples/actions/action_wait_for_connection.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**deploy_action_deploy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/actions/deploy_action_deploy.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**deprovision_actions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/actions/deprovision_actions.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/alpine`

_9 examples: 9 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**alpine_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/alpine_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**bootstrap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/bootstrap.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**configure.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/configure.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fallback.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/fallback.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**firewall.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/firewall.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**inventory_summary.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/inventory_summary.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**restart_ssh.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/restart_ssh.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**stage_scan.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/stage_scan.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/caddy`

_9 examples: 8 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**caddy_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/caddy_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**https_site.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/https_site.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**inspect_caddy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/inspect_caddy.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/install.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**reverse_proxy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/reverse_proxy.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**static_site.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/static_site.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**validate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/validate.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**vendor_repo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/vendor_repo.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/crontab`

_11 examples: 11 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**crontab_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/crontab_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**environment.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/environment.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**inspect_crontab.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/inspect_crontab.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**remove.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/remove.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**remove_system.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/remove_system.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**schedule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/schedule.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**seed_maintenance.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/seed_maintenance.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**special_time.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/special_time.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**stage_jobs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/stage_jobs.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**system_cron.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/system_cron.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**update.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crontab/update.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/crowdsec`

_16 examples: 14 passed, 2 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**crowdsec_agents.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_agents.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crowdsec_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crowdsec_bootstrap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_bootstrap.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crowdsec_bouncers.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_bouncers.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crowdsec_decisions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_decisions.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crowdsec_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crowdsec_hub.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_hub.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crowdsec_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_inspect.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crowdsec_tunnel.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/crowdsec_tunnel.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fail2ban_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fail2ban_bans.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_bans.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**fail2ban_check_filters.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_check_filters.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fail2ban_configure.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_configure.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fail2ban_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fail2ban_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_inspect.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**fail2ban_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_install.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/docker_compose_v2`

_9 examples: 8 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**bootstrap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/bootstrap.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**compose_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/compose_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**compose_deploy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/compose_deploy.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**compose_stage.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/compose_stage.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**inspect_stack.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/inspect_stack.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**one_off.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/one_off.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**remove.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/remove.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rolling.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/rolling.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/fluent_bit`

_7 examples: 7 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**fluent_bit_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fluent_bit_bootstrap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_bootstrap.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fluent_bit_cpu.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_cpu.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fluent_bit_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fluent_bit_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_inspect.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fluent_bit_logs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_logs.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fluent_bit_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/fluent_bit/fluent_bit_service.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/incus`

_9 examples: 9 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**incus_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**incus_bootstrap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_bootstrap.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**incus_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**incus_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_inspect.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**incus_instances.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_instances.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**incus_network.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_network.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**incus_pools.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_pools.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**incus_power.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_power.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**incus_profile.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/incus/incus_profile.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/linux`

_12 examples: 11 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**app_secrets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/app_secrets.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**caddy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/caddy.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**commands.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/commands.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**conditional.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/conditional.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**deploy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/deploy.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**facts.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/facts.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**inventory_data.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/inventory_data.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**linux_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/linux_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/packages.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**reboot.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/reboot.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**smtp.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/linux/smtp.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/articles/logrotate`

_10 examples: 10 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**app_rule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/app_rule.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**inspect_logrotate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/inspect_logrotate.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**install_package.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/install_package.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**logrotate_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/logrotate_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**multi_app.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/multi_app.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**remove_rules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/remove_rules.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rotate_now.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/rotate_now.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**size_based.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/size_based.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**stage_logs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/stage_logs.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**timer_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/logrotate/timer_state.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/migrate`

_8 examples: 8 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**migrate_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**migrate_configure.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_configure.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**migrate_handler.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_handler.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**migrate_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_install.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**migrate_modules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_modules.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**migrate_page.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_page.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**migrate_probe.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_probe.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**migrate_role.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/migrate/migrate_role.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/netplan`

_9 examples: 9 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**netplan_apply_try.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_apply_try.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**netplan_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**netplan_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_cleanup.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**netplan_dhcp.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_dhcp.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**netplan_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**netplan_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_inspect.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**netplan_rendered.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_rendered.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**netplan_static_ip.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_static_ip.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**netplan_vlan.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/netplan/netplan_vlan.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/nftables`

_9 examples: 9 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**nftables_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**nftables_baseline.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_baseline.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**nftables_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_cleanup.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**nftables_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**nftables_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_inspect.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**nftables_logging.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_logging.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**nftables_ports.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_ports.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**nftables_ruleset.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_ruleset.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**nftables_sets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_sets.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/pam_u2f`

_11 examples: 11 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**configure_global.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/configure_global.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**deploy_2fa.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/deploy_2fa.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**enable_sshd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/enable_sshd.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**enable_sudo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/enable_sudo.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**exempt_accounts.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/exempt_accounts.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**inspect_u2f.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/inspect_u2f.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**install_u2f.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/install_u2f.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**pam_u2f_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/pam_u2f_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**restart_sshd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/restart_sshd.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rollback.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/rollback.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sync_mappings.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/sync_mappings.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/rust`

_6 examples: 1 passed, 5 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**extend_rustup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/extend_rustup.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/hello.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**install_crates.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/install_crates.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**install_rust.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/install_rust.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**run_program.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/run_program.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**rust_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/rust_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/step_ca`

_8 examples: 7 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**step_ca_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_initialize.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_initialize.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_inspect.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_install.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_provisioners.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_provisioners.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**step_ca_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_service.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_standdown.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_standdown.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/sysctl`

_9 examples: 9 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**sysctl_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_cleanup.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_dropin_edit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_dropin_edit.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_inspect.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_network_profile.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_network_profile.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_one_parameter.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_one_parameter.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_security_profile.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_security_profile.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**sysctl_staged_apply.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/sysctl/sysctl_staged_apply.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/systemd_networkd`

_10 examples: 10 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**systemd_networkd_activate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_activate.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_networkd_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_networkd_bond.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_bond.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_networkd_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_cleanup.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_networkd_dhcp.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_dhcp.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_networkd_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_networkd_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_inspect.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_networkd_rendered.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_rendered.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_networkd_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_service.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_networkd_static.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/systemd_networkd/systemd_networkd_static.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/tailscale`

_7 examples: 5 passed, 2 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**tailscale_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**tailscale_connect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_connect.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**tailscale_hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**tailscale_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_inspect.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**tailscale_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_install.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**tailscale_subnet_router.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_subnet_router.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**wireguard_tunnel.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/wireguard_tunnel.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/articles/website`

_9 examples: 8 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_website.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/deprovision_website.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hello.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/hello.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**https.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/https.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**nginx.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/nginx.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**operations.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/operations.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**static_site.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/static_site.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**web_app.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/web_app.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**website.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/website.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**website_article_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/articles/website/website_article_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/demonstrations/composition`

_12 examples: 12 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**composed_baseline_dedupe.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/composed_baseline_dedupe.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**composed_environments.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/composed_environments.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**composed_family_tag_roles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/composed_family_tag_roles.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**composed_patch_window.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/composed_patch_window.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**composed_per_host_roles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/composed_per_host_roles.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**composed_repo_ordering.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/composed_repo_ordering.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**composed_sudo_policy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/composed_sudo_policy.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**composed_when_guard.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/composed_when_guard.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**conf_d_cleanup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/conf_d_cleanup.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**deprovision_composition.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/deprovision_composition.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**handler_restart.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/handler_restart.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**two_deploy_split.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/composition/two_deploy_split.py) | ✅ | ✅ | ✅ |  |  |  |  |  |

### `examples/demonstrations/connectors`

_1 examples: 1 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**docker_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/connectors/docker_files.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/demonstrations/environment`

_1 examples: 1 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**environment_apt_proxy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/environment/environment_apt_proxy.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/demonstrations/privilege`

_3 examples: 3 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**privilege_doas.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/privilege/privilege_doas.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**privilege_su.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/privilege/privilege_su.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**privilege_sudo_pw.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/privilege/privilege_sudo_pw.py) | ✅ | ✅ | ✅ |  |  |  |  |  |

### `examples/demonstrations/waves`

_9 examples: 9 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**barrier_act.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/barrier_act.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**barrier_fact.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/barrier_fact.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**checkpoint_handler.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/checkpoint_handler.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**control_fetch.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/control_fetch.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**dry_one_wave.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/dry_one_wave.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**role_outputs_relay.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/role_outputs_relay.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**run_waves_report.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/run_waves_report.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**scope_two_instances.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/scope_two_instances.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**vars_typed.py**](https://github.com/kimjarvis/reemote/blob/main/examples/demonstrations/waves/vars_typed.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/apk`

_13 examples: 13 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**apk_apk_autoremovable.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_apk_autoremovable.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**apk_apk_explicit_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_apk_explicit_packages.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**apk_apk_package.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_apk_package.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**apk_apk_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_apk_packages.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**apk_apk_repositories.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_apk_repositories.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**apk_apk_upgradable.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_apk_upgradable.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**apk_autoremove.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_autoremove.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**apk_hold.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_hold.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**apk_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_packages.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**apk_repository.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_repository.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**apk_update.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_update.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**apk_upgrade.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_upgrade.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**apk_virtual.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apk/apk_virtual.py) |  |  |  | ✅ | ✅ |  |  |  |

### `examples/modules/apt`

_24 examples: 22 passed, 2 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**apt_apt_autoremovable.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_apt_autoremovable.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_apt_held_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_apt_held_packages.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_apt_keys.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_apt_keys.py) |  |  |  |  |  | ❌ | ❌ | ❌ |
| [**apt_apt_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_apt_packages.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_apt_policy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_apt_policy.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_apt_sources.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_apt_sources.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_apt_update_stamp.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_apt_update_stamp.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_apt_upgradable.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_apt_upgradable.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_auto_remove.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_auto_remove.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_autoclean.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_autoclean.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_build_dep.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_build_dep.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_clean.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_clean.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_deb.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_deb.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_dist_upgrade.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_dist_upgrade.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_fix_broken.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_fix_broken.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_key.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**apt_mark.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_mark.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_packages.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_ppa.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_ppa.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_repo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_repo.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_simulate_operation_will_change.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_simulate_operation_will_change.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_sources_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_sources_file.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_update.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_update.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**apt_upgrade.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_upgrade.py) |  |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/modules/buildx`

_11 examples: 10 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**__init__.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/__init__.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**buildx_active_builder.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_active_builder.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**buildx_available.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_available.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**buildx_build.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_build.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**buildx_builder.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_builder.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**buildx_builders.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_builders.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**buildx_disk_usage.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_disk_usage.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**buildx_prune.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_prune.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**buildx_use.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/buildx_use.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**deprovision_podman.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/deprovision_podman.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**provision_podman.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/provision_podman.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/caddy`

_11 examples: 4 passed, 7 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**caddy_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_config.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**caddy_config_validation.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_config_validation.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**caddy_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_packages.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**caddy_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_service.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**caddy_service_enabled.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_service_enabled.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**caddy_service_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_service_state.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**caddy_validate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_validate.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**caddy_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**deploy_caddy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/deploy_caddy.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**deprovision_caddy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/deprovision_caddy.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_caddy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/provision_caddy.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/cargo`

_7 examples: 6 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**cargo_cache_clean.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/cargo/cargo_cache_clean.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**cargo_cargo_available_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/cargo/cargo_cargo_available_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**cargo_cargo_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/cargo/cargo_cargo_config.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**cargo_cargo_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/cargo/cargo_cargo_packages.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**cargo_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/cargo/cargo_packages.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**deprovision_cargo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/cargo/deprovision_cargo.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_cargo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/cargo/provision_cargo.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/crontab`

_6 examples: 6 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**crontab_cron_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crontab/crontab_cron_file.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crontab_cron_file_entries.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crontab/crontab_cron_file_entries.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crontab_cron_file_raw.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crontab/crontab_cron_file_raw.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crontab_cron_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crontab/crontab_cron_files.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crontab_crontab.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crontab/crontab_crontab.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crontab_crontab_entries.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crontab/crontab_crontab_entries.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/crowdsec`

_9 examples: 2 passed, 7 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**crowdsec_acquis_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_acquis_config.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**crowdsec_bouncer.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_bouncer.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**crowdsec_collections.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_collections.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**crowdsec_decisions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_decisions.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**crowdsec_hub_upgrade.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_hub_upgrade.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**crowdsec_inventory.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_inventory.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**crowdsec_machine.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_machine.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**deprovision_crowdsec.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/deprovision_crowdsec.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_crowdsec.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/provision_crowdsec.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/modules/dnf`

_20 examples: 19 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_dnf.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/deprovision_dnf.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**dnf_available_groups.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_available_groups.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**dnf_clean.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_clean.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**dnf_disabled_modules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_disabled_modules.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**dnf_dnf_upgradable.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_dnf_upgradable.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**dnf_enabled_modules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_enabled_modules.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**dnf_group.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_group.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**dnf_groups.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_groups.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**dnf_installed_modules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_installed_modules.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**dnf_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_key.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**dnf_makecache.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_makecache.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**dnf_module.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_module.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**dnf_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_packages.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**dnf_repo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_repo.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**dnf_repo_list.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_repo_list.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**dnf_repositories.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_repositories.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**dnf_rpm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_rpm.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**dnf_update.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_update.py) | ❌ | ❌ | ❌ |  |  |  |  |  |
| [**rpm_gpg_keys.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/rpm_gpg_keys.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**rpm_provides.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/rpm_provides.py) | ✅ | ✅ | ✅ |  |  |  |  |  |

### `examples/modules/docker_compose_v2`

_9 examples: 1 passed, 8 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**__init__.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/__init__.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**docker_compose_v2_compose.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_compose.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**docker_compose_v2_project_services.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_project_services.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**docker_compose_v2_projects.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_projects.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**docker_compose_v2_pull_or_build.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_pull_or_build.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**docker_compose_v2_rendered_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_rendered_config.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**docker_compose_v2_service_exec.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_service_exec.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**docker_compose_v2_up_check.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_up_check.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**docker_compose_v2_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_version.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/modules/fail2ban`

_9 examples: 9 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_fail2ban.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/deprovision_fail2ban.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ensure_ip_banned.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/ensure_ip_banned.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**ensure_ip_unbanned.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/ensure_ip_unbanned.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**fail2ban_banned_ips.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/fail2ban_banned_ips.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fail2ban_example_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/fail2ban_example_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fail2ban_jail_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/fail2ban_jail_status.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fail2ban_jails.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/fail2ban_jails.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_fail2ban.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/provision_fail2ban.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**reload_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fail2ban/reload_config.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/files`

_35 examples: 34 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/deprovision_files.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**dnf_put_get.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/dnf_put_get.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**files_block.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_block.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_copy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_copy.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_directory.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_directory.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_directory_entries.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_directory_entries.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_download.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_download.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_edit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_edit.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_fetch_url.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_fetch_url.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_file.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_find_directories.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_find_directories.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_find_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_find_files.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_find_files_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_find_files_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_find_in_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_find_in_file.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_find_in_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_find_in_files.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_find_links.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_find_links.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_flags.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_flags.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_flags_converge.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_flags_converge.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_get.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_get.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_htpasswd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_htpasswd.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_ini_option.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_ini_option.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_install.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_link.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_link.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_md5.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_md5.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_move.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_move.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_op_directory.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_op_directory.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_op_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_op_file.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_op_link.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_op_link.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_put.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_put.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_same_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_same_file.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_sha256.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_sha256.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_sha384.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_sha384.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_socket.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_socket.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_transform.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_transform.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**files_unarchive.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/files/files_unarchive.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/modules/firewalld`

_25 examples: 24 passed, 0 failed, 1 timed out._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**firewalld_default_zone.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_default_zone.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_firewalld_default_zone.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_firewalld_default_zone.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_firewalld_ipsets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_firewalld_ipsets.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_firewalld_policies.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_firewalld_policies.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_firewalld_services.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_firewalld_services.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_firewalld_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_firewalld_status.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_firewalld_status_password_sudo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_firewalld_status_password_sudo.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_firewalld_zones.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_firewalld_zones.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_forward.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_forward.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_forward_port.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_forward_port.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_icmp_block.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_icmp_block.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_icmp_block_inversion.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_icmp_block_inversion.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_interface.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_interface.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_ipset.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_ipset.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_lockdown.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_lockdown.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_masquerade.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_masquerade.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_panic.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_panic.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_port.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_port.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_protocol.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_protocol.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_reload.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_reload.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_rich_rule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_rich_rule.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_service.py) | 🕒 | 🕒 | 🕒 |  |  |  |  |  |
| [**firewalld_source.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_source.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_zone.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_zone.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**firewalld_zone_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/firewalld/firewalld_zone_service.py) | ✅ | ✅ | ✅ |  |  |  |  |  |

### `examples/modules/flatpak`

_3 examples: 2 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**flatpak_flatpak_package.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/flatpak/flatpak_flatpak_package.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**flatpak_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/flatpak/flatpak_packages.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/flatpak/install.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/fluent_bit`

_10 examples: 5 passed, 5 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_fluent_bit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/deprovision_fluent_bit.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fluent_bit_buffer_stats.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_buffer_stats.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fluent_bit_config_check.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_config_check.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fluent_bit_configure.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_configure.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**fluent_bit_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_install.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**fluent_bit_pipeline_include.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_pipeline_include.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**fluent_bit_plugins.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_plugins.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fluent_bit_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_service.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**fluent_bit_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_fluent_bit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/provision_fluent_bit.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/modules/gem`

_5 examples: 5 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_gem.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gem/deprovision_gem.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gem_gem_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gem/gem_gem_packages.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gem_gem_remote_versions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gem/gem_gem_remote_versions.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gem_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gem/gem_packages.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_gem.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gem/provision_gem.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/git`

_16 examples: 16 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**git_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_config.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_branch.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_branch.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_config.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_head_detached.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_head_detached.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_is_repo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_is_repo.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_local_commit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_local_commit.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_remote_branch_commit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_remote_branch_commit.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_remote_url.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_remote_url.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_ssh_key_configured.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_ssh_key_configured.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_status.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_submodule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_submodule.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_tag.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_tag.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_git_tracking_branch.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_git_tracking_branch.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_repo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_repo.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_repo_local_update.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_repo_local_update.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git_worktree.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/git/git_worktree.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/go`

_13 examples: 13 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_go.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/deprovision_go.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_build.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_build.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_cache_clean.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_cache_clean.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_env.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_env.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_go_binary_build_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_go_binary_build_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_go_env.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_go_env.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_go_installed_sdks.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_go_installed_sdks.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_go_latest_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_go_latest_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_go_module_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_go_module_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_go_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_go_packages.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_go_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_go_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**go_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/go_packages.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_go.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/go/provision_go.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/gpg`

_17 examples: 16 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_gpg.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/deprovision_gpg.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_dearmor.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_dearmor.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_delete_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_delete_key.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_export_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_export_key.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_gen_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_gen_key.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_gpg_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_gpg_key.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_gpg_key_details.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_gpg_key_details.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_gpg_keyrings.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_gpg_keyrings.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**gpg_gpg_keys.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_gpg_keys.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_gpg_secret_keys.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_gpg_secret_keys.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_gpg_trust.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_gpg_trust.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_gpg_verify.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_gpg_verify.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_import_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_import_key.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_key.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_refresh_keys.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_refresh_keys.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gpg_trust.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/gpg_trust.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_gpg.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/gpg/provision_gpg.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/hardware`

_15 examples: 15 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_hardware.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/deprovision_hardware.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_block_devices.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_block_devices.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_cpu_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_cpu_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_cpus.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_cpus.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_default_ipv4_address.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_default_ipv4_address.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_disk_stats.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_disk_stats.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_dmi_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_dmi_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_ipv4_addrs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_ipv4_addrs.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_ipv6_addrs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_ipv6_addrs.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_lsblk.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_lsblk.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_memory.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_memory.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_network_devices.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_network_devices.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_smbios_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_smbios_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hardware_swap_enabled.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/hardware_swap_enabled.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_hardware.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/hardware/provision_hardware.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/incus`

_10 examples: 0 passed, 10 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_incus.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/deprovision_incus.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**incus_ensure_instance.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_ensure_instance.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**incus_ensure_network.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_ensure_network.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**incus_ensure_profile.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_ensure_profile.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**incus_ensure_storage_pool.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_ensure_storage_pool.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**incus_incus_instances.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_incus_instances.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**incus_incus_networks.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_incus_networks.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**incus_incus_profiles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_incus_profiles.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**incus_incus_storage_pools.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_incus_storage_pools.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**provision_incus.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/provision_incus.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/modules/iptables`

_26 examples: 25 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_iptables.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/deprovision_iptables.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**iptables_chain.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_chain.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_flush.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_flush.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_ip6tables_chains.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_ip6tables_chains.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_ip6tables_persistence.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_ip6tables_persistence.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_ip6tables_rules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_ip6tables_rules.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_ip6tables_rules_ordered.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_ip6tables_rules_ordered.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_ip6tables_tables.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_ip6tables_tables.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_ip6tables_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_ip6tables_version.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_ip_sets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_ip_sets.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_ipset.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_ipset.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_iptables_chains.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_iptables_chains.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_iptables_modules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_iptables_modules.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_iptables_persistence.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_iptables_persistence.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_iptables_rules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_iptables_rules.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_iptables_rules_ordered.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_iptables_rules_ordered.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_iptables_rules_password_sudo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_iptables_rules_password_sudo.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**iptables_iptables_tables.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_iptables_tables.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_iptables_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_iptables_version.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_policy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_policy.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_restore.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_restore.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_rule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_rule.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_rule_icmp.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_rule_icmp.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_save.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_save.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**iptables_zero.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/iptables_zero.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**provision_iptables.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/provision_iptables.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/logrotate`

_7 examples: 3 passed, 4 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**logrotate_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_config.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**logrotate_rotate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_rotate.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**logrotate_rule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_rule.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**logrotate_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_service.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**logrotate_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_status.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**logrotate_validate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_validate.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**logrotate_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/lxc`

_14 examples: 1 passed, 13 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_lxc.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/deprovision_lxc.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**lxc_attach.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_attach.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**lxc_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_config.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**lxc_container.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_container.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**lxc_lxc_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_config.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**lxc_lxc_config_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_config_file.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**lxc_lxc_config_path.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_config_path.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**lxc_lxc_container_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_container_info.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**lxc_lxc_containers.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_containers.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**lxc_lxc_snapshots.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_snapshots.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**lxc_lxc_templates.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_templates.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**lxc_snapshot.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_snapshot.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**lxc_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_state.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**provision_lxc.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/provision_lxc.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/modules/lxd`

_32 examples: 28 passed, 4 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_lxd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/deprovision_lxd.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**lxd_container.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_container.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_image.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_image.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_image_alias.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_image_alias.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_instance.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_instance.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_instance_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_instance_config.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_instance_copy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_instance_copy.py) | ❌ | ❌ | ❌ |  |  | ❌ | ❌ | ❌ |
| [**lxd_instance_snapshot.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_instance_snapshot.py) | ❌ | ❌ | ❌ |  |  | ❌ | ❌ | ❌ |
| [**lxd_instance_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_instance_state.py) | ❌ | ❌ | ❌ |  |  | ❌ | ❌ | ❌ |
| [**lxd_lxd_containers.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_containers.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_image_aliases.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_image_aliases.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_images.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_images.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_instance_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_instance_config.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_instance_snapshots.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_instance_snapshots.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_instance_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_instance_state.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_instances.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_instances.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_networks.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_networks.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_operations.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_operations.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_profiles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_profiles.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_project_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_project_config.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_projects.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_projects.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_server_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_server_info.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_server_resources.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_server_resources.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_storage_pools.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_storage_pools.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_lxd_storage_volumes.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_lxd_storage_volumes.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_network.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_network.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_operation.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_operation.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_profile.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_profile.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_project.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_project.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_storage_pool.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_storage_pool.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**lxd_storage_volume.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_storage_volume.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**provision_lxd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/provision_lxd.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/mysql`

_29 examples: 27 passed, 2 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_mysql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/deprovision_mysql.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**mysql_database.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_database.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**mysql_dump.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_dump.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**mysql_index.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_index.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_kill.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_kill.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_load.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_load.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_binary_logs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_binary_logs.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_columns.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_columns.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_connections.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_connections.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_databases.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_databases.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_engines.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_engines.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_indexes.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_indexes.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_plugins.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_plugins.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_replication.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_replication.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_status.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_tables.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_tables.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_user_grants.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_user_grants.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_users.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_users.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_mysql_variables.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_mysql_variables.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_optimize.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_optimize.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_plugin.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_plugin.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_privileges.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_privileges.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_replica.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_replica.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_role.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_role.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_sql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_sql.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_table.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_table.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_user.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_user.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**mysql_variable.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_variable.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**provision_mysql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/provision_mysql.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/netplan`

_7 examples: 7 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**netplan_absent.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/netplan/netplan_absent.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_apply.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/netplan/netplan_apply.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/netplan/netplan_config.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_netplan_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/netplan/netplan_netplan_config.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_netplan_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/netplan/netplan_netplan_file.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_netplan_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/netplan/netplan_netplan_files.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**netplan_netplan_renderer.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/netplan/netplan_netplan_renderer.py) |  |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/modules/nftables`

_12 examples: 12 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**nftables_chain.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_chain.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_chains.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_chains.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_example_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_example_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**nftables_rule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_rule.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_rules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_rules.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_ruleset.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_ruleset.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_ruleset_apply.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_ruleset_apply.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_set.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_set.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_set_elements.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_set_elements.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_sets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_sets.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_table.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_table.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**nftables_tables.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/nftables/nftables_tables.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/npm`

_5 examples: 0 passed, 5 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_npm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/deprovision_npm.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**npm_npm_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/npm_npm_packages.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**npm_outdated.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/npm_outdated.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**npm_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/npm_packages.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**provision_npm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/provision_npm.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/modules/openrc`

_10 examples: 9 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**openrc_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_config.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**openrc_custom_runlevel.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_custom_runlevel.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**openrc_ensure.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_ensure.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**openrc_openrc_enabled.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_openrc_enabled.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**openrc_openrc_runlevels.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_openrc_runlevels.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**openrc_openrc_services.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_openrc_services.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**openrc_openrc_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_openrc_status.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**openrc_openrc_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_openrc_version.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**openrc_runlevel.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_runlevel.py) |  |  |  | ✅ | ✅ |  |  |  |
| [**openrc_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_service.py) |  |  |  | ❌ | ❌ |  |  |  |

### `examples/modules/pam_u2f`

_8 examples: 1 passed, 7 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**pam_u2f_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_config.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**pam_u2f_configure.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_configure.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**pam_u2f_enable_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_enable_service.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**pam_u2f_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_install.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**pam_u2f_installed.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_installed.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**pam_u2f_mappings.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_mappings.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**pam_u2f_service_rule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_service_rule.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**pam_u2f_sync_mappings.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_sync_mappings.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/modules/pip`

_5 examples: 3 passed, 2 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_pip.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pip/deprovision_pip.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**pip_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pip/pip_packages.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**pip_venv.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pip/pip_venv.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**pip_virtualenv.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pip/pip_virtualenv.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_pip.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pip/provision_pip.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/pnpm`

_10 examples: 9 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_pnpm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/deprovision_pnpm.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**pnpm_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_install.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**pnpm_modules_up_to_date.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_modules_up_to_date.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**pnpm_outdated.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_outdated.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**pnpm_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_packages.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**pnpm_packages_op.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_packages_op.py) | ❌ | ❌ | ❌ |  |  | ❌ | ❌ | ❌ |
| [**pnpm_run.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_run.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**pnpm_update.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_update.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**pnpm_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_pnpm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/provision_pnpm.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/podman`

_17 examples: 0 passed, 17 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**podman_build.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_build.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_compose.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_compose.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_container.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_container.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_container_exec.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_container_exec.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_image.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_image.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_network.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_network.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_podman_container_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_container_inspect.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_podman_image_inspect.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_image_inspect.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_podman_images.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_images.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_podman_networks.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_networks.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_podman_pods.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_pods.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_podman_ps.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_ps.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_podman_quadlets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_quadlets.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_podman_system_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_system_info.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_podman_volumes.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_volumes.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_prune.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_prune.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**podman_volume.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_volume.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/modules/postgresql`

_31 examples: 31 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_postgresql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/deprovision_postgresql.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**postgresql_database.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_database.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_dump.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_dump.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_extension.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_extension.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_index.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_index.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_load.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_load.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_membership.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_membership.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_connections.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_connections.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_databases.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_databases.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_default_privileges.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_default_privileges.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_extensions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_extensions.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_indexes.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_indexes.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_privileges.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_privileges.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_publications.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_publications.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_replication.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_replication.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_role_memberships.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_role_memberships.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_roles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_roles.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_schemas.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_schemas.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_settings.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_settings.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_subscriptions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_subscriptions.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_tables.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_tables.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_postgresql_tablespaces.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_postgresql_tablespaces.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_privilege.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_privilege.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_publication.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_publication.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_role.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_role.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_schema.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_schema.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_setting.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_setting.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_sql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_sql.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_subscription.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_subscription.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**postgresql_tablespace.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/postgresql_tablespace.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**provision_postgresql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/postgresql/provision_postgresql.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/quadlet`

_12 examples: 4 passed, 8 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_quadlet.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/deprovision_quadlet.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**provision_quadlet.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/provision_quadlet.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**quadlet_directory.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_directory.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**quadlet_prune.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_prune.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**quadlet_quadlet_generated_units.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_quadlet_generated_units.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**quadlet_quadlet_generator_path.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_quadlet_generator_path.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**quadlet_quadlet_lint.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_quadlet_lint.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**quadlet_quadlet_units.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_quadlet_units.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**quadlet_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_service.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**quadlet_unit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_unit.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**quadlet_user_linger_enabled.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_user_linger_enabled.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**quadlet_validate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_validate.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/modules/ruff`

_11 examples: 6 passed, 5 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_ruff.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/deprovision_ruff.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_ruff.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/provision_ruff.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ruff_check.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_check.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**ruff_check_issues.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_check_issues.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**ruff_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_config.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ruff_fix.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_fix.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**ruff_format.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_format.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**ruff_format_diff.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_format_diff.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**ruff_installed.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_installed.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ruff_path.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_path.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ruff_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/rustup`

_9 examples: 8 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_rustup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/deprovision_rustup.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**provision_rustup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/provision_rustup.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_components.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_components.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_rustup_components.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_rustup_components.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_rustup_default_toolchain.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_rustup_default_toolchain.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_rustup_targets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_rustup_targets.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_rustup_toolchains.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_rustup_toolchains.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_targets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_targets.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rustup_toolchains.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/rustup/rustup_toolchains.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/selinux`

_23 examples: 23 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**selinux_autorelabel.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_autorelabel.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_boolean.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_boolean.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_booleans.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_booleans.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_config.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_file_context.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_file_context.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_file_context_mapping.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_file_context_mapping.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_login.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_login.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_mode.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_mode.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_module.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_module.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_modules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_modules.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_op_file_context.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_op_file_context.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_op_file_context_mapping.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_op_file_context_mapping.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_op_kernel_enabled.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_op_kernel_enabled.py) |  |  |  |  |  |  |  |  |
| [**selinux_op_mode.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_op_mode.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_permissive_domain.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_permissive_domain.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_permissive_domains.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_permissive_domains.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_port.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_port.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_restorecon.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_restorecon.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_se_boolean.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_se_boolean.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_se_login.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_se_login.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_se_port.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_se_port.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_se_ports.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_se_ports.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**selinux_se_user.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/selinux/selinux_se_user.py) | ✅ | ✅ | ✅ |  |  |  |  |  |

### `examples/modules/server`

_50 examples: 50 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_server.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/deprovision_server.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/provision.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_server.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/provision_server.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_arch.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_arch.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_authorized_keys.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_authorized_keys.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_date.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_date.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_env.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_env.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_etc_hosts.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_etc_hosts.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_fips_enabled.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_fips_enabled.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_fstab.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_fstab.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_group.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_group.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_group_details.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_group_details.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_groups.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_groups.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_has_gui.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_has_gui.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_home.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_home.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_hostname.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_hostname.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_init_system.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_init_system.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_kernel.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_kernel.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_kernel_modules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_kernel_modules.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_kernel_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_kernel_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_kill.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_kill.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_last.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_last.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_linux_distribution.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_linux_distribution.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_linux_gui.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_linux_gui.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_linux_name.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_linux_name.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_locales.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_locales.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_lsb_release.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_lsb_release.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_modprobe.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_modprobe.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_mount.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_mount.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_mounts.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_mounts.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_op_hostname.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_op_hostname.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_op_locale.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_op_locale.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_op_sysctl.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_op_sysctl.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_op_timezone.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_op_timezone.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_op_user.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_op_user.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_op_wait.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_op_wait.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_port.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_port.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_processes.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_processes.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_python_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_python_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_security_limit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_security_limit.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_ssh_keypair.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_ssh_keypair.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_timezone.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_timezone.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_uptime.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_uptime.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_user.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_user.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_user_authorized_keys.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_user_authorized_keys.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_users.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_users.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_wait_host.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_wait_host.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_wait_url.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_wait_url.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**server_which.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/server_which.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**wait_for_httpd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/server/wait_for_httpd.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/snap`

_7 examples: 6 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_snap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/deprovision_snap.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_snap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/provision_snap.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**snap_options.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/snap_options.py) | ❌ | ❌ | ❌ |  |  | ❌ | ❌ | ❌ |
| [**snap_package.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/snap_package.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**snap_snap_options.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/snap_snap_options.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**snap_snap_package.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/snap_snap_package.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**snap_snap_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/snap_snap_packages.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/step_ca`

_11 examples: 7 passed, 4 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**step_ca_cert_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_cert_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_config.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_configure_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_configure_service.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**step_ca_ensure_directories.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_ensure_directories.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**step_ca_ensure_provisioner.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_ensure_provisioner.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**step_ca_ensure_user.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_ensure_user.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_initialize_ca.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_initialize_ca.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**step_ca_initialized.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_initialized.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_install_binaries.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_install_binaries.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_ca_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**step_cli_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_cli_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/sysctl`

_5 examples: 5 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**sysctl_conf.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl/sysctl_conf.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_setting.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl/sysctl_setting.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_sysctl.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl/sysctl_sysctl.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_sysctl_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl/sysctl_sysctl_file.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_sysctl_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl/sysctl_sysctl_files.py) | ✅ | ✅ | ✅ |  |  |  |  |  |

### `examples/modules/sysctl_d`

_7 examples: 7 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**sysctl_d_drop_in_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_drop_in_config.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_d_drop_in_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_drop_in_files.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_d_effective.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_effective.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_d_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_file.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_d_prune.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_prune.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_d_reload.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_reload.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**sysctl_d_setting.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/sysctl_d/sysctl_d_setting.py) | ✅ | ✅ | ✅ |  |  |  |  |  |

### `examples/modules/systemd`

_19 examples: 18 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_systemd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/deprovision_systemd.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_daemon_reload.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_daemon_reload.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_dropin.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_dropin.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_mask.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_mask.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_preset.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_preset.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_reset_failed.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_reset_failed.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_service.py) | ❌ | ❌ | ❌ |  |  | ❌ | ❌ | ❌ |
| [**systemd_systemd_dependencies.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_dependencies.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_systemd_enabled.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_enabled.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_systemd_failed_units.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_failed_units.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_systemd_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_status.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_systemd_system_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_system_state.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_systemd_timers.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_timers.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_systemd_unit_files.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_unit_files.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_systemd_unit_properties.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_unit_properties.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_systemd_unit_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_unit_status.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_systemd_version.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_systemd_version.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_sysusers.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_sysusers.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_tmpfiles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_tmpfiles.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/systemd_journald`

_6 examples: 6 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**systemd_journald_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_config.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_journald_facts.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_facts.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_journald_flush.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_flush.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_journald_persistent.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_persistent.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_journald_rotate.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_rotate.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_journald_vacuum.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_journald/systemd_journald_vacuum.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/systemd_networkd`

_10 examples: 6 passed, 4 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_systemd_networkd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/deprovision_systemd_networkd.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_systemd_networkd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/provision_systemd_networkd.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**systemd_networkd_link_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_link_state.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**systemd_networkd_network_unit.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_network_unit.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**systemd_networkd_networkd_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_networkd_config.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_networkd_networkd_links.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_networkd_links.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**systemd_networkd_networkd_unit_file.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_networkd_unit_file.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**systemd_networkd_networkd_units.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_networkd_units.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd_networkd_reconfigure_links.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_reconfigure_links.py) |  |  |  |  |  | ❌ | ❌ | ❌ |
| [**systemd_networkd_reload.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_reload.py) |  |  |  |  |  | ✅ | ✅ | ✅ |

### `examples/modules/tailscale`

_9 examples: 1 passed, 8 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**tailscale_configure_ip_forwarding.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_configure_ip_forwarding.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**tailscale_configure_node.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_configure_node.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**tailscale_ensure_authenticated.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_ensure_authenticated.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**tailscale_ensure_connection_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_ensure_connection_state.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**tailscale_example_common.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_example_common.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**tailscale_tailscale_ips.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_tailscale_ips.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**tailscale_tailscale_peer_count.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_tailscale_peer_count.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**tailscale_tailscale_prefs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_tailscale_prefs.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**tailscale_tailscale_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_tailscale_status.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/modules/ufw`

_9 examples: 8 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**ufw_default_policy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_default_policy.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**ufw_logging.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_logging.py) |  |  |  |  |  | ✅ | ✅ | ✅ |
| [**ufw_reset.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_reset.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**ufw_rule.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_rule.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**ufw_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_state.py) | ❌ | ❌ | ❌ |  |  |  |  |  |
| [**ufw_ufw_applications.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_ufw_applications.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**ufw_ufw_rules.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_ufw_rules.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**ufw_ufw_status.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_ufw_status.py) | ✅ | ✅ | ✅ |  |  |  |  |  |
| [**ufw_ufw_status_password_sudo.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_ufw_status_password_sudo.py) | ✅ | ✅ | ✅ |  |  |  |  |  |

### `examples/modules/uv`

_14 examples: 14 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_uv.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/deprovision_uv.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**provision_uv.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/provision_uv.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_available_pythons.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_available_pythons.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_info.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_info.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_packages.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_packages.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_packages_op.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_packages_op.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_packages_venv.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_packages_venv.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_pythons.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_pythons.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_pythons_op.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_pythons_op.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_tools.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_tools.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_tools_op.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_tools_op.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_tools_update_shell.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_tools_update_shell.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_tools_upgrade_all.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_tools_upgrade_all.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**uv_venv.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/uv/uv_venv.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

### `examples/modules/wireguard`

_10 examples: 9 passed, 1 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**wireguard_config.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_config.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_configure.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_configure.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_install.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_install.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_interfaces.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_interfaces.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_keypair.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_keypair.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_manage_service.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_manage_service.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_peers.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_peers.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_public_key.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_public_key.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_service_state.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_service_state.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |
| [**wireguard_sync_peers.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_sync_peers.py) | ❌ | ❌ | ❌ |  |  | ❌ | ❌ | ❌ |

### `examples/modules/zabbix`

_1 examples: 1 passed, 0 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**zabbix_api.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zabbix/zabbix_api.py) | ✅ | ✅ | ✅ |  |  | ✅ | ✅ | ✅ |

### `examples/modules/zfs`

_12 examples: 0 passed, 12 failed._

| Example | CentOS 9 (web1) | CentOS 9 (web2) | Alma 10.3 | Alpine 3.22 | Alpine 3.24 | Ubuntu 26.04 (ubuntu22) | Ubuntu 24.04 | Ubuntu 26.04 (ubuntu26) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [**deprovision_zfs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/deprovision_zfs.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**provision_zfs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/provision_zfs.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**zfs_clone.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_clone.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**zfs_dataset.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_dataset.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**zfs_filesystem.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_filesystem.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**zfs_snapshot.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_snapshot.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**zfs_volume.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_volume.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**zfs_zfs_datasets.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_zfs_datasets.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**zfs_zfs_filesystems.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_zfs_filesystems.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**zfs_zfs_pools.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_zfs_pools.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**zfs_zfs_snapshots.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_zfs_snapshots.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**zfs_zfs_volumes.py**](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_zfs_volumes.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

### `examples/roles`

_Re-swept 7 December 2026: 72 examples, 44 passed, 27 failed, one guarded
(`gitlab.py`, the parked row below), none timed out._

This is the one section that reflects a newer capture than the heading above. It
ran against the current `inventory.json`, which holds seven hosts rather than
eight: `web1`, `web2` and `alpine324` are gone, `centos9` (CentOS Stream 9) and
`alpine25` (Alpine 3.25) are new, and `ubuntu22` genuinely runs Ubuntu 22.04,
where the 6 December capture had it on Ubuntu 26.04. The page-wide legend, host
table, column totals and OS-attribution list below therefore do not describe
this table; the cell rules and the row semantics do.

Verdicts come from `.cache/roles-sweep-1207/results.txt`, with
`rerun_results.txt` and `cascade_results.txt` taking precedence for the scripts
they re-ran, and per-script stdout under `logs/`, `rerun_logs/` and
`cascade_logs/` in the same tree.

Nine scripts hit the sweep's 60-second budget and were re-run solo at 300
seconds; four of them passed (`kubernetes.py` 206.8s, `security.py` 68.8s,
`munin_node.py` 16.7s, `java.py` 11.8s) and five failed for the causes listed
below (`daemonize.py`, `php_xdebug.py`, `rabbitmq.py`, `ruby.py`, `solr.py`).
No row is left as a timeout.

Six other crosses in the first pass were runner artifacts and are shown as the
ticks they earned on re-run: `daemonize.py` and `java.py` were killed mid
`apt-get install`, which left the remote `apt-get` running and holding the dpkg
frontend lock (PID 27270, later 34192) against every later install on
`ubuntu26`, so `datadog.py`, `docker.py`, `elasticsearch.py`,
`elasticsearch_curator.py`, `git.py` and `kibana.py` each died on
`E: Could not get lock /var/lib/dpkg/lock-frontend`. Run solo after the orphaned
install had finished, all six passed (`elasticsearch.py` 153.4s,
`kibana.py` 120.8s, `docker.py` 84.2s, `datadog.py` 52.1s,
`elasticsearch_curator.py` 36.4s, `git.py` 17.4s).

One row was never a verification, and now says so: `gitlab.py`'s `__main__`
entrypoint is parked — the `asyncio.run(main())` call is commented out — so
the swept run exited 0 in 0.6s with an empty log, seven ticks that never
connected anywhere (issue #120). The parked entrypoint now prints its own
eligibility line (`== Skipped (parked entrypoint): no host contacted ==`), so
the row counts as guarded and sits blank like the other guards; the tallies
below are adjusted to match.

Because one script answers for the whole roster, the per-column split is nearly
flat: 43 passed / 26 failed / 3 guarded on the two RedHat hosts, 43 / 25 / 4 on
the two Alpinas and 44 / 27 / 1 on each Ubuntu.

| Example | CentOS 9 (centos9) | Alma 10.3 | Alpine 3.22 | Alpine 3.25 | Ubuntu 22.04 | Ubuntu 24.04 | Ubuntu 26.04 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [**apache.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/apache.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**apache_php_fpm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/apache_php_fpm.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**aws_inspector.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/aws_inspector.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**backup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/backup.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**certbot.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/certbot.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**clamav.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/clamav.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**composer.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/composer.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**composing_roles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/composing_roles.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**containerd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/containerd.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**daemonize.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/daemonize.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**datadog.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/datadog.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**docker.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/docker.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**dotfiles.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/dotfiles.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**drush.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/drush.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**elasticsearch.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/elasticsearch.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**elasticsearch_curator.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/elasticsearch_curator.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**exim.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/exim.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**firewall.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/firewall.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**fluentd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/fluentd.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**git.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/git.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**github_users.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/github_users.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**gitlab.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/gitlab.py) |  |  |  |  |  |  |  |
| [**glusterfs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/glusterfs.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**go.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/go.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**haproxy.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/haproxy.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**helm.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/helm.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**hosts.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/hosts.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**htpasswd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/htpasswd.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**java.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/java.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**kibana.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/kibana.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**kubectl.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/kubectl.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**kubernetes.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/kubernetes.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**logstash.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/logstash.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**mailhog.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/mailhog.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**memcached.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/memcached.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**minio.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/minio.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**munin_node.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/munin_node.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**nfs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/nfs.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**nginx.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/nginx.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**node_exporter.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/node_exporter.py) |  |  |  |  | ✅ | ✅ | ✅ |
| [**nodejs.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/nodejs.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**ntp.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/ntp.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**nut_client.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/nut_client.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**packer.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/packer.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**passenger.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/passenger.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**php.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**php_memcached.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_memcached.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**php_mysql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_mysql.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**php_pecl.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_pecl.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**php_pgsql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_pgsql.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**php_redis.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_redis.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**php_versions.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_versions.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**php_xdebug.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_xdebug.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**pip.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/pip.py) |  |  |  |  | ❌ | ❌ | ❌ |
| [**postfix.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/postfix.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**postgresql.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/postgresql.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**rabbitmq.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/rabbitmq.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**redis.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/redis.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**repo_epel.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/repo_epel.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**repo_remi.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/repo_remi.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**ruby.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/ruby.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**rustup.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/rustup.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**samba.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/samba.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**security.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/security.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**solr.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/solr.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**ssh_chroot_jail.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/ssh_chroot_jail.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**supervisor.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/supervisor.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**swap.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/swap.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**systemd.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/systemd.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**users.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/users.py) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| [**varnish.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/varnish.py) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| [**zabbix_agent.py**](https://github.com/kimjarvis/reemote/blob/main/examples/roles/zabbix_agent.py) | ❌ | ❌ |  |  | ❌ | ❌ | ❌ |

Where the 27 failures point, read as the first host each run reached with a
fault and not as an exoneration of its siblings:

| Cause | Examples | Hosts |
| --- | --- | --- |
| Pinned version has no package for the release | `php.py`, `composing_roles.py`, `php_mysql.py`, `php_pgsql.py`, `rabbitmq.py` | Ubuntu 26.04 |
| Vendor repository publishes no suite for the codename | `glusterfs.py` (Launchpad PPA), `varnish.py` (packagecloud) | Ubuntu 26.04 |
| Host baseline lacks the package or the tool | `certbot.py`, `exim.py` (no EPEL), `dotfiles.py` (no `git`), `supervisor.py` (no `pip3`), `solr.py` (no `semanage`), `rustup.py`, `zabbix_agent.py` | Alma 10.3, Ubuntu 22.04 |
| Read of a tool the same run has not installed | `nodejs.py` (`npm`), `pip.py` (`python`), `composer.py` (`php`) | Ubuntu 26.04 |
| Service start fails after install | `haproxy.py`, `nut_client.py` | Alma 10.3, Ubuntu 26.04 |
| Account the package no longer ships | `redis.py` (`chown redis:redis` → `invalid user`) | Ubuntu 26.04 |
| Build from source fails on the release's toolchain | `daemonize.py` (`initgroups` implicit declaration), `php_xdebug.py` (`phpize`/`configure`/`make`) | Ubuntu 26.04 |
| Undo pass aborts | `logstash.py` (missing `content` argument), `php_versions.py` (`SSH connection closed`), `ruby.py` (`Gem::InstallError`), `ssh_chroot_jail.py` (`src /etc/nsswitch.conf does not exist`) | Ubuntu 26.04, Alma 10.3 |
| Host state left by an earlier example | `clamav.py` (`freshclam` logger initialisation) | Ubuntu 26.04 |

`roles.php`'s Debian branch is the root of the Ubuntu 26.04 cluster: it installs
version-specific names (`php8.2-*`, and `php8.3-pgsql` in `php_pgsql.py`) behind
`apt.update(cache_valid_time=86400)`, while the resolute archive ships PHP 8.5.
Neither the role nor these examples add a repository that carries the pin, so the
outcome depends on whether some earlier run left a refreshed Sury index behind.
It demonstrably does: `php.py` died on `E: Unable to locate package php8.2-cli`
at 20:02, and once `php_versions.py` had written
`/etc/apt/sources.list.d/ondrej-php-resolute.sources` with its own `apt update`
three minutes later, `ubuntu26`'s apt history records the identical thirteen-name
install succeeding at 20:05:59. `composer.py` is the same carrier gap one step
earlier — it runs `php` before any example has installed a PHP. The matrix row is
uniform either way, and the run aborts at the first failing host, so `noble` and
`jammy` never got to report against the same pin.

`ssh_chroot_jail.py`'s message is misleading rather than wrong: AlmaLinux 10
ships `/etc/nsswitch.conf` as an authselect symlink, and `files.copy` reads a
symlink through the `File` fact as `False`, which its plan-time branch reports
as a missing source.

The directory has no `deprovision_*.py`; each example undoes itself, and the
port-80 invariant held. After the sweep, ports 80/443/8080 were free on all seven
hosts, `apache2` and `nginx` were inactive everywhere, no demo accounts remained,
and egress re-probed from all seven right after `firewall.py`, which ran last
(HTTP 200 from the five systemd hosts, `wget` success from the two Alpinas). The
aborted undo passes are what the residue consists of: `logstash.py` died before
undoing anything, so Logstash `1:7.17.29-1` is still installed, active and enabled
on `ubuntu24` with its `/etc/systemd/system/logstash.service.d` drop-in, and its
`logstash-7.x.repo` was rewritten on `alma10` at 19:54 (the `centos9` copy is
older than this sweep). PHP survives on all three Ubuntus — 27 php packages on
`ubuntu26`, 20 on `ubuntu24`, 15 on `ubuntu22`, `/etc/php` present, and
`ondrej-php-<codename>.sources` still in `/etc/apt/sources.list.d` — because the
runs that wrote it either failed or lost their undo pass. Four apt files remain as
0-byte stubs (`ansible_datadog_7.list`, `kibana-7.x.list`, the Phusion Passenger
list, `repo_zabbix_com_zabbix_7_0_ubuntu.list`): `apt.repo(present=False)` removes
the line it manages and leaves the file, so an emptied managed file is documented
end state rather than a bug, but a later sweep still sees it. `almalinux-crb.repo`
on `alma10` (19:43) is the RedHat analogue.

## Where the failures point at an OS

Of the 194 failing examples, 150 name an OS in the log,
either as `ERROR: command failed on <host> (exit N)` or as an unsupported-
distribution message. The remainder end in a driver traceback or a local
assertion, so their rows keep a cross in every unguarded column with no host
implicated.

Read a named host as the first one the run reached with a failure, not as an
exoneration of its siblings: an aborted deploy stops reporting, so a CentOS
fault logged against `web1` very likely applies to `web2` as well. The
distribution column of the host table is what generalises these.

| OS implicated | examples |
| --- | --- |
| CentOS 9 (web1) | 57 |
| Ubuntu 26.04 (ubuntu22) | 34 |
| Alpine 3.22 | 31 |
| Alma 10.3 | 19 |
| Ubuntu 24.04 | 6 |
| Alpine 3.22+Alpine 3.24 | 1 |
| CentOS 9 (web1)+CentOS 9 (web2) | 1 |
| CentOS 9 (web1)+Ubuntu 26.04 (ubuntu22) | 1 |

Per example:

The `examples/roles` rows that stood here described the 6 December
capture on the eight-host roster and were dropped when that directory was
re-swept on 7 December against seven hosts; its per-example attribution now
lives in the roles section above. The counts in the summary table still include
the 6 December roles results.

| Example | OS implicated in its log |
| --- | --- |
| [`examples/articles/caddy/inspect_caddy.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/caddy/inspect_caddy.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/articles/rust/extend_rustup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/rust/extend_rustup.py) | Ubuntu 24.04 |
| [`examples/modules/buildx/deprovision_podman.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/buildx/deprovision_podman.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/caddy/caddy_config.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_config.py) | CentOS 9 (web1) |
| [`examples/modules/caddy/caddy_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_packages.py) | Alpine 3.22, Alpine 3.24 |
| [`examples/modules/caddy/caddy_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_service.py) | Alpine 3.22 |
| [`examples/modules/caddy/caddy_service_enabled.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_service_enabled.py) | Alpine 3.22 |
| [`examples/modules/caddy/caddy_service_state.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_service_state.py) | Alpine 3.22 |
| [`examples/modules/caddy/caddy_validate.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_validate.py) | Alpine 3.22 |
| [`examples/modules/crowdsec/crowdsec_acquis_config.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_acquis_config.py) | Ubuntu 24.04 |
| [`examples/modules/crowdsec/crowdsec_inventory.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_inventory.py) | Ubuntu 24.04 |
| [`examples/modules/crowdsec/provision_crowdsec.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/provision_crowdsec.py) | Ubuntu 24.04 |
| [`examples/modules/dnf/dnf_update.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/dnf/dnf_update.py) | CentOS 9 (web1) |
| [`examples/modules/docker_compose_v2/docker_compose_v2_compose.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_compose.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/docker_compose_v2/docker_compose_v2_project_services.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_project_services.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/docker_compose_v2/docker_compose_v2_projects.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_projects.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/docker_compose_v2/docker_compose_v2_pull_or_build.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_pull_or_build.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/docker_compose_v2/docker_compose_v2_rendered_config.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_rendered_config.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/docker_compose_v2/docker_compose_v2_service_exec.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_service_exec.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/docker_compose_v2/docker_compose_v2_up_check.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_up_check.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/docker_compose_v2/docker_compose_v2_version.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/docker_compose_v2/docker_compose_v2_version.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/flatpak/flatpak_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/flatpak/flatpak_packages.py) | Alma 10.3 |
| [`examples/modules/fluent_bit/fluent_bit_configure.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_configure.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/fluent_bit/fluent_bit_install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_install.py) | Alpine 3.22 |
| [`examples/modules/fluent_bit/fluent_bit_pipeline_include.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_pipeline_include.py) | Alpine 3.22 |
| [`examples/modules/fluent_bit/fluent_bit_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/fluent_bit_service.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/fluent_bit/provision_fluent_bit.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/fluent_bit/provision_fluent_bit.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/incus/deprovision_incus.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/deprovision_incus.py) | Ubuntu 24.04 |
| [`examples/modules/incus/incus_ensure_network.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_ensure_network.py) | CentOS 9 (web1) |
| [`examples/modules/incus/incus_ensure_profile.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_ensure_profile.py) | CentOS 9 (web1) |
| [`examples/modules/incus/incus_ensure_storage_pool.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_ensure_storage_pool.py) | CentOS 9 (web1) |
| [`examples/modules/incus/incus_incus_instances.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_incus_instances.py) | CentOS 9 (web1) |
| [`examples/modules/incus/incus_incus_networks.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_incus_networks.py) | CentOS 9 (web1) |
| [`examples/modules/incus/incus_incus_profiles.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_incus_profiles.py) | CentOS 9 (web1) |
| [`examples/modules/incus/incus_incus_storage_pools.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/incus_incus_storage_pools.py) | CentOS 9 (web1) |
| [`examples/modules/incus/provision_incus.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/provision_incus.py) | CentOS 9 (web1) |
| [`examples/modules/iptables/deprovision_iptables.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/iptables/deprovision_iptables.py) | CentOS 9 (web1) |
| [`examples/modules/logrotate/logrotate_rotate.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_rotate.py) | CentOS 9 (web1) |
| [`examples/modules/logrotate/logrotate_rule.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_rule.py) | Alpine 3.22 |
| [`examples/modules/logrotate/logrotate_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_service.py) | Alpine 3.22 |
| [`examples/modules/logrotate/logrotate_validate.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/logrotate/logrotate_validate.py) | CentOS 9 (web1) |
| [`examples/modules/lxc/lxc_attach.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_attach.py) | Alma 10.3 |
| [`examples/modules/lxc/lxc_config.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_config.py) | Alma 10.3 |
| [`examples/modules/lxc/lxc_container.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_container.py) | Alma 10.3 |
| [`examples/modules/lxc/lxc_lxc_config.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_config.py) | Alma 10.3 |
| [`examples/modules/lxc/lxc_lxc_config_file.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_config_file.py) | Alma 10.3 |
| [`examples/modules/lxc/lxc_lxc_config_path.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_config_path.py) | Alma 10.3 |
| [`examples/modules/lxc/lxc_lxc_container_info.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_container_info.py) | Alma 10.3 |
| [`examples/modules/lxc/lxc_lxc_containers.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_containers.py) | Alma 10.3 |
| [`examples/modules/lxc/lxc_lxc_snapshots.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_snapshots.py) | Alma 10.3 |
| [`examples/modules/lxc/lxc_lxc_templates.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_lxc_templates.py) | Alma 10.3 |
| [`examples/modules/lxc/lxc_snapshot.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_snapshot.py) | Alma 10.3 |
| [`examples/modules/lxc/lxc_state.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_state.py) | Alma 10.3 |
| [`examples/modules/lxc/provision_lxc.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/provision_lxc.py) | Alma 10.3 |
| [`examples/modules/lxd/deprovision_lxd.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/deprovision_lxd.py) | CentOS 9 (web1) |
| [`examples/modules/lxd/lxd_instance_state.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxd/lxd_instance_state.py) | CentOS 9 (web1) |
| [`examples/modules/mysql/mysql_dump.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_dump.py) | Alma 10.3 |
| [`examples/modules/npm/deprovision_npm.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/deprovision_npm.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/npm/npm_outdated.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/npm_outdated.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/npm/npm_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/npm_packages.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/npm/provision_npm.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/provision_npm.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/openrc/openrc_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/openrc/openrc_service.py) | Alpine 3.22 |
| [`examples/modules/pam_u2f/pam_u2f_config.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_config.py) | Alpine 3.22 |
| [`examples/modules/pam_u2f/pam_u2f_configure.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_configure.py) | Alpine 3.22 |
| [`examples/modules/pam_u2f/pam_u2f_enable_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_enable_service.py) | Alpine 3.22 |
| [`examples/modules/pam_u2f/pam_u2f_install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_install.py) | Alpine 3.22 |
| [`examples/modules/pam_u2f/pam_u2f_mappings.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_mappings.py) | Alpine 3.22 |
| [`examples/modules/pam_u2f/pam_u2f_service_rule.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_service_rule.py) | Alpine 3.22 |
| [`examples/modules/pam_u2f/pam_u2f_sync_mappings.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pam_u2f/pam_u2f_sync_mappings.py) | Alpine 3.22 |
| [`examples/modules/pip/pip_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pip/pip_packages.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/pip/pip_venv.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pip/pip_venv.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/pnpm/pnpm_packages_op.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/pnpm/pnpm_packages_op.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/podman/podman_build.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_build.py) | CentOS 9 (web1) |
| [`examples/modules/podman/podman_compose.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_compose.py) | CentOS 9 (web1) |
| [`examples/modules/podman/podman_container.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_container.py) | CentOS 9 (web1) |
| [`examples/modules/podman/podman_container_exec.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_container_exec.py) | CentOS 9 (web1) |
| [`examples/modules/podman/podman_image.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_image.py) | CentOS 9 (web1) |
| [`examples/modules/podman/podman_network.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_network.py) | CentOS 9 (web1) |
| [`examples/modules/podman/podman_podman_container_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_container_inspect.py) | CentOS 9 (web1) |
| [`examples/modules/podman/podman_podman_image_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_image_inspect.py) | CentOS 9 (web1) |
| [`examples/modules/podman/podman_podman_images.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_images.py) | CentOS 9 (web1) |
| [`examples/modules/podman/podman_podman_networks.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_networks.py) | CentOS 9 (web1) |
| [`examples/modules/podman/podman_podman_pods.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_pods.py) | CentOS 9 (web1) |
| [`examples/modules/podman/podman_podman_ps.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_ps.py) | CentOS 9 (web1) |
| [`examples/modules/podman/podman_podman_quadlets.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_quadlets.py) | CentOS 9 (web1) |
| [`examples/modules/podman/podman_podman_system_info.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_system_info.py) | CentOS 9 (web1) |
| [`examples/modules/podman/podman_podman_volumes.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_podman_volumes.py) | CentOS 9 (web1) |
| [`examples/modules/podman/podman_prune.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_prune.py) | CentOS 9 (web1) |
| [`examples/modules/podman/podman_volume.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/podman/podman_volume.py) | CentOS 9 (web1) |
| [`examples/modules/quadlet/deprovision_quadlet.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/deprovision_quadlet.py) | Alpine 3.22 |
| [`examples/modules/quadlet/provision_quadlet.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/provision_quadlet.py) | Alpine 3.22 |
| [`examples/modules/quadlet/quadlet_directory.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_directory.py) | Alpine 3.22 |
| [`examples/modules/quadlet/quadlet_quadlet_generated_units.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_quadlet_generated_units.py) | Alpine 3.22 |
| [`examples/modules/quadlet/quadlet_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_service.py) | Alpine 3.22 |
| [`examples/modules/quadlet/quadlet_unit.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_unit.py) | Alpine 3.22 |
| [`examples/modules/quadlet/quadlet_user_linger_enabled.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_user_linger_enabled.py) | Alpine 3.22 |
| [`examples/modules/ruff/ruff_check.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_check.py) | Alpine 3.22 |
| [`examples/modules/ruff/ruff_check_issues.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_check_issues.py) | Alpine 3.22 |
| [`examples/modules/ruff/ruff_fix.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_fix.py) | Alpine 3.22 |
| [`examples/modules/ruff/ruff_format.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_format.py) | Alpine 3.22 |
| [`examples/modules/ruff/ruff_format_diff.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ruff/ruff_format_diff.py) | Alpine 3.22 |
| [`examples/modules/snap/snap_options.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/snap/snap_options.py) | CentOS 9 (web1) |
| [`examples/modules/step_ca/step_ca_configure_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_configure_service.py) | Alpine 3.22 |
| [`examples/modules/step_ca/step_ca_ensure_directories.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_ensure_directories.py) | CentOS 9 (web1) |
| [`examples/modules/step_ca/step_ca_initialize_ca.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_initialize_ca.py) | CentOS 9 (web1) |
| [`examples/modules/systemd/systemd_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd/systemd_service.py) | CentOS 9 (web1) |
| [`examples/modules/systemd_networkd/provision_systemd_networkd.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/provision_systemd_networkd.py) | CentOS 9 (web1) |
| [`examples/modules/systemd_networkd/systemd_networkd_networkd_links.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_networkd_links.py) | CentOS 9 (web1) |
| [`examples/modules/systemd_networkd/systemd_networkd_reconfigure_links.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/systemd_networkd/systemd_networkd_reconfigure_links.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/tailscale/tailscale_configure_ip_forwarding.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_configure_ip_forwarding.py) | Alpine 3.22 |
| [`examples/modules/tailscale/tailscale_ensure_connection_state.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_ensure_connection_state.py) | Alpine 3.22 |
| [`examples/modules/tailscale/tailscale_tailscale_ips.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_tailscale_ips.py) | CentOS 9 (web1) |
| [`examples/modules/tailscale/tailscale_tailscale_peer_count.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_tailscale_peer_count.py) | CentOS 9 (web1) |
| [`examples/modules/tailscale/tailscale_tailscale_prefs.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_tailscale_prefs.py) | CentOS 9 (web1) |
| [`examples/modules/tailscale/tailscale_tailscale_status.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/tailscale/tailscale_tailscale_status.py) | CentOS 9 (web1) |
| [`examples/modules/ufw/ufw_state.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/ufw/ufw_state.py) | Alma 10.3 |
| [`examples/modules/wireguard/wireguard_sync_peers.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/wireguard/wireguard_sync_peers.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/zfs/deprovision_zfs.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/deprovision_zfs.py) | Ubuntu 26.04 (ubuntu22) |
| [`examples/modules/zfs/provision_zfs.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/provision_zfs.py) | CentOS 9 (web1) |
| [`examples/modules/zfs/zfs_clone.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_clone.py) | CentOS 9 (web1) |
| [`examples/modules/zfs/zfs_dataset.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_dataset.py) | CentOS 9 (web1) |
| [`examples/modules/zfs/zfs_filesystem.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_filesystem.py) | CentOS 9 (web1) |
| [`examples/modules/zfs/zfs_snapshot.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_snapshot.py) | CentOS 9 (web1) |
| [`examples/modules/zfs/zfs_volume.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_volume.py) | CentOS 9 (web1) |
| [`examples/modules/zfs/zfs_zfs_datasets.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_zfs_datasets.py) | CentOS 9 (web1) |
| [`examples/modules/zfs/zfs_zfs_filesystems.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_zfs_filesystems.py) | CentOS 9 (web1) |
| [`examples/modules/zfs/zfs_zfs_pools.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_zfs_pools.py) | CentOS 9 (web1) |
| [`examples/modules/zfs/zfs_zfs_snapshots.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_zfs_snapshots.py) | CentOS 9 (web1) |
| [`examples/modules/zfs/zfs_zfs_volumes.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_zfs_volumes.py) | CentOS 9 (web1) |

## Limits of this capture

The numbers below are the 6 December capture's; the 7 December
`examples/roles` re-sweep's own limits are noted in that section.

238 of the 990 logs print no per-host line at all -- no
`<host>: <request>` plan line, no `== <host>: … ==` driver header and no
`== Skipped … ==` summary. Their rows are necessarily uniform: a run that never
reached the plan cannot report a guard, so nothing blanks those columns.
143 of the quiet rows failed, and 35 of those carry a
`when=` guard in their source, which means the honest row would have had blanks
the capture cannot show:

| Example | Outcome | `when` guards in its source |
| --- | --- | --- |
| [`examples/articles/crowdsec/fail2ban_bans.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/crowdsec/fail2ban_bans.py) | ❌ | `is_ubuntu` |
| [`examples/articles/step_ca/step_ca_provisioners.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/step_ca/step_ca_provisioners.py) | ❌ | `is_ubuntu` |
| [`examples/articles/tailscale/tailscale_connect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_connect.py) | ❌ | `is_ubuntu` |
| [`examples/articles/tailscale/tailscale_subnet_router.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/tailscale/tailscale_subnet_router.py) | ❌ | `is_ubuntu` |
| [`examples/modules/apt/apt_key.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/apt/apt_key.py) | ❌ | `is_ubuntu` |
| [`examples/modules/caddy/caddy_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/caddy_service.py) | ❌ | `is_systemd_host` |
| [`examples/modules/caddy/deploy_caddy.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/caddy/deploy_caddy.py) | ❌ | `is_debian` |
| [`examples/modules/crowdsec/crowdsec_acquis_config.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_acquis_config.py) | ❌ | `is_ubuntu_or_redhat` |
| [`examples/modules/crowdsec/crowdsec_collections.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_collections.py) | ❌ | `is_ubuntu_or_redhat` |
| [`examples/modules/crowdsec/crowdsec_decisions.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_decisions.py) | ❌ | `is_ubuntu_or_redhat` |
| [`examples/modules/crowdsec/crowdsec_hub_upgrade.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_hub_upgrade.py) | ❌ | `is_ubuntu_or_redhat` |
| [`examples/modules/crowdsec/crowdsec_machine.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/crowdsec/crowdsec_machine.py) | ❌ | `is_ubuntu_or_redhat` |
| [`examples/modules/flatpak/flatpak_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/flatpak/flatpak_packages.py) | ❌ | `is_ubuntu_or_redhat` |
| [`examples/modules/incus/provision_incus.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/incus/provision_incus.py) | ❌ | `is_alpine`, `is_redhat`, `is_systemd_host`, `is_ubuntu` |
| [`examples/modules/lxc/lxc_attach.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_attach.py) | ❌ | `is_lxc_host` |
| [`examples/modules/lxc/lxc_config.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_config.py) | ❌ | `is_lxc_host` |
| [`examples/modules/lxc/lxc_container.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_container.py) | ❌ | `is_lxc_host` |
| [`examples/modules/lxc/lxc_snapshot.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_snapshot.py) | ❌ | `is_lxc_host` |
| [`examples/modules/lxc/lxc_state.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/lxc_state.py) | ❌ | `is_lxc_host` |
| [`examples/modules/lxc/provision_lxc.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/lxc/provision_lxc.py) | ❌ | `is_lxc_host`, `is_redhat`, `is_ubuntu` |
| [`examples/modules/mysql/mysql_database.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_database.py) | ❌ | `is_mysql_host` |
| [`examples/modules/mysql/mysql_dump.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/mysql/mysql_dump.py) | ❌ | `is_mysql_host` |
| [`examples/modules/npm/npm_packages.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/npm/npm_packages.py) | ❌ | `is_ubuntu_or_redhat` |
| [`examples/modules/quadlet/provision_quadlet.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/provision_quadlet.py) | ❌ | `is_systemd_host` |
| [`examples/modules/quadlet/quadlet_directory.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_directory.py) | ❌ | `is_systemd_host` |
| [`examples/modules/quadlet/quadlet_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_service.py) | ❌ | `is_systemd_host` |
| [`examples/modules/quadlet/quadlet_validate.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/quadlet/quadlet_validate.py) | ❌ | `is_systemd_host` |
| [`examples/modules/step_ca/step_ca_configure_service.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/step_ca/step_ca_configure_service.py) | ❌ | `is_systemd_host` |
| [`examples/modules/zfs/provision_zfs.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/provision_zfs.py) | ❌ | `is_redhat`, `is_ubuntu` |
| [`examples/modules/zfs/zfs_clone.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_clone.py) | ❌ | `is_supported` |
| [`examples/modules/zfs/zfs_dataset.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_dataset.py) | ❌ | `is_supported` |
| [`examples/modules/zfs/zfs_filesystem.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_filesystem.py) | ❌ | `is_supported` |
| [`examples/modules/zfs/zfs_snapshot.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_snapshot.py) | ❌ | `is_supported` |
| [`examples/modules/zfs/zfs_volume.py`](https://github.com/kimjarvis/reemote/blob/main/examples/modules/zfs/zfs_volume.py) | ❌ | `is_supported` |
| [`examples/roles/supervisor.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/supervisor.py) | ❌ | `is_redhat` |

`apt_key.py` is the clearest case: it carries `when=is_ubuntu`, but the
`IndexError` fixed in #114 was raised while reading the keyring fact, before
any request line printed, so its log is the inventory line and a traceback
only. Its row is crossed on all eight columns, although the guard means only
the three Ubuntu hosts could have run it at all. Guard names above are read
from the example sources as the working tree holds them now, which has moved
since the sweep ran.

Two further limits belong to the sweep design rather than to the parsing:

- One script drives the whole roster and reports one exit status, so the outcome
  symbols are per example, not per example-on-an-OS. A tick in two Ubuntu 26.04
  columns means the example succeeded in one run that covered both hosts.
- `web1` and `web2` are the same release, as are `ubuntu22` and `ubuntu26`, so
  eight columns report six OS releases; and 85 of the rows are the sweep's
  own provisioners, deprovisioners, shared helpers and package markers rather
  than documented examples, kept because the sweep ran them and they can fail.

A true per-OS matrix needs one run per OS, which is a single-host inventory per
pass of the sweep rather than a re-read of this capture.
