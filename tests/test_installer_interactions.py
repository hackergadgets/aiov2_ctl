"""Fast three-way dependency checks alongside the exhaustive boot safety test."""
import itertools
import unittest

import aiov2_ctl as ctl


def selections(columns):
    # Label columns with distinct binary numbers. For any three labels, the
    # two differences from the first are distinct non-zero vectors over GF(2).
    # Their parities can therefore take all four values. Complementing every
    # row gives both choices for the first bit, hence all eight assignments.
    for mask in range(1 << (len(columns) - 1).bit_length()):
        chosen = {key for i, key in enumerate(columns) if bin(i & mask).count("1") % 2}
        yield chosen
        yield set(columns) - chosen


class InstallerInteractions(unittest.TestCase):
    def setUp(self):
        self.features = {row["key"]: row for row in ctl.FEATURES}
        self.required = {k for k, row in self.features.items() if row["required"]}
        self.options = sorted(self.features.keys() - self.required)
        self.hardware = sorted({row["hardware"] for row in ctl.FEATURES if row["hardware"]})
        self.columns = self.options + ["hw." + key for key in self.hardware]
        self.assertEqual(len(set(self.columns)), len(self.columns))
        self.rows = list(selections(self.columns))

    def test_every_triple_has_all_eight_assignments(self):
        for x, y, z in itertools.combinations(self.columns, 3):
            seen = {(x in r, y in r, z in r) for r in self.rows}
            self.assertEqual(len(seen), 8, (x, y, z))

    def test_package_and_hardware_steps_match_dependency_closure(self):
        for row in self.rows:
            chosen = sorted(row.intersection(self.options))
            facts = {key: "hw." + key in row for key in self.hardware}
            with self.subTest(chosen=chosen, facts=facts):
                expected = self.required.union(chosen)
                while True:
                    expanded = expected.union(*(self.features[k]["needs"] for k in expected))
                    if expanded == expected:
                        break
                    expected = expanded
                self.assertEqual(set(ctl.resolve_features(chosen)), expected)
                packages = {k: tuple(self.features[k]["apt"]) for k in expected if self.features[k]["apt"]}
                missing = {k for k in expected if facts.get(self.features[k]["hardware"]) is False}
                for installed in (set(), set(itertools.chain.from_iterable(packages.values()))):
                    plan = ctl.install_plan(chosen, facts, {"installed": installed})
                    self.assertEqual(len(plan), len({step["id"] for step in plan}))
                    self.assertCountEqual([(s["feature"], tuple(s["packages"])) for s in plan if s["kind"] == "apt"],
                                          packages.items())
                    self.assertEqual({s["feature"] for s in plan if s["id"].endswith(".hardware")}, missing)
