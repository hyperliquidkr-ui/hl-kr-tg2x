"""Offline tests. Nothing is posted or sent."""
import os
import unittest
from unittest.mock import patch, Mock
with patch.dict(os.environ, TELEGRAM_CHAT_ID="@example", TELEGRAM_BOT_TOKEN="test",
                TELEGRAM_ADMIN_ID="17", DRY_RUN="false", X_MAX_WEIGHT="280"):
    import bot


def response(status, detail="", ident="123"):
    return Mock(status_code=status, text=detail, json=lambda: {"data": {"id": ident}})


class MirrorTests(unittest.TestCase):
    def setUp(self):
        for target in ("requests.post", "tg", "tg_quiet", "fetch_posts"):
            patcher = patch("bot." + target)
            setattr(self, target.split(".")[-1], patcher.start())
            self.addCleanup(patcher.stop)
        self.post.return_value = response(201)
        self.source = "$U 마켓 상장\n최대 10배 $U 거래\nhttps://x.com/example/status/123"
        self.fetch_posts.return_value = [{"text": self.source}]
        self.button = {"message_id": 7}

    def press(self, action, admin=17):
        return bot.handle_callback({"message": self.button, "id": "demo", "data": action,
                                    "from": {"id": admin}}, None)

    def preview(self):
        self.assertTrue(self.press("ok:4;5+1"))
        self.post.assert_not_called()
        params = self.tg.call_args.kwargs
        self.assertIn("$U 마켓 상장\n최대 10배 U 거래", params["text"])
        result = params["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        self.assertLessEqual(len(result.encode()), 64)
        return result

    def test_permission_denial_only(self):
        action = self.preview()
        self.post.side_effect = [response(403, "You can only reply to or quote posts where you are mentioned"), response(201)]
        self.assertTrue(self.press(action))
        first, second = [call.kwargs["json"] for call in self.post.call_args_list]
        self.assertEqual(first["quote_tweet_id"], "123")
        self.assertNotIn("quote_tweet_id", second)
        self.assertIn("https://x.com/example/status/123", second["text"])
        for body in (first, second):
            self.assertEqual(body["text"].count("$U"), 1)

    def test_no_unapproved_text(self):
        with self.assertRaises(ValueError):
            bot.mirror(self.fetch_posts.return_value, None)
        action = self.preview()
        self.fetch_posts.return_value = [{"text": self.source + " 수정"}]
        self.press(action)
        self.fetch_posts.return_value = [{"text": "완전히 바뀐 내용"}]
        self.press(action)
        self.post.assert_not_called()

    def test_other_admin_or_skip(self):
        self.press("ok:4", admin=2)
        self.press("no:4")
        self.fetch_posts.assert_not_called()
        self.post.assert_not_called()

    def test_plain_and_links(self):
        src = "$6.36M $650B $BTC와 $ETH https://example.org/$USD"
        self.assertEqual(bot.x_copy([{"text": src}])[0], src.replace("$ETH", "ETH"))
        self.fetch_posts.return_value = [{"text": "일반 공지 $BTC"}]
        self.assertTrue(self.press("ok:4"))
        self.assertEqual(self.post.call_args.kwargs["json"], {"text": "일반 공지 $BTC"})

    def test_no_ambiguous_retry(self):
        action = self.preview()
        for status in (403, 429, 500, 503):
            self.post.reset_mock()
            self.post.return_value = response(status, "unknown")
            self.assertFalse(self.press(action))
            self.post.assert_called_once()
        self.post.reset_mock()
        self.post.side_effect = bot.requests.Timeout()
        self.assertFalse(self.press(action))
        self.post.assert_called_once()

    def test_thread_stops(self):
        self.post.side_effect = [response(201), response(403, "duplicate")]
        with self.assertRaisesRegex(RuntimeError, "PARTIAL_THREAD"):
            bot.post_thread(["one", "two", "three"], None, [])
        self.assertEqual(self.post.call_count, 2)

    def test_media_change(self):
        photo = {"file_id":"tmp", "file_unique_id":"orig"}
        self.fetch_posts.return_value[0]["photo"] = [photo]
        action = self.preview()
        photo["file_unique_id"] = "changed"
        self.press(action)
        self.post.assert_not_called()

    def test_keyboard_already_consumed(self):
        self.fetch_posts.return_value = [{"text": "일반 공지"}]
        self.tg.side_effect = RuntimeError("message is not modified")
        self.assertFalse(self.press("ok:4"))
        self.post.assert_not_called()
