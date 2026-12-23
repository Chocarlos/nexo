from __future__ import annotations

import unittest

from nexo.plugin_schema import PluginManifest


def _valid_payload(**overrides) -> dict:
    base = {
        "name": "my_plugin",
        "version": "1.0.0",
        "description": "A test plugin",
        "author": "Tester",
        "commands": ["/my_command"],
        "requires": [],
    }
    base.update(overrides)
    return base


class TestPluginManifestFromObject(unittest.TestCase):
    def test_valid_dict_creates_manifest(self) -> None:
        manifest = PluginManifest.from_object(_valid_payload())
        self.assertEqual(manifest.name, "my_plugin")
        self.assertEqual(manifest.version, "1.0.0")
        self.assertEqual(manifest.author, "Tester")
        self.assertEqual(manifest.commands, ("/my_command",))

    def test_existing_manifest_instance_passes_through(self) -> None:
        original = PluginManifest.from_object(_valid_payload())
        result = PluginManifest.from_object(original)
        self.assertIs(result, original)

    def test_invalid_type_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            PluginManifest.from_object("not a dict")

    def test_none_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            PluginManifest.from_object(None)

    def test_requires_defaults_to_empty_tuple(self) -> None:
        payload = _valid_payload()
        del payload["requires"]
        manifest = PluginManifest.from_object(payload)
        self.assertEqual(manifest.requires, ())

    def test_requires_populated(self) -> None:
        manifest = PluginManifest.from_object(_valid_payload(requires=["dep_a", "dep_b"]))
        self.assertIn("dep_a", manifest.requires)

    def test_commands_stripped(self) -> None:
        manifest = PluginManifest.from_object(_valid_payload(commands=["  /cmd  "]))
        self.assertIn("/cmd", manifest.commands)

    def test_multiple_commands(self) -> None:
        manifest = PluginManifest.from_object(_valid_payload(commands=["/cmd1", "/cmd2"]))
        self.assertEqual(len(manifest.commands), 2)

    def test_to_dict_exposes_manifest_fields(self) -> None:
        manifest = PluginManifest.from_object(_valid_payload(commands=["/cmd1", "/cmd2"], requires=["dep"]))
        payload = manifest.to_dict()
        self.assertEqual(payload["name"], "my_plugin")
        self.assertEqual(payload["commands"], ["/cmd1", "/cmd2"])
        self.assertEqual(payload["requires"], ["dep"])


class TestPluginManifestValidate(unittest.TestCase):
    def test_missing_name_raises(self) -> None:
        with self.assertRaisesRegex(ValueError, "name"):
            PluginManifest.from_object(_valid_payload(name=""))

    def test_missing_version_raises(self) -> None:
        with self.assertRaisesRegex(ValueError, "version"):
            PluginManifest.from_object(_valid_payload(version=""))

    def test_missing_description_raises(self) -> None:
        with self.assertRaisesRegex(ValueError, "description"):
            PluginManifest.from_object(_valid_payload(description=""))

    def test_missing_author_raises(self) -> None:
        with self.assertRaisesRegex(ValueError, "author"):
            PluginManifest.from_object(_valid_payload(author=""))

    def test_empty_commands_list_raises(self) -> None:
        with self.assertRaisesRegex(ValueError, "commands"):
            PluginManifest.from_object(_valid_payload(commands=[]))

    def test_commands_all_empty_strings_raises(self) -> None:
        with self.assertRaisesRegex(ValueError, "commands"):
            PluginManifest.from_object(_valid_payload(commands=["", "  "]))

    def test_valid_manifest_does_not_raise(self) -> None:
        manifest = PluginManifest.from_object(_valid_payload())
        manifest.validate()

    def test_manifest_is_frozen(self) -> None:
        manifest = PluginManifest.from_object(_valid_payload())
        with self.assertRaises((AttributeError, TypeError)):
            manifest.name = "other"  # type: ignore[misc]


if __name__ == "__main__":
    unittest.main()
