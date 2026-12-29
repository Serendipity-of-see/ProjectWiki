"""Read a directory of project links and optional records, validated by the parent."""

from pathlib import Path

from .import_contract import read_json, snapshot_file

SOURCE_API = 1
CHILD_LABEL = "本地项目目录"


def snapshot():
    return snapshot_file("catalog")


def plan_targets(inputs):
    if len(inputs) != 1 or not Path(inputs[0]).is_file():
        raise ValueError("请指定一个本地 JSON 文件")
    return [str(Path(inputs[0]).resolve())]


def refresh(inputs):
    if len(inputs) != 1:
        raise ValueError("请指定一个本地 JSON 文件")
    return read_json(Path(inputs[0]))
