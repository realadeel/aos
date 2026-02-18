SUMMARY = "llama.cpp - Local LLM inference engine"
DESCRIPTION = "Efficient C/C++ implementation for running large language models locally. Supports GGUF format with NEON on ARM64."
HOMEPAGE = "https://github.com/ggerganov/llama.cpp"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://LICENSE;md5=96e12cb48756157e90417f4f3c4edd1c"

SRC_URI = "git://github.com/ggerganov/llama.cpp.git;branch=master;protocol=https"
SRCREV = "68ff663a04ed92044a9937bcae353e9d9733f9cd"

S = "${WORKDIR}/git"

inherit cmake

EXTRA_OECMAKE = " \
    -DLLAMA_BUILD_EXAMPLES=ON \
    -DLLAMA_BUILD_TESTS=OFF \
    -DLLAMA_BUILD_SERVER=OFF \
    -DGGML_NEON=ON \
    -DGGML_NO_AVX=ON \
    -DGGML_NO_AVX2=ON \
    -DGGML_NO_FMA=ON \
    -DGGML_NO_F16C=ON \
    -DBUILD_SHARED_LIBS=ON \
"

EXTRA_OECMAKE:append:aarch64 = " -DGGML_NEON=ON"

do_install() {
    install -d ${D}${bindir}
    # Main CLI binary
    if [ -f ${B}/bin/llama-cli ]; then
        install -m 0755 ${B}/bin/llama-cli ${D}${bindir}/llama-cli
    elif [ -f ${B}/bin/main ]; then
        install -m 0755 ${B}/bin/main ${D}${bindir}/llama-cli
    fi

    # Shared libraries
    install -d ${D}${libdir}
    install -m 0644 ${B}/src/libllama.so* ${D}${libdir}/ || true
    install -m 0644 ${B}/ggml/src/libggml*.so* ${D}${libdir}/ || true
}

FILES:${PN} += "${libdir}/*.so*"
