"""Sign and verify canonical project events using an external owner-controlled SSH signing key."""

import json
from pathlib import Path
import subprocess
import tempfile


class InvalidSignature(ValueError):
    pass


NAMESPACE = "herdr-process-event-v1"


def canonical(event):
    return json.dumps(
        event,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode()


class Authority:
    def __init__(self, allowed_signers):
        self.allowed_signers = Path(allowed_signers).resolve(strict=True)

    def sign(self, event, key):
        result = subprocess.run(
            ["ssh-keygen", "-Y", "sign", "-n", NAMESPACE, "-f", str(key), "-"],
            input=canonical(event),
            capture_output=True,
            timeout=15,
            check=True,
        )
        return result.stdout.decode("ascii")

    def verify(self, event, signature, principal):
        if not isinstance(signature, str) or len(signature) > 16384:
            raise InvalidSignature("invalid signature size")
        with tempfile.NamedTemporaryFile() as proof:
            try:
                proof.write(signature.encode("ascii"))
            except UnicodeEncodeError as error:
                raise InvalidSignature("invalid signature encoding") from error
            proof.flush()
            result = subprocess.run(
                [
                    "ssh-keygen",
                    "-Y",
                    "verify",
                    "-f",
                    str(self.allowed_signers),
                    "-I",
                    principal,
                    "-n",
                    NAMESPACE,
                    "-s",
                    proof.name,
                ],
                input=canonical(event),
                capture_output=True,
                timeout=15,
            )
        if result.returncode:
            raise InvalidSignature("untrusted event signature")
