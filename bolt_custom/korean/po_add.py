"""Append Korean menu entries to app_ko.po (only msgids not already translated); verify the file still parses."""
import json, sys
from pathlib import Path
from openpilot.system.ui.lib.multilang import load_translations

po, entries = Path(sys.argv[1]), json.load(open(sys.argv[2], encoding="utf-8"))
existing, _ = load_translations(po)


def esc(s):
  return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


added, skipped, empty_existing = [], [], []
for src, dst in entries.items():
  if existing.get(src):
    skipped.append(src)
  elif src in existing:
    empty_existing.append(src)
  else:
    added.append((src, dst))
if empty_existing:
  sys.exit(f"msgids present with empty msgstr (edit by hand): {empty_existing}")
with open(po, "a", encoding="utf-8") as f:
  f.write("\n# Local Korean menu translations (comma3 Bolt, 2026-12-08)\n")
  for src, dst in added:
    f.write(f'\nmsgid "{esc(src)}"\nmsgstr "{esc(dst)}"\n')
after, _ = load_translations(po)
bad = [s for s, d in added if after.get(s) != d]
if bad:
  sys.exit(f"parse mismatch after append: {bad}")
if any(after.get(k) != v for k, v in existing.items() if v):
  sys.exit("existing translations changed")
print(f"added {len(added)}, already translated {len(skipped)}: {skipped}")
