# kubernetes — Kubernetes cluster node role

| | |
| --- | --- |
| Role | [`geerlingguy.kubernetes`](https://github.com/geerlingguy/ansible-role-kubernetes) |
| Module | [`reemote.roles.kubernetes`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/kubernetes.py) |
| Example | [`examples/roles/kubernetes.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/kubernetes.py) |
| Target | **Ubuntu, RedHat** — hosts in the `"Ubuntu"` and `"RedHat"` OS families; the Ansible role ships no Alpine branch, so the migration ships none either |
| Variables | the entry's `kubernetes` role mapping → `KubernetesVars`

<!---
| Waves | control plane **8 fresh / 6 converged** on Ubuntu; **10 / 8** on RedHat (the `control` key fetch and the checkpoint-gated makecache); node **4 / 3** |
| Outputs | `KubernetesOutputs(join_command, initialized)` — the join command a composing program binds onto its node hosts (D2) |
| Extra deps | **`reemote[templates]`** (jinja2 + pyyaml render `kubeadm-kubelet-config.yaml` through `to_nice_yaml`) |
| Offline test | [`tests/roles/test_kubernetes.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_kubernetes.py) |
| Factory | plain (non-`async`) — every read is a barrier inside the body |

`kubernetes` installs and bootstraps one Kubernetes cluster node: the
pkgs.k8s.io repository (Ubuntu: the dependency trio, a deb822 source whose
`Signed-By` URL `apt.sources_file` fetches control-side, and an apt version pin;
RedHat: a `control(files.fetch_url)` key fetch feeding `dnf.key` and `dnf.repo`,
then a makecache gated on the import's own change), the `kubernetes_packages`
quartet, `sysctl-setup.yml`'s kernel tuning (procps, `br_netfilter` loaded and
persisted, the two bridge sysctls) behind a `/.dockerenv` probe, the started and
enabled `kubelet` and its one `restart kubelet` handler — then, per host role,
the control plane (the rendered kubeadm config, the `admin.conf`-gated
`kubeadm init`, the `/root/.kube` symlink, the CNI apply retry loop, the
control-plane taint and the join-token read) or the node's `kubelet.conf`-gated
join.

It is the corpus's **composition role**: the Ansible play published the join
command across hosts with `set_fact` + `delegate_to`, and the per-host library
answer is an output — the control plane *returns* `KubernetesOutputs`, a node
*reads* its command from `join_command`. Every other read the play took between
tasks is a barrier inside the one deploy:

```python
yield from setup_repositories(hv, family)(host)     # wave 0 (+ control fetch first on RedHat)
# RedHat: repo checkpoint → gated dnf.makecache
probe = yield act(Shell, command="test -f /.dockerenv")     # the virtualization gate (D6)
info = yield fact(DefaultIpv4Address)                # the advertise address, if not overridden
yield from install(hv, family, probe["exit_status"] == 0)(host)
notified = changed_hosts(yield checkpoint("install done"), notifying_names(hv))
yield from handler(notified)(host)                   # restart kubelet, notified hosts only
initialized = yield fact(FileExists, path="/etc/kubernetes/admin.conf")
join_command = yield from control_plane(hv, advertise_address, initialized)(host)
return KubernetesOutputs(join_command, initialized)  # or the node's gated join act
```

## 1. What it is, and where it came from

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `include_tasks: setup-{{ ansible_os_family }}.yml` | the family branch inside `setup_repositories`, dispatched on the inventory `family` — no `LinuxDistribution` read | deviation (D1) |
| `apt: name={{ kubernetes_dep_packages }}` (Debian) | `apt.packages(packages=DEBIAN_DEPENDENCIES, sudo=True)` | covered |
| `apt_repository: repo={{ kubernetes_apt_repository }} … signed_by={{ … }}/Release.key` | `apt.sources_file(signed_by=URL, update_cache=True)` — the operation fetches the URL key control-side and installs it into a repo-named keyring | covered (D13) |
| `template: apt-preferences-kubernetes.j2` | `render_apt_preferences(version)` → `files.install` (byte-identical three-block pin) | covered |
| `yum_repository:` + `rpm_key:` (RedHat) | `control(files.fetch_url)` → `dnf.key(src=BytesIO, keyid=K8S_KEY_ID)` + `dnf.repo(…)` — the controller downloads what `rpm_key` fetched on the target, and the pinned short id makes the import converge | recipe (D14) |
| `yum: … enablerepo` makecache `when: rpm_key changed` | `checkpoint("repository setup done")` → `changed_hosts` gate → `dnf.makecache(repos=("kubernetes",))` | barrier (D14) |
| `package: name={{ item.name }} state={{ item.state }}` loop, `notify: restart kubelet` | one named `apt`/`dnf.packages` request per item, then `checkpoint("install done")` → `service_handler` | barrier (D3) |
| `package: name={{ procps_package }}` (gated on distribution) | `apt.packages(("procps",))` / `dnf.packages(("procps-ng",))` — the gate is statically true on both target families (D7) | covered |
| `modprobe: name=br_netfilter persistent=present` (gated on virtualization) | `files.install(/etc/modules-load.d/br_netfilter.conf)` + `server.modprobe` — reemote's modprobe owns only the runtime load | deviation (D5) |
| `ansible_virtualization_type == "docker"` gate | `yield act(Shell, "test -f /.dockerenv")` — no virtualization fact exists; the file is the gate's only practical trigger | barrier (D6) |
| `sysctl: name={{ item }} value=1` loop | two `sysctl.setting` requests (persist + runtime, the Ansible module's own defaults) | covered |
| `service: name=kubelet state=started enabled=yes` | `systemd.service(service="kubelet", running=True, enabled=True)` | covered |
| `stat: /etc/kubernetes/admin.conf` + `when` | `yield fact(FileExists, path=ADMIN_CONF)` — also closes the handler wave | barrier |
| `command: kubeadm init …` (two `when` variants) | one `kubeadm_init_command(v)` builder + one `act(Shell, sudo=True)`; a non-zero exit raises `CommandError` like the play-failing `command` task | barrier (D12) |
| `template: kubeadm-kubelet-config.j2` + `set_fact` of `ansible_default_ipv4.address` | `render_kubeadm_config(v, advertise_address)` fed by the `fact(DefaultIpv4Address)` barrier, installed via `files.install` | barrier + recipe (D8) |
| `file: ~/.kube state=directory` / `state=link mode=0644` | `files.directory("/root/.kube", mode="0755")` + `files.link` — elevation never changes `HOME`, so `~` anchors to root; the symlink `mode` is dropped (D10) | covered |
| `command: kubectl apply -f <manifest>` with `until`/`retries: 12`/`delay: 5`/`changed_when` | one `act(Shell, env={"KUBECONFIG": ADMIN_CONF})` whose shell-internal retry loop carries the budget, quoted onto an `sh -c` carrier; the result is data, so `changed_when` is lost (D4) | barrier |
| weave's `kubectl version \| base64` `register` + URL interpolation | a probe `act` whose stdout feeds the apply command built *inside* the wave | barrier |
| `command: kubectl taint nodes --all …` (`allow_pods_on_control_plane`) | a gated `act(Shell)`, skipped once `admin.conf` already existed | barrier |
| `command: kubeadm token create --print-join-command` + `set_fact` + `delegate_to` | an `act` barrier; the command is **returned** as `KubernetesOutputs.join_command`, and a node reads it from `KubernetesVars.join_command` | deviation (D2) |
| `shell: "{{ kubernetes_join_command }}" creates: /etc/kubernetes/kubelet.conf` (node) | `yield fact(FileExists, path=KUBELET_CONF)` gating a join `act` built from the variable + extra opts | barrier (D2) |
| `debug: msg="{{ … }}"` at verbosity 2 | dropped — the act result is in the report (D9) |
| `kubernetes_kubelet_extra_args` (deprecated upstream branch) | carried as an inert field, documented | deviation |

No library gap blocked either family or either mode, so none was filed: the two
`control`-side key fetches ride `apt.sources_file`'s own `signed_by` URL read and
`files.fetch_url`, the probe/apply/token commands are all `act(Shell)` barriers,
and `sysctl.setting` / `server.modprobe` / `systemd.service` already carry the
matching Ansible module semantics.

## 2. Install

```bash
pip install "reemote[templates]"     # or: uv add "reemote[templates]"
```

The kubeadm config is Jinja2-rendered control-side through the `to_nice_yaml`
filter (Ansible's own, reproduced on `yaml.safe_dump`), so the role needs the
`templates` extra; the import goes through `reemote.roles._render` *inside* the
render function, keeping `import reemote.roles` clean without it.

SSH access with sudo (every request carries `sudo=True`; transfers never
elevate — the config, pin and module-load file are spool-and-install). The
controller needs egress to `pkgs.k8s.io` for the two key fetches; the CNI
manifests are fetched *by `kubectl` on the host*, as upstream. Like the README,
the target needs a container runtime and the role never manages one —
`examples/roles/kubernetes.py` supplies it by composing the shipped `containerd`
role as the leading stage of the same deploy.

## 3. Variables

`KubernetesVars` is a frozen pydantic model (`extra="forbid"`) carrying every
`defaults/main.yml` key under its bare name; `resolve_vars(KubernetesVars,
"kubernetes", inventory)` binds the entry's `kubernetes` role mapping.

--->

::: reemote.roles.kubernetes
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - kubernetes

**Variables:**

### Role variables (`defaults/main.yml`)

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `packages` | `tuple[KubernetesPackage, …]` | kubelet / kubectl / kubeadm / kubernetes-cni, each `present`; a bare string coerces | `kubernetes_packages` |
| `version` | `str` | `1.37` — the minor release the repo URLs, the apt pin and `version_kubeadm` derive from | `kubernetes_version` |
| `version_rhel_package` | `str` | `1.37` — **inert** (no task reads it upstream) | `kubernetes_version_rhel_package` |
| `role` | `Literal["control_plane","node"]` | `control_plane` — this host's part in the cluster | `kubernetes_role` |
| `kubelet_extra_args` | `str` | `""` — **inert** (the branch is deprecated upstream) | `kubernetes_kubelet_extra_args` |
| `kubeadm_init_extra_opts` | `str` | `""` — appended to the init command | `kubernetes_kubeadm_init_extra_opts` |
| `join_command_extra_opts` | `str` | `""` — appended to the published join command and the node's join | `kubernetes_join_command_extra_opts` |
| `join_command` | `str` | `""` — **new** (D2); required on a `node` host, captured from a control plane's outputs | — |
| `allow_pods_on_control_plane` | `bool` | `true` — run the control-plane taint removal | `kubernetes_allow_pods_on_control_plane` |
| `pod_network` | `KubernetesPodNetwork` | `cni="flannel"`, `cidr="10.244.0.0/16"`; `cni` is a three-value `Literal` | `kubernetes_pod_network` |
| `kubeadm_kubelet_config_file_path` | `str` | `/etc/kubernetes/kubeadm-kubelet-config.yaml` | `kubernetes_kubeadm_kubelet_config_file_path` |
| `config_kubeadm_apiversion` | `str` | `v1beta4` — an API kubeadm added in 1.31; pin an older `version` with `v1beta3` | `kubernetes_config_kubeadm_apiversion` |
| `config_kubelet_apiversion` | `str` | `v1beta1` — correctly spelled field for the misspelled upstream default | `kubenetes_config_kubelet_apiversion` |
| `config_kubeproxy_apiversion` | `str` | `v1alpha1` | `kubernetes_config_kubeproxy_apiversion` |
| `config_kubelet_configuration` | `dict` | `{"cgroupDriver": "systemd"}` — reaches the renderer only | `kubernetes_config_kubelet_configuration` |
| `config_init_configuration` | `dict` | `{}` → the derived `localAPIEndpoint.advertiseAddress` block | `kubernetes_config_init_configuration` |
| `config_cluster_configuration` | `dict` | `{}` → the derived `networking.podSubnet` / `kubernetesVersion` block | `kubernetes_config_cluster_configuration` |
| `config_kube_proxy_configuration` | `dict` | `{}` | `kubernetes_config_kube_proxy_configuration` |
| `apiserver_advertise_address` | `str` | `""` → read the `DefaultIpv4Address` fact (control plane only) | `kubernetes_apiserver_advertise_address` |
| `version_kubeadm` | `str` | `""` → `stable-{version}` | `kubernetes_version_kubeadm` |
| `ignore_preflight_errors` | `str` | `all` — empty omits the flag (D12) | `kubernetes_ignore_preflight_errors` |
| `apt_release_channel` | `str` | `stable` | `kubernetes_apt_release_channel` |
| `apt_repository` | `str` | `""` → the derived pkgs.k8s.io deb URL | `kubernetes_apt_repository` |
| `yum_base_url` | `str` | `""` → the derived pkgs.k8s.io rpm URL | `kubernetes_yum_base_url` |
| `yum_gpg_key` | `str` | `""` → derived from the *version*, not the base URL (upstream's own default) | `kubernetes_yum_gpg_key` |
| `yum_gpg_check` | `bool` | `true` | `kubernetes_yum_gpg_check` |
| `yum_repo_gpg_check` | `bool` | `true` | `kubernetes_yum_repo_gpg_check` |
| `flannel_manifest_file` | `str` | the flannel `kube-flannel.yml` release URL | `kubernetes_flannel_manifest_file` |
| `calico_manifest_file` | `str` | the projectcalico `calico.yaml` manifest URL | `kubernetes_calico_manifest_file` |

<!---
Precedence is `model defaults < inventory role mapping < overrides`. Sequences
are `tuple`, never `list`; the free-form config blocks stay plain dicts because
they only ever reach the control-side renderer, never an `op()` argument.
Validation is fail-fast at `resolve_vars`: `role` and `pod_network.cni` are
`Literal` enums, `packages` items accept the role's bare-string shorthand via a
before-validator, and an unknown key raises `RoleVarsError` naming the valid
fields — before any host is contacted.

## 5. Run it

The role is library code; `examples/roles/kubernetes.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It
loads and validates `inventory.json`, resolves the variables (call-site
overrides pin `version: "1.30"` and its kubeadm API for this role and the
systemd cgroup driver for
the prerequisite), builds one per-host generator that composes the `containerd`
role ahead of the `kubernetes` factory, and drives it with `run_waves` — a
`dry=True` preview, then the real apply:

```python
from reemote import resolve_vars, run_waves, scoped, validate_inventory
from reemote.roles import ContainerdVars, KubernetesVars, containerd, kubernetes

KUBERNETES_OVERRIDES = {"version": "1.30", "config_kubeadm_apiversion": "v1beta3"}
CONTAINERD_OVERRIDES = {"config_cgroup_driver_systemd": True}

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(KubernetesVars, "kubernetes", inventory, overrides=KUBERNETES_OVERRIDES)
    containerd_vars = resolve_vars(ContainerdVars, "containerd", inventory, overrides=CONTAINERD_OVERRIDES)

    def deploy(host):
        yield from scoped("containerd", containerd(containerd_vars))(host)
        yield from scoped("kubernetes", kubernetes(vars_set))(host)

    report, _hosts = await run_waves(inventory, deploy, dry=True)    # parks at the first barrier
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)              # the real apply
    print(report.tree())
```

**Why the runtime belongs in the deploy.** Upstream's README names
`geerlingguy.containerd` (or docker) as a prerequisite, and the two roles'
defaults do not agree on their own: this role ships
`config_kubelet_configuration = {"cgroupDriver": "systemd"}`, while the
`containerd` role's `config_cgroup_driver_systemd` defaults to `False` and a
plain `containerd config default` renders `SystemdCgroup = false` — a kubelet
only starts against a containerd whose `/etc/containerd/config.toml` agrees. So
the example hands the prerequisite the one override the combination needs.
The composed stage publishes the Docker CE repository, installs `containerd.io`,
enables the unit and writes that config. Both
roles guard on the same two families, so the prerequisite needs no `when` and
the `alpine` entry still emits nothing.

**Why the version pin takes a second override.** `config_kubeadm_apiversion`
defaults to `v1beta4`, an API kubeadm added in release 1.31 (the config reference
lists v1.31 as the first version that can migrate v1beta3 to v1beta4). Pinning
`version: "1.30"` alone hands `kubeadm init` a config file it refuses before any
phase runs — `experimental API spec: "kubeadm.k8s.io/v1beta4" is not allowed`,
exit 1, and 1.30 has no `--allow-experimental-api` flag. So the example pairs
the pin with `config_kubeadm_apiversion: "v1beta3"`, the apiVersion that same
kubeadm prints from `kubeadm config print init-defaults`.

**This is a heavyweight, mutating role** — on a real host the apply pass runs
`kubeadm init` and mints a join token, so only run it against machines you
intend to turn into cluster members. The dry preview is safe and shallow: the
prerequisite opens with its `fact(LinuxDistribution)` read, so wave 0 is just
that barrier on every supported host (`barrier: LinuxDistribution → unknown
until run`) with no request planned and nothing applied — the kubernetes role's
own repository wave and `/.dockerenv` probe sit several stages later and are
never reached, and the `alpine` entry of the shipped inventory appears in no wave
at all. `main()`
maps the role's failure modes — `InventoryError`, the body's own `ValueError`s
(no default route and no `apiserver_advertise_address`; a node with no
`join_command`), and `CommandError` from a failed `kubeadm init`, CNI apply or
join — to a one-line stderr message and exit 1.

### 5.1 Composing this role

The control plane hands its freshly minted join command back as
`KubernetesOutputs.join_command`; a program binds that onto its node hosts'
`join_command` variable (or feeds the text straight from one pass into the
next), which is the per-host analogue of the play's `set_fact` +
`delegate_to` fan:

```python
def cluster(host):
    out = yield from scoped("kubernetes", kubernetes(control_vars))(host)
    # out.join_command → the node hosts' KubernetesVars.join_command
```

An off-family host still returns empty `KubernetesOutputs()` from the family
guard's early return — a composing role reads a return value, not a log.

## 6. What it does

The Ubuntu control-plane stream is eight barriers deep; a converged rerun drops
to six, and the wave count moves with the host because barriers are gated:

| Wave | Item | Why |
| --- | --- | --- |
| (RedHat) 0 | `yield control(files.fetch_url, gpgkey)` | the `rpm_key` module's URL download, done on the controller; closes an empty wave (the repo_epel shape) |
| 0 (1) | `setup_repositories`: deps + `apt.sources_file` + apt pin (Ubuntu), or `dnf.repo` + `dnf.key` (RedHat) — RedHat closes the stage with `checkpoint("repository setup done")` | the checkpoint reads the key import's change to gate the makecache (D14) |
| (RedHat) +1 | conditional `dnf.makecache(repos=("kubernetes",))` — then the `act(Shell, "test -f /.dockerenv")` probe closes the wave | only when the key import actually changed; the converged rerun skips the request entirely |
| +1 | `fact(DefaultIpv4Address)` (control plane, no override) | the advertise address the kubeadm config renders — closes an empty wave; a node host has no such barrier |
| +1 | `install`: the package quartet (one request each), procps, the gated `br_netfilter` pair and bridge sysctls, the started/enabled kubelet — closed by `checkpoint("install done")` | the checkpoint **is** the role's only `notify`; `notifying_names` enumerates exactly the package request names |
| +1 | `handler`: `service_handler(notified, ("kubelet",), action="restarted")` — then the `fact(FileExists, path=ADMIN_CONF)` barrier | the restart rides the notification set; the `stat` of `admin.conf` also closes the handler wave |
| +1 | config directory + rendered kubeadm config, then the gated `act` `kubeadm init` | runs only when `admin.conf` was missing; a non-zero exit raises `CommandError` (the play-failing `command`) |
| +1 | the kubeconfig directory + symlink, then the CNI `act` (Flannel/Calico apply, or weave's probe-then-apply — **two** acts) | the retry loop lives inside the shell (D4), on an `sh -c` carrier because the `KUBECONFIG` `env` prefix takes one simple command; the act result is data, never a report line |
| +1 | `act` taint removal (only with `allow_pods_on_control_plane` on a fresh init) | barrier-only wave |
| +1 | `act` join-token read | its stdout becomes `KubernetesOutputs.join_command` (D2) |

A node host takes the same setup/install/handler head, skips the address fact,
and ends with the `fact(FileExists, path=KUBELET_CONF)` gate and one join `act`
— four waves fresh, three once converged. A host outside
`"Ubuntu"`/`"RedHat"` returns before its first `yield`: no requests, no
barriers, no log lines.

## 7. Transcript

From `tests/roles/test_kubernetes.py::test_ubuntu_tree_snapshot`, against the
simulated Ubuntu control plane plus an Alpine host the role never touches
(fresh host, first pass — eight waves):

```text
(root)
  wave 0
    ubuntu: Ensure Kubernetes dependencies are installed [changed: 3 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install apt-transport-https ca-certificates python3-debian
    ubuntu: Add Kubernetes repository [changed: signing key from https://pkgs.k8s.io/core:/stable:/v1.37/deb//Release.key will be installed at "/etc/apt/keyrings/kubernetes.asc"; apt sources file "/etc/apt/sources.list.d/kubernetes.sources" missing or outdated, will be written; apt update]
        $ scp <deb822 sources> -> /tmp/reemote-apt-sources-file-ef7ba3acce27f19d/sources
        $ sudo sh -c 'mkdir -p /etc/apt/keyrings && cp … /etc/apt/keyrings/kubernetes.asc && chmod 0644 … && rm -rf …'
        $ scp <deb822 sources> -> /tmp/reemote-apt-sources-file-06f9a23b841f5e8e/sources
        $ sudo sh -c 'mkdir -p /etc/apt/sources.list.d && cp … /etc/apt/sources.list.d/kubernetes.sources && chmod 0644 … && rm -rf …'
        $ sudo apt-get update
    ubuntu: Add Kubernetes apt preferences file to pin a version [changed: content /etc/apt/preferences.d/kubernetes is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-0abc953b9b939fb2/content
        $ sudo sh -c 'mkdir -p /etc/apt/preferences.d && cp … /etc/apt/preferences.d/kubernetes && chown root:root … && chmod 644 … && rm -rf …'
    barrier: Check whether running inside docker → {'exit_status': 1, 'stdout': '', 'stderr': ''}
  wave 1
    barrier: DefaultIpv4Address → {'address': '192.0.2.10', 'interface': 'eth0', 'gateway': '192.0.2.1'}
  wave 2
    ubuntu: Install Kubernetes package kubelet [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get … install kubelet
    ubuntu: Install Kubernetes package kubectl [changed: 1 package(s) to install]
    ubuntu: Install Kubernetes package kubeadm [changed: 1 package(s) to install]
    ubuntu: Install Kubernetes package kubernetes-cni [changed: 1 package(s) to install]
    ubuntu: Ensure procps is installed [changed: 1 package(s) to install]
    ubuntu: Persist br_netfilter module load [changed: content /etc/modules-load.d/br_netfilter.conf is absent, will install]
    ubuntu: Ensure module br_netfilter is loaded [changed: module br_netfilter not loaded, will load]
        $ sudo modprobe -a br_netfilter
    ubuntu: Let iptables see bridged traffic (net.bridge.bridge-nf-call-iptables) [changed: … will apply; /etc/sysctl.conf missing or differs …, will write]
        $ sudo sysctl -w net.bridge.bridge-nf-call-iptables=1
        $ sudo sysctl -p /etc/sysctl.conf
    ubuntu: Let iptables see bridged traffic (net.bridge.bridge-nf-call-ip6tables) [changed: … ]
    ubuntu: Ensure kubelet is started and enabled at boot [changed: kubelet.service not running (None), will start; kubelet.service not enabled, will enable]
        $ sudo systemctl start kubelet.service
        $ sudo systemctl enable kubelet.service
    barrier: install done → 1 host notified
  wave 3
    ubuntu: Restart kubelet (handler) [changed: kubelet.service already running; kubelet.service will restart]
        $ sudo systemctl restart kubelet.service
    barrier: FileExists → False
  wave 4
    ubuntu: Create the directory for the kubernetes_config_file [changed: /etc/kubernetes missing, will create]
        $ sudo mkdir -p /etc/kubernetes
    ubuntu: Deploy the config-file for kubeadm and kubelet [changed: content /etc/kubernetes/kubeadm-kubelet-config.yaml is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-720bb888a9505b49/content
        $ sudo sh -c 'mkdir -p /etc/kubernetes && cp … /etc/kubernetes/kubeadm-kubelet-config.yaml && … '
    barrier: Initialize Kubernetes control plane with kubeadm init → {'exit_status': 0, 'stdout': 'Your Kubernetes control-plane has initialized\n', 'stderr': ''}
  wave 5
    ubuntu: Ensure .kube directory exists [changed: /root/.kube missing, will create]
        $ sudo mkdir -p /root/.kube
        $ sudo chmod 755 /root/.kube
    ubuntu: Symlink the kubectl admin.conf to ~/.kube/config [changed: /root/.kube/config missing, will create]
        $ sudo ln -s /etc/kubernetes/admin.conf /root/.kube/config
    barrier: Configure Flannel networking → {'exit_status': 0, 'stdout': 'namespace/kube-flannel created\n', 'stderr': ''}
  wave 6
    barrier: Allow pods on control plane → {'exit_status': 0, 'stdout': 'node/ubuntu untainted\n', 'stderr': ''}
  wave 7
    barrier: Get the kubeadm join command from the Kubernetes control plane → {'exit_status': 0, 'stdout': 'kubeadm join 192.0.2.10:6443 --token 1qz2w3.abcdefghijklmn --discovery-token-ca-cert-hash sha256:0f0f0f0f0f0f0f0f\n', 'stderr': ''}
```

(The `…` ellipses shorten only the repeated spool paths inside long `sh -c`
lines; the test pins them verbatim, content-addressed hashes included. The
`[changed: …]` entries of the package/sysctl requests carry their real command
lines; a few are elided here for width.)

The rerun — six waves, every entry quiet, no init, no taint, no handler. The
`admin.conf` fact now answers `True`, so both gated acts stay off; the CNI
re-apply and the join-token read still run (upstream re-ran them every play
too), and they are *results*, not report lines:

```text
(root)
  wave 0
    ubuntu: Ensure Kubernetes dependencies are installed [no change: all packages present]
    ubuntu: Add Kubernetes repository [no change: apt sources file "/etc/apt/sources.list.d/kubernetes.sources" is already configured]
    ubuntu: Add Kubernetes apt preferences file to pin a version [no change: content already up to date (/etc/apt/preferences.d/kubernetes)]
    barrier: Check whether running inside docker → {'exit_status': 1, 'stdout': '', 'stderr': ''}
  wave 1
    barrier: DefaultIpv4Address → {'address': '192.0.2.10', 'interface': 'eth0', 'gateway': '192.0.2.1'}
  wave 2
    ubuntu: Install Kubernetes package kubelet [no change: all packages present]
    ubuntu: Install Kubernetes package kubectl [no change: all packages present]
    ubuntu: Install Kubernetes package kubeadm [no change: all packages present]
    ubuntu: Install Kubernetes package kubernetes-cni [no change: all packages present]
    ubuntu: Ensure procps is installed [no change: all packages present]
    ubuntu: Persist br_netfilter module load [no change: content already up to date (/etc/modules-load.d/br_netfilter.conf)]
    ubuntu: Ensure module br_netfilter is loaded [no change: module br_netfilter is loaded]
    ubuntu: Let iptables see bridged traffic (net.bridge.bridge-nf-call-iptables) [no change: … already set to 1 at runtime; /etc/sysctl.conf already up to date …]
    ubuntu: Let iptables see bridged traffic (net.bridge.bridge-nf-call-ip6tables) [no change: … ]
    ubuntu: Ensure kubelet is started and enabled at boot [no change: kubelet.service already running; kubelet.service already enabled]
    barrier: install done → 0 hosts notified
  wave 3
    barrier: FileExists → True
  wave 4
    ubuntu: Create the directory for the kubernetes_config_file [no change: directory /etc/kubernetes already exists]
    ubuntu: Deploy the config-file for kubeadm and kubelet [no change: content already up to date (/etc/kubernetes/kubeadm-kubelet-config.yaml)]
    ubuntu: Ensure .kube directory exists [no change: directory /root/.kube already exists]
    ubuntu: Symlink the kubectl admin.conf to ~/.kube/config [no change: link /root/.kube/config already exists]
    barrier: Configure Flannel networking → {'exit_status': 0, 'stdout': 'namespace/kube-flannel created\n', 'stderr': ''}
  wave 5
    barrier: Get the kubeadm join command from the Kubernetes control plane → {'exit_status': 0, 'stdout': 'kubeadm join 192.0.2.10:6443 --token 1qz2w3.abcdefghijklmn --discovery-token-ca-cert-hash sha256:0f0f0f0f0f0f0f0f\n', 'stderr': ''}
```

The RedHat head, from `test_redhat_tree_snapshot` — the control fetch printing
the raw armored key (an empty wave 0), the repo pair, and the makecache wave
the checkpoint's change read gates:

```text
(root)
  wave 0
    barrier: fetch_url → -----BEGIN PGP PUBLIC KEY BLOCK-----
kubernetes-canned-armored-key
-----END PGP PUBLIC KEY BLOCK-----

  wave 1
    rocky1: Ensure Kubernetes repository exists [changed: repo file /etc/yum.repos.d/kubernetes.repo missing or differs from the desired content]
    rocky1: Add Kubernetes GPG keys  [changed: import GPG key from <stream>]
    barrier: repository setup done → 1 host notified
  wave 2
    rocky1: Make cache if Kubernetes GPG key changed [changed: dnf makecache (kubernetes)]
        $ sudo dnf -y makecache '--disablerepo=*' --enablerepo=kubernetes
    barrier: Check whether running inside docker → {'exit_status': 1, 'stdout': '', 'stderr': ''}
```

From wave 3 the stream is the Ubuntu one shifted by two (the fetch and the
gated makecache), ten waves fresh. On the rerun the makecache gate is cold —
`GPG key 9a296436 already in the rpm keyring` — and the stream collapses to
eight waves.

The node branch, from `test_node_tree_snapshot`: the same install/checkpoint
head, then the `creates=` gate and one join act — no advertise-address fact:

```text
  wave 2
    ubuntu: Restart kubelet (handler) [changed: kubelet.service already running; kubelet.service will restart]
        $ sudo systemctl restart kubelet.service
    barrier: FileExists → False
  wave 3
    barrier: Join node to Kubernetes control plane → {'exit_status': 0, 'stdout': 'This node has joined the cluster\n', 'stderr': ''}
```

A rerun with `/etc/kubernetes/kubelet.conf` present ends at wave 2 — the join
`act` is never yielded.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | A host outside `"Ubuntu"`/`"RedHat"` emits **nothing at all**; the inventory family `"Ubuntu"` stands in for the role's `Debian` *OS family* | the family guard is the body's opening `if`, and `include_vars`' OS dispatch becomes frozen constants. The role ships no Alpine branch, so the migration ships none — that is the family audit's answer, not a dropped feature |
| D2 | The play's cross-host `set_fact`/`delegate_to` join-command fan becomes an **output in, a variable out**: `KubernetesOutputs.join_command` publishes, `KubernetesVars.join_command` consumes | a per-host library deploy has no play scope to delegate into; the binding is the *program's* job (design doc §10.4), and a node with no command fails fast with a message saying so |
| D3 | `restart kubelet` runs right after the install wave, not at play end | a checkpoint must immediately follow the stage it reports on, so the notification is read before the control-plane stage begins — and restarting kubelet before `kubeadm init` is harmless (init starts it again) |
| D4 | The CNI `until`/`retries: 12`/`delay: 5` loop becomes one **shell-internal retry loop** per act, quoted onto an `sh -c` carrier, and `changed_when` is lost | an act result is data, not a request, so it never enters an apply report to be marked changed — the retry semantics stay, the report entry cannot. The carrier is needed because `env K=V` (D8) execs one simple command: a bare `env KUBECONFIG=… for attempt in …` is a shell syntax error |
| D5 | `modprobe persistent: present` becomes a `files.install` of the same line to a module-named file plus `server.modprobe` | reemote's modprobe owns only the runtime load; the persistence file is a plain content-managed file (and gets its own, better-named path) |
| D6 | `ansible_virtualization_type == "docker"` becomes an `act` of `test -f /.dockerenv` | reemote ships no virtualization fact, and the file is the gate's only practical trigger on the target families; the probe runs every pass, like a gathered fact would |
| D7 | The procps gate (`distribution != 'Debian' or major < 10`) is **statically true**, so no `LinuxDistribution` barrier exists | both target families report `Ubuntu`/`RedHat` as their distribution — the gate can only fire on a real `Debian`, which is out of scope |
| D8 | `~/.kube` anchors to `/root/.kube`; every `kubectl` act carries `KUBECONFIG=/etc/kubernetes/admin.conf` | reemote's elevation never changes `HOME`, so the role's `~` and the root kubeconfig default both become explicit |
| D9 | The verbosity-2 `debug` of the init stdout is dropped | the act result is already in the report, and reemote has no verbosity-gated control-side print |
| D10 | No `mode` on the `~/.kube/config` symlink | `files.link` owns no mode — a symlink's mode is always `0777` and meaningless (the apache D4, verbatim) |
| D11 | `state: latest` always reports a change on RedHat | dnf has no upgradable fact yet; `apt.packages(latest=True)` is fact-gated. The default `present` converges on both families |
| D12 | The two `kubeadm init` tasks collapse into **one command builder** | an empty `ignore_preflight_errors` omits the flag — Ansible's `is defined` gate becomes a truthiness gate, since a typed field is always defined |
| D13 | The separate gated `apt: update_cache` task folds into `apt.sources_file(update_cache=True)` | the same gate (refresh only on a real sources change), one request instead of a `when`-chained pair |
| D14 | RedHat's `makecache` is gated on a dedicated `checkpoint("repository setup done")` | the role gated it on the `rpm_key` task's change; the checkpoint reads exactly the `"Add Kubernetes GPG keys"` request's change, and `dnf.key`'s pinned keyid (`9a296436`) is what makes that change converge |
| — | `kubelet_extra_args` and `version_rhel_package` are carried but **inert** | the first's `kubelet-setup.yml` branch is deprecated upstream, the second is read by no task; documented rather than silently dropped |
| — | `kubenetes_config_kubelet_apiversion`'s upstream typo becomes the correctly spelled `config_kubelet_apiversion` field | the typo survives only where it must — inside the reproduced template's context names |

## 9. Scoped out

* **Alpine.** The upstream role ships no Alpine setup file, no Alpine vars and
  no Alpine CI — the family audit's conclusion is the guard: an Alpine host is
  skipped, not failed.
* **Plain Debian.** `setup-Debian.yml` is fully migrated and a real Debian host
  would take it, but the agreed target-family declaration uses `"Ubuntu"`; D1
  documents the stand-in rather than pretending a separate branch exists.
* **The deprecated kubelet-args drop-in.** `kubernetes_kubelet_extra_args`
  writes a `10-kubeadm-args.conf`-style fragment upstream; the branch is
  deprecated in the role itself and is not migrated (the field stays, inert).
* **Container runtime.** The README names `containerd` (or docker) as a
  prerequisite; installing/configuring the runtime is the `docker` role's or a
  parent program's job, not this role's — and `examples/roles/kubernetes.py` is
  that parent program, composing the shipped [`containerd`](containerd.md) role
  with the systemd cgroup driver the rendered kubelet config expects.
* **HA clusters, external etcd, join orchestration.** The role bootstraps one
  node per run and publishes one join command; multi-control-plane stacking,
  token TTL management and the joining order of many workers belong to the
  composing program (D2's contract).
* **`state: latest` convergence on RedHat.** See D11 — until an upgradable
  fact exists, the upgrade request reports a change every pass.

--->
