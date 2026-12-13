import base64
import hashlib
import os
import re
import threading
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, quote_plus, urljoin, urlparse

import requests
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from bencode import bdecode, bencode

from app.db.oper.site import SiteOper
from app.schemas import NotificationType
from app.schemas.types import EventType
from app.sdk.config import settings
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase


PIECES_HASH_CHUNK_SIZE = 100
DEFAULT_QUERY_GAP = 1.0
DEFAULT_TIMEOUT = 15
REQUEST_RETRY_TIMES = 2
RECHECK_INTERVAL_MINUTES = 1
VERIFY_TIMEOUT_MINUTES = 30
PENDING_DATA_KEY = "crossseed_pending"
PENDING_KEEP_LIMIT = 200
PENDING_KEEP_DAYS = 7
VERIFY_NOT_FOUND_GRACE_SECONDS = 180
ALL_SITES_OPTION_VALUE = 0
ALL_SITES_OPTION_TITLE = "全部启用站点（全选）"
FLUX_SITE_NAMES = {"好学", "FluxTorrent"}
FLUX_TOKEN_PREFIX = "fxo_"
HDCHINA_API_URL = "https://api.hdwing.org/v1/comp/pieces-hash"
DEFAULT_USER_AGENT = "MoviePilot-UnCrossSeedChecker/3.2.2"
TORRENT_DIR_SELECT_PREFIX = "torrentdir_select_"
TORRENT_DIR_CUSTOM_PREFIX = "torrentdir_custom_"
TORRENT_DIR_SCAN_ROOTS = (
    "/config",
    "/downloads",
    "/data",
    "/qbittorrent",
    "/transmission",
    "/media",
    "/local-plugins",
)
TORRENT_DIR_SCAN_SKIP = {
    "proc",
    "sys",
    "dev",
    "usr",
    "bin",
    "sbin",
    "lib",
    "lib64",
    "etc",
    "var",
    "boot",
    "run",
    "tmp",
    "__pycache__",
    "node_modules",
}
TORRENT_DIR_SCAN_MAX_DEPTH = 3
TORRENT_DIR_SCAN_MAX_ENTRIES = 400
TORRENT_DIR_SCAN_MAX_OPTIONS = 100
TORRENT_DIR_CACHE_TTL = 60
_TORRENT_DIR_CACHE: Dict[Tuple[Any, ...], Tuple[float, List[dict]]] = {}

DEFAULT_CROSSSEED_TAG = "MP-未辅种检查器"

SITE_STATUS_LABELS = {
    "ok": "查询完成",
    "partial": "部分失败",
    "no_content": "无本地内容",
    "no_credential": "无可用凭据",
    "unsupported": "不支持接口",
    "auth_failed": "认证失败",
    "rate_limited": "触发限流",
    "network_error": "网络失败",
    "server_error": "站点异常",
    "invalid_response": "响应异常",
    "stopped": "已中止",
}

TARGET_STATUS_LABELS = {
    "found": "已存在",
    "missing": "缺失",
    "failed": "查询失败",
    "no_credential": "无凭据",
    "unsupported": "不支持",
    "auth_failed": "认证失败",
    "rate_limited": "触发限流",
    "network_error": "网络失败",
    "server_error": "站点异常",
    "invalid_response": "响应异常",
    "stopped": "已中止",
}

TARGET_STATUS_COLORS = {
    "found": "success",
    "missing": "warning",
    "failed": "grey",
    "no_credential": "blue-grey",
    "unsupported": "grey",
    "auth_failed": "error",
    "rate_limited": "deep-orange",
    "network_error": "error",
    "server_error": "error",
    "invalid_response": "error",
    "stopped": "grey",
}

CROSSSEED_STATUS_LABELS = {
    "added": "已自动辅种",
    "verifying": "校验中",
    "seeding": "已开始做种",
    "failed": "辅种失败",
    "skipped": "已跳过",
}

CROSSSEED_STATUS_COLORS = {
    "added": "success",
    "verifying": "warning",
    "seeding": "success",
    "failed": "error",
    "skipped": "grey",
}


class SiteResponseError(ValueError):
    """携带错误类别的站点响应异常。"""

    def __init__(self, message: str, kind: str = "invalid_response"):
        super().__init__(message)
        self.kind = kind


def payload_error(payload: Any) -> Optional[Tuple[str, str]]:
    """识别 HTTP 200 响应中的业务错误，避免误判为缺失。"""
    if not isinstance(payload, dict):
        return None
    for key in ("ret", "code"):
        if key not in payload:
            continue
        value = payload.get(key)
        try:
            code = int(value)
        except (TypeError, ValueError):
            continue
        if code in (0, 200):
            continue
        message = str(payload.get("msg") or payload.get("message") or f"{key}={value}")
        if code in (401, 403):
            return message, "auth_failed"
        if code == 429:
            return message, "rate_limited"
        if code >= 500:
            return message, "server_error"
        return message, "invalid_response"
    for key in ("success", "ok"):
        if payload.get(key) is False:
            message = str(
                payload.get("msg")
                or payload.get("message")
                or payload.get("error")
                or "站点返回失败"
            )
            lowered = message.lower()
            if any(word in lowered for word in ("auth", "passkey", "token", "unauthor", "登录")):
                return message, "auth_failed"
            return message, "invalid_response"
    return None


def split_batches(values: List[str], size: int = PIECES_HASH_CHUNK_SIZE) -> List[List[str]]:
    """按固定大小切分待查询哈希列表。"""
    if size <= 0:
        raise ValueError("batch size must be positive")
    return [list(values[index:index + size]) for index in range(0, len(values), size)]


def extract_passkey(tracker_url: str) -> Optional[str]:
    """从 Tracker URL 的查询参数中提取 passkey。"""
    if not tracker_url:
        return None
    try:
        query = parse_qs(urlparse(str(tracker_url)).query)
    except (TypeError, ValueError):
        return None
    lowered = {str(key).lower(): value for key, value in query.items()}
    for key in ("passkey", "pass_key", "authkey", "auth_key"):
        values = lowered.get(key) or []
        for value in values:
            candidate = str(value or "").strip()
            if candidate:
                return candidate
    return None


def _mapping_get(mapping: Any, key: str) -> Any:
    """兼容 bencode 返回 bytes key 或 str key。"""
    if not isinstance(mapping, dict):
        return None
    if key in mapping:
        return mapping[key]
    byte_key = key.encode("utf-8")
    if byte_key in mapping:
        return mapping[byte_key]
    return None


def parse_torrent_fingerprint(data: bytes) -> Dict[str, str]:
    """解析 torrent 元数据并返回 info_hash 与 pieces_hash。"""
    if not data:
        raise ValueError("种子文件为空")
    try:
        torrent = bdecode(data)
    except Exception as err:
        raise ValueError(f"种子解析失败：{err}") from err
    info = _mapping_get(torrent, "info")
    if not isinstance(info, dict):
        raise ValueError("种子缺少 info 字段")
    pieces = _mapping_get(info, "pieces")
    if pieces is None:
        raise ValueError("种子缺少 pieces 字段（可能是 BitTorrent v2-only）")
    if isinstance(pieces, str):
        pieces = pieces.encode("utf-8")
    if not isinstance(pieces, bytes) or not pieces:
        raise ValueError("种子 pieces 字段为空")
    try:
        info_hash = hashlib.sha1(bencode(info)).hexdigest()
    except Exception as err:
        raise ValueError(f"info_hash 计算失败：{err}") from err
    return {
        "info_hash": info_hash.lower(),
        "pieces_hash": hashlib.sha1(pieces).hexdigest().lower(),
    }


def normalize_host(value: str) -> str:
    """把域名或 URL 规范化为不带 www 的小写主机名。"""
    if not value:
        return ""
    raw = str(value).strip()
    parsed = urlparse(raw if "://" in raw else f"//{raw}")
    host = (parsed.hostname or raw).strip().lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def site_domains(site: Any) -> List[str]:
    """读取站点配置中的域名候选。"""
    result = []
    for value in (getattr(site, "domain", ""), getattr(site, "url", "")):
        host = normalize_host(value)
        if host and host not in result:
            result.append(host)
    return result


def match_site_by_host(host: str, sites: List[Any]) -> Optional[Any]:
    """按精确主机名或子域匹配站点，拒绝字符串包含式误判。"""
    normalized = normalize_host(host)
    if not normalized:
        return None
    matched = []
    for site in sites or []:
        for domain in site_domains(site):
            if normalized == domain or normalized.endswith(f".{domain}"):
                matched.append((len(domain), site))
                break
    if not matched:
        return None
    matched.sort(key=lambda item: item[0], reverse=True)
    return matched[0][1]


def build_detail_url(site_url: str, family: str, torrent_id: Any) -> str:
    """根据站点协议生成种子详情页链接。"""
    base = str(site_url or "").strip()
    if not base or torrent_id in (None, ""):
        return ""
    base = base.rstrip("/") + "/"
    torrent_id = quote(str(torrent_id), safe="")
    if family == "flux":
        return f"{base}torrent/{torrent_id}"
    return f"{base}details.php?id={torrent_id}"


def build_search_url(site_url: str, family: str, name: str) -> str:
    """根据站点协议生成站内搜索链接。"""
    base = str(site_url or "").strip()
    if not base:
        return ""
    base = base.rstrip("/") + "/"
    keyword = quote_plus(str(name or ""))
    if family == "flux":
        return f"{base}torrents?keyword={keyword}"
    return f"{base}torrents.php?search={keyword}"


def build_download_url(
        site_url: str,
        family: str,
        torrent_id: Any,
        passkey: str = "",
        download_url: str = "",
) -> str:
    """生成目标站点种子下载链接，用于自动辅种。"""
    base = str(site_url or "").strip()
    resolved = str(download_url or "").strip()
    if resolved:
        if resolved.startswith(("http://", "https://")):
            return resolved
        if base:
            return urljoin(base.rstrip("/") + "/", resolved.lstrip("/"))
    if not base or torrent_id in (None, ""):
        return ""
    base = base.rstrip("/") + "/"
    tid = quote(str(torrent_id), safe="")
    if family == "flux":
        return f"{base}api/v1/crossseed/dl/{tid}"
    if family == "hdchina":
        return f"{base}download.php?id={tid}"
    key = str(passkey or "").strip()
    if key:
        return f"{base}download.php?id={tid}&passkey={quote(key, safe='')}"
    return f"{base}download.php?id={tid}"


def _valid_torrent_id(value: Any) -> bool:
    """验证站点返回的种子编号。"""
    if isinstance(value, bool) or value is None:
        return False
    text = str(value).strip()
    return bool(text) and text.isdigit() and int(text) > 0


def parse_site_response(family: str, payload: Any, requested_hashes: List[str]) -> Dict[str, dict]:
    """解析各站点 pieces-hash 查询响应。"""
    if not isinstance(payload, dict):
        raise ValueError("响应不是 JSON 对象")
    error = payload_error(payload)
    if error:
        raise SiteResponseError(error[0], error[1])
    requested = {str(value).lower() for value in requested_hashes}
    found: Dict[str, dict] = {}

    if family == "hdchina":
        ret = payload.get("ret")
        if ret not in (0, "0"):
            raise ValueError(str(payload.get("msg") or payload.get("message") or "HDChina 查询失败"))
        data = payload.get("data")
        if not isinstance(data, dict):
            return found
        for pieces_hash, value in data.items():
            key = str(pieces_hash).lower()
            if key not in requested:
                continue
            download_url = None
            torrent_id = value
            if isinstance(value, dict):
                torrent_id = value.get("torrent_id")
                download_url = value.get("download_url")
            if not _valid_torrent_id(torrent_id):
                continue
            found[key] = {
                "torrent_id": str(torrent_id),
                "download_url": download_url if isinstance(download_url, str) else "",
            }
        return found

    if family == "flux":
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ValueError("FluxTorrent 响应缺少 data")
        rows = data.get("results")
        if not isinstance(rows, list):
            raise ValueError("FluxTorrent 响应缺少 results")
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = str(row.get("query") or "").lower()
            torrent_id = row.get("torrent_id")
            if key not in requested or not _valid_torrent_id(torrent_id):
                continue
            download_url = row.get("download_url")
            found[key] = {
                "torrent_id": str(torrent_id),
                "download_url": download_url if isinstance(download_url, str) else "",
            }
        return found

    data = payload.get("data")
    if not isinstance(data, dict):
        raise ValueError("站点响应缺少 data")
    for pieces_hash, torrent_id in data.items():
        key = str(pieces_hash).lower()
        if key not in requested or not _valid_torrent_id(torrent_id):
            continue
        found[key] = {"torrent_id": str(torrent_id), "download_url": ""}
    return found


def classify_target_status(
        site_status: str,
        pieces_hash: str,
        found_hashes: set,
        failed_hashes: set,
) -> str:
    """把站点级状态和批次状态归并为内容级状态。"""
    key = str(pieces_hash).lower()
    if key in found_hashes:
        return "found"
    if key in failed_hashes:
        return "failed"
    if site_status in {
        "no_credential",
        "unsupported",
        "auth_failed",
        "rate_limited",
        "network_error",
        "server_error",
        "invalid_response",
        "stopped",
    }:
        return site_status
    return "missing"


