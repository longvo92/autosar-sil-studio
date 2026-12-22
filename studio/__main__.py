"""python -m studio [PROJECT.json]; the packaged executable starts here as well."""
import sys

from studio.app import main


if __name__ == '__main__':
    sys.exit(main())
