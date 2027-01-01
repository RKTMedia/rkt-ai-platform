"""Stable GUI entry point for existing shortcuts and scheduled tasks."""

def main():
    from .qt_gui import main as qt_main
    return qt_main()


if __name__ == '__main__':
    raise SystemExit(main())
