SUMMARY = "Piper TTS - Fast local neural text-to-speech"
DESCRIPTION = "Neural text-to-speech system using ONNX Runtime. Produces natural-sounding speech locally."
HOMEPAGE = "https://github.com/rhasspy/piper"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

# Pre-built ARM64 binary release (tag is 2023.11.14-2)
# Bundles: piper, piper_phonemize, espeak-ng binary, libespeak-ng.so,
#          libpiper_phonemize.so, espeak-ng-data/
SRC_URI = "https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_aarch64.tar.gz;name=binary"
SRC_URI[binary.sha256sum] = "fea0fd2d87c54dbc7078d0f878289f404bd4d6eea6e7444a77835d1537ab88eb"

# Skip strict checksum for pre-built binaries (hash may change)
BB_STRICT_CHECKSUM = "0"

S = "${WORKDIR}/piper"

# No compilation needed — pre-built binary
do_configure[noexec] = "1"
do_compile[noexec] = "1"

INSANE_SKIP:${PN} = "already-stripped ldflags file-rdeps dev-so"
INSANE_SKIP:${PN}-dev = "dev-elf"

do_install() {
    # Main binaries
    install -d ${D}${bindir}
    install -m 0755 ${S}/piper ${D}${bindir}/piper
    if [ -f "${S}/piper_phonemize" ]; then
        install -m 0755 ${S}/piper_phonemize ${D}${bindir}/piper_phonemize
    fi
    # Bundled espeak-ng binary (used by piper for phonemization)
    if [ -f "${S}/espeak-ng" ]; then
        install -m 0755 ${S}/espeak-ng ${D}${bindir}/espeak-ng
    fi

    # Shared libraries (libespeak-ng, libpiper_phonemize, etc.)
    install -d ${D}${libdir}
    for lib in ${S}/lib*.so*; do
        if [ -f "$lib" ]; then
            install -m 0755 "$lib" ${D}${libdir}/
        fi
    done

    # espeak-ng-data at the standard location where piper/espeak-ng expect it
    if [ -d "${S}/espeak-ng-data" ]; then
        install -d ${D}${datadir}
        cp -R ${S}/espeak-ng-data ${D}${datadir}/espeak-ng-data
    fi

    # ONNX Runtime model data
    if [ -f "${S}/libtashkeel_model.ort" ]; then
        install -d ${D}${datadir}/piper
        install -m 0644 ${S}/libtashkeel_model.ort ${D}${datadir}/piper/
    fi
}

FILES:${PN} += " \
    ${libdir}/*.so* \
    ${datadir}/piper \
    ${datadir}/espeak-ng-data \
"
