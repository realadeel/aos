SUMMARY = "eSpeak NG - Open source speech synthesizer"
DESCRIPTION = "Text-to-speech engine supporting many languages. Used as phonemizer for Piper TTS."
HOMEPAGE = "https://github.com/espeak-ng/espeak-ng"
LICENSE = "GPL-3.0-only"
LIC_FILES_CHKSUM = "file://COPYING;md5=d32239bcb673463ab874e80d47fae504"

SRC_URI = "git://github.com/espeak-ng/espeak-ng.git;protocol=https;nobranch=1"
SRCREV = "34762a2b9621d3643e67a00642984c21f0626bdc"

S = "${WORKDIR}/git"

# Use autotools-brokensep to force in-tree builds (B=S).
# espeak-ng's build system expects to run from the source directory —
# it uses relative paths for dictsource/ and espeak-ng-data/.
inherit autotools-brokensep pkgconfig

BBCLASSEXTEND = "native"

# automake requires these GNU standard files
do_configure:prepend() {
    touch ${S}/AUTHORS ${S}/NEWS
    mkdir -p ${S}/dictsource
}

# espeak-ng-native provides a host-runnable binary for phoneme data generation
DEPENDS = "espeak-ng-native"
DEPENDS:class-native = ""

# Add the real include path for espeak-ng headers. Do NOT add compat/
# subdir — those compat headers shadow glibc system headers and break
# cross-compilation (duplicate type defs for intmax_t, size_t, etc.)
CFLAGS:append = " -I${S}/src/include"
CPPFLAGS:append = " -I${S}/src/include"

EXTRA_OECONF = " \
    --without-async \
    --without-mbrola \
    --without-sonic \
    --without-pcaudiolib \
"

# Cross-compilation fix: the Makefile compiles the espeak-ng binary then
# immediately runs it to generate phoneme data (--compile-phonemes,
# --compile-intonations). During cross-compilation the aarch64 binary
# can't execute on x86_64.
#
# Strategy: run make with -k (keep going past exec failures), then swap
# the libtool wrapper with one that calls the native binary, then re-run
# make. The second pass only rebuilds the failed phoneme data targets
# since the binary/library are already up to date.
do_compile:class-target() {
    # First pass: builds binary + library, fails at phoneme data generation
    oe_runmake -k || true

    # Replace the libtool wrapper with one that delegates to native binary
    if [ -f ${S}/src/espeak-ng ]; then
        mv ${S}/src/espeak-ng ${S}/src/espeak-ng.target
    fi

    cat > ${S}/src/espeak-ng <<'ENDWRAPPER'
#!/bin/sh
ESPEAK_DATA_PATH=@SRCDIR@ exec @NATIVE_BIN@ "$@"
ENDWRAPPER
    sed -i "s|@SRCDIR@|${S}|g;s|@NATIVE_BIN@|${STAGING_BINDIR_NATIVE}/espeak-ng|g" ${S}/src/espeak-ng
    chmod +x ${S}/src/espeak-ng

    # Second pass: only phoneme data targets rebuild (binary already done)
    oe_runmake

    # Restore the real target libtool wrapper for install
    if [ -f ${S}/src/espeak-ng.target ]; then
        mv ${S}/src/espeak-ng.target ${S}/src/espeak-ng
    fi
}

# espeak-ng needs its data files
FILES:${PN} += " \
    ${datadir}/espeak-ng-data \
"
