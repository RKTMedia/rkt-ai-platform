"""RKT AI desktop client; no model weights or inference runtime."""

from pathlib import Path

__version__ = (Path(__file__).resolve().parents[1] / 'VERSION').read_text(encoding='utf-8-sig').strip()
