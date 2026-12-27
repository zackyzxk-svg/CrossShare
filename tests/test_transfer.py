"""端到端测试: 在本机启动共享, 用客户端下载 / 上传并校验内容。

运行: python -m unittest discover -s tests   (在仓库根目录, 需先 pip install -e .)

也可以测试其他实现的服务端 (例如 iOS App), 用同一套用例检查协议兼容性:
    CROSSSHARE_TEST_URL=http://127.0.0.1:8765 CROSSSHARE_TEST_ROOT=<对方共享目录的本地路径> \
        python -m unittest discover -s tests
对方需已开始共享、允许上传且未设置密码。用例在共享目录下的临时子目录中进行, 结束后删除。
"""
import os
import shutil
import tempfile
import threading
import unittest
import uuid
import urllib.error
import urllib.request
from unittest import mock

from crossshare.client import Peer
from crossshare.errors import CSError
from crossshare.server import make_server

SEGMENT = 1024 * 1024  # 测试中把分段阈值调小, 小文件也能走分段并行传输
EXTERNAL_URL = os.environ.get("CROSSSHARE_TEST_URL")
EXTERNAL_ROOT = os.environ.get("CROSSSHARE_TEST_ROOT")


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def read(path):
    with open(path, "rb") as f:
        return f.read()


class TransferTest(unittest.TestCase):
    password = None

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.out = os.path.join(self.tmp, "out")
        if EXTERNAL_URL:
            if self.password:
                self.skipTest("外部服务端只测试无密码的情况")
            # 在对方共享目录下的独立子目录中测试, 不碰已有文件
            self.base = "cs-test-" + uuid.uuid4().hex[:8]
            self.share = os.path.join(EXTERNAL_ROOT, self.base)
            self.httpd = None
            self.url = EXTERNAL_URL.rstrip("/")
        else:
            self.base = ""
            self.share = os.path.join(self.tmp, "share")
        os.makedirs(self.share)
        self.big = os.urandom(3 * SEGMENT + 123)
        write(os.path.join(self.share, "a.txt"), b"hello")
        write(os.path.join(self.share, "sub", "b.txt"), b"nested")
        write(os.path.join(self.share, "big.bin"), self.big)
        if not EXTERNAL_URL:
            self.httpd, cfg = make_server(self.share, 0, "127.0.0.1", name="test",
                                          password=self.password, allow_upload=True)
            threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
            self.url = f"http://127.0.0.1:{cfg.port}"
        patcher = mock.patch("crossshare.client.peer.SEGMENT_MIN", SEGMENT)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
        if EXTERNAL_URL:
            shutil.rmtree(self.share, ignore_errors=True)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def remote(self, rel=""):
        """测试文件在对方共享目录中的相对路径。"""
        return "/".join(p for p in (self.base, rel) if p)

    def peer(self):
        return Peer(self.url, self.password, workers=4)

    def test_list(self):
        with self.peer() as p:
            names = [(e["name"], e["is_dir"]) for e in p.list(self.remote())["entries"]]
        self.assertEqual(names, [("sub", True), ("a.txt", False), ("big.bin", False)])

    def test_download_files_dirs_and_segments(self):
        with self.peer() as p:
            p.download([self.remote("a.txt"), self.remote("sub"), self.remote("big.bin")], self.out)
        self.assertEqual(read(os.path.join(self.out, "a.txt")), b"hello")
        self.assertEqual(read(os.path.join(self.out, "sub", "b.txt")), b"nested")
        self.assertEqual(read(os.path.join(self.out, "big.bin")), self.big)
        self.assertEqual(sorted(os.listdir(self.out)), ["a.txt", "big.bin", "sub"])  # 没有残留 .part

    def test_download_does_not_overwrite(self):
        write(os.path.join(self.out, "a.txt"), b"local")
        with self.peer() as p:
            p.download([self.remote("a.txt")], self.out)
        self.assertEqual(read(os.path.join(self.out, "a.txt")), b"local")
        self.assertEqual(read(os.path.join(self.out, "a (1).txt")), b"hello")

    def test_upload_dir_and_segments(self):
        src = os.path.join(self.tmp, "src")
        write(os.path.join(src, "dir", "c.txt"), b"up")
        write(os.path.join(src, "big2.bin"), self.big)
        with self.peer() as p:
            p.upload([os.path.join(src, "dir"), os.path.join(src, "big2.bin")], self.remote("inbox"))
        inbox = os.path.join(self.share, "inbox")
        self.assertEqual(read(os.path.join(inbox, "dir", "c.txt")), b"up")
        self.assertEqual(read(os.path.join(inbox, "big2.bin")), self.big)
        self.assertEqual(sorted(os.listdir(inbox)), ["big2.bin", "dir"])  # 临时文件已改名

    def test_path_outside_share_is_forbidden(self):
        with self.peer() as p:
            with self.assertRaisesRegex(CSError, "403"):
                p.list("../")

    def test_web_page(self):
        req = urllib.request.Request(self.url + "/", headers=self.peer().headers)
        with urllib.request.urlopen(req) as r:
            self.assertIn(b"<title>CrossShare</title>", r.read())


class PasswordTest(TransferTest):
    password = "1234"

    def test_wrong_password_rejected(self):
        with Peer(self.url, "wrong") as p:
            with self.assertRaisesRegex(CSError, "密码"):
                p.list("")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(self.url + "/api/list")
        self.assertEqual(ctx.exception.code, 401)


if __name__ == "__main__":
    unittest.main()
