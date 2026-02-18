SUMMARY = "Piper English Voice Model"
DESCRIPTION = "English voice model for Piper TTS (amy-low, ~55MB)"
HOMEPAGE = "https://github.com/rhasspy/piper"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/amy/low/en_US-amy-low.onnx;name=model \
    https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/amy/low/en_US-amy-low.onnx.json;name=config \
    file://model.json \
"
SRC_URI[model.sha256sum] = "a5a91abb7de0f104358a25aded480ddacf1ff0762886325886ec406a2e86aab3"
SRC_URI[config.sha256sum] = "0000000000000000000000000000000000000000000000000000000000000000"

# Skip strict checksum for config json (may change)
BB_STRICT_CHECKSUM:pn-piper-voice-en = "0"

# Skip strict checksum for model downloads
BB_STRICT_CHECKSUM = "0"

S = "${WORKDIR}"

MODEL_DIR = "/var/lib/agentos/models/piper-en-amy"

do_install() {
    install -d ${D}${MODEL_DIR}
    install -m 0644 ${WORKDIR}/en_US-amy-low.onnx ${D}${MODEL_DIR}/
    install -m 0644 ${WORKDIR}/en_US-amy-low.onnx.json ${D}${MODEL_DIR}/
    install -m 0644 ${WORKDIR}/model.json ${D}${MODEL_DIR}/
}

FILES:${PN} = "${MODEL_DIR}"

RDEPENDS:${PN} = "piper-tts"

INHIBIT_PACKAGE_STRIP = "1"
INSANE_SKIP:${PN} = "already-stripped"
