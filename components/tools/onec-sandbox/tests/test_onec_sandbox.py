import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "runtime"))
from onec_sandbox import PolicyError, authorize, load_registry  # noqa: E402


class SandboxPolicyTests(unittest.TestCase):
    def registry(self):
        return {
            "schemaVersion": 1,
            "databases": [
                {"id": "tool-dev", "purpose": "tool-development", "connection": "test", "allowedOperations": ["query-read", "code-read"], "productionMarker": False},
                {"id": "copy", "purpose": "production-copy", "connection": "copy", "allowedOperations": ["query-read", "migration"], "productionMarker": False, "backupRequiredFor": ["migration"]},
                {"id": "prod", "purpose": "production", "connection": "prod", "allowedOperations": [], "productionMarker": True},
            ],
        }

    def test_tool_development_allows_read_code(self):
        self.assertTrue(authorize(self.registry(), "tool-dev", "code-read", False)["authorized"])

    def test_tool_development_rejects_write(self):
        with self.assertRaises(PolicyError):
            authorize(self.registry(), "tool-dev", "code-write", False)

    def test_production_is_always_rejected(self):
        with self.assertRaises(PolicyError):
            authorize(self.registry(), "prod", "query-read", False)

    def test_migration_requires_backup(self):
        with self.assertRaises(PolicyError):
            authorize(self.registry(), "copy", "migration", False)
        self.assertTrue(authorize(self.registry(), "copy", "migration", True)["authorized"])

    def test_registry_can_be_loaded_with_utf8_bom(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "registry.json"
            path.write_text(json.dumps(self.registry()), encoding="utf-8-sig")
            self.assertEqual(load_registry(path)["schemaVersion"], 1)


if __name__ == "__main__":
    unittest.main()
