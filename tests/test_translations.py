"""Catalog coverage and generated asset consistency, without extra dependencies."""
import json
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class Translations(unittest.TestCase):
    def test_literal_keys(self):
        keys = set()
        for path in (ROOT / 'src').rglob('*.rs'):
            if path.name == 'translations_generated.rs':
                continue
            for literal in re.findall(r'\btrf?\(\s*("(?:[^"\\]|\\.)*")', path.read_text()):
                keys.add(json.loads(literal))
        self.assertGreater(len(keys), 30)
        for code in 'de fr es it pt nl pl'.split():
            table = json.loads((ROOT / f'translations/{code}.json').read_text())
            table.update(json.loads((ROOT / f'translations/extra/{code}.json').read_text()))
            self.assertEqual(keys - table.keys(), set(), code)
            for key in keys:
                self.assertEqual(set(re.findall(r'\{\d+\}', key)), set(re.findall(r'\{\d+\}', table[key])), (code, key))

    def test_mac_app_keys(self):
        """Every tr("...") / trf("...") in the Swift app is in all eight catalogs
        (base, extra and mac), with the same placeholders."""
        keys = set()
        for path in (ROOT / 'Sources').rglob('*.swift'):
            for literal in re.findall(r'\btrf?\(\s*("(?:[^"\\]|\\.)*")', path.read_text()):
                keys.add(json.loads(literal))
        # Keys passed through variables (runtime states, free results, model states).
        keys |= {"not installed", "stopped", "1 model loaded", "{0} models loaded", "model sleeping (GPU free)",
                 "running, no model", "sleeping", "loading", "unloaded", "Model memory freed",
                 "Model memory not fully freed", "Nothing could be unloaded", "Nothing to free",
                 "generating {0} / {1} tokens ({2}%)", "last reply {0} / {1} tokens ({2}%)"}
        self.assertGreater(len(keys), 40)
        for code in 'en de fr es it pt nl pl'.split():
            table = {}
            for part in ('', 'extra/', 'mac/'):
                table.update(json.loads((ROOT / f'translations/{part}{code}.json').read_text()))
            self.assertEqual(keys - table.keys(), set(), code)
            for key in keys:
                self.assertEqual(set(re.findall(r'\{\d+\}', key)), set(re.findall(r'\{\d+\}', table[key])), (code, key))

    def test_mac_titles_match_the_collector(self):
        """The titles llm-monitor.py --free returns are catalog keys."""
        script = (ROOT / 'scripts/llm-monitor.py').read_text()
        mac = json.loads((ROOT / 'translations/mac/en.json').read_text())
        extra = json.loads((ROOT / 'translations/extra/en.json').read_text())
        for title in ("Model memory freed", "Model memory not fully freed", "Nothing could be unloaded", "Nothing to free"):
            self.assertIn(f'"{title}"', script)
            self.assertIn(title, {**mac, **extra})

    def test_generated_assets(self):
        path = ROOT / 'src/translations_generated.rs'
        before = path.read_bytes()
        subprocess.run([str(ROOT / 'tools/gen-translations')], check=True)
        self.assertEqual(before, path.read_bytes())
