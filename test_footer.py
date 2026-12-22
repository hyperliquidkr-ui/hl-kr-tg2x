"""Offline regression checks for Telegram draft and approval paths."""
import os
import unittest
from unittest.mock import patch

with patch.dict(os.environ, TELEGRAM_BOT_TOKEN="test", TELEGRAM_ADMIN_ID="17",
                TELEGRAM_CHAT_ID="@example", DRY_RUN="false"):
    import bot
    import trends


class FooterTests(unittest.TestCase):
    def test_pinned_and_fallback(self):
        for pin in [{}, {"text": "not a footer"},
                    {"text": "🌧Hyperliquid_KR\n공지방 | 채팅방 | X"},
                    {"caption": trends.DEFAULT_FOOTER + " | 웹사이트"}]:
            with self.subTest(pin=pin), patch.object(trends, "tg", return_value={"pinned_message": pin}):
                self.assertEqual(trends.load_footer()[0], trends.DEFAULT_FOOTER)
                self.check_message(trends.load_footer())

    def check_message(self, footer):
        original = "📰 새 공지\n\n테스트 🔥"
        text, ents = trends.compose(original, footer)
        msg = {"text": text, "entities": ents}
        self.assertTrue(trends.has_footer_links(msg))
        self.assertEqual(bot.strip_footer(bot.post_text(msg)), original)
        self.assertEqual(text.count("웹사이트"), 1)
        self.assertEqual([e["url"] for e in ents if e["type"] == "text_link"],
                         ["https://t.me/Hyperliquid_KR_announce", "https://t.me/Hyperliquid_KR",
                          "https://x.com/Hyperliquid_KR", "https://hyperliquidkr.xyz/"])

    def test_get_chat_failure(self):
        for error in [RuntimeError(), trends.requests.Timeout()]:
            with patch.object(trends, "tg", side_effect=error):
                self.check_message(trends.load_footer())

    def test_custom_emoji_caption_and_broken_link(self):
        emoji = dict(type="custom_emoji", custom_emoji_id="123", offset=0, length=2)
        footer = trends.canonical_footer(dict(caption=trends.DEFAULT_FOOTER,
            caption_entities=[emoji, dict(type="bold", offset=0, length=4)]))
        self.assertIn(emoji, footer[1])
        self.check_message(footer)
        text, ents = trends.compose("📸", footer, quote=False)
        msg = dict(caption=text, caption_entities=ents)
        self.assertTrue(trends.has_footer_links(msg))
        ents[-1]["url"] = "https://example.org/"
        self.assertFalse(trends.has_footer_links(msg))

    def test_old_preview_does_not_publish(self):
        with patch.object(bot, "tg") as api, patch.object(bot, "toast") as toast:
            for text in ["🌧Hyperliquid_KR\n공지방 | 채팅방 | X", trends.DEFAULT_FOOTER]:
                bot.handle_publish({"message": {"message_id": 9, "text": text}}, "pub", [9])
            self.assertEqual(toast.call_count, 2)
            api.assert_not_called()

    def test_album_preview(self):
        with patch.object(trends, "tg", return_value=[{"message_id": 7}, {"message_id": 8}]) as api:
            trends.send_draft("내용", {"photos": ["a", "b"], "video_urls": []},
                              trends.canonical_footer({}))
            self.assertTrue(trends.has_footer_links(api.call_args_list[0].kwargs["media"][0]))
            self.assertEqual(api.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0]["callback_data"],
                             "album4:7,8")
