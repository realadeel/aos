SUMMARY = "SpeexDSP - Speex audio processing library"
DESCRIPTION = "DSP library derived from Speex: echo cancellation, noise suppression, automatic gain control"
HOMEPAGE = "https://www.speex.org/"
LICENSE = "BSD-3-Clause"
LIC_FILES_CHKSUM = "file://COPYING;md5=314649d8ba9dd7045dfb6683f298d0a8"

SRC_URI = "https://ftp.osuosl.org/pub/xiph/releases/speex/speexdsp-${PV}.tar.gz"
SRC_URI[sha256sum] = "8c777b4f49ceba3e79a0283292e6a299c31e3f3ebfe3bbc2b18b2a20a3f37f57"

inherit autotools pkgconfig

EXTRA_OECONF = " \
    --disable-examples \
"

# Install both shared lib and headers for ctypes / C linking
FILES:${PN} += "${libdir}/lib*.so.*"
FILES:${PN}-dev += "${libdir}/lib*.so ${includedir}/speex"
