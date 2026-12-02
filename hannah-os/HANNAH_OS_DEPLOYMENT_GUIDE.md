# HANNAH OS — deployment guide

How to install the HANNAH OS Desktop Alpha and what happens at first boot, how it updates and recovers (section 1); how to try the device layer with simulated devices and put a hub on a computer (sections 2 onwards).

**No HANNAH OS image has been released, and none has been installed on a real machine.** Images are built and boot-checked only in CI. The steps in section 1 describe what the code does; where a step has never run outside a test, it says so. The only end-to-end setup that has been tested by a person is the simulated-device one in section 2.

## 1. The Desktop Alpha

### 1.1 What you would install

| | |
|---|---|
| Edition | `desktop` (`images/editions.json`): Ubuntu 26.04 LTS, GNOME 50 on Wayland, the HANNAH app's `.deb`, Flatpak with Flathub, snapd |
| Board | `uefi-x86-64` first; `uefi-arm64` is built in CI too; the desktop edition does not build for `rpi` |
| Disk layout | GPT: a 1 GB ESP (systemd-boot and unified kernel images), root slot A (8 GB, read-only), root slot B (same size, empty until the first update), `hannah-var` (the only writable partition: `/var`, `/home` as `/var/home`, the `/etc` overlay) |
| The machine | UEFI firmware, at least a 32 GB disk (the installer refuses smaller). `python3 hannah-os/images/tools/hwcheck.py` on the machine, from any Linux live USB, reads `/proc` and `/sys` only and says which editions and boards fit and why |
| Built by | `hannah-os/images/build.sh --edition desktop --board uefi-x86-64 --desktop-app-deb <app.deb> [--update-url URL --update-pubring FILE] [--secure-boot-key KEY --secure-boot-cert CERT]` on Linux with mkosi; output `hannah-os-desktop_<version>.raw` and `SHA256SUMS`. `--dry-run` assembles the project on any system, macOS included, and builds nothing |

An image built without `--update-url` and `--update-pubring` has no update transfers and can't update itself (1.5). An image built without Secure Boot keys boots only with Secure Boot off. No signing key exists yet (blocker L2), so every image today is in both situations.

### 1.2 Install (written and unit-tested; never run on a real disk)

1. Write `hannah-os-desktop_<version>.raw` to a USB stick and boot the computer from it. The image is a complete system, so this is the live session.
2. Pick the target disk: `python3 -m hannah_os.installer --list`.
3. See exactly what would run, changing nothing: `python3 -m hannah_os.installer --disk /dev/nvme0n1 --confirm-erase /dev/nvme0n1 --plan`.
4. Install: the same command without `--plan`. **The disk is erased.** The installer refuses: the disk it booted from or the one holding the image, a disk with anything mounted or used as swap, a read-only disk, a disk under 32 GB, anything that isn't a whole disk, and any run where `--confirm-erase` doesn't repeat `--disk` exactly. It then runs `systemd-repart` to lay out ESP, slot A (copied from the image), slot B and var; `bootctl install`; writes `/etc/hannah/edition.json` (`image_based: true`, version, when and where) into the var partition's `/etc` overlay; unmounts and syncs.
5. Remove the stick and reboot.

Known gaps before this can work on a real disk (code outside this guide; to be fixed in the image work):

- The installer reads its partition definitions from `/usr/lib/repart.d` in the running image, but the image build does not install the board's `mkosi.repart/*.conf` there yet, so step 4's `systemd-repart` would have no definitions.
- There is no graphical installer. The installer is a terminal command, run as root in the live session.

### 1.3 First boot (the desktop part is unverified: no graphical login has been checked, DA.3)

```
firmware → systemd-boot → unified kernel image (slot A) → systemd, graphical.target
  → hannah-broker.service (root), hannah-boot-check.service → boot-complete.target (the boot is "good")
  → gdm3 → no account yet → gnome-initial-setup: language, keyboard, privacy, time zone, the first account (an administrator)
  → the person logs in → GNOME 50 on Wayland
      → hannah-intelligence.service (user unit, enabled for every user)
      → autostart: the HANNAH app with --hidden, waiting in the tray
      → Super+Space → hannah-os ask --gui → hannah://ask (the app's ask box)
  → the HANNAH app's own first run
```

