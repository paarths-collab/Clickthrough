"""Back to the seeded state: the same as a fresh seed. The test clock seam is left alone."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from seed import seed  # noqa: E402

seed()
