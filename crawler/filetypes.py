#!/usr/bin/env python3
"""文件类型（后缀）分类表

- 后端：按文件类型 / 后缀筛选本地索引
- 前端：/api/filetypes 拉这份表，渲染「类型」悬浮窗（分类 + 后缀链 + 搜索）

仅依赖标准库。
"""

from __future__ import annotations

# 顺序即前端展示顺序
CATEGORIES: list[dict] = [
    {
        "id": "video",
        "name": "视频",
        "exts": ["mp4", "mkv", "avi", "mov", "wmv", "flv", "rmvb", "m4v", "ts", "webm", "mpg", "mpeg", "3gp", "f4v"],
    },
    {
        "id": "audio",
        "name": "音频",
        "exts": ["mp3", "flac", "wav", "aac", "ape", "ogg", "m4a", "wma", "opus", "alac", "dsf", "dff"],
    },
    {
        "id": "image",
        "name": "图片",
        "exts": ["jpg", "jpeg", "png", "gif", "bmp", "webp", "tif", "tiff", "psd", "svg", "ico", "heic", "raw"],
    },
    {
        "id": "doc",
        "name": "文档",
        "exts": ["pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "md", "epub", "mobi", "azw3", "csv", "rtf", "chm"],
    },
    {
        "id": "archive",
        "name": "压缩包",
        "exts": [
            "zip", "rar", "7z", "tar", "gz", "bz2", "xz", "zst", "tgz", "cab",
            "tar.gz", "tar.bz2", "tar.xz", "tar.zst",  # 双后缀整体识别
        ],
    },
    {
        "id": "iso",
        "name": "镜像",
        "exts": ["iso", "img", "vhd", "vmdk", "wim", "gho", "dmg", "bin", "cue"],
    },
    {
        "id": "app",
        "name": "软件",
        "exts": ["exe", "msi", "apk", "ipa", "deb", "rpm", "appimage", "pkg", "bat", "sh"],
    },
    {
        "id": "code",
        "name": "代码",
        "exts": ["js", "ts", "py", "java", "c", "cpp", "h", "cs", "go", "rs", "html", "css", "json", "xml", "yml", "sql", "php"],
    },
]

# 不在上面分类里的后缀都归到「其他」
OTHER: dict = {"id": "other", "name": "其他", "exts": []}

# tar.gz / tar.xz 这类双后缀按整体识别
COMPOUND_EXTS = ("tar.gz", "tar.bz2", "tar.xz", "tar.zst")

_EXT_TO_CAT: dict[str, str] = {}
for _cat in CATEGORIES:
    for _ext in _cat["exts"]:
        _EXT_TO_CAT[_ext] = _cat["id"]


def all_categories() -> list[dict]:
    """全部分类（含兜底的「其他」），给前端悬浮窗用。"""
    return [*CATEGORIES, OTHER]


def extension_of(name: str) -> str:
    """取文件后缀（小写、不带点）；支持 tar.gz 这类双后缀，没有后缀返回 ""。"""
    base = (name or "").strip().lower()
    if "." not in base:
        return ""
    for comp in COMPOUND_EXTS:
        if base.endswith("." + comp):
            return comp
    return base.rsplit(".", 1)[-1]


def category_of(name: str) -> str:
    """文件属于哪个分类（兜底 "other"）。"""
    return _EXT_TO_CAT.get(extension_of(name), OTHER["id"])


def matches(name: str, type_id: str = "", ext: str = "") -> bool:
    """按分类 / 后缀筛选：type_id 为空或 "all" 且无 ext 时一律放行。

    ext 优先（精确匹配后缀）；否则按分类匹配。
    """
    ext = (ext or "").strip().lower()
    type_id = (type_id or "").strip()
    if ext:
        return extension_of(name) == ext
    if not type_id or type_id == "all":
        return True
    return category_of(name) == type_id
