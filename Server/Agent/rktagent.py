"""Compatibility entrypoint for existing automation; one actual CLI."""
from rkt_agent.cli import main
if __name__=='__main__':raise SystemExit(main())
