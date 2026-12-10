"""Check that a packaged webview reaches the native bridge in a disposable data root."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile


def main():
    binary = Path(sys.argv[1]).resolve(strict=True)
    if sys.platform == "darwin" and binary.is_dir():
        import plistlib
        info = plistlib.loads((binary / "Contents/Info.plist").read_bytes())
        binary = binary / "Contents/MacOS" / info["CFBundleExecutable"]
    with tempfile.TemporaryDirectory(prefix="trains-startup-") as root:
        args = [str(binary), "--data-dir", root, "--smoke-startup"]
        if binary.suffix == ".AppImage":
            binary.chmod(binary.stat().st_mode | 0o100)
        subprocess.run(args, check=True, timeout=90, env={**os.environ, "APPIMAGE_EXTRACT_AND_RUN": "1"})
        if not Path(root, "frontend-ready").is_file():
            raise SystemExit("The packaged frontend never requested its initial state.")
    print("Packaged frontend reached the native bridge.")


if __name__ == "__main__":
    main()
