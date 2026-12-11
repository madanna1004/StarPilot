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


if __name__ == "__main__":
  unittest.main()