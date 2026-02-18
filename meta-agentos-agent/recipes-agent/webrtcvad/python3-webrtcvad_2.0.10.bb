SUMMARY = "Python interface to the WebRTC Voice Activity Detector"
DESCRIPTION = "py-webrtcvad provides a Python interface to the WebRTC Voice Activity Detector (VAD)"
HOMEPAGE = "https://github.com/wiseman/py-webrtcvad"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://PKG-INFO;md5=6c7524fc6e33e10d7e4e432ea4261e92"

SRC_URI = "https://files.pythonhosted.org/packages/source/w/webrtcvad/webrtcvad-${PV}.tar.gz"
SRC_URI[sha256sum] = "f1bed2fb25b63fb7b1a55d64090c993c9c9167b28485ae0bcdd81cf6ede96aea"

S = "${WORKDIR}/webrtcvad-${PV}"

inherit setuptools3

RDEPENDS:${PN} = "python3"
