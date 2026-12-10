"""Windows Runtime classes that a Wine fix adds are registered in older prefixes (#48)."""
import tempfile, unittest
from pathlib import Path
from unittest import mock

from vstenv import winefixes

LANGUAGE = ("[Software\\\\Microsoft\\\\WindowsRuntime\\\\ActivatableClassId\\\\Windows.Globalization.Language] 1794089470\n"
            "\"DllPath\"=\"C:\\\\windows\\\\system32\\\\windows.globalization.dll\"\n")
CALENDAR = LANGUAGE.replace("Windows.Globalization.Language", "Windows.Globalization.Calendar")


class FakePrefix:
    def __init__(self, root: Path, system_reg: str):
        self.path = root; self.build = object()
        (root / "system.reg").write_text(system_reg)
        self.imported, self.registry = [], {}
    def reg_import_values(self, values, name=""):
        self.imported.append(values)
        for key, vals in values.items(): self.registry[key] = {n: d for n, (_k, d) in vals.items()}
        return 0
    def reg_query(self, key):
        return self.registry.get(key, {})


class ClassesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name)
    def tearDown(self):
        self.tmp.cleanup()

    def test_a_prefix_older_than_the_fix_gets_the_class(self):
        p = FakePrefix(self.root, LANGUAGE)
        with mock.patch.object(winefixes, "has", return_value=True):
            self.assertEqual(winefixes.missing_classes(p), ["Windows.Globalization.Calendar"])
            self.assertEqual(winefixes.register_classes(p), ["Windows.Globalization.Calendar"])
        key = winefixes.CLASS_KEY + "\\Windows.Globalization.Calendar"
        self.assertEqual(p.imported, [{key: {"DllPath": ("REG_SZ", "C:\\windows\\system32\\windows.globalization.dll")}}])

    def test_a_registered_class_is_left_alone(self):
        p = FakePrefix(self.root, LANGUAGE + CALENDAR)
        with mock.patch.object(winefixes, "has", return_value=True):
            self.assertEqual(winefixes.register_classes(p), [])
        self.assertEqual(p.imported, [])

    def test_no_class_without_its_fix(self):
        """Stock Wine has no Calendar: a key would point combase at a DLL without it."""
        p = FakePrefix(self.root, LANGUAGE)
        with mock.patch.object(winefixes, "has", return_value=False):
            self.assertEqual(winefixes.register_classes(p), [])
        self.assertEqual(p.imported, [])


if __name__ == "__main__":
    unittest.main()
