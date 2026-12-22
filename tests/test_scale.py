"""The scale check generator with few components: connected SWCs that define the same names."""
from pathlib import Path
import tempfile
import unittest

from scripts.scale_check import scale_check


class TestScaleCheck(unittest.TestCase):
    def test_five_components(self):
        with tempfile.TemporaryDirectory() as folder:
            rows = dict(scale_check(Path(folder).resolve(), 5, 200))
        # The check itself fails unless both replays match the Python model.
        self.assertEqual({name: rows[name] for name in ('components', 'runnables', 'ticks', 'isolated symbols')},
                         {'components': 5, 'runnables': 15, 'ticks': 200, 'isolated symbols': 4})


if __name__ == '__main__':
    unittest.main()
