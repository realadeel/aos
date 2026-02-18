SUMMARY = "eSpeak NG - Open source speech synthesizer"
DESCRIPTION = "Text-to-speech engine supporting many languages. Used as phonemizer for Piper TTS."
HOMEPAGE = "https://github.com/espeak-ng/espeak-ng"
LICENSE = "GPL-3.0-only"
LIC_FILES_CHKSUM = "file://COPYING;md5=d32239bcb673463ab874e80d47fae504"

SRC_URI = "git://github.com/espeak-ng/espeak-ng.git;protocol=https;nobranch=1"
SRCREV = "34762a2b9621d3643e67a00642984c21f0626bdc"

S = "${WORKDIR}/git"
B = "${S}"

inherit autotools pkgconfig

# automake requires these GNU standard files
do_configure:prepend() {
    touch ${S}/AUTHORS ${S}/NEWS
    mkdir -p ${S}/dictsource
}

# No pcaudiolib needed — we only use espeak-ng as a phonemizer for piper
DEPENDS = ""

# Add the real include path for espeak-ng headers. Do NOT add compat/
# subdir — those compat headers shadow glibc system headers and break
# cross-compilation (duplicate type defs for intmax_t, size_t, etc.)
CFLAGS += "-I${S}/src/include"

EXTRA_OECONF = " \
    --without-async \
    --without-mbrola \
    --without-sonic \
    --without-pcaudiolib \
"

# The Makefile references dictsource/ with relative paths from the build dir.
# When Yocto builds out-of-tree, the build dir doesn't have dictsource/.
# Create symlinks so the relative paths resolve.
do_compile:prepend() {
    if [ ! -e ${B}/dictsource ] && [ -d ${S}/dictsource ]; then
        ln -sf ${S}/dictsource ${B}/dictsource
    fi
    if [ ! -e ${B}/espeak-ng-data ] && [ -d ${S}/espeak-ng-data ]; then
        ln -sf ${S}/espeak-ng-data ${B}/espeak-ng-data
    fi
}

# espeak-ng needs its data files
FILES:${PN} += " \
    ${datadir}/espeak-ng-data \
"
