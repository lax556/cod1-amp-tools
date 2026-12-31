"""Regression tests for managed and manually supplied extension selection."""

import hashlib
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "wrapper", Path(__file__).resolve().parents[1] / "name-sync-wrapper.py"
)
wrapper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wrapper)


class ExtensionSelectionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tools = Path(directory.name)
        self.enterContext(patch.object(wrapper, "__file__", str(self.tools / "wrapper.py")))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.elf = b"\x7fELF\x01\x01" + b"\0" * 10 + b"\x03\x00\x03\x00"
        self.digest = hashlib.sha256(self.elf).hexdigest()
        self.enterContext(patch.object(wrapper, "MANAGED_NATIVE_GUARD_SHA256", self.digest))

    def test_disabled_leaves_both_libraries_unused(self):
        for name in ("server-extension.so", "amp-native-guard.so"):
            (self.tools / name).write_bytes(self.elf)
        os.environ["COD1_NATIVE_EXTENSION_ENABLED"] = "0"
        os.environ["COD1_NATIVE_EXTENSION_SHA256"] = self.digest
        result = wrapper.game_environment()
        self.assertNotIn("LD_PRELOAD", result)
        self.assertNotIn("COD1_NATIVE_EXTENSION_ENABLED", result)
        self.assertNotIn("COD1_NATIVE_EXTENSION_SHA256", result)

    def test_bootstrap_can_use_managed_guard_when_main_is_disabled(self):
        managed = self.tools / "amp-native-guard.so"
        managed.write_bytes(self.elf)
        os.environ["COD1_NATIVE_EXTENSION_ENABLED"] = "0"
        os.environ["COD1_HIDE_DISCOVERY"] = "1"
        self.assertNotIn("COD1_HIDE_DISCOVERY", wrapper.game_environment())
        self.assertNotIn("LD_PRELOAD", wrapper.game_environment())
        self.assertEqual(wrapper.game_environment(force_managed=True)["LD_PRELOAD"], str(managed))
    def test_uploaded_mode_uses_existing_filename_and_checksum(self):
        custom = self.tools / "server-extension.so"
        custom.write_bytes(self.elf)
        (self.tools / "amp-native-guard.so").write_bytes(b"not the selected file")
        os.environ["COD1_NATIVE_EXTENSION_ENABLED"] = "1"
        os.environ["COD1_NATIVE_EXTENSION_SHA256"] = self.digest
        self.assertEqual(wrapper.game_environment()["LD_PRELOAD"], str(custom))

    def test_managed_mode_uses_pinned_library_even_with_custom_checksum(self):
        managed = self.tools / "amp-native-guard.so"
        managed.write_bytes(self.elf)
        (self.tools / "server-extension.so").write_bytes(b"keep custom file intact")
        os.environ["COD1_NATIVE_EXTENSION_ENABLED"] = "managed"
        os.environ["COD1_NATIVE_EXTENSION_SHA256"] = "unused custom checksum"
        self.assertEqual(wrapper.game_environment()["LD_PRELOAD"], str(managed))

    def test_missing_managed_library_directs_user_to_update(self):
        os.environ["COD1_NATIVE_EXTENSION_ENABLED"] = "managed"
        with self.assertRaisesRegex(RuntimeError, "Run AMP Update"):
            wrapper.game_environment()

    def test_modified_managed_library_fails_before_loading(self):
        (self.tools / "amp-native-guard.so").write_bytes(self.elf + b"modified")
        os.environ["COD1_NATIVE_EXTENSION_ENABLED"] = "managed"
        with self.assertRaisesRegex(RuntimeError, "checksum does not match"):
            wrapper.game_environment()

    def test_conflicting_preload_is_rejected(self):
        (self.tools / "amp-native-guard.so").write_bytes(self.elf)
        os.environ["COD1_NATIVE_EXTENSION_ENABLED"] = "managed"
        os.environ["LD_PRELOAD"] = "other.so"
        with self.assertRaisesRegex(RuntimeError, "LD_PRELOAD"):
            wrapper.game_environment()


if __name__ == "__main__":
    unittest.main()
