"""Files in the caller's home folder: make a folder, move, organize.

Every path must resolve (symbolic links followed) inside the caller's home;
'..' is refused outright. Each command runs as the caller, so the kernel's
own permissions apply on top of these checks. Nothing is ever overwritten.
"""
from __future__ import annotations

import os
import time
from typing import List, Tuple

from ..actions import Risk, action
from ..schema import obj
from .common import caller, resolve_in_home, verified

PATH = {"type": "string", "minLength": 1, "maxLength": 4096, "pattern": r"[^\x00]+"}
MAX_ORGANIZE = 1000

TYPES = {
    "Images": {"jpg", "jpeg", "png", "gif", "webp", "heic", "bmp", "tif", "tiff", "svg", "raw", "cr2", "nef", "avif"},
    "Documents": {"pdf", "doc", "docx", "odt", "rtf", "txt", "md", "xls", "xlsx", "ods", "csv", "ppt", "pptx", "odp", "epub"},
    "Audio": {"mp3", "flac", "wav", "ogg", "oga", "opus", "m4a", "aac", "wma"},
    "Video": {"mp4", "mkv", "webm", "mov", "avi", "m4v", "wmv", "flv"},
    "Archives": {"zip", "tar", "gz", "tgz", "xz", "bz2", "zst", "7z", "rar", "deb", "rpm", "iso", "appimage", "snap", "flatpak"},
    "Code": {"py", "js", "ts", "c", "h", "cpp", "rs", "go", "java", "sh", "json", "yaml", "yml", "toml", "html", "css", "ipynb"},
}


def _home(params) -> str:
    return caller(params)["home"]


def _resolve(params, key, must_exist=False) -> Tuple[str, str]:
    return resolve_in_home(params[key], _home(params), must_exist=must_exist)


def _mkdir_check(params):
    real, why = _resolve(params, "path")
    if why:
        return [why]
    if os.path.lexists(real) and not os.path.isdir(real):
        return [f"{params['path']!r} already exists and isn't a folder."]
    return []


def _mkdir_argv(params):
    real, _ = _resolve(params, "path")
    return [["mkdir", "-p", "--", real]]


def _mkdir_verify(params, _parsed):
    real, _ = _resolve(params, "path")
    ok = real is not None and os.path.isdir(real)
    return verified(ok, f"{real} {'exists' if ok else 'was not created'}.", {"path": real})


action(
    id="files.mkdir", title="Make a folder",
    description="Create a folder (and any missing parents) inside your home folder.",
    risk=Risk.USER, runs_as="caller", params=obj({"path": PATH}, ("path",)), needs=("mkdir",), category="files",
    extra_check=_mkdir_check, build=_mkdir_argv, verify=_mkdir_verify,
    examples=("Make a folder called Projects/robot in my home", "Create a Receipts folder in Documents"),
)


def _move_target(params) -> Tuple[str, str, str]:
    source, why = _resolve(params, "source", must_exist=True)
    if why:
        return None, None, why
    destination, why = _resolve(params, "destination")
    if why:
        return None, None, why
    if os.path.isdir(destination) and not os.path.islink(destination):
        destination = os.path.join(destination, os.path.basename(source))
    if destination == source:
        return None, None, "The source and the destination are the same."
    if source == os.path.realpath(_home(params)):
        return None, None, "Your home folder itself can't be moved."
    if os.path.isdir(source) and (destination + "/").startswith(source.rstrip("/") + "/"):
        return None, None, "A folder can't be moved into itself."
    if os.path.lexists(destination):
        return None, None, f"{destination} already exists; HANNAH never overwrites."
    if not os.path.isdir(os.path.dirname(destination)):
        return None, None, f"The folder {os.path.dirname(destination)} doesn't exist; make it first."
    return source, destination, None


def _move_check(params):
    _, _, why = _move_target(params)
    return [why] if why else []


def _move_argv(params):
    source, destination, _ = _move_target(params)
    return [["mv", "-n", "--", source, destination]]


def _moves_from(results) -> List[dict]:
    return [{"from": r.argv[-2], "to": r.argv[-1]} for r in results if r.argv[:1] == ["mv"]]


def _moves_verify(params, parsed):
    moves = parsed["moved"]
    missing = [m for m in moves if not os.path.lexists(m["to"]) or os.path.lexists(m["from"])]
    if missing:
        return verified(False, f"{len(missing)} of {len(moves)} item(s) aren't where they should be.", {"notMoved": missing})
    return verified(True, f"{len(moves)} item(s) are at their new place.", {"moved": len(moves)})


