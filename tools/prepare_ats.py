"""Run the ATS bootstrap from a source checkout without installing the package."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from rvperf.ats_toolchain import main

    main()
