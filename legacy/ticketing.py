"""Retired script entry point. All interactive flows now use the shared CLI."""

if __name__ == "__main__":
    import sys
    from pathlib import Path

    if not __package__:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

    from cli.terminal import main

    main()
