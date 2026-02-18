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

EXTRA_OECONF = " \
    --without-async \
    --without-mbrola \
    --without-sonic \
    --without-pcaudiolib \
"

# Also pass via CPPFLAGS which autotools always honors
CPPFLAGS:append = " -I${S}/src/include"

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

# Cross-compilation fix: the Makefile compiles the espeak-ng binary and then
# immediately runs it to generate phoneme data (--compile-phonemes,
# --compile-intonations). This fails because the aarch64 binary can't run on
# x86_64. Fix: after autotools builds libraries/binary, replace the libtool
# wrapper src/espeak-ng with one that calls the native-built binary, so
# phoneme data generation uses the host-executable native version.
#
# The trick: we override do_compile to run make twice:
# 1. Build just the library and binary (which fails at data generation)
# 2. Swap in the native binary, then let make finish data generation
do_compile:class-target() {
    # Build the library and binary — ignore errors from data generation
    # (it will fail trying to execute the aarch64 binary)
    oe_runmake -k src/espeak-ng libespeak-ng.la || true

    # Now replace the libtool wrapper script so it runs the native binary
    # The Makefile invokes 'src/espeak-ng' which is a libtool wrapper
    mv ${B}/src/espeak-ng ${B}/src/espeak-ng.target 2>/dev/null || true

    cat > ${B}/src/espeak-ng <<EOF
#!/bin/sh
# Wrapper: run native espeak-ng for phoneme data compilation
ESPEAK_DATA_PATH=${B} exec ${STAGING_BINDIR_NATIVE}/espeak-ng "\$@"
EOF
    chmod +x ${B}/src/espeak-ng

    # Now run the full build — data generation will use the native binary
    oe_runmake

    # Restore the target binary for installation
    if [ -f ${B}/src/espeak-ng.target ]; then
        mv ${B}/src/espeak-ng.target ${B}/src/espeak-ng
    fi
}

# espeak-ng needs its data files
FILES:${PN} += " \
    ${datadir}/espeak-ng-data \
"
