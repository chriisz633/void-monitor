# VOID System Monitor

> 🇩🇪 **Deutsch:** Eine vollständige deutsche Anleitung findest du in **[README.de.md](README.de.md)**.

**VOID System Monitor** (`v1.0.0b1` Beta) is a fast, keyboard- and mouse-friendly Linux terminal task manager, disk usage analyzer, software uninstaller, and `systemd` service viewer built with Python, [Textual](https://textual.textualize.io/), and [Rich](https://github.com/Textualize/rich) in a high-contrast **Noir** design.

It opens directly in the terminal's **Alternate Screen Buffer** (like `htop`), reads real Linux kernel and system telemetry (`/proc`, `/sys`, `systemd`) without estimated or smoothed numbers, requires **no `sudo`** for normal use, and cleanly restores your terminal when you quit.

---

## Who Is It For?

- **Linux desktop & laptop users** (Linux Mint, Ubuntu, Debian, Fedora, Arch) who want one clean terminal tool to see *what is slowing down the machine*, *what is eating disk space*, and *which background services are running*.
- **Developers & power users** who prefer fast keyboard workflows (`F1`–`F10`, `S`), accurate Linux memory/CPU accounting, and responsive resizing from compact `80×22` terminals up to ultrawide monitors.

> **Beta Status (`v1.0.0b1`):** Actively tested on Linux Mint 21.3 / Ubuntu (Python 3.10+). Everything runs 100% locally on your machine — zero telemetry, zero network calls, zero background daemons.

---

## Features by Area

### 1. System Monitor (Main Dashboard)

- **CPU:** Total utilization and per-core bars directly from `/proc/stat` (without KVM guest-jiffy double-counting), live clock speed, `hwmon`/`coretemp`/`k10temp` temperature, load average (`1 / 5 / 15 min`), and a Braille history graph.
- **GPU:** Automatic hardware detection for **NVIDIA** (`pynvml` / NVML), **AMD** (`/sys/class/drm` `sysfs` & `hwmon`), and **Intel** (`i915` RC6 residency & clock). Missing driver sensors are always shown honestly as `N/A`.
- **RAM & Swap:** Linux-accurate used memory (`MemTotal − MemAvailable`), available and total RAM, usage bar, and swap occupancy.
- **Disk & Physical I/O:** Drive type classification (`NVMe SSD`, `SSD`, `HDD`), capacity usage, and live read/write throughput across physical block devices (excluding partitions, loop devices, and `dm-*`/`md*` virtual layers to prevent double-counting).
- **Network:** Live download/upload rates across physical interfaces (ignoring loopback and virtual tunnel/container bridges).
- **Process Management:**
  - 7-column table (`PID | Process | CPU % | RAM | GPU % | Disk I/O | Status`) with stable PID selection (the view never jumps away when CPU rankings change) and smooth mouse-wheel scrolling.
  - Live search (`F3`), list vs. tree view (`F6`), multi-column sorting (`F7`), and filters (`F8`: all, own user, active, `RAM ≥ 1%`, root, kernel threads).
  - Context-aware **Action Menu (`F2` or right sidebar):** inspect full process details (`Enter`), terminate (`SIGTERM`, `F4`), force-kill (`SIGKILL`), pause (`SIGSTOP`), resume (`SIGCONT`), change `nice` priority, view executable path, or inspect parent/child process trees — with confirmation dialogs and built-in protection for PID `1`, kernel threads, and VOID itself.
- **Right-Side System Overview:** Live Top-5 CPU and Top-5 RAM consumers, process/service counts, and network summary (auto-hides cleanly below `106` columns so `80×22` stays readable).

### 2. Storage Manager (`S` or Top Navigation Bar)

- **`1` Drives & Partitions:** Mounted filesystems, device models, total/used/free space, graphical usage bars, read-only/removable indicators, and drive type (`NVMe SSD`, `SSD`, `HDD`, `Virtual`).
- **`2` Storage Analysis:**
  - Fast, iterative, cancellable (`X` or **Abbruch** button) directory scanner reporting both **logical size** and **allocated disk space** (`st_blocks × 512`, accurate for sparse files) with hardlink deduplication.
  - **Safe defaults without `sudo`:** Automatically skips Linux pseudo-filesystems (`/proc`, `/sys`, `/dev`, `/run`, `cgroup`, `tracefs`, `debugfs`, `efivarfs`, `gvfs`, etc.), symlinks (preventing loops), and foreign mountpoints.
  - **Transparent issue classification:** Separates expected *Permission denied* folders (`PermissionError` on `0700` root directories), *Vanished transient files* (`FileNotFoundError`), and *Real filesystem errors*, marks partial totals clearly (`≥ … (unvollständig)`), and provides a grouped in-UI issue viewer (`E`).
  - **Post-scan overview & 2D Treemap:** Clickable summary chips for the largest file and largest folder, Top-10 lists, 9 file categories, and an interactive **2D Terminal Treemap** (`V` cycles Split / Treemap / Table, with an automatic proportional bar fallback on narrow viewports).
  - **Live Detail Inspector:** Selecting any file or folder shows filename, full path, allocated & logical size, file type, modification timestamp, and parent directory, with one-click actions to **open the file**, **open its folder in the integrated browser**, **reveal in your desktop file manager**, **copy the path**, or **delete (`Del`)**.
- **`3` Directory Browser:** Step through folders (`Enter` to open, `Backspace` to go up), badge protected system directories, measure subfolder sizes on demand, and inspect/manage items without following symlinks.
- **`4` Software Manager & Direct Package Uninstallation:**
  - Detects installed software via native package managers: **APT / DPKG**, **DNF / RPM**, **Pacman**, **Flatpak**, and **Snap** (also accessible directly inside Storage Analysis under `📦 Apps`).
  - Normal files are strictly separated from installed packages and are never passed to a package manager.
  - Pressing **`D` (Uninstall)** runs a **mandatory dry-run** first, displays any reverse-dependent packages that would also be removed (requiring an explicit consent checkbox), hard-blocks essential base-system packages (`systemd`, `bash`, `libc6`, `sudo`, kernels, `grub`, etc.), and executes commands via safe argument lists (never `shell=True`).
- **`5` Storage Cleanup:** Highlights reviewable space hogs (user `~/.cache` subfolders, user-owned `/tmp` items, Trash contents, orphaned Flatpak data, large downloads, rotated logs) for individual manual confirmation — never automatic bulk deletion.

### 3. System Services (`F9`)

- Browse active, inactive, and failed `systemd` system units and `--user` services.
- Start, stop, restart, enable/disable autostart, and read `journalctl` logs directly in a modal viewer.
- Privileged actions use Polkit (`pkexec`) or non-interactive `sudo -n` when available and never freeze the terminal waiting for a hidden password prompt.

---

## ⚠️ Warning: File Deletion & Software Uninstallation

VOID System Monitor performs **real actions on your system** when you confirm destructive dialogs:

1. **Permanent File Deletion (`Del` & Cleanup):** Confirming a file or folder deletion removes it **permanently from disk** (`os.unlink` / `os.rmdir`) — items are **not** moved to a desktop Trash/Recycle Bin and cannot be undone.
2. **Symlink & System Protection:** Protected OS directories (`/`, `/etc`, `/usr`, `/boot`, `/efi`, `/var`, `/timeshift`, `/srv`, `/snap`, `/opt`, etc.), your home root, `~/.ssh` / `~/.gnupg`, and symlinked parent-directory bypasses are blocked. Deleting a symlink removes **only the symlink itself**, never its target.
3. **Real Package Uninstallation (`D`):** Confirming an uninstallation runs your native Linux package manager (`apt-get`, `dnf`, `rpm`, `pacman`, `flatpak`, or `snap`). Always read the dry-run summary and dependent package list carefully before confirming.

---

## Prerequisites

- **OS:** Linux with `/proc`, `/sys`, and `systemd` (tested on **Linux Mint 21.3** / **Ubuntu**; compatible with Debian, Fedora, and Arch Linux).
- **Python:** `3.10` or newer, including `venv` (`ensurepip`).
- **Terminal:** UTF-8 terminal emulator with 256-color or Truecolor support (`80×22` minimum, `120×34` or larger recommended).

Install Python & `venv` if missing on your distribution:

```bash
# Linux Mint / Ubuntu / Debian
sudo apt update && sudo apt install -y git python3 python3-venv python3-pip

# Fedora
sudo dnf install -y git python3 python3-pip

# Arch Linux
sudo pacman -S --needed git python
```

---

## Step-by-Step Installation

No root privileges are needed. All Python dependencies (`textual`, `rich`, `psutil`, `nvidia-ml-py`, `tomli`) are installed into an isolated `.venv/` inside the project folder — global system Python packages are untouched.

```bash
git clone https://github.com/chriisz633/void-monitor.git
cd void-monitor
chmod +x install.sh
./install.sh
```

What `./install.sh` does:
1. Verifies Linux, Python `>= 3.10`, and `venv`.
2. Creates an isolated virtual environment in `.venv/` and installs dependencies.
3. Symlinks `void-monitor` and `vsm` into `~/.local/bin/`.
4. Copies a default configuration file to `~/.config/void-monitor/config.toml` (if none exists yet).

> **`PATH` Tip:** If `~/.local/bin` is not in your `PATH` yet, either run `~/.local/bin/void-monitor` directly or add this line to `~/.bashrc` / `~/.zshrc` and open a new terminal:
> ```bash
> export PATH="$HOME/.local/bin:$PATH"
> ```

---

## Starting & CLI Options

```bash
void-monitor
# or short alias:
vsm
```

| Option | Description |
|---|---|
| `-i, --interval <sec>` | Telemetry refresh interval in seconds (default: `1.0`) |
| `-c, --config <path>` | Path to a custom TOML configuration file |
| `--maximize` | Send optional terminal maximize escape sequence (emulator-dependent) |
| `-V, --version` | Print installed version and exit |
| `-h, --help` | Show CLI help and exit |

---

## Keybindings

### Main System Monitor

| Key | Action |
|---|---|
| `F1` | Show help & keybindings |
| `F2` | Focus Process Action Menu (opens as modal on narrow terminals) |
| `F3` | Search processes by PID, name, user, or command |
| `F4` | Terminate selected process (`SIGTERM` with confirmation) |
| `F5` | Refresh telemetry, processes, and services immediately |
| `F6` | Toggle process list ↔ process tree view |
| `F7` | Cycle sort column (`CPU`, `RAM`, `GPU`, `Disk I/O`, `PID`, `Name`, `User`, `Uptime`) |
| `F8` | Cycle process filter (`All`, `Own`, `Active`, `RAM ≥ 1%`, `Root`, kernel threads) |
| `F9` | Open `systemd` Service Manager & `journalctl` log viewer |
| `S` | Open **Storage Manager** |
| `Enter` | Inspect full details of the selected process |
| `Esc` | Close active dialog or search bar |
| `F10` / `Q` | Quit cleanly and restore terminal |

### Storage Manager (`S`)

| Key | Action |
|---|---|
| `1` – `5` | Switch tab (`1` Drives, `2` Analysis, `3` Browser, `4` Software, `5` Cleanup) |
| `Enter` | Analyze drive / open folder / inspect file details / review package uninstall |
| `Backspace` | Go to parent directory (Browser) or step back to category/drive list |
| `V` | Cycle Storage Analysis view (`Split` → `Treemap` → `Table`) |
| `E` | Open grouped Scan Issues & Skipped Paths report |
| `D` | Uninstall selected installed package (runs native dry-run + confirmation) |
| `Delete` | Delete selected normal file, symlink, or user folder (with confirmation) |
| `F7` | Cycle sort order (`Size`, `Type`/`Name`, `Location`/`Manager`, `Modified`) |
| `R` / `F5` | Refresh active tab or rescan current target |
| `X` | Cancel running filesystem scan or folder size measurement |
| `Esc` | Close dialog, unfocus text input, or return to System Monitor |

---

## Uninstallation

```bash
./uninstall.sh
# or also delete ~/.config/void-monitor:
./uninstall.sh --purge
```

---

## Known Limitations

- **Per-process Disk I/O without root:** Linux restricts `/proc/<pid>/io` to processes owned by your user. Foreign/root processes display `N/A`.
- **Integrated Intel GPUs (`i915`):** Many Linux kernels do not expose a dedicated iGPU temperature, dedicated VRAM counter (shared system RAM), or unprivileged per-process GPU usage via `sysfs`; unavailable values are shown as `N/A`.
- **Scanning `/` as a normal user:** Root-only `0700` directories (such as `/root`, `/var/lib/private`, `systemd-private-*`, or Timeshift snapshots) cannot be read without root privileges. VOID counts them separately under *Permission denied* (not as software errors) and marks the scanned total as a lower bound (`≥ …`).
- **Privileged service & package operations:** Modifying system-wide `systemd` units or removing system packages requires an active desktop Polkit agent (`pkexec`) or passwordless `sudo -n`.
- **Textual version pin (`>=8.2.0,<8.3.0`):** `ProcessDataTable` uses guarded Textual `8.2.x` line-cache internals for flicker-free in-place row updates, verified by `tests/test_textual_compat.py`.

---

## Development & Running Tests

```bash
./install.sh --dev
.venv/bin/pytest -v
```

All filesystem deletion tests operate strictly inside temporary pytest directories (`tmp_path`), and package uninstallation tests use dry-run parsers or mocked subprocess calls without modifying the host system.

---

## License

Released under the [MIT License](LICENSE).
