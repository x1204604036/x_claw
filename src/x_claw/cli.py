"""Compatibility imports; the only command-line operation starts the Web app."""

from .api import run
from .application import execute_turn as _execute_turn

main = run

__all__ = ["main", "run", "_execute_turn"]


if __name__ == "__main__":
    run()
