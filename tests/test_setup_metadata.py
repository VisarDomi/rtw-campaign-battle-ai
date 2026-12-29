"""Verify custom-battle binary header normalization without requiring local game files."""
import struct
import unittest

from eb_ai.runtime.custom_setup import (
    Army,
    Unit,
    normalize_ui_metadata,
    read_battle,
    write_battle,
)


def _synthetic_legacy_cbt() -> bytes:
    """Build a valid version-3 custom-battle container with legacy UI metadata bytes."""
    header = bytearray(77)
    struct.pack_into('<I', header, 0, 3)    # version 3
    header[61] = 0                          # legacy UI metadata bytes at offsets 61..64, 66
    header[62] = 0
    header[63] = 0
    header[64] = 0
    header[66] = 0
    struct.pack_into('<I', header, 71, 8)   # 8 army slots
    label = 'synthetic_field'.encode('utf-16-le')
    struct.pack_into('<H', header, 75, len(label) // 2)
    header.extend(label)
    header.extend(b'\x00\x00')
    armies = tuple(
        Army(faction=i, human=1 if i == 0 else 0, team=i % 2, budget=10000, unknown=0, flag=0, units=(Unit(index=i),))
        if i < 2
        else Army(faction=21, human=0, team=0, budget=0, unknown=0, flag=0, units=())
        for i in range(8)
    )
    return write_battle(bytes(header), armies, b'\x00' * 16)


class SetupMetadataTests(unittest.TestCase):
    def test_legacy_saved_header_normalizes_without_changing_scenario_or_armies(self):
        source = _synthetic_legacy_cbt()
        header, armies, footer = read_battle(source)
        normalized, receipt = normalize_ui_metadata(header)
        changed = [i for i, (x, y) in enumerate(zip(header, normalized)) if x != y]
        self.assertEqual(changed, [61, 62, 63, 64, 66])
        result = write_battle(normalized, armies, footer)
        self.assertEqual(result[len(header):], source[len(header):])
        self.assertEqual(receipt['changed_byte_offsets'], changed)
        self.assertEqual(normalize_ui_metadata(normalized), (normalized, None))

    def test_unknown_metadata_does_not_get_silently_rewritten(self):
        source = _synthetic_legacy_cbt()
        header = bytearray(read_battle(source)[0])
        header[66] = 2
        with self.assertRaises(ValueError):
            normalize_ui_metadata(bytes(header))

    def test_game_written_city_fort_and_field_river_variants_are_preserved(self):
        source = _synthetic_legacy_cbt()
        normalized, _ = normalize_ui_metadata(read_battle(source)[0])
        for flag in (0, 1):
            header = bytearray(normalized)
            header[66] = flag
            self.assertEqual(normalize_ui_metadata(bytes(header)), (bytes(header), None))


if __name__ == '__main__':
    unittest.main()
