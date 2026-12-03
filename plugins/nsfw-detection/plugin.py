"""Pigeon protocol v2 plugin. No asset is read before an explicit scan click."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import stat
import sys
import threading
import uuid

import model
from pigeon_plugin.protocol import PROTOCOL_VERSION, ProtocolError, parse_incoming

ID = "nsfw-detection"
VERSION = "0.1.0"
TAG = "NSFW (local model)"
MAX_SELECTION = 20
MAX_FILE_BYTES = 100 * 1024 * 1024


class HostError(Exception):
    pass


class Plugin:
    def __init__(self, data):
        self.data = data
        self.lock = threading.RLock()
        self.pending = {}
        self.instance = None
        self.ids = ()
        self.visible = False
        self.busy = False

    def send(self, kind, **fields):
        with self.lock:
            print(json.dumps(dict(v=PROTOCOL_VERSION, t=kind, **fields), allow_nan=False), flush=True)

    def rpc(self, method, **params):
        rid = uuid.uuid4().hex
        result = queue.Queue(maxsize=1)
        with self.lock:
            self.pending[rid] = result
            self.send("req", id=rid, method=method, params=params)
        try:
            reply = result.get(timeout=35)
        except queue.Empty:
            raise HostError(f"{method} timed out; check the library before retrying.") from None
        finally:
            with self.lock:
                self.pending.pop(rid, None)
        if "error" in reply or "result" not in reply:
            error = reply.get("error") or {}
            raise HostError(f"{method}: {str(error.get('message', 'request failed'))[:180]}")
        return reply["result"]

    def notify(self, text, level="info"):
        self.send("req", id=uuid.uuid4().hex, method="notify.toast", params={"text": text, "level": level})

    def scene(self):
        children = [
            {"id": "intro", "kind": "text", "text": f"Analyze {len(self.ids)} selected local image(s). Images are read and scored on this computer and are never uploaded."},
            {"id": "details", "kind": "text", "text": "This model can be wrong. Pigeon stores the score and model details, and adds or removes only the 'NSFW (local model)' tag at a score of 0.80."},
        ]
        if self.busy:
            children.append({"id": "working", "kind": "text", "text": "Working. The result will appear as a notification."})
        else:
            # Only a quick presence check on the protocol thread. Integrity is checked in the worker.
            if model.model_path(self.data).is_file():
                children.append({"id": "scan", "kind": "button", "label": "Scan selected images locally", "variant": "primary", "on": ["click"]})
            children.extend([
                {"id": "download-info", "kind": "text", "text": "The separate model download contacts Hugging Face (87 MB). It does not read or scan any images."},
                {"id": "download", "kind": "button", "label": "Download or repair model", "on": ["click"]},
            ])
        self.send("ui.set", instance=self.instance, scene={"id": "root", "kind": "column", "gap": 10, "padding": 12, "children": children})

    def handle(self, message):
        kind = message.get("t")
        with self.lock:
            if kind == "res":
                waiter = self.pending.pop(message.get("id"), None)
                if waiter:
                    waiter.put_nowait(message)
            elif kind == "hello":
                self.send("ready", plugin={"id": ID, "version": VERSION}, protocol=PROTOCOL_VERSION)
            elif kind == "ping":
                self.send("pong", id=message.get("id"))
            elif kind == "command" and message.get("command") == "analyze":
                if self.busy:
                    self.notify("The local NSFW plugin is already working.")
                    return
                context = message.get("context") or {}
                ids = context.get("ids")
                if context.get("source") is not None or not isinstance(ids, list) or not 1 <= len(ids) <= MAX_SELECTION or not all(isinstance(i, str) and i for i in ids):
                    self.notify("Select 1 to 20 images from the local Pigeon library.", "warning")
                    return
                if self.instance and self.visible:
                    self.send("req", id=uuid.uuid4().hex, method="window.close_modal", params={"instance": self.instance})
                self.ids = tuple(dict.fromkeys(ids))
                self.instance = f"{ID}/consent#{uuid.uuid4().hex}"
                self.visible = False
                self.send("req", id=uuid.uuid4().hex, method="window.open_modal", params={"contribution": "consent", "instance": self.instance})
            elif kind == "visibility" and self.instance and message.get("instance") == self.instance:
                self.visible = message.get("visible") is True
                if self.visible:
                    self.scene()
            elif kind == "ui.event" and self.visible and not self.busy and message.get("instance") == self.instance and message.get("type") == "click":
                operation = message.get("node")
                if operation == "download" or (operation == "scan" and model.model_path(self.data).is_file()):
                    self.busy = True
                    self.scene()
                    threading.Thread(target=self.work, args=(operation, self.ids), daemon=True).start()

    def work(self, operation, ids):
        try:
            if operation == "download":
                model.download(self.data)
                self.notify("Verified model is ready. Select Scan to analyze images locally.")
            else:
                self.scan(ids)
        except (HostError, model.ModelError) as error:
            self.notify(str(error), "error")
        except Exception as error:
            # Exception text may contain local paths or network credentials; don't send it to Pigeon.
            self.notify(f"Local NSFW {operation} failed ({type(error).__name__}). See the plugin README.", "error")
        finally:
            with self.lock:
                self.busy = False
                if self.visible:
                    self.scene()

    def scan(self, ids):
        records = self.rpc("library.get", ids=ids)["items"]
        by_id = {row.get("id"): row for row in records}
        paths = {}
        for asset_id in ids:
            asset = by_id.get(asset_id, {})
            path = asset.get("path")
            if asset.get("kind") == "image" and isinstance(path, str) and Path(path).is_absolute():
                paths[asset_id] = path
        if not paths:
            raise model.ModelError("None of the selected images is accessible as a local file.")
        classifier = model.Classifier(self.data)
        stored = tagged = failed = 0
        skipped = len(ids) - len(paths)
        for asset_id, path in paths.items():
            try:
                # Non-blocking open avoids hanging on a file replaced with a FIFO.
                fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
                with os.fdopen(fd, "rb") as stream:
                    before = os.fstat(stream.fileno())
                    if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_FILE_BYTES:
                        raise model.ModelError("Not a regular image within the 100 MiB file limit.")
                    score = classifier.score(stream)
                current = os.stat(path)
                if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns):
                    raise model.ModelError("Image changed during analysis.")
            except (OSError, ValueError, model.ModelError, classifier.Image.DecompressionBombError, classifier.Image.DecompressionBombWarning):
                skipped += 1
                continue
            try:
                fresh = self.rpc("library.get", ids=[asset_id])["items"]
                if not any(row.get("id") == asset_id and row.get("kind") == "image" and row.get("path") == path for row in fresh):
                    skipped += 1
                    continue
                detected = score >= model.THRESHOLD
                analysis = {"modelId": model.MODEL_ID, "revision": model.REVISION, "sha256": model.SHA256,
                            "analyzedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                            "threshold": model.THRESHOLD, "label": "nsfw" if detected else "normal"}
                self.rpc("library.set_meta", id=asset_id, meta={"nsfw": score, "nsfwAnalysis": analysis})
                stored += 1
                self.rpc("library.set_tags", ids=[asset_id], add=[TAG] if detected else [], remove=[] if detected else [TAG])
                tagged += 1
            except HostError as error:
                failed += 1
                # On host rejection, stop instead of repeating rejected mutations across the selection.
                self.notify(f"Stopped after saving {stored} score(s) and updating {tagged} tag(s). {error}", "error")
                break
        if not failed:
            self.notify(f"Local scan complete: {stored} score(s) saved, {skipped} skipped.", "info" if stored else "warning")


def main():
    data = Path(os.environ.get("PIGEON_PLUGIN_DATA") or Path(__file__).parent / ".data")
    if "--health" in sys.argv:
        from importlib.util import find_spec
        # Installation readiness is distinct from optional inference prerequisites.
        print(json.dumps({"ready": True, "runtimePresent": all(find_spec(name) is not None
            for name in ("numpy", "onnxruntime", "PIL")), "modelVerified": model.verified(model.model_path(data))}))
        return 0
    if "--self-test" in sys.argv:
        try:
            from io import BytesIO
            classifier = model.Classifier(data)
            image = BytesIO()
            classifier.Image.new("RGB", (224, 224), "green").save(image, format="PNG")
            image.seek(0)
            print(json.dumps({"ok": True, "score": classifier.score(image)}))
        except Exception as error:
            message = str(error) if isinstance(error, model.ModelError) else f"Model check failed ({type(error).__name__})."
            print(json.dumps({"ok": False, "error": message}))
            return 1
        return 0
    plugin = Plugin(data)
    for line in sys.stdin:
        try:
            message = parse_incoming(line)
            if message.get("v") != PROTOCOL_VERSION:
                continue
            if message.get("t") == "shutdown":
                break
            plugin.handle(message)
        except (ProtocolError, ValueError, TypeError, AttributeError):
            print("Ignored a malformed host message.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
