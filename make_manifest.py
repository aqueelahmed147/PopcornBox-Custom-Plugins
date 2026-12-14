#!/usr/bin/env python3
"""Write manifest.json for the PopcornBox custom plugins in this folder.

The plugins live in provider/; each manifest entry's "filename" is its
path relative to manifest.json ("provider/yts.py"). Run this after changing
any plugin (and raise that plugin's `version`):

    python3 make_manifest.py

Each plugin's id, name, version, description, media types and capabilities
are read from its `class Scraper` without running the file; the sha256 is
the file's. Serve or push this folder and add its manifest.json URL in
Preferences > Custom Plugins > Repositories.
"""

import ast
import hashlib
import json
import sys
from pathlib import Path

REPO = {
    "type": "popcornbox-python",
    "name": "PopcornBox Plugins",
    "version": "1.0.0",
    "author": "Aqueel Ahmed",
    "description": "Custom stream and catalog plugins for PopcornBox",
}
PLUGIN_DIR = "provider"
FIELDS = ("id", "name", "version", "description", "media_types", "capabilities", "minAppVersion")


def scraper_attrs(path: Path) -> dict:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=path.name)
    consts = {}
    for node in tree.body:  # module constants such as VERSION = "1.2.0"
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                consts[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "Scraper":
            attrs = {}
            for item in node.body:
                if isinstance(item, ast.Assign) and len(item.targets) == 1 and isinstance(item.targets[0], ast.Name):
                    key = item.targets[0].id
                    if key not in FIELDS and key != "min_app_version":
                        continue
                    if isinstance(item.value, ast.Name) and item.value.id in consts:
                        attrs[key] = consts[item.value.id]
                        continue
                    try:
                        attrs[key] = ast.literal_eval(item.value)
                    except ValueError:
                        pass
            return attrs
    raise ValueError("no class Scraper")


def main():
    here = Path(__file__).resolve().parent
    plugins, errors, seen = [], [], {}
    for f in sorted((here / PLUGIN_DIR).glob("*.py")):
        if f.name.startswith(("_", ".")):
            continue
        try:
            a = scraper_attrs(f)
        except (SyntaxError, ValueError) as e:
            errors.append(f"{f.name}: {e}")
            continue
        pid = a.get("id") or f"custom.{f.stem}"
        if pid in seen:
            errors.append(f"{f.name}: id {pid} is also used by {seen[pid]}")
            continue
        seen[pid] = f.name
        entry = {
            "id": pid,
            "name": a.get("name") or f.stem,
            "filename": f"{PLUGIN_DIR}/{f.name}",
            "version": str(a.get("version") or "1.0.0"),
            "sha256": hashlib.sha256(f.read_bytes()).hexdigest(),
        }
        for key in ("description", "media_types", "capabilities"):
            if a.get(key):
                entry[key] = a[key]
        min_app = a.get("minAppVersion") or a.get("min_app_version")
        if min_app:
            entry["minAppVersion"] = str(min_app)
        plugins.append(entry)

    manifest = {**REPO, "plugins": plugins}
    (here / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for p in plugins:
        print(f"  {p['id']:<28} v{p['version']:<8} {p['filename']}")
    print(f"manifest.json: {len(plugins)} plugins")
    for e in errors:
        print(f"  SKIPPED {e}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
