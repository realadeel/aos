SUMMARY = "Phi-4-mini-instruct model metadata"
DESCRIPTION = "Installs model.json for Phi-4-mini-instruct so model-managerd \
auto-discovers it. The actual GGUF file (2.49GB) lives on /data and must be \
downloaded separately — too large for A/B rootfs partitions."
HOMEPAGE = "https://huggingface.co/bartowski/microsoft_Phi-4-mini-instruct-GGUF"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

# Only install the small model.json — the 2.49GB GGUF is downloaded to /data
# after first boot (or via OTA post-install script).
SRC_URI = "file://model.json"

S = "${WORKDIR}"

MODEL_DIR = "/var/lib/agentos/models/phi4-mini"

do_install() {
    install -d ${D}${MODEL_DIR}
    install -m 0644 ${WORKDIR}/model.json ${D}${MODEL_DIR}/
}

FILES:${PN} = "${MODEL_DIR}"

RDEPENDS:${PN} = "llama-cpp"
