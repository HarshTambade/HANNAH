SUMMARY = "HANNAH Edge, the device hub (hannah-os/runtime)"
DESCRIPTION = "Speaks MQTT, Modbus TCP and HTTP to local devices and opens a signed \
connection to HANNAH. Runs as its own locked user; listens on no port."
HOMEPAGE = "https://github.com/HarshTambade/HANNAH"
# HANNAH Source-Available Non-Commercial License 2.0 (the repository's LICENSE).
LICENSE = "CLOSED"

# NOT BUILT. AUTOREV follows main; pin SRCREV to a commit for a real build.
SRC_URI = "git://github.com/HarshTambade/HANNAH.git;protocol=https;branch=main"
SRCREV = "${AUTOREV}"
PV = "0.1+git"
S = "${WORKDIR}/git"

inherit systemd useradd

USERADD_PACKAGES = "${PN}"
USERADD_PARAM:${PN} = "--system --home-dir /var/lib/hannah-edge --no-create-home --shell /sbin/nologin --user-group hannah-edge"

RDEPENDS:${PN} = "python3-core python3-json python3-netclient python3-io python3-logging"

SYSTEMD_SERVICE:${PN} = "hannah-edge.service"

do_install() {
    install -d ${D}/opt/hannah-edge
    cp -R --no-preserve=ownership ${S}/hannah-os/runtime/hannah_edge ${D}/opt/hannah-edge/
    find ${D}/opt/hannah-edge -name '__pycache__' -prune -exec rm -rf {} +
    install -d ${D}${systemd_system_unitdir}
    install -m 0644 ${S}/hannah-os/images/systemd/hannah-edge.service ${D}${systemd_system_unitdir}/
    install -d -m 0750 -o hannah-edge -g hannah-edge ${D}/var/lib/hannah-edge
    install -d -m 0700 -o hannah-edge -g hannah-edge ${D}/var/lib/hannah-edge/state
}

FILES:${PN} += "/opt/hannah-edge /var/lib/hannah-edge"
