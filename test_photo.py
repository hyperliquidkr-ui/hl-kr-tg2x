import io
import json
import os
import unittest
from unittest.mock import Mock, patch

import requests
from PIL import Image
import photo_recovery as recovery

with patch.dict(os.environ, TELEGRAM_BOT_TOKEN="test", TELEGRAM_ADMIN_ID="17", DRY_RUN="false"):
    import trends as t

URL = "https://pbs.twimg.com/media/example.png"


def reply(result=None, code=200):
    return Mock(status_code=code, json=lambda: dict(ok=code==200, error_code=code,
                result=result, description="Bad Request: wrong type of the web page content"))


def image():
    buf = io.BytesIO()
    Image.new("RGBA", (1080, 1080), (20,70,80,155)).save(buf, "PNG")
    return buf.getvalue()


class Recovery(unittest.TestCase):
    def setUp(self):
        self.post = self.enterContext(patch.object(requests, "post"))
        self.get = self.enterContext(patch.object(requests, "get"))
        self.misc = self.enterContext(patch.object(t, "http", return_value=reply({"message_id": 33})))
        self.reject = reply(code=400)
        self.good = reply({"message_id": 21})
        self.res = self.get.return_value.__enter__.return_value
        self.res.status_code = 200
        self.res.iter_content.return_value = [image()]

    def draft(self, photos=(URL,), text="공지 🌧"):
        t.send_draft(text, dict(photos=photos, video_urls=[]), t.canonical_footer({}))

    def button(self):
        return self.misc.call_args.kwargs["json"]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]

    def test_url(self):
        self.post.return_value = self.good
        self.draft()
        self.get.assert_not_called()
        self.assertEqual(self.post.call_count,1)
        self.assertEqual(self.button(),"pub:21")

    def test_file(self):
        self.post.side_effect = [self.reject,self.good]
        self.draft()
        args = self.post.call_args.kwargs
        self.assertEqual(Image.open(io.BytesIO(args["files"]["photo"][1])).format,"JPEG")
        form=args["data"]
        self.assertTrue(t.has_footer_links(dict(caption=form["caption"], caption_entities=json.loads(form["caption_entities"]))))
        self.assertFalse(self.get.call_args.kwargs["allow_redirects"])
        self.assertEqual(self.button(),"pub:21")

    def test_album(self):
        self.post.side_effect=[self.reject,reply([{"message_id": 1},{"message_id": 2}])]
        self.draft([URL,URL+'?v=2'])
        args=self.post.call_args.kwargs
        items=json.loads(args["data"]["media"])
        self.assertEqual([m["media"] for m in items],["attach://photo0","attach://photo1"])
        self.assertEqual(len(args["files"]),2)
        self.assertTrue(t.has_footer_links(items[0]))
        self.assertEqual(self.button(),"album4:1,2")

    def test_long(self):
        self.post.side_effect=[self.reject,self.good]
        self.draft(text="글"*1100)
        self.assertNotIn("caption",self.post.call_args.kwargs["data"])
        self.assertEqual(self.button(),"pub:21,33")

    def test_ambiguous(self):
        for err in [requests.Timeout(), reply(code=502), reply(code=429)]:
            self.post.reset_mock()
            self.post.side_effect=[err]
            with self.assertRaises(RuntimeError):
                self.draft()
            self.assertEqual(self.post.call_count,1)
            self.get.assert_not_called()
            self.misc.assert_not_called()

    def test_upload_timeout(self):
        self.post.side_effect=[self.reject,requests.Timeout()]
        with self.assertRaises(RuntimeError):
            self.draft()
        self.assertEqual(self.post.call_count,2)
        self.misc.assert_not_called()

    def test_bad_image(self):
        self.post.side_effect=[self.reject,self.good]
        self.res.iter_content.return_value=[b'not an image']
        self.draft()
        self.assertIn('디코딩',self.post.call_args_list[1].kwargs['json']['text'])
        self.assertEqual(self.button(),"pub:33")

    def test_denied(self):
        for url in ['file_id','https://pbs.twimg.com.invalid/media/a','https://localhost/media/a']:
            with self.assertRaises(recovery.PhotoError):
                recovery.download(url)
        self.get.assert_not_called()
        self.res.status_code=302
        with self.assertRaises(recovery.PhotoError):
            recovery.download(URL)
        self.res.status_code=200
        with patch.object(recovery,'MAX_BYTES',10), self.assertRaises(recovery.PhotoError):
            recovery.download(URL)

    def test_dry(self):
        with patch.object(t,'DRY_RUN',True):
            self.draft()
        self.post.assert_not_called()
        self.get.assert_not_called()

    def test_failed_file_is_not_replayed(self):
        self.post.side_effect=[self.reject,self.reject,self.good]
        self.draft()
        self.assertEqual(self.post.call_count,3)
        self.assertIn("글만",self.post.call_args.kwargs["json"]["text"])
        self.assertEqual(self.button(),"pub:33")

    def test_partial_album_is_not_replayed(self):
        self.post.return_value=reply([{"message_id":1}])
        with self.assertRaises(RuntimeError):
            self.draft([URL,URL+'?other'])
        self.assertEqual(self.post.call_count,1)
        self.misc.assert_not_called()

    def test_jpeg_intact(self):
        out=io.BytesIO()
        Image.new("RGB",(1440,810)).save(out,"JPEG")
        self.res.iter_content.return_value=[out.getvalue()]
        self.assertEqual(recovery.prepare(URL),out.getvalue())

    def test_no_recovery_for_video(self):
        with patch.object(t,'tg',return_value={'message_id':7}) as api:
            t.send_draft("영상",dict(photos=[], video_urls=['video']), t.canonical_footer({}))
            self.assertEqual(api.call_args_list[0].args[0],'sendVideo')
            self.get.assert_not_called()
