"""Local destinations for generated and explicitly saved client results."""

import re
from pathlib import Path, PureWindowsPath

from . import infra


CLIENT_ROOT = Path(__file__).resolve().parents[1]


def _directory(parent, name, create):
    child = parent / name
    if child.exists() or child.is_symlink():
        if infra.linked(child) or not child.is_dir():
            raise PermissionError(f"Invalid artifact directory: {child}")
    elif create:
        child.mkdir(exist_ok=True)
        if infra.linked(child):
            raise PermissionError(f"Linked artifact directory: {child}")
    return child


def _filename(name):
    if (not name or name.rstrip(" .") != name or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or PureWindowsPath(name).is_reserved() or infra.sensitive(name)):
        raise ValueError("Invalid artifact name")
    return name


def _scope(space, chat, kind, create):
    if not all(re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value) for value in (space, chat, kind)):
        raise ValueError("Invalid artifact scope")
    path = CLIENT_ROOT
    for part in ("works", infra.CLIENT_ARTIFACTS_DIR, space, chat, kind):
        path = _directory(path, part, create)
    return path


def artifact_path(space, chat, kind, name):
    name = _filename(name)
    return infra.inside(_scope(space, chat, kind, create=True), name)


def existing_artifact(space, chat, kind, value):
    path = Path(value)
    scope = _scope(space, chat, kind, create=False)
    if path.parent != scope:
        raise PermissionError("Artifact is outside the current chat")
    result = infra.inside(scope, _filename(path.name))
    if not result.is_file():
        raise FileNotFoundError(result)
    return result


def save_suggestion(name):
    # The save dialog still lets the user pick another location.
    return str(_directory(CLIENT_ROOT, "works", create=True) / Path(name).name)


def export_results(directory,space,chat,events):
    """Export a snapshot of local results, without overwriting existing files."""
    import shutil
    import tempfile
    files=[]
    for event in events:
        path=Path(event['path'])
        files.append((existing_artifact(space,chat,path.parent.name,path),_filename(event['name'])))
    if not files:raise ValueError('Нет локальных результатов')
    folder=Path(tempfile.mkdtemp(prefix='RKT-',dir=directory))
    for index,(source,name) in enumerate(files,1):
        with source.open('rb') as src,(folder/f'{index:03d}-{name}').open('xb') as dest:
            shutil.copyfileobj(src,dest)
    return folder
