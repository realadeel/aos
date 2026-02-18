SUMMARY = "llama.cpp - Local LLM inference engine"
DESCRIPTION = "Efficient C/C++ implementation for running large language models locally. Supports GGUF format with NEON on ARM64."
HOMEPAGE = "https://github.com/ggerganov/llama.cpp"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://LICENSE;md5=1539dadbedb60aa18519febfeab70632"

SRC_URI = "git://github.com/ggerganov/llama.cpp.git;branch=master;protocol=https"
SRCREV = "68ff663a04ed92044a9937bcae353e9d9733f9cd"

S = "${WORKDIR}/git"

inherit cmake

# Build static libs — llama-cli is invoked as a subprocess by
# inference-routerd, nothing links against libllama.so at runtime.
# Static build avoids libggml.so file conflicts with whisper-cpp.
EXTRA_OECMAKE = " \
    -DLLAMA_BUILD_EXAMPLES=ON \
    -DLLAMA_BUILD_TESTS=OFF \
    -DLLAMA_BUILD_SERVER=OFF \
    -DGGML_NEON=ON \
    -DGGML_NO_AVX=ON \
    -DGGML_NO_AVX2=ON \
    -DGGML_NO_FMA=ON \
    -DGGML_NO_F16C=ON \
    -DBUILD_SHARED_LIBS=OFF \
"

EXTRA_OECMAKE:append:aarch64 = " -DGGML_NEON=ON"

do_install() {
    install -d ${D}${bindir}
    # Main CLI binary (statically linked, self-contained)
    if [ -f ${B}/bin/llama-cli ]; then
        install -m 0755 ${B}/bin/llama-cli ${D}${bindir}/llama-cli
    elif [ -f ${B}/bin/main ]; then
        install -m 0755 ${B}/bin/main ${D}${bindir}/llama-cli
    fi
}

INSANE_SKIP:${PN} = "already-stripped ldflags"
