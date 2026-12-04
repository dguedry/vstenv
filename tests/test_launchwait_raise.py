import unittest

from vstenv import launchwait


class FakePrefix:
    """processes(exe) answers from a list of pid sets, one per call."""
    def __init__(self, seq):
        self.seq = list(seq)
    def processes(self, exe):
        pids = self.seq.pop(0) if len(self.seq) > 1 else self.seq[0]
        return [(pid, exe) for pid in pids]


class Clock:
    def __init__(self): self.t = 0.0
    def now(self): return self.t
    def sleep(self, s): self.t += s


class RaiseIfAlreadyRunning(unittest.TestCase):
    def run_it(self, seq, windowed, before={10}):
        clock, cmds = Clock(), []
        done = launchwait.raise_if_already_running(
            FakePrefix(seq), ("SteinbergActivationManager.exe",), set(before),
            windowed=lambda: windowed, windows_of=lambda pids: ["0x8a00005"] if 10 in pids else [],
            sh=cmds.append, sleep=clock.sleep, now=clock.now)
        return done, cmds

    def test_hand_off_raises_the_running_window(self):
        # a second copy (pid 20) starts, shows nothing and exits: the running one comes forward
        done, cmds = self.run_it([{10, 20}, {10, 20}, {10}], windowed={10})
        self.assertTrue(done)
        self.assertEqual(cmds, ["wmctrl -i -a 0x8a00005"])

    def test_second_copy_with_its_own_window_is_left_alone(self):
        done, cmds = self.run_it([{10, 20}], windowed={10, 20})
        self.assertFalse(done)
        self.assertEqual(cmds, [])

    def test_not_running_before_does_nothing(self):
        done, cmds = self.run_it([{20}], windowed={20}, before=set())
        self.assertFalse(done)
        self.assertEqual(cmds, [])

    def test_no_window_list_does_nothing(self):
        done, cmds = self.run_it([{10}], windowed=None)
        self.assertFalse(done)
        self.assertEqual(cmds, [])


if __name__ == "__main__":
    unittest.main()
