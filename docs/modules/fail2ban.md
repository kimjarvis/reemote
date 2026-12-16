# Fail2ban module

The `fail2ban` module inspects active jails, banned IP addresses and jail status,
and applies targeted runtime ban/unban or reload commands through
`fail2ban-client`. It does not install fail2ban, manage its service, or edit its
configuration files; compose package-manager, `files`, `systemd.service` and
`openrc.service` operations for those tasks first.

## Facts

::: reemote.modules.fail2ban.fail2ban
    options:
      show_root_heading: false
      members:
        - Fail2banJails
        - Fail2banBannedIps
        - Fail2banJailStatus
        - Fail2banJailStatusInfo

## Operations

::: reemote.modules.fail2ban.fail2ban
    options:
      show_root_heading: false
      members:
        - ensure_ip_banned
        - ensure_ip_unbanned
        - reload_config

<!---

`Fail2banJails` parses the comma-separated `Jail list:` row from
`fail2ban-client status`. `Fail2banBannedIps(jail=...)` reads
`fail2ban-client get <jail> banip`. `Fail2banJailStatus(jail=...)` reads
`fail2ban-client status <jail>` and returns the four failure/ban counters plus
the banned IP list. Missing output fields read as zero or an empty list. A
missing `fail2ban-client` raises `CommandNotFoundError`; pyinfra's
`requires_command` empty-default behavior is deliberately not copied.

`ensure_ip_banned` and `ensure_ip_unbanned` compare the requested address with
`Fail2banBannedIps` and yield `fail2ban-client set <jail> banip|unbanip <ip>` only
when the state differs. `reload_config` is deliberately stateless and always
yields `fail2ban-client reload`, optionally scoped to one jail. Compose it after
a `files` operation changes `/etc/fail2ban/jail.local`, a file under
`/etc/fail2ban/jail.d/`, or a filter under `/etc/fail2ban/filter.d/`.

The commands normally require root. Pass `sudo=True` (or `su=True`/`doas=True`)
on the operation request; the same elevation is forwarded to its fact read.
Jail names and addresses are shell-quoted as single arguments. Bans are runtime
state and can expire or be lost on service restart; persistent firewall policy
belongs in configuration managed by `files`.

## Examples

The scripts under [`examples/modules/fail2ban/`](../examples/modules/fail2ban.md)
cover all three facts and three operations. They parse and validate the
inventory file named by `--inventory` (e.g. `inventory.json`), connect for real,
and assume fail2ban is already provisioned: run the standalone
`provision_fail2ban.py --inventory inventory.json --present True` first. That
helper installs fail2ban with the family's package manager (the `fail2ban` deb
through `apt.packages` on Ubuntu, the `fail2ban` and `fail2ban-firewalld` RPMs
through `dnf.packages` after enabling `epel-release` on RedHat, and the
`fail2ban` apk through `apk.packages` on Alpine), writes a `jail.d` fragment
enabling the `sshd` jail with `files.install`, and starts and enables the
service through `systemd.service` on Ubuntu and RedHat or `openrc.service` on
Alpine -- exactly the package, `files` and service operations this module leaves
to the user. Every request elevates with the family's own tool (`sudo` on
Ubuntu and RedHat, passwordless `doas` on Alpine). `--present False` removes
the service state, the jail fragment and the fail2ban packages (including the
Enterprise Linux subpackages; the shared `epel-release` repository package
stays). The examples only import utility functions (`inventory_parser`,
`privilege_kwargs`) from the helper; they never call its provisioning action,
and each operation example undoes its own runtime changes (the reload example
is stateless and needs no undo). All three families (`Ubuntu`, `RedHat` and
`Alpine`) are driven; `--check` stops after the dry plan. The offline pytest
suite never connects to those hosts.

-->
