import unittest

from vstenv import launchwait

WHOLE = (0, 0, 1920, 1080)
FREE = (0, 0, 1920, 1040)          # a 40 px panel at the bottom


def win(x, y, w, h, **kw):
    d = {"id": 1, "x": x, "y": y, "width": w, "height": h, "mapped": True, "override_redirect": False,
         "state": [], "type": ["normal"]}
    d.update(kw); return d


class IntoViewTest(unittest.TestCase):
    """FL Studio 2026 reopened its 1920x1080 window at 35,189 every time: its own
    title-bar buttons were off the screen and there was no frame to use instead."""

    def test_the_fl_studio_case_moves_to_the_top_left(self):
        self.assertEqual(launchwait.into_view(win(35, 189, 1920, 1080), WHOLE, FREE), (0, 0))

    def test_a_window_on_the_screen_is_left_alone(self):
        self.assertIsNone(launchwait.into_view(win(100, 100, 800, 600), WHOLE, FREE))

    def test_a_window_that_only_covers_the_panel_is_left_alone(self):
        # it sticks out of the free area but not off the screen: reachable
        self.assertIsNone(launchwait.into_view(win(0, 0, 1920, 1080), WHOLE, FREE))

    def test_a_small_window_off_the_right_edge_comes_back_inside(self):
        self.assertEqual(launchwait.into_view(win(1700, 300, 400, 300), WHOLE, FREE), (1520, 300))

    def test_a_window_above_or_left_of_the_screen_comes_down(self):
        self.assertEqual(launchwait.into_view(win(-500, -200, 800, 600), WHOLE, FREE), (0, 0))

    def test_a_window_too_big_for_the_screen_keeps_its_top_left_at_the_corner(self):
        # never pushed above the top: its title bar must stay reachable
        self.assertIsNone(launchwait.into_view(win(0, 0, 2000, 1200), WHOLE, FREE))
        self.assertEqual(launchwait.into_view(win(50, 50, 2000, 1200), WHOLE, FREE), (0, 0))

    def test_a_few_pixels_of_shadow_do_not_count(self):
        self.assertIsNone(launchwait.into_view(win(-4, 0, 800, 600), WHOLE, FREE))

    def test_window_manager_states_and_other_kinds_are_left_alone(self):
        for kw in ({"state": ["fullscreen"]}, {"state": ["maximized_vert", "maximized_horz"]}, {"state": ["hidden"]},
                   {"mapped": False}, {"override_redirect": True}, {"type": ["popup_menu"]}, {"type": ["utility"]}):
            self.assertIsNone(launchwait.into_view(win(35, 189, 1920, 1080, **kw), WHOLE, FREE), kw)

    def test_a_dialog_counts(self):
        self.assertEqual(launchwait.into_view(win(35, 189, 1920, 1080, type=["dialog"]), WHOLE, FREE), (0, 0))


class BringIntoViewTest(unittest.TestCase):
    def test_each_window_is_moved_once_and_the_watch_ends(self):
        moved = []; clock = [0.0]
        def describe(pids): return [win(35, 189, 1920, 1080, id=7), win(10, 10, 300, 200, id=8)]
        def tick(s): clock[0] += s
        out = launchwait.bring_into_view(lambda: {1}, describe=describe, areas=lambda: (WHOLE, FREE),
                                         move=lambda w, x, y: moved.append((w, x, y)) or True,
                                         watch=5, sleep=tick, now=lambda: clock[0])
        self.assertEqual(out, [7]); self.assertEqual(moved, [(7, 0, 0)])

    def test_no_display_means_nothing_is_done(self):
        out = launchwait.bring_into_view(lambda: {1}, describe=lambda p: [], areas=lambda: None,
                                         move=lambda *a: self.fail("moved"), watch=5)
        self.assertEqual(out, [])


if __name__ == "__main__":
    unittest.main()
