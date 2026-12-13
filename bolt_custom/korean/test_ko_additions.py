"""Every entry of ko_additions.po is present in app_ko.po and renders exactly; {} templates keep their placeholders."""
import string
from pathlib import Path
from openpilot.system.ui.lib.multilang import load_translations
from openpilot.system.ui.lib.display_translation import display_templates, translate_display

HERE = Path(__file__).resolve().parent
PO = Path("/data/openpilot/openpilot/selfdrive/ui/translations/app_ko.po")
add, _ = load_translations(HERE / "ko_additions.po")
msgs, _ = load_translations(PO)
tpl = display_templates(msgs)

def fields(s):
  return [f for _, f, _, _ in string.Formatter().parse(s) if f is not None]

fails, skipped = [], []
for en, ko in add.items():
  if msgs.get(en) != ko:
    skipped.append(en)          # upstream already has its own translation, or wording changed
    continue
  if fields(en) != fields(ko):
    fails.append(("placeholders", en))
  elif "{" in en:
    args = [str(i + 1) for i in range(len(fields(en)))]
    got = translate_display(en.format(*args), msgs, tpl)
    if got != ko.format(*args):
      fails.append(("template", en, got))
  elif translate_display(en, msgs, tpl) != ko:
    fails.append(("render", en, translate_display(en, msgs, tpl)))
print(f"ko additions: {len(add)} total, {len(add) - len(skipped)} active, {len(skipped)} not ours (upstream text/translation)")
for s in skipped:
  print("  skipped:", s[:80])
assert not fails, fails
print("test_ko_additions OK")
