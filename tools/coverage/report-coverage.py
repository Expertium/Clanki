# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
"""Write the JSON and XML coverage reports and enforce the coverage threshold.

Writing both reports in one process avoids loading the coverage data and source
files twice, merging parallel worker files in the same process avoids spawning
`coverage combine`, and reading the total from the JSON report avoids a third
analysis pass for the terminal summary.
"""

import json
import sys
from pathlib import Path

from coverage import Coverage


def main() -> int:
    data_file, outdir, threshold = sys.argv[1], sys.argv[2], float(sys.argv[3])
    data_path = Path(data_file)
    cov = Coverage(data_file=str(data_path))
    if any(data_path.parent.glob(data_path.name + ".*")):
        cov.combine([str(data_path.parent)])
    else:
        cov.load()
    summary_path = f"{outdir}/coverage-summary.json"
    cov.json_report(outfile=summary_path)
    cov.xml_report(outfile=f"{outdir}/coverage.xml")
    with open(summary_path, encoding="utf-8") as summary_file:
        total = json.load(summary_file)["totals"]["percent_covered"]
    if total < threshold:
        print(
            f"FAIL Required test coverage of {threshold}% not reached. "
            f"Total coverage: {total:.2f}%"
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
