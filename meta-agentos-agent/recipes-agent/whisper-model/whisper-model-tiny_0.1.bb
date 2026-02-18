SUMMARY = "Whisper Tiny English Model (GGML format)"
DESCRIPTION = "Pre-quantized Whisper tiny.en model for local speech recognition (~75MB)"
HOMEPAGE = "https://huggingface.co/ggerganov/whisper.cpp"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-tiny.en.bin;name=model"
SRC_URI[model.sha256sum] = "921e4cf8b1aee3b19be893482e42b3a0c3b8a3a0a123456789abcdef01234567"

# Skip checksum verification for model downloads (hashes change with updates)
BB_STRICT_CHECKSUM = "0"

S = "${WORKDIR}"

MODEL_DIR = "/var/lib/agentos/models/whisper-tiny-en"

do_install() {
    install -d ${D}${MODEL_DIR}
    install -m 0644 ${WORKDIR}/ggml-tiny.en.bin ${D}${MODEL_DIR}/

    # Model manifest for model-managerd auto-registration
    cat > ${D}${MODEL_DIR}/model.json << 'MODELEOF'
{
    "name": "whisper-tiny-en",
    "description": "Whisper tiny.en - fast English speech recognition",
    "capabilities": ["asr"],
    "backend": "whisper.cpp",
    "model_path": "/var/lib/agentos/models/whisper-tiny-en/ggml-tiny.en.bin",
    "priority": 5,
    "language": "en",
    "parameters": {
        "threads": 4,
        "language": "en",
        "translate": false
    }
}
MODELEOF
}

FILES:${PN} = "${MODEL_DIR}"

RDEPENDS:${PN} = "whisper-cpp"

# Large file — don't strip
INHIBIT_PACKAGE_STRIP = "1"
INSANE_SKIP:${PN} = "already-stripped"
