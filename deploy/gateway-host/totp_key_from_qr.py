"""Take the TOTP key out of a QR screenshot and put it on the clipboard, without printing it.

Reads a Google Authenticator export QR (otpauth-migration://) or a plain otpauth://totp QR.
Prints only the entry's issuer and name and the code it makes now, to compare with the phone.

    python3 -I totp_key_from_qr.py ~/Desktop/qr.png
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import struct
import subprocess
import sys
import time
from urllib.parse import parse_qs, unquote, urlparse


def varint(buf: bytes, i: int) -> tuple[int, int]:
    shift = value = 0
    while True:
        b = buf[i]
        i += 1
        value |= (b & 0x7F) << shift
        if not b & 0x80:
            return value, i
        shift += 7


def fields(buf: bytes) -> list[tuple[int, int | bytes]]:
    out: list[tuple[int, int | bytes]] = []
    i = 0
    while i < len(buf):
        key, i = varint(buf, i)
        num, wire = key >> 3, key & 7
        if wire == 0:
            v, i = varint(buf, i)
            out.append((num, v))
        elif wire == 2:
            n, i = varint(buf, i)
            out.append((num, buf[i : i + n]))
            i += n
        else:
            raise SystemExit(f"unexpected protobuf wire type {wire}")
    return out


def entries(text: str) -> list[dict[str, object]]:
    url = urlparse(text)
    if url.scheme == "otpauth":
        q = parse_qs(url.query)
        return [{
            "secret": base64.b32decode(q["secret"][0].upper() + "=" * (-len(q["secret"][0]) % 8)),
            "name": unquote(url.path.lstrip("/")),
            "issuer": q.get("issuer", [""])[0],
            "type": 2 if url.netloc == "totp" else 1,
            "algorithm": 1, "digits": 1,
        }]
    if url.scheme != "otpauth-migration":
        raise SystemExit("this QR is not an authenticator QR")
    payload = base64.b64decode(parse_qs(url.query)["data"][0])
    found = []
    for num, value in fields(payload):
        if num != 1 or not isinstance(value, bytes):
            continue
        e: dict[str, object] = {"algorithm": 0, "digits": 0, "type": 0, "name": "", "issuer": ""}
        for n, v in fields(value):
            key = {1: "secret", 2: "name", 3: "issuer", 4: "algorithm", 5: "digits", 6: "type"}.get(n)
            if key is None:
                continue
            e[key] = v.decode() if key in ("name", "issuer") and isinstance(v, bytes) else v
        found.append(e)
    return found


def totp(secret: bytes, at: float) -> str:
    digest = hmac.new(secret, struct.pack(">Q", int(at // 30)), hashlib.sha1).digest()
    o = digest[-1] & 0x0F
    return f"{(struct.unpack('>I', digest[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    read = subprocess.run(["zbarimg", "-q", "--raw", sys.argv[1]], capture_output=True, text=True)
    codes = [line for line in read.stdout.splitlines() if line.strip()]
    if len(codes) != 1:
        raise SystemExit(f"expected one QR code in the picture, found {len(codes)}")
    found = entries(codes[0])
    if len(found) != 1:
        names = ", ".join(f"{e['issuer']}:{e['name']}" for e in found)
        raise SystemExit(f"the QR holds {len(found)} entries ({names}): export only the IBKR one")
    e = found[0]
    if e["type"] not in (0, 2) or e["algorithm"] not in (0, 1) or e["digits"] not in (0, 1):
        raise SystemExit(f"not a 6-digit SHA1 TOTP entry: {e['type']=} {e['algorithm']=} {e['digits']=}")
    secret = e["secret"]
    assert isinstance(secret, bytes)
    key = base64.b32encode(secret).decode().rstrip("=")
    subprocess.run(["pbcopy"], input=key, text=True, check=True)
    now = time.time()
    print(f"entry: {e['issuer']} / {e['name']}")
    print(f"the code it makes now: {totp(secret, now)} (changes in {30 - int(now) % 30} s)")
    print("compare it with the phone; the key itself is on the clipboard, not shown here")


if __name__ == "__main__":
    main()
