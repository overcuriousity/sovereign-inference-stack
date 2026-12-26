# System tuning of the GPU host

Everything below the inference software. The files live under `etc/` and are installed by `scripts/install-system.sh`.

## Kernel and driver

| Setting | Value | Why |
|---|---|---|
| Kernel | Ubuntu HWE 7.0.0-44 | current amdgpu/KFD for RDNA2 |
| amdgpu driver | in-tree (no DKMS) | ROCm 10.2 user space works with the in-tree KFD |
| `amdgpu.num_kcq` | **2** (`etc/modprobe.d/amdgpu-kcq.conf`) | gives ROCm 14 instead of 8 HW compute queues (see below) |
| `amdgpu.sched_policy` | 0 (HWS, default), **leave it** | 2 (no HWS) causes page faults; 1 (no oversubscription) refuses processes too early |
| `amdgpu.hws_max_conc_proc` | default (number of KFD VMIDs) | not the limiting factor |
| GFXOFF / runtime PM | default (**on**) | idle power budget: 5 W idle. Do not disable GFXOFF or pin clocks |
| Power profile | `BOOTUP_DEFAULT`, `power_dpm_force_performance_level=auto` | COMPUTE profile not needed; clocks ramp to 2440 MHz under load |
| Kernel command line | stock (nothing added) | all amdgpu options live in modprobe.d |

### Hardware compute queues: the 14-queue budget

gfx1030 has 1 compute micro-engine used for queues, with 4 pipes × 4 queues = 16 hardware queue slots (HQDs).

- **Before:** the amdgpu kernel driver claims `num_kcq` of them for its own kernel compute rings (default 8). That left KFD/ROCm only 8 (`num_cp_queues 8` in `/sys/class/kfd/kfd/topology/nodes/1/properties`).
- **Per process:** every llama.cpp process holds **2** compute queues even with `GPU_MAX_HW_QUEUES=1`. HIP opens 1, and the ROCr runtime adds its own internal queue for blit and copy kernels. HIP's debug log (`AMD_LOG_LEVEL=4`) shows only 1 hardware queue on the HIP side. Neither `GPU_ENABLE_COOP_GROUPS=0`, `GPU_USE_DEVICE_QUEUE=0` nor `HSA_MAX_QUEUES=1` removes the second.
- **The failure:** with 4 GPU processes (8 queues), the hardware scheduler stops coping. The GPU sits at 89–91% busy, full clocks and 45 W with no request in flight, and the **oldest** process's queue stops being served. Requests to it hang until another GPU process exits. That's why the first hang "resolved itself" when llama-swap evicted the main model.
- **The fix:** `num_kcq=2` leaves 14 queues for ROCm, which is enough for 7 processes. The llama-swap capacity pool allows `gpu: 6`. The kernel's own compute rings are practically unused on a headless ROCm box: KFD submits directly, and buffer moves use SDMA.
- **Verification after the fix:** the previously deterministic starvation test passed 3/3 rounds (decision model 57–110 ms), and the GPU returned to 0% busy and 5 W within 2 s.

Check: `cat /sys/module/amdgpu/parameters/num_kcq` → `2`; `grep num_cp_queues /sys/class/kfd/kfd/topology/nodes/1/properties` → `14`.
Rollback: delete the file, run `update-initramfs -u` and reboot.

## ROCm

- **Packages:** ROCm **10.2** from `https://stable.repo.amd.com/rocm/core/packages/ubuntu2404/` (`/etc/apt/sources.list.d/amdrocm-stable.sources`, key `/etc/apt/keyrings/amdrocm.gpg`). `scripts/install-packages.sh` sets this up. Four packages pull in the rest: `amdrocm-core-dev10.2-gfx1030`, `amdrocm-blas10.2-gfx1030`, `amdrocm-blas-dev10.2`, `amdrocm-amdsmi10.2` (all 10.2.0-2, 9 GB).
- **Location:** installed in a real directory `/opt/rocm/core-10.2`, with `core` and `core-10` as alternatives links. 
- **Deprecated tool:** `rocm-smi` still works but is deprecated. llama-swap's monitor reads sysfs directly.
- **Groups:** the service user `inference` is in `video` and `render`.

## llama-swap service

`etc/systemd/system/llama-swap.service` runs `/usr/local/bin/llama-swap -config /home/inference/llama-swap/config.yaml -watch-config -listen 0.0.0.0:8080` as root, with `PATH=/home/inference/.local/bin:…` so `llama-server` resolves to the versioned symlinks.

The drop-ins in `llama-swap.service.d/`:

| Drop-in | Content | Why |
|---|---|---|
| `gpu-queues.conf` | `GPU_MAX_HW_QUEUES=1` | HIP's default of 4+ queues per process oversubscribes the HW scheduler with only 2 GPU processes (99% busy and 48 W at idle, −42% decode) |
| `memlock.conf` | `LimitMEMLOCK=infinity` | allows mlock and pinned host memory for llama.cpp (`-lm mmap+mlock`, MoE-cache pinning); unused by the current config, kept so experiments don't fail |
| `wait-gpu.conf` | `ExecStartPre=-timeout 60 sh -c 'until /dev/kfd exists and KFD node 1 reports SIMDs; do sleep 1; done'` | at boot llama-swap started before KFD was ready, and the first preloaded model (embeddinggemma) silently fell back to the CPU: 31 ms instead of 8 ms per query, permanently until its next restart. The leading `-` keeps llama-swap starting even if the wait times out |

The `wait-gpu.conf` command contains no `$`, deliberately: systemd expands `$` in `Exec*` lines itself.

