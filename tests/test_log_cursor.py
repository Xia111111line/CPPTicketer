"""Local, synthetic task and process log streams."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from infrastructure.logs import read_log_page
from webui.app import create_app


class LogCursorTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "webui" / "logs" / "presale_demo.log"
        self.path.parent.mkdir(parents=True)

    def page(self, cursor=None, lines=500):
        return read_log_page(self.root, "presale", "demo", lines, cursor)

    def test_complete_lines_only_and_no_second_tail_read(self):
        raw = "开场\r\n进程运行中 token=private\r\n".encode()
        self.path.write_bytes(raw[:9])  # First byte of a multibyte character.
        first = self.page()
        self.assertEqual(first["logs"], "开场")
        self.assertTrue(first["reset"])
        with patch("infrastructure.logs._tail_bytes", side_effect=AssertionError("reread")):
            self.assertEqual(self.page(first["cursor"])["logs"], "")
            with self.path.open("ab") as stream:
                stream.write(raw[9:])
            update = self.page(first["cursor"])
            self.assertFalse(update["reset"])
            self.assertEqual(update["logs"], "进程运行中 [敏感字段已隐藏]")
            self.assertEqual(self.page(update["cursor"]), {**update, "logs": ""})

    def test_tampering_cannot_split_a_private_record(self):
        self.path.write_bytes(b"one\ntoken=private\n")
        cursor = self.page()["cursor"]
        for forged in ("10", "x", "10." + cursor.split(".")[1], "9" * 1000):
            result = self.page(forged)
            self.assertTrue(result["reset"])
            self.assertEqual(result["logs"], "one\n[敏感字段已隐藏]")

    def test_truncation_rotation_process_change_and_missing_log(self):
        self.path.write_bytes(b"first\n")
        cursor = self.page()["cursor"]
        for content in (b"x\n", b"longer replacement\n"):
            self.path.write_bytes(content)
            self.assertTrue(self.page(cursor)["reset"])
        self.path.write_bytes(b"first\n")
        self.path.rename(self.path.with_suffix(".log.1"))
        self.assertIsNone(self.page(cursor)["cursor"])
        self.path.write_bytes(b"first\nnew\n")
        self.assertTrue(self.page(cursor)["reset"])
        self.path.rename(self.path.with_name("presale_other.log"))
        result = read_log_page(self.root, "presale", "other", cursor=cursor)
        self.assertTrue(result["reset"])
        self.assertEqual(result["logs"], "first\nnew")
        self.assertIsNone(read_log_page(self.root, "presale", "../other")["cursor"])

    def test_tail_and_append_are_capped(self):
        chunk = b"".join(f"{idx}\n".encode() for idx in range(510))
        self.path.write_bytes(chunk)
        first = self.page(lines=999)
        self.assertEqual(first["logs"].splitlines(), list(map(str, range(10, 510))))
        with self.path.open("ab") as stream:
            stream.write(chunk)
        self.assertEqual(self.page(first["cursor"], 999)["logs"], first["logs"])

    def test_endpoints_preserve_string_and_list_formats(self):
        app = create_app(data_root=self.root, testing=True)
        app.extensions["task_store"] = Mock(root=self.root)
        app.extensions["task_store"].get_task.return_value = {"process_id": "demo", "mode": "presale"}
        info = Mock(mode="presale", id="demo")
        info.to_dict.return_value = {"id": "demo"}
        app.extensions["process_manager"] = Mock()
        app.extensions["process_manager"].get_process.return_value = info
        client = app.test_client()
        for kind in ("task", "process"):
            url = f"/api/{kind}/logs?{kind}_id=demo"
            self.path.write_bytes(b"first\n")
            page = client.get(url).get_json()["data"]
            self.assertEqual(page["logs"], "first" if kind == "task" else ["first"])
            with self.path.open("ab") as stream:
                stream.write(b"second\n")
            update = client.get(url + "&cursor=" + page["cursor"]).get_json()["data"]
            self.assertFalse(update["reset"])
            self.assertEqual(update["logs"], "second" if kind == "task" else ["second"])
