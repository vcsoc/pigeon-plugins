"""Pinned, CPU-only Falconsai ViT inference. Download and inference are separate operations."""
import hashlib
import math
import os
from pathlib import Path
import tempfile
import time
import urllib.request
import warnings

MODEL_ID = "onnx-community/nsfw_image_detection-ONNX"
REVISION = "1ceb3c7fe1e9f3f2507e6df577437f23a9149fd5"
ARTIFACT = "onnx/model_uint8.onnx"
SHA256 = "d9afb1e057104e6cc8616d174f0f6a8b8b0389c839eea7d5efa4bdf1a77efd27"
SIZE = 87_333_629
URL = f"https://huggingface.co/{MODEL_ID}/resolve/{REVISION}/{ARTIFACT}"
THRESHOLD = 0.8
MAX_PIXELS = 40_000_000
FORMATS = ("JPEG", "PNG", "WEBP", "BMP", "TIFF", "GIF")


class ModelError(Exception):
    pass


def model_path(data_dir):
    return data_dir / f"falconsai-{REVISION}-uint8.onnx"


def verified(path):
    try:
        with path.open("rb") as stream:
            return (os.fstat(stream.fileno()).st_size == SIZE
                    and hashlib.file_digest(stream, "sha256").hexdigest() == SHA256)
    except OSError:
        return False


def download(data_dir):
    path = model_path(data_dir)
    if verified(path):
        return
    data_dir.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + 300
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=data_dir, prefix=".model-", delete=False) as stream:
            temporary = Path(stream.name)
            request = urllib.request.Request(URL, headers={"User-Agent": "Pigeon-NSFW-Detection/1"})
            digest = hashlib.sha256()
            size = 0
            with urllib.request.urlopen(request, timeout=20) as response:
                while block := response.read(1024 * 1024):
                    size += len(block)
                    if size > SIZE or time.monotonic() > deadline:
                        raise ModelError("Model download exceeded its size or time limit.")
                    digest.update(block)
                    stream.write(block)
            if size != SIZE or digest.hexdigest() != SHA256:
                raise ModelError("Downloaded weights failed SHA-256 verification.")
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class Classifier:
    def __init__(self, data_dir):
        path = model_path(data_dir)
        if not verified(path):
            raise ModelError("Model is missing or corrupt. Download the verified model first.")
        try:
            import numpy as np
            import onnxruntime as ort
            from PIL import Image, ImageOps
        except ImportError as error:
            raise ModelError("Install the plugin's CPU runtime dependencies first (see README).") from error
        self.np, self.Image, self.ImageOps = np, Image, ImageOps
        options = ort.SessionOptions()
        options.intra_op_num_threads = min(4, os.cpu_count() or 1)
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])
        inputs, outputs = self.session.get_inputs(), self.session.get_outputs()
        if len(inputs) != 1 or inputs[0].name != "pixel_values" or len(outputs) != 1 or outputs[0].name != "logits":
            raise ModelError("The verified model did not expose the expected ViT inputs and outputs.")

    def score(self, stream):
        np, image = self.np, self.Image
        with warnings.catch_warnings():
            warnings.simplefilter("error", image.DecompressionBombWarning)
            with image.open(stream, formats=FORMATS) as original:
                if original.width * original.height > MAX_PIXELS:
                    raise ModelError("Image exceeds the 40-megapixel decode limit.")
                if getattr(original, "n_frames", 1) != 1:
                    raise ModelError("Animated and multi-page images are not supported.")
                pixels = self.ImageOps.exif_transpose(original).convert("RGB").resize((224, 224), image.Resampling.BILINEAR)
                tensor = np.asarray(pixels, dtype=np.float32) / np.float32(127.5) - np.float32(1.0)
        tensor = np.ascontiguousarray(tensor.transpose(2, 0, 1)[None, ...])
        logits, = self.session.run(["logits"], {"pixel_values": tensor})
        if logits.shape != (1, 2) or not np.isfinite(logits).all():
            raise ModelError("Model returned invalid logits.")
        normal, nsfw = map(float, logits[0])
        # The pinned config maps logit 1 to NSFW. Compute stable two-way softmax.
        high = max(normal, nsfw)
        a, b = math.exp(normal - high), math.exp(nsfw - high)
        return b / (a + b)
