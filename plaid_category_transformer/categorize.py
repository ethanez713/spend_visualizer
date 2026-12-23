"""Root entry-point shim → src.cli:main.

    ./.venv/bin/python categorize.py [--input ...] [--no-drive] [--no-llm]

All real code lives in ``src/`` (run via this thin shim, matching the house layout of
``transactions``).
"""
from src.cli import main

if __name__ == "__main__":
    main()
