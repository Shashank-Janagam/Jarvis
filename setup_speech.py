"""Install the optional Windows Vosk runtime and model in this checkout only."""
import hashlib
from pathlib import Path
import subprocess
import sys
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parent
DEPS = ROOT / ".jarvis_deps"
NAME = "vosk-model-small-en-in-0.4"
SHA256 = ""


def main():
    subprocess.run([sys.executable, "-m", "pip", "install", "--target", str(DEPS),
                    "--no-deps", "vosk==0.3.45", "srt==3.5.3"], check=True)
    archive = ROOT / "build" / (NAME + ".zip")
    archive.parent.mkdir(exist_ok=True)
    if not archive.exists():
        urllib.request.urlretrieve("https://alphacephei.com/vosk/models/" + archive.name, archive)
    if SHA256:
        with archive.open("rb") as fp:
            if hashlib.file_digest(fp, "sha256").hexdigest() != SHA256:
                raise ValueError(f"Unexpected Vosk model checksum for {archive}")
    with zipfile.ZipFile(archive) as z:
        z.extractall(DEPS)
    from jarvis_speech import Recognizer
    Recognizer().feed(bytes(2048))
    print("Local recognition ready.")


if __name__ == "__main__":
    main()
