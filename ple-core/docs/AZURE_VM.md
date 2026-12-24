# Running dev tasks on the Azure VM (owner: P1)

Our laptops can't run the dev tasks: each needs an x86_64 machine and 8–16 GB of memory. We use an **Azure for Students** VM ($100 credit, no card). These are the settings that actually worked on 14 Dec 2026.

| | |
|---|---|
| VM | `ple-runner`, `Standard_B4ms` (4 CPUs, 16 GB), 256 GB disk |
| Region | `indiasouthcentral`, resource group `ple-rg2` |
| Cost | about $0.17/hour while on. The disk costs a little even when the VM is off |

Student subscriptions allow only a few regions, and most VM sizes have a limit of 0. Azure's own auto-shutdown isn't available in this region, so we use `vm_run.py` instead.

## Every time

In Azure Cloud Shell (`>_` in the portal's top bar):

```bash
az vm start -g ple-rg2 -n ple-runner
az vm show -d -g ple-rg2 -n ple-runner --query publicIps -o tsv     # the IP can change after a stop
```

On your machine, then on the VM:

```bash
ssh -i ~/.ssh/ple_azure azureuser@<ip>
cd ~/ple && git switch main && git pull
nohup python3 ple-core/scripts/vm_run.py --max-hours 8 -- \
  python3 ple-core/scripts/check_entry.py ple-team-a --env-file ~/ple-local.env \
  --model-api <model> --eval wind-diaphragm-shear,lv-cable-sizing > ~/run.log 2>&1 &
tail -f ~/run.log            # Ctrl-C only stops watching; the run goes on
```

**The VM switches itself off when the run ends**, or after `--max-hours`. Results stay on the disk in `~/ple/runs/`: start the VM again to read them. For work without `vm_run.py`, stop the VM yourself:

```bash
az vm deallocate -g ple-rg2 -n ple-runner
```

`sudo shutdown` on the VM is not enough: Azure keeps billing until the VM is deallocated.

## Once: let the VM stop itself

`vm_run.py` needs this. The role covers only this one VM. In Cloud Shell:

```bash
az vm identity assign -g ple-rg2 -n ple-runner --role "Virtual Machine Contributor" \
  --scope $(az vm show -g ple-rg2 -n ple-runner --query id -o tsv)
```

Wait 5 minutes, then test on the VM with a command that does nothing. The VM should switch off:

```bash
python3 ~/ple/ple-core/scripts/vm_run.py -- true
```

## Give a teammate access

They run `ssh-keygen -t ed25519` and send you the **`.pub`** file only. In Cloud Shell:

```bash
az vm user update -g ple-rg2 -n ple-runner -u harshit --ssh-key-value "<their .pub line>"
```

Then on the VM: `sudo usermod -aG docker harshit`. Anyone in the `docker` group can read every file on the VM, including `~/ple-local.env`, so keep only keys there that the whole team may use. Two runs at once don't fit in 16 GB: agree on who runs when.

## Setting up a new VM

Create an Ubuntu 24.04 x86_64 VM, then run this on it and log in again:

```bash
curl -fsSL https://raw.githubusercontent.com/internhackproject/ple/main/ple-core/scripts/vm_setup.sh | bash
```
