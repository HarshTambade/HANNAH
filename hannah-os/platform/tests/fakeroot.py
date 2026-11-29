"""A recorded Ubuntu laptop-with-a-dev-board tree for tests: /proc, /sys, /dev and /etc in a temp directory.

The layout follows the real kernel's: class directories hold symlinks into
/sys/devices, `driver` and `subsystem` are symlinks, values end with a newline.
Device nodes are regular files here (making real ones needs root); the HAL
only stats them.
"""
from __future__ import annotations

import json
import os

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def fixture(name: str) -> str:
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as handle:
        return handle.read()


def write(root: str, path: str, content: str = "", mode: int = 0o644) -> str:
    full = os.path.join(root, path.lstrip("/"))
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as handle:
        handle.write(content)
    os.chmod(full, mode)
    return full


def link(root: str, path: str, target: str) -> None:
    full = os.path.join(root, path.lstrip("/"))
    os.makedirs(os.path.dirname(full), exist_ok=True)
    if os.path.lexists(full):
        os.unlink(full)
    os.symlink(target, full)


def sysdev(root: str, devpath: str, files: dict, driver: str = None, subsystem: str = None) -> None:
    for name, value in files.items():
        write(root, f"/sys/devices/{devpath}/{name}", f"{value}\n")
    os.makedirs(os.path.join(root, "sys/devices", devpath), exist_ok=True)
    depth = devpath.count("/") + 2  # from /sys/devices/<devpath>/ back to /sys
    if driver:
        os.makedirs(os.path.join(root, "sys/bus/drivers", driver), exist_ok=True)
        link(root, f"/sys/devices/{devpath}/driver", "../" * depth + f"bus/drivers/{driver}")
    if subsystem:
        os.makedirs(os.path.join(root, "sys/bus", subsystem), exist_ok=True)
        link(root, f"/sys/devices/{devpath}/subsystem", "../" * depth + f"bus/{subsystem}")


