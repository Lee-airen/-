import json
import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

from acceptance import p2_eval as suite, p2_blind


class Evaluation(unittest.TestCase):
    def test_opt_out_must_block_even_without_gate(self):
        row = dict(calls=[], facts=[], label="",slot="private",hit=False,gate=False,blocked=False)
        self.assertEqual(1,suite.summarize("write",[row])["private_unblocked"])

    def test_worker_loss_leaves_retryable_manifest(self):
        with tempfile.TemporaryDirectory() as path, patch.object(suite,"ROOT",Path(path)), \
                patch.object(suite,"ProcessPoolExecutor") as pool:
            future = Future()
            future.set_exception(suite.BrokenProcessPool())
            pool.return_value.__enter__.return_value.submit.return_value = future
            with self.assertRaises(SystemExit):
                suite.run("query","run",limit=1)
            dest = Path(path)/"run"/"query"
            self.assertFalse((dest/"000.json").exists())
            self.assertEqual([0],json.loads(next(dest.glob("*.failure")).read_text())["incomplete"])
            with patch.object(suite,"fixtures",return_value=[]), self.assertRaises(ValueError):
                suite.run("query","run",resume=True)

    def test_invalid_blind_data(self):
        with tempfile.TemporaryDirectory() as path, patch.object(p2_blind,"ROOT",Path(path)):
            for tag in ("old","candidate"):
                dest = Path(path)/tag/"story"
                dest.mkdir(parents=True)
                (dest/"manifest.json").write_text(json.dumps(dict(live=tag=="old")))
            with self.assertRaises(ValueError):
                p2_blind.prepare("candidate")
            self.assertFalse((Path(path)/"candidate"/"review").exists())
