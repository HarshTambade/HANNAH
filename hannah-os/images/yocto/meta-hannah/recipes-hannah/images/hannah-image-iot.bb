SUMMARY = "HANNAH OS IoT image for one embedded board (Yocto)"
DESCRIPTION = "core-image-minimal with systemd, the HANNAH OS platform services and \
HANNAH Edge. NOT BUILT. Used with the board's vendor BSP layer (hannah-os/adr/0004-yocto.md)."
LICENSE = "MIT"

require recipes-core/images/core-image-minimal.bb

# systemd as init, as on the Ubuntu-based editions. Set these in the
# distro configuration (local.conf or a distro .conf), not only here:
#   INIT_MANAGER = "systemd"
#   DISTRO_FEATURES:append = " systemd usrmerge"
REQUIRED_DISTRO_FEATURES = "systemd"
inherit features_check

IMAGE_INSTALL:append = " \
    hannah-os \
    hannah-edge \
    python3 \
    nftables \
    openssh-sshd \
    ca-certificates \
"

# Read-only root, as on the Ubuntu-based editions; state on /var.
IMAGE_FEATURES:append = " read-only-rootfs"
