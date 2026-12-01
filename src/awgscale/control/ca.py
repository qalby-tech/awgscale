"""Control's small CA: made once, it signs control's own certificate and each node's.
The openssl tool does the cryptography; nothing here copies an extension from a request."""
from __future__ import annotations

import os
import re
import secrets
import tempfile
from enum import StrEnum
from pathlib import Path

from awgscale.core.ashell import AsyncRunner
from awgscale.core.files import PRIVATE_FILE_MODE
from awgscale.service.errors import Refused

from .identity import CA_NAME, CLIENT_NAME_RE, SERVER_NAME, Caller
from .settings import ControlSettings

PRIVATE_DIR_MODE = 0o700
SERIAL_BYTES = 16
EC_CURVE = "ec_paramgen_curve:P-256"
OPENSSL_TIMEOUT = 30.0
ERROR_LENGTH = 200

# What `openssl req -noout -subject -nameopt RFC2253` prints:   subject=CN=3
SUBJECT_RE = re.compile(
    r"""
    ^subject=(?P<name>.*)$
    """,
    re.MULTILINE | re.VERBOSE,
)


class Purpose(StrEnum):
    """What a signed certificate is for: the extensions it gets, whatever the request asked."""

    SERVER = "serverAuth"
    CLIENT = "clientAuth"


def extensions(purpose: Purpose) -> str:
    lines = ["basicConstraints=critical,CA:FALSE", "keyUsage=critical,digitalSignature", f"extendedKeyUsage={purpose.value}"]
    if purpose is Purpose.SERVER:
        lines.append(f"subjectAltName=DNS:{SERVER_NAME}")
    return "\n".join(lines) + "\n"


class Authority:
    def __init__(self, settings: ControlSettings, run: AsyncRunner) -> None:
        self.__settings = settings
        self.__run = run

    async def __openssl(self, args: list[str], stdin: str | None = None) -> str:
        done = await self.__run([self.__settings.openssl, *args], stdin, OPENSSL_TIMEOUT)
        if not done.ok:
            raise Refused(f"openssl отказал: {done.err.strip()[:ERROR_LENGTH]}")
        return done.out

    async def __signed(self, request: str, purpose: Purpose) -> str:
        """The certificate of a request (PEM), signed by the CA for this purpose."""
        settings = self.__settings
        with tempfile.TemporaryDirectory() as directory:
            extension_file = Path(directory) / "extensions"
            extension_file.write_text(extensions(purpose))
            return await self.__openssl([
                "x509", "-req",
                "-CA", str(settings.ca_cert), "-CAkey", str(settings.ca_key),
                "-days", str(settings.cert_days),
                "-set_serial", "0x" + secrets.token_hex(SERIAL_BYTES),
                "-extfile", str(extension_file),
            ], request)

    async def init(self) -> None:
        """The CA and control's own key and certificate. Refused when a CA is there already: it is never replaced."""
        settings = self.__settings
        if settings.ca_key.exists() or settings.ca_cert.exists():
            raise Refused(f"the CA is there already ({settings.ca_key}): it is never made again")
        for path in (settings.ca_key, settings.ca_cert, settings.server_key, settings.server_cert):
            path.parent.mkdir(mode=PRIVATE_DIR_MODE, parents=True, exist_ok=True)
        await self.__openssl([
            "req", "-x509", "-new", "-newkey", "ec", "-pkeyopt", EC_CURVE, "-noenc",
            "-keyout", str(settings.ca_key), "-out", str(settings.ca_cert),
            "-days", str(settings.ca_days), "-subj", f"/CN={CA_NAME}",
            "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign",
        ])
        os.chmod(settings.ca_key, PRIVATE_FILE_MODE)
        request = await self.__openssl([
            "req", "-new", "-newkey", "ec", "-pkeyopt", EC_CURVE, "-noenc",
            "-keyout", str(settings.server_key), "-subj", f"/CN={SERVER_NAME}",
        ])
        os.chmod(settings.server_key, PRIVATE_FILE_MODE)
        settings.server_cert.write_text(await self.__signed(request, Purpose.SERVER))

    async def sign(self, request: str, expected: Caller | None = None) -> str:
        """A node's (or the panel's) certificate for its request. Refused when the request's own signature does
        not hold, or its name is anything but one exit's number or the panel — or, when `expected` is given, anyone else."""
        if not self.__settings.ca_key.exists():
            raise Refused("CA ещё не создан: python -m awgscale.control ca-init")
        said = await self.__openssl(["req", "-noout", "-verify", "-subject", "-nameopt", "RFC2253"], request)
        subject = SUBJECT_RE.search(said)
        name = CLIENT_NAME_RE.match(subject["name"].strip()) if subject else None
        caller = Caller.named(name["common_name"]) if name else None
        if caller is None:
            raise Refused("в запросе сертификата должно быть одно имя: CN=<номер выхода> или CN=panel")
        if expected is not None and caller != expected:
            raise Refused(f"запрос сертификата назван {name['common_name'] if name else '?'}, а прислан для узла {expected.index}")
        return await self.__signed(request, Purpose.CLIENT)

    def ca_certificate(self) -> str:
        """The CA's certificate (PEM), as a node must have it. Refused when there is no CA."""
        try:
            return self.__settings.ca_cert.read_text()
        except OSError:
            raise Refused("CA ещё не создан: python -m awgscale.control ca-init") from None
