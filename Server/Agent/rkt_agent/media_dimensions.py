"""Separate delivery dimensions from the model's aligned sampling dimensions."""
import math
import os
import subprocess
from pathlib import Path


def positive(value, name):
    if type(value) is not int or value <= 0:
        raise ValueError(name + ' must be a positive integer')
    return value


def delivery(args, video=False):
    if 'width' in args or 'height' in args:
        w = positive(args['width'], 'width') if 'width' in args else None
        h = positive(args['height'], 'height') if 'height' in args else None
        return w or max(1, round(h * 16 / 9)), h or max(1, round(w * 9 / 16))
    short = positive(args.get('resolution', 720 if video else 1080), 'resolution')
    return round(short * 16 / 9), short


def sampling(width, height, video=False):
    # Keep inference near the supported native working size, even for 4K/8K delivery.
    unit, minimum, maximum, area = (16, 320, 1280, 960 * 544) if video else (64, 384, 1536, 1024 * 1024)
    scale = min(1.0, math.sqrt(area / (width * height)), maximum / max(width, height))
    def align(x):
        return max(minimum, min(maximum, round(x * scale / unit) * unit))
    return align(width), align(height)


def resize_images(c, files, size):
    from .av import executable
    for file in files:
        path = Path(file)
        if path.suffix.lower() not in ('.png', '.jpg', '.jpeg', '.webp'):
            continue
        tmp = path.with_name(path.stem + '.resize-tmp' + path.suffix)
        try:
            subprocess.run([executable(c), '-nostdin', '-v', 'error', '-y', '-i', str(path),
                            '-vf', f'scale={size[0]}:{size[1]}:flags=lanczos', '-frames:v', '1', str(tmp)],
                           check=True, timeout=1800, capture_output=True,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
