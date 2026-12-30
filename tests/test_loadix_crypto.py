import hashlib

import pytest

ecdsa = pytest.importorskip("ecdsa", reason="needs the 'loadix' extra")

from turnsolver.addons.loadix.crypto import bip39_seed, bip39_sign_challenge  # noqa: E402

# Public BIP39 test vector, not a real account.
MNEMONIC = "abandon " * 11 + "about"
CHALLENGE = hashlib.sha256(b"challenge").hexdigest()


def test_seed_matches_the_bip39_vector():
    assert bip39_seed(MNEMONIC, "TREZOR").hex().startswith("c55257c360c07c72029aebc1b53c05ed")
    assert bip39_seed("  " + MNEMONIC.upper().replace(" ", "  ")) == bip39_seed(MNEMONIC)


@pytest.mark.parametrize("index", range(8))
def test_signature_verifies_and_is_low_s(index):
    challenge = hashlib.sha256(bytes([index])).hexdigest()
    pubkey, signature = bip39_sign_challenge(MNEMONIC, challenge)
    assert len(signature) == 128
    assert len(pubkey) == 66 and pubkey[:2] in {"02", "03"}
    assert int(signature[64:], 16) <= ecdsa.SECP256k1.order // 2
    key = ecdsa.VerifyingKey.from_string(bytes.fromhex(pubkey), curve=ecdsa.SECP256k1)
    assert key.verify_digest(bytes.fromhex(signature), bytes.fromhex(challenge))


def test_signature_is_deterministic():
    assert bip39_sign_challenge(MNEMONIC, CHALLENGE) == bip39_sign_challenge(MNEMONIC, CHALLENGE)


def test_challenge_must_be_32_bytes():
    with pytest.raises(ValueError):
        bip39_sign_challenge(MNEMONIC, "ab")