def build(root: str) -> str:
    # /proc
    write(root, "/proc/meminfo", fixture("proc_meminfo.txt"))
    write(root, "/proc/stat", fixture("proc_stat.txt"))
    write(root, "/proc/loadavg", "0.52 0.61 0.70 2/1234 98765\n")
    write(root, "/proc/uptime", "86423.17 331234.55\n")
    write(root, "/proc/sys/kernel/hostname", "workbench\n")
    write(root, "/proc/asound/cards", fixture("asound_cards.txt"))
    write(root, "/proc/mounts", "\n".join([
        "sysfs /sys sysfs rw,nosuid,nodev,noexec,relatime 0 0",
        "proc /proc proc rw,nosuid,nodev,noexec,relatime 0 0",
        "/dev/nvme0n1p2 / ext4 rw,relatime 0 0",
        "tmpfs /run tmpfs rw,nosuid,nodev,noexec,relatime,size=1630344k,mode=755,inode64 0 0",
        "/dev/nvme0n1p1 /boot/efi vfat rw,relatime,fmask=0077,dmask=0077 0 0",
        "/dev/loop3 /snap/firefox/7177 squashfs ro,nodev,relatime,errors=continue,threads=single 0 0",
        "/dev/sda1 /media/alex/My\\040Disk exfat rw,nosuid,nodev,relatime,uid=1000,gid=1000 0 0",
        "",
    ]))
    for path in ("/boot/efi", "/media/alex/My Disk"):
        os.makedirs(os.path.join(root, path.lstrip("/")), exist_ok=True)
    processes = {
        1: ("systemd", "S", 0, 2000, 300, 13200, "/sbin/init\0splash\0"),
        1042: ("NetworkManager", "S", 0, 1500, 400, 4900, "/usr/sbin/NetworkManager\0--no-daemon\0"),
        3112: ("Isolated Web Co", "S", 1000, 90000, 12000, 120000, "/usr/lib/firefox/firefox\0-contentproc\0"),
        4242: ("my (weird) app", "R", 1000, 20000, 5000, 40000, "/home/alex/bin/app\0"),
        5000: ("zombie", "Z", 1001, 10, 2, 0, ""),
    }
    for pid, (comm, state, uid, utime, stime, rss, cmdline) in processes.items():
        fields = [state, "1", str(pid), str(pid), "0", "-1", "4194560", "100", "0", "0", "0", str(utime), str(stime),
                  "0", "0", "20", "0", "4", "0", str(1000 + pid), str(rss * 4096 * 4), str(rss), "18446744073709551615"]
        write(root, f"/proc/{pid}/stat", f"{pid} ({comm}) " + " ".join(fields) + "\n")
        write(root, f"/proc/{pid}/statm", f"{rss * 4} {rss} 1000 100 0 2000 0\n")
        write(root, f"/proc/{pid}/status", f"Name:\t{comm[:15]}\nState:\t{state}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\nGid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        write(root, f"/proc/{pid}/cmdline", cmdline)
    # /etc
    write(root, "/etc/passwd", fixture("etc_passwd.txt"))
    write(root, "/etc/group", fixture("etc_group.txt"))
    for home in ("/home/alex", "/home/priya", "/home/guest"):
        os.makedirs(os.path.join(root, home.lstrip("/")), exist_ok=True)
    write(root, "/etc/hannah/hardware-claims.json", json.dumps({"claims": [
        {"path": "/dev/serial/by-id/usb-ODrive_Robotics_ODrive_3.6_206A3398304B-if00", "owner": "HANNAH Robot OS motor controller",
         "reason": "drive motors"},
        {"path": "/dev/gpiochip0", "lines": [5, 6], "owner": "HANNAH Robot OS", "reason": "e-stop and brake"},
    ]}))

    # Thermal and hwmon
    sysdev(root, "virtual/thermal/thermal_zone0", {"type": "x86_pkg_temp", "temp": "54000", "trip_point_0_type": "passive",
                                                  "trip_point_0_temp": "95000", "trip_point_1_type": "critical",
                                                  "trip_point_1_temp": "105000"})
    link(root, "/sys/class/thermal/thermal_zone0", "../../devices/virtual/thermal/thermal_zone0")
    sysdev(root, "virtual/thermal/thermal_zone1", {"type": "acpitz", "temp": "-274000"})  # broken sensor still reports
    link(root, "/sys/class/thermal/thermal_zone1", "../../devices/virtual/thermal/thermal_zone1")
    sysdev(root, "platform/coretemp.0/hwmon/hwmon3", {"name": "coretemp", "temp1_input": "56000", "temp1_label": "Package id 0",
                                                      "temp1_max": "100000", "temp1_crit": "100000", "temp2_input": "51000",
                                                      "temp2_label": "Core 0"})
    link(root, "/sys/class/hwmon/hwmon3", "../../devices/platform/coretemp.0/hwmon/hwmon3")
    sysdev(root, "pci0000:00/0000:00:1d.0/0000:04:00.0/nvme/nvme0/hwmon2", {"name": "nvme", "temp1_input": "38850",
                                                                             "temp1_label": "Composite", "temp1_crit": "84850"})
    link(root, "/sys/class/hwmon/hwmon2", "../../devices/pci0000:00/0000:00:1d.0/0000:04:00.0/nvme/nvme0/hwmon2")

    # Power supplies
    sysdev(root, "LNXSYSTM:00/LNXSYBUS:00/PNP0C0A:00/power_supply/BAT0", {
        "type": "Battery", "present": "1", "status": "Discharging", "capacity": "76", "technology": "Li-poly",
        "model_name": "5B10W51867", "cycle_count": "212", "energy_now": "41230000", "energy_full": "54250000",
        "energy_full_design": "57000000", "power_now": "8120000", "voltage_now": "16410000"})
    link(root, "/sys/class/power_supply/BAT0", "../../devices/LNXSYSTM:00/LNXSYBUS:00/PNP0C0A:00/power_supply/BAT0")
    sysdev(root, "LNXSYSTM:00/LNXSYBUS:00/ACPI0003:00/power_supply/AC", {"type": "Mains", "online": "0"})
    link(root, "/sys/class/power_supply/AC", "../../devices/LNXSYSTM:00/LNXSYBUS:00/ACPI0003:00/power_supply/AC")
    write(root, "/sys/firmware/acpi/platform_profile", "balanced\n")

    # Network: loopback, Wi-Fi, Ethernet, CAN
    sysdev(root, "virtual/net/lo", {"type": "772", "address": "00:00:00:00:00:00", "operstate": "unknown", "carrier": "1", "mtu": "65536"})
    link(root, "/sys/class/net/lo", "../../devices/virtual/net/lo")
    sysdev(root, "pci0000:00/0000:00:14.3", {"vendor": "0x8086"}, driver="iwlwifi")
    sysdev(root, "pci0000:00/0000:00:14.3/net/wlp2s0", {"type": "1", "address": "a4:c3:f0:44:55:66", "operstate": "up",
                                                       "carrier": "1", "mtu": "1500", "speed": "-1",
                                                       "statistics/rx_bytes": "123456789", "statistics/tx_bytes": "2345678"})
    os.makedirs(os.path.join(root, "sys/devices/pci0000:00/0000:00:14.3/net/wlp2s0/wireless"), exist_ok=True)
    link(root, "/sys/devices/pci0000:00/0000:00:14.3/net/wlp2s0/device", "../../../0000:00:14.3")
    link(root, "/sys/class/net/wlp2s0", "../../devices/pci0000:00/0000:00:14.3/net/wlp2s0")
    sysdev(root, "pci0000:00/0000:03:00.0", {"vendor": "0x10ec"}, driver="r8169")
    sysdev(root, "pci0000:00/0000:03:00.0/net/enp3s0", {"type": "1", "address": "3c:7c:3f:11:22:33", "operstate": "down",
                                                       "carrier": "0", "mtu": "1500"})
    link(root, "/sys/devices/pci0000:00/0000:03:00.0/net/enp3s0/device", "../../../0000:03:00.0")
    link(root, "/sys/class/net/enp3s0", "../../devices/pci0000:00/0000:03:00.0/net/enp3s0")
    sysdev(root, "platform/soc/fe204000.spi/spi0.0", {"modalias": "spi:mcp2515"}, driver="mcp251x")
    sysdev(root, "platform/soc/fe204000.spi/spi0.0/net/can0", {"type": "280", "operstate": "down", "mtu": "16",
                                                              "can_bittiming/bitrate": "500000"})
    link(root, "/sys/devices/platform/soc/fe204000.spi/spi0.0/net/can0/device", "../../../spi0.0")
    link(root, "/sys/class/net/can0", "../../devices/platform/soc/fe204000.spi/spi0.0/net/can0")
    sysdev(root, "virtual/net/docker0", {"type": "1", "address": "02:42:ac:11:00:01", "operstate": "down", "mtu": "1500"})
    link(root, "/sys/class/net/docker0", "../../devices/virtual/net/docker0")

    # USB: a root hub, an FTDI adapter (ttyUSB0), an ODrive (ttyACM0, claimed), a webcam
    def usb_device(name, files, interfaces):
        sysdev(root, f"pci0000:00/0000:00:14.0/usb1/{name}", files, driver="usb", subsystem="usb")
        link(root, f"/sys/bus/usb/devices/{name}", f"../../../devices/pci0000:00/0000:00:14.0/usb1/{name}")
        for iface, (iclass, driver) in interfaces.items():
            sysdev(root, f"pci0000:00/0000:00:14.0/usb1/{name}/{iface}", {"bInterfaceClass": iclass}, driver=driver)
            link(root, f"/sys/bus/usb/devices/{iface}", f"../../../devices/pci0000:00/0000:00:14.0/usb1/{name}/{iface}")

    sysdev(root, "pci0000:00/0000:00:14.0/usb1", {"idVendor": "1d6b", "idProduct": "0002", "bDeviceClass": "09",
                                                  "manufacturer": "Linux 6.17.0-8-generic xhci-hcd", "product": "xHCI Host Controller",
                                                  "busnum": "1", "devnum": "1", "speed": "480"}, driver="usb")
    link(root, "/sys/bus/usb/devices/usb1", "../../../devices/pci0000:00/0000:00:14.0/usb1")
    usb_device("1-2", {"idVendor": "0403", "idProduct": "6001", "bDeviceClass": "00", "manufacturer": "FTDI",
                       "product": "FT232R USB UART", "serial": "A10K4XYZ", "busnum": "1", "devnum": "5", "speed": "12"},
               {"1-2:1.0": ("ff", "ftdi_sio")})
    usb_device("1-3", {"idVendor": "1209", "idProduct": "0d32", "bDeviceClass": "ef", "manufacturer": "ODrive Robotics",
                       "product": "ODrive 3.6 CDC Interface", "busnum": "1", "devnum": "6", "speed": "12"},
               {"1-3:1.0": ("02", "cdc_acm"), "1-3:1.1": ("0a", "cdc_acm")})
    usb_device("1-4", {"idVendor": "04f2", "idProduct": "b6dd", "bDeviceClass": "ef", "manufacturer": "Chicony Electronics Co.,Ltd.",
                       "product": "Integrated Camera", "busnum": "1", "devnum": "3", "speed": "480"},
               {"1-4:1.0": ("0e", "uvcvideo"), "1-4:1.1": ("0e", "uvcvideo")})
    usb_device("1-5", {"idVendor": "1234", "idProduct": "5678", "bDeviceClass": "ff", "product": "Mystery gadget",
                       "busnum": "1", "devnum": "7", "speed": "12"}, {"1-5:1.0": ("ff", None)})
    for bus, dev, mode in (("001", "001", 0o664), ("001", "005", 0o664), ("001", "006", 0o664), ("001", "003", 0o664), ("001", "007", 0o664)):
        write(root, f"/dev/bus/usb/{bus}/{dev}", "", mode)

    # Serial: ttyUSB0 (FTDI), ttyACM0 (ODrive), a real UART ttyS0 and a phantom ttyS1, ttyAMA0 on a Pi header
    sysdev(root, "pci0000:00/0000:00:14.0/usb1/1-2/1-2:1.0/ttyUSB0", {}, driver="ftdi_sio")
    sysdev(root, "pci0000:00/0000:00:14.0/usb1/1-2/1-2:1.0/ttyUSB0/tty/ttyUSB0", {"dev": "188:0"})
    link(root, "/sys/devices/pci0000:00/0000:00:14.0/usb1/1-2/1-2:1.0/ttyUSB0/tty/ttyUSB0/device", "../../../ttyUSB0")
    link(root, "/sys/class/tty/ttyUSB0", "../../devices/pci0000:00/0000:00:14.0/usb1/1-2/1-2:1.0/ttyUSB0/tty/ttyUSB0")
    sysdev(root, "pci0000:00/0000:00:14.0/usb1/1-3/1-3:1.0/tty/ttyACM0", {"dev": "166:0"})
    link(root, "/sys/devices/pci0000:00/0000:00:14.0/usb1/1-3/1-3:1.0/tty/ttyACM0/device", "../../../1-3:1.0")
    link(root, "/sys/class/tty/ttyACM0", "../../devices/pci0000:00/0000:00:14.0/usb1/1-3/1-3:1.0/tty/ttyACM0")
    sysdev(root, "pnp0/00:05", {}, driver="serial")
    sysdev(root, "pnp0/00:05/tty/ttyS0", {"type": "4", "port": "0x3F8", "irq": "4"})
    link(root, "/sys/devices/pnp0/00:05/tty/ttyS0/device", "../../../00:05")
    link(root, "/sys/class/tty/ttyS0", "../../devices/pnp0/00:05/tty/ttyS0")
    sysdev(root, "platform/serial8250", {}, driver="serial8250")
    sysdev(root, "platform/serial8250/tty/ttyS1", {"type": "0", "port": "0x2F8", "irq": "3"})
    link(root, "/sys/devices/platform/serial8250/tty/ttyS1/device", "../../../serial8250")
    link(root, "/sys/class/tty/ttyS1", "../../devices/platform/serial8250/tty/ttyS1")
    sysdev(root, "virtual/tty/tty0", {"dev": "4:0"})
    link(root, "/sys/class/tty/tty0", "../../devices/virtual/tty/tty0")
    write(root, "/dev/ttyUSB0", "", 0o660)
    write(root, "/dev/ttyACM0", "", 0o660)
    write(root, "/dev/ttyS0", "", 0o660)
    link(root, "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_A10K4XYZ-if00-port0", "../../ttyUSB0")
    link(root, "/dev/serial/by-id/usb-ODrive_Robotics_ODrive_3.6_206A3398304B-if00", "../../ttyACM0")

    # GPIO (a Pi-style SoC controller), I2C, SPI
    sysdev(root, "platform/soc/fe200000.gpio", {}, driver="pinctrl-bcm2711")
    sysdev(root, "platform/soc/fe200000.gpio/gpiochip0", {"dev": "254:0"})
    link(root, "/sys/bus/gpio/devices/gpiochip0", "../../../devices/platform/soc/fe200000.gpio/gpiochip0")
    sysdev(root, "platform/soc/fe200000.gpio/gpio/gpiochip512", {"label": "pinctrl-bcm2711", "ngpio": "58", "base": "512"})
    link(root, "/sys/devices/platform/soc/fe200000.gpio/gpio/gpiochip512/device", "../../../fe200000.gpio")
    link(root, "/sys/class/gpio/gpiochip512", "../../devices/platform/soc/fe200000.gpio/gpio/gpiochip512")
    write(root, "/dev/gpiochip0", "", 0o660)
    sysdev(root, "platform/soc/fe804000.i2c/i2c-1", {"name": "bcm2835 (i2c@7e804000)"})
    link(root, "/sys/devices/platform/soc/fe804000.i2c/i2c-1/device", "../../fe804000.i2c")
    sysdev(root, "platform/soc/fe804000.i2c", {}, driver="i2c-bcm2835")
    link(root, "/sys/class/i2c-adapter/i2c-1", "../../devices/platform/soc/fe804000.i2c/i2c-1")
    write(root, "/dev/i2c-1", "", 0o660)
    sysdev(root, "platform/soc/fe804000.i2c/i2c-20", {"name": "fef04500.i2c"})
    link(root, "/sys/class/i2c-adapter/i2c-20", "../../devices/platform/soc/fe804000.i2c/i2c-20")  # no /dev node: i2c-dev not loaded
    write(root, "/dev/spidev0.1", "", 0o660)
    sysdev(root, "platform/soc/fe204000.spi/spi_master/spi0/spi0.1/spidev/spidev0.1", {"dev": "153:1"})
    link(root, "/sys/class/spidev/spidev0.1", "../../devices/platform/soc/fe204000.spi/spi_master/spi0/spi0.1/spidev/spidev0.1")

    # Bluetooth (USB-attached, soft-blocked rfkill on purpose)
    sysdev(root, "pci0000:00/0000:00:14.0/usb1/1-10/1-10:1.0/bluetooth/hci0", {"rfkill1/soft": "1", "rfkill1/hard": "0",
                                                                               "rfkill1/type": "bluetooth"})
    sysdev(root, "pci0000:00/0000:00:14.0/usb1/1-10/1-10:1.0", {}, driver="btusb", subsystem="usb")
    link(root, "/sys/devices/pci0000:00/0000:00:14.0/usb1/1-10/1-10:1.0/bluetooth/hci0/device", "../../../1-10:1.0")
    link(root, "/sys/class/bluetooth/hci0", "../../devices/pci0000:00/0000:00:14.0/usb1/1-10/1-10:1.0/bluetooth/hci0")

    # Cameras: the UVC camera's capture node and its metadata node
    for index in (0, 1):
        sysdev(root, f"pci0000:00/0000:00:14.0/usb1/1-4/1-4:1.0/video4linux/video{index}",
               {"name": "Integrated Camera: Integrated C", "index": str(index), "dev": f"81:{index}"})
        link(root, f"/sys/devices/pci0000:00/0000:00:14.0/usb1/1-4/1-4:1.0/video4linux/video{index}/device", "../../../1-4:1.0")
        link(root, f"/sys/class/video4linux/video{index}", f"../../devices/pci0000:00/0000:00:14.0/usb1/1-4/1-4:1.0/video4linux/video{index}")
        write(root, f"/dev/video{index}", "", 0o660)
    return root
