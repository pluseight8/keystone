#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Offline raw object sizes for migration planning. No KNP keys or network I/O."""

import hmac
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import mldsa, mlkem


def kem_sizes(private_type, public_type):
    private = private_type.generate()
    encoded = private.public_key().public_bytes_raw()
    public = public_type.from_public_bytes(encoded)
    shared, ciphertext = public.encapsulate()
    if len(shared) != 32 or not hmac.compare_digest(shared, private.decapsulate(ciphertext)):
        raise ValueError("ML-KEM round trip failed")
    return {"encapsulation_key": len(encoded), "ciphertext": len(ciphertext)}


def signature_sizes(private_type, public_type):
    message = b"Keystone offline signature sizing fixture"
    private = private_type.generate()
    encoded = private.public_key().public_bytes_raw()
    public = public_type.from_public_bytes(encoded)
    signature = private.sign(message)
    public.verify(signature, message)
    try:
        public.verify(signature, message + b".")
    except InvalidSignature:
        pass
    else:
        raise ValueError("ML-DSA accepted a different message")
    return {"verification_key": len(encoded), "signature": len(signature)}


def measure():
    # Keep the two primitives independent. These are not encoded wire messages.
    return {
        "raw_bytes": {
            "ML-KEM-768": kem_sizes(mlkem.MLKEM768PrivateKey, mlkem.MLKEM768PublicKey),
            "ML-KEM-1024": kem_sizes(mlkem.MLKEM1024PrivateKey, mlkem.MLKEM1024PublicKey),
            "ML-DSA-44": signature_sizes(mldsa.MLDSA44PrivateKey, mldsa.MLDSA44PublicKey),
            "ML-DSA-65": signature_sizes(mldsa.MLDSA65PrivateKey, mldsa.MLDSA65PublicKey),
            "ML-DSA-87": signature_sizes(mldsa.MLDSA87PrivateKey, mldsa.MLDSA87PublicKey),
        }
    }


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))
