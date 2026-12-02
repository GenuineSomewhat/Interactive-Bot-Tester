"""Offline regression tests for captured replies and animated bot profiles."""

from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
# Avoid the tester's startup-only subprocess logging patches during these tests.
with patch.object(sys, "frozen", True, create=True):
    from interactive_test import InteractiveTester
    from interactive_gui import BotTestTab, SimpleBotTesterGUI


class Scheduler:
    def __init__(self):
        self.jobs = {}
        self.serial = 0

    def after(self, delay, callback):
        self.serial += 1
        key = f"job-{self.serial}"
        self.jobs[key] = (delay, callback)
        return key

    def after_cancel(self, key):
        del self.jobs[key]

    def advance(self):
        key = next(iter(self.jobs))
        delay, callback = self.jobs.pop(key)
        callback()
        return delay


class ProfileLabel:
    def __init__(self):
        self.image = None
        self.exists = True

    def configure(self, *, image):
        self.image = image

    def winfo_exists(self):
        return self.exists

    def destroy(self):
        self.exists = False


def write_gif(path):
    Image.new("RGBA", (8, 8), "red").save(
        path, save_all=True, append_images=[Image.new("RGBA", (8, 8), "blue")],
        duration=500, loop=0,
    )


class ExpressiveCaptureTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.profile = self.root / "profile.gif"
        write_gif(self.profile)
        for name in ("post", "get"):
            network = patch.object(requests, name, side_effect=AssertionError("Unexpected network request"))
            network.start()
            self.addCleanup(network.stop)
        self.bot = SimpleNamespace(
            __name__="offline_bot", requests=requests,
            send_message=Mock(), send_message_with_image=Mock(),
            send_message_with_ping=Mock(), send_audio_attachment=Mock(),
            upload_image_to_groupme=Mock(),
        )
        def set_avatar(url):
            response = requests.post(
                "https://api.groupme.com/v3/bots/offline", json={"bot": {"avatar_url": url}},
            )
            return response.status_code == 200, url
        self.bot.set_bot_avatar = set_avatar
        self.notifications = []
        def notify(text):
            self.notifications.append(text)
            hosted = self.bot.upload_image_to_groupme(self.profile.read_bytes(), "image/gif")
            self.bot.set_bot_avatar(hosted)
        self.bot._notify_addon_reply = notify
        self.tester = InteractiveTester.__new__(InteractiveTester)
        self.tester.bot_dir = str(self.root)
        self.tester.bot_module = self.bot
        self.tester.bot_display_pfp = None
        self.tester._uploaded_image_url_to_local_path = {}
        self.tester.sent_messages = []
        self.tester.message_responses = []
        self.tester.startup_message = None
        self.tester._apply_patches()

    def test_captured_replies_update_profile_and_preserve_animation(self):
        self.assertTrue(self.bot.send_message("Text reply"))
        self.assertTrue(self.bot.send_message_with_image("Image reply", str(self.profile)))
        self.assertTrue(self.bot.send_audio_attachment("mock://audio", text="Audio reply"))
        self.assertEqual(self.notifications, ["Text reply", "Image reply", "Audio reply"])
        self.assertIsNotNone(self.tester.bot_display_pfp)
        with Image.open(self.tester.bot_display_pfp) as image:
            self.assertEqual(image.n_frames, 2)
            self.assertEqual(image.info["duration"], 500)

    def test_observer_failure_does_not_turn_a_captured_reply_into_failure(self):
        self.bot._notify_addon_reply = Mock(side_effect=ValueError("Invalid expression"))
        with patch("interactive_test._logger.error") as log:
            self.assertTrue(self.bot.send_message("Captured"))
        log.assert_called_once()
        self.bot._notify_addon_reply.assert_called_once_with("Captured")
        self.assertEqual(self.tester.message_responses, [{"text": "Captured"}])

    def test_legacy_bots_without_reply_hooks_still_capture_messages(self):
        del self.bot._notify_addon_reply
        self.assertTrue(self.bot.send_message("Legacy reply"))
        self.assertEqual(self.tester.message_responses, [{"text": "Legacy reply"}])

    def test_raw_api_capture_leaves_notification_to_the_bot_send_path(self):
        response = requests.post(
            "https://api.groupme.com/v3/bots/post", json={"text": "Raw reply"},
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(self.tester.message_responses, [{"text": "Raw reply"}])
        self.assertEqual(self.notifications, [])

    def test_user_account_profile_updates_are_mocked_and_tracked(self):
        def set_avatar(url):
            response = requests.post(
                "https://api.groupme.com/v3/users/update", json={"avatar_url": url},
            )
            return response.status_code == 200, url
        self.bot.set_bot_avatar = set_avatar
        self.tester._apply_patches()
        self.assertTrue(self.bot.send_message("User-mode reply"))
        with Image.open(self.tester.bot_display_pfp) as image:
            self.assertEqual(image.n_frames, 2)

    def test_user_group_api_capture_preserves_attachments_without_duplicate_notification(self):
        hosted = self.bot.upload_image_to_groupme(self.profile.read_bytes(), "image/gif")
        attachments = [{"type": "image", "url": hosted}]
        response = requests.post(
            "https://api.groupme.com/v3/groups/main/messages",
            json={"message": {"text": "User-mode raw reply", "attachments": attachments}},
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.tester.message_responses, [
            {"text": "User-mode raw reply", "attachments": [{
                "type": "image", "url": self.tester._uploaded_image_url_to_local_path[hosted],
                "is_local_file": True,
            }]},
        ])
        self.assertEqual(attachments[0]["url"], hosted)
        self.assertEqual(self.notifications, [])


class AnimatedProfileTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.profile = self.directory / "profile.gif"
        write_gif(self.profile)
        self.scheduler = Scheduler()
        self.labels = [ProfileLabel(), ProfileLabel()]
        self.tab = BotTestTab.__new__(BotTestTab)
        self.tab.parent_gui = SimpleNamespace(root=self.scheduler)
        self.tab._profile_labels = self.labels.copy()
        self.tab._profile_frames = []
        self.tab._profile_delays = []
        self.tab._profile_path = None
        self.tab._profile_job = None
        self.tab._profile_index = 0
        self.tab.photo_images = []
        self.tab.chat_frame = SimpleNamespace(winfo_children=lambda: self.labels)
        images = patch("interactive_gui.ImageTk.PhotoImage", side_effect=lambda image: image.copy())
        images.start()
        self.addCleanup(images.stop)

    def test_gif_advances_at_source_delay_for_all_existing_headers(self):
        self.tab._set_profile_image(str(self.profile))
        for label in self.labels:
            self.assertEqual(label.image.getpixel((4, 4)), (255, 0, 0))
        self.assertEqual(self.scheduler.advance(), 500)
        for label in self.labels:
            self.assertEqual(label.image.getpixel((4, 4)), (0, 0, 255))
        self.assertEqual(self.scheduler.advance(), 500)
        self.assertEqual(self.labels[0].image.getpixel((4, 4)), (255, 0, 0))

    def test_static_profile_replaces_animation_and_clear_stops_timers(self):
        self.tab._set_profile_image(str(self.profile))
        static = self.directory / "static.png"
        Image.new("RGB", (8, 8), "lime").save(static)
        self.tab._set_profile_image(str(static))
        self.assertEqual(self.scheduler.jobs, {})
        self.assertEqual(self.labels[0].image.getpixel((4, 4)), (0, 255, 0))
        self.tab._set_profile_image(str(self.profile))
        self.tab.clear_display()
        self.assertEqual(self.scheduler.jobs, {})
        self.assertEqual(self.tab._profile_frames, [])

    def test_closing_tab_clears_its_animation(self):
        gui = SimpleBotTesterGUI.__new__(SimpleBotTesterGUI)
        tab = Mock()
        gui.tabs = [tab, Mock()]
        gui.notebook = Mock()
        gui._close_tab_by_index(0)
        tab.clear_display.assert_called_once()


if __name__ == "__main__":
    unittest.main()