def normalize_config(config: dict, active_sites: List[Any]) -> Dict[str, Any]:
    """兼容旧版单下载器、单站点配置。"""
    config = config or {}
    downloaders = config.get("downloaders")
    if not isinstance(downloaders, list):
        legacy_downloader = str(config.get("downloader") or "").strip()
        downloaders = [legacy_downloader] if legacy_downloader else []
    downloaders = [str(value).strip() for value in downloaders if str(value).strip()]

    sites = config.get("sites")
    if not isinstance(sites, list):
        legacy_site = str(config.get("site") or "").strip().lower()
        sites = []
        if legacy_site:
            for site in active_sites or []:
                candidates = {
                    str(getattr(site, "domain", "") or "").strip().lower(),
                    normalize_host(getattr(site, "url", "")),
                    str(getattr(site, "id", "") or ""),
                    str(getattr(site, "name", "") or "").strip().lower(),
                }
                if legacy_site in candidates:
                    sites = [int(getattr(site, "id"))]
                    break
    normalized_sites = []
    for value in sites:
        try:
            normalized_sites.append(int(value))
        except (TypeError, ValueError):
            continue
    normalized_sites = list(dict.fromkeys(normalized_sites))
    if ALL_SITES_OPTION_VALUE in normalized_sites:
        normalized_sites = [ALL_SITES_OPTION_VALUE]

    return {
        "enabled": bool(config.get("enabled", False)),
        "notify": bool(config.get("notify", True)),
        "run_once": bool(config.get("run_once", False)),
        "downloaders": list(dict.fromkeys(downloaders)),
        "sites": normalized_sites,
        "torrentpaths": str(config.get("torrentpaths") or config.get("torrentpath") or "").strip(),
        "min_size": max(_safe_number(config.get("min_size"), 0), 0),
        "cron": str(config.get("cron") or "").strip(),
        "query_gap": max(_safe_number(config.get("query_gap"), DEFAULT_QUERY_GAP), 0),
        "auto_crossseed": bool(config.get("auto_crossseed", False)),
        "crossseed_tag": str(
            config.get("crossseed_tag") or DEFAULT_CROSSSEED_TAG
        ).strip() or DEFAULT_CROSSSEED_TAG,
        "crossseed_downloader": str(config.get("crossseed_downloader") or "").strip(),
    }


def parse_torrentpath_map(value: str, downloaders: List[str]) -> Dict[str, str]:
    """解析“下载器名=目录”映射，并兼容旧版逗号顺序写法。"""
    result: Dict[str, str] = {}
    text = str(value or "").strip()
    if not text:
        return result
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if "=" in line:
            name, path = line.split("=", 1)
        else:
            continue
        name = name.strip()
        path = path.strip()
        if name and path:
            result[name] = path
    if result:
        return result
    for index, path in enumerate(part.strip() for part in text.split(",")):
        if path and index < len(downloaders):
            result[downloaders[index]] = path
    return result


def serialize_torrentpath_map(mapping: Dict[str, str]) -> str:
    """把目录映射序列化成“下载器名=目录”文本。"""
    return "\n".join(
        f"{name}={path}"
        for name, path in mapping.items()
        if str(name).strip() and str(path).strip()
    )


def torrentpath_field_key(prefix: str, downloader_name: str) -> str:
    """生成可逆的下载器目录表单字段名。"""
    token = base64.urlsafe_b64encode(
        str(downloader_name or "").encode("utf-8")
    ).decode("ascii").rstrip("=")
    return f"{prefix}{token}"


def decode_torrentpath_field_key(prefix: str, key: str) -> Optional[str]:
    """从表单字段名还原下载器名称。"""
    value = str(key or "")
    if not value.startswith(prefix):
        return None
    token = value[len(prefix):]
    try:
        padding = "=" * (-len(token) % 4)
        return base64.urlsafe_b64decode(token + padding).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None


def _normalize_scan_path(value: Any) -> str:
    """规范化目录字符串，避免同一路径生成重复选项。"""
    return os.path.normpath(str(value or "").strip())


def _skip_scan_dir(name: str) -> bool:
    """跳过隐藏目录和系统目录，控制目录扫描开销。"""
    value = str(name or "")
    return not value or value.startswith(".") or value in TORRENT_DIR_SCAN_SKIP


def _count_torrent_files(directory: Path) -> int:
    """统计目录第一层的 .torrent 文件数量。"""
    try:
        with os.scandir(str(directory)) as entries:
            return sum(
                1 for entry in entries
                if entry.is_file(follow_symlinks=False)
                and entry.name.lower().endswith(".torrent")
            )
    except OSError:
        return 0


def discover_torrent_directories(
        extra_paths: Optional[List[str]] = None,
        roots: Optional[List[str]] = None,
        max_depth: int = TORRENT_DIR_SCAN_MAX_DEPTH,
        max_entries: int = TORRENT_DIR_SCAN_MAX_ENTRIES,
        max_options: int = TORRENT_DIR_SCAN_MAX_OPTIONS,
        use_cache: bool = True,
) -> List[dict]:
    """扫描常见挂载目录，返回包含 .torrent 文件的目录及数量。"""
    extras = [
        _normalize_scan_path(path)
        for path in (extra_paths or [])
        if str(path or "").strip()
    ]
    scan_roots = [str(root) for root in (roots or TORRENT_DIR_SCAN_ROOTS)]
    cache_key = (
        tuple(scan_roots),
        tuple(extras),
        int(max_depth),
        int(max_entries),
        int(max_options),
    )
    now = time.time()
    if use_cache:
        cached = _TORRENT_DIR_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return [dict(item) for item in cached[1]]

    candidates: List[Path] = []
    seen_roots = set()
    for root in scan_roots:
        path = Path(root)
        normalized = _normalize_scan_path(path)
        if path.is_dir() and normalized not in seen_roots:
            seen_roots.add(normalized)
            candidates.append(path)
    try:
        for entry in Path("/").iterdir():
            if not entry.is_dir() or not os.path.ismount(str(entry)):
                continue
            normalized = _normalize_scan_path(entry)
            if normalized in seen_roots or _skip_scan_dir(entry.name):
                continue
            seen_roots.add(normalized)
            candidates.append(entry)
    except OSError:
        pass
    for extra in extras:
        path = Path(extra)
        scan_path = path if path.is_dir() else path.parent
        normalized = _normalize_scan_path(scan_path)
        if scan_path.is_dir() and normalized not in seen_roots:
            seen_roots.add(normalized)
            candidates.append(scan_path)

    found: Dict[str, int] = {}
    visited = 0
    stop = False
    for root in candidates:
        if stop:
            break
        root_text = str(root)
        for current, dirnames, filenames in os.walk(
                root_text, topdown=True, followlinks=False
        ):
            visited += 1
            if visited > max_entries:
                stop = True
                break
            current_path = _normalize_scan_path(current)
            try:
                depth = len(Path(current).relative_to(root).parts)
            except ValueError:
                depth = 0
            dirnames[:] = sorted(
                name for name in dirnames if not _skip_scan_dir(name)
            )
            if depth >= max_depth:
                dirnames[:] = []
            count = sum(
                1 for name in filenames
                if str(name).lower().endswith(".torrent")
            )
            if count:
                found[current_path] = found.get(current_path, 0) + count
                dirnames[:] = []

    for extra in extras:
        if extra in found:
            continue
        path = Path(extra)
        found[extra] = _count_torrent_files(path) if path.is_dir() else -1

    result = [
        {"path": path, "count": count}
        for path, count in sorted(
            found.items(),
            key=lambda item: (item[1] < 0, -item[1], item[0]),
        )
    ][:max(1, int(max_options))]
    if use_cache:
        _TORRENT_DIR_CACHE[cache_key] = (now + TORRENT_DIR_CACHE_TTL, result)
    return [dict(item) for item in result]


def build_torrent_directory_options(discovered: List[dict]) -> List[dict]:
    """把扫描结果转换成 VSelect 选项。"""
    options = []
    for item in discovered or []:
        path = str(item.get("path") or "")
        if not path:
            continue
        count = int(item.get("count") or 0)
        if count < 0:
            title = f"{path}（路径不存在）"
        elif count == 0:
            title = f"{path}（未发现 .torrent）"
        else:
            title = f"{path}（{count} 个 .torrent）"
        options.append({"title": title, "value": path})
    return options


def merge_torrentpath_fields(config: dict, downloader_names: List[str]) -> dict:
    """把下载器目录下拉和自定义路径合并回 torrentpaths。"""
    merged = dict(config or {})
    names = [str(name) for name in downloader_names or [] if str(name).strip()]
    mapping = parse_torrentpath_map(merged.get("torrentpaths"), names)
    for name in names:
        select_key = torrentpath_field_key(TORRENT_DIR_SELECT_PREFIX, name)
        custom_key = torrentpath_field_key(TORRENT_DIR_CUSTOM_PREFIX, name)
        if select_key not in merged and custom_key not in merged:
            continue
        selected = str(merged.get(select_key) or "").strip()
        custom = str(merged.get(custom_key) or "").strip()
        path = selected or custom
        if path:
            mapping[name] = path
        else:
            mapping.pop(name, None)
    merged["torrentpaths"] = serialize_torrentpath_map(mapping)
    return merged


