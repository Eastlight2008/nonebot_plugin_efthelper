"""记录最近被查询过的玩家：供定时预热使用，同时兜住上游索引的滞后。

顺带解决一个上游机制导致的盲区：`players.tarkov.dev/*/index.json` **每天只重建
一次**（实测 Last-Modified 固定在 00:02 UTC 左右），而档案 `{aid}.json` 是扫描到
就立刻写入的。所以新账号会出现「用 ID 能查到、用名字查不到」，最长要等一天。

我们手上本来就有档案（里面带 nickname），查过一次就记下来，
下次按名字查时作为兜底，不必等上游的索引。


背景：玩家档案是插件里唯一还要实时拉上游的数据（昵称索引、等级表、
成就表都已本地化）。档案更新本身很慢——上游靠志愿者用 TarkovMonitor
扫描上传，实测某个号 13 天没变——所以没必要每次查询都打上游。

但也不能一直吃缓存：常查的号应该保持新鲜。于是记录"谁被查过"，
由一个定时任务每小时把过期的那些重新拉一遍。

这样：
  · 用户查询永远命中缓存（秒回）
  · 常查的号最多 1 小时陈旧
  · 请求量可控（只刷被查过的，不是全量 297 万）
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger("nonebot_plugin_efthelper")

SCHEMA_VERSION = 1


class ProfileRegistry:
    """最近查询过的 (模式, 账号) 列表，按查询时间倒序。"""

    def __init__(self, cache_dir: Path, *, max_entries: int = 200) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.max_entries = max_entries
        self._path = self.cache_dir / "recent_profiles.json"
        self._entries: Dict[str, Dict] = {}
        self._load()

    # ---------------------------------------------------------------- 读写

    @staticmethod
    def _key(folder: str, aid: int) -> str:
        return f"{folder}:{aid}"

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            with self._path.open(encoding="utf-8") as fh:
                data = json.load(fh)
            if data.get("version") != SCHEMA_VERSION:
                logger.info("查询记录版本不符，重建")
                return
            self._entries = data.get("entries") or {}
        except Exception as exc:  # noqa: BLE001 - 坏了就当空的
            logger.warning("查询记录读取失败，忽略：%s", exc)
            self._entries = {}

    def _save(self) -> None:
        tmp = self._path.with_suffix(".tmp")
        try:
            with tmp.open("w", encoding="utf-8") as fh:
                json.dump(
                    {"version": SCHEMA_VERSION, "entries": self._entries},
                    fh,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            tmp.replace(self._path)
        except Exception as exc:  # noqa: BLE001 - 记录失败不该影响查询
            logger.warning("查询记录写入失败：%s", exc)

    # ---------------------------------------------------------------- 接口

    def remember(self, folder: str, aid: int, name: Optional[str] = None) -> None:
        """记一笔查询。已存在则只更新时间。

        `name` 是档案里的昵称。上游索引滞后时，这是我们唯一能按名字找到
        这个账号的途径，所以拿到就存下来。
        """
        key = self._key(folder, aid)
        entry = self._entries.get(key)
        if entry is None:
            entry = {"folder": folder, "aid": aid, "refreshed": 0}
            self._entries[key] = entry
        entry["queried"] = time.time()
        if name:
            entry["name"] = name
        self._trim()
        self._save()

    def find_by_name(self, query: str) -> List[Tuple[str, int, str]]:
        """在本地记录里按昵称找。返回 [(folder, aid, name)]。

        精确匹配优先于子串匹配；同一模式优先于其它模式。
        用来兜住上游索引「每天只重建一次」造成的新账号盲区。
        """
        q = query.strip().lower()
        if not q:
            return []

        exact: List[Tuple[str, int, str]] = []
        partial: List[Tuple[str, int, str]] = []
        for entry in sorted(
            self._entries.values(), key=lambda e: e.get("queried", 0), reverse=True
        ):
            name = (entry.get("name") or "").strip()
            if not name:
                continue
            low = name.lower()
            hit = (entry["folder"], int(entry["aid"]), name)
            if low == q:
                exact.append(hit)
            elif q in low:
                partial.append(hit)
        return exact + partial

    def entries(self, *, limit: Optional[int] = None) -> List[Tuple[str, int]]:
        """按最近查询时间倒序返回 (folder, aid)。"""
        ordered = sorted(
            self._entries.values(), key=lambda e: e.get("queried", 0), reverse=True
        )
        if limit is not None:
            ordered = ordered[:limit]
        return [(e["folder"], int(e["aid"])) for e in ordered]

    def mark_refreshed(self, folder: str, aid: int, *, success: bool) -> None:
        entry = self._entries.get(self._key(folder, aid))
        if entry is None:
            return
        entry["refreshed"] = time.time()
        entry["last_ok"] = success
        self._save()

    def forget(self, folder: str, aid: int) -> None:
        if self._entries.pop(self._key(folder, aid), None) is not None:
            self._save()

    def clear(self) -> None:
        self._entries.clear()
        self._save()

    def __len__(self) -> int:
        return len(self._entries)

    def _trim(self) -> None:
        """只保留最近 max_entries 个，避免文件无限增长。"""
        if len(self._entries) <= self.max_entries:
            return
        keep = sorted(
            self._entries.items(),
            key=lambda kv: kv[1].get("queried", 0),
            reverse=True,
        )[: self.max_entries]
        self._entries = dict(keep)
