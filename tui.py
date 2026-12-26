"""Compatibility launcher for the terminal client."""
from cli.terminal import TUIApp, main

__all__ = ["TUIApp", "main"]


if __name__ == "__main__":
    main()
