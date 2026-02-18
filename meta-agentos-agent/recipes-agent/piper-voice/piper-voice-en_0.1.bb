SUMMARY = "Piper English Voice Model"
DESCRIPTION = "English voice model for Piper TTS (amy-low, ~55MB)"
HOMEPAGE = "https://github.com/rhasspy/piper"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = " \
    https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/amy/low/en_US-amy-low.onnx;name=model \
    https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/amy/low/en_US-amy-low.onnx.json;name=config \
"
SRC_URI[model.sha256sum] = "0000000000000000000000000000000000000000000000000000000000000000"
SRC_URI[config.sha256sum] = "0000000000000000000000000000000000000000000000000000000000000000"

# Skip strict checksum for model downloads
BB_STRICT_CHECKSUM = "0"

S = "${WORKDIR}"

MODEL_DIR = "/var/lib/agentos/models/piper-en-amy"

do_install() {
    install -d ${D}${MODEL_DIR}
    install -m 0644 ${WORKDIR}/en_US-amy-low.onnx ${D}${MODEL_DIR}/
    install -m 0644 ${WORKDIR}/en_US-amy-low.onnx.json ${D}${MODEL_DIR}/

    # Model manifest for model-managerd
    cat > ${D}${MODEL_DIR}/model.json << 'MODELEOF'
{
    "name": "piper-en-amy",
    "description": "Piper TTS English voice (Amy, low quality, fast)",
    "capabilities": ["tts"],
    "backend": "piper",
    "model_path": "/var/lib/agentos/models/piper-en-amy/en_US-amy-low.onnx",
    "config_path": "/var/lib/agentos/models/piper-en-amy/en_US-amy-low.onnx.json",
    "priority": 5,
    "language": "en",
    "parameters": {
        "output_format": "raw",
        "sample_rate": 16000
    }
}
MODELEOF
}

FILES:${PN} = "${MODEL_DIR}"

RDEPENDS:${PN} = "piper-tts"

INHIBIT_PACKAGE_STRIP = "1"
INSANE_SKIP:${PN} = "already-stripped"
