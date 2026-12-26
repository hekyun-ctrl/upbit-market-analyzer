import gzip
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import lbank_archive as a

class ArchiveTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.src=self.root/'orderbook_2020-01-01.jsonl'
        self.dst=self.src.with_suffix('.jsonl.gz')
        self.data=b'{"depth":123}\n'*1000
        self.src.write_bytes(self.data)

    def test_verified(self):
        others=['orderbook_2099-12-31.jsonl','live.sqlite3','trades.jsonl']
        for name in others:(self.root/name).write_bytes(self.data)
        a.sweep(self.root)
        a.sweep(self.root)
        self.assertFalse(self.src.exists())
        self.assertEqual(gzip.decompress(self.dst.read_bytes()),self.data)
        for name in others:self.assertEqual((self.root/name).read_bytes(),self.data)

    def test_collision(self):
        self.dst.write_bytes(gzip.compress(b'other'))
        a.sweep(self.root)
        self.assertEqual(self.src.read_bytes(),self.data)
        self.assertEqual(gzip.decompress(self.dst.read_bytes()),b'other')

    def test_low_and_failure(self):
        with patch.object(a,'free',return_value=1024):
            self.assertEqual(a.archive(self.src),0)
        with patch.object(a.os,'link',side_effect=OSError()):
            a.sweep(self.root)
        self.assertEqual(self.src.read_bytes(),self.data)

    def test_restart(self):
        self.dst.write_bytes(gzip.compress(self.data))
        self.assertGreater(a.archive(self.src),0)
        self.assertEqual(gzip.decompress(self.dst.read_bytes()),self.data)
