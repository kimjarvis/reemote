
Access proxmox

```bash
ssh root@192.168.0.20 
```


```bash
export IMAGES_PATH="/mnt/pve/nfs-data/images/" # defines the path where the images will be stored and change the path to it.

mkdir -p ${IMAGES_PATH}
cd ${IMAGES_PATH}
```


```bash
# Alma Linux 10 (1001) BC-24-11-00-01-11 192.168.0.111

wget -nc https://repo.almalinux.org/almalinux/10/cloud/x86_64_v2/images/AlmaLinux-10-GenericCloud-latest.x86_64_v2.qcow2

# Centos 9 (1002) BC-24-11-00-02-11 192.168.0.112

wget -nc https://cloud.centos.org/centos/9-stream/x86_64/images/CentOS-Stream-GenericCloud-9-latest.x86_64.qcow2

# Ubuntu 26.04 LTS Resolute Raccoon (1003) BC-24-11-00-03-11 192.168.0.113

wget -nc https://cloud-images.ubuntu.com/releases/26.04/release/ubuntu-26.04-server-cloudimg-amd64.img

# Ubuntu 24.04 LTS noble Numbat (1004) BC-24-11-00-04-11 192.168.0.114

wget -nc https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img

# Ubuntu 22.04 LTS Jammy Jellyfish (1005) BC-24-11-00-05-11 192.168.0.115

wget -nc https://cloud-images.ubuntu.com/jammy/current/jammy-server-cloudimg-amd64.img

# Alpine 3.25 (1006) BC-24-11-00-06-11 192.168.0.116

wget -nc https://dl-cdn.alpinelinux.org/alpine/v3.25/releases/cloud/alpine-3.25.0-x86_64-cloudinit-r0.qcow2

# Alpine 3.19 (1007) BC-24-11-00-07-11 192.168.0.117

wget -nc https://dl-cdn.alpinelinux.org/alpine/v3.19/releases/cloud/aws_alpine-3.19.9-x86_64-bios-cloudinit-r0.vhd
```

# Setup


```bash
export TEMPLATE_ID=1003
export VM_NAME="ubuntu26"
export VM_MAC="BC:24:11:00:01:13"
export VM_DISK_IMAGE="${IMAGES_PATH}/ubuntu-26.04-server-cloudimg-amd64.img"
```

```bash
export TEMPLATE_ID=1004
export VM_NAME="ubuntu24"
export VM_MAC="BC:24:11:00:01:14"
export VM_DISK_IMAGE="${IMAGES_PATH}/noble-server-cloudimg-amd64.img"
```

```bash
export TEMPLATE_ID=1005
export VM_NAME="ubuntu22"
export VM_MAC="BC:24:11:00:01:15"
export VM_DISK_IMAGE="${IMAGES_PATH}/jammy-server-cloudimg-amd64.img
```

Ubuntu host


```bash
export QEMU_CPU_MODEL="host" 
export VM_CPU_SOCKETS=1
export VM_CPU_CORES=2
export VM_MEMORY=8196
export VM_RESOURCE_POOL="reemote"

export CLOUD_INIT_USER="supervisor" 
export CLOUD_INIT_SSHKEY="/root/id_ed25519.pub"
export CLOUD_INIT_IP="dhcp"
export CLOUD_INIT_NAMESERVER="1.1.1.1"
export CLOUD_INIT_SEARCHDOMAIN="example.com" 


# Create VM. Change the cpu model 
qm create ${TEMPLATE_ID} --name ${VM_NAME} --cpu ${QEMU_CPU_MODEL} --sockets ${VM_CPU_SOCKETS} --cores ${VM_CPU_CORES} --memory ${VM_MEMORY} --numa 1 --net0 virtio,bridge=vmbr0 --ostype l26 --agent 1 --pool ${VM_RESOURCE_POOL} --scsihw virtio-scsi-single

# Import Disk
qm set ${TEMPLATE_ID} --scsi0 local-lvm:0,import-from=${VM_DISK_IMAGE}

# Add Cloud-Init CD-ROM drive. This enables the VM to receive customization instructions during boot.
qm set ${TEMPLATE_ID} --ide2 local-lvm:cloudinit --boot order=scsi0

# Cloud-init network-data
qm set ${TEMPLATE_ID} --ipconfig0 ip=${CLOUD_INIT_IP} --nameserver ${CLOUD_INIT_NAMESERVER} --searchdomain ${CLOUD_INIT_SEARCHDOMAIN}

# Create VM and set parameters using subshell cat to read the file contents
qm set ${TEMPLATE_ID} --ciuser ${CLOUD_INIT_USER} --sshkeys ${CLOUD_INIT_SSHKEY}

# Cloud-init regenerate ISO image, ensuring that the VM will properly initialize with the desired parameters.
qm cloudinit update ${TEMPLATE_ID}

qm set ${TEMPLATE_ID} --name "${VM_NAME}-Template"

qm template ${TEMPLATE_ID}
```

```bash
export VM_ID=$(pvesh get /cluster/nextid)
qm clone ${TEMPLATE_ID} ${VM_ID}  --name ${VM_NAME}
qm set ${VM_ID} --net0 virtio=${VM_MAC},bridge=vmbr0
qm resize ${VM_ID} scsi0 32G
qm start ${VM_ID}
```

