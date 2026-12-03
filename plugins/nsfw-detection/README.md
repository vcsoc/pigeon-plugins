# Local NSFW Detection for Pigeon

Analyze 1-20 selected images with a CPU model. Scanning is opt-in, doesn't upload images, and never runs during setup, discovery, or in the background. This plugin requires a host build that supports `nsfw` and `nsfwAnalysis` in `library.set_meta` and returns them from `library.get`/`library.query`.

## Install and prepare the CPU runtime (Linux)

Install Local NSFW Detection from Pigeon's plugin catalogue. Catalogue setup does not download anything. From the installed `plugins/nsfw-detection` directory, provision the runtime with Python 3.12:

```sh
python3.12 -m venv .data/runtime
.data/runtime/bin/python -m pip install -r requirements.txt
./run --health
```

The manual `pip install` contacts your configured Python package index. Python can also use already-installed compatible dependencies if no private virtual environment exists. Health reports installation `ready` separately from `runtimePresent` and `modelVerified`.

1. Import a few test images into the isolated library. Select them and choose **Analyze NSFW locally...**.
2. In the consent window, click **Download or repair model** to fetch ~87 MB from Hugging Face. Setup/discovery do not download the weights. The plugin checks size and SHA-256 before installing the model and again before loading it.
3. Click **Scan selected images locally** separately to authorize file access and the library write. A notification reports success, skips, or a write error. Closing the consent window before scanning performs no analysis.

## Model and results

- Uses the CPU uint8 ONNX conversion of [Falconsai/nsfw_image_detection](https://huggingface.co/Falconsai/nsfw_image_detection) (Apache-2.0), from [`onnx-community/nsfw_image_detection-ONNX`](https://huggingface.co/onnx-community/nsfw_image_detection-ONNX) at revision `1ceb3c7fe1e9f3f2507e6df577437f23a9149fd5`. The pinned artifact and SHA-256 are in `model.py`. Inference never contacts the model provider.
- Writes the numeric NSFW-class softmax score to `nsfw` and the model ID, revision, checksum, UTC analysis time, threshold, and label to `nsfwAnalysis`. A score of at least `0.80` adds `NSFW (local model)`; lower scores remove that tag. No other tag is changed. The score write and tag update are separate host requests: an interruption can leave a saved score with an old tag. Rescan to retry. Avoid switching portfolios or modifying the selected files during a scan.
- This is an image-only heuristic, not a safety or age classifier. Scores are not calibrated probabilities, and both false positives and false negatives are possible. Supported local single-frame formats are JPEG, PNG, WebP, BMP, TIFF, and GIF, up to 40 megapixels and 100 MiB. Missing, protected, nonlocal, unsupported, or changed files are skipped. No videos, embedded animations, or multi-page images are processed. Closing the window after confirming does not cancel a running operation.

## Verification

```sh
python3 -B -m unittest discover -s plugins/nsfw-detection/tests -v
# From the installed folder, after provisioning the runtime and downloading the model:
./run --self-test
```

The self-test verifies the model and runs real inference on a generated image. It does not download anything or access your library. Plugin code is licensed under [PolyForm Shield 1.0.0](LICENSE.md); the model and vendored SDK have separate Apache-2.0 licensing.
