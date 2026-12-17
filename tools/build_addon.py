from pathlib import Path
import ast
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addon"
SOURCE = ADDON / "appModules" / "opencode-desktop.py"
MANIFEST = ADDON / "manifest.ini"
OUTPUT_DIR = ROOT / "dist"
OUTPUT = OUTPUT_DIR / "opencodeNvda-1.19.nvda-addon"

REQUIRED = {
    "LICENSE",
    "manifest.ini",
    "appModules/opencode-desktop.py",
    "doc/readme.html",
    "doc/pt_PT/readme.html",
    "doc/en/readme.html",
    "doc/es/readme.html",
}

def main():
    source_text = SOURCE.read_text(encoding="utf-8")
    ast.parse(source_text, filename=str(SOURCE))

    OUTPUT_DIR.mkdir(exist_ok=True)
    with zipfile.ZipFile(OUTPUT, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(ROOT / "LICENSE", "LICENSE")
        archive.write(MANIFEST, "manifest.ini")
        archive.write(SOURCE, "appModules/opencode-desktop.py")
        for doc in sorted((ADDON / "doc").rglob("*")):
            if doc.is_file():
                archive.write(doc, doc.relative_to(ADDON).as_posix())

    with zipfile.ZipFile(OUTPUT, "r") as archive:
        names = set(archive.namelist())
        missing = REQUIRED - names
        if missing:
            raise SystemExit(f"Missing required files: {sorted(missing)}")
        bad = archive.testzip()
        if bad:
            raise SystemExit(f"Corrupt archive member: {bad}")

    print(f"Package created: {OUTPUT}")
    print(f"Size: {OUTPUT.stat().st_size} bytes")
    print("Python syntax: OK")
    print("Package integrity: OK")

if __name__ == "__main__":
    main()