action(
    id="files.move", title="Move or rename a file or folder",
    description="Move or rename something inside your home folder. Refuses to overwrite anything that's already there.",
    risk=Risk.USER, runs_as="caller", params=obj({"source": PATH, "destination": PATH}, ("source", "destination")),
    needs=("mv",), category="files", extra_check=_move_check, build=_move_argv,
    parse=lambda p, results: {"moved": _moves_from(results)}, verify=_moves_verify,
    examples=("Move report.pdf from Downloads to Documents", "Rename notes.txt to ideas.txt", "Move the photos folder into Pictures"),
)


def _category(name: str, by: str, path: str) -> str:
    if by == "date":
        try:
            return time.strftime("%Y-%m", time.localtime(os.lstat(path).st_mtime))
        except OSError:
            return "Unknown date"
    extension = name.rsplit(".", 1)[-1].lower() if "." in name.strip(".") else ""
    for folder, extensions in TYPES.items():
        if extension in extensions:
            return folder
    return "Other"


def _free_name(folder: str, name: str, taken: set) -> str:
    stem, dot, ext = name.rpartition(".") if "." in name.strip(".") else (name, "", "")
    candidate, n = os.path.join(folder, name), 1
    while os.path.lexists(candidate) or candidate in taken:
        candidate = os.path.join(folder, f"{stem} ({n}){dot}{ext}")
        n += 1
    return candidate


def plan_organize(directory: str, by: str) -> List[Tuple[str, str]]:
    """(source, destination) for every visible regular file directly in `directory`; destinations never exist."""
    entries = sorted(os.listdir(directory))
    taken: set = set()
    moves = []
    for name in entries:
        path = os.path.join(directory, name)
        if name.startswith(".") or os.path.islink(path) or not os.path.isfile(path):
            continue
        folder = os.path.join(directory, _category(name, by, path))
        if os.path.lexists(folder) and (os.path.islink(folder) or not os.path.isdir(folder)):
            continue  # something that isn't a real folder holds the name; leave this file alone
        destination = _free_name(folder, name, taken)
        taken.add(destination)
        moves.append((path, destination))
    return moves


def _organize_check(params):
    real, why = _resolve(params, "directory", must_exist=True)
    if why:
        return [why]
    if not os.path.isdir(real):
        return [f"{params['directory']!r} isn't a folder."]
    try:
        count = len(plan_organize(real, params.get("by", "type")))
    except OSError as error:
        return [f"{params['directory']!r} can't be read: {error.strerror}."]
    if count == 0:
        return [f"There are no files to organize directly in {params['directory']!r}."]
    if count > MAX_ORGANIZE:
        return [f"{count} files is more than HANNAH organizes at once ({MAX_ORGANIZE}); organize a smaller folder."]
    return []


def _organize_argv(params):
    real, _ = _resolve(params, "directory", must_exist=True)
    moves = plan_organize(real, params.get("by", "type"))
    folders = sorted({os.path.dirname(dst) for _, dst in moves})
    return [["mkdir", "-p", "--"] + folders] + [["mv", "-n", "--", src, dst] for src, dst in moves]


def _organize_parse(params, results):
    moved = _moves_from(results)
    by_folder = {}
    for item in moved:
        by_folder.setdefault(os.path.basename(os.path.dirname(item["to"])), 0)
        by_folder[os.path.basename(os.path.dirname(item["to"]))] += 1
    return {"directory": params["directory"], "by": params.get("by", "type"), "moved": moved, "byFolder": by_folder}


action(
    id="files.organize", title="Organize a folder",
    description="Sort the files directly in a folder into subfolders by type (Images, Documents, ...) or by month. "
                "Hidden files, links and folders are left alone, nothing is overwritten (a clash gets a ' (1)' name), "
                "and the report lists every move.",
    risk=Risk.USER, runs_as="caller",
    params=obj({"directory": PATH, "by": {"type": "string", "enum": ["type", "date"]}}, ("directory",)),
    needs=("mkdir", "mv"), category="files", extra_check=_organize_check, build=_organize_argv,
    parse=_organize_parse, verify=_moves_verify, timeout=300.0,
    examples=("Organize my Downloads folder", "Sort the files on my Desktop by type", "Organize Pictures by date"),
)
