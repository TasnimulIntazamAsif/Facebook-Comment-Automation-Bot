# worker.py - start the background worker that runs campaigns:  python worker.py
import sys

from app.worker import main

if __name__ == "__main__":
    sys.exit(main())
