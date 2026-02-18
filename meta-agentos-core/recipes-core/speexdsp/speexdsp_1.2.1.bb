SUMMARY = "SpeexDSP - Speex audio processing library"
DESCRIPTION = "DSP library derived from Speex: echo cancellation, noise suppression, automatic gain control"
HOMEPAGE = "https://www.speex.org/"
LICENSE = "BSD-3-Clause"
LIC_FILES_CHKSUM = "file://COPYING;md5=eff3f76350f52a99a3df5eec6b79c02a"

SRC_URI = "https://ftp.osuosl.org/pub/xiph/releases/speex/speexdsp-${PV}.tar.gz"
SRC_URI[sha256sum] = "8c777343e4a6399569c72abc38a95b24db56882c83dbdb6c6424a5f4aeb54d3d"

inherit autotools pkgconfig

EXTRA_OECONF = " \
    --disable-examples \
"

# Install both shared lib and headers for ctypes / C linking
FILES:${PN} += "${libdir}/lib*.so.*"
FILES:${PN}-dev += "${libdir}/lib*.so ${includedir}/speex"
