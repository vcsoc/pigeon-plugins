import hashlib
import io
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import model
from plugin import HostError, Plugin, TAG


class LocalPluginTests(unittest.TestCase):
    def test_download_verifies_before_publishing_and_reuses_valid_model(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            payload = b"intentionally small model fixture"
            with patch.multiple(model, SIZE=len(payload), SHA256=hashlib.sha256(payload).hexdigest()), \
                    patch.object(model.urllib.request, "urlopen", side_effect=[io.BytesIO(b"x" * len(payload)), io.BytesIO(payload)]) as request:
                with self.assertRaisesRegex(model.ModelError, "SHA-256"):
                    model.download(path)
                self.assertEqual(list(path.iterdir()), [])
                model.download(path)
                self.assertTrue(model.verified(model.model_path(path)))
                model.download(path)
                self.assertEqual(request.call_count, 2)

    def check_writes(self, score, *, reject_meta=False):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            file = data / "sample.png"
            file.write_bytes(b"fixture; classifier is replaced")
            row = {"id": "asset", "kind": "image", "path": str(file)}
            plugin = Plugin(data)
            plugin.notify = Mock()

            def host(method, **params):
                if method == "library.get":
                    return {"items": [row]}
                if reject_meta and method == "library.set_meta":
                    raise HostError("unsupported metadata field")
                return {}

            plugin.rpc = Mock(side_effect=host)
            error = type("DecodeError", (Exception,), {})
            classifier = SimpleNamespace(score=Mock(return_value=score), Image=SimpleNamespace(
                DecompressionBombError=error, DecompressionBombWarning=error))
            with patch.object(model, "Classifier", return_value=classifier):
                plugin.scan(["asset"])
            classifier.score.assert_called_once()
            calls = [(call.args[0], call.kwargs) for call in plugin.rpc.call_args_list]
            meta = calls[2][1]["meta"]
            self.assertEqual(meta["nsfw"], score)
            self.assertEqual(meta["nsfwAnalysis"]["revision"], model.REVISION)
            if reject_meta:
                self.assertEqual(len(calls), 3)
                self.assertIn("unsupported metadata field", plugin.notify.call_args.args[0])
                return
            self.assertEqual(calls[3][0], "library.set_tags")
            self.assertEqual(calls[3][1], {"ids": ["asset"], "add": [TAG] if score >= 0.8 else [],
                                           "remove": [] if score >= 0.8 else [TAG]})

    def test_threshold_adds_only_owned_tag(self):
        self.check_writes(0.8)

    def test_below_threshold_removes_only_owned_tag(self):
        self.check_writes(0.799)

    def test_host_metadata_rejection_does_not_modify_tags(self):
        self.check_writes(0.85, reject_meta=True)


if __name__ == "__main__":
    unittest.main()
