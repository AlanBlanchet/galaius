"""`python -m galaius.agents.outlive …`: the launcher's command line (`galaius.agents.outlive`)."""

import sys

from galaius.agents.outlive import main_for

if __name__ == "__main__":
    main_for(sys.argv[1:])
