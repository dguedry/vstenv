import tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from vstenv import runtime, yabridge

def prefix(reg: str):
    d = Path(tempfile.mkdtemp())
    (d / "system.reg").write_text("WINE REGISTRY Version 2\n\n" + reg)
    return SimpleNamespace(path=d)

def key(name, value):
    return f'[{name.replace(chr(92), chr(92) * 2)}] 1790729638\n#time=1\n"VSTPluginsPath"="{value.replace(chr(92), chr(92) * 2)}"\n\n'

class Vst2PathsTest(unittest.TestCase):
    def test_new_prefix_gets_two_folders(self):
        self.assertEqual(runtime.vst2_path_changes(prefix("")),
                         {runtime.VST2_KEY_64: runtime.VST2_64, runtime.VST2_KEY_32: runtime.VST2_32})

    def test_old_same_folders_are_split(self):
        # XLN's Online Installer: "The 64-bit and 32-bit paths are the same"
        p = prefix(key(r"Software\VST", runtime.VST2_64) + key(r"Software\Wow6432Node\VST", runtime.VST2_64))
        self.assertEqual(runtime.vst2_path_changes(p), {runtime.VST2_KEY_32: runtime.VST2_32})

    def test_chosen_folders_are_kept(self):
        p = prefix(key(r"Software\VST", r"D:\VST64") + key(r"Software\Wow6432Node\VST", r"D:\VST32"))
        self.assertEqual(runtime.vst2_path_changes(p), {})

    def test_split_folders_are_kept(self):
        p = prefix(key(r"Software\VST", runtime.VST2_64) + key(r"Software\Wow6432Node\VST", runtime.VST2_32))
        self.assertEqual(runtime.vst2_path_changes(p), {})

    def test_32_bit_folder_is_scanned(self):
        rel = runtime.VST2_32.split("\\", 1)[1].replace("\\", "/")
        self.assertIn(rel, yabridge.STANDARD_DIRS)

if __name__ == "__main__": unittest.main()
