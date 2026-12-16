# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Exercise compiler path mapping and inspect the two locally signed Android packages."""

from io import BytesIO
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import native_build
import ui_payload


RULES = "res/xml/data_extraction_rules.xml"
LOCALES = "res/xml/locales_config.xml"
LANGUAGES = ("en", "ru")
SCOPES = ("cloud-backup", "device-transfer")
DOMAINS = ("root", "file", "database", "sharedpref", "external",
           "device_root", "device_file", "device_database", "device_sharedpref")


def check_services(manifest, preview, ids):
    """Resolve the compiled component names and require both Android binding permissions."""
    blocks = re.findall(r"(?ms)^ {10}E: service [^\n]*\n(.*?)(?=^ {0,10}E: |\Z)", manifest)
    if len(blocks) != 2:
        raise ValueError("Unexpected Android services")
    prefix = "org.keystone.net." if preview else "."
    services = {}
    for block in blocks:
        names = re.findall(r':name\(0x[0-9a-f]+\)="([^"]+)"', block)
        permissions = re.findall(r'(?m)^ {12}A: [^\n]*:permission\(0x[0-9a-f]+\)="([^"]+)"', block)
        if (not names or len(permissions) != 1
                or not re.search(r"(?m)^ {12}A: [^\n]*:exported\(0x[0-9a-f]+\)=true$", block)):
            raise ValueError("Missing Android service restrictions")
        services[names[0]] = (permissions[0], names[1:])
        if names[0] == prefix + "ModeTileService":
            icon = re.search(r"(?m):icon\(0x[0-9a-f]+\)=@(0x[0-9a-f]+)$", block)
            label = re.findall(r':label\(0x[0-9a-f]+\)="([^"]+)"', block)
            target = "keystone_preview_mark" if preview else "keystone_mark"
            if (not icon or ids.get(icon[1]) != "drawable/" + target
                    or label != ["Keystone Preview" if preview else "Keystone"]):
                raise ValueError("Wrong Android tile identity")
    if services != {
            prefix + "ModeTileService": ("android.permission.BIND_QUICK_SETTINGS_TILE",
                                         ["android.service.quicksettings.action.QS_TILE"]),
            prefix + "KeystoneVpnService": ("android.permission.BIND_VPN_SERVICE",
                                            ["android.net.VpnService", "android.net.VpnService.SUPPORTS_ALWAYS_ON"])}:
        raise ValueError("Unexpected Android service or binding permission")


def check_resources(apk):
    """Inspect compiled AAPT2 resources, including the manifest's reference."""
    tool = Path(os.environ["ANDROID_HOME"]) / "build-tools/35.0.0/aapt2"

    def dump(what, *args):
        return subprocess.check_output([tool, "dump", what, apk, *args], text=True)

    manifest = dump("xmltree", "--file", "AndroidManifest.xml")
    resources = dump("resources")
    # AAPT2 renames the manifest package, but its resource table retains the
    # Java package name. Check the launcher and both platform variants by ID.
    package = re.search(r'A: package="([^"]+)"', manifest)
    icon = re.search(r":icon\(0x[0-9a-f]+\)=@(0x[0-9a-f]+)$", manifest, re.M)
    icons = {"org.keystone.net": ("keystone", "launcher_main"),
             "org.keystone.net.preview": ("keystone_preview", "launcher_preview")}
    if not package or package[1] not in icons or not icon:
        raise ValueError("Missing Android launcher identity")
    name, color = icons[package[1]]
    ids = dict(re.findall(r"resource (0x[0-9a-f]+) (\w+/\w+)", resources))
    check_services(manifest, name == "keystone_preview", ids)
    if ids.get(icon[1]) != "mipmap/" + name:
        raise ValueError("Wrong launcher icon for Android package")
    mark = "drawable/" + name + "_mark"
    for api, layers in [(26, [mark]), (33, [mark, mark])]:
        adaptive = dump("xmltree", "--file", f"res/mipmap-anydpi-v{api}/{name}.xml")
        refs = re.findall(r":drawable\(0x[0-9a-f]+\)=@(0x[0-9a-f]+)$", adaptive, re.M)
        if ([ids.get(r) for r in refs] != ["color/" + color, *layers] or
                ("E: monochrome " in adaptive) != (api == 33)):
            raise ValueError("Wrong adaptive or monochrome launcher resources")
    for attribute in ("allowBackup", "fullBackupContent"):
        if not re.search(rf":{attribute}\(0x[0-9a-f]+\)=false$", manifest, re.M):
            raise ValueError("Backup must be disabled in the APK")
    rule = re.search(r":dataExtractionRules\(0x[0-9a-f]+\)=@(0x[0-9a-f]+)$", manifest, re.M)
    if not rule or ids.get(rule[1]) != "xml/data_extraction_rules":
        raise ValueError("Missing data extraction policy in the APK")
    tree = dump("xmltree", "--file", RULES)
    # The pinned build tools emit depth and type before the element or attribute.
    actual = [line.split(" (", 1)[0].rstrip() for line in tree.splitlines() if line.strip()]
    expected = ["E: data-extraction-rules"]
    for scope in SCOPES:
        expected.append(f"    E: {scope}")
        for domain in DOMAINS:
            expected.extend(["        E: exclude", f'          A: domain="{domain}"', '          A: path="."'])
    if actual != expected:
        raise ValueError("Unexpected backup or device transfer scope in the APK")
    reference = re.search(r":localeConfig\(0x[0-9a-f]+\)=@(0x[0-9a-f]+)$", manifest, re.M)
    if not reference or ids.get(reference[1]) != "xml/locales_config":
        raise ValueError("Missing Android language selection in the APK")
    tree = dump("xmltree", "--file", LOCALES)
    items = re.findall(r"^\s*E: ([\w-]+) ", tree, re.M)
    names = re.findall(r':name\(0x[0-9a-f]+\)="([^"]+)"', tree)
    if items != ["locale-config", "locale", "locale"] or tuple(names) != LANGUAGES:
        raise ValueError("Unexpected Android language list in the APK")


