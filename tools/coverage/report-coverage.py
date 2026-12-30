# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
"""Write the JSON and XML coverage reports and enforce the coverage threshold.

Generating both reports plus the terminal summary in one process avoids loading
the coverage data and source files three separate times.
"""

import sys

from coverage import Coverage


def main() -> int:
    data_file, outdir, threshold = sys.argv[1], sys.argv[2], float(sys.argv[3])
    cov = Coverage(data_file=data_file)
    cov.load()
    cov.json_report(outfile=f"{outdir}/coverage-summary.json")
    cov.xml_report(outfile=f"{outdir}/coverage.xml")
    total = cov.report()
    if total < threshold:
        print(
            f"FAIL Required test coverage of {threshold}% not reached. "
            f"Total coverage: {total:.2f}%"
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
