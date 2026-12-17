import importlib.util
import pathlib
import sys
import types
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
SOURCE = ROOT / "addon" / "appModules" / "opencode-desktop.py"


def install_nvda_stubs(callbacks):
    api = types.ModuleType("api")
    api.getFocusObject = lambda: None
    sys.modules["api"] = api

    app_handler = types.ModuleType("appModuleHandler")
    app_handler.AppModule = type("AppModule", (), {})
    sys.modules["appModuleHandler"] = app_handler

    control_types = types.ModuleType("controlTypes")
    control_types.Role = types.SimpleNamespace(BUTTON=1, LINK=2)
    control_types.State = types.SimpleNamespace(FOCUSABLE=1)
    sys.modules["controlTypes"] = control_types

    core = types.ModuleType("core")
    core.callLater = lambda delay, callback, *args: callbacks.append(
        (callback, args)
    )
    sys.modules["core"] = core

    ui = types.ModuleType("ui")
    ui.message = lambda text: None
    sys.modules["ui"] = ui

    uia = types.ModuleType("UIAHandler")
    sys.modules["UIAHandler"] = uia


class BoundaryRefreshTests(unittest.TestCase):
    def setUp(self):
        self.callbacks = []
        install_nvda_stubs(self.callbacks)
        spec = importlib.util.spec_from_file_location("opencode_test_module", SOURCE)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.app = self.module.AppModule.__new__(self.module.AppModule)

        self.old = {"key": "activity:trigger", "text": "A trabalhar"}
        self.new = {"key": "activity:step-1", "text": "Executou um comando"}

        self.app._navigationActive = True
        self.app._pendingStart = None
        self.app._items = [self.old]
        self.app._index = 0
        self.app._selectedKey = self.old["key"]
        self.app._generation = 7
        self.app._refreshPending = False
        self.app._boundaryRefreshNotBefore = 0.0
        self.app._isPromptContext = lambda focus: False
        self.app._collectSnapshotGroups = lambda: ["fresh snapshot"]
        self.app._mergeSnapshotGroups = lambda snapshot, direction=None: setattr(
            self.app, "_items", [self.old, self.new]
        )
        self.announced = []
        self.app._announceEntry = lambda entry: self.announced.append(entry["text"])

    def test_down_at_end_defers_refresh_and_announces_new_step(self):
        gesture = types.SimpleNamespace(send=lambda: self.fail("gesture must be consumed"))
        self.app._move(gesture, 1)

        self.assertEqual(len(self.callbacks), 1)
        self.assertEqual(self.app._index, 0)
        self.assertEqual(self.announced, [])
        self.assertTrue(self.app._refreshPending)

        callback, args = self.callbacks.pop()
        callback(*args)

        self.assertEqual(self.app._index, 1)
        self.assertEqual(self.app._selectedKey, self.new["key"])
        self.assertEqual(self.announced, ["Executou um comando"])
        self.assertFalse(self.app._refreshPending)

    def test_stale_refresh_is_ignored_after_history_reset(self):
        self.app._refreshPending = True
        self.app._generation = 8
        self.app._refreshAtEnd(7)
        self.assertTrue(self.app._refreshPending)
        self.assertEqual(self.announced, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
