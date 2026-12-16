"""共享的聊天隔离工作目录同步：只复制问答需要的论文文件。

同步 paper.json、reader.json 和 extract/page-*.txt；严格排除 *.chars.json、
source.pdf 等大文件，并清理目标目录中已经过期的旧文件/无关子目录。
"""
from __future__ import annotations

import shutil
from pathlib import Path

_MANAGED_FILES = ("paper.json", "reader.json")
# OpenCode 会在这里写项目级 agent 配置；chat-media 是用户粘贴图片的本地目录。
# 图片在提示词中使用绝对路径引用，所以同步清理绝不能误删已有的 chat-media/。
_PRESERVED_ROOT = {"opencode.json", "chat-media"}


def _copy_if_changed(src: Path, dst: Path) -> None:
    try:
        s_stat = src.stat()
        if dst.is_file() and not dst.is_symlink():
            d_stat = dst.stat()
            if d_stat.st_size == s_stat.st_size and d_stat.st_mtime_ns == s_stat.st_mtime_ns:
                return
    except OSError:
        pass
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() and (dst.is_dir() and not dst.is_symlink() or dst.is_symlink()):
        _remove(dst)
    shutil.copy2(src, dst)


def _remove(path: Path) -> None:
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    except OSError:
        pass


def sync_chat_workspace(source: Path, work: Path) -> Path:
    """把单篇论文同步到隔离的聊天工作目录，返回 work。"""
    source = Path(source)
    work = Path(work)
    try:
        if source.resolve() == work.resolve():
            return work
    except OSError:
        pass
    work.mkdir(parents=True, exist_ok=True)

    expected_files: dict[str, Path] = {}
    for name in _MANAGED_FILES:
        src = source / name
        try:
            if src.is_file():
                expected_files[name] = src
        except OSError:
            pass

    # 清理目标目录里不属于当前同步集合的旧文件、错放文件与无关子目录。
    try:
        entries = list(work.iterdir())
    except OSError:
        entries = []
    allowed = set(expected_files) | {"extract", *_PRESERVED_ROOT}
    for entry in entries:
        if entry.name not in allowed:
            _remove(entry)

    for name in _MANAGED_FILES:
        dst = work / name
        src = expected_files.get(name)
        if src is None:
            if dst.exists() or dst.is_symlink():
                _remove(dst)
            continue
        try:
            _copy_if_changed(src, dst)
        except OSError:
            pass

    source_extract = source / "extract"
    target_extract = work / "extract"
    expected_pages: dict[str, Path] = {}
    try:
        if source_extract.is_dir():
            for path in source_extract.glob("page-*.txt"):
                try:
                    if path.is_file() and not path.is_symlink():
                        expected_pages[path.name] = path
                except OSError:
                    continue
    except OSError:
        expected_pages = {}

    if target_extract.is_symlink() or (target_extract.exists() and not target_extract.is_dir()):
        _remove(target_extract)
    if target_extract.is_dir():
        try:
            extract_entries = list(target_extract.iterdir())
        except OSError:
            extract_entries = []
        for entry in extract_entries:
            if entry.name in expected_pages and entry.is_file() and not entry.is_symlink():
                continue
            _remove(entry)
    for name, src in sorted(expected_pages.items()):
        try:
            _copy_if_changed(src, target_extract / name)
        except OSError:
            continue
    return work


def ensure_chat_workdir(c: dict, cwd: Path, engine: str, *, always: bool = False) -> Path:
    """Return the isolated/synced chat workdir for an engine call.

    Explicit _workdir/_source wins; otherwise single-paper chat directories are isolated
    under config.HOME/<engine>/<paper_id> so project-scoped CLI sessions stay separate.
    """
    from ..app import config
    source = Path(c.get("_source") or cwd)
    explicit = c.get("_workdir")
    chat = bool(always or c.get("_chat") or explicit or c.get("_session")
                or c.get("_fresh_session") or c.get("_session_sink") is not None)
    if explicit:
        work = Path(explicit).expanduser()
        work.mkdir(parents=True, exist_ok=True)
        if chat:
            try:
                sync_chat_workspace(source, work)
            except OSError:
                pass
        return work
    if chat and source.name and (source / "paper.json").is_file():
        work = config.HOME / engine / source.name
        work.mkdir(parents=True, exist_ok=True)
        try:
            sync_chat_workspace(source, work)
        except OSError:
            pass
        return work
    return Path(cwd)
