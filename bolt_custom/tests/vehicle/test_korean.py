"""Our Korean menu texts are present and keep their placeholders."""
import string
import unittest
from pathlib import Path

from openpilot.system.ui.lib.multilang import load_translations

ROOT = Path(__file__).resolve().parents[3]


def fields(text):
  return [name for _, name, _, _ in string.Formatter().parse(text) if name is not None]


class TestKorean(unittest.TestCase):
  def test_additions_are_in_the_catalog(self):
    ours, _ = load_translations(ROOT / "bolt_custom/korean/ko_additions.po")
    catalog, _ = load_translations(ROOT / "openpilot/selfdrive/ui/translations/app_ko.po")
    self.assertGreater(len(ours), 50)
    for english, korean in ours.items():
      with self.subTest(english=english[:60]):
        self.assertTrue(catalog.get(english))
        self.assertEqual(fields(english), fields(korean))


class TestNaviCardFont(unittest.TestCase):
  def test_phone_navi_card_font_has_every_hangul_syllable(self):
    """The Noto KR file is a 766-glyph subset: "시흥IC" drew as "시?IC" on the comma screen (2026-12-22)."""
    from fontTools.ttLib import TTFont
    from openpilot.starpilot.ui import onroad_carrot_navi as navi
    self.assertEqual(navi.FONT_FILE.name, "KaiGenGothicKR-Bold.ttf")
    cmap = TTFont(str(navi.FONT_FILE), lazy=True).getBestCmap()
    missing = [chr(c) for c in range(0xAC00, 0xD7A4) if c not in cmap]
    self.assertEqual(missing, [])
    self.assertEqual(sorted(c for c in navi.BASE_CHARS if ord(c) not in cmap), [])  # ASCII, arrows, the card's words


if __name__ == "__main__":
  unittest.main()