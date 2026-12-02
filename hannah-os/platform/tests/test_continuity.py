"""'Continue my X': only what is stored, never invented."""
import os
import shutil
import tempfile
import time
import unittest

from hannah_os.intelligence.continuity import continue_context, parse
from hannah_os.memory import Memory


class ContinuityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.memory = Memory(os.path.join(self.tmp, "mem.sqlite"))

    def tearDown(self):
        self.memory.close()
        shutil.rmtree(self.tmp)

    def test_recognises_the_requests_and_nothing_else(self):
        self.assertEqual(parse("Continue my rover project"), "rover project")
        self.assertEqual(parse("let's continue with our grant report."), "grant report")
        self.assertEqual(parse("resume my thesis"), "thesis")
        self.assertEqual(parse("continue working on the website"), "website")
        self.assertEqual(parse("Where was I on the thesis?"), "thesis")
        self.assertEqual(parse("pick up where I left off on the budget"), "budget")
        for text in ("continue the download", "resume playback", "install a development environment", "where is my laptop",
                     "is my computer overheating", ""):
            self.assertIsNone(parse(text), text)
            self.assertIsNone(continue_context(self.memory, text))

    def test_media_and_transfers_go_to_the_planner_unless_something_is_stored(self):
        for text in ("resume my music", "continue my music", "continue my download", "resume my downloads",
                     "resume my playlist on spotify", "continue my podcast"):
            self.assertIsNotNone(parse(text), text)              # it reads like 'continue my X' ...
            self.assertIsNone(continue_context(self.memory, text), text)   # ... but nothing stored: the planner gets it
            self.assertIsNone(continue_context(None, text), text)
        self.memory.remember("Practising the Chopin nocturne playlist, stopped at bar 40", "task")
        out = continue_context(self.memory, "continue my playlist")
        self.assertTrue(out["found"])
        self.assertIn("bar 40", out["answer"])

    def test_an_empty_store_says_nothing_is_stored(self):
        out = continue_context(self.memory, "continue my rover project")
        self.assertEqual((out["found"], out["memories"], out["topic"]), (False, [], "rover project"))
        self.assertIn("I don't have anything stored about “rover project”", out["answer"])
        unavailable = continue_context(None, "continue my rover project")
        self.assertFalse(unavailable["found"])
        self.assertIn("isn't available", unavailable["answer"])

    def test_only_matching_project_task_workflow_and_conversation_memories(self):
        now = time.time()
        project = self.memory.remember("The rover project uses ROS 2 humble", "project", created=now - 3 * 86400)
        task = self.memory.remember("Rover: calibrate the lidar next", "task", created=now - 86400)
        self.memory.remember("We discussed the rover budget", "conversation", created=now - 2 * 86400)
        self.memory.remember("Rover battery is swapped weekly", "device")         # not a continuity kind
        self.memory.remember("Prefers dark mode", "preference")
        self.memory.remember("The thesis is due in June", "task")                 # another topic
        self.memory.remember("Rover notes in the other workspace", "project", workspace="other")
        out = continue_context(self.memory, "continue my rover project")
        self.assertTrue(out["found"])
        texts = [m["text"] for m in out["memories"]]
        self.assertEqual(texts, ["Rover: calibrate the lidar next", "We discussed the rover budget", "The rover project uses ROS 2 humble"])
        for item in out["memories"]:
            self.assertIsInstance(item["created"], float)
            self.assertIn(item["text"], out["answer"])
        self.assertNotIn("thesis", out["answer"])
        self.assertNotIn("battery", out["answer"])
        self.assertNotIn("other workspace", out["answer"])
        # A correction shows when it was corrected.
        self.memory.update(task["id"], "Rover: calibrate the lidar and the IMU next")
        self.assertIn("corrected", continue_context(self.memory, "where was I on the rover")["answer"])
        self.assertEqual(project["kind"], "project")

    def test_a_workspace_named_after_the_topic_is_included(self):
        self.memory.remember("Chapter 3 needs the new results", "task", workspace="thesis")
        self.memory.remember("Unrelated shopping list", "task")
        out = continue_context(self.memory, "resume my thesis")
        self.assertEqual([m["text"] for m in out["memories"]], ["Chapter 3 needs the new results"])
        self.assertEqual(out["memories"][0]["workspace"], "thesis")
        self.assertIn("thesis", out["answer"])

    def test_turned_off_kinds_are_not_used(self):
        self.memory.remember("Rover: calibrate the lidar next", "task")
        self.memory.set_kind_enabled("task", False)
        out = continue_context(self.memory, "continue my rover")
        self.assertFalse(out["found"])
        self.assertIn("task memories are turned off", out["answer"])

    def test_generic_words_alone_dont_match_everything(self):
        self.memory.remember("The website project needs a new logo", "project")
        self.memory.remember("Another project about rovers", "project")
        out = continue_context(self.memory, "continue my website project")
        self.assertEqual([m["text"] for m in out["memories"]], ["The website project needs a new logo"])


if __name__ == "__main__":
    unittest.main()
