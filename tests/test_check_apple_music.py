"""Offline test: the developer token is a valid ES256 JWT with the claims MusicKit requires."""
import sys
from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import check_apple_music as cam


def test_developer_token_is_signed_es256_with_team_and_key(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())  # throwaway key, same type as Apple's .p8
    p8 = tmp_path / "AuthKey_TEST.p8"
    p8.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                     serialization.NoEncryption()))
    token = cam.developer_token("TEAM123456", "KEY1234567", p8, ttl_sec=600)

    assert jwt.get_unverified_header(token) == {"alg": "ES256", "kid": "KEY1234567", "typ": "JWT"}
    claims = jwt.decode(token, key.public_key(), algorithms=["ES256"])
    assert claims["iss"] == "TEAM123456" and claims["exp"] - claims["iat"] == 600
