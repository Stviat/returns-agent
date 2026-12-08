import unittest
from dataclasses import replace

from demo import ITEMS
from policy import next_action, ReturnTask


class Rules(unittest.TestCase):
    def test_questions(self):
        self.assertEqual(next_action([]), ("ask", "order_hint"))
        self.assertEqual(next_action(ITEMS[:1]), ("check_eligibility", "I1"))
        self.assertEqual(next_action(ITEMS), ("ask", "delivered_on"))
        self.assertEqual(next_action(ITEMS, {"delivered_on"}), ("ask", "place"))
        twin = replace(ITEMS[0], item_id="I3")
        self.assertEqual(next_action([ITEMS[0], twin]), ("show_choices", None))


class Changes(unittest.TestCase):
    def setUp(self):
        self.task = ReturnTask(ITEMS)
        self.task.update("place", "学校")
        self.old = self.task.check()
        self.task.confirm(self.old)

    def test_school_to_home(self):
        t = self.task
        t.update("place", "家")
        self.assertEqual([i.item_id for i in t.candidates], ["I2"])
        self.assertIsNone(t.checked)
        self.assertIsNone(t.confirmed)
        with self.assertRaises(ValueError):
            t.submit(self.old)
        with self.assertRaises(ValueError):
            t.confirm(t.selection)
        new = t.check()
        with self.assertRaises(ValueError):
            t.submit(new)
        self.assertIsNone(t.application)
        t.confirm(new)
        with self.assertRaises(ValueError):
            t.submit(self.old)
        self.assertEqual(t.submit(new).item_id, "I2")

    def test_back_to_school(self):
        t = self.task
        t.update("place", "家")
        t.update("place", "学校")
        t.check()
        with self.assertRaises(ValueError):
            t.confirm(self.old)

    def test_conflicting_clues(self):
        t = self.task
        t.update("delivered_on", "周五")
        self.assertFalse(t.candidates)
        with self.assertRaises(ValueError):
            t.submit(self.old)
        t.update("place", "家")
        self.assertEqual(t.selection.item_id, "I2")

    def test_withdraw_clue(self):
        t = self.task
        t.update("place", None)
        with self.assertRaises(ValueError):
            t.check()
        self.assertIsNone(t.confirmed)

    def test_ineligible(self):
        t = ReturnTask([replace(ITEMS[0], eligible=False)])
        with self.assertRaises(ValueError):
            t.check()
        with self.assertRaises(ValueError):
            t.confirm(t.selection)

    def test_other_task(self):
        other = ReturnTask(ITEMS)
        other.update("place", "学校")
        other.check()
        with self.assertRaises(ValueError):
            other.confirm(self.old)

    def test_repeat_and_lock(self):
        t = self.task
        t.update("place", "学校")
        result = t.submit(self.old)
        self.assertIs(t.submit(self.old), result)
        with self.assertRaises(ValueError):
            t.update("place", "家")
