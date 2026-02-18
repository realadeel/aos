SUMMARY = "whisper.cpp - High-performance speech recognition"
DESCRIPTION = "Port of OpenAI's Whisper model in C/C++ for efficient local inference. Supports NEON on ARM64."
HOMEPAGE = "https://github.com/ggerganov/whisper.cpp"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://LICENSE;md5=1539dadbedb60aa18519febfeab70632"

SRC_URI = "git://github.com/ggerganov/whisper.cpp.git;branch=master;protocol=https"
SRCREV = "6266a9f9e56a5b925e9892acf650f3eb1245814d"

S = "${WORKDIR}/git"

inherit cmake

EXTRA_OECMAKE = " \
    -DWHISPER_BUILD_EXAMPLES=ON \
    -DWHISPER_BUILD_TESTS=OFF \
    -DWHISPER_NO_AVX=ON \
    -DWHISPER_NO_AVX2=ON \
    -DWHISPER_NO_FMA=ON \
    -DWHISPER_NO_F16C=ON \
    -DGGML_NEON=ON \
    -DBUILD_SHARED_LIBS=ON \
"

# Ensure NEON is enabled for ARM64
EXTRA_OECMAKE:append:aarch64 = " -DGGML_NEON=ON"

do_install() {
    install -d ${D}${bindir}
    # Main CLI binary
    if [ -f ${B}/bin/whisper-cli ]; then
        install -m 0755 ${B}/bin/whisper-cli ${D}${bindir}/whisper-cli
    elif [ -f ${B}/bin/main ]; then
        install -m 0755 ${B}/bin/main ${D}${bindir}/whisper-cli
    fi

    # Shared library
    install -d ${D}${libdir}
    install -m 0644 ${B}/src/libwhisper.so* ${D}${libdir}/ || true
    install -m 0644 ${B}/ggml/src/libggml*.so* ${D}${libdir}/ || true
}

FILES:${PN} += "${libdir}/*.so*"
