"""Fetch the camera page's pose tracker at image build time, so forge serves it itself.

The page used to load it from cdn.jsdelivr.net and storage.googleapis.com. Code from another site
running on forge's own address can do anything the app can (read or delete everything through the
API), so the code is now pinned to one npm release and checked against npm's published SHA-512
before it goes into the image. The model files are data, not code: they come from Google's
versioned (not "latest") URLs.

Run by the Dockerfile:  python3 forge/vendor.py /vendor
Any failure fails the image build, so a bad download is never cached into later builds; when a
build fails, Docker keeps the running app as it was.
"""
import base64
import hashlib
import io
import sys
import tarfile
import urllib.request
from pathlib import Path

VERSION = "1.5.0"
TARBALL = f"https://registry.npmjs.org/@mediapipe/tasks-vision/-/tasks-vision-{VERSION}.tgz"
INTEGRITY = "sha512-xO/MMBsBGxJAdFMWOh4B95tPC4sP1p7qIYL3M3Is69r/h7/Vc0dfYAj4+MQRXQDG8TwwPzflgldiH/2FGrX6EQ=="
KEEP = ("package/vision_bundle.mjs", "package/LICENSE", "package/NOTICE",
        "package/wasm/vision_wasm_internal.js", "package/wasm/vision_wasm_internal.wasm",
        "package/wasm/vision_wasm_module_internal.js", "package/wasm/vision_wasm_module_internal.wasm")
# The versioned URL first; "latest" (which the page used before) if Google hasn't published it.
MODELS = {m: [f"https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_{m}/float16/{v}/pose_landmarker_{m}.task"
              for v in ("1", "latest")] for m in ("lite", "full", "heavy")}


def get(url, timeout=120):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def check(blob, integrity):
    algo, want = integrity.split("-", 1)
    got = base64.b64encode(hashlib.new(algo, blob).digest()).decode()
    if got != want:
        raise SystemExit(f"tasks-vision {VERSION}: checksum mismatch ({algo} {got}); refusing to use it")


def main(out):
    root = Path(out) / f"mediapipe-{VERSION}"
    (root / "wasm").mkdir(parents=True, exist_ok=True)
    (root / "models").mkdir(exist_ok=True)
    try:
        blob = get(TARBALL)
    except OSError as e:
        raise SystemExit(f"vendor: couldn't download tasks-vision ({e}); try the build again when forge has internet")
    check(blob, INTEGRITY)
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as t:
        for name in KEEP:
            data = t.extractfile(name).read()
            (root / name.removeprefix("package/")).write_bytes(data)
    print(f"vendor: tasks-vision {VERSION} verified", file=sys.stderr)
    for m, urls in MODELS.items():
        data, errors = None, []
        for url in urls:
            try:
                data = get(url)
                break
            except OSError as e:
                errors.append(f"{url.split('/float16/')[1].split('/')[0]}: {e}")
        if data is None:
            raise SystemExit(f"vendor: couldn't download the {m} model ({'; '.join(errors)})")
        (root / "models" / f"pose_landmarker_{m}.task").write_bytes(data)
        print(f"vendor: {m} model {len(data) // 1024} KiB from {url} sha256 {hashlib.sha256(data).hexdigest()}", file=sys.stderr)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "vendor")
