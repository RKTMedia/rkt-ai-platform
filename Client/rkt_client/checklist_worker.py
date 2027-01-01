"""Periodic Task Scheduler entry point for the headless client."""
from . import settings


def main():
    if not (settings.ROOT/'workspace.sqlite3').is_file():
        return
    from .headless import main as run_headless
    run_headless(['--once'])


if __name__=='__main__':
    main()