class ServiceTests(unittest.TestCase):
    def test_binding_permissions_belong_to_services_only(self):
        manifest = ElementTree.parse(native_build.ANDROID / "AndroidManifest.xml")
        prefix = "{http://schemas.android.com/apk/res/android}"
        actual = {service.get(prefix + "name"): service.get(prefix + "permission")
                  for service in manifest.findall("application/service")}
        self.assertEqual(actual, {".ModeTileService": "android.permission.BIND_QUICK_SETTINGS_TILE",
                                  ".KeystoneVpnService": "android.permission.BIND_VPN_SERVICE"})
        permissions = {node.get(prefix + "name") for node in manifest.findall("uses-permission")}
        self.assertTrue(permissions.isdisjoint(actual.values()))
        self.assertNotIn("android.permission.FOREGROUND_SERVICE_DATA_SYNC", permissions)


class StorageTests(unittest.TestCase):
    def test_cloud_and_device_transfer_exclude_all_storage(self):
        rules = ElementTree.parse(native_build.ANDROID / RULES).getroot()
        self.assertEqual(rules.tag, "data-extraction-rules")
        self.assertCountEqual([scope.tag for scope in rules], SCOPES)
        for scope in rules:
            self.assertCountEqual([(element.tag, element.attrib) for element in scope],
                                  [("exclude", {"domain": domain, "path": "."}) for domain in DOMAINS])


class LocaleTests(unittest.TestCase):
    def test_language_picker_matches_the_client(self):
        android = "{http://schemas.android.com/apk/res/android}"
        manifest = ElementTree.parse(native_build.ANDROID / "AndroidManifest.xml").getroot()
        self.assertEqual(manifest.find("application").get(android + "localeConfig"), "@xml/locales_config")
        locales = ElementTree.parse(native_build.ANDROID / LOCALES).getroot()
        self.assertEqual(locales.tag, "locale-config")
        self.assertEqual([(item.tag, item.attrib) for item in locales],
                         [("locale", {android + "name": language}) for language in LANGUAGES])


class PathTests(unittest.TestCase):
    def test_local_registry_and_vendor_names(self):
        net = Path("/private build/net")
        packages = [
            dict(source=None, manifest_path=str(net / "platforms/android/native/Cargo.toml")),
            dict(source="registry", name="aaa", version="1.1.0",
                 manifest_path="/local/cache/aaa-1.1.0/Cargo.toml"),
            dict(source="registry", name="bbb", version="0.3.1",
                 manifest_path="/private build/net/vendor/bbb/Cargo.toml"),
        ]
        self.assertEqual(native_build.path_flags(packages, net), [
            "--remap-path-prefix=/local/cache=/rust-deps",
            "--remap-path-prefix=/private build/net=/keystone/net",
            "--remap-path-prefix=/private build/net/vendor/bbb=/rust-deps/bbb-0.3.1",
        ])

    @patch("native_build.subprocess.check_output", return_value=b'{"packages":[]}')
    def test_cargo_flags_keep_target_configuration_and_environment(self, run):
        target = native_build.TARGETS[0]
        args = native_build.compile_command(target, ["test", "--no-run"], {})
        self.assertIn("--locked", args)
        self.assertEqual(args[:3], ["cargo", "test", "--no-run"])
        self.assertIn("--filter-platform", run.call_args.args[0])
        self.assertEqual(args[-2], "--config")
        self.assertTrue(args[-1].startswith("build.rustflags="))
        self.assertTrue(json.loads(args[-1].split("=", 1)[1])[0].endswith("=/keystone/net"))
        for env, expected in [
            (dict(RUSTFLAGS="-C opt-level=2"), ["-C", "opt-level=2"]),
            (dict(RUSTFLAGS="ignored", CARGO_ENCODED_RUSTFLAGS="-L\x1fa b"), ["-L", "a b"]),
            (dict(CARGO_ENCODED_RUSTFLAGS=""), []),
        ]:
            args = native_build.compile_command(target, ["build"], env)
            self.assertNotIn("--config", args)
            flags = env["CARGO_ENCODED_RUSTFLAGS"].split("\x1f")
            self.assertEqual(flags[:-1], expected)
            self.assertTrue(flags[-1].endswith("=/keystone/net"))

    def test_control_characters_cannot_create_extra_compiler_arguments(self):
        with self.assertRaises(ValueError):
            native_build.path_flags([], Path("/private\x1fargument"))


