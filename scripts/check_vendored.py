"""Compare the vendored CAN Toolbox files with a CAN Toolbox checkout. Reads only.

    python scripts/check_vendored.py PATH_TO_CAN_TOOLBOX

Line endings are normalized before the comparison. Exit code 0: the same; 1: different; 2: not possible.
"""
import argparse
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
FILES = ('definitions.py', 'definition_tables.py', 'formula.py')
VENDORED = Path('vendor/can_toolbox/blf_mat')
SOURCE = Path('src/can_toolbox/blf_mat')


def content(path):
    return path.read_bytes().replace(b'\r\n', b'\n').replace(b'\r', b'\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('can_toolbox', type=Path, help='Root folder of the CAN Toolbox repository')
    args = parser.parse_args()
    different = []
    try:
        for name in FILES:
            if content(ROOT / VENDORED / name) != content(args.can_toolbox / SOURCE / name):
                different.append(name)
    except OSError as exc:
        print(f'Comparison not possible: {exc}', file=sys.stderr)
        return 2
    if different:
        print(f'Different: {", ".join(different)}')
        return 1
    print(f'Same: {", ".join(FILES)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
