import base64
import importlib.util
import json
import pathlib
import sys
import types
import unittest


class _Window:
    def setProperty(self, *_args): pass
    def clearProperty(self, *_args): pass


def load_installer():
    xbmc = types.SimpleNamespace(
        LOGINFO=1, LOGWARNING=2, LOGERROR=3,
        log=lambda *_args: None,
        getSkinDir=lambda: "skin.estuary",
        getCondVisibility=lambda *_args: False,
        Monitor=lambda: object(),
    )
    xbmcaddon = types.SimpleNamespace(Addon=lambda _addon_id: types.SimpleNamespace(setSetting=lambda *_args: None))
    xbmcgui = types.SimpleNamespace(Window=lambda *_args: _Window())
    xbmcvfs = types.SimpleNamespace(translatePath=lambda value: value, exists=lambda *_args: False)
    modules = {"xbmc": xbmc, "xbmcaddon": xbmcaddon, "xbmcgui": xbmcgui, "xbmcvfs": xbmcvfs}
    old = {name: sys.modules.get(name) for name in modules}
    sys.modules.update(modules)
    try:
        path = pathlib.Path(__file__).parents[1] / "default.py"
        spec = importlib.util.spec_from_file_location("duskmate_installer_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        for name, value in old.items():
            if value is None: sys.modules.pop(name, None)
            else: sys.modules[name] = value


class ConfigurationBackupTest(unittest.TestCase):
    def encode(self, value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    def test_restore_applies_allowlisted_settings_and_reactivates_backed_duskmate_skin(self):
        installer = load_installer()
        written = []
        activated = []
        installer.DUSKMATE_PACKAGES = ("skin.duskmate",)
        installer.installed_version = lambda addon_id: "0.3.7" if addon_id == "skin.duskmate" else ""
        installer.xbmcaddon.Addon = lambda addon_id: types.SimpleNamespace(
            setSetting=lambda key, value: written.append((addon_id, key, value))
        )
        installer.activate_skin = lambda _monitor: activated.append(True) or True
        payload = {
            "format": "duskmate-kodi-configuration", "schema": 1,
            "components": {"skin.duskmate": {"settings": {"clock": "24h"}}},
            "kodi": {"skin": "skin.duskmate"},
        }

        self.assertTrue(installer.restore_duskmate_configuration(self.encode(payload)))
        self.assertEqual([("skin.duskmate", "clock", "24h")], written)
        self.assertEqual([True], activated)

    def test_restore_never_activates_a_non_duskmate_skin(self):
        installer = load_installer()
        installer.DUSKMATE_PACKAGES = ()
        installer.installed_version = lambda _addon_id: "0.3.7"
        activated = []
        installer.activate_skin = lambda _monitor: activated.append(True) or True
        payload = {
            "format": "duskmate-kodi-configuration", "schema": 1,
            "components": {}, "kodi": {"skin": "skin.estuary"},
        }

        self.assertTrue(installer.restore_duskmate_configuration(self.encode(payload)))
        self.assertEqual([], activated)


if __name__ == "__main__":
    unittest.main()