class UiPayloadTests(unittest.TestCase):
    @staticmethod
    def package(*, omit=(), changes=None):
        stream = BytesIO()
        entries = {key: key.encode() for key in ui_payload.UI | ui_payload.LIBRARIES}
        entries["META-INF/TEST.SF"] = b"signature metadata"
        entries.update(changes or {})
        with zipfile.ZipFile(stream, "w") as apk:
            for name, content in entries.items():
                if name not in omit:
                    apk.writestr(name, content)
        return stream

    def test_exports_exact_tested_ui_including_icons_and_language_config(self):
        with tempfile.TemporaryDirectory() as root, patch("builtins.print"):
            apk = Path(root) / "tested.apk"
            destination = Path(root) / "ui"
            apk.write_bytes(self.package().getvalue())
            digest = hashlib.sha256(apk.read_bytes()).hexdigest()
            ui_payload.export_ui(apk, digest, destination)
            saved = {str(p.relative_to(destination)): p.read_bytes() for p in destination.rglob("*") if p.is_file()}
            self.assertEqual(saved, {name: name.encode() for name in ui_payload.UI})
            self.assertIn(LOCALES, saved)
            self.assertIn(RULES, saved)
            self.assertIn("res/mipmap-anydpi-v33/keystone_preview.xml", saved)
            self.assertIn("res/drawable/keystone_mark.xml", saved)
            self.assertEqual(len(saved), 11)
            with self.assertRaises(FileExistsError):
                ui_payload.export_ui(apk, digest, destination)

    def test_refuses_changed_incomplete_or_personalized_input_before_creating_artifact(self):
        with tempfile.TemporaryDirectory() as root:
            apk = Path(root) / "tested.apk"
            destination = Path(root) / "ui"
            apk.write_bytes(self.package().getvalue())
            with self.assertRaisesRegex(ValueError, "changed"):
                ui_payload.export_ui(apk, "a" * 64, destination)
            for stream in (self.package(omit=[LOCALES]), self.package(changes={RULES: b""}),
                           self.package(changes={"assets/keystone-peer.txt": b"contact"}),
                           self.package(changes={"META-INF/operator.txt": b"unexpected data"}),
                           self.package(changes={"../file": b"outside"})):
                apk.write_bytes(stream.getvalue())
                with self.assertRaisesRegex(ValueError, "unconfigured"):
                    ui_payload.export_ui(apk, hashlib.sha256(apk.read_bytes()).hexdigest(), destination)
                self.assertFalse(destination.exists())

    def test_re_signing_preserves_all_entries_and_variants_change_only_the_manifest(self):
        main = self.package()
        preview = self.package(changes={"AndroidManifest.xml": b"Preview"})
        ui_payload.compare(main, preview, variants=True)
        ui_payload.compare(main, self.package(changes={"META-INF/TEST.SF": b"new"}), variants=False)
        with self.assertRaises(ValueError):
            ui_payload.compare(main, preview, variants=False)
        with self.assertRaises(ValueError):
            ui_payload.compare(main, main, variants=True)
        for name in (LOCALES, "res/drawable/keystone_mark.xml", "lib/arm64-v8a/libkeystone_android.so"):
            with self.assertRaises(ValueError):
                ui_payload.compare(main, self.package(changes={name: b"modified"}), variants=False)


class ArchiveTests(unittest.TestCase):
    @staticmethod
    def apk(*, payload=b"/rust-deps/a-1.0/src/lib.rs", extra=b"", year=1980,
            abis=("arm64-v8a", "x86_64")):
        stream = BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            for abi in abis:
                entry = zipfile.ZipInfo("lib/" + abi + "/libkeystone_android.so",
                                        (year, 1, 1, 0, 0, 0))
                entry.extra = extra
                archive.writestr(entry, payload)
        return stream

    def test_both_libraries_must_be_present(self):
        native_build.check_archive(self.apk())
        with self.assertRaisesRegex(ValueError, "both Android libraries"):
            native_build.check_archive(self.apk(abis=("x86_64",)))

    def test_local_paths_are_rejected_without_printing_them(self):
        for prefix in (b"/private/.cargo/registry/", os.fsencode(native_build.ANDROID) + b"/"):
            with self.assertRaisesRegex(ValueError, "Local source path") as failure:
                native_build.check_archive(self.apk(payload=prefix + b"secret/src/lib.rs"))
            self.assertNotIn("secret", str(failure.exception))

    def test_timestamps_and_host_owner_metadata_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "archive time"):
            native_build.check_archive(self.apk(year=2026))
        for field in (b"UT", b"UX", b"Ux", b"ux"):
            with self.assertRaisesRegex(ValueError, "timestamp or owner"):
                native_build.check_archive(self.apk(extra=b"AB\x01\0X" + field + b"\0\0"))


if __name__ == "__main__":
    for apk in sys.argv[1:]:
        native_build.check_archive(apk)
        check_resources(apk)
    unittest.main(argv=sys.argv[:1])
