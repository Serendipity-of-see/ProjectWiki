"""Import a local, operator-provided directory of project links."""

from pathlib import Path

from .external import read_json, snapshot_file

SOURCE_API = 1


def snapshot():
    return snapshot_file("catalog")


def refresh(inputs):
    if len(inputs) != 1:
        raise ValueError("请指定一个本地 JSON 文件")
    return read_json(Path(inputs[0]))
