from .types import Dataset


def classify(data: Dataset) -> dict[str, str]:
    return {item.slug: item.category for item in data.products}


def by_usage(data: Dataset) -> dict[str, str]:
    return {item.slug: "多种用法" if len(item.paths) > 1 else "单一用法" for item in data.products}


classify.api_version = by_usage.api_version = 1
