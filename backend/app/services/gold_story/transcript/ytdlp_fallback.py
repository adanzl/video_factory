"""隔离进程中的 B 站 CDN 恢复；使用站点返回的备用地址，不改写签名。"""
from __future__ import annotations
from copy import deepcopy
from typing import Any
from urllib.parse import urlparse


def prefer_backup_cdn(play_info: dict[str, Any]) -> dict[str, Any]:
    data = deepcopy(play_info)
    def walk(value: Any) -> None:
        if isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, dict):
            key = next((k for k in ("baseUrl", "base_url", "url") if value.get(k)), None)
            if key and ".mcdn.bilivideo.cn" in (urlparse(str(value[key])).hostname or ""):
                backups = value.get("backupUrl") or value.get("backup_url") or []
                for url in backups if isinstance(backups, list) else []:
                    if not isinstance(url, str):
                        continue
                    parsed = urlparse(url)
                    host = parsed.hostname or ""
                    if (parsed.scheme in {"https", "http"} and host.endswith((".bilivideo.com", ".bilivideo.cn"))
                            and ".mcdn." not in host):
                        value[key] = url
                        break
            for child in value.values():
                if isinstance(child, (dict, list)):
                    walk(child)
    walk(data)
    return data


def main() -> None:
    import yt_dlp
    from yt_dlp.extractor.bilibili import BilibiliBaseIE
    original = BilibiliBaseIE.extract_formats
    def extract_formats(self: Any, play_info: dict[str, Any]) -> Any:
        return original(self, prefer_backup_cdn(play_info))
    BilibiliBaseIE.extract_formats = extract_formats
    yt_dlp.main()
