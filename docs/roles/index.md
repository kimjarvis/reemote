<!---

# Roles

reemote ships configuration roles as **library code**. Each one is the
migration of a published Ansible role — the same tasks, the same variables, the
same handlers — expressed in the library's own wave/barrier model instead of a
YAML play. A role is a factory under `reemote.roles` that takes a typed variables
model and returns a resumable per-host deploy, so it is imported, called,
composed and tested like any other part of the library:

```python
from reemote import resolve_vars, run_waves
from reemote.roles import NfsVars, nfs


async def main(inventory):
    vars_set = resolve_vars(NfsVars, "nfs", inventory)  # the entry's nfs role mapping
    report, hosts = await run_waves(inventory, nfs(vars_set))
    print(report.tree())
```

The factory is an ordinary function, so `nfs(vars_set)` is *called*, not awaited —
[`datadog`](datadog.md) and [`zabbix_agent`](zabbix_agent.md) are the corpus's two
`async def` factories, and their call-sites are `await datadog(v)` and
`await zabbix_agent(v)`. What a factory returns is one generator per host that
yields operation requests **and** barriers: a `fact` read, an `act` command, a
`checkpoint` that closes the current wave and reads its report, a `control` fetch.
That is what lets the reads an Ansible play took *between* its steps — a version
probe, a `stat` loop, a notification check — live inside the deploy instead of
forcing a plan-then-apply split. [`run_waves`](../drivers.md#wave-loop) is the
driver that understands barriers; `run()` is not.

## Roles by type

The eighty-one roles group by what they configure. The [catalogue](#the-catalogue)
below is the full reference, with each role's source, target family, wave count
and outputs.

### Web servers

| Role | Purpose |
| --- | --- |
| [apache](apache.md) | Apache httpd — apt or dnf install, ports, mods (Debian symlinks, RedHat `LoadModule` stubs), rendered vhosts, service state, one restart handler |
| [apache_php_fpm](apache_php_fpm.md) | Apache PHP-FPM — the `proxy.load`/`proxy_fcgi.load` enable symlinks and the gated `restart apache` handler |
| [caddy](caddy.md) | Caddy — the `sha512`-pinned GitHub release tarball unpacked and the binary installed into place behind a version probe, the service account and config/cert/log directories, a `Caddyfile`, the Jinja2-rendered `caddy.service` unit, the optional `cap_net_bind_service` `getcap`/`setcap` grant, and two handlers (`Restart caddy` and `Reload caddy`) |
| [nginx](nginx.md) | nginx — the optional official PPA, vhosts, a `nginx -t`-validated `nginx.conf`, service state, two handler channels |
| [haproxy](haproxy.md) | HAProxy — the one `haproxy` package (apt or dnf), the Debian `ENABLED=1` line behind a `FileExists` gate, a `haproxy -c`-validated `haproxy.cfg` with its mode companion, service state, one restart handler |
| [passenger](passenger.md) | Passenger — the Phusion key and apt repository, `nginx` plus `libnginx-mod-http-passenger`, the module enable symlink, the CPU-count-fed `nginx.conf` and one application vhost, one restart handler |
| [php](php.md) | PHP — packages, `php.ini` in every conf path, FPM pools, the `restart webserver` → `restart php-fpm` handler chain |
| [php_memcached](php_memcached.md) | PHP Memcached — the family's extension package (`php-memcached` via apt, `php-pecl-memcached` via dnf with its `enablerepo`) behind RedHat's gated `crb` enable, and the dependency role's carried `restart webserver` → `restart php-fpm` handlers |
| [php_mysql](php_mysql.md) | PHP MySQL — the family's extension package (`php<version>-mysql` via apt, `php-mysqlnd` via dnf with its `enablerepo`), and the dependency role's carried `restart webserver` → `restart php-fpm` handlers |
| [php_pecl](php_pecl.md) | PHP PECL — the gated `php-pear` package install and one `yes '' \| pecl install <ext>` `act(Shell)` barrier per extension, its success read from the stdout markers; no handler |
| [php_pgsql](php_pgsql.md) | PHP PostgreSQL — the family's extension package (`php8.3-pgsql` via apt — a versioned literal that tracks neither the release nor `php_default_version_debian` — `php-pgsql` via dnf, with no `--enablerepo` by default), and the dependency role's carried `restart webserver` → `restart php-fpm` handlers |
| [php_redis](php_redis.md) | PHP Redis — the family's PhpRedis package (`php-redis` via apt, `php-pecl-redis5` via dnf with its `--enablerepo=epel` default), and the dependency role's carried `restart webserver` → `restart php-fpm` handlers |
| [php_versions](php_versions.md) | PHP versions — the Sury repository, the purge of every other version, and the version-keyed paths the `php` role installs from |
| [php_xdebug](php_xdebug.md) | Xdebug — built from source and loaded into PHP, composing the `php` role inside its own body |

### Databases

| Role | Purpose |
| --- | --- |
| [postgresql](postgresql.md) | PostgreSQL — packages, cluster init, `postgresql.conf` and `pg_hba.conf`, then users, databases and privileges; the two-pass role |

### Caches and shared storage

| Role | Purpose |
| --- | --- |
| [memcached](memcached.md) | memcached — the package (apt or dnf), the family's config file, the service, one restart handler |
| [redis](redis.md) | Redis — the setgid `/etc/redis` directory, the rendered `redis.conf`, the package, the service, one restart handler |
| [varnish](varnish.md) | Varnish Cache — the packagecloud repository derived from `varnish_version` (the URL-signed deb822 `.sources` file on Ubuntu, `/etc/yum.repos.d/varnishcache_<repo>.repo` plus a change-gated `makecache` on RedHat), the package, the rendered sysvinit fragment — `/etc/default/varnish` or `/etc/sysconfig/varnish` — and systemd unit override, the default VCL and admin secret, and one restart handler with the daemon reload folded into it |
| [nfs](nfs.md) | NFS — the packages, the export directories, `/etc/exports`, the gated service and an `exportfs -ra` command handler |
| [glusterfs](glusterfs.md) | GlusterFS — the optional Gluster PPA with its reinstall split, the server/client packages and the `glusterd` unit started and enabled |
| [minio](minio.md) | MinIO — the service user and directories, the unpacked `minio`/`mc` bundle, the rendered env and unit, the restart → port-wait handler chain, opt-in buckets, users and mirror units |
| [samba](samba.md) | Samba — the family's server packages (`samba`/`samba-common` via apt, the four-package list via dnf) and the `smbd`/`smb` unit started and enabled |

### Language runtimes and tooling

| Role | Purpose |
| --- | --- |
| [java](java.md) | Java — the distribution's default OpenJDK packages (apt or dnf by family) and an optional `JAVA_HOME` profile script |
| [nodejs](nodejs.md) | Node.js — the NodeSource key and deb822 repository, the version-pinned `nodejs` package, npm's global prefix and packages |
| [pip](pip.md) | pip — the distro's pip package, the PEP 668 `EXTERNALLY-MANAGED` marker removed, then the package list |
| [ruby](ruby.md) | Ruby — the family's ruby packages, the rubygems package, the RedHat package group, the profile-script `$PATH` entry, Bundler and the gem list |
| [composer](composer.md) | Composer — the signature-verified installer, the phar move, an optional `auth.json`, global packages, the `$PATH` entry |
| [drush](drush.md) | Drush — the launcher phar and its executable bit |
| [git](git.md) | Git — the `git_packages` install as one request per host: the apt-cache refresh folded in on Ubuntu, the `enablerepo` carried additively on RedHat |
| [kubectl](kubectl.md) | kubectl — the checksum-pinned release binary, installed version-suffixed with the bare name symlinked beside it |
| [helm](helm.md) | helm — the checksum-pinned release tarball extracted into a versioned staging dir and the binary copied into place, gated on a `stat` and a version probe |
| [mailhog](mailhog.md) | MailHog — the two release binaries downloaded into `/opt/mailhog` and the started, enabled `mailhog.service` unit |
| [packer](packer.md) | Packer — the `unzip` prerequisite and the release zip extracted straight into the bin directory behind the task's own `creates:` gate |
| [postfix](postfix.md) | Postfix — the one `postfix` package (apt or dnf), the two `main.cf` directives with their `0644` mode companion, the started and enabled unit, and one restart handler |
| [supervisor](supervisor.md) | Supervisor — the pip-installed `supervisor` package, the `0755` log/config directories, the rendered `supervisord.conf`, the present/absent program `conf.d` files, the rendered systemd unit, and one restart handler |
| [daemonize](daemonize.md) | daemonize — the family's build toolchain (`build-essential` via apt, `gcc`/`make` via dnf), the release tarball extracted behind a `creates:` gate, and the `configure`/`make`/`make install` build gated on a `PATH` probe |
| [go](go.md) | Go — the `go version` probe that gates everything, the checksum-pinned release tarball staged in `download_dest` and unpacked into `/usr/local`, and the one unconditional `/etc/profile.d` `$PATH` line |
| [exim](exim.md) | Exim — the family's package and unit (`exim4` via apt, `exim` via dnf from EPEL), the Debian-only `dc_*` pair plus the optional `primary_hostname` line in that family's config file with their `0644` mode companion, the started and enabled unit, and one restart handler |
| [rustup](rustup.md) | rustup — the build-toolchain requirement packages and the family's Rust packages through apt or dnf (the `rustup` deb on Ubuntu, from 24.04 onward (D8), the AppStream `rust`/`cargo`/`rustfmt`/`clippy` set on RedHat), gated by a `FileExists` barrier ahead of the `cargo install` crate list and, on Ubuntu only, the default toolchain |

### Vendor repositories and platforms

| Role | Purpose |
| --- | --- |
| [repo_epel](repo_epel.md) | EPEL — installs the repository package and flips `enabled=` in the `[epel]` section alone |
| [repo_remi](repo_remi.md) | Remi — imports the vendor key and installs the release RPM; `[remi]` ships disabled for per-transaction `--enablerepo=remi` use, while the RPM itself leaves `[remi-modular]` and `[remi-safe]` enabled |
| [docker](docker.md) | Docker CE — the vendor repository with its signing key (the apt URL-signed keyring, or the `dnf.key` and `.repo` download behind the RedHat `FileExists` guard), the edition packages, `daemon.json`, the service, the `docker_users` memberships |
| [rabbitmq](rabbitmq.md) | RabbitMQ — the two `deb1.rabbitmq.com` deb822 repositories with their URL-signed keyrings and the version-derived Erlang pin (apt), or the distro `erlang`, the pinned vendor-key import and the staged release RPM install (dnf), the started and enabled service |
| [containerd](containerd.md) | containerd — the same Docker CE vendor repository and key (the apt URL-signed keyring, or the `dnf.key` import plus the fetched `.repo` text with its nightly section toggled), `container-selinux`, the package, the unit, and the `containerd config default` probe written to `config.toml` with its optional systemd cgroup driver, one restart handler |
| [datadog](datadog.md) | Datadog agent — the signing keys and repository, the package, `/etc/datadog-agent`, `conf.d` checks, two restart handlers |
| [zabbix_agent](zabbix_agent.md) | Zabbix agent — the vendor keyring and repository lines with their stale-source purge (apt), or the two `/etc/yum.repos.d` files and their change-gated clean (dnf), the agent packages, the SELinux gate, the rendered `zabbix_agentd.conf`, the service, one restart handler |
| [kibana](kibana.md) | Kibana — the Elasticsearch signing key and Elastic repository (apt or yum), the `kibana` package, the service, the rendered `kibana.yml`, one restart handler |
| [elasticsearch](elasticsearch.md) | Elasticsearch — the dependencies, the Elastic signing key and repository (apt, or the rpm keyring and `dnf.repo` on RedHat), the `elasticsearch` package, the rendered config and version-appropriate heap file, the service and port wait, one restart handler |
| [solr](solr.md) | Solr — the `lsof`/`acl`/`sudo` dependencies and the family's service-wrapper packages, the release tarball fetched into the workspace behind a `FileExists` gate, the `install_solr_service.sh` run, the started/enabled service, the five config `lineinfile` edits folded into one `files.transform`, the on-target core loop and one restart handler |
| [elasticsearch_curator](elasticsearch_curator.md) | Elasticsearch Curator — the distribution's pip package (apt, or dnf with `--enablerepo=epel`), the two pip installs behind a `fact(LinuxDistribution)` wheel gate, the rendered `curator.yml` and `action.yml` in the elevated user's `~/.curator` with their metadata companions, and one cron entry per job |
| [logstash](logstash.md) | Logstash — the dependencies, the Elastic signing key and repository (apt, or the rpm keyring and `dnf.repo` on RedHat), the `logstash` package, the Debian-only adm-group user, the rendered beats/syslog/output and filter config files, the optional SSL key pair, the plugin `list`/`install` command pair, the service and one restart handler |
| [fluentd](fluentd.md) | Fluentd — the td-agent vendor key and repository (the apt URL-signed `.sources` drop-in, or the `dnf.key`/`dnf.repo` pair behind a control-side key fetch), the `td-agent` package, the rendered `td-agent.conf`, the `fluent-gem`-gated plugin loop, the service and one restart handler |
| [kubernetes](kubernetes.md) | Kubernetes — the pkgs.k8s.io repository and version pin (the deb822 URL-signed keyring, or the `dnf.key` and `dnf.repo` pair behind a control-side key fetch and a checkpoint-gated makecache), the node packages, `br_netfilter`/bridge-sysctl tuning, then either `kubeadm init` + a CNI apply + the join token (control plane) or the `kubelet.conf`-gated join (node) |
| [node_exporter](node_exporter.md) | node_exporter — the release tarball unpacked and the binary moved into place, the service group and account, the rendered systemd unit, the running/enabled unit, the restart handler and the metrics-endpoint check |
| [gitlab](gitlab.md) | GitLab CE — the dependencies and the vendor repository run through its own `script.deb.sh`/`script.rpm.sh` (apt or dnf by family), the optional version pin, the fact-gated bootstrap reconfigure, the optional self-signed certificate, the rendered `/etc/gitlab/gitlab.rb` and one command handler |
| [aws_inspector](aws_inspector.md) | AWS Inspector — the vendor installer fetched control-side and run behind its own `creates:` gate, the opt-in `/etc/init.d/awsagent.env` proxy fragment with its restart handler, and the unit's running/enabled state |
| [munin_node](munin_node.md) | Munin node — the family's package (`apt`, or `dnf` scoped with `enablerepo=epel`), the two rendered files each with its metadata companion, plugins installed from a controller-side file or a control-fetched URL, one symlink per enabled plugin, the service and one restart handler |
| [tailscale](tailscale.md) | Tailscale — the vendor package repository (the apt tree keyed by the Ubuntu release codename, the RPM tree by the enterprise-linux major), the client package, the `tailscaled` unit, the authenticated `tailscale up` connect and the closing status read, or the `state: absent` teardown |

### Base system

| Role | Purpose |
| --- | --- |
| [hosts](hosts.md) | Hostname and hosts file — the rendered `/etc/hostname` and `/etc/hosts` (loopback, default-route, additional entries, the IPv6 block), each with its metadata companion |
| [swap](swap.md) | Swap file — the `/etc/fstab` entry, the file built at the wanted size (`dd`, `0600`, `mkswap`), activated and deactivated around removals and resizes, and `vm.swappiness` in a sysctl drop-in |
| [zfs](zfs.md) | OpenZFS — the repository and packages, the kernel module with its `modules-load.d` pin, the modprobe, default-zfs and IO-scheduler udev files, the declared pools, volumes and filesystems, the eight units with the scrub and trim timers, and two shell handlers |
| [systemd](systemd.md) | systemd units — the load path, the rendered unit or drop-in file, the two reload handlers, each unit's running and enabled state, and the opt-in uninstall |
| [systemd_journald](systemd_journald.md) | journald — the `systemd` package, both journal units running and enabled, the drop-in directory and the persistent or volatile store (2755, `systemd-journal`) behind a `systemd-tmpfiles` act barrier, the settings-tuple `[Journal]` drop-in, and one restart handler over both units |
| [systemd_networkd](systemd_networkd.md) | systemd-networkd — the family's distro packages, `/etc/systemd/network`, the optional `resolved.conf`, every `.netdev`/`.link`/`.network` unit rendered as plain Python, and the four handlers behind one `configure done` checkpoint |
| [nut_client](nut_client.md) | NUT client — the one `nut-client` package (apt, or dnf from EPEL), the `MONITOR` line in the family's `upsmon.conf` and `MODE=netclient` in its `nut.conf`, each a `files.transform` with its `0640` mode companion, the unit started and enabled, one restart handler |
| [netplan](netplan.md) | netplan — the `netplan.io` deb (or EPEL's `netplan` RPM via an `epel-release`-first transaction), the deep-merged YAML drop-in written `0600`, the tunnel `ip_forward` sysctl, and the `generate`/`apply` handler chain as data-carrying `act` barriers inside the default cloud-init backup/rollback recovery block |
| [backup](backup.md) | Rsync backups — the `backup_user` home directory, the rendered `backup.sh` and `backup-exclude.txt` each with its attribute companion, the named cron entry in the table the login user or `root` owns, and an optional `/etc/ssh/ssh_known_hosts` line |
| [logrotate](logrotate.md) | Log rotation — the package, the rendered `/etc/logrotate.conf`, one `/etc/logrotate.d/<name>` file per managed entry and the removal of the `absent` ones, the `logrotate.timer` unit's state and its hourly drop-in, with the `daemon-reload` the Ansible task never ran |

### Security and certificates

| Role | Purpose |
| --- | --- |
| [security](security.md) | SSH and host hardening — the `sshd_config` directives and access lists, the sudoers loops, Fail2Ban (from EPEL on RedHat) and the family's automatic-update path: unattended-upgrades, or `dnf-automatic` with its `automatic.conf` edits and timers |
| [ssh_chroot_jail](ssh_chroot_jail.md) | SSH chroot jail — the jail directories (the nine base ones plus Ubuntu's multiarch library directory, D18), the four device nodes behind a `DirectoryEntries` gate and one `mknod` act, the tmpfiles config, the `l2chroot` script, the 33 binaries and their shared libraries, the jailed group and accounts, the fenced `Match group` block, and one restart handler |
| [clamav](clamav.md) | ClamAV — the family's packages (apt trio or dnf quartet), the install-gated `freshclam` run, the daemon-config edits, both units, RedHat's `clamd-freshclam.service` unit with its gated reload, and one restart handler |
| [firewall](firewall.md) | iptables firewall — the once-per-machine flush gate, the rendered `/etc/firewall.bash` script and its unit, service state, one restart handler |
| [certbot](certbot.md) | Certbot — the family's package install (apt by release, or dnf behind the RedHat `crb` setup), the configured certificates (standalone or webroot) and the renewal cron entry |
| [step_ca](step_ca.md) | Step CA — the `step`/`step-ca` release archives fetched and digest-verified control-side, the service account and password file, the `STEPPATH` layout with its `.step` symlink, the one-time `step ca init`, the rendered unit and one restart handler |
| [htpasswd](htpasswd.md) | htpasswd — the family's Apache utilities (`apache2-utils` or `httpd-tools`) and `name:hash` entries in root-owned password files, merged by a verify-then-keep read with control-side `$apr1$`/`{SHA}` hashing |
| [fail2ban](fail2ban.md) | fail2ban — the family's package pair (apt, or dnf with `fail2ban-firewalld`), the per-option `ini_file` loops into `fail2ban.local`, `jail.local` and `action.d/<action>.local` each with its `0640` mode companion, the auth-log file, the started/enabled unit, and one restart handler behind the sender's `HostFqdn` read |
| [wireguard](wireguard.md) | WireGuard VPN — the family's package install (apt `wireguard` plus the obsolete DKMS removal, or dnf `wireguard-tools`) and the kernel module, the keypair generated and preserved on the target, the secret-free spool-and-insert config rendered from typed peers, the `wg-quick@<iface>` unit state, and one two-arm syncconf/restart handler |

### Accounts

| Role | Purpose |
| --- | --- |
| [users](users.md) | Accounts — the groups, per-user primary groups, users with shell/comment/home/membership, generated key pairs, authorized keys, profile blocks, and the deletions last |
| [github_users](github_users.md) | GitHub accounts — the accounts named in `github_users` created with their homes and shells, each `~/.ssh/authorized_keys` filled from the login's `<url>/<user>.keys` body fetched control-side, and the `absent` accounts removed last |
| [dotfiles](dotfiles.md) | Dotfiles — the repo cloned into `~/Documents/dotfiles` and each name in `files` symlinked into place with `force=`, all under the unprivileged run user |

### Time synchronisation

| Role | Purpose |
| --- | --- |
| [ntp](ntp.md) | NTP — the daemon, `tzdata`, the system timezone, the templated config, the `restart ntp` and `restart cron` handlers |

## The catalogue

| Role | Migrates | Target | Waves | Outputs | `reemote[templates]` | `run_waves` passes |
| --- | --- | --- | --- | --- | --- | --- |
| [repo_epel](repo_epel.md) | [`geerlingguy.repo-epel`](https://github.com/geerlingguy/ansible-role-repo-epel) | RedHat | 3–4 | none | no | 1 |
| [apache](apache.md) | [`geerlingguy.apache`](https://github.com/geerlingguy/ansible-role-apache) | Ubuntu, RedHat | 3 + one per SSL vhost (RedHat: up to 3 more ahead of configure) | `ApacheOutputs(version, service)` | **yes** | 1 |
| [php](php.md) | [`geerlingguy.php`](https://github.com/geerlingguy/ansible-role-php) | Ubuntu | 12 fresh / 11 converged | `PhpOutputs(version, extension_conf_paths, webserver_notified)` | no | 1 |
| [php_versions](php_versions.md) | [`geerlingguy.php-versions`](https://github.com/geerlingguy/ansible-role-php-versions) | Ubuntu | 3 fresh / 2 converged | `PhpVersionsOutputs(version, packages, conf_paths, …)` | no | 1 |
| [php_xdebug](php_xdebug.md) | [`geerlingguy.php-xdebug`](https://github.com/geerlingguy/ansible-role-php-xdebug) | Ubuntu (php's guard) | 15 fresh / 13 converged | none | no | 1 |
| [nginx](nginx.md) | [`geerlingguy.nginx`](https://github.com/geerlingguy/ansible-role-nginx) | Ubuntu | 4 fresh / 3 converged | none | **yes** | 1 |
| [postgresql](postgresql.md) | [`geerlingguy.postgresql`](https://github.com/geerlingguy/ansible-role-postgresql) | Ubuntu, RedHat | pass A 7 fresh / 6 converged (both families), pass B 2 | none | **yes** | **2** |
| [datadog](datadog.md) | [`datadog.datadog`](https://github.com/DataDog/ansible-datadog) 5.6.0 | Ubuntu, RedHat | up to 10 | none | **yes** | 1 |
| [composer](composer.md) | [`geerlingguy.composer`](https://github.com/geerlingguy/ansible-role-composer) | Ubuntu | 5 + 2P fresh / 3 + P converged | none | no | 1 |
| [drush](drush.md) | [`geerlingguy.drush`](https://github.com/geerlingguy/ansible-role-drush) | Ubuntu, RedHat | exactly 3 | none | no | 1 |
| [ntp](ntp.md) | [`geerlingguy.ntp`](https://github.com/geerlingguy/ansible-role-ntp) | Ubuntu | 5 changed / 4 converged | none | **yes** | 1 |
| [docker](docker.md) | [`geerlingguy.docker`](https://github.com/geerlingguy/ansible-role-docker) | Ubuntu, RedHat | 5 changed / 4 converged; RedHat 7 fresh / 6 converged | none | no | 1 |
| [java](java.md) | [`geerlingguy.java`](https://github.com/geerlingguy/ansible-role-java) | Ubuntu, RedHat | 2 | none | no | 1 |
| [memcached](memcached.md) | [`geerlingguy.memcached`](https://github.com/geerlingguy/ansible-role-memcached) | Ubuntu, RedHat | 2 changed / 1 converged (both families) | none | **yes** | 1 |
| [nfs](nfs.md) | [`geerlingguy.nfs`](https://github.com/geerlingguy/ansible-role-nfs) | Ubuntu | 2 changed / 1 converged | none | no | 1 |
| [nodejs](nodejs.md) | [`geerlingguy.nodejs`](https://github.com/geerlingguy/ansible-role-nodejs) | Ubuntu | exactly 1 | none | no | 1 |
| [pip](pip.md) | [`geerlingguy.pip`](https://github.com/geerlingguy/ansible-role-pip) | Ubuntu | 2 | none | no | 1 |
| [git](git.md) | [`geerlingguy.git`](https://github.com/geerlingguy/ansible-role-git) | Ubuntu, RedHat | 1 | none | no | 1 |
| [security](security.md) | [`geerlingguy.security`](https://github.com/geerlingguy/ansible-role-security) | Ubuntu, RedHat | 2 changed / 1 converged (both families) | none | no | 1 |
| [certbot](certbot.md) | [`geerlingguy.certbot`](https://github.com/geerlingguy/ansible-role-certbot) | Ubuntu, RedHat | `2 + 2C` (`C` certs; Fedora too), `3 + 2C` Rocky/Alma; 2–3 install-only | none | no | 1 |
| [redis](redis.md) | [`geerlingguy.redis`](https://github.com/geerlingguy/ansible-role-redis) | Ubuntu, RedHat | 2 changed / 1 converged (both families) | none | **yes** | 1 |
| [users](users.md) | [`singleplatform-eng/ansible-users`](https://github.com/singleplatform-eng/ansible-users) | Ubuntu, RedHat | exactly 1 (`2` under the `on_create` gate) | none | no | 1 |
| [hosts](hosts.md) | [`ajsalminen/ansible-role-hosts`](https://github.com/ajsalminen/ansible-role-hosts) | Ubuntu, RedHat, Alpine | 2 (1 with a content override) | none | no | 1 |
| [kubectl](kubectl.md) | [`andrewrothstein.kubectl`](https://github.com/andrewrothstein/ansible-kubectl) | Ubuntu, RedHat, Alpine | exactly 2 | none | no | 1 |
| [helm](helm.md) | [`geerlingguy.helm`](https://github.com/geerlingguy/ansible-role-helm) | Ubuntu, RedHat | 2 fresh / 2 converged (3 with a stale binary) | none | no | 1 |
| [systemd](systemd.md) | [`0x0I/systemd`](https://github.com/0x0I/ansible-role-systemd) | Ubuntu, RedHat | 2 (3 with a per-user unit) | none | **yes** | 1 |
| [glusterfs](glusterfs.md) | [`geerlingguy.glusterfs`](https://github.com/geerlingguy/ansible-role-glusterfs) | Ubuntu | 2 fresh / 2 converged | none | no | 1 |
| [firewall](firewall.md) | [`geerlingguy.firewall`](https://github.com/geerlingguy/ansible-role-firewall) | Ubuntu, RedHat | 4 first run / 2 converged (both families) | none | **yes** | 1 |
| [zabbix_agent](zabbix_agent.md) | [`dj-wasabi/ansible-zabbix-agent`](https://github.com/dj-wasabi/ansible-zabbix-agent) | Ubuntu, RedHat | 5 fresh / 4 converged (both families — RedHat's gated `dnf.clean` wave substitutes for Ubuntu's `FindFiles` read) | none | **yes** | 1 |
| [swap](swap.md) | [`geerlingguy.swap`](https://github.com/geerlingguy/ansible-role-swap) | Ubuntu, RedHat | 5 fresh / 2 converged (both families) | none | no | 1 |
| [minio](minio.md) | [`wezhai/minio`](https://github.com/wezhai/ansible-minio) | Ubuntu, RedHat | 8 changed / 8 converged on the full set (both families — 1 + handler + one per `mc` act + sync tail) | `MinioOutputs(service, install_dir, endpoint)` | **yes** | 1 |
| [kibana](kibana.md) | [`geerlingguy.kibana`](https://github.com/geerlingguy/ansible-role-kibana) | Ubuntu, RedHat | 2 changed / 1 converged; RedHat 3 fresh / 2 converged | none | **yes** | 1 |
| [repo_remi](repo_remi.md) | [`geerlingguy.repo-remi`](https://github.com/geerlingguy/ansible-role-repo-remi) | RedHat | 3–4 | none | no | 1 |
| [elasticsearch](elasticsearch.md) | [`geerlingguy.elasticsearch`](https://github.com/geerlingguy/ansible-role-elasticsearch) | Ubuntu, RedHat | 2 changed / 2 converged (the wait always reports); RedHat 3 fresh / 3 converged | none | **yes** | 1 |
| [kubernetes](kubernetes.md) | [`geerlingguy.kubernetes`](https://github.com/geerlingguy/ansible-role-kubernetes) | Ubuntu, RedHat | control plane 8 fresh / 6 converged; RedHat control plane 10 / 8 (the `control` key fetch and the checkpoint-gated makecache); node 4 fresh / 3 converged | `KubernetesOutputs(join_command, initialized)` | **yes** | 1 |
| [node_exporter](node_exporter.md) | [`geerlingguy.node_exporter`](https://github.com/geerlingguy/ansible-role-node_exporter) | Ubuntu, RedHat | 3 fresh (4 resolving `latest`) / 3 converged (both families) | none | no | 1 |
| [ruby](ruby.md) | [`geerlingguy.ruby`](https://github.com/geerlingguy/ansible-role-ruby) | Ubuntu, RedHat | 2 (both families; the dnf half carries one more wave-0 request) | none | no | 1 |
| [apache_php_fpm](apache_php_fpm.md) | [`geerlingguy.apache-php-fpm`](https://github.com/geerlingguy/ansible-role-apache-php-fpm) | Ubuntu | 2 fresh / 1 converged | none | no | 1 |
| [caddy](caddy.md) | [`mholt/caddy-ansible`](https://github.com/mholt/caddy-ansible) | Ubuntu, RedHat | 3 fresh (4 resolving `latest`, 5 with a `setcap` read) / 3 converged (both families) | none | **yes** | 1 |
| [clamav](clamav.md) | [`geerlingguy.clamav`](https://github.com/geerlingguy/ansible-role-clamav) | Ubuntu, RedHat | 4 fresh / 2 converged; RedHat 5 fresh / 3 converged (4 when the packages are already installed) | none | no | 1 |
| [mailhog](mailhog.md) | [`geerlingguy.mailhog`](https://github.com/geerlingguy/ansible-role-mailhog) | Ubuntu, RedHat | exactly 2 (both families) | none | no | 1 |
| [supervisor](supervisor.md) | [`geerlingguy.supervisor`](https://github.com/geerlingguy/ansible-role-supervisor) | Ubuntu, RedHat | 2 changed / 1 converged (both families) | none | **yes** | 1 |
| [daemonize](daemonize.md) | [`geerlingguy.daemonize`](https://github.com/geerlingguy/ansible-role-daemonize) | Ubuntu, RedHat | 2 fresh / 1 converged (both families) | none | no | 1 |
| [varnish](varnish.md) | [`geerlingguy.varnish`](https://github.com/geerlingguy/ansible-role-varnish) | Ubuntu, RedHat | 3 changed / 2 converged; RedHat 4 changed / 3 converged (the extra wave is the gated cache refresh) | none | **yes** | 1 |
| [htpasswd](htpasswd.md) | [`geerlingguy.htpasswd`](https://github.com/geerlingguy/ansible-role-htpasswd) | Ubuntu, RedHat | `1 + P` (`P` credential paths, both families); 1 install-only | none | no | 1 |
| [gitlab](gitlab.md) | [`geerlingguy.gitlab`](https://github.com/geerlingguy/ansible-role-gitlab) | Ubuntu, RedHat | 8 fresh / 4 converged (both families) | none | **yes** | 1 |
| [php_mysql](php_mysql.md) | [`geerlingguy.php-mysql`](https://github.com/geerlingguy/ansible-role-php-mysql) | Ubuntu, RedHat | 3 changed / 2 converged (both families) | none | no | 1 |
| [php_pecl](php_pecl.md) | [`geerlingguy.php-pecl`](https://github.com/geerlingguy/ansible-role-php-pecl) | Ubuntu, RedHat | 1–2 (request + first act close wave 0; +1 wave per remaining extension) | none | no | 1 |
| [aws_inspector](aws_inspector.md) | [`geerlingguy.aws-inspector`](https://github.com/geerlingguy/ansible-role-aws-inspector) | Ubuntu, RedHat | 4 fresh / 3 converged (1 under `role_test_mode`) | none | no | 1 |
| [logstash](logstash.md) | [`geerlingguy.logstash`](https://github.com/geerlingguy/ansible-role-logstash) | Ubuntu, RedHat | 3 changed / 3 converged (Ubuntu: requests+checkpoint, list `act`, tail; +1 wave per missing plugin); RedHat 4 / 4 (the control key fetch shifts each by one) | none | **yes** | 1 |
| [fluentd](fluentd.md) | [`geerlingguy.fluentd`](https://github.com/geerlingguy/ansible-role-fluentd) | Ubuntu, RedHat | 4 fresh / 3 converged (both families; the `fluent-gem` existence gate, D13, separates the package wave from the config/plugin/service tail) | none | **yes** | 1 |
| [github_users](github_users.md) | [`geerlingguy.github-users`](https://github.com/geerlingguy/ansible-role-github-users) | Ubuntu, RedHat, Alpine | 2 (`1` when `users` is empty, since there is nothing to fetch) | none | no | 1 |
| [ssh_chroot_jail](ssh_chroot_jail.md) | [`geerlingguy.ssh-chroot-jail`](https://github.com/geerlingguy/ansible-role-ssh-chroot-jail) | Ubuntu, RedHat | 7 fresh / 3 converged (the `mknod` and skeleton waves each drop out when their own gate is met; the `readlink` resolver runs on every pass) | none | no | 1 |
| [dotfiles](dotfiles.md) | [`geerlingguy.dotfiles`](https://github.com/geerlingguy/ansible-role-dotfiles) | Ubuntu, RedHat | exactly 2 (both families) | none | no | 1 |
| [haproxy](haproxy.md) | [`geerlingguy.haproxy`](https://github.com/geerlingguy/ansible-role-haproxy) | Ubuntu, RedHat | 4 fresh / 3 converged; RedHat 3 fresh / 2 converged | none | **yes** | 1 |
| [packer](packer.md) | [`geerlingguy.packer`](https://github.com/geerlingguy/ansible-role-packer) | Ubuntu | exactly 1 (fresh, converged and dry) | none | no | 1 |
| [postfix](postfix.md) | [`geerlingguy.postfix`](https://github.com/geerlingguy/ansible-role-postfix) | Ubuntu, RedHat | 2 fresh / 1 converged (both families) | none | no | 1 |
| [rabbitmq](rabbitmq.md) | [`geerlingguy.rabbitmq`](https://github.com/geerlingguy/ansible-role-rabbitmq) | Ubuntu, RedHat | 2 changed / 2 converged (Ubuntu — the cache refresh always reports); RedHat 3 fresh / 3 converged | none | no | 1 |
| [solr](solr.md) | [`geerlingguy.solr`](https://github.com/geerlingguy/ansible-role-solr) | Ubuntu, RedHat | 7 fresh / 5 converged (RedHat 8 fresh, same converged) | none | no | 1 |
| [containerd](containerd.md) | [`geerlingguy.containerd`](https://github.com/geerlingguy/ansible-role-containerd) | Ubuntu, RedHat | 4 fresh / 3 converged; RedHat 6 fresh / 5 converged (the two `control` fetches stay) | none | no | 1 |
| [elasticsearch_curator](elasticsearch_curator.md) | [`geerlingguy.elasticsearch-curator`](https://github.com/geerlingguy/ansible-role-elasticsearch-curator) | Ubuntu, RedHat | exactly 3 (both families, every pass) | none | **yes** | 1 |
| [passenger](passenger.md) | [`geerlingguy.passenger`](https://github.com/geerlingguy/ansible-role-passenger) | Ubuntu | 5 fresh / 4 converged | none | **yes** | 1 |
| [php_memcached](php_memcached.md) | [`geerlingguy.php-memcached`](https://github.com/geerlingguy/ansible-role-php-memcached) | Ubuntu, RedHat | Ubuntu 3 changed / 2 converged; RedHat 5 changed / 3 converged (the `crb` act wave only rides a host whose CRB is off) | none | no | 1 |
| [php_redis](php_redis.md) | [`geerlingguy.php-redis`](https://github.com/geerlingguy/ansible-role-php-redis) | Ubuntu, RedHat | 3 changed / 2 converged (both families — no repository wave to lose) | none | no | 1 |
| [samba](samba.md) | [`geerlingguy.samba`](https://github.com/geerlingguy/ansible-role-samba) | Ubuntu, RedHat | `1` on every pass, both families — no barrier at all | none | no | 1 |
| [munin_node](munin_node.md) | [`geerlingguy.munin-node`](https://github.com/geerlingguy/ansible-role-munin-node) | Ubuntu, RedHat | 2 changed / 1 converged (both families) | none | **yes** | 1 |
| [nut_client](nut_client.md) | [`geerlingguy.nut_client`](https://github.com/geerlingguy/ansible-role-nut_client) | Ubuntu, RedHat | 2 fresh / 1 converged (both families) | none | no | 1 |
| [go](go.md) | [`geerlingguy.go`](https://github.com/geerlingguy/ansible-role-go) | Ubuntu, RedHat | exactly 2 (fresh, stale and converged; a dry pass parks at the probe, 1) | none | no | 1 |
| [exim](exim.md) | [`geerlingguy.exim`](https://github.com/geerlingguy/ansible-role-exim) | Ubuntu, RedHat | 2 fresh / 1 converged (Ubuntu); RedHat `1` on every pass, 2 with `primary_hostname` | none | no | 1 |
| [backup](backup.md) | [`geerlingguy.backup`](https://github.com/geerlingguy/ansible-role-backup) | Ubuntu, RedHat | `1` on every pass, both families — no barrier at all | none | no | 1 |
| [php_pgsql](php_pgsql.md) | [`geerlingguy.php-pgsql`](https://github.com/geerlingguy/ansible-role-php-pgsql) | Ubuntu, RedHat | 3 changed / 2 converged (both families — no repository wave to lose) | none | no | 1 |
| [rustup](rustup.md) | [`hurricanehrndz.rustup`](https://github.com/hurricanehrndz/ansible-rustup) | Ubuntu, RedHat | 2 fresh / 2 converged (both families; `1` while the family's binary is absent) | none | no | 1 |
| [fail2ban](fail2ban.md) | [`robertdebock.fail2ban`](https://github.com/robertdebock/ansible-role-fail2ban) | Ubuntu, RedHat | 3 fresh / 2 converged (2 / 1 with `sender` set) | none | no | 1 |
| [logrotate](logrotate.md) | [`robertdebock.logrotate`](https://github.com/robertdebock/ansible-role-logrotate) | Ubuntu, RedHat, Alpine | `1` on every pass, all three families — no barrier at all | none | **yes** | 1 |
| [wireguard](wireguard.md) | [`githubixx.wireguard`](https://github.com/githubixx/ansible-role-wireguard) | Ubuntu, RedHat | 4 fresh / 3 converged (Ubuntu); RedHat 4 fresh / 4 converged — the dnf metadata refresh is stateless | `WireguardOutputs(interface, public_key)` | no | 1 |
| [netplan](netplan.md) | [`mrlesmithjr/ansible-netplan`](https://github.com/mrlesmithjr/ansible-netplan) | Ubuntu, RedHat | recovery 6 fresh / 4 converged; no-recovery 2 fresh / 1 converged | none | **yes** | 2 |
| [systemd_journald](systemd_journald.md) | [`linux-system-roles/journald`](https://github.com/linux-system-roles/journald) | Ubuntu, RedHat | 3 fresh / 2 converged (both families) | none | no | 1 |
| [step_ca](step_ca.md) | [`maxhoesel.smallstep.step_ca`](https://github.com/maxhoesel-ansible/ansible-collection-smallstep) | Ubuntu, RedHat | 4 fresh / 3 converged (5 / 4 when `version: "latest"` resolves — each `control` fetch closes its own wave) | `StepCaOutputs(version)` | no | 1 |
| [tailscale](tailscale.md) | [`artis3n.tailscale.machine`](https://github.com/artis3n/ansible-role-tailscale) | Ubuntu, RedHat | 2 (the distribution read, then the request wave closed by the status read); 1 with `manage_binaries_skip` or `state: absent` | `TailscaleOutputs(backend_state, online, current_tailnet, tailscale_ips)` | no | 1 |
| [systemd_networkd](systemd_networkd.md) | [`openstack.systemd_networkd`](https://github.com/openstack/ansible-role-systemd_networkd) | Ubuntu, RedHat | 2 (configure, then the handlers) **+ 1** when a `.link` changed and `update-initramfs` is due | none | no | 1 |
| [zfs](zfs.md) | [`aisbergg.zfs`](https://github.com/aisbergg/ansible-role-zfs) | Ubuntu, RedHat | 7+ per family (distro, install, configure + checkpoint, pool reads, pools, volumes, filesystems, services + checkpoint) — the pool reads and barriers make it host-dependent | `ZfsOutputs(pools, module_loaded)` | no | 1 |

## Reading the columns

- **Waves** is a range, not a constant. Each barrier closes its own wave and a
  wave with no records is not appended, so the count moves with the host: how
  many SSL certificates `apache` has, how many global packages `composer`
  requires, whether a handler fired at all. "Converged" is the count on a rerun
  against a host that already matches — the interesting number, because a role
  whose wave count *grows* on the second pass has a request that never settles.
- **Outputs** names the dataclass the deploy returns to a composing role. Six
  roles publish one: `apache`, `php`, `php_versions`, `minio`, `kubernetes`
  (whose control plane hands its join command to the nodes) and `wireguard`
  (whose public key a composing program collects into its peers). `php_xdebug`
  exists to consume
  `PhpOutputs` — the PHP version and extension paths it used to carry as a copied
  constant. Every other role returns `None`, and does so on its family-guard's
  early return too.
- **`reemote[templates]`** is needed by the twenty-six roles that render
  configuration through Jinja2 or PyYAML — `apache`, `caddy`, `datadog`,
  `elasticsearch`,
  `elasticsearch_curator`, `firewall`, `fluentd`, `gitlab`, `haproxy`, `kibana`,
  `kubernetes`, `logrotate`, `logstash`,
  `memcached`, `minio`, `munin_node`, `netplan`, `nginx`, `ntp`, `passenger`,
  `postgresql`,
  `redis`, `supervisor`, `systemd`, `varnish` and
  `zabbix_agent`, the list
  [`reemote.roles._render`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/_render.py)
  exists to carry. The others render in plain Python — `json.dumps`, an f-string, a
  `str.join` — and need nothing beyond the library.
- **`run_waves` passes** is `1` for every role but `postgresql`, which cannot be
  one pass: its `become_user: postgres` data plane needs an inventory
  `privilege` view the system tasks must not run under, so it ships two
  factories, `postgresql` and `postgresql_data`, run as pass A and pass B.

## Each role at a glance

- **[repo_epel](repo_epel.md)** — installs the EPEL repository and flips
  `enabled=` in the `[epel]` section alone, leaving the RPM's other sections
  byte-identical. Two `fact` barriers and a `control` fetch, no handler.
- **[apache](apache.md)** — packages (`apache2` via apt or the `httpd` quartet via
dnf), the listen lines (`ports.conf` or `httpd.conf`), module and conf symlinks —
or `LoadModule` stubs under `conf.modules.d` on RedHat, with the RHEL 8+
`httpd-ssl-gencerts` gate — rendered vhosts, service state, one restart handler.
The template role, and the one whose wave count is host-dependent.
- **[php](php.md)** — packages, the packaged-ini cleanup, `php.ini` in every conf
  path, the stray-config sweep, FPM pools, the `restart webserver` → `restart
  php-fpm` chain. Three checkpoints, unioned: the role that carries Ansible's
  handler semantics.
- **[php_versions](php_versions.md)** — the Sury PHP repository, whose *binary*
  signing key the role downloads into a repo-named keyring and then references by
  path, the purge of every other version's `-common` package, and
  the purge of the shared `php-common` behind a one-checkpoint `register` +
  `when` gate. The outputs-publisher: its thirteen `set_fact` aliases are the
  `PhpVersionsOutputs` a composing deploy feeds to the `php` role.
- **[php_xdebug](php_xdebug.md)** — builds Xdebug from source and loads it into
  PHP. The composition proof: `yield from php(v)(host)` inside its own body, so
  the dependency is part of the stream rather than a program run first.
- **[nginx](nginx.md)** — the `dirmngr` prerequisite, the optional official PPA,
  the vhosts, a `nginx -t`-validated `nginx.conf`, service state, two handler
  channels. Three `changed_hosts` reads over two checkpoints.
- **[postgresql](postgresql.md)** — packages (`dnf` on RedHat, `apt` plus the
  `locale_gen` loop on Ubuntu), cluster init, `postgresql.conf` and
  `pg_hba.conf`, the service, then users, databases and privileges. The only
  two-pass role, and the only one that ships two factories on two host views — and
  still the same seven fresh waves and six converged on either family, because the
  locale loop rides the setup wave and its gated restart the `stat` one.
- **[datadog](datadog.md)** — the agent's signing keys and repository (the apt
  keyring plus `apt.repo` on Ubuntu, the rpm keyring plus `dnf.repo` on RedHat),
  the package, `/etc/datadog-agent`, `conf.d` checks, custom checks, two restart
  handlers. The first `async def` factory: nine keys (five apt, four rpm) fetched
  control-side; an off-family host (Alpine, SUSE) is skipped by the guard.
- **[composer](composer.md)** — the signature-verified installer, the phar move,
  `~/.composer`, an optional `auth.json`, global packages, the `$PATH` entry. The
  clearest `control` barrier: the signature fetch is gated on *this* host's need.
- **[drush](drush.md)** — the Drush launcher phar and its executable bit. Two
  `fact` barriers then `yield from`, and nothing else: no checkpoint, no handler,
  no `act`, no `control`.
- **[ntp](ntp.md)** — the NTP daemon, `tzdata`, the system timezone, the
  post-install `systemd-timesyncd` stop, the templated config, `restart ntp` and
  `restart cron`. Two checkpoints, read separately: two channels, two reports.
- **[docker](docker.md)** — the Docker CE repository with its signing key (apt's
  URL-signed keyring, or the `dnf.key`/`files.download` pair behind a
  `fact(FileExists)` guard and a `control` fetch on RedHat), the obsolete-package
  purge, the edition packages, `daemon.json`, an ExecStart drop-in, the service,
  the `docker_users` memberships; on RedHat also the test/nightly section edits
  and the RHEL 8 containerd block. Two checkpoints unioned into one handler.
- **[rabbitmq](rabbitmq.md)** — the two `deb1.rabbitmq.com` repositories with
  their URL-signed keyrings, the `apt_pin.j2` Erlang pin rendered as an
  f-string, the cache refresh and the version-pinned installs (apt), or the
  distro `erlang`, the pinned vendor-key import behind a `control` fetch and the
  staged release RPM with its `dnf.rpm` identity hint (dnf), then the
  started/enabled service. The never-notified-handler case: upstream ships a
  `restart rabbitmq` handler no task notifies, so the role has **no
  checkpoint** and the service rides the setup wave (D9).
- **[java](java.md)** — the distribution's default OpenJDK (apt or dnf by
family) and an optional `JAVA_HOME` profile script. The cheapest end-to-end
role: one barrier, one request wave, no checkpoint.
- **[memcached](memcached.md)** — the package (`apt` or `dnf`), the family's
  config file — `/etc/memcached.conf` on Ubuntu, `/etc/sysconfig/memcached` on
  RedHat — the service, one restart handler. The checkpoint-only role: no
  facts at all, the same two waves on both families.
- **[nfs](nfs.md)** — the NFS packages, the export directories, `/etc/exports`,
  the gated service, and `reload nfs`. The command-handler role: its handler is an
  `act(Shell, ...)` barrier running `exportfs -ra`, and the body raises its own
  `CommandError`.
- **[nodejs](nodejs.md)** — the NodeSource key and deb822 repository, the
  version-pinned `nodejs` package, npm's global prefix directory and `$PATH`
  script, the global packages and the optional `package.json` install. Zero
  barriers, one wave: nothing in the plan needs a read of the machine.
- **[pip](pip.md)** — the distro's pip package, the PEP 668 `EXTERNALLY-MANAGED`
  marker removed from the interpreter's own stdlib path, then the package list.
  One `fact(PythonVersion)` barrier, because that path varies by release.
- **[git](git.md)** — the `git_packages` install as one request per host: the
  apt-cache refresh folded in on Ubuntu, the `enablerepo` carried additively on
  RedHat (inert on apt, as upstream never reads it there). The cheapest shape in
  the corpus: zero barriers, one wave, one operation per host, so a dry pass
  plans the whole wave rather than parking.
- **[security](security.md)** — the eight `sshd_config` hardening directives and
  the two access lists, both sudoers loops, Fail2Ban (installed from EPEL on RedHat,
  where the example composes `repo_epel` first)
  and the family's automatic-update path — `unattended-upgrades` with its two
  `apt.conf.d` files on Ubuntu, `dnf-automatic` with its `automatic.conf` edits and
  both timers on RedHat — then `reload systemd`, `restart ssh` (the `sshd` unit on
  RedHat) and `reload fail2ban`. The one-checkpoint, three channel case: a single
  `changed_hosts` report read three times, and ten edits of one file composing
  inside a single wave.
- **[certbot](certbot.md)** — the family's package install (the release-
  dispatched apt package, or dnf behind the `setup-RedHat.yml` pair — the
  `dnf-plugins-core` request closed by the `crb` enable act barrier), the
  configured certificates (standalone with its `systemctl` pre/post hooks, or
  webroot) and the renewal cron entry. The most barrier-dense role without a
  checkpoint: a `stat` gate and probe/create action gates per cert, all in one
  stream.
- **[redis](redis.md)** — the family's `/etc/redis` directory mode, the rendered
  `/etc/redis/redis.conf`, the package, the service, one restart handler. The
  family-ordering case: on Ubuntu the config requests precede the package install
  inside the single wave, because the install starts the daemon, while RedHat
  installs first and configures after — and still the checkpoint-only shape, no
  facts at all.
- **[users](users.md)** — the groups, the accounts with their shells, homes and
  memberships, generated key pairs, authorized keys, profile blocks, and the
  deletions last. The pure request wave: every gate is vars-only, so the whole
  task list is one wave with zero barriers on the default path — even a dry
  pass plans it entire — and the one `fact(Users)` snapshot appears only under
  the `update_password: on_create` gate.
- **[github_users](github_users.md)** — creates the accounts named in
  `github_users`, fills each one's `~/.ssh/authorized_keys` from the keys GitHub
  publishes for that login, and removes the `absent` accounts last. The
  control-fetch role: Ansible's `authorized_key` read the `<url>/<user>.keys`
  body itself, so one `control` barrier carries every body of the host between
  the creation wave and the key-write wave — and the removals ride that second
  wave rather than needing a third, because the driver applies each request
  before pulling the next. The corpus's third Alpine role, with a per-family
  default shell (`/bin/sh` on Alpine) and no Jinja2.
- **[hosts](hosts.md)** — renders `/etc/hostname` and `/etc/hosts` from the vars
  and one `DefaultIpv4Address` barrier, installing each file with a metadata
  companion. The template role without Jinja2: the render is plain Python,
  verified byte-identical to an Ansible-defaults render of the upstream
  templates, so no extra is needed — one barrier, one request wave, no
  checkpoint.
- **[kubectl](kubectl.md)** — the checksum-pinned release binary download, the
  version-suffixed install and the bare-name symlink. The single-gate role: one
  `fact(server.Arch)` barrier closes the first wave, the three tasks follow in
  the second, and both the architecture map and the checksum table fail fast
  before a byte is fetched.
- **[helm](helm.md)** — the checksum-pinned release tarball, extracted control-
  side into a version-suffixed staging directory and the binary copied into
  place, but only when the `stat` gate or the version probe says the wanted
  release is not there. The two-barrier gate role: a `fact(FileExists)` and a
  conditional `act(Shell)` version probe decide the install, the digest table
  fail-fasts before any fetch (the role verified nothing upstream), and a
  converged host re-runs neither the fetch nor the copy.
- **[systemd](systemd.md)** — the load-path directory, the rendered unit or
  drop-in file, `Reload systemd units` and `Reload systemd daemon`, each unit's
  running and enabled state, and the opt-in uninstall. The per-request
  notification case: the checkpoint's report is sliced by request *name* as well
  as by host, because both upstream handlers loop over registered results and
  gate on each item's own `changed`. Its one `fact(Users)` read — the unit
  owner's home and uid — appears only under a per-user unit, so two hosts on the
  same variables can run two and three waves.
- **[systemd_journald](systemd_journald.md)** — the `systemd` package, the two
  journal units, the drop-in directory and the persistent or volatile store,
  the `[Journal]` drop-in and the `Restart journald services` handler over both
  units. The barrier-as-`command:` case: the upstream `systemd-tmpfiles --create`
  task becomes the `act(Shell)` that closes the directory wave — its exit is
  data, so the body carries the fail gate — and the template is a settings
  tuple rendered by the shipped `systemd_journald.config` operation, which is
  why this role needs no `reemote[templates]` at all.
- **[glusterfs](glusterfs.md)** — the `dirmngr` and `software-properties-common`
  prerequisites, the optional Gluster PPA, the reinstall-on-PPA-add removal
  split, the server and client packages and the `glusterd` unit's
  running/enabled state. The single-gate, no-fact role: one `checkpoint` feeds
  the reinstall split, and the role has no handlers, so no second checkpoint
  exists to read.
- **[firewall](firewall.md)** — the `iptables` package, the once-per-machine
  flush, the rendered `/etc/firewall.bash` script and its `firewall.service`
  unit, the unit's running/enabled state, one restart handler. The script role:
  the rule set stays a rendered bash script rather than per-port `iptables`
  operations, and its `creates=` gate is a `fact` barrier feeding an `act` whose
  `Result` is data — the body checks the exit status and raises its own
  `CommandError`.
- **[zabbix_agent](zabbix_agent.md)** — on Ubuntu, the vendor keyring and
  repository lines with their stale-source purge; on RedHat, the two
  `/etc/yum.repos.d` vendor files and the metadata clean they authorize, after the
  role's own `set_fact` major-version overrides (Amazon, Fedora, XCP-ng). Then the
  agent packages and optional apt pin, the SELinux permissive gate — and on RedHat
  the policycoreutils pair, `selinux-policy-targeted` and the `zabbix_run_sudo`
  boolean — the rendered `zabbix_agentd.conf`, the TLS-PSK file, the service,
  one restart handler. The second `async def` factory: the signing key is one
  inventory-wide control-side fetch (so a RedHat-only inventory downloads the apt
  text it never installs, D19), and the frozen `sign_keys` table raises loudly on a
  release it does not know. RedHat carries the checkpoint Ubuntu does not — not for
  a handler but because `yum clean all` is gated on the repository task's own
  `changed` flag (D15) — which is exactly the wave Ubuntu spends on its `find`, so
  both families land on five fresh waves and four converged.
- **[swap](swap.md)** — one swap file: the `/etc/fstab` entry keyed by the
  device, the file built at the wanted size at `0600` root:root, `mkswap`ed and
  `swapon`ed, `swapoff`ed before any removal or resize, plus `vm.swappiness`
  persisted and applied. The fact-fork role: one `fact(files.File)` read
  decides both include branches, and the four commands are `act` barriers the
  body fail-checks itself — on a converged host the whole command chain is not
  merely idempotent, it is absent. RedHat is a co-target rather than a branch:
  upstream dispatches on no family at all and its CI runs the same play on
  `rockylinux10`, so either family gives the same five fresh waves, the same two
  converged and the same request names in the same order.
- **[minio](minio.md)** — the service group/user, the five directories, the
  unpacked `minio`/`mc` bundle, the rendered `/etc/default/minio` and unit, the
  restart → console-port-wait handler chain, and the opt-in `mc` buckets,
  policies/users and `mc mirror` units. The `act`-heavy role: every imperative
  `mc` shell is a command barrier whose result is data, so the wave count grows
  with the provisioning lists.
- **[kibana](kibana.md)** — on Ubuntu, the `apt-transport-https`/`gnupg2`
  dependencies, the Elasticsearch key downloaded into `trusted.gpg.d`, and the
  Elastic apt repository with its change-gated refresh; on RedHat, the
  setup-RedHat twin — a `control` key fetch feeding `dnf.key` and the
  version-sectioned file from `dnf.repo`. Then the package (apt or dnf), the
  started/enabled service, the rendered `/etc/kibana/kibana.yml` and its
  metadata companion, one restart handler. The vendor-repo checkpoint-only
  role: Ubuntu's key and repository are operations with their own fact gates,
  so no barrier feeds them — the one `control` is the RedHat import.
- **[fluentd](fluentd.md)** — the td-agent vendor key and repository (the apt
  URL-signed `td-agent.sources` drop-in, or the `dnf.key`/`dnf.repo` pair behind a
  leading `control(files.fetch_url)`), the `td-agent` package, the rendered
  `/etc/td-agent/td-agent.conf` and its metadata companion, one `gem.packages`
  request per plugin run through td-agent's bundled `fluent-gem`, the
  started/enabled service, one restart handler. The gem-loop-gated vendor role:
  the plugin tail sits behind a `fact(files.FileExists, fluent-gem)` barrier (D13,
  the `ruby` role's `GEM_BIN` gate) so each `fluent-gem list` probe runs only once
  the package has landed the binary — four waves on a fresh host, three once
  converged, on both families.
- **[repo_remi](repo_remi.md)** — installs Remi's RPM repository: the pinned-id
  GPG key import, then the staged release RPM install — which the RPM's own
  `Requires: epel-release` puts behind the [`repo_epel`](repo_epel.md) the
  example composes first. The EPEL twin minus the
  configure stage: two `fact` barriers and a `control` fetch, no checkpoint, and
  a converged host emits no request at all.
- **[elasticsearch](elasticsearch.md)** — on Ubuntu, the `apt-transport-https`/`gnupg2`
  dependencies, the Elasticsearch key downloaded into `trusted.gpg.d`, and the
  Elastic apt repository appended to `sources.list` with its change-gated
  refresh; on RedHat, the setup-RedHat twin — a `control` key fetch feeding
  `dnf.key` and the version-sectioned file from `dnf.repo`. Then the package
  (apt or dnf), the rendered `elasticsearch.yml` and the version-selected
  heap file with their metadata companions, then the restart handler, the
  service and the port wait. The `flush_handlers` tail role: the post-checkpoint
  wave never disappears, and the stateless wait — never a notifier — is its one
  honest always-changed line (D6).
- **[kubernetes](kubernetes.md)** — the pkgs.k8s.io repository and version pin
  (the deb822 URL-signed keyring plus apt pin on Ubuntu, or the control-side key
  fetch feeding `dnf.repo`/`dnf.key` and a checkpoint-gated `makecache` on
  RedHat), the node package quartet, the `br_netfilter`/bridge-sysctl tuning
  behind a `/.dockerenv` probe, the started/enabled `kubelet` and its restart
  handler; then the control plane (`kubeadm init` behind an `admin.conf`
  `FileExists` read, the `DefaultIpv4Address` advertise address, the CNI apply
  retry loop, the join-token read) or the node join (`kubelet.conf` gate, the
  command from the vars). The composition role: its
  `KubernetesOutputs.join_command` is what a node host's `join_command` variable
  is bound from — the play's cross-host `set_fact` fan has no per-host analogue.
- **[node_exporter](node_exporter.md)** — the release tarball unpacked in
  `/tmp` and the binary moved to `/usr/local/bin`, the service group and
  account with their optional fixed ids, the rendered `node_exporter.service`
  unit, the running/enabled unit, its restart handler and the metrics-endpoint
  check. The all-four-barriers role: an `act` probe decides whether the
  download pair enters the stream at all, a `control` fetch resolves `latest`,
  the `checkpoint` reads the notification, and a `fact` verifies the running
  exporter — so the wave count moves with the host and the converged pass
  carries no download request rather than an unchanged one.
- **[ruby](ruby.md)** — the family's ruby packages with the gated cache refresh
  on the apt half, the rubygems package, the `Development Tools` group through
  `dnf.group` on the dnf half, the `/etc/profile.d` gem-`$PATH` script, Bundler
  and the gem loop. The gem-loop twin of `pip`: one `fact(FileExists)` barrier,
  because the loop's `gem list` reads need the binary the rubygems package
  lands on either family, and the item's `user_install` scope — not a run-as
  parameter — decides whether the request elevates. Its RedHat branch was the
  one family parity this corpus could not close — `vars/RedHat.yml` leads with a
  package **group**, and reemote shipped group facts but no group operation —
  until [issue #83](https://github.com/kimjarvis/reemote/issues/83) landed
  `dnf.group`, which gates on the installed-names fact the request reads back.
- **[apache_php_fpm](apache_php_fpm.md)** — the two `mods-available` →
  `mods-enabled` proxy symlinks and the checkpoint-gated `restart apache`
  handler. The corpus's smallest role — upstream `tasks/main.yml` is one
  two-item `file` loop and nothing else — and the most wave-dependent one: a
  converged host's tree collapses to a single wave, because the handler yields
  no request and its wave is never appended.
- **[clamav](clamav.md)** — the family's package set (the apt trio or the dnf
  quartet, which on RedHat lives in EPEL — the example composes
  [`repo_epel`](repo_epel.md) for it), the install-gated `freshclam` run,
  the two daemon-config edits with
  their mode companion (`/etc/clamav/clamd.conf`, or `/etc/clamd.d/scan.conf` on
  RedHat), the optional `freshclam.conf` edits, both unit states, one restart
  handler — and on RedHat the `clamd-freshclam.service` file with its
  change-gated `daemon-reload`/stop. The command-task-plus-notify case: the
  play's `register` + `failed_when` + `notify` trio is one `act` barrier whose
  `Result` the body interprets — and whose successful run queues the restart
  itself, because a barrier is not a request.
- **[mailhog](mailhog.md)** — the MailHog and mhsendmail release binaries
  downloaded into `/opt/mailhog`, the f-string-rendered `mailhog.service` unit,
  started and enabled with the state-gated `daemon-reload`. The sibling of
  `kubectl` without the checksum table: one `fact(server.Arch)` gate picks
  between the role's two published Linux archives, five requests follow in the
  second wave, and a converged rerun re-fetches both URLs to compare content
  while issuing no reload at all.
- **[supervisor](supervisor.md)** — the pip-installed `supervisor` package
  (optionally pinned), the `0755` log and config directories, the rendered
  `supervisord.conf` with its `{SHA}`-hashed password, the program `conf.d`
  files in both directions, the rendered systemd unit, and one restart
  handler. The two-service-tasks-as-one case: `state: started` and
  `enabled: true`, each behind its own `when:`, collapse into a single
  `systemd.service` request whose false gates are the `None` sentinels — and
  the handler keeps the upstream `when: supervisor_started` as a body-level
  check, so a `started: false` host configures but never restarts. Both target
  families run the identical stream: upstream's `vars/Debian.yml` and
  `vars/RedHat.yml` are byte-identical and every task is family-neutral
  (`pip:`, the directories, the templates, `service:`), so widening costs no
  dispatch and no extra barrier — only `vars/RedHat-7.yml` differs, and its two
  `/usr/bin` paths are carried as overridable `bin_path`/`ctl_bin_path`
  variables rather than a release read.
- **[daemonize](daemonize.md)** — the build toolchain the role's README names as a
  prerequisite (`build-essential` via apt, `gcc`+`make` via dnf), the release
  tarball extracted into the workspace behind
  Ansible's `creates:` gate, and — only on a host where the binary is not already
  on `PATH` — the `configure`/`make`/`make install` build as root. The single-fact,
  no-checkpoint build case: one `fact(server.Which)` read is the role's
  `register` + `when: rc != 0`, so a host that already built the binary never
  emits the build wave — and there are no handlers for a checkpoint to feed.
  Both families run the same stream; the package request is the only
  family-dependent line, and the example gates a host whose default compiler
  rejects the upstream source (Ubuntu 26.04, EL10) rather than patching the build.
- **[varnish](varnish.md)** — the packagecloud dependencies, key and repository
  derived from `varnish_version` and the read release: a URL-signed deb822
  `.sources` file on Ubuntu, or `/etc/yum.repos.d/varnishcache_<repo>.repo` on
  RedHat, behind that family's `yum-utils` pair and `pygpgme` below EL8, followed
  there by a metadata refresh gated on the repository task actually changing —
  and on RedHat the EPEL repository the example composes for the vendor RPM's
  `jemalloc` dependency.
  Then the `varnish` package plus an optional VMOD package, the four
  rendered files (`/etc/default/varnish` or `/etc/sysconfig/varnish`, the
  `varnish.service` override, the `varnish.params` environment file, the default
  VCL, the admin secret) each with its metadata companion, and the started
  and enabled units. The one-checkpoint template role: upstream flushed both of
  its handlers at the end of the play, so one `checkpoint("configure done")` is the
  faithful notification read and the two handlers are **one**
  `restart_handler(..., daemon_reload=True)` request — upstream notifies
  `reload systemd` from the unit task alone, so a host that reloads always
  restarts. The reload rides that keyword's state gate (issues #50 and #75), which
  fires for an override the unit has never loaded and not for a secret-only change.
  RedHat runs a **second**, earlier checkpoint — not for a handler but because
  `setup-RedHat.yml` gates its `yum -q makecache` on the repository task's own
  `changed` flag, which only a closed wave can report (D9): four waves on a fresh
  EL host, and no refresh at all once converged.
- **[htpasswd](htpasswd.md)** — the family's Apache utilities
  (`apache2-utils` on Ubuntu, `httpd-tools` on RedHat) and `name:hash`
  entries in root-owned password files: one `fact(FileContents)` read per path,
  a verify-then-keep merge, and one `files.install`/`files.file` pair. The
  control-side-hashing role: `$apr1$` is pure standard-library `hashlib`
  (pinned against openssl vectors), so every fresh salt still converges — a
  rerun rewrites no line, and no request line ever renders the file's content.
- **[gitlab](gitlab.md)** — the dependency install (plus `gnupg2` and a gated
  cache refresh on the apt half, a plain `dnf.packages` on RedHat), the vendor
  repository run through its own `script.deb.sh`/`script.rpm.sh`, the
  optionally pinned `gitlab-ce` package, the tolerated bootstrap reconfigure,
  the optional self-signed certificate behind a `creates=` read, the rendered
  `/etc/gitlab/gitlab.rb` at root:root `0600`, and the `restart gitlab` command
  handler. The fact-gated role: three `fact(FileExists)` probes and three `act`
  barriers reproduce upstream's two `stat` registers and its `creates=` gate
  in-stream, so the wave count is the host's — eight waves on a fresh machine,
  four once converged — and the dry preview parks at the very first probe
  rather than planning the whole stream.
- **[php_mysql](php_mysql.md)** — the family's PHP MySQL extension package
  (`php<version>-mysql` via apt, `php-mysqlnd` via dnf with `enablerepo`
  carried as `enable_repos`) and the dependency role's `restart webserver` →
  `restart php-fpm` handler chain, run from the role's own checkpoint. The
  handler-carrying dependency: upstream ships **no** handlers — the play
  leaned on `geerlingguy.php` for them — so the two gates and the per-family
  daemon defaults live inside this role, and it cannot simply
  `yield from php(v)(host)` because the shipped `php` role is Ubuntu-only
  while this one's RedHat half must run too.
- **[php_pecl](php_pecl.md)** — the gated `php-pear` package install and one
  `yes '' \| pecl install <ext>` `act(Shell)` barrier per extension, the body
  reading the `already installed`/`install ok:` stdout markers to decide success
  and raising its own `CommandError` otherwise — with the example staging the
  build toolchain as a molecule-style pre-task. The shortest role in the PHP
  family: upstream ships no `handlers/main.yml`, so there is no checkpoint and no
  notification set — the request plus the extension acts are the whole stream,
  and the acts re-run on a converged host because `pecl` itself answers
  `already installed`.
- **[aws_inspector](aws_inspector.md)** — the AWS Inspector agent: the vendor
  installer fetched control-side into `/tmp`, run behind its `creates:` gate, the
  optional `awsagent.env` proxy fragment and its `restart awsagent` handler, and
  the unit's running and enabled state. The gate-plus-handler case: one
  `checkpoint` reads the notification the proxy task alone can raise, a
  `fact(FileExists)` closes the gate so a host that already has the init script
  emits no installer `act` at all, and the handler rides the service wave rather
  than opening a fifth one — four waves on a fresh host, three once converged, one
  under `role_test_mode`.
- **[logstash](logstash.md)** — on Ubuntu, the `apt-transport-https`/`gnupg2`
  dependencies, the Elasticsearch key downloaded into `trusted.gpg.d`, and the
  Elastic apt repository appended to `sources.list` with its change-gated
  refresh; on RedHat, the setup-RedHat twin — a `control` key fetch feeding
  `dnf.key` and the version-sectioned file from `dnf.repo`. Then the package
  (apt or dnf), the Debian-only adm-group user, the rendered beats/syslog/output
  and filter files with their metadata companions, the optional SSL key pair, the
  plugin `list`/`install` pair and the restart handler. The act-pair role: the
  plugin loop is two `act(Shell)` barriers whose `Result` is data, and a plugin
  install notifies the restart handler *synthetically* — an `act` leaves no
  report record, so the body unions the host's own name into the notified set
  (D7). Alpine is the family the upstream role never supported, and the guard
  says so.
- **[ssh_chroot_jail](ssh_chroot_jail.md)** — the jail's base directories and
  the packages its binary list needs: the nine `ssh_chroot_jail_dirs` entries
  plus, on Ubuntu, the profile's library directory the `libns` handler copies
  into, which upstream left to the `l2chroot` script's `mkdir -p` (D18), the four device nodes (one
  `fact(DirectoryEntries)` answers all four `creates:` gates, one `act(Shell)`
  `&&`-chain makes what is missing), the tmpfiles config and the `l2chroot`
  script, the 33 binary copies — their sources read through one `act(Shell)`
  `readlink -f` barrier, since the operation takes a file and five of the defaults
  are distro symlinks (D17) — the jailed group, the fenced `Match group` block
  and the accounts with their in-jail homes. The one-checkpoint, three-gate case:
  a single `checkpoint("jail tasks done")` report is read for the binary loop's
  three handlers, the config's restart, and each account's own skeleton `act` —
  and both templates render in plain Python, so no `templates` extra (D4).
  Upstream's live `vars/RedHat.yml` is migrated as a second family profile; the
  Alpine it never had a vars file for is dropped by the guard.
- **[dotfiles](dotfiles.md)** — clones the dotfiles repository into
  `~/Documents/dotfiles` and symlinks each name in `files` (`.zshrc`,
  `.gitignore`, `.inputrc`, `.vimrc`) into the home, with `force=` replacing
  anything that is not already the right link. The unprivileged role: one
  `fact(server.Home)` barrier closes the first wave, the `git.repo` clone and
  one `files.link` per name make the second, and no request ever needs root —
  the corpus's only fully unprivileged role, and byte-identical across both
  families.
- **[haproxy](haproxy.md)** — the one `haproxy` package (apt on Ubuntu, dnf on
  RedHat), the Debian `ENABLED=1` line gated on a `fact(FileExists)` read because
  `lineinfile` defaulted to `create: no`, the `haproxy -v` version probe as an
  `act` barrier feeding the bundled Jinja2 template, that template installed
  behind `haproxy -c` with its `0644` mode companion, the started and enabled
  unit, and one restart handler. Four waves on a fresh Ubuntu host and three once
  converged; RedHat is one shorter on both passes because it never takes the
  `/etc/default` read. The role that keeps `haproxy_template`, and so needs
  `reemote[templates]`.
- **[postfix](postfix.md)** — the one `postfix` package (apt on Ubuntu, dnf on
  RedHat), the two `main.cf` directives the play's `lineinfile` loop wrote, the
  unit started and enabled, and the single `restart postfix` handler behind one
  checkpoint. The minimal handler role: five requests, **two waves fresh and one
  converged, identically on both families**, and no `fact` or `act` barrier at all
  — the play read nothing between its three tasks. Each loop item becomes a
  `files.transform` carrying the module's real last-match-wins fixpoint, with a
  notifying `files.file` companion for the task's `mode: 0644` (D3), and the
  append-instead-of-uncomment behavior both distros' stock `main.cf` files cause
  is upstream's, not a porting artefact. Upstream's RedHat `inet_protocols:
  ipv4` was a CI `set_fact` rather than a role default (D8), and Alpine appears
  nowhere in the role, so the guard drops it.
- **[packer](packer.md)** — the `unzip` prerequisite with the CI provisioner's
  cache refresh folded into the same request, then the release zip extracted
  straight into `bin_path`: the control-side fetch (D4), the unprivileged `/tmp`
  spool, the elevated `unzip -o`. The two-request twin of `git`: **exactly one
  wave on every pass** — fresh, converged and dry alike, because nothing between
  the tasks reads remote state and a dry pass plans the whole wave rather than
  parking. Convergence lives inside the operations, and the `creates` gate
  short-circuits *before* the fetch, so a settled host issues no command at all
  and raising `version` does not upgrade an installed binary (D7); the task's
  `mode: 0755` is deliberately not carried, because `files.unarchive` renders it
  as a recursive `chmod` over a shared bin directory (D5). No checkpoint and no
  handler — Packer is a command you run, not a daemon — and no
  `reemote[templates]`.
- **[solr](solr.md)** — the `lsof`/`acl`/`sudo`/`curl` dependencies and the
  family's service-wrapper packages, the release tarball downloaded and
  extracted into the workspace, the upstream `install_solr_service.sh` run, the
  started/enabled service, the five `configure.yml` `lineinfile` edits folded
  into one `files.transform` (plus its mode companion), the on-target core loop
  behind a `curl` probe and one sleep-5 restart handler. The merged-gate role: a
  single `fact(FileExists)` on `bin/solr` gates the whole download/extract/
  script/cleanup branch — the `/root` workspace is unreadable to the login user,
  so that barrier is what lets a converged host emit neither fetch (D2) — and the
  handler is flushed *before* the core loop so the probe addresses the
  just-configured port (D8).
- **[containerd](containerd.md)** — the Docker CE repository's containerd
  package: the `python3-debian` dependency and the deb822 source with its
  URL-signed keyring on Ubuntu; the rpm key, the fetched `docker-ce.repo` text
  with its `[docker-ce-nightly]` toggle and `container-selinux` on RedHat; then
  the package, the unit, the `/etc/containerd` directory, and the
  `containerd config default` probe whose stdout becomes `config.toml` —
  optionally with the systemd cgroup driver switched on — through the one write
  that notifies `restart containerd`. The probe-fed role: an `act(Shell)` barrier
  reads the daemon's own defaults, a pure transform edits them in memory in place
  of upstream's staging copy and two `lineinfile` tasks (D8), and folding
  `get_url` + `ini_file` into one content-gated write fixes an idempotence defect
  upstream actually has (D5/D6). Four waves on a fresh Ubuntu host, six on
  RedHat, one fewer once converged on either.
- **[elasticsearch_curator](elasticsearch_curator.md)** — the distribution's pip
  package (`apt.packages` on Ubuntu, `dnf.packages` carrying the additive
  `--enablerepo=epel` on RedHat), then two `pip.packages` installs into the same
  interpreter: the version-pinned `elasticsearch-curator` spec with its
  `executable`/`extra_args`, and the role's `argparse` companion. The
  `fact(LinuxDistribution)` barrier reproduces the role's `when:` pair, so
  `python3-wheel` is requested only on Ubuntu 20.04, and `fact(server.Home)`
  expands `~/.curator` in the elevated account's home before the directory, the
  two rendered files and their `files.file` metadata companions land; one
  `crontab.crontab` per job closes the stream. The fixed-shape role: exactly three
  waves on either family and on every pass, because both reads sit ahead of
  requests that always exist and `cron_jobs` adds requests, not waves. Alpine is
  the family the upstream role never supported, and the guard says so.
- **[passenger](passenger.md)** — the Phusion signing key fetched control-side into
  its own `trusted.gpg.d` keyring, the vendor apt repository whose suite comes
  from the read release codename, `nginx` plus `libnginx-mod-http-passenger`, the
  module enable symlink, the rendered `nginx.conf` whose `worker_processes` is the
  host's own CPU count, one application vhost with its `sites-enabled` link, the
  gated default-site removal and `restart nginx`. The three-read template role: the
  `LinuxDistribution` barrier feeds both the repository line *and* which arm of the
  template renders — so a Debian host declared `Ubuntu` still gets Debian's file —
  a `control` barrier covers `apt.key`'s missing keyserver form, and the CPU
  barrier supplies a number no static inventory could know. Five waves fresh, four
  once converged, because the single checkpoint notifies nobody on a settled host.
- **[php_memcached](php_memcached.md)** — the family's PHP Memcached extension
  package (`php-memcached` via apt, `php-pecl-memcached` via dnf with
  `enablerepo` carried as `enable_repos`), RedHat's CodeReady Builder repository
  enabled ahead of it and the EPEL repository the example composes through
  [`repo_epel`](repo_epel.md), and the dependency role's `restart webserver` →
  `restart php-fpm` handler chain, run from the role's own checkpoint. The
  gated-command dependency role: upstream's `community.general.dnf_config_manager`
  is a state-checking module, so a `fact(dnf.DnfRepoList)` read decides whether
  the `dnf config-manager` `act` runs at all — five waves on a Rocky host whose
  CRB is off, three once it is on, and the enable notifies nothing because an
  action leaves no report record. Like `php_mysql` the role ships **no** handlers
  — the play leaned on `geerlingguy.php` for them — so the two gates and the
  per-family daemon defaults live inside this role, and it cannot simply
  `yield from php(v)(host)` because the shipped `php` role is Ubuntu-only while
  this one's RedHat half must run too.
- **[php_redis](php_redis.md)** — the family's PhpRedis extension package
  (`php-redis` via apt, `php-pecl-redis5` via dnf) and the dependency role's
  `restart webserver` → `restart php-fpm` handler chain, run from the role's own
  checkpoint. The symmetric dependency role: both families stream three waves on
  the installing pass and two once settled, because nothing sits ahead of the
  install — the repository scope rides *inside* the transaction as
  `--enablerepo=epel`, which is the literal upstream `defaults/main.yml` carries
  rather than the empty string its sibling php roles use, and `""` drops the flag
  exactly as `default(omit, true)` did. Upstream also has a build-from-source half
  behind a default-false flag; this migration implements the package path only and
  **rejects** `install_from_source: true` at variable resolution rather than
  quietly installing a package. Like `php_mysql` the role ships **no** handlers —
  the play leaned on `geerlingguy.php` for them — so the two gates and the
  per-family daemon defaults live inside this role, and it cannot simply
  `yield from php(v)(host)` because the shipped `php` role is Ubuntu-only while
  this one's RedHat half must run too.
- **[samba](samba.md)** — the Samba server packages (`samba` and `samba-common`
  via apt, the four-package list `samba`, `samba-client`, `samba-common`,
  `cifs-utils` via dnf) and the family's unit — `smbd` on Debian, `smb` on RedHat —
  started and enabled. The **barrier-free** role: one wave on both families, on the
  installing pass and the converged one, because nothing is read between the two
  tasks and `handlers/main.yml`'s `restart smb` is notified by no task upstream —
  so there is no checkpoint that could report it (D3). Upstream's third branch,
  `Suse`, is the one thing this migration cannot express at all: reemote's
  inventory has no such family and the corpus ships no zypper modules (D2).
- **[munin_node](munin_node.md)** — the munin-node monitoring agent: the family's
  package install (`apt`, or `dnf` carrying `enablerepo=epel` additively, the
  release repo itself composed by the example via `repo_epel`), the two
  rendered files — `/etc/munin/munin-node.conf` and
  `plugin-conf.d/zzz-ansible.conf`, the destination the task writes rather than the
  one the README documents — each with its `files.file` metadata companion, the
  extra plugins installed from a controller-side file or a URL fetched on the
  controller, one symlink per enabled plugin (`if_eth0` → the packaged `if_`), the
  started and enabled unit, and one restart handler. The loop role with no read at
  all: upstream's three plugin loops are requests in the *same* wave as the config
  writes — `files.link` never probes its target, so a plugin file and its symlink
  converge in one pass — and the only barrier is the checkpoint that closes that
  wave. Two waves on a fresh host, one once converged, on both families; the
  package and service names are deliberately absent from the notifying set, as
  upstream's `notify`-less tasks had them.
- **[nut_client](nut_client.md)** — the Network UPS Tools client: the one
  `nut-client` package (`apt`, or `dnf` — EPEL assumed, not enabled; the example
  composes [`repo_epel`](repo_epel.md) ahead of it), the
  `MONITOR <ups>@<server> 1 <username> <password> <type>` line written into the
  family's `upsmon.conf` (`/etc/nut` on Debian/Ubuntu, `/etc/ups` on EL) and
  `MODE=netclient` into its `nut.conf`, each a `files.transform` with the
  `files.file` companion for the `0640` the upstream task asserted, the unit
  started and enabled, and one restart handler. The asymmetric-notification
  role: upstream put a `notify` on `Change UPSMON configuration.` and on nothing
  else, so `notifying_names` names the `upsmon.conf` pair alone and a
  `MODE=none` → `MODE=netclient` change converges silently — six requests, one
  checkpoint and no read of remote state, hence two waves on a fresh host and one
  once converged, on both families. The companions carry the mode on their own:
  where a transform does write, its spool-and-install command already ends in
  `chmod 640`, so the paired `files.file` reports no change and only a
  content-free mode drift notifies through it.
- **[netplan](netplan.md)** — netplan YAML, applied under the upstream role's
  recovery block: the family's package transaction (`netplan.io`, or
  `epel-release` then the `netplan` RPM with `update=True`), the drop-in
  deep-merged and dumped control-side through the `reemote[templates]` YAML
  seam, the tunnel `net.ipv4.ip_forward` sysctl, and the `netplan generate` →
  `netplan apply` handler chain. The recovery role: because a request's
  `CommandError` escapes `run_waves` uncatchably, recovery mode runs the chain
  as `act(Shell, sudo=True)` barriers whose non-zero exit is data — a failure
  branches into the rescue deploy (restore the cloud-init backup, remove the
  failed file, re-apply, wait 120s) and then raises the upstream `fail` text —
  while `enable_recovery: false` collapses to the plain `checkpoint` + gated
  apply-request idiom. The rerun claims split accordingly: no-recovery fully
  converges; recovery re-runs only its backup/cleanup transients.
- **[go](go.md)** — the Go toolchain from Google's release tarball: the
  `/usr/local/go/bin/go version` probe as an `act` barrier, the gated removal of a
  stale tree, the checksum-pinned download staged under `download_dest` and
  unpacked into `/usr/local`, and the one unconditional `/etc/profile.d/go-path.sh`
  write. The probe-gated role: **exactly two waves on every pass** — fresh, stale
  and converged alike — because the barrier closes wave 0 and the other four tasks
  are chosen by the banner but all live in wave 1, which the driver applies in
  yield order (so the tarball really exists by the time `tar -xz` reads it).
  Idempotence lives wholly in that probe — the `unarchive` task has no `creates:`
  upstream, so a version bump *reinstalls* rather than upgrading in place (D6) —
  and `download_dest` keeps its meaning because the download and the extraction
  stay two requests rather than collapsing into one URL-sourced `files.unarchive`
  (D4). No checkpoint, no handler, no `reemote[templates]`, and byte-identical
  streams on both families: the guard at the body's opening `if` is the only place
  the family is read (D1).
- **[exim](exim.md)** — the Exim MTA: the family's own package and unit (`exim4`
  and `/etc/exim4/update-exim4.conf.conf` via apt, `exim` and
  `/etc/exim/exim.conf` via dnf, from EPEL), the two `dc_*` directives the role's
  `lineinfile` loop writes — **Debian only** — the optional `primary_hostname`
  line, and the `0644` both tasks asserted, then the started and enabled unit and
  one restart handler. The **family-divergent** role: upstream's
  `include_vars` plus `when: ansible_facts.os_family == 'Debian'` decide which
  requests exist at all, so a frozen `FAMILIES` table carries the package, unit,
  file *and directive list*, and the two `when:` clauses on `primary_hostname`
  become a plan-time emptiness test. That is why the stream is five requests and a
  restart wave on Ubuntu but two requests and **no handler wave** on a default
  RedHat host — the checkpoint still reports the changed install, but no
  notifying name moved (D5). Like `postfix` it reads nothing between its tasks: the
  one checkpoint is its only barrier, and `create: no` is answered by the install
  preceding the edits in the same wave (D7).
- **[backup](backup.md)** — the Rsync-and-Cron backup scheme: the `backup_user`
  home directory, the rendered `backup.sh` and `backup-exclude.txt` — each install
  paired with a `files.file` attribute companion, since Ansible's `template` also
  enforced owner and mode — the named cron entry, and an optional
  `/etc/ssh/ssh_known_hosts` line built by a pure `files.transform`. The
  **family-agnostic** role: upstream ships no `vars/<OS>.yml`, no
  `setup-<Family>.yml` and no package task at all, so an Ubuntu and a RedHat host
  emit the identical single wave, and it installs nothing — `rsync` and `cron` are
  the README's external requirements. `backup_mysql` is rejected at resolution
  (D7), and so is a `backup_user` that names a third user's crontab (D5).
- **[php_pgsql](php_pgsql.md)** — the family's PHP PostgreSQL extension package
  (`php8.3-pgsql` via apt, `php-pgsql` via dnf) and the dependency role's `restart
  webserver` → `restart php-fpm` handler chain, run from the role's own checkpoint.
  The versioned-literal dependency role: `vars/Debian.yml` is the only one in the
  PHP family whose default package name carries a PHP version *and* interpolates
  nothing, so `default_version_debian` moves only the carried FPM unit — the
  README's `php_pgsql_package` is the answer for a release whose PHP is older, and
  the suite pins both halves of that claim. Its `php_enablerepo` default is the
  empty string like `php_mysql`'s rather than `php_redis`'s literal `epel`, so the
  RedHat transaction ships with **no** `--enablerepo` flag until an operator asks
  for one; both families stream three waves on the installing pass and two once
  settled. Like `php_mysql` the role ships **no** handlers — the play leaned on
  `geerlingguy.php` for them — so the two gates and the per-family daemon defaults
  live inside this role, and it cannot simply `yield from php(v)(host)` because the
  shipped `php` role is Ubuntu-only while this one's RedHat half must run too.
- **[rustup](rustup.md)** — the Rust toolchain: the family's build-prerequisite
  packages (`vars/Debian.yml`'s `curl`/`gcc`/`make`/`acl`, `vars/RedHat.yml`'s
  without the `acl`) and the family's Rust packages through `apt` or `dnf` under
  one request name (the java/firewall precedent) — the `rustup` deb on Ubuntu,
  the AppStream `rust`/`cargo`/`rustfmt`/`clippy` set on RedHat, because no
  Enterprise Linux 9 repository ships a `rustup` RPM at all (D2, proven live with
  `dnf repoquery --enablerepo='*'`). Ubuntu carries no floor of its own in the
  role: the deb only ships from 24.04 noble onward, and since D4 pins the stream
  to one barrier the role reads no release — an older Ubuntu is the caller's gate
  (D8). Then — behind a
  `fact(FileExists, TOOLCHAIN_BINS[family])` barrier, `/usr/bin/rustup` on
  Ubuntu and `/usr/bin/cargo` on RedHat — the crate list through
  `cargo.packages`, and on Ubuntu only the default toolchain through
  `rustup.toolchains` (D7). The `ruby` D9
  shape: the barrier is not a play read but a *dry-safety* gate, because the
  toolchain and crate operations read the Rust state by invoking the very
  binaries the package wave installs — so they ride a wave planned only once
  that binary exists, and a dry pass parks at the barrier rather than probing a
  fresh host with a `rustup toolchain list` that would exit 127. `Ubuntu` and
  `RedHat` only, exactly upstream's vars files and CI matrix — Alpine has no
  upstream path at all, so parity excludes it — and the toolchains and crates
  land in the connecting user's home (no `rustup_user`), while the two package
  requests elevate.
- **[fail2ban](fail2ban.md)** — the `fail2ban` package (plus
  `fail2ban-firewalld` on RedHat, D10), the eleven base `ini_file` options the
  role's two `vars/main.yml` lists render into `fail2ban.local` and
  `jail.local` — plus the user lists and one `action.d/<action>.local` per
  action item — each file paired with a notifying `files.file` mode
  companion, the fact-gated `/var/log/auth.log` request, the started/enabled
  unit, and one restart handler. The asserted-variables role: upstream's
  ten-gate `assert.yml` playbook is entirely `Fail2banVars` — `Literal`
  enums, `bantime >= -1 and != 0` validators — so a bad value raises before
  the first connection (D8), and its `root@{{ ansible_facts['fqdn'] }}`
  sender default is the one inter-task read, a `fact(HostFqdn)` barrier that
  runs *only* while `sender` is unset and costs that host no wave
  otherwise (D2). Three fresh waves, two once converged; two and one with an
  explicit sender.
- **[logrotate](logrotate.md)** — the rotation package, the rendered
  `/etc/logrotate.conf`, one `/etc/logrotate.d/<name>` file per managed entry and
  the removal of the entries declared `absent`, the `logrotate.timer` unit's
  running and enabled state, and the `OnCalendar=hourly` timer drop-in. The
  **largest barrier-free** role in the corpus: eight tasks, two templates and no
  `handlers/main.yml` at all, so upstream reads nothing between its steps and the
  whole task list is a single request wave on every family — the package is
  present before the unit it starts, and every write precedes every removal (D4).
  Both templates are vendored and rendered control-side rather than routed through
  `logrotate.rule`, which types fifteen of `entry.j2`'s twenty-four keys and would
  silently drop the other nine (D3); `community.general.ini_file` becomes a
  `systemd.dropin`, which *does* chain the `daemon-reload` the Ansible task never
  ran (D6); and the role's 24 `assert.yml` gates fire as pydantic validators in
  `resolve_vars`, before the first connection (D2). The unit name is a frozen
  `SERVICE_BY_FAMILY` constant, not a variable — Ubuntu rotates by timer, RedHat
  and Alpine by cron, so on those two the wave stops after the configuration (D1).
- **[wireguard](wireguard.md)** — a `wg-quick` VPN interface: the family's
  package install (apt `wireguard` plus the obsolete `wireguard-dkms` removal, or
  dnf `wireguard-tools` with its stateless cache refresh) and the `wireguard`
  kernel module, the keypair generated and preserved **on the target**, the
  root-owned `/etc/wireguard/<iface>.conf` rendered from typed peers through the
  module's secret-free spool-and-insert path, the unit's running/enabled state,
  and the role's single handler with two arms — `wg syncconf` where the
  `wg --help` act barrier says the subcommand exists, a full interface restart
  where it does not. Peers are inventory data rather than Ansible's `hostvars`
  mesh: the role publishes each host's `WireguardOutputs.public_key` for a
  composing program to collect.

- **[caddy](caddy.md)** — the Caddy web server from its GitHub release archive:
  the `sha512`-pinned tarball fetched control-side and unpacked, the binary
  installed into `/usr/local/bin`, the service account and the three
  directories, the `Caddyfile` behind a `FileExists` gate, the Jinja2-rendered
  `caddy.service` unit, the started and enabled service, and **two** handlers —
  restart on the binary and unit, reload on the config — fanning out from one
  checkpoint, with the `getcap`/`setcap` pair as `act` barriers after the flush.
  The four-barrier role: `fact`, `act`, `control` and `checkpoint` all appear in
  one body, and a converged host queues neither handler.
- **[step_ca](step_ca.md)** — a Smallstep certificate authority: the download
  prerequisites, the `step` account, the `step`/`step-ca` archives verified
  against each repository's published `checksums.txt` through `control`
  barriers, the password file, the `STEPPATH` tree and its `.step` symlink, the
  one-time `step ca init`, the rendered unit and the started service behind one
  restart handler. The `control`-fed installer: `version: "latest"` costs one
  extra wave for the releases API, a converged host has no handler wave at all,
  and the dry pass parks at the very first fetch.
- **[tailscale](tailscale.md)** — a node onto a tailnet: the vendor repository
  (the apt tree keyed by the Ubuntu codename, the RPM tree by the enterprise-
  linux major), the client package, the `tailscaled` unit, the authenticated
  `tailscale up` connect, and the closing `TailscaleStatus` read that answers
  both the outputs and the "is connected" check — or, with `state: absent`, the
  mirror teardown. The mapping role: upstream's registered facts become
  `TailscaleOutputs`, the whois leg is scoped out, and the auth key never
  reaches a log line.
- **[systemd_networkd](systemd_networkd.md)** — systemd-networkd units: the
  family's packages, `/etc/systemd/network`, an optional `resolved.conf`, and
  every `.netdev`, `.link` and `.network` file the typed `netdevs`/`networks`
  variables describe, rendered control-side as plain Python so the role needs no
  `reemote[templates]`. The four-handler role: one `configure done` checkpoint
  fans out to the services-running wave and the gated networkd, udev and
  resolved restarts, and the container-gated `update-initramfs` step opens a
  wave of its own behind a `systemd-detect-virt --container` `act` barrier (D2).
- **[zfs](zfs.md)** — OpenZFS end to end: the repository and packages, the
  kernel module loaded and pinned in `modules-load.d`, the modprobe, default-zfs
  and IO-scheduler udev files, then the declared pools — create, import or
  property-manage — the volumes, filesystems, the eight units, the journald
  drop-in and the per-pool scrub and trim timers. The barrier-heavy role: the
  `ZfsPools` fact plus a `zpool import` probe drive the three-way pool path
  (D6/D8), the pool commands are `act` barriers with the property delta computed
  control-side, and the two shell handlers are a checkpoint-gated `act` deploy
  because `service_handler` cannot emit shell (D11).

## Running one

Every role ships a standalone runner in
[`examples/roles/`](https://github.com/kimjarvis/reemote/tree/main/examples/roles)
that drives it against `inventory.json` in the current working directory:

```bash
uv run python examples/roles/nfs.py
```

Each runner loads and validates the inventory, resolves the role's variables, and
then runs the deploy twice — a `dry=True` preview, then the apply — printing the
wave tree after each. A dry pass stops at the first barrier that needs a real
report, so a checkpoint parks the run exactly where the notification read belongs
(`run_waves` still connects: a `fact` barrier is a read, not a proposal). Running
the program a second time against a converged host is the honest preview: every
line reports no change, no handler is queued, and the handler wave disappears.

The inventory entry's `family` decides what happens. Each role's body opens with
the OS guard — `if host.family != "Ubuntu": return …` — so a host on another
family emits no requests, no barriers and no report lines at all rather than
failing on the first `apt` call. The `family` field is a declaration the role
trusts. Twenty-five roles read `fact(LinuxDistribution)` for their own reasons —
`apache`, `certbot`, `containerd`, `docker`, `elasticsearch_curator`, `fluentd`,
`java`, `ntp`, `passenger`, `php`, `php_memcached`, `php_mysql`, `php_pgsql`, `php_redis`,
`php_versions`, `postgresql`, `rabbitmq`, `redis`, `repo_epel`, `repo_remi`,
`solr`, `tailscale`, `varnish`, `zabbix_agent` and `zfs` — and `certbot`,
`containerd`, `docker`, `java`,
`ntp`, `postgresql`, `rabbitmq`, `repo_epel` and `repo_remi` treat that read as the check
that the machine matches the declaration, raising before any request is built
when it does not.

## Using a role inside your own deploy

A role is a component, not a program: it is a `Deploy` like any other, so a
parent embeds it with `yield from` and tags it with `scoped()` to say whose
requests were whose.

```python
from reemote import resolve_vars, run_waves, scoped
from reemote.roles import ApacheVars, PhpVars, apache, php


async def main(inventory):
    apache_vars = resolve_vars(ApacheVars, "apache", inventory)
    php_vars = resolve_vars(PhpVars, "php", inventory)
    versions: dict[str, str] = {}

    def site(host):
        apache_out = yield from scoped("apache", apache(apache_vars))(host)
        if not apache_out.version:   # apache's family guard skipped this host,
            return                   # so php does not stack on top of it
        versions[host.name] = apache_out.version
        yield from scoped("php", php(php_vars))(host)

    report, hosts = await run_waves(inventory, site)
    print(versions)
```

`scoped(label, deploy)` stamps `label` onto the front of every item's report path
— the wave tree then says which role emitted each line — while forwarding the
driver's `send()` values inward and the child's `return` outward, which is what
lets the parent capture `apache_out` with an ordinary assignment. Embedding a role
without it is legal but unlabeled; the older `compose` and `sub_deploy` helpers
sequence `OperationRequest`s only and raise `DeployRequestError` the moment a child
yields a barrier, so they cannot carry a role at all.

The worked example is
[`examples/roles/composing_roles.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/composing_roles.py),
which composes `apache` and `php` and consumes their outputs to drive the parent —
including the detail above, that a dry pass never publishes outputs because the
body parks on the first barrier before the capture line runs. The barrier and
`scoped` contract is [Stages](../stages.md); the variables channel — model
defaults, then the entry's role mapping, then call-site `overrides` — is
[Role variables](../rolevars.md#precedence).

## What every role guarantees

- **Typed variables, not `host.extra` spelunking.** Each `<Role>Vars` is a frozen
  pydantic model with bare field names, and a bad value raises in `resolve_vars`
  before any host is contacted.
- **Stable request names.** The `name=` on every request is the notification
  channel `changed_hosts` matches on, so a rename is a behaviour change; the
  handler factories in [Handlers](../handlers.md) generate theirs.
- **Transfers never elevate.** Root-owned config files go through the
  spool-and-install family — `files.install`, `files.transform`,
  `files.download` — with `sudo=True` on the request, and a `files.file` metadata
  companion where the Ansible template also owned `mode=`.
- **Two-pass convergence.** Every role's offline test runs `run_waves` twice on a
  `SimulatedHost` and pins both trees, so the second pass reporting no change is
  an assertion, not a hope.
- **Documented deviations.** Each page closes with what the role does *differently*
  from the Ansible version and what was scoped out — an opt-in
  build-from-source branch, a second OS family — so the gap is stated rather than
  discovered.

--->
