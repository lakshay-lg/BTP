import unittest

from scripts.link_paired_boqs import bali_links, morada_links


def links(rows, item):
    (row,) = [r for r in rows if r["Item"] == item]
    return set(filter(None, row["Stage_ID"].split("|")))


class PairedLinkTests(unittest.TestCase):
    def test_bali_links_almost_every_row(self):
        rows = bali_links()
        self.assertGreaterEqual(sum(bool(r["Stage_ID"]) for r in rows) / len(rows), 0.95)

    def test_bali_rebar_row_feeds_each_listed_element_on_its_floor(self):
        # Item 22: D13 bars for Floor 1 columns, beams and stairs.
        self.assertEqual(links(bali_links(), "22"), {"42", "49", "54"})

    def test_bali_finishes_follow_the_floor(self):
        rows = bali_links()
        self.assertEqual(len({frozenset(links(rows, i)) for i in ("89", "121", "153", "185")}), 4)

    def test_morada_links_most_rows_and_leaves_ambiguous_ones(self):
        rows = morada_links()
        self.assertGreaterEqual(sum(bool(r["Stage_ID"]) for r in rows) / len(rows), 0.85)
        # Machine room has no matching schedule block; switches have no fitting activity.
        self.assertEqual(links(rows, "45"), set())
        self.assertEqual(links(rows, "174"), set())

    def test_morada_building_wide_row_links_every_floor(self):
        self.assertEqual(len(links(morada_links(), "84")), 5)  # ceiling spatterdash, 5 floors


if __name__ == "__main__":
    unittest.main()
