"""Build the distributable from an allowlist, never from the installed tree."""
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

root = Path(__file__).resolve().parent
manifest = json.loads((root / "_manifest.json").read_text("utf-8"))
name = manifest["urls"]["repository"].rstrip("/").split("/")[-1]
output = root.parent / f"{name}-{manifest['version']}.zip"
files = ["_manifest.json", "plugin.py", "commands.py", "fflogs.py", "render.py", "review.py",
         "raids.json", "icon.png", "README.md", "LICENSE", "fonts/OFL.txt", "fonts/NotoSansSC.ttf"]
files.extend(f"design/assets/{p.name}" for p in sorted((root / "design/assets").glob("*.png"))
             if p.stem.isdecimal() and p.stem != "62134")
with ZipFile(output, "w", ZIP_DEFLATED) as archive:
    for filename in files:
        archive.write(root / filename, filename)
with ZipFile(output) as archive:
    assert archive.testzip() is None
print(output.name, len(files), output.stat().st_size)
