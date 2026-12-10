# Reemote 0.1.5

This is a large but minor release.  Existing applications using the library require no code changes.

## New modules

Thirty-two of the fifty-two namespaces under `reemote.modules` are new since release 0.1.4.

| Module | What it manages |
| --- | --- |
| [buildx](https://reemote.org/modules/buildx/) | Docker Buildx builders: availability, the builder listing, the active builder and cache disk usage, then builder creation and removal, `--builder` selection, cache pruning and `docker buildx build` runs. |
| [caddy](https://reemote.org/modules/caddy/) | Caddy web servers: the installed version, Caddyfile validation, service and enabled state, the Debian package, the validated configuration file and its systemd lifecycle. |
| [cargo](https://reemote.org/modules/cargo/) | Rust crates installed with `cargo install`: the installed set, the latest published versions and one `CARGO_HOME`'s config, then crate reconciles, git sources, feature/lockfile selection and cache cleanup. |
| [crontab](https://reemote.org/modules/crontab/) | Scheduled cron entries: per-user crontab tables and system files such as those under `/etc/cron.d`, each entry reconciled against the current table or file. |
| [crowdsec](https://reemote.org/modules/crowdsec/) | CrowdSec through `cscli`: version, decisions, bouncers, machines, Hub collections and Hub status, then adding and removing decisions, enrolling bouncers and machines, Hub upgrades and acquisition configuration. |
| [docker_compose_v2](https://reemote.org/modules/docker_compose_v2/) | Docker Compose stacks: project and service inventory, the rendered config and the Compose version, then `up -d` reconciles, overlay files, image pulls and builds, one-off `run --rm` commands and readiness waits. |
| [fail2ban](https://reemote.org/modules/fail2ban/) | Fail2ban jails, banned addresses and per-jail status, with idempotent runtime ban and unban and a configuration reload. |
| [fluent_bit](https://reemote.org/modules/fluent_bit/) | Fluent Bit version, configuration validity, compiled plugins and buffer statistics, plus the vendor-repository package install, classic pipeline configuration and includes and the systemd or OpenRC service. |
| [gem](https://reemote.org/modules/gem/) | RubyGems packages: installed gems and their remote versions, then reconciled installs, upgrades and removals system-wide or into the invoking user's gem directory. |
| [go](https://reemote.org/modules/go/) | Go binaries installed with `go install`: installed tools, the active toolchain version and target, `go env`, side-by-side SDKs, module metadata and embedded build info, then package installs and removals, cache cleanup and builds. |
| [incus](https://reemote.org/modules/incus/) | Incus instances, storage pools, networks and profiles, read as raw JSON facts and reconciled by `ensure_*` operations that never destroy unmanaged state. |
| [logrotate](https://reemote.org/modules/logrotate/) | The installed release, the stanzas parsed from `/etc/logrotate.conf` and every drop-in, and last-rotation timestamps; validated drop-in writes, a forced rotation and the `logrotate.timer` unit. |
| [lxc](https://reemote.org/modules/lxc/) | Classic liblxc containers — not LXD: the `lxc-ls` inventory, runtime info, available templates, effective and raw configuration, lifecycle, configuration reconciliation, `lxc.attach` and snapshots. |
| [netplan](https://reemote.org/modules/netplan/) | Ubuntu netplan: the merged configuration text, the renderer and drop-in listing, `0600` YAML drop-in writes validated with `netplan generate`, drop-in removal and a self-rolling-back apply. |
| [nftables](https://reemote.org/modules/nftables/) | Native nftables as structured JSON facts — tables, chains, rules and sets — with operations for each resource, set elements included, plus atomic whole-ruleset loading. |
| [npm](https://reemote.org/modules/npm/) | npm packages: installed top-level packages and pending updates globally or in one project, then reconciled installs, updates and removals with version pins. |
| [pam_u2f](https://reemote.org/modules/pam_u2f/) | pam-u2f installation, the global module options, centralized FIDO2/U2F credential mappings and per-service PAM rules. |
| [pip](https://reemote.org/modules/pip/) | Python packages installed with pip: the environment's frozen packages, then reconciled installs, upgrades, force-reinstalls, requirement files and removals, plus virtual-environment creation. |
| [pnpm](https://reemote.org/modules/pnpm/) | pnpm packages: installed top-level packages, lockfile-versus-`node_modules` drift, pending registry updates and the client version, then reconciled adds, updates, removals and project installs. |
| [podman](https://reemote.org/modules/podman/) | Podman inventory and resources: system info, containers, images, pods, networks and volumes, with container, image, volume and network management plus build, prune, compose and exec helpers. |
| [quadlet](https://reemote.org/modules/quadlet/) | Podman Quadlet source units (`.container`, `.volume`, `.network`, `.pod`, `.kube`, `.image`, `.build`), the systemd units the generator writes, lint results, directory ownership, user lingering and the generated services. |
| [ruff](https://reemote.org/modules/ruff/) | Ruff on a remote host: version and executable path, JSON diagnostics and formatting diffs, then installation, TOML configuration, autofix, formatting and a lint gate. |
| [rustup](https://reemote.org/modules/rustup/) | rustup toolchains: the default toolchain and the installed set, installed target triples and components, with operations that converge each of the three. |
| [step_ca](https://reemote.org/modules/step_ca/) | Smallstep `step-ca`: installed versions, initialization, configuration and certificate facts, then checksum-pinned binaries, the service account and directories, the one-time CA init, the hardened systemd service and provisioners. |
| [sysctl_d](https://reemote.org/modules/sysctl_d/) | `/etc/sysctl.d` itself: drop-in listing and parsing, live kernel values, whole-file and keyed edits, reloads and the pruning of unmanaged drop-ins. |
| [systemd_journald](https://reemote.org/modules/systemd_journald/) | systemd-journald effective configuration, storage mode, disk usage and verification status, then drop-in configuration, persistence, rotation, flushing and journal vacuuming. |
| [systemd_networkd](https://reemote.org/modules/systemd_networkd/) | systemd-networkd `.network`, `.netdev` and `.link` unit files, the manager configuration, `networkctl` link state and the reload that applies them. |
| [tailscale](https://reemote.org/modules/tailscale/) | Tailscale daemon and node state — addresses, peer count, preferences, status — then node configuration, authentication from a supplied key, connection state and IP forwarding. |
| [uv](https://reemote.org/modules/uv/) | Python tooling through `uv`: environments, install layout and version, `uv tool` projects, present and downloadable interpreters, then package reconciles, tool management and Python downloads. |
| [wireguard](https://reemote.org/modules/wireguard/) | WireGuard interfaces and peers as live facts, key-pair generation that preserves existing keys, root-owned `0600` wg-quick configuration, peer-only sync without a tunnel restart, and the service. |
| [zabbix](https://reemote.org/modules/zabbix/) | A Zabbix server over JSON-RPC from the **control node** rather than the target: host groups, monitored hosts and interfaces, and host macros. |
| [zfs](https://reemote.org/modules/zfs/) | ZFS pools, datasets, filesystems, snapshots and volumes read as facts, then managed datasets, snapshots, volumes, clones and their properties; pool layout stays out of scope. |

## Roles

Each of the seventy-one roles is a library module under `reemote.roles`.  Each row names the Ansible role the port migrated.

| Role | What it does | Adapted from Ansible role |
| --- | --- | --- |
| [apache](https://reemote.org/roles/apache/) | Installs and configures the Apache HTTP server with rendered virtual hosts. | [`geerlingguy.apache`](https://github.com/geerlingguy/ansible-role-apache) |
| [apache_php_fpm](https://reemote.org/roles/apache_php_fpm/) | Enables Apache's PHP-FPM support through the mod_proxy_fcgi symlinks. | [`geerlingguy.apache-php-fpm`](https://github.com/geerlingguy/ansible-role-apache-php-fpm) |
| [aws_inspector](https://reemote.org/roles/aws_inspector/) | Installs and manages the AWS Inspector agent. | [`geerlingguy.aws-inspector`](https://github.com/geerlingguy/ansible-role-aws-inspector) |
| [backup](https://reemote.org/roles/backup/) | Configures rsync backups and schedules them with cron. | [`geerlingguy.backup`](https://github.com/geerlingguy/ansible-role-backup) |
| [certbot](https://reemote.org/roles/certbot/) | Installs Certbot and configures certificates and automatic renewal. | [`geerlingguy.certbot`](https://github.com/geerlingguy/ansible-role-certbot) |
| [clamav](https://reemote.org/roles/clamav/) | Installs and configures the ClamAV antivirus scanner and freshclam. | [`geerlingguy.clamav`](https://github.com/geerlingguy/ansible-role-clamav) |
| [composer](https://reemote.org/roles/composer/) | Installs Composer, the PHP dependency manager, and its global packages. | [`geerlingguy.composer`](https://github.com/geerlingguy/ansible-role-composer) |
| [containerd](https://reemote.org/roles/containerd/) | Installs containerd from the Docker repository and configures it. | [`geerlingguy.containerd`](https://github.com/geerlingguy/ansible-role-containerd) |
| [daemonize](https://reemote.org/roles/daemonize/) | Builds and installs the `daemonize` utility from source. | [`geerlingguy.daemonize`](https://github.com/geerlingguy/ansible-role-daemonize) |
| [datadog](https://reemote.org/roles/datadog/) | Installs and configures the Datadog Agent and its checks. | [`datadog.datadog`](https://github.com/DataDog/ansible-datadog) |
| [docker](https://reemote.org/roles/docker/) | Installs and configures Docker CE from the official Docker repository. | [`geerlingguy.docker`](https://github.com/geerlingguy/ansible-role-docker) |
| [dotfiles](https://reemote.org/roles/dotfiles/) | Clones a dotfiles repository and symlinks configuration into the user's home. | [`geerlingguy.dotfiles`](https://github.com/geerlingguy/ansible-role-dotfiles) |
| [drush](https://reemote.org/roles/drush/) | Installs Drush, the Drupal command-line shell. | [`geerlingguy.drush`](https://github.com/geerlingguy/ansible-role-drush) |
| [elasticsearch](https://reemote.org/roles/elasticsearch/) | Installs and configures Elasticsearch from the Elastic repository. | [`geerlingguy.elasticsearch`](https://github.com/geerlingguy/ansible-role-elasticsearch) |
| [elasticsearch_curator](https://reemote.org/roles/elasticsearch_curator/) | Installs and configures Elasticsearch Curator, with one cron job per action. | [`geerlingguy.elasticsearch-curator`](https://github.com/geerlingguy/ansible-role-elasticsearch-curator) |
| [exim](https://reemote.org/roles/exim/) | Installs and configures the Exim mail transfer agent. | [`geerlingguy.exim`](https://github.com/geerlingguy/ansible-role-exim) |
| [firewall](https://reemote.org/roles/firewall/) | Configures an iptables firewall and its rules through a rendered script. | [`geerlingguy.firewall`](https://github.com/geerlingguy/ansible-role-firewall) |
| [fluentd](https://reemote.org/roles/fluentd/) | Installs and configures Fluentd through the td-agent package. | [`geerlingguy.fluentd`](https://github.com/geerlingguy/ansible-role-fluentd) |
| [git](https://reemote.org/roles/git/) | Installs Git from the operating system packages. | [`geerlingguy.git`](https://github.com/geerlingguy/ansible-role-git) |
| [github_users](https://reemote.org/roles/github_users/) | Manages Linux users and their authorized SSH keys from GitHub. | [`geerlingguy.github-users`](https://github.com/geerlingguy/ansible-role-github-users) |
| [gitlab](https://reemote.org/roles/gitlab/) | Installs and configures the GitLab CE omnibus package. | [`geerlingguy.gitlab`](https://github.com/geerlingguy/ansible-role-gitlab) |
| [glusterfs](https://reemote.org/roles/glusterfs/) | Installs GlusterFS and configures its storage service. | [`geerlingguy.glusterfs`](https://github.com/geerlingguy/ansible-role-glusterfs) |
| [go](https://reemote.org/roles/go/) | Installs the Go toolchain from a checksum-pinned release tarball. | [`geerlingguy.go`](https://github.com/geerlingguy/ansible-role-go) |
| [haproxy](https://reemote.org/roles/haproxy/) | Installs and configures the HAProxy load balancer. | [`geerlingguy.haproxy`](https://github.com/geerlingguy/ansible-role-haproxy) |
| [helm](https://reemote.org/roles/helm/) | Installs the Helm Kubernetes package manager. | [`geerlingguy.helm`](https://github.com/geerlingguy/ansible-role-helm) |
| [hosts](https://reemote.org/roles/hosts/) | Manages the hostname and the entries in the system hosts file. | [`ajsalminen/ansible-role-hosts`](https://github.com/ajsalminen/ansible-role-hosts) |
| [htpasswd](https://reemote.org/roles/htpasswd/) | Manages htpasswd entries for Apache HTTP authentication. | [`geerlingguy.htpasswd`](https://github.com/geerlingguy/ansible-role-htpasswd) |
| [java](https://reemote.org/roles/java/) | Installs OpenJDK and optionally configures Java environment variables. | [`geerlingguy.java`](https://github.com/geerlingguy/ansible-role-java) |
| [kibana](https://reemote.org/roles/kibana/) | Installs and configures Kibana from the Elastic repository. | [`geerlingguy.kibana`](https://github.com/geerlingguy/ansible-role-kibana) |
| [kubectl](https://reemote.org/roles/kubectl/) | Installs the kubectl Kubernetes command-line tool. | [`andrewrothstein.kubectl`](https://github.com/andrewrothstein/ansible-kubectl) |
| [kubernetes](https://reemote.org/roles/kubernetes/) | Installs and bootstraps a Kubernetes control plane or node. | [`geerlingguy.kubernetes`](https://github.com/geerlingguy/ansible-role-kubernetes) |
| [logstash](https://reemote.org/roles/logstash/) | Installs and configures the Logstash log pipeline. | [`geerlingguy.logstash`](https://github.com/geerlingguy/ansible-role-logstash) |
| [mailhog](https://reemote.org/roles/mailhog/) | Installs MailHog and its mhsendmail command for testing email. | [`geerlingguy.mailhog`](https://github.com/geerlingguy/ansible-role-mailhog) |
| [memcached](https://reemote.org/roles/memcached/) | Installs and configures the Memcached caching service. | [`geerlingguy.memcached`](https://github.com/geerlingguy/ansible-role-memcached) |
| [minio](https://reemote.org/roles/minio/) | Installs and runs MinIO object storage, with buckets and mirror units. | [`wezhai/minio`](https://github.com/wezhai/ansible-minio) |
| [munin_node](https://reemote.org/roles/munin_node/) | Installs and configures the Munin node monitoring agent. | [`geerlingguy.munin-node`](https://github.com/geerlingguy/ansible-role-munin-node) |
| [nfs](https://reemote.org/roles/nfs/) | Installs NFS server tools and configures the shared exports. | [`geerlingguy.nfs`](https://github.com/geerlingguy/ansible-role-nfs) |
| [nginx](https://reemote.org/roles/nginx/) | Installs and configures the nginx web server with virtual hosts. | [`geerlingguy.nginx`](https://github.com/geerlingguy/ansible-role-nginx) |
| [node_exporter](https://reemote.org/roles/node_exporter/) | Installs and runs the Prometheus node_exporter metrics agent. | [`geerlingguy.node_exporter`](https://github.com/geerlingguy/ansible-role-node_exporter) |
| [nodejs](https://reemote.org/roles/nodejs/) | Installs Node.js and npm from the NodeSource repository. | [`geerlingguy.nodejs`](https://github.com/geerlingguy/ansible-role-nodejs) |
| [ntp](https://reemote.org/roles/ntp/) | Installs and configures an NTP time synchronization daemon. | [`geerlingguy.ntp`](https://github.com/geerlingguy/ansible-role-ntp) |
| [nut_client](https://reemote.org/roles/nut_client/) | Installs and configures the Network UPS Tools client. | [`geerlingguy.nut_client`](https://github.com/geerlingguy/ansible-role-nut_client) |
| [packer](https://reemote.org/roles/packer/) | Installs Packer, HashiCorp's machine image builder. | [`geerlingguy.packer`](https://github.com/geerlingguy/ansible-role-packer) |
| [passenger](https://reemote.org/roles/passenger/) | Installs Phusion Passenger and configures it as an nginx module. | [`geerlingguy.passenger`](https://github.com/geerlingguy/ansible-role-passenger) |
| [php](https://reemote.org/roles/php/) | Installs and configures PHP, `php.ini` and FPM pools. | [`geerlingguy.php`](https://github.com/geerlingguy/ansible-role-php) |
| [php_memcached](https://reemote.org/roles/php_memcached/) | Installs the PHP Memcached extension. | [`geerlingguy.php-memcached`](https://github.com/geerlingguy/ansible-role-php-memcached) |
| [php_mysql](https://reemote.org/roles/php_mysql/) | Installs the PHP MySQL extension. | [`geerlingguy.php-mysql`](https://github.com/geerlingguy/ansible-role-php-mysql) |
| [php_pecl](https://reemote.org/roles/php_pecl/) | Installs PHP extensions through PECL. | [`geerlingguy.php-pecl`](https://github.com/geerlingguy/ansible-role-php-pecl) |
| [php_pgsql](https://reemote.org/roles/php_pgsql/) | Installs the PHP PostgreSQL extension. | [`geerlingguy.php-pgsql`](https://github.com/geerlingguy/ansible-role-php-pgsql) |
| [php_redis](https://reemote.org/roles/php_redis/) | Installs the PhpRedis extension for PHP. | [`geerlingguy.php-redis`](https://github.com/geerlingguy/ansible-role-php-redis) |
| [php_versions](https://reemote.org/roles/php_versions/) | Installs alternate PHP versions from the Sury repository. | [`geerlingguy.php-versions`](https://github.com/geerlingguy/ansible-role-php-versions) |
| [php_xdebug](https://reemote.org/roles/php_xdebug/) | Builds and enables the Xdebug PHP extension. | [`geerlingguy.php-xdebug`](https://github.com/geerlingguy/ansible-role-php-xdebug) |
| [pip](https://reemote.org/roles/pip/) | Installs pip and manages a Python package list. | [`geerlingguy.pip`](https://github.com/geerlingguy/ansible-role-pip) |
| [postfix](https://reemote.org/roles/postfix/) | Installs and configures the Postfix mail transfer agent. | [`geerlingguy.postfix`](https://github.com/geerlingguy/ansible-role-postfix) |
| [postgresql](https://reemote.org/roles/postgresql/) | Installs PostgreSQL and manages databases, users, privileges and configuration. | [`geerlingguy.postgresql`](https://github.com/geerlingguy/ansible-role-postgresql) |
| [rabbitmq](https://reemote.org/roles/rabbitmq/) | Installs RabbitMQ from the vendor repositories or the release RPM. | [`geerlingguy.rabbitmq`](https://github.com/geerlingguy/ansible-role-rabbitmq) |
| [redis](https://reemote.org/roles/redis/) | Installs and configures the Redis caching service. | [`geerlingguy.redis`](https://github.com/geerlingguy/ansible-role-redis) |
| [repo_epel](https://reemote.org/roles/repo_epel/) | Installs the EPEL repository on Enterprise Linux systems. | [`geerlingguy.repo-epel`](https://github.com/geerlingguy/ansible-role-repo-epel) |
| [repo_remi](https://reemote.org/roles/repo_remi/) | Installs Remi's RPM repository on Enterprise Linux systems. | [`geerlingguy.repo-remi`](https://github.com/geerlingguy/ansible-role-repo-remi) |
| [ruby](https://reemote.org/roles/ruby/) | Installs Ruby, RubyGems, Bundler and a gem list. | [`geerlingguy.ruby`](https://github.com/geerlingguy/ansible-role-ruby) |
| [rustup](https://reemote.org/roles/rustup/) | Installs the Rust toolchain from system packages and manages Cargo crates. | [`hurricanehrndz.rustup`](https://github.com/hurricanehrndz/ansible-rustup) |
| [samba](https://reemote.org/roles/samba/) | Installs and configures the Samba file server. | [`geerlingguy.samba`](https://github.com/geerlingguy/ansible-role-samba) |
| [security](https://reemote.org/roles/security/) | SSH, sudoers, Fail2ban and unattended-upgrades hardening. | [`geerlingguy.security`](https://github.com/geerlingguy/ansible-role-security) |
| [solr](https://reemote.org/roles/solr/) | Installs and configures Apache Solr from its release tarball. | [`geerlingguy.solr`](https://github.com/geerlingguy/ansible-role-solr) |
| [ssh_chroot_jail](https://reemote.org/roles/ssh_chroot_jail/) | Builds an OpenSSH chroot jail for a group of users. | [`geerlingguy.ssh-chroot-jail`](https://github.com/geerlingguy/ansible-role-ssh-chroot-jail) |
| [supervisor](https://reemote.org/roles/supervisor/) | Installs and configures the Supervisor process manager and its programs. | [`geerlingguy.supervisor`](https://github.com/geerlingguy/ansible-role-supervisor) |
| [swap](https://reemote.org/roles/swap/) | Creates, activates and removes a swap file. | [`geerlingguy.swap`](https://github.com/geerlingguy/ansible-role-swap) |
| [systemd](https://reemote.org/roles/systemd/) | Manages systemd units and drop-ins and their runtime state. | [`0x0I/systemd`](https://github.com/0x0I/ansible-role-systemd) |
| [users](https://reemote.org/roles/users/) | Manages accounts, groups, SSH keys and profile entries. | [`singleplatform-eng/ansible-users`](https://github.com/singleplatform-eng/ansible-users) |
| [varnish](https://reemote.org/roles/varnish/) | Installs and configures Varnish Cache from the vendor repository. | [`geerlingguy.varnish`](https://github.com/geerlingguy/ansible-role-varnish) |
| [zabbix_agent](https://reemote.org/roles/zabbix_agent/) | Installs and configures the Zabbix monitoring agent. | [`dj-wasabi/ansible-zabbix-agent`](https://github.com/dj-wasabi/ansible-zabbix-agent) |

The [roles catalogue](https://reemote.org/roles/) carries the rest of the detail each page records: the target OS family, the wave count on a fresh and a converged host, what the role hands back to a composing deploy, and whether it needs the `reemote[templates]` extra.


## Articles

These articles are also published to hashnode and dev.to.  

| Article | What it covers |
| --- | --- |
| [Configuration Management in Python](https://reemote.org/articles/linux/) | The general introduction: inventories, operations and facts, running commands, host and tag data, deploys, conditional operations, GitOps, secrets and convergence checks. |
| [Configuration management in Python, deploying a website](https://reemote.org/articles/website/) | The capstone tutorial: nginx as the shared base, static content that crosses as data, a Flask application and HTTPS with Certbot. |
| [Migrating Ansible roles to Python](https://reemote.org/articles/migrate/) | A step-by-step port of one published role — packages, a registered command result, file content, ports, templates, links, service state, loops, and `notify` turned into a handler. |
| [Using the Reemote Docker connector](https://reemote.org/articles/docker_connector/) | Deploys that target containers instead of servers: image identifiers versus existing containers, alternative images, and keeping an image identifier across one driver call. |
| [Configuring Alpine Linux with Python](https://reemote.org/articles/alpine/) | The Alpine baseline: `apk` packages, OpenRC services without systemd assumptions, BusyBox-era defaults, handlers, monitoring, failure handling and scheduled automation. |
| [Caddy websites with Python](https://reemote.org/articles/caddy/) | Installing Caddy, serving a first response and static files, reverse-proxying an application, adding HTTPS with a real domain, and validating the Caddyfile before reload. |
| [Manage Crontab on servers in Python](https://reemote.org/articles/crontab/) | Per-user crontabs and structured `/etc/cron.d` files: recurring jobs, cron nicknames, keyed and whole-file entries, inspection and scoped removal. |
| [Implement Wireguard and Crowdsec security for your servers in Python](https://reemote.org/articles/crowdsec/) | A WireGuard tunnel under a CrowdSec hub-and-spoke deployment: private LAPI, agent-only spokes, the ordered detection workflow, enforcement and the decision lifecycle. |
| [Managing DNF packages with Python](https://reemote.org/articles/dnf/) | The `dnf` module end to end: one package then a batch, deliberate version selection, package groups, repositories and exclusions, cache refresh versus `latest`, local RPMs and streams. |
| [Deploy applications with docker compose in Python](https://reemote.org/articles/docker_compose_v2/) | A Compose release: installing Docker first, the application file and environment overlay, staged files and protected interpolation values, build and reconcile, one-off commands, rollback and teardown. |
| [Fail2ban intrusion prevention for your servers in Python](https://reemote.org/articles/fail2ban/) | Jails, filters and bans: the SSH policy and management allowlist, validate-then-reload only changed hosts, filter testing without attacking your own session, and ban convergence. |
| [Managing files on servers with Python](https://reemote.org/articles/files/) | The `files` module: content writes, directories and permissions, local files that belong to your program, why protected files need a spool, links, block edits, local Jinja2 rendering and fact-based inspection. |
| [Managing firewalld with Python](https://reemote.org/articles/firewalld/) | Zones, services, ports, rich rules, ipsets, masquerade and forwarding across both the runtime and permanent scopes, with inspection of both and cleanup that removes only what the lab owns. |
| [How to install and configure Fluent Bit using Python](https://reemote.org/articles/fluent_bit/) | Installing from the vendor repository on Ubuntu and RedHat, CPU and JSON log pipelines, deliberate start, stop and restart, and buffer-statistics convergence proofs. |
| [Managing Incus with Python](https://reemote.org/articles/incus/) | Provisioning the Incus server rather than its guests: install and init, a storage pool, a private bridge network, a profile with limits and devices, and instance lifecycle. |
| [Managing iptables with Python](https://reemote.org/articles/iptables/) | Tables, chains and the first terminating verdict, the stateful baseline, source-restricted services, rate limiting and logging, NAT and forwarding as separate decisions, IPv6, saved snapshots and a validated rendered policy. |
| [Configure log rotation with Python](https://reemote.org/articles/logrotate/) | Rotation policy as Python: typed drop-ins, a fleet of rules from a table, whole-file ownership for untyped directives, the timer, forced rotation and last-rotation timestamps. |
| [Using Netplan with Python](https://reemote.org/articles/netplan/) | Ubuntu netplan drop-ins: one static IPv4 address, control-side rendering, two DHCP links on predictable terms, VLANs and a bridge, `netplan generate` validation and a self-reverting apply. |
| [Firewall handling using nftables in Python](https://reemote.org/articles/nftables/) | The stateful baseline, one rule per service, matching a named set instead of a rule per address, chain logging, whole-policy loading and live-ruleset read-back. |
| [How to use Python to set up two factor authentication](https://reemote.org/articles/pam_u2f/) | Hardware-key second factors: installing pam-u2f, the global options, publishing enrolled credentials, requiring a key for `sudo` and SSH, exempting service accounts and restarting sshd only on change. |
| [Managing Podman and Quadlet with Python](https://reemote.org/articles/podman/) | Rootless containers, a versioned image build, Quadlet units that hand the lifecycle to systemd, engine inspection and repeated-run cleanup. |
| [Manage Rust on servers with Python](https://reemote.org/articles/rust/) | The `rustup` role, toolchain extension through the `rustup` module, `cargo`-installed command-line crates, and compiling and running a Rust program on the host. |
| [Certification with Smallsteps step_ca in Python](https://reemote.org/articles/step_ca/) | A private ACME CA in a lab: pinned binaries and a service account, one-time initialization, the systemd service, provisioners for services and CI, inspection and teardown. |
| [How to Use Python to manage sysctl parameters](https://reemote.org/articles/sysctl/) | Live kernel parameters and their persistence: one setting, an ordered tuning profile, a hardening drop-in owned wholesale, keyed edits that do not own the file, staging and removal. |
| [Use systemd_networkd to manage network services in Python](https://reemote.org/articles/systemd_networkd/) | `.network`, `.netdev` and `.link` units, control-side rendering, a DHCP link on predictable terms, a bond with a VLAN and a bridge, and driving the running daemon. |
| [How to Use Tailscale and Wireguard to configure VPNs in Python](https://reemote.org/articles/tailscale/) | Both ends of the VPN spectrum: a raw WireGuard interface brought up from a `0600` config, and joining a tailnet from an auth key with an advertised subnet route. |
| [Managing Python on servers using Python](https://reemote.org/articles/uv/) | uv interpreters, environments, application packages and isolated CLI tools, read back through typed facts, with install, upgrade and removal as explicit choices. |

## Test environment

Coverage on real machines is recorded in the [example test matrix](https://reemote.org/matrix/): 1,079 files under [`examples/`](https://github.com/kimjarvis/reemote/tree/main/examples), swept across seven hosts running seven distribution releases — CentOS Stream 9, AlmaLinux 10.3, Alpine 3.22 and 3.25, and Ubuntu 22.04, 24.04 and 26.04.

The library ships with 12,603 pytests.

- Reemote documentation: <https://reemote.org/>
- Source: <https://github.com/kimjarvis/reemote/tree/main>
- Install: `pip install reemote` (Python 3.13+)
- License: EPL-2.0
- Discord: [https://discord.gg/de8MqzA3E](https://discord.gg/de8MqzA3E)
