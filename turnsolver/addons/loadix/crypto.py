"""BIP39 seed and secp256k1 challenge signature, as the Loadix login expects them.

``ecdsa`` (the ``loadix`` extra) is imported lazily. Nothing here logs.
"""

from __future__ import annotations

import hashlib
import unicodedata


def bip39_seed(mnemonic: str, passphrase: str = "") -> bytes:
    words = " ".join(unicodedata.normalize("NFKD", mnemonic).lower().split())
    salt = "mnemonic" + unicodedata.normalize("NFKD", passphrase)
    return hashlib.pbkdf2_hmac("sha512", words.encode(), salt.encode(), 2048, dklen=64)


def bip39_sign_challenge(mnemonic: str, challenge_hex: str) -> tuple[str, str]:
    """``(compressed public key, low-S r||s signature)``, both in hex.

    The 32 raw bytes of the challenge are signed as the digest, with a
    deterministic (RFC 6979, SHA-256) nonce.
    """
    from ecdsa import SECP256k1, SigningKey
    from ecdsa.util import sigencode_string

    digest = bytes.fromhex(challenge_hex)
    if len(digest) != 32:
        raise ValueError("the challenge must be 32 bytes")

    private = bytearray(bip39_seed(mnemonic)[:32])
    try:
        key = SigningKey.from_string(private, curve=SECP256k1)
        public_key = key.get_verifying_key().to_string("compressed").hex()
        signature = key.sign_digest_deterministic(
            digest, hashfunc=hashlib.sha256, sigencode=sigencode_string
        )
        del key
    finally:
        # Best effort: Python may keep other copies until they are collected.
        private[:] = bytes(len(private))

    order = SECP256k1.order
    s = int.from_bytes(signature[32:], "big")
    if s > order // 2:
        s = order - s
    return public_key, (signature[:32] + s.to_bytes(32, "big")).hex()