- **gnome-initial-setup stays** (ADR 0006); it creates the account, and HANNAH does not replace it.
- **The app's first run** is today the app's existing onboarding (`client/src/components/Onboarding.tsx`). The OS steps the spec asks for after the account (AI privacy, AI providers, a local model, voice, the character), run through `hannah_os.firstboot` as a library from the app, are **planned (P04 first run, P09 GNOME handoff)**. The console wizard `python3 -m hannah_os.firstboot` (locale, user, hostname, network, enrolment, privacy) exists and is tested for the headless editions.
- Known gap: the common image postinst enables `hannah-firstboot.service` (the console wizard on tty1) for every edition, although the unit says desktop images should not enable it. On a desktop it could hold tty1 at first boot. It is skipped under CI's `hannah.image_check=1`, so CI can't see it. To be fixed with P09.
- Nothing about a person is in the image: no account, no key, no enrolment. A hub or server link is made by the person after first boot.

### 1.4 Test it in a virtual machine (not run here)

`hannah-os/images/scripts/qemu-smoke.sh` boots a UEFI disk image headless in QEMU (KVM when `/dev/kvm` is usable, otherwise software emulation) with OVMF (x86-64) or AAVMF (aarch64), opens the image read-only (a QEMU snapshot), and passes only when the serial console shows the image check's markers:

```sh
# On Linux with qemu-system-x86_64 and OVMF, an image built with build.sh --image-check:
hannah-os/images/scripts/qemu-smoke.sh out/output/hannah-os-desktop_<version>.raw --arch x86_64 --memory 4096 --log serial.log
#   waits for  HANNAH-IMAGE-CHECK: hannah-broker active   and   HANNAH-IMAGE-CHECK: PASS
#   fails at once on an EFI stub failure, a kernel panic or emergency mode
```

- This is what `.github/workflows/hannah-os-images.yml` runs for the x86-64 images. It has **not been run on this development machine**, which is macOS without QEMU by the owner's choice (decision D-6).
- It proves services and the firewall at the multi-user target. It does not log in, start GNOME, show the polkit dialog or open the app (decision D-7). A VM with a display, or a real machine, is needed for that (L1, H2).
- A release image is built without `--image-check`; the check is for CI only.

### 1.5 Updates

| What | How | Who approves | Status |
|---|---|---|---|
| The OS image (root slot + kernel) | `updates.apply` through the broker runs `systemd-sysupdate update`: downloads `SHA256SUMS` and its detached GPG signature, verifies them against the image's pubring, writes the new root into the empty slot and installs the new unified kernel image with three boot tries | privileged: the person confirms, then the admin password (polkit) | built and unit-tested; needs `--update-url` and `--update-pubring` at build and a signing key (L2); never run on a real disk (H2) |
| Desktop applications | Flatpak (`/var`) and snaps, by `updates.apply` after the image, or GNOME Software | privileged through the broker | built in the services; no real install has run (L1) |
| The HANNAH app | It is a `.deb` inside the image, so it updates with the image | — | the app's own self-updater (electron-updater, `client/electron-main.ts`) is **not yet turned off on HANNAH OS**; planned with P09 |
| HANNAH skills | Signed packages; `skills.update` checks the signature before replacing | user | built |
| Packages on a package-based install (Ubuntu with HANNAH added, no `edition.json`) | `apt-get -y full-upgrade` through `updates.apply` | privileged | built; no rollback (1.7) |

No `apt install` runs on an image-based desktop: the root is read-only, and apt's timers are masked in the image (ADR 0008).

### 1.6 Recovery

