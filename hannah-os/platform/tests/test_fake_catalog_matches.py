"""The planner's tests use a fake broker with its own catalog; it must say what the real one says."""
import unittest

import hannah_os.catalog  # noqa: F401
from hannah_os.actions import REGISTRY

from tests.fakes import CATALOG


class FakeCatalogMatchesReal(unittest.TestCase):
    def test_same_ids_risks_and_parameter_names(self):
        for fake in CATALOG:
            real = REGISTRY.get(fake["id"])
            self.assertIsNotNone(real, f"{fake['id']} isn't a real action")
            self.assertEqual(fake["risk"], real.risk.value, fake["id"])
            self.assertEqual(set(fake["params"].get("properties", {})), set(real.params.get("properties", {})), fake["id"])
            self.assertEqual(set(fake["params"].get("required", [])), set(real.params.get("required", [])), fake["id"])


if __name__ == "__main__":
    unittest.main()
