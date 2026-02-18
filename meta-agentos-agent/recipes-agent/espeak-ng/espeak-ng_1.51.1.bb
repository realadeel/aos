SUMMARY = "eSpeak NG - Open source speech synthesizer"
DESCRIPTION = "Text-to-speech engine supporting many languages. Used as phonemizer for Piper TTS."
HOMEPAGE = "https://github.com/espeak-ng/espeak-ng"
LICENSE = "GPL-3.0-only"
LIC_FILES_CHKSUM = "file://COPYING;md5=d32239bcb673463ab874e80d47fae504"

SRC_URI = "git://github.com/espeak-ng/espeak-ng.git;protocol=https;nobranch=1"
SRCREV = "34762a2b9621d3643e67a00642984c21f0626bdc"

S = "${WORKDIR}/git"
# espeak-ng requires in-tree builds (dictsource/, src/include/ paths)
B = "${S}"

inherit autotools pkgconfig

# automake requires these GNU standard files to exist;
# also create dictsource dir and ensure src/include is populated
do_configure:prepend() {
    touch ${S}/AUTHORS ${S}/NEWS
    mkdir -p ${S}/dictsource
}

# No pcaudiolib needed — we only use espeak-ng as a phonemizer for piper,
# not for direct audio output
DEPENDS = ""

# Add source include path explicitly in case B != S in cached builds
CFLAGS += "-I${S}/src/include -I${S}/src/include/compat"

EXTRA_OECONF = " \
    --without-async \
    --without-mbrola \
    --without-sonic \
    --without-pcaudiolib \
"

# espeak-ng needs its data files
FILES:${PN} += " \
    ${datadir}/espeak-ng-data \
"
