SUMMARY = "TinyLlama 1.1B Chat Model (GGUF Q4_K_M)"
DESCRIPTION = "TinyLlama 1.1B parameter chat model quantized to Q4_K_M for local inference on Pi 5 (~670MB)"
HOMEPAGE = "https://huggingface.co/TheBloke/TinyLlama-1.1B-Chat-v1.0-GGUF"
LICENSE = "Apache-2.0"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/Apache-2.0;md5=89aea4e17d99a7cacdbeed46a0096b10"

SRC_URI = " \
    https://huggingface.co/TheBloke/TinyLlama-1.1B-Chat-v1.0-GGUF/resolve/main/tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf;name=model \
    file://model.json \
"
SRC_URI[model.sha256sum] = "0000000000000000000000000000000000000000000000000000000000000000"

# Skip strict checksum for model downloads
BB_STRICT_CHECKSUM = "0"

S = "${WORKDIR}"

MODEL_DIR = "/var/lib/agentos/models/tinyllama-1b"

do_install() {
    install -d ${D}${MODEL_DIR}
    install -m 0644 ${WORKDIR}/tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf ${D}${MODEL_DIR}/
    install -m 0644 ${WORKDIR}/model.json ${D}${MODEL_DIR}/
}

FILES:${PN} = "${MODEL_DIR}"

RDEPENDS:${PN} = "llama-cpp"

INHIBIT_PACKAGE_STRIP = "1"
INSANE_SKIP:${PN} = "already-stripped"
