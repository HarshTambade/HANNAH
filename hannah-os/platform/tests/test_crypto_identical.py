import base64
import os
import unittest

from hannah_os.crypto import canonical, ed25519, public_key_pem

HERE = os.path.dirname(os.path.abspath(__file__))
OURS = os.path.join(HERE, "..", "hannah_os", "crypto", "ed25519.py")
ROBOT_OS = os.path.join(HERE, "..", "..", "..", "robot-os", "src", "hannah_robot_os", "updates", "ed25519.py")


class CryptoCopyTest(unittest.TestCase):
    def test_byte_for_byte_copy_of_robot_os(self):
        with open(OURS, "rb") as ours, open(ROBOT_OS, "rb") as theirs:
            self.assertEqual(ours.read(), theirs.read(), "hannah_os/crypto/ed25519.py drifted from robot-os's copy")

    def test_rfc8032_vector_1(self):
        secret = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        public = ed25519.public_key(secret)
        self.assertEqual(public.hex(), "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        signature = ed25519.sign(secret, b"")
        self.assertEqual(signature.hex(), "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
        self.assertTrue(ed25519.verify(public, b"", signature))
        self.assertFalse(ed25519.verify(public, b"x", signature))

    def test_pem_round_trip_and_canonical(self):
        public = ed25519.public_key(bytes(32))
        self.assertEqual(ed25519.public_key_from_pem(public_key_pem(public)), public)
        self.assertEqual(canonical({"b": [1, 2.5, True, None], "a": "é"}), '{"a":"é","b":[1,2.5,true,null]}')
        self.assertTrue(base64.b64decode(public_key_pem(public).splitlines()[1]).startswith(ed25519.SPKI_PREFIX))


if __name__ == "__main__":
    unittest.main()
