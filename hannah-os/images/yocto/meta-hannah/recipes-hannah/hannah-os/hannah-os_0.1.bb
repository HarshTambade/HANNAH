SUMMARY = "HANNAH OS platform services (broker, boot check, first boot, intelligence)"
DESCRIPTION = "The hannah_os Python package from hannah-os/platform with its systemd units, \
polkit policy, sysusers.d and tmpfiles.d files, installed as the HANNAH OS images install them."
HOMEPAGE = "https://github.com/HarshTambade/HANNAH"
# HANNAH Source-Available Non-Commercial License 2.0 (the repository's LICENSE).
LICENSE = "CLOSED"

# NOT BUILT. AUTOREV follows main; pin SRCREV to a commit for a real build.
SRC_URI = "git://github.com/HarshTambade/HANNAH.git;protocol=https;branch=main"
SRCREV = "${AUTOREV}"
PV = "0.1+git"
S = "${WORKDIR}/git/hannah-os/platform"

inherit systemd python3-dir

RDEPENDS:${PN} = "python3-core python3-json python3-asyncio python3-logging python3-hashlib polkit"

SYSTEMD_SERVICE:${PN} = "hannah-broker.service hannah-boot-check.service hannah-firstboot.service"

do_install() {
    install -d ${D}${libdir}/hannah-os/python
    cp -R --no-preserve=ownership ${S}/hannah_os ${D}${libdir}/hannah-os/python/
    find ${D}${libdir}/hannah-os/python -name '__pycache__' -prune -exec rm -rf {} +

    install -d ${D}${PYTHON_SITEPACKAGES_DIR}
    echo "${libdir}/hannah-os/python" > ${D}${PYTHON_SITEPACKAGES_DIR}/hannah_os.pth

    install -d ${D}${bindir}
    printf '#!/bin/sh\nexec python3 -m hannah_os.cli "$@"\n' > ${D}${bindir}/hannah-os
    chmod 0755 ${D}${bindir}/hannah-os

    install -d ${D}${systemd_system_unitdir} ${D}${systemd_user_unitdir}
    install -m 0644 ${S}/data/systemd/*.service ${D}${systemd_system_unitdir}/
    install -m 0644 ${S}/data/systemd-user/*.service ${D}${systemd_user_unitdir}/

    install -d ${D}${datadir}/polkit-1/actions
    install -m 0644 ${S}/data/polkit/org.hannah.os.policy ${D}${datadir}/polkit-1/actions/
    install -d ${D}${nonarch_libdir}/sysusers.d ${D}${nonarch_libdir}/tmpfiles.d
    install -m 0644 ${S}/data/sysusers.d/hannah.conf ${D}${nonarch_libdir}/sysusers.d/
    install -m 0644 ${S}/data/tmpfiles.d/hannah-os.conf ${D}${nonarch_libdir}/tmpfiles.d/
}

FILES:${PN} += " \
    ${libdir}/hannah-os \
    ${PYTHON_SITEPACKAGES_DIR}/hannah_os.pth \
    ${systemd_user_unitdir} \
    ${datadir}/polkit-1/actions \
    ${nonarch_libdir}/sysusers.d \
    ${nonarch_libdir}/tmpfiles.d \
"
