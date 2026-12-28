"""Method slots shared by configuration, execution and the browser settings form."""

import re

from django.conf import settings

SLOTS = {
    "identity": "身份对齐",
    "classification": "分类",
    "retrieval": "检索",
    "judgment": "条件判断",
    "statistics": "统计",
}


def choices_for(slot):
    return {
        key: spec[0]
        for key, spec in settings.PROJECTWIKI_METHODS.get(slot, {}).items()
        if isinstance(key, str)
        and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key)
        and isinstance(spec, (tuple, list))
        and len(spec) == 2
        and isinstance(spec[0], str)
    }