In addition, every GPU model in the config carries `-dev ROCm0`, so a missing GPU makes the model fail to start instead of falling back to the CPU.

**Config ownership.** `config.yaml` is root-owned. Edit a copy, run `llama-swap -validate -config <copy>`, then `sudo install -o root -g root -m 664`, or use `scripts/deploy-llama-swap-config.sh`. `-watch-config` reloads automatically, and **a reload restarts every model** (~40 s).

## Prompt cache on disk (Qwen4)

`--cache-disk` and `--cache-disk-max-size` in the commands of the three Qwen4 entries, each with its own folder under `/home/inference/llama-cache`:

| Entry | Folder | Limit |
|---|---|---|
| `qwen4-35b-a3b` | `qwen4` | 8 GiB |
| `qwen4-35b-a3b-fast` | `qwen4-fast` | 8 GiB |
| `qwen4-35b-a3b-512k` | `qwen4-512k` | 16 GiB |

They cannot use each other's files (different weights or no image part). When another model pushes one of them out, llama-server saves the prompts it has read and loads them back at the next start.

- **Effect** (7,800 tokens, 16 tools, one image): first word of an ongoing chat after 3.8-4.0 s instead of 13.1-14.6 s. New chats gain nothing. Nemotron waits 3.2-3.7 s for its turn instead of 3.5-3.6 s after one chat, and up to 4.0 s after five.
- **First word of an ongoing chat after a push-out, by entry:**

  | Entry | Chat | Without | With | File |
  |---|---|---|---|---|
  | `qwen4-35b-a3b` | 50,700 tokens | 44 s | 4.3-4.5 s | 975 MiB |
  | `qwen4-35b-a3b-fast` | 7,800 tokens, image | 16-18 s | 9-13 s (loading takes about 10 s) | 470 MiB |
  | `qwen4-35b-a3b-512k` | 50,700 tokens | 52 s | 5.4 s | 975 MiB |
  | `qwen4-35b-a3b-512k` | 199,000 tokens | 199 s | 7.1 s | 2.9 GiB |
- **Very long chats (512K entry):** saving 199,000 tokens made Nemotron wait 2 and 7 s longer in two measurements. For 400,000 tokens the estimate is a file of about 5.5 GiB and 4 to 14 s, which can exceed llama-swap's default stop timeout of 10 s. Hence `unloadTimeout: 60` there. If llama-server is killed while saving, the chat is only read again.
- **Privacy:** the files hold the chat text in readable form, about 400 MB per chat at this size. A chat deleted in Open WebUI can still be there. llama-server writes them world-readable, so the folder must keep mode 700.
- **Clean-up:** the oldest files go when a folder reaches its limit. A cron job of the service user deletes files not saved or loaded for 7 days (`crontab -l`):

      17 4 * * * find /home/inference/llama-cache -maxdepth 2 -type f -name '*.cache' -mmin +10080 -delete

- **Set up:** `install -d -m 700 ~/llama-cache ~/llama-cache/{qwen4,qwen4-fast,qwen4-512k}`, before the config is installed.
- **Keep `--cache-ram` at its default:** a chat larger than that limit is not saved at all.
- **llama-server update:** empty the folder, see [BUILD.md](BUILD.md).
- **Turn it off:** remove the `--cache-disk` lines and the comment from `llama-swap/config.yaml`, run `scripts/deploy-llama-swap-config.sh` (restarts every model), delete `~/llama-cache` and the cron line.

## Memory, swap and filesystem

| Setting | Value | Why |
|---|---|---|
| `vm.swappiness` | 10 (`/etc/sysctl.d/99-inference.conf`) | keep weights and mmap'd expert pages in RAM; swap only under real pressure |
| `vm.max_map_count` | 1048576 (Ubuntu 24.04 default) | large mmap'd GGUFs and MoE models need many VMAs |
| Swap | 4 GiB swap file `/swap.img` | safety net only; ~40 MiB used in steady state |
| Transparent hugepages | `madvise` / defrag `madvise` (defaults) | unchanged |
| NUMA balancing | off (single node VM) | — |
| Root filesystem | XFS on LVM, `defaults,noatime` | no atime writes during multi-GB model reads |
| Block readahead | 4096 KiB on `sd*` (`etc/udev/rules.d/60-inference-readahead.rules`) | large sequential model loads: cold start 8.0 s → 6.4 s |
| I/O scheduler | `none` (virtio/SCSI default) | — |

**RAM budget with the resident set:**

- **Main model:** RSS ~18.7 GB, of which 14.8 GB are file-backed mmap'd experts and 3.6 GB anonymous.
- **Everything else resident:** ~5 GB in total.
- **Page cache:** holds the hot part of the 21.8 GB n-gram table, which is read lazily from SSD.
- **The `ram` pool** in llama-swap is 54,000 MiB (of 64,231), leaving room for the OS and page cache.

## GPU in a VM

- **Interrupts:** the GPU delivers all interrupts through one MSI vector (IRQ 47) to vCPU 7. This was examined as a possible cause of the hangs and ruled out; the KCQ queue budget was the cause.
- **Idle wake-up:** a GPU idle for 4 minutes in GFXOFF answered the next requests in 9–450 ms (two rounds × 4 models).

## Idle power

| State | Busy | Power |
|---|---|---|
| Healthy idle, resident set loaded | 0% | **5–6 W**, shader clock 0 MHz (GFXOFF) |
| Queue oversubscription (before the fix) | 89–99% | 45–48 W at idle |