def _safe_number(value: Any, default: float) -> float:
    """把配置值转成数字。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _safe_attr(instance: Any, name: str, default: Any = None) -> Any:
    """读取第三方对象属性，兼容未请求字段抛出的 KeyError。"""
    try:
        value = getattr(instance, name)
    except Exception:
        return default
    return default if value is None else value


class UnCrossSeedChecker(_PluginBase):
    """按 pieces_hash 查询本地种子在各目标站点的收录情况。"""

    plugin_name = "未辅种检查器"
    plugin_desc = "按种子分片哈希查询跨站收录情况，并可自动下载辅种"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "3.2.2"
    plugin_author = "jiangbkvir"
    author_url = "https://github.com/jiangbkvir/MoviePilot-Plugins"
    plugin_config_prefix = "uncrossseedchecker_"
    plugin_order = 50
    auth_level = 1

    _enabled = False
    _notify = True
    _run_once = False
    _downloaders: List[str] = []
    _sites: List[int] = []
    _torrentpaths = ""
    _min_size = 0
    _cron = ""
    _query_gap = DEFAULT_QUERY_GAP
    _auto_crossseed = False
    _crossseed_tag = DEFAULT_CROSSSEED_TAG
    _crossseed_downloader = ""
    _downloader_options: List[dict] = []
    _site_options: List[dict] = []
    _lock = threading.Lock()
    _pending_lock = threading.Lock()
    _stop_event = threading.Event()
    _fingerprint_cache: Dict[str, Tuple[Optional[dict], str]] = {}

    def init_plugin(self, config: dict = None):
        """初始化配置、兼容旧字段并启动立即运行任务。"""
        active_sites = self.__active_sites()
        self._downloader_options = self.__build_downloader_options()
        downloader_names = [
            str(option.get("value"))
            for option in self._downloader_options
            if option.get("value")
        ]
        normalized = normalize_config(
            merge_torrentpath_fields(config or {}, downloader_names),
            active_sites,
        )
        self._enabled = normalized["enabled"]
        self._notify = normalized["notify"]
        self._run_once = normalized["run_once"]
        self._downloaders = normalized["downloaders"]
        self._sites = normalized["sites"]
        self._torrentpaths = normalized["torrentpaths"]
        self._min_size = int(normalized["min_size"])
        self._cron = normalized["cron"]
        self._query_gap = float(normalized["query_gap"])
        self._auto_crossseed = normalized["auto_crossseed"]
        self._crossseed_tag = normalized["crossseed_tag"]
        self._crossseed_downloader = normalized["crossseed_downloader"]
        self._stop_event = threading.Event()
        self._pending_lock = threading.Lock()
        self._fingerprint_cache = {}
        self._site_options = self.__build_site_options(active_sites)
        self.__update_config()
        logger.info(
            f"未辅种检查器初始化完成：enabled={self._enabled}, "
            f"downloaders={','.join(self._downloaders) or '未选择'}, "
            f"sites={','.join(str(value) for value in self._sites) or '全部可用站点'}, "
            f"min_size={self._min_size}GB, cron={self._cron or '未启用'}, "
            f"query_gap={self._query_gap}s, auto_crossseed={self._auto_crossseed}, "
            f"tag={self._crossseed_tag}, crossseed_downloader={self._crossseed_downloader or '默认'}"
        )
        if self._run_once:
            self._run_once = False
            self.__update_config()
            logger.info("收到配置页立即运行请求，后台启动未辅种检查任务")
            threading.Thread(target=self.run_check, daemon=True).start()

    def get_state(self) -> bool:
        """返回插件是否启用。"""
        return self._enabled

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        """注册 TG 命令。"""
        return [
            {
                "cmd": "/uncross_seed_check",
                "event": EventType.PluginAction,
                "desc": "检查未辅种种子",
                "category": "站点",
                "data": {"action": "uncross_seed_check"},
            }
        ]

    def get_api(self) -> List[Dict[str, Any]]:
        """注册立即检查 API。"""
        return [
            {
                "path": "/run",
                "endpoint": self.run_once_api,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "立即执行未辅种检查",
                "description": "按当前插件配置立即执行一次 pieces_hash 站点查询。",
            }
        ]

    def get_service(self) -> List[Dict[str, Any]]:
        """注册可选 cron 检查与自动辅种校验轮询服务。"""
        if not self._enabled:
            return []
        services: List[Dict[str, Any]] = []
        if self._cron:
            try:
                trigger = CronTrigger.from_crontab(self._cron)
            except ValueError:
                logger.warning(f"未辅种检查器 Cron 无效，定时服务未注册：{self._cron}")
            else:
                services.append({
                    "id": "UnCrossSeedChecker",
                    "name": "未辅种检查",
                    "trigger": trigger,
                    "func": self.run_check,
                    "kwargs": {},
                })
        if self._auto_crossseed:
            services.append({
                "id": "UnCrossSeedCheckerVerify",
                "name": "未辅种检查器校验轮询",
                "trigger": IntervalTrigger(minutes=RECHECK_INTERVAL_MINUTES),
                "func": self.__poll_pending_crossseed,
                "kwargs": {},
            })
        return services

    def __build_torrentpath_editor(self) -> Tuple[List[dict], Dict[str, Any]]:
        """构建按下载器选择的种子目录编辑器。"""
        downloader_names = [
            str(option.get("value"))
            for option in self._downloader_options
            if option.get("value")
        ]
        mapping = parse_torrentpath_map(self._torrentpaths, downloader_names)
        discovered = discover_torrent_directories(list(mapping.values()))
        options = build_torrent_directory_options(discovered)
        option_values = {str(item["value"]) for item in options}
        known_names = set(downloader_names)
        advanced_mapping = {
            name: path
            for name, path in mapping.items()
            if name not in known_names
        }
        defaults: Dict[str, Any] = {
            "torrentpaths": serialize_torrentpath_map(advanced_mapping),
        }

        if downloader_names:
            detected_text = (
                f"已自动检测到 {len(options)} 个候选种子目录。"
                if options else "未自动检测到种子目录。"
            )
            alert_text = (
                f"{detected_text}可优先从下拉框选择；未检测到时在“自定义目录”中填写"
                " MoviePilot 容器内的绝对路径。目录选择优先于自定义路径。"
            )
        else:
            alert_text = (
                "暂未读取到可用下载器。请先添加 qBittorrent 或 Transmission，"
                "保存后即可按下载器选择种子目录。"
            )

        rows: List[dict] = [{
            "component": "VRow",
            "content": [{
                "component": "VCol",
                "props": {"cols": 12},
                "content": [{
                    "component": "VAlert",
                    "props": {
                        "type": "info" if options else "warning",
                        "variant": "tonal",
                        "text": alert_text,
                    },
                }],
            }],
        }]
        for name in downloader_names:
            select_key = torrentpath_field_key(TORRENT_DIR_SELECT_PREFIX, name)
            custom_key = torrentpath_field_key(TORRENT_DIR_CUSTOM_PREFIX, name)
            current = mapping.get(name, "")
            defaults[select_key] = current if current in option_values else None
            defaults[custom_key] = (
                current if current and current not in option_values else ""
            )
            rows.append({
                "component": "VRow",
                "content": [
                    {
                        "component": "VCol",
                        "props": {"cols": 12, "md": 7},
                        "content": [{
                            "component": "VSelect",
                            "props": {
                                "model": select_key,
                                "label": f"{name} 种子目录",
                                "items": options,
                                "clearable": True,
                                "placeholder": "选择自动检测到的目录",
                            },
                        }],
                    },
                    {
                        "component": "VCol",
                        "props": {"cols": 12, "md": 5},
                        "content": [{
                            "component": "VTextField",
                            "props": {
                                "model": custom_key,
                                "label": f"{name} 自定义目录",
                                "placeholder": "容器内绝对路径",
                                "hint": "左侧选择为空时使用",
                            },
                        }],
                    },
                ],
            })

        rows.append({
            "component": "VRow",
            "content": [{
                "component": "VCol",
                "props": {"cols": 12},
                "content": [{
                    "component": "VTextarea",
                    "props": {
                        "model": "torrentpaths",
                        "label": "其他下载器目录映射（高级）",
                        "rows": 2,
                        "placeholder": "下载器名=/种子目录",
                        "hint": (
                            "仅用于上方未列出的下载器；上方同名下载器的目录选择"
                            "会覆盖这里的映射"
                        ),
                    },
                }],
            }],
        })
        return rows, defaults

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        """返回插件配置表单。"""
        torrentpath_rows, torrentpath_defaults = self.__build_torrentpath_editor()
        return [
            {
                "component": "VForm",
                "content": [
                    {
                        "component": "VRow",
                        "content": [
                            self.__switch_col("enabled", "启用插件", 4),
                            self.__switch_col("notify", "发送通知", 4),
                            self.__switch_col(
                                "run_once",
                                "立即运行一次",
                                4,
                                "保存配置后执行，并自动关闭",
                            ),
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VSelect",
                                        "props": {
                                            "model": "downloaders",
                                            "label": "下载器",
                                            "items": self._downloader_options,
                                            "multiple": True,
                                            "chips": True,
                                            "clearable": True,
                                            "placeholder": "请选择下载器",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VSelect",
                                        "props": {
                                            "model": "sites",
                                            "label": "目标站点",
                                            "items": self._site_options,
                                            "multiple": True,
                                            "chips": True,
                                            "clearable": True,
                                            "placeholder": "可选择“全部启用站点（全选）”，留空也查询全部",
                                            "hint": (
                                                "选择“全部启用站点（全选）”即查询所有启用站点；"
                                                "无 Tracker passkey 或站点令牌的站点会明确标记"
                                            ),
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "cron",
                                            "label": "定时表达式",
                                            "hint": "cron 格式，例如 0 3 * * *；留空则只手动触发",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "min_size",
                                            "label": "最小种子大小 (GB)",
                                            "type": "number",
                                            "min": 0,
                                            "hint": "0 表示不过滤",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "query_gap",
                                            "label": "站点请求间隔 (秒)",
                                            "type": "number",
                                            "min": 0,
                                            "step": 0.5,
                                            "hint": "默认 1 秒",
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    *torrentpath_rows,
                    {
                        "component": "VRow",
                        "content": [
                            self.__switch_col(
                                "auto_crossseed",
                                "自动辅种",
                                4,
                                "检测到可辅种内容后自动下载种子并添加到下载器",
                            ),
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "crossseed_tag",
                                            "label": "辅种标签",
                                            "placeholder": DEFAULT_CROSSSEED_TAG,
                                            "hint": "添加到下载器时使用的标签",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSelect",
                                        "props": {
                                            "model": "crossseed_downloader",
                                            "label": "辅种下载器",
                                            "items": self._downloader_options,
                                            "clearable": True,
                                            "placeholder": "留空使用“下载器”中的第一个",
                                            "hint": "自动辅种目标下载器，默认复用“下载器”首项",
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12},
                                "content": [
                                    {
                                        "component": "VAlert",
                                        "props": {
                                            "type": "info",
                                            "variant": "tonal",
                                            "text": (
                                                "本插件用 SHA1(info.pieces) 生成的 pieces_hash 查询站点，"
                                                "不是 qB 的 info_hash。passkey 优先从本地 Tracker URL 自动提取，"
                                                "并复用站点配置中的 API Key/Token；Cookie 不参与 pieces-hash 查询。"
                                            ),
                                        },
                                    }
                                ],
                            }
                        ],
                    },
                ],
            }
        ], {
            "enabled": self._enabled,
            "notify": self._notify,
            "run_once": False,
            "downloaders": self._downloaders,
            "sites": self._sites,
            "torrentpaths": self._torrentpaths,
            "min_size": self._min_size,
            "cron": self._cron,
            "query_gap": self._query_gap,
            "auto_crossseed": self._auto_crossseed,
            "crossseed_tag": self._crossseed_tag,
            "crossseed_downloader": self._crossseed_downloader,
            **torrentpath_defaults,
        }

    def get_page(self) -> List[dict]:
        """返回按内容和站点聚合的检查结果页。"""
        results = self.__get_results()
        if not results:
            return [self.__empty_page("暂无检查结果，请先运行一次未辅种检查。")]
        self.__apply_pending_to_results(results=results, persist=False)
        items = [self.__normalize_result_item(item) for item in (results.get("items") or [])]
        site_summary = results.get("site_summary") or []
        stats = dict(results.get("stats") or {})
        stats.setdefault(
            "crossseed_content_total",
            sum(1 for item in items if int(item.get("crossseed_count") or 0) > 0),
        )
        stats.setdefault(
            "upload_content_total",
            sum(1 for item in items if int(item.get("upload_count") or 0) > 0),
        )
        crossseed_items = sorted(
            [item for item in items if int(item.get("crossseed_count") or 0) > 0],
            key=lambda item: (
                -int(item.get("crossseed_count") or 0),
                -int(item.get("size") or 0),
                str(item.get("name") or ""),
            ),
        )
        upload_items = sorted(
            [item for item in items if int(item.get("upload_count") or 0) > 0],
            key=lambda item: (
                -int(item.get("upload_count") or 0),
                -int(item.get("size") or 0),
                str(item.get("name") or ""),
            ),
        )
        unknown_items = sorted(
            [item for item in items if int(item.get("unknown_count") or 0) > 0],
            key=lambda item: (
                -int(item.get("unknown_count") or 0),
                -int(item.get("size") or 0),
                str(item.get("name") or ""),
            ),
        )
        return [
            self.__build_stats_card(results, stats),
            self.__build_site_summary_card(site_summary),
            self.__build_items_card(
                f"可辅种种子列表 ({len(crossseed_items)})",
                crossseed_items,
                "crossseed",
                "目标站点已收录相同 pieces_hash，可打开详情页下载对应种子进行辅种。",
            ),
            self.__build_items_card(
                f"可发种种子列表 ({len(upload_items)})",
                upload_items,
                "upload",
                "目标站点未收录相同 pieces_hash，可上传本地种子发种。",
            ),
            self.__build_items_card(
                f"查询未知种子列表 ({len(unknown_items)})",
                unknown_items,
                "unknown",
                "查询失败、无凭据或站点不支持，不能据此判断目标站点是否缺失。",
            ),
        ]

    @staticmethod
    def __normalize_result_item(item: dict) -> dict:
        """兼容 3.1.0 之前没有分类字段的历史结果。"""
        normalized = dict(item)
        targets = normalized.get("targets") or []
        normalized.setdefault("crossseed_count", int(normalized.get("found_count") or 0))
        normalized.setdefault("upload_count", int(normalized.get("missing_count") or 0))
        normalized.setdefault(
            "crossseed_targets",
            [target for target in targets if target.get("status") == "found"],
        )
        normalized.setdefault(
            "upload_targets",
            [target for target in targets if target.get("status") == "missing"],
        )
        normalized.setdefault(
            "unknown_targets",
            [
                target for target in targets
                if target.get("status") not in ("found", "missing")
            ],
        )
        normalized.setdefault("can_crossseed", int(normalized.get("crossseed_count") or 0) > 0)
        normalized.setdefault("can_upload", int(normalized.get("upload_count") or 0) > 0)
        return normalized

    def stop_service(self):
        """请求当前查询任务在批次间安全退出。"""
        self._stop_event.set()
        logger.info("未辅种检查器已发出停止请求")

    def run_once_api(self) -> Dict[str, Any]:
        """API：后台启动一次检查。"""
        if self._lock.locked():
            logger.warning("立即检查请求被忽略：已有检查任务正在执行")
            return {"success": False, "message": "已有检查任务正在执行"}
        logger.info("收到 API 立即检查请求，后台启动未辅种检查任务")
        threading.Thread(target=self.run_check, daemon=True).start()
        return {"success": True, "message": "任务已开始，完成后会按配置发送通知"}

    @eventmanager.register(EventType.PluginAction)
    def run_once_command(self, event: Event = None):
        """TG 命令：后台启动一次检查。"""
        event_data = event.event_data if event else {}
        if not event_data or event_data.get("action") != "uncross_seed_check":
            return
        channel = event_data.get("channel")
        userid = event_data.get("user")
        if self._lock.locked():
            logger.warning("TG 命令立即检查请求被忽略：已有检查任务正在执行")
            self.post_message(
                channel=channel,
                userid=userid,
                mtype=NotificationType.Plugin,
                title="【未辅种检查器】",
                text="已有检查任务正在执行，请等待当前任务结束。",
            )
            return
        logger.info("收到 TG 命令立即检查请求，后台启动未辅种检查任务")
        threading.Thread(target=self.run_check, daemon=True).start()
        self.post_message(
            channel=channel,
            userid=userid,
            mtype=NotificationType.Plugin,
            title="【未辅种检查器】",
            text="任务已开始，完成后会按配置发送通知。",
        )

    def run_check(self) -> Dict[str, Any]:
        """扫描本地种子并逐个目标站点查询 pieces_hash。"""
        if not self._lock.acquire(blocking=False):
            logger.warning("检查任务启动失败：已有任务正在执行")
            return {"success": False, "message": "已有检查任务正在执行"}
        try:
            self._stop_event.clear()
            if not self._downloaders:
                logger.warning("检查任务终止：未选择下载器")
                return {"success": False, "message": "请先选择下载器"}

            active_sites = self.__active_sites()
            target_sites = self.__select_target_sites(active_sites)
            if not target_sites:
                logger.warning("检查任务终止：没有可用的目标站点")
                return {"success": False, "message": "没有可用的目标站点"}

            services = self.__get_services()
            if not services:
                logger.warning("检查任务终止：未找到所选下载器")
                return {"success": False, "message": "未找到所选下载器"}

            logger.info(
                f"未辅种检查开始：downloaders={','.join(self._downloaders)}, "
                f"target_sites={','.join(getattr(site, 'name', '') for site in target_sites)}, "
                f"min_size={self._min_size}GB"
            )
            local_torrents, scan_stats = self.__scan_downloaders(services, active_sites)
            if self._stop_event.is_set():
                return {"success": False, "message": "检查任务已中止"}

            passkeys = self.__extract_credentials(local_torrents, active_sites)
            target_configs = [
                self.__prepare_target_site(site, passkeys)
                for site in target_sites
            ]
            if not local_torrents:
                query_results = {
                    int(config["site"].id): {
                        "found": {},
                        "failed": set(),
                        "status": "no_content",
                        "message": "没有可计算 pieces_hash 的本地内容",
                    }
                    for config in target_configs
                    if config["credential"]
                }
                results = self.__build_results(
                    [],
                    target_configs,
                    scan_stats,
                    target_sites,
                    query_results,
                )
                self.__execute_auto_crossseed(services, target_configs, results)
                self.save_data("results", results)
                if self._notify:
                    logger.info("没有可计算 pieces_hash 的本地内容，跳过空结果通知")
                return {"success": True, "message": "没有可计算 pieces_hash 的已完成种子"}

            contents = self.__aggregate_contents(local_torrents)
            query_results = {}
            all_hashes = [item["pieces_hash"] for item in contents]
            for config in target_configs:
                if self._stop_event.is_set():
                    break
                site_id = config["site"].id
                if not config["credential"]:
                    query_results[site_id] = {
                        "found": {},
                        "failed": set(),
                        "status": "no_credential",
                        "message": "未从 Tracker 或站点配置取得可用凭据",
                    }
                    continue
                logger.info(
                    f"查询站点 {config['site'].name}：family={config['family']}, "
                    f"credential={config['credential_source']}, hashes={len(all_hashes)}"
                )
                query_results[site_id] = self.__query_target_site(config, all_hashes)

            results = self.__build_results(
                contents,
                target_configs,
                scan_stats,
                target_sites,
                query_results,
            )
            self.__execute_auto_crossseed(services, target_configs, results)
            self.save_data("results", results)
            stats = results["stats"]
            logger.info(
                f"未辅种检查完成：本地内容={stats.get('unique_total')}, "
                f"目标站点={stats.get('target_site_total')}, "
                f"存在缺口={stats.get('gap_content_total')}, "
                f"全覆盖={stats.get('covered_content_total')}, "
                f"自动辅种新增={stats.get('auto_crossseed_added', 0)}, "
                f"待校验={stats.get('auto_crossseed_verifying', 0)}, "
                f"失败={stats.get('auto_crossseed_failed', 0)}, "
                f"跳过={stats.get('auto_crossseed_skipped', 0)}"
            )
            if self._notify:
                self.__send_notification(results)
            return {"success": True, "message": "检查完成"}
        except Exception as err:
            logger.error(f"未辅种检查异常：{err}")
            return {"success": False, "message": f"检查异常：{err}"}
        finally:
            self._lock.release()

    def __scan_downloaders(
            self,
            services: Dict[str, Any],
            active_sites: List[Any],
    ) -> Tuple[List[dict], dict]:
        """扫描下载器内已完成种子并计算 pieces_hash。"""
        local_torrents = []
        stats = {
            "raw_total": 0,
            "completed_total": 0,
            "skipped_total": 0,
            "skip_reasons": {},
        }
        path_map = parse_torrentpath_map(self._torrentpaths, self._downloaders)
        for name, service_info in services.items():
            if self._stop_event.is_set():
                break
            downloader_type = str(getattr(service_info, "type", "") or "").lower()
            instance = getattr(service_info, "instance", None)
            if downloader_type not in ("qbittorrent", "transmission") or instance is None:
                logger.warning(f"跳过不支持的下载器：{name} ({downloader_type})")
                stats["skip_reasons"]["不支持的下载器"] = (
                    stats["skip_reasons"].get("不支持的下载器", 0) + 1
                )
                continue
            try:
                torrents = instance.get_completed_torrents()
            except Exception as err:
                logger.error(f"读取下载器 {name} 已完成种子失败：{err}")
                stats["skip_reasons"]["下载器读取失败"] = (
                    stats["skip_reasons"].get("下载器读取失败", 0) + 1
                )
                continue
            if torrents is None:
                logger.warning(f"下载器 {name} 获取已完成种子失败")
                stats["skip_reasons"]["下载器读取失败"] = (
                    stats["skip_reasons"].get("下载器读取失败", 0) + 1
                )
                continue
            stats["raw_total"] += len(torrents)
            logger.info(f"下载器 {name} 已完成种子数：{len(torrents)}")
            for raw_torrent in torrents:
                if self._stop_event.is_set():
                    break
                torrent = (
                    self.__normalize_qb(raw_torrent)
                    if downloader_type == "qbittorrent"
                    else self.__normalize_tr(raw_torrent)
                )
                torrent["downloader"] = name
                torrent["downloader_type"] = downloader_type
                if not torrent.get("info_hash"):
                    stats["skipped_total"] += 1
                    stats["skip_reasons"]["缺少 info_hash"] = (
                        stats["skip_reasons"].get("缺少 info_hash", 0) + 1
                    )
                    continue
                if self._min_size > 0 and torrent.get("size", 0) < self._min_size * 1024 ** 3:
                    stats["skipped_total"] += 1
                    stats["skip_reasons"]["小于最小大小"] = (
                        stats["skip_reasons"].get("小于最小大小", 0) + 1
                    )
                    continue
                fingerprint, reason = self.__load_fingerprint(
                    torrent["info_hash"],
                    name,
                    downloader_type,
                    instance,
                    path_map,
                )
                if not fingerprint:
                    stats["skipped_total"] += 1
                    stats["skip_reasons"][reason] = (
                        stats["skip_reasons"].get(reason, 0) + 1
                    )
                    continue
                torrent.update(fingerprint)
                torrent["source_sites"] = self.__source_sites_for_torrent(torrent, active_sites)
                local_torrents.append(torrent)
                stats["completed_total"] += 1
        return local_torrents, stats

    def __load_fingerprint(
            self,
            info_hash: str,
            downloader_name: str,
            downloader_type: str,
            instance: Any,
            path_map: Dict[str, str],
    ) -> Tuple[Optional[dict], str]:
        """从种子目录或 qB export API 读取并计算内容指纹。"""
        file_key = str(info_hash).lower()
        cache_key = f"{downloader_name}:{file_key}"
        if cache_key in self._fingerprint_cache:
            return self._fingerprint_cache[cache_key]
        data = None
        directory = path_map.get(downloader_name)
        if directory:
            base = Path(directory)
            for filename in (f"{file_key}.torrent", f"{file_key.upper()}.torrent"):
                candidate = base / filename
                if candidate.is_file():
                    try:
                        data = candidate.read_bytes()
                        break
                    except OSError as err:
                        logger.warning(f"读取种子文件失败 {candidate}：{err}")
        if not data and downloader_type == "qbittorrent":
            try:
                data = instance.qbc.torrents_export(torrent_hash=file_key)
            except Exception as err:
                logger.debug(f"qB 导出种子 {file_key} 失败：{err}")
        if not data:
            if downloader_type == "transmission":
                reason = "未配置种子目录" if not directory else "种子文件不存在"
            else:
                reason = "无法读取种子文件"
            result = (None, reason)
            self._fingerprint_cache[cache_key] = result
            return result
        try:
            result = (parse_torrent_fingerprint(data), "")
        except ValueError as err:
            message = str(err)
            if "BitTorrent v2" in message:
                reason = "BitTorrent v2 种子不支持"
            elif "解析" in message:
                reason = "种子解析失败"
            else:
                reason = "无法计算 pieces_hash"
            logger.debug(f"种子 {file_key} 指纹计算失败：{err}")
            result = (None, reason)
        self._fingerprint_cache[cache_key] = result
        return result

    @staticmethod
    def __normalize_qb(torrent: Any) -> dict:
        """规范化 qBittorrent 种子字段。"""
        trackers = []
        tracker = torrent.get("tracker") if hasattr(torrent, "get") else None
        if tracker:
            trackers.append(str(tracker))
        raw_trackers = torrent.get("trackers") if hasattr(torrent, "get") else None
        if isinstance(raw_trackers, list):
            for item in raw_trackers:
                if isinstance(item, dict) and item.get("url"):
                    trackers.append(str(item["url"]))
                elif str(item or "").strip():
                    trackers.append(str(item))
        return {
            "info_hash": str(torrent.get("hash") or "").strip().lower(),
            "name": str(torrent.get("name") or ""),
            "size": int(torrent.get("size") or torrent.get("total_size") or 0),
            "save_path": str(torrent.get("save_path") or ""),
            "comment": str(torrent.get("comment") or ""),
            "added_on": torrent.get("added_on"),
            "trackers": list(dict.fromkeys(trackers)),
        }

    @staticmethod
    def __normalize_tr(torrent: Any) -> dict:
        """规范化 Transmission 种子字段。"""
        trackers = []
        tracker_list = _safe_attr(torrent, "tracker_list", []) or []
        for value in tracker_list:
            if str(value or "").strip():
                trackers.append(str(value))
        for item in _safe_attr(torrent, "trackers", []) or []:
            if isinstance(item, dict) and item.get("announce"):
                trackers.append(str(item["announce"]))
        added_on = 0
        added_date = _safe_attr(torrent, "added_date")
        if added_date:
            try:
                added_on = int(added_date.timestamp())
            except (TypeError, ValueError, OSError):
                pass
        return {
            "info_hash": str(_safe_attr(torrent, "hashString", "") or "").strip().lower(),
            "name": str(_safe_attr(torrent, "name", "") or ""),
            "size": int(_safe_attr(torrent, "total_size", 0) or 0),
            "save_path": str(_safe_attr(torrent, "download_dir", "") or ""),
            "comment": str(_safe_attr(torrent, "comment", "") or ""),
            "added_on": added_on,
            "trackers": list(dict.fromkeys(trackers)),
        }

    def __source_sites_for_torrent(self, torrent: dict, active_sites: List[Any]) -> List[dict]:
        """从 Tracker 和 comment 精确识别本地来源站点。"""
        source_sites = {}
        for tracker in torrent.get("trackers") or []:
            site = match_site_by_host(urlparse(str(tracker)).hostname or "", active_sites)
            if site:
                source_sites[int(site.id)] = {
                    "id": int(site.id),
                    "name": str(site.name),
                    "url": str(site.url),
                }
        comment = str(torrent.get("comment") or "")
        if comment:
            site = match_site_by_host(urlparse(comment).hostname or "", active_sites)
            if site:
                source_sites[int(site.id)] = {
                    "id": int(site.id),
                    "name": str(site.name),
                    "url": str(site.url),
                }
        return list(source_sites.values())

    def __extract_credentials(self, local_torrents: List[dict], active_sites: List[Any]) -> Dict[int, str]:
        """从本地 Tracker URL 自动提取各站点 passkey。"""
        credentials = {}
        for torrent in local_torrents:
            for tracker in torrent.get("trackers") or []:
                passkey = extract_passkey(tracker)
                if not passkey:
                    continue
                site = match_site_by_host(urlparse(str(tracker)).hostname or "", active_sites)
                if site:
                    credentials[int(site.id)] = passkey
        return credentials

    def __prepare_target_site(self, site: Any, passkeys: Dict[int, str]) -> dict:
        """确定站点适配器、凭据及来源。"""
        apikey = str(getattr(site, "apikey", "") or "").strip()
        token = str(getattr(site, "token", "") or "").strip()
        passkey = str(passkeys.get(int(site.id)) or "").strip()
        family = self.__detect_family(site, apikey, token)
        credential = ""
        source = ""
        if family == "flux":
            if apikey.startswith(FLUX_TOKEN_PREFIX):
                credential, source = apikey, "站点 API Key"
            elif token.startswith(FLUX_TOKEN_PREFIX):
                credential, source = token, "站点 Token"
        elif family in ("hdchina", "tangpt"):
            if passkey:
                credential, source = passkey, "Tracker passkey"
            elif self.__looks_like_passkey(apikey):
                credential, source = apikey, "站点 API Key"
            elif self.__looks_like_passkey(token):
                credential, source = token, "站点 Token"
        else:
            if passkey:
                credential, source = passkey, "Tracker passkey"
            elif self.__looks_like_passkey(apikey):
                credential, source = apikey, "站点 API Key"
            elif self.__looks_like_passkey(token):
                credential, source = token, "站点 Token"
        return {
            "site": site,
            "family": family,
            "credential": credential,
            "credential_source": source or "无",
        }

    @staticmethod
    def __detect_family(site: Any, apikey: str, token: str) -> str:
        """按站点域名、名称和凭据形态选择查询协议。"""
        host = normalize_host(getattr(site, "url", "")) or normalize_host(getattr(site, "domain", ""))
        name = str(getattr(site, "name", "") or "").strip()
        if host == "hdwing.org" or host.endswith(".hdwing.org") or name == "HDChina":
            return "hdchina"
        if host == "tangpt.top" or host.endswith(".tangpt.top"):
            return "tangpt"
        if host == "hhanclub.net" or host.endswith(".hhanclub.net"):
            return "hhanclub"
        if (
                apikey.startswith(FLUX_TOKEN_PREFIX)
                or token.startswith(FLUX_TOKEN_PREFIX)
                or host == "hxpt.org"
                or host.endswith(".hxpt.org")
                or name in FLUX_SITE_NAMES
        ):
            return "flux"
        return "nexus"

    @staticmethod
    def __looks_like_passkey(value: str) -> bool:
        """只把形态接近 passkey 的站点凭据用于 NexusPHP 查询。"""
        return bool(re.fullmatch(r"[A-Za-z0-9_-]{16,64}", str(value or "").strip()))

    def __query_target_site(self, config: dict, hashes: List[str]) -> dict:
        """按批次查询一个目标站点，并保留失败批次。"""
        found = {}
        failed = set()
        errors = []
        batches = split_batches(hashes)
        success_batches = 0
        last_kind = "ok"
        for index, batch in enumerate(batches):
            if self._stop_event.is_set():
                failed.update(batch)
                last_kind = "stopped"
                break
            if index > 0 and self._query_gap > 0:
                time.sleep(self._query_gap)
            batch_result = self.__request_pieces_batch(config, batch)
            if batch_result["ok"]:
                found.update(batch_result["found"])
                success_batches += 1
                continue
            last_kind = batch_result["kind"]
            failed.update(batch)
            errors.append(batch_result.get("message") or SITE_STATUS_LABELS.get(last_kind, last_kind))
            if last_kind in {
                "auth_failed",
                "unsupported",
                "rate_limited",
                "network_error",
                "server_error",
                "stopped",
            }:
                for remaining in batches[index + 1:]:
                    failed.update(remaining)
                break
        if success_batches == len(batches) and not failed:
            status = "ok"
        elif success_batches > 0:
            status = "partial"
        else:
            status = last_kind if last_kind != "ok" else "invalid_response"
        return {
            "found": found,
            "failed": failed,
            "status": status,
            "message": errors[0] if errors else "",
        }

    def __request_pieces_batch(self, config: dict, hashes: List[str]) -> dict:
        """发送单批 pieces-hash 请求，处理重试和错误分类。"""
        site = config["site"]
        family = config["family"]
        credential = config["credential"]
        base = str(getattr(site, "url", "") or "").rstrip("/") + "/"
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": str(getattr(site, "ua", "") or DEFAULT_USER_AGENT),
        }
        if family == "hdchina":
            url = HDCHINA_API_URL
            headers["Authorization"] = f"Bearer {credential}"
            payload = {"pieces_hash": hashes, "return_download_url": True}
        elif family == "flux":
            url = f"{base}api/v1/crossseed/lookup"
            headers["Authorization"] = f"Token {credential}"
            payload = {"pieces_sha1": hashes}
        elif family == "tangpt":
            url = f"{base}api/pieces-hash"
            payload = {"passkey": credential, "pieces_hash": hashes}
        elif family == "hhanclub":
            url = f"{base}nexusapi/pieces-hash"
            payload = {"passkey": credential, "pieces_hash": hashes}
        else:
            url = f"{base}api/pieces-hash"
            payload = {"passkey": credential, "pieces_hash": hashes}
        timeout = max(int(getattr(site, "timeout", 0) or DEFAULT_TIMEOUT), 1)
        proxies = None
        if getattr(site, "proxy", 0):
            try:
                proxies = settings.PROXY
            except Exception as err:
                logger.debug(f"读取全局代理配置失败：{err}")
        last_error = ""
        for attempt in range(REQUEST_RETRY_TIMES + 1):
            try:
                response = requests.post(
                    url,
                    headers=headers,
                    json=payload,
                    timeout=timeout,
                    proxies=proxies,
                )
            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as err:
                last_error = str(err)
                if attempt < REQUEST_RETRY_TIMES:
                    time.sleep(attempt + 1)
                    continue
                return {"ok": False, "kind": "network_error", "message": last_error}
            except requests.exceptions.RequestException as err:
                return {"ok": False, "kind": "network_error", "message": str(err)}

            status_code = int(getattr(response, "status_code", 0) or 0)
            if status_code == 429:
                retry_after = self.__retry_after(response)
                if attempt < REQUEST_RETRY_TIMES:
                    time.sleep(min(max(retry_after, self._query_gap, 1), 30))
                    continue
                return {
                    "ok": False,
                    "kind": "rate_limited",
                    "message": f"HTTP 429，Retry-After={retry_after}",
                }
            if status_code in (401, 403):
                return {
                    "ok": False,
                    "kind": "auth_failed",
                    "message": f"HTTP {status_code}：{self.__response_text(response)}",
                }
            if status_code in (404, 405):
                return {
                    "ok": False,
                    "kind": "unsupported",
                    "message": f"HTTP {status_code}：站点可能不支持 pieces-hash 接口",
                }
            if status_code >= 500:
                last_error = f"HTTP {status_code}：{self.__response_text(response)}"
                if attempt < REQUEST_RETRY_TIMES:
                    time.sleep(attempt + 1)
                    continue
                return {"ok": False, "kind": "server_error", "message": last_error}
            if status_code < 200 or status_code >= 300:
                return {
                    "ok": False,
                    "kind": "invalid_response",
                    "message": f"HTTP {status_code}：{self.__response_text(response)}",
                }
            try:
                payload_data = response.json()
            except ValueError:
                return {
                    "ok": False,
                    "kind": "invalid_response",
                    "message": f"非 JSON 响应：{self.__response_text(response)}",
                }
            try:
                found = parse_site_response(family, payload_data, hashes)
            except SiteResponseError as err:
                return {"ok": False, "kind": err.kind, "message": str(err)}
            except ValueError as err:
                return {"ok": False, "kind": "invalid_response", "message": str(err)}
            return {"ok": True, "found": found}
        return {"ok": False, "kind": "network_error", "message": last_error or "请求失败"}

    @staticmethod
    def __retry_after(response: Any) -> int:
        """读取 Retry-After，非法值按 1 秒处理。"""
        try:
            return max(int(response.headers.get("retry-after", "1")), 1)
        except (AttributeError, TypeError, ValueError):
            return 1

    @staticmethod
    def __response_text(response: Any) -> str:
        """截断响应正文用于页面与日志。"""
        text = str(getattr(response, "text", "") or "").strip().replace("\n", " ")
        return text[:200] if text else "-"

    def __aggregate_contents(self, local_torrents: List[dict]) -> List[dict]:
        """按 pieces_hash 聚合本地内容。"""
        content_map = {}
        for torrent in local_torrents:
            key = torrent["pieces_hash"]
            item = content_map.get(key)
            if not item:
                item = {
                    "pieces_hash": key,
                    "info_hash": torrent["info_hash"],
                    "name": torrent.get("name") or "-",
                    "size": int(torrent.get("size") or 0),
                    "downloaders": [],
                    "sources": [],
                    "save_paths": [],
                    "source_sites": [],
                    "source_links": [],
                }
                content_map[key] = item
            if int(torrent.get("size") or 0) > item["size"]:
                item["size"] = int(torrent.get("size") or 0)
                item["name"] = torrent.get("name") or item["name"]
            if torrent["downloader"] not in item["downloaders"]:
                item["downloaders"].append(torrent["downloader"])
            source = {
                "downloader": torrent.get("downloader") or "",
                "downloader_type": torrent.get("downloader_type") or "",
                "info_hash": torrent.get("info_hash") or "",
                "save_path": str(torrent.get("save_path") or "").strip(),
            }
            if source["downloader"] and source not in item["sources"]:
                item["sources"].append(source)
            save_path = source["save_path"]
            if save_path and save_path not in item["save_paths"]:
                item["save_paths"].append(save_path)
            for site in torrent.get("source_sites") or []:
                if site not in item["source_sites"]:
                    item["source_sites"].append(site)
            self.__append_source_links(item, torrent)
        contents = list(content_map.values())
        for item in contents:
            item["save_path"] = item["save_paths"][0] if item["save_paths"] else ""
            item["size_text"] = self.__format_size(item["size"])
            item["pieces_hash_short"] = item["pieces_hash"][:12]
            item["info_hash_short"] = item["info_hash"][:12]
        return contents

    def __append_source_links(self, item: dict, torrent: dict) -> None:
        """记录本地种子的来源详情页或站内搜索页。"""
        comment = str(torrent.get("comment") or "").strip()
        if comment.startswith(("http://", "https://")) and not re.search(
                r"(localhost|127\.0\.0\.1|0\.0\.0\.0)",
                comment,
                re.IGNORECASE,
        ):
            link = {"name": "来源页面", "url": comment}
            if link not in item["source_links"]:
                item["source_links"].append(link)
            return
        for site in torrent.get("source_sites") or []:
            family = self.__detect_family_from_url(site.get("url") or "")
            link = {
                "name": str(site.get("name") or "来源站点"),
                "url": build_search_url(site.get("url") or "", family, item.get("name") or ""),
            }
            if link["url"] and link not in item["source_links"]:
                item["source_links"].append(link)

    @staticmethod
    def __detect_family_from_url(site_url: str) -> str:
        """仅依据 URL 判断详情页协议。"""
        host = normalize_host(site_url)
        if host == "hdwing.org" or host.endswith(".hdwing.org"):
            return "hdchina"
        if host == "hxpt.org" or host.endswith(".hxpt.org"):
            return "flux"
        return "nexus"

    def __build_results(
            self,
            contents: List[dict],
            target_configs: List[dict],
            scan_stats: dict,
            target_sites: List[Any],
            query_results: Optional[Dict[int, dict]] = None,
    ) -> dict:
        """生成页面可直接消费的聚合结果。"""
        query_results = query_results or {}
        site_summary = []
        for config in target_configs:
            site = config["site"]
            result = query_results.get(int(site.id)) or {
                "found": {},
                "failed": set(),
                "status": "stopped" if self._stop_event.is_set() else "no_credential",
                "message": "未执行查询",
            }
            found_hashes = set(result.get("found") or {})
            failed_hashes = set(result.get("failed") or set())
            site_status = result.get("status") or "ok"
            if site_status in {
                "no_credential",
                "unsupported",
                "auth_failed",
                "rate_limited",
                "network_error",
                "server_error",
                "invalid_response",
                "stopped",
            }:
                unknown_count = len(contents)
            else:
                unknown_count = len(failed_hashes)
            missing_count = sum(
                1 for item in contents
                if classify_target_status(
                    site_status,
                    item["pieces_hash"],
                    found_hashes,
                    failed_hashes,
                ) == "missing"
            )
            site_summary.append({
                "site_id": int(site.id),
                "site_name": str(site.name),
                "site_url": str(site.url),
                "family": config["family"],
                "credential_source": config["credential_source"],
                "status": site_status,
                "message": result.get("message") or "",
                "found_count": len(found_hashes),
                "missing_count": missing_count,
                "unknown_count": unknown_count,
            })

        items = []
        for content in contents:
            targets = []
            missing_count = 0
            unknown_count = 0
            found_count = 0
            for config in target_configs:
                site = config["site"]
                result = query_results.get(int(site.id)) or {
                    "found": {},
                    "failed": set(),
                    "status": "stopped" if self._stop_event.is_set() else "no_credential",
                    "message": "未执行查询",
                }
                found_hashes = set(result.get("found") or {})
                failed_hashes = set(result.get("failed") or set())
                status = classify_target_status(
                    result.get("status") or "ok",
                    content["pieces_hash"],
                    found_hashes,
                    failed_hashes,
                )
                found_info = (result.get("found") or {}).get(content["pieces_hash"]) or {}
                if status == "found":
                    found_count += 1
                    url = build_detail_url(
                        str(site.url),
                        config["family"],
                        found_info.get("torrent_id"),
                    )
                elif status == "missing":
                    missing_count += 1
                    url = build_search_url(str(site.url), config["family"], content["name"])
                else:
                    unknown_count += 1
                    url = ""
                targets.append({
                    "site_id": int(site.id),
                    "site_name": str(site.name),
                    "status": status,
                    "status_text": TARGET_STATUS_LABELS.get(status, status),
                    "url": url,
                    "torrent_id": found_info.get("torrent_id", ""),
                    "download_url": found_info.get("download_url", ""),
                    "message": result.get("message") or "",
                })
            item = dict(content)
            crossseed_targets = [target for target in targets if target["status"] == "found"]
            upload_targets = [target for target in targets if target["status"] == "missing"]
            unknown_targets = [
                target for target in targets if target["status"] not in ("found", "missing")
            ]
            item.update({
                "targets": targets,
                "crossseed_targets": crossseed_targets,
                "upload_targets": upload_targets,
                "unknown_targets": unknown_targets,
                "crossseed_count": found_count,
                "upload_count": missing_count,
                "can_crossseed": bool(crossseed_targets),
                "can_upload": bool(upload_targets),
                "found_count": found_count,
                "missing_count": missing_count,
                "unknown_count": unknown_count,
                "coverage_text": f"{found_count}/{len(targets)}",
            })
            items.append(item)
        items.sort(
            key=lambda item: (
                -int(item.get("missing_count") or 0),
                -int(item.get("size") or 0),
                -int(item.get("unknown_count") or 0),
                str(item.get("name") or ""),
            )
        )
        missing_contents = sum(
            1 for item in items if int(item.get("missing_count") or 0) > 0
        )
        unknown_contents = sum(
            1 for item in items if int(item.get("unknown_count") or 0) > 0
        )
        gap_contents = sum(
            1 for item in items
            if int(item.get("missing_count") or 0) > 0
            or int(item.get("unknown_count") or 0) > 0
        )
        covered_contents = len(items) - gap_contents
        crossseed_contents = sum(
            1 for item in items if int(item.get("crossseed_count") or 0) > 0
        )
        upload_contents = sum(
            1 for item in items if int(item.get("upload_count") or 0) > 0
        )
        queryable_sites = sum(1 for config in target_configs if config["credential"])
        no_credential_sites = sum(
            1 for config in target_configs if not config["credential"]
        )
        total_slots = len(items) * len(target_configs)
        found_slots = sum(
            len(query_results.get(int(config["site"].id), {}).get("found") or {})
            for config in target_configs
        )
        coverage_rate = round(found_slots / total_slots * 100, 1) if total_slots else 0.0
        source_site_names = {
            site.get("name")
            for item in contents
            for site in item.get("source_sites") or []
            if site.get("name")
        }
        stats = {
            "raw_total": scan_stats.get("raw_total", 0),
            "completed_total": scan_stats.get("completed_total", 0),
            "unique_total": len(contents),
            "skipped_total": scan_stats.get("skipped_total", 0),
            "skip_reasons": scan_stats.get("skip_reasons", {}),
            "target_site_total": len(target_sites),
            "queryable_site_total": queryable_sites,
            "no_credential_site_total": no_credential_sites,
            "missing_content_total": missing_contents,
            "crossseed_content_total": crossseed_contents,
            "upload_content_total": upload_contents,
            "unknown_content_total": unknown_contents,
            "gap_content_total": gap_contents,
            "covered_content_total": covered_contents,
            "coverage_rate": coverage_rate,
            "site_count": len(source_site_names),
        }
        return {
            "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "downloaders": list(self._downloaders),
            "target_sites": [
                {"id": int(site.id), "name": str(site.name), "url": str(site.url)}
                for site in target_sites
            ],
            "stats": stats,
            "site_summary": site_summary,
            "items": items,
        }

    def __execute_auto_crossseed(
            self,
            services: Dict[str, Any],
            target_configs: List[dict],
            results: dict,
    ) -> None:
        """对已命中站点执行自动下载，并跳过校验直接开始做种。"""
        stats = results.setdefault("stats", {})
        enabled = bool(getattr(self, "_auto_crossseed", False))
        stats["auto_crossseed_enabled"] = enabled
        stats.setdefault("auto_crossseed_added", 0)
        stats.setdefault("auto_crossseed_verifying", 0)
        stats.setdefault("auto_crossseed_seeding", 0)
        stats.setdefault("auto_crossseed_failed", 0)
        stats.setdefault("auto_crossseed_skipped", 0)
        stats.setdefault("auto_crossseed_found_targets", 0)
        if not enabled:
            return

        downloader_name = str(
            getattr(self, "_crossseed_downloader", "") or ""
        ).strip()
        if not downloader_name:
            downloaders = list(getattr(self, "_downloaders", []) or [])
            downloader_name = downloaders[0] if downloaders else ""
        tag = (
            str(getattr(self, "_crossseed_tag", "") or "").strip()
            or DEFAULT_CROSSSEED_TAG
        )
        stats["auto_crossseed_downloader"] = downloader_name
        stats["auto_crossseed_tag"] = tag

        service_info = (services or {}).get(downloader_name)
        if service_info is None and downloader_name:
            service_info = self.__get_downloader_service(downloader_name)
        instance = getattr(service_info, "instance", None)
        downloader_type = str(
            getattr(service_info, "type", "") or ""
        ).lower()
        config_map = {
            int(config["site"].id): config
            for config in target_configs or []
            if config.get("site") is not None
        }
        pending = self.__load_pending()
        pending_map = {
            str(entry.get("key") or ""): entry
            for entry in pending
            if entry.get("key")
        }
        download_attempts = 0
        for item in results.get("items") or []:
            actions = []
            save_path = self.__choose_content_save_path(item, downloader_name)
            for target in item.get("crossseed_targets") or []:
                stats["auto_crossseed_found_targets"] += 1
                site_id = int(target.get("site_id") or 0)
                pieces_hash = str(item.get("pieces_hash") or "")
                pending_key = self.__pending_key(site_id, pieces_hash)
                existing = pending_map.get(pending_key)
                if instance is None or downloader_type not in (
                        "qbittorrent",
                        "transmission",
                ):
                    action, message = "skipped", "未找到可用的辅种下载器"
                elif self._stop_event.is_set():
                    action, message = "skipped", "任务已中止"
                elif existing and existing.get("status") == "verifying":
                    action, message = "skipped", "该站点与内容组合正在校验中"
                else:
                    if download_attempts > 0 and self._query_gap > 0:
                        time.sleep(self._query_gap)
                    download_attempts += 1
                    config = config_map.get(int(target.get("site_id") or 0))
                    action, message, pending_entry = self.__crossseed_target(
                        config,
                        target,
                        pieces_hash,
                        instance,
                        downloader_type,
                        downloader_name,
                        tag,
                        save_path,
                        item,
                    )
                    if pending_entry:
                        pending_map[pending_key] = pending_entry
                target["crossseed_action"] = action
                target["crossseed_message"] = message
                actions.append(action)
                stats[f"auto_crossseed_{action}"] += 1
                if action in ("verifying", "seeding"):
                    stats["auto_crossseed_added"] += 1
                logger.info(
                    f"自动辅种：{target.get('site_name') or '-'} / "
                    f"{item.get('name') or '-'} -> {action}：{message}"
                )
            item_action = ""
            for candidate in ("seeding", "verifying", "added", "failed", "skipped"):
                if candidate in actions:
                    item_action = candidate
                    break
            item["crossseed_action"] = item_action
            item["crossseed_action_text"] = CROSSSEED_STATUS_LABELS.get(
                item_action, item_action
            )
            self.__refresh_item_target_groups(item)
        if pending_map:
            pruned = self.__prune_pending(list(pending_map.values()))
            self.__save_pending(pruned)
        logger.info(
            f"自动辅种完成：下载器={downloader_name or '-'}, 标签={tag}, "
            f"新增={stats['auto_crossseed_added']}, "
            f"待校验={stats['auto_crossseed_verifying']}, "
            f"已做种={stats['auto_crossseed_seeding']}, "
            f"失败={stats['auto_crossseed_failed']}, "
            f"跳过={stats['auto_crossseed_skipped']}"
        )

    @staticmethod
    def __choose_content_save_path(item: dict, downloader_name: str) -> str:
        """优先复用辅种下载器自身的保存路径，其次使用任意本地来源路径。"""
        sources = item.get("sources") or []
        for source in sources:
            if (
                    str(source.get("downloader") or "") == downloader_name
                    and str(source.get("save_path") or "").strip()
            ):
                return str(source["save_path"]).strip()
        for source in sources:
            if str(source.get("save_path") or "").strip():
                return str(source["save_path"]).strip()
        return str(item.get("save_path") or "").strip()

    def __crossseed_target(
            self,
            config: Optional[dict],
            target: dict,
            pieces_hash: str,
            instance: Any,
            downloader_type: str,
            downloader_name: str,
            tag: str,
            save_path: str,
            item: dict,
    ) -> Tuple[str, str, Optional[dict]]:
        """下载单个目标站点种子，跳过校验并直接添加到辅种下载器做种。"""
        if not config:
            return "skipped", "找不到目标站点配置", None
        site = config["site"]
        url = build_download_url(
            str(getattr(site, "url", "") or ""),
            str(config.get("family") or "nexus"),
            target.get("torrent_id"),
            str(config.get("credential") or ""),
            str(target.get("download_url") or ""),
        )
        if not url:
            return "failed", "缺少种子下载链接", None
        content, fingerprint, error = self.__download_crossseed_torrent(
            config, url, pieces_hash
        )
        if not content or not fingerprint:
            return "failed", error or "种子下载失败", None
        info_hash = str(fingerprint.get("info_hash") or "").lower()
        if (
                info_hash
                and self.__torrent_exists(instance, info_hash)
        ):
            return "skipped", "辅种下载器中已存在该种子", None
        try:
            if downloader_type == "qbittorrent":
                result = instance.add_torrent(
                    content,
                    is_paused=False,
                    is_skip_checking=True,
                    download_dir=save_path or None,
                    tag=tag,
                )
                added = bool(result[0]) if isinstance(result, tuple) else bool(result)
                if added:
                    starter = getattr(instance, "start_torrents", None)
                    if callable(starter):
                        try:
                            starter([info_hash])
                        except Exception as err:
                            logger.warning(f"qBittorrent 启动辅种任务失败：{err}")
                    return "seeding", "已跳过校验，开始做种", None
                return "failed", "下载器拒绝添加种子", None
            add_with_status = getattr(instance, "add_torrent_with_status", None)
            if callable(add_with_status):
                torrent, duplicate = add_with_status(
                    content,
                    is_paused=False,
                    download_dir=save_path or None,
                    labels=[tag],
                )
                if duplicate:
                    return "skipped", "辅种下载器中已存在该种子", None
                if torrent is not None:
                    return "seeding", "已添加并开始做种（Transmission 仍会后台校验）", None
                return "failed", "下载器拒绝添加种子", None
            torrent = instance.add_torrent(
                content,
                is_paused=False,
                download_dir=save_path or None,
                labels=[tag],
            )
            if torrent is not None:
                return "seeding", "已添加并开始做种（Transmission 仍会后台校验）", None
            return "failed", "下载器拒绝添加种子", None
        except Exception as err:
            logger.error(f"自动辅种添加失败：{err}")
            return "failed", f"添加失败：{err}", None

    def __download_crossseed_torrent(
            self,
            config: dict,
            url: str,
            pieces_hash: str,
    ) -> Tuple[Optional[bytes], Optional[dict], str]:
        """下载目标站点种子并校验 pieces_hash。"""
        site = config["site"]
        family = str(config.get("family") or "nexus")
        headers = {
            "User-Agent": str(getattr(site, "ua", "") or DEFAULT_USER_AGENT),
        }
        cookie = str(getattr(site, "cookie", "") or "").strip()
        if cookie:
            headers["Cookie"] = cookie
        site_url = str(getattr(site, "url", "") or "").rstrip("/")
        if site_url:
            headers["Referer"] = site_url + "/"
        credential = str(config.get("credential") or "").strip()
        if family == "flux" and credential:
            headers["Authorization"] = f"Token {credential}"
        elif family == "hdchina" and credential:
            headers["Authorization"] = f"Bearer {credential}"
        timeout = max(int(getattr(site, "timeout", 0) or DEFAULT_TIMEOUT), 1)
        proxies = None
        if getattr(site, "proxy", 0):
            try:
                proxies = settings.PROXY
            except Exception as err:
                logger.debug(f"读取全局代理配置失败：{err}")
        try:
            response = requests.get(
                url,
                headers=headers,
                timeout=timeout,
                proxies=proxies,
                allow_redirects=True,
            )
        except requests.exceptions.RequestException as err:
            return None, None, f"下载种子失败：{err}"
        status_code = int(getattr(response, "status_code", 0) or 0)
        if status_code in (401, 403):
            return None, None, f"下载种子认证失败（HTTP {status_code}）"
        if status_code < 200 or status_code >= 300:
            return None, None, f"下载种子失败（HTTP {status_code}）"
        content = getattr(response, "content", None)
        if not isinstance(content, (bytes, bytearray)) or not content:
            return None, None, "种子下载内容为空"
        data = bytes(content)
        try:
            fingerprint = parse_torrent_fingerprint(data)
        except ValueError as err:
            return None, None, f"下载内容不是有效种子：{err}"
        expected = str(pieces_hash or "").lower()
        actual = str(fingerprint.get("pieces_hash") or "").lower()
        if expected and actual != expected:
            return None, None, "下载内容与目标 pieces_hash 不一致"
        return data, fingerprint, ""

    @staticmethod
    def __torrent_exists(instance: Any, info_hash: str) -> bool:
        """按 info_hash 判断下载器中是否已存在该任务。"""
        getter = getattr(instance, "get_torrents", None)
        if not callable(getter):
            return False
        try:
            result = getter(ids=[info_hash])
        except Exception as err:
            logger.debug(f"查询辅种下载器已有种子失败：{err}")
            return False
        if isinstance(result, tuple):
            torrents = result[0] if result else []
        else:
            torrents = result
        return bool(torrents)

    @staticmethod
    def __pending_key(site_id: Any, pieces_hash: str) -> str:
        """生成站点与内容组合的去重键。"""
        return f"{int(site_id or 0)}:{str(pieces_hash or '').lower()}"

    @staticmethod
    def __prune_pending(entries: List[dict]) -> List[dict]:
        """清理过期记录并限制待校验任务数量。"""
        cutoff = time.time() - PENDING_KEEP_DAYS * 86400
        kept = []
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            try:
                added_at = float(entry.get("added_at") or 0)
            except (TypeError, ValueError):
                added_at = 0
            if added_at < cutoff:
                continue
            if not entry.get("info_hash") or not entry.get("pieces_hash"):
                continue
            kept.append(dict(entry))
        kept.sort(key=lambda item: float(item.get("added_at") or 0), reverse=True)
        return kept[:PENDING_KEEP_LIMIT]

    def __load_pending(self) -> List[dict]:
        """读取并规范化待校验任务。"""
        try:
            data = self.get_data(PENDING_DATA_KEY) or {}
        except Exception as err:
            logger.debug(f"读取待校验任务失败：{err}")
            return []
        if isinstance(data, dict):
            entries = data.get("items") or []
        elif isinstance(data, list):
            entries = data
        else:
            return []
        valid = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            if entry.get("status") not in ("verifying", "seeding", "added", "failed"):
                continue
            normalized = dict(entry)
            if not normalized.get("key"):
                normalized["key"] = self.__pending_key(
                    normalized.get("site_id"),
                    normalized.get("pieces_hash") or "",
                )
            valid.append(normalized)
        return self.__prune_pending(valid)

    def __save_pending(self, entries: List[dict]) -> None:
        """持久化待校验任务，失败时只记录日志。"""
        payload = {
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "items": self.__prune_pending(entries),
        }
        try:
            self.save_data(PENDING_DATA_KEY, payload)
        except Exception as err:
            logger.debug(f"保存待校验任务失败：{err}")

    def __poll_pending_crossseed(self) -> None:
        """轮询辅种任务校验状态，100% 完成后自动启动做种。"""
        if not bool(getattr(self, "_auto_crossseed", False)):
            return
        lock = getattr(self, "_pending_lock", None)
        if lock is not None and not lock.acquire(blocking=False):
            return
        try:
            pending = self.__load_pending()
            if not pending:
                return
            services = self.__get_services()
            grouped: Dict[str, List[dict]] = defaultdict(list)
            for entry in pending:
                if entry.get("status") == "verifying":
                    grouped[str(entry.get("downloader") or "")].append(entry)
            changed = False
            now = time.time()
            for downloader_name, entries in grouped.items():
                if not downloader_name or self._stop_event.is_set():
                    continue
                service_info = services.get(downloader_name)
                if service_info is None:
                    service_info = self.__get_downloader_service(downloader_name)
                instance = getattr(service_info, "instance", None)
                downloader_type = str(
                    getattr(service_info, "type", "") or ""
                ).lower()
                if instance is None or downloader_type not in (
                        "qbittorrent",
                        "transmission",
                ):
                    continue
                ids = [str(entry.get("info_hash") or "") for entry in entries]
                getter = getattr(instance, "get_torrents", None)
                if not callable(getter):
                    continue
                try:
                    result = getter(ids=ids)
                except Exception as err:
                    logger.debug(f"轮询辅种校验状态失败：{err}")
                    continue
                if isinstance(result, tuple):
                    torrents, error = (result + (False,))[:2]
                else:
                    torrents, error = result or [], False
                if error:
                    continue
                torrent_map = {}
                for torrent in torrents or []:
                    hash_value = str(
                        self.__torrent_field(torrent, "hash", "")
                        or self.__torrent_field(torrent, "hashString", "")
                    ).lower()
                    if hash_value:
                        torrent_map[hash_value] = torrent
                for entry in entries:
                    info_hash = str(entry.get("info_hash") or "").lower()
                    torrent = torrent_map.get(info_hash)
                    elapsed = now - float(entry.get("added_at") or now)
                    if torrent is None:
                        if elapsed >= VERIFY_NOT_FOUND_GRACE_SECONDS:
                            entry["status"] = "failed"
                            entry["message"] = "下载器中未找到辅种任务"
                            changed = True
                        continue
                    ready, state, progress, running = self.__torrent_can_seed(
                        torrent, downloader_type
                    )
                    entry["torrent_state"] = state
                    entry["progress"] = progress
                    if running:
                        entry["status"] = "seeding"
                        entry["message"] = "校验完成，已开始做种"
                        changed = True
                        continue
                    if ready:
                        starter = getattr(instance, "start_torrents", None)
                        started = True
                        if callable(starter):
                            try:
                                started = bool(starter([info_hash]))
                            except Exception as err:
                                logger.warning(f"启动辅种任务失败：{err}")
                                started = False
                        if started:
                            entry["status"] = "seeding"
                            entry["message"] = "校验完成，已开始做种"
                            changed = True
                        else:
                            entry["message"] = "校验完成，但启动失败，将在下轮重试"
                        continue
                    if elapsed >= VERIFY_TIMEOUT_MINUTES * 60:
                        stopper = getattr(instance, "stop_torrents", None)
                        if callable(stopper):
                            try:
                                stopper([info_hash])
                            except Exception as err:
                                logger.warning(f"停止校验超时任务失败：{err}")
                        entry["status"] = "failed"
                        entry["message"] = (
                            f"校验超过 {VERIFY_TIMEOUT_MINUTES} 分钟未完成，已停止"
                        )
                        changed = True
            if changed:
                self.__save_pending(pending)
                self.__apply_pending_to_results(pending)
        finally:
            if lock is not None:
                lock.release()

    @staticmethod
    def __torrent_field(torrent: Any, key: str, default: Any = None) -> Any:
        """兼容 qB 字典与 Transmission 对象的字段读取。"""
        if isinstance(torrent, dict):
            return torrent.get(key, default)
        return _safe_attr(torrent, key, default)

    def __torrent_can_seed(
            self,
            torrent: Any,
            downloader_type: str,
    ) -> Tuple[bool, str, float, bool]:
        """判断任务是否已完成校验且处于暂停态，可安全启动。"""
        if downloader_type == "qbittorrent":
            state = str(self.__torrent_field(torrent, "state", "") or "").lower()
            try:
                progress = float(self.__torrent_field(torrent, "progress", 0) or 0)
            except (TypeError, ValueError):
                progress = 0.0
            if progress < 0.999:
                return False, state, progress, False
            if state.startswith("checking") or state in ("allocating", "moving"):
                return False, state, progress, False
            if state in ("uploading", "stalledup", "forcedup", "queuedup"):
                return False, state, progress, True
            if state.startswith("paused") or state.startswith("stopped"):
                return True, state, progress, False
            return False, state, progress, False
        state = str(self.__torrent_field(torrent, "status", "") or "").lower()
        try:
            progress = float(
                self.__torrent_field(
                    torrent,
                    "percent_done",
                    self.__torrent_field(torrent, "percentDone", 0),
                ) or 0
            )
        except (TypeError, ValueError):
            progress = 0.0
        if progress < 0.999:
            return False, state, progress, False
        if state in ("checking", "check pending"):
            return False, state, progress, False
        if state == "seeding":
            return False, state, progress, True
        if state in ("stopped", "seed pending"):
            return True, state, progress, False
        return False, state, progress, False

    def __refresh_item_target_groups(self, item: dict) -> None:
        """按 target 状态重新生成页面分组与计数。"""
        targets = item.get("targets") or []
        if not targets:
            return
        crossseed_targets = [t for t in targets if t.get("status") == "found"]
        upload_targets = [t for t in targets if t.get("status") == "missing"]
        unknown_targets = [
            t for t in targets if t.get("status") not in ("found", "missing")
        ]
        item.update({
            "crossseed_targets": crossseed_targets,
            "upload_targets": upload_targets,
            "unknown_targets": unknown_targets,
            "crossseed_count": len(crossseed_targets),
            "upload_count": len(upload_targets),
            "unknown_count": len(unknown_targets),
            "can_crossseed": bool(crossseed_targets),
            "can_upload": bool(upload_targets),
            "found_count": len(crossseed_targets),
            "missing_count": len(upload_targets),
            "coverage_text": f"{len(crossseed_targets)}/{len(targets)}",
        })
        actions = [
            str(t.get("crossseed_action") or "")
            for t in targets
            if t.get("crossseed_action")
        ]
        item_action = ""
        for candidate in ("seeding", "verifying", "added", "failed", "skipped"):
            if candidate in actions:
                item_action = candidate
                break
        item["crossseed_action"] = item_action
        item["crossseed_action_text"] = CROSSSEED_STATUS_LABELS.get(
            item_action, item_action
        )

    def __apply_pending_to_results(
            self,
            pending: Optional[List[dict]] = None,
            results: Optional[dict] = None,
            persist: bool = True,
    ) -> None:
        """把待校验任务的最新状态合并到最近一次结果。"""
        entries = pending if pending is not None else self.__load_pending()
        if not entries:
            return
        if results is None:
            try:
                results = self.get_data("results") or {}
            except Exception as err:
                logger.debug(f"读取最近结果失败：{err}")
                return
        if not isinstance(results, dict) or not results.get("items"):
            return
        pending_map = {
            str(entry.get("key") or ""): entry for entry in entries if entry.get("key")
        }
        for item in results.get("items") or []:
            pieces_hash = str(item.get("pieces_hash") or "").lower()
            for target in item.get("targets") or []:
                key = self.__pending_key(target.get("site_id"), pieces_hash)
                entry = pending_map.get(key)
                if not entry:
                    continue
                target["crossseed_action"] = entry.get("status") or ""
                target["crossseed_message"] = entry.get("message") or ""
                target["crossseed_progress"] = entry.get("progress", 0)
            self.__refresh_item_target_groups(item)
        stats = results.setdefault("stats", {})
        stats["auto_crossseed_verifying"] = sum(
            1 for entry in entries if entry.get("status") == "verifying"
        )
        stats["auto_crossseed_seeding"] = sum(
            1 for entry in entries if entry.get("status") == "seeding"
        )
        if persist:
            try:
                self.save_data("results", results)
            except Exception as err:
                logger.debug(f"保存辅种校验状态失败：{err}")

    def __build_stats_card(self, results: dict, stats: dict) -> dict:
        """构建顶部统计卡片。"""
        return {
            "component": "VCard",
            "props": {"variant": "tonal", "class": "mb-4"},
            "content": [
                {"component": "VCardTitle", "text": "未辅种检查结果"},
                {
                    "component": "VCardText",
                    "content": [
                        {
                            "component": "VRow",
                            "content": [
                                self.__info_col("检查时间", results.get("checked_at") or "-"),
                                self.__info_col("下载器", "、".join(results.get("downloaders") or []) or "-"),
                                self.__info_col("已完成种子", stats.get("completed_total", 0)),
                                self.__info_col("跳过种子", stats.get("skipped_total", 0)),
                            ],
                        },
                        {
                            "component": "VRow",
                            "content": [
                                self.__info_col("本地内容数", stats.get("unique_total", 0)),
                                self.__info_col("可辅种内容", stats.get("crossseed_content_total", 0)),
                                self.__info_col("可发种内容", stats.get("upload_content_total", 0)),
                                self.__info_col("查询未知", stats.get("unknown_content_total", 0)),
                            ],
                        },
                        {
                            "component": "VRow",
                            "content": [
                                self.__info_col("目标站点", stats.get("target_site_total", 0)),
                                self.__info_col("可查询站点", stats.get("queryable_site_total", 0)),
                                self.__info_col("无凭据站点", stats.get("no_credential_site_total", 0)),
                                self.__info_col(
                                    "站点覆盖率",
                                    f"{stats.get('coverage_rate', 0)}%",
                                ),
                            ],
                        },
                        {
                            "component": "VRow",
                            "content": [
                                self.__info_col("全覆盖内容", stats.get("covered_content_total", 0)),
                                self.__info_col("缺失内容", stats.get("missing_content_total", 0)),
                                self.__info_col("来源站点", stats.get("site_count", 0)),
                            ],
                        },
                        *([{
                            "component": "VRow",
                            "content": [
                                self.__info_col(
                                    "自动辅种下载器",
                                    stats.get("auto_crossseed_downloader") or "-",
                                ),
                                self.__info_col(
                                    "自动辅种新增",
                                    stats.get("auto_crossseed_added", 0),
                                ),
                                self.__info_col(
                                    "待校验",
                                    stats.get("auto_crossseed_verifying", 0),
                                ),
                                self.__info_col(
                                    "已开始做种",
                                    stats.get("auto_crossseed_seeding", 0),
                                ),
                            ],
                        }, {
                            "component": "VRow",
                            "content": [
                                self.__info_col(
                                    "自动辅种失败",
                                    stats.get("auto_crossseed_failed", 0),
                                ),
                                self.__info_col(
                                    "自动辅种跳过",
                                    stats.get("auto_crossseed_skipped", 0),
                                ),
                            ],
                        }] if stats.get("auto_crossseed_enabled") else []),
                    ],
                },
            ],
        }

    def __build_site_summary_card(self, site_summary: List[dict]) -> dict:
        """构建站点查询状态摘要。"""
        rows = []
        for site in site_summary:
            status = str(site.get("status") or "")
            detail = (
                f"可辅种 {site.get('found_count', 0)} · "
                f"可发种 {site.get('missing_count', 0)} · "
                f"未知 {site.get('unknown_count', 0)} · "
                f"凭据：{site.get('credential_source') or '-'}"
            )
            message = site.get("message") or ""
            if message:
                detail += f" · {message[:120]}"
            rows.append({
                "component": "VListItem",
                "content": [
                    {
                        "component": "VListItemTitle",
                        "content": [
                            {
                                "component": "VChip",
                                "props": {
                                    "size": "small",
                                    "variant": "tonal",
                                    "color": self.__site_status_color(status),
                                    "class": "mr-2",
                                },
                                "text": SITE_STATUS_LABELS.get(status, status),
                            },
                            {"component": "span", "text": site.get("site_name") or "-"},
                        ],
                    },
                    {
                        "component": "VListItemSubtitle",
                        "text": detail,
                    },
                ],
            })
        if not rows:
            rows.append({"component": "div", "text": "暂无站点查询数据"})
        return {
            "component": "VCard",
            "props": {"variant": "outlined", "class": "mb-4"},
            "content": [
                {"component": "VCardTitle", "text": "站点查询状态"},
                {
                    "component": "VCardText",
                    "props": {"style": "max-height:360px;overflow-y:auto;"},
                    "content": [{"component": "VList", "props": {"lines": "two"}, "content": rows}],
                },
            ],
        }

    def __build_items_card(
            self,
            title: str,
            items: List[dict],
            mode: str = "all",
            subtitle: str = "",
    ) -> dict:
        """构建内容级结果卡片。"""
        rows = []
        allowed_statuses = {
            "crossseed": {"found"},
            "upload": {"missing"},
            "unknown": {
                "failed",
                "no_credential",
                "unsupported",
                "auth_failed",
                "rate_limited",
                "network_error",
                "server_error",
                "invalid_response",
                "stopped",
            },
        }.get(mode)
        for item in items:
            chips = []
            for source in item.get("source_links") or []:
                chips.append(self.__chip(
                    str(source.get("name") or "来源"),
                    "primary",
                    str(source.get("url") or ""),
                ))
            for target in item.get("targets") or []:
                status = str(target.get("status") or "")
                if allowed_statuses is not None and status not in allowed_statuses:
                    continue
                label = f"{target.get('site_name') or '-'}：{target.get('status_text') or status}"
                chips.append(self.__chip(
                    label,
                    TARGET_STATUS_COLORS.get(status, "grey"),
                    str(target.get("url") or ""),
                ))
                action = str(target.get("crossseed_action") or "")
                if action:
                    chips.append(self.__chip(
                        (
                            f"自动辅种 {target.get('site_name') or '-'}："
                            f"{CROSSSEED_STATUS_LABELS.get(action, action)}"
                        ),
                        CROSSSEED_STATUS_COLORS.get(action, "grey"),
                    ))
            item_subtitle = (
                f"大小：{item.get('size_text') or '-'} · "
                f"可辅种：{item.get('crossseed_count', 0)} · "
                f"可发种：{item.get('upload_count', 0)} · "
                f"未知：{item.get('unknown_count', 0)} · "
                f"下载器：{'、'.join(item.get('downloaders') or []) or '-'} · "
                f"pieces：{item.get('pieces_hash_short') or '-'} · "
                f"info：{item.get('info_hash_short') or '-'}"
            )
            if item.get("crossseed_action"):
                item_subtitle += (
                    " · 自动辅种："
                    f"{item.get('crossseed_action_text') or item.get('crossseed_action')}"
                )
            rows.append({
                "component": "VListItem",
                "content": [
                    {"component": "VListItemTitle", "text": item.get("name") or "-"},
                    {
                        "component": "VListItemSubtitle",
                        "text": item_subtitle,
                    },
                    {
                        "component": "div",
                        "props": {"class": "mt-1"},
                        "content": chips,
                    },
                ],
            })
            rows.append({"component": "VDivider"})
        if not rows:
            rows.append({"component": "div", "props": {"class": "text-body-2"}, "text": "暂无数据"})
        return {
            "component": "VCard",
            "props": {"variant": "outlined", "class": "mb-4"},
            "content": [
                {"component": "VCardTitle", "text": title},
                *([{
                    "component": "VCardSubtitle",
                    "props": {"class": "px-4 pb-2"},
                    "text": subtitle,
                }] if subtitle else []),
                {
                    "component": "VCardText",
                    "props": {"style": "max-height:620px;overflow-y:auto;"},
                    "content": [{"component": "VList", "props": {"lines": "three"}, "content": rows}],
                },
            ],
        }

    @staticmethod
    def __chip(text: str, color: str, url: str = "") -> dict:
        """生成可点击状态标签。"""
        props = {
            "size": "small",
            "class": "ma-1",
            "variant": "tonal",
            "color": color,
        }
        if url:
            props["href"] = url
            props["target"] = "_blank"
        return {"component": "VChip", "props": props, "text": text}

    @staticmethod
    def __site_status_color(status: str) -> str:
        """站点摘要状态颜色。"""
        if status == "ok":
            return "success"
        if status == "partial":
            return "warning"
        if status in ("no_credential", "unsupported", "no_content"):
            return "blue-grey"
        if status == "stopped":
            return "grey"
        return "error"

    @staticmethod
    def __empty_page(text: str) -> dict:
        """生成空状态卡片。"""
        return {
            "component": "VCard",
            "props": {"variant": "tonal"},
            "content": [
                {"component": "VCardTitle", "text": "未辅种检查器"},
                {
                    "component": "VCardText",
                    "content": [{"component": "div", "text": text}],
                },
            ],
        }

    def __send_notification(self, results: dict):
        """发送摘要通知，避免超长消息。"""
        stats = results.get("stats") or {}
        failed_sites = [
            site for site in results.get("site_summary") or []
            if site.get("status") not in ("ok", "partial")
        ]
        text = (
            f"本地内容：{stats.get('unique_total', 0)}\n"
            f"目标站点：{stats.get('target_site_total', 0)}\n"
            f"可查询站点：{stats.get('queryable_site_total', 0)}\n"
            f"可辅种内容：{stats.get('crossseed_content_total', 0)}\n"
            f"可发种内容：{stats.get('upload_content_total', 0)}\n"
            f"缺失内容：{stats.get('missing_content_total', 0)}\n"
            f"查询未知：{stats.get('unknown_content_total', 0)}\n"
            f"已全覆盖：{stats.get('covered_content_total', 0)}\n"
            f"站点覆盖率：{stats.get('coverage_rate', 0)}%\n"
            f"异常站点：{len(failed_sites)}"
        )
        if stats.get("auto_crossseed_enabled"):
            text += (
                "\n自动辅种："
                f"新增 {stats.get('auto_crossseed_added', 0)} · "
                f"待校验 {stats.get('auto_crossseed_verifying', 0)} · "
                f"已做种 {stats.get('auto_crossseed_seeding', 0)} · "
                f"失败 {stats.get('auto_crossseed_failed', 0)} · "
                f"跳过 {stats.get('auto_crossseed_skipped', 0)}"
            )
        if failed_sites:
            text += "\n" + "、".join(str(site.get("site_name")) for site in failed_sites[:8])
        logger.info("准备发送未辅种检查通知")
        self.post_message(
            mtype=NotificationType.Plugin,
            title="【未辅种检查器】",
            text=text,
        )

    def __get_services(self) -> Dict[str, Any]:
        """读取所选下载器服务。"""
        try:
            from app.sdk.services import DownloaderHelper
            helper = DownloaderHelper()
            services = helper.get_services(name_filters=self._downloaders)
            logger.info(
                f"下载器服务发现：选择={self._downloaders}, "
                f"匹配={[(name, getattr(info, 'type', None)) for name, info in services.items()]}"
            )
            return services or {}
        except Exception as err:
            logger.error(f"读取下载器服务失败：{err}")
            return {}

    @staticmethod
    def __get_downloader_service(name: str) -> Any:
        """单独读取未参与扫描的辅种下载器服务。"""
        try:
            from app.sdk.services import DownloaderHelper
            services = DownloaderHelper().get_services(name_filters=[name])
            return (services or {}).get(name)
        except Exception as err:
            logger.error(f"读取辅种下载器 {name} 失败：{err}")
            return None

    def __select_target_sites(self, active_sites: List[Any]) -> List[Any]:
        """按配置选择目标站点，留空时使用全部启用站点。"""
        if not self._sites or ALL_SITES_OPTION_VALUE in self._sites:
            return list(active_sites or [])
        selected = set(self._sites)
        return [site for site in (active_sites or []) if int(site.id) in selected]

    @staticmethod
    def __active_sites() -> List[Any]:
        """读取 MoviePilot 启用站点。"""
        try:
            return list(SiteOper().list_active() or [])
        except Exception as err:
            logger.error(f"读取站点列表失败：{err}")
            return []

    def __build_downloader_options(self) -> List[dict]:
        """构建下载器下拉选项。"""
        try:
            from app.sdk.services import DownloaderHelper
            configs = DownloaderHelper().get_configs()
            return [{"title": name, "value": name} for name in (configs or {}).keys()]
        except Exception as err:
            logger.debug(f"获取下载器列表失败：{err}")
            return []

    def __build_site_options(self, active_sites: List[Any]) -> List[dict]:
        """构建目标站点下拉选项。"""
        result = [{"title": ALL_SITES_OPTION_TITLE, "value": ALL_SITES_OPTION_VALUE}]
        for site in active_sites or []:
            domain = str(getattr(site, "domain", "") or "")
            title = f"{site.name} ({domain})" if domain else str(site.name)
            result.append({"title": title, "value": int(site.id)})
        return result

    def __update_config(self):
        """持久化当前配置。"""
        self.update_config({
            "enabled": self._enabled,
            "notify": self._notify,
            "run_once": False,
            "downloaders": self._downloaders,
            "sites": self._sites,
            "torrentpaths": self._torrentpaths,
            "min_size": self._min_size,
            "cron": self._cron,
            "query_gap": self._query_gap,
            "auto_crossseed": self._auto_crossseed,
            "crossseed_tag": self._crossseed_tag,
            "crossseed_downloader": self._crossseed_downloader,
        })

    def __get_results(self) -> Dict[str, Any]:
        """读取最近一次检查结果。"""
        results = self.get_data("results") or {}
        return results if isinstance(results, dict) else {}

    @staticmethod
    def __switch_col(model: str, label: str, md: int, hint: str = "") -> dict:
        """生成开关列。"""
        props = {"model": model, "label": label}
        if hint:
            props["hint"] = hint
        return {
            "component": "VCol",
            "props": {"cols": 12, "md": md},
            "content": [{"component": "VSwitch", "props": props}],
        }

    @staticmethod
    def __format_size(size_bytes: int) -> str:
        """格式化文件大小。"""
        if size_bytes <= 0:
            return "0 B"
        units = ["B", "KB", "MB", "GB", "TB"]
        size = float(size_bytes)
        for unit in units:
            if size < 1024:
                return f"{size:.2f} {unit}"
            size /= 1024
        return f"{size:.2f} PB"

    @staticmethod
    def __info_col(label: str, value: Any) -> dict:
        """生成统计列。"""
        return {
            "component": "VCol",
            "props": {"cols": 6, "md": 3},
            "content": [
                {
                    "component": "div",
                    "props": {"class": "text-caption text-medium-emphasis"},
                    "text": label,
                },
                {
                    "component": "div",
                    "props": {"class": "text-h6"},
                    "text": str(value if value not in [None, ""] else "-"),
                },
            ],
        }
