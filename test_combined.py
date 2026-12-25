import tempfile
from pathlib import Path
import unittest
from combined_build import SOURCES, chunks, field, join_dat, rename, varint, cached_source

class CombinedTests(unittest.TestCase):
    def test_exact_payload_and_prefixes(self):
        for kind in ('domain', 'network'):
            payload = field(2, field(1, b'\\x08\\x01') + field(2, b'^test\\\\d+\\.example$') + field(3, b'attribute'))
            payload += varint(3*8) + varint(1)  # inverse match / unknown field
            payload += field(22, b'unknown')
            original = field(1, b'YOUTUBE') + payload
            body = field(1, original)
            sources = [(s, body) for s in SOURCES]
            result, names = join_dat(sources)
            self.assertEqual(names, [s + '_youtube' for s in SOURCES])
            for s, (n, w, raw, encoded) in zip(SOURCES, chunks(result)):
                self.assertEqual((n,w), (1,2))
                self.assertEqual(raw, field(1, (s.upper()+'_YOUTUBE').encode()) + payload)
            self.assertEqual(body, field(1, original))
            with self.assertRaises(ValueError):
                join_dat(sources + [sources[0]])
    def test_roscom_cache_location(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work) / 'site'
            child = root / 'roscomvpn'
            child.mkdir(parents=True)
            for kind in ('geosite', 'geoip'):
                written = cached_source(child.parent, 'roscomvpn', kind)
                written.write_bytes(b'checked upstream')
                self.assertEqual(cached_source(root, 'roscomvpn', kind).read_bytes(), b'checked upstream')
                self.assertNotIn(root, written.parents)

    def test_invalid_input(self):
        for raw in [b'', field(2,b'bad'), field(1,b'X')+field(1,b'Y')]:
            with self.assertRaises(ValueError):
                rename(raw,'tachyon')

if __name__ == '__main__':
    unittest.main()