| Situation | What happens | Status |
|---|---|---|
| A new version doesn't boot or its core services don't start | `hannah-boot-check.service` is required by `boot-complete.target`; a boot that never completes uses up one of the new kernel image's three tries; after the last, systemd-boot boots the previous good entry | built, unit-tested; never seen on real firmware |
| A person wants the previous version back | `recovery.rollback` makes the newest good entry other than the running one the default (or the next boot's only, with `bootctl set-oneshot`) | built (privileged) |
| What state the boot entries are in | `recovery.status` (good, being tried, bad) | built (read) |
| A system service failed | `service.failed`, `service.status` and `service.logs` (read) say what failed and why; `service.restart` (privileged) restarts it. The app's System screen asks the same actions | built; never run under a real systemd (L1) |
| Start over | `recovery.factory_reset` with the typed phrase "erase everything" and the admin password every time: `systemctl start factory-reset.target`, and on the next boot systemd-repart empties the partitions marked `FactoryReset=yes` | built as an action. **Known gap:** no partition definition in `images/mkosi/boards/*/mkosi.repart` sets `FactoryReset=yes` yet, so the reset would erase nothing until it does |
| A rescue shell | systemd's `rescue.target`; `recovery.status` reports whether it exists | provided by Ubuntu; no HANNAH recovery boot entry yet |
| Configuration backup before an update | — | **not started** |

What an update, a rollback and a factory reset keep (`hannah_os/recovery.py`, `LAYOUT`):

| Path | Update or rollback | Factory reset |
|---|---|---|
| `/usr` (the OS) | replaced or switched | the image's |
| `/etc` (overlay on `/var`), `/etc/hannah` | kept | back to the image's defaults |
| `/home` (`/var/home`), `/var/lib` (Flatpaks, HANNAH state, memory) | kept | erased |

### 1.7 Which layouts allow rollback

HANNAH does not claim atomic rollback in general. It exists only where the partition layout and boot loader provide it:

| Install | Layout | Rollback |
|---|---|---|
| Desktop or developer image on `uefi-x86-64` or `uefi-arm64`, built with `--update-url` and `--update-pubring` | A/B root slots, systemd-boot, UKIs with boot counting, systemd-sysupdate | **Yes, by design**: automatic after three failed boots, or by `recovery.rollback`. Only `/usr` rolls back; `/var`, `/home` and the `/etc` overlay keep whatever the newer version wrote. Designed and unit-tested; never exercised on a real disk (H2) |
| The same image built without update transfers | A/B slots, but nothing writes slot B | No updates, so nothing to roll back; reinstall instead |
| Any edition on `rpi` (not the desktop) | A/B partitions exist, but the Pi boots from `cmdline.txt`, which names slot A; no slot switch and no boot counting | **No** |
| Ubuntu with HANNAH packages added (package-based) | One writable root | **No**; apt has no rollback |
| IoT or Industrial as Ubuntu Core 26 (not the desktop) | snapd's transactional updates | Ubuntu Core's own; not run with HANNAH |

## 2. Try the device layer with simulated devices (tested)

You need Python 3.9 or newer, and a HANNAH server with a key vault (`HANNAH_VAULT_KEY` set).

```sh
# 1. Simulated devices: an MQTT broker with a room sensor, a fan and a lamp, and a Modbus TCP power meter.
cd hannah-os/runtime
python3 -m hannah_edge simulate
#    It prints the addresses, for example mqtt 127.0.0.1:18830 and modbus 127.0.0.1:15020.

# 2. In HANNAH: Devices → "Add a hub". It shows a command with a one-time code. In another terminal:
python3 -m hannah_edge enroll --server https://your-hannah-server --code XXXX-XXXX
python3 -m hannah_edge run
#    The screen shows the hub as connected, with the same key fingerprint the enroll command printed.

# 3. In HANNAH: "Add a device" → pick "Simulated room sensor" → enter the broker address and port → it is checked → "Switch on".
#    Add the fan the same way, allow HANNAH to change its power, and switch it on or build an automation.
```

In the simulator's terminal you can type `heat 9` to warm the simulated room, `heat 0` to let it cool, `stuck on` to make the fan ignore commands, `mute on` to silence the sensor.

For a server on the same computer over plain HTTP, the address must be `http://127.0.0.1:…` or `http://localhost:…`. Any other plain-HTTP address is refused unless you add `--allow-insecure`, which is for a closed development network only.

## 3. A hub on a Linux computer, by hand (written, not run)

The service unit was written on a machine without systemd and has never been started. Expect to adjust it.

```sh
sudo useradd --system --home /var/lib/hannah-edge --create-home hannah-edge
sudo cp -r hannah-os/runtime /opt/hannah-edge
sudo -u hannah-edge python3 -m hannah_edge doctor --state-dir /var/lib/hannah-edge/state     # what is ready, what isn't
sudo -u hannah-edge python3 -m hannah_edge enroll --server https://… --code … --state-dir /var/lib/hannah-edge/state
sudo cp hannah-os/images/systemd/hannah-edge.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now hannah-edge
```

The hub needs outbound HTTPS to the HANNAH server and access to the devices' network. It needs no incoming connection; close them all.

`doctor` checks the Python version, the adapters, that the state folder and the key file are readable only by the hub's user, the server address and the clock. It sends nothing and changes nothing. The service runs it before every start.

Each built-in device adapter runs in a child process, and discovery commands use a short-lived child process with a bounded timeout. They inherit the hub service's account and permissions; they are not security sandboxes or separate systemd units. Automation, telemetry and updates still run in the main hub process. This process layout and the service unit have not been exercised on a Linux systemd host.

## 4. Images for every edition (built in CI only)

`hannah-os/images/profiles.json` keeps the five original profile ids, each mapped to an edition in `editions.json`; the five share one core. The desktop edition is section 1.

| Profile | Base | For |
|---|---|---|
| HANNAH OS Desktop/Edge | Ubuntu 26.04 LTS | A mini PC or single-board computer as the household's hub |
| HANNAH OS Robotics | Ubuntu 26.04 LTS, ROS 2 Lyrical Luth | A robot's own computer |
| HANNAH OS IoT Gateway | Ubuntu 26.04 LTS image, or Ubuntu Core 26 | A small unattended box that only runs the hub |
| HANNAH OS Industrial Edge | Ubuntu 26.04 LTS image, or Ubuntu Core 26 | A gateway on a plant network |
| HANNAH OS Developer Edition | Ubuntu 26.04 LTS | Building and testing integrations |

```sh
python3 hannah-os/tools/image_manifest.py --check         # the description is consistent
python3 hannah-os/tools/image_manifest.py iot-gateway     # what would go into that image, with a SHA-256 for every file
```

How they are built:

- Each edition is built as a disk image with mkosi by `hannah-os/images/build.sh --edition <desktop|developer|robot|iot|industrial> --board <uefi-x86-64|uefi-arm64|rpi>` (`--dry-run` assembles the project on any system and builds nothing). The output is `hannah-os-<edition>_<version>.raw`; `hannah-os/images/scripts/qemu-smoke.sh` is the boot check (section 1.4). Only `.github/workflows/hannah-os-images.yml` on Linux runners builds them; no image has been published or booted on hardware. The decisions are in `hannah-os/adr/`.
- Ubuntu Core 26 form of IoT and Industrial: `snapcraft` in `hannah-os/images/snap`, then `ubuntu-image` with a model from `hannah-os/images/ubuntu-core` (`hannah-os/adr/0003-ubuntu-core-26.md`). A signed model needs a brand account, which does not exist.
- Yocto: only for one specific board with a vendor BSP; `hannah-os/images/yocto/meta-hannah` is a starting layer, not built (`hannah-os/adr/0004-yocto.md`).

No board is listed as supported. A board is added to `validatedHardware` only with a record of booting it; a test fails otherwise.

## 5. Enrollment and keys

- A code works once and lasts 15 minutes. "New code" on a hub that hasn't enrolled gives another.
- The key is in `identity.json` in the hub's state folder, readable only by the hub's user. Back it up only if you can keep the copy as safe; otherwise enroll again.
- To move a hub to another computer, or if the key may have leaked: revoke the hub in HANNAH, add it again, enroll the new computer. Devices have to be added to the new hub.
- No secret belongs in an image. A hub is enrolled by a person after first boot.

## 6. Hub updates

- **The hub's own software.** Under Devices → Hub updates, a signed-in person can announce a version, byte size, SHA-256 and bundle URL for one enrolled hub. The server signs the command; the hub accepts HTTPS (HTTP is allowed only on loopback for development), checks size and hash, unpacks ordinary files, imports the staged package in a clean Python process, then switches versions and restarts after the server receives the result. It confirms the new version after the hub reaches the server. If it restarts three times without confirming, the next start restores the previous version. This per-hub path was exercised with a local test bundle; staged rollout controls and a production image or installed service have not been tested.
- **The operating system.** A HANNAH OS image: section 1.5. Ubuntu Server with the hub added by hand: its own security updates (the first-boot configuration turns on unattended upgrades). Ubuntu Core: its own transactional updates. None has been run with HANNAH.
- **A device's firmware.** HANNAH does not update it, and a profile cannot expose it.

## 7. Removing a hub

Remove a device or a hub under Devices. On the hub's computer: stop and disable the service, delete `/opt/hannah-edge` and `/var/lib/hannah-edge`. Removing a hub in HANNAH deletes its devices, automations, readings and events from the server.

## 8. The control plane

Nothing changes in how the HANNAH server is hosted. The device registry needs the account database (migration 22 adds its tables) and the key vault. It works on the serverless deployment because a hub polls; there is no long-lived connection.
