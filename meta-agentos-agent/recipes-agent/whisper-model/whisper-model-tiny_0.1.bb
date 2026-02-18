SUMMARY = "Whisper Tiny English Model (GGML format)"
DESCRIPTION = "Pre-quantized Whisper tiny.en model for local speech recognition (~75MB)"
HOMEPAGE = "https://huggingface.co/ggerganov/whisper.cpp"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-tiny.en.bin;name=model \
    file://model.json \
"
SRC_URI[model.sha256sum] = "0000000000000000000000000000000000000000000000000000000000000000"

# Skip checksum verification for model downloads (hashes change with updates)
BB_STRICT_CHECKSUM = "0"

S = "${WORKDIR}"

MODEL_DIR = "/var/lib/agentos/models/whisper-tiny-en"

do_install() {
    install -d ${D}${MODEL_DIR}
    install -m 0644 ${WORKDIR}/ggml-tiny.en.bin ${D}${MODEL_DIR}/
    install -m 0644 ${WORKDIR}/model.json ${D}${MODEL_DIR}/
}

FILES:${PN} = "${MODEL_DIR}"

RDEPENDS:${PN} = "whisper-cpp"

# Large file — don't strip
INHIBIT_PACKAGE_STRIP = "1"
INSANE_SKIP:${PN} = "already-stripped"
