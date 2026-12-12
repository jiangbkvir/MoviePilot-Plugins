import json
import random
import re
import threading
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from html import unescape
from typing import Any, Dict, List, Optional, Tuple

import requests
import urllib3
from apscheduler.triggers.cron import CronTrigger
from urllib3.exceptions import InsecureRequestWarning

from app.db.oper.site import SiteOper
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase
from app.schemas import NotificationType
from app.schemas.types import EventType

urllib3.disable_warnings(InsecureRequestWarning)


class TangLottery(_PluginBase):
    plugin_name = "不可躺自动抽奖助手"
    plugin_desc = "按每日目标或服务端剩余次数自动拆解并执行不可躺抽奖。"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "3.1.2"
    plugin_author = "jiangbkvir,bfjy"
    author_url = "https://github.com/jiangbkvir/MoviePilot-Plugins"
    plugin_config_prefix = "tanglottery_"
    plugin_order = 30
    auth_level = 1

    SPIN_URL = "https://www.tangpt.top/web/omnibot/lottery/draw"
    STATS_URL = "https://www.tangpt.top/web/omnibot/lottery/stats"
    REFERER = "https://www.tangpt.top/omnibot_lottery.php"
    SITE_DOMAIN = "www.tangpt.top"
    MAX_HISTORY = 30
    MAX_BATCH_COUNT = 100
    REQUEST_RETRY_DELAYS = [30, 60, 120, 180, 300]
    DRAW_TIMEOUT = 60
    PAGE_TIMEOUT = 45
    STATS_TIMEOUT = 90
    RECONCILE_DELAYS = [15, 30]
    MAX_AUTH_FAILURES = 3
    MAX_RATE_LIMIT_RETRIES = 5

    _enabled = False
    _target_count = 100
    _auto_max = False
    _cron = "10 2 * * *"
    _notify = True
    _run_once = False
    _lock = threading.Lock()
    _stop_event = threading.Event()

    def init_plugin(self, config: dict = None):
        config = config or {}
        self._enabled = bool(config.get("enabled", False))
        self._target_count = self.__safe_int(config.get("target_count"), 100, min_value=1)
        self._auto_max = bool(config.get("auto_max", False))
        self._cron = (config.get("cron") or "10 2 * * *").strip()
        self._notify = bool(config.get("notify", True))
        self._run_once = bool(config.get("run_once", False))
        self._stop_event.clear()
        self.__recover_interrupted_task()
        logger.info(
            f"不可躺自动抽奖助手初始化完成：enabled={self._enabled}, "
            f"target_count={self._target_count}, auto_max={self._auto_max}, "
            f"cron={self._cron}, notify={self._notify}"
        )
        if self._run_once:
            self._run_once = False
            self.update_config({
                "enabled": self._enabled,
                "target_count": self._target_count,
                "auto_max": self._auto_max,
                "cron": self._cron,
                "notify": self._notify,
                "run_once": False
            })
            logger.info("收到配置页立即运行请求，后台启动抽奖任务")
            threading.Thread(target=self.run_lottery_task, daemon=True).start()

    def get_state(self) -> bool:
        return self._enabled

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        return [
            {
                "cmd": "/tang_lottery_run",
                "event": EventType.PluginAction,
                "desc": "立即执行不可躺抽奖",
                "category": "站点",
                "data": {
                    "action": "tang_lottery_run"
                }
            }
        ]

    def get_api(self) -> List[Dict[str, Any]]:
        return [
            {
                "path": "/run",
                "endpoint": self.run_once_api,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "立即执行不可躺抽奖",
                "description": "按当前插件配置立即执行一次不可躺抽奖任务。"
            }
        ]

    def get_service(self) -> List[Dict[str, Any]]:
        if not self._enabled or not self._cron:
            return []
        try:
            trigger = CronTrigger.from_crontab(self._cron)
        except ValueError:
            logger.warning("不可躺自动抽奖助手 Cron 配置无效，定时服务未注册")
            return []
        return [
            {
                "id": "TangLottery",
                "name": "不可躺自动抽奖",
                "trigger": trigger,
                "func": self.run_lottery_task,
                "kwargs": {}
            }
        ]

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        return [
            {
                "component": "VForm",
                "content": [
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {"model": "enabled", "label": "启用插件"}
                                    }
                                ]
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "auto_max",
                                            "label": "自动抽满",
                                            "hint": "开启后忽略每日目标，自动以服务端今日剩余次数为准"
                                        }
                                    }
                                ]
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {"model": "notify", "label": "发送通知"}
                                    }
                                ]
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "run_once",
                                            "label": "立即运行一次",
                                            "hint": "保存配置后执行，并自动关闭"
                                        }
                                    }
                                ]
                            }
                        ]
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "target_count",
                                            "label": "每日目标总次数",
                                            "type": "number",
                                            "min": 1,
                                            "hint": "关闭自动抽满时生效；单次接口最多 100 次，大于 100 会自动拆分"
                                        }
                                    }
                                ]
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VCronField",
                                        "props": {
                                            "model": "cron",
                                            "label": "执行周期",
                                            "placeholder": "5位 Cron 表达式，例如 10 2 * * *"
                                        }
                                    }
                                ]
                            }
                        ]
                    }
                ]
            }
        ], {
            "enabled": self._enabled,
            "target_count": self._target_count,
            "auto_max": self._auto_max,
            "cron": self._cron,
            "notify": self._notify,
            "run_once": False
        }

    def get_page(self) -> List[dict]:
        records = self.__get_records()
        for record in records:
            record["status_text"] = record.get("status_text") or self.__status_text(record.get("status"))
        logger.info("详情页加载 不可躺抽奖信息，开始请求 不可躺抽奖页面")
        lottery_info = self.__fetch_lottery_info()
        self.__fill_lottery_info_from_records(lottery_info, records)
        today_summary, yesterday_summary = self.__build_recent_prize_summary(records)
        task_state = self.__get_task_state()
        task_text = self.__task_state_text(task_state)
        return [
            {
                "component": "VCard",
                "props": {"variant": "tonal", "class": "mb-4"},
                "content": [
                    {
                        "component": "VCardTitle",
                        "text": "我的抽奖信息"
                    },
                    {
                        "component": "VCardText",
                        "content": [
                            {
                                "component": "VRow",
                                "content": [
                                    self.__info_col("当前魔力", lottery_info.get("current_magic")),
                                    self.__info_col("单次消耗", lottery_info.get("cost_per_draw")),
                                    self.__info_col("服务器今日剩余", lottery_info.get("remaining_display")),
                                    self.__info_col("今日已抽", lottery_info.get("today_drawn")),
                                ]
                            },
                            {
                                "component": "VRow",
                                "content": [
                                    self.__info_col("本次完成", task_state.get("completed_count", "-")),
                                    self.__info_col("本次目标", task_state.get("target_count", "-")),
                                    self.__info_col("已对账批次", task_state.get("reconciled_count", "-")),
                                    self.__info_col("最近状态", self.__status_text(task_state.get("status")) if task_state else "-"),
                                ]
                            },
                            {
                                "component": "div",
                                "props": {"class": "text-caption text-medium-emphasis mt-2"},
                                "text": lottery_info.get("message") or f"最近同步时间：{lottery_info.get('updated_at')}"
                            },
                            {
                                "component": "div",
                                "props": {"class": "text-body-2 mt-2"},
                                "text": task_text
                            }
                        ]
                    }
                ]
            },
            {
                "component": "VDataTable",
                "props": {
                    "headers": [
                        {"title": "日期", "key": "date"},
                        {"title": "目标", "key": "target_count"},
                        {"title": "完成", "key": "completed_count"},
                        {"title": "批次数", "key": "batch_requests"},
                        {"title": "总消耗", "key": "total_cost"},
                        {"title": "魔力值", "key": "bonus"},
                        {"title": "折算魔力", "key": "compensated_bonus"},
                        {"title": "剩余魔力", "key": "user_bonus_after"},
                        {"title": "服务器剩余", "key": "server_remaining"},
                        {"title": "流量", "key": "traffic_text"},
                        {"title": "其他奖励", "key": "other_text"},
                        {"title": "状态", "key": "status_text"},
                        {"title": "消息", "key": "message"}
                    ],
                    "items": records,
                    "items-per-page": 10,
                    "hide-default-footer": True,
                    "density": "compact"
                }
            },
            {
                "component": "VDivider",
                "props": {"class": "my-4"}
            },
            {
                "component": "div",
                "props": {"class": "text-h6 mb-3"},
                "text": "奖品名称汇总"
            },
            {
                "component": "VRow",
                "content": [
                    {
                        "component": "VCol",
                        "props": {"cols": 12, "md": 6},
                        "content": [
                            {
                                "component": "VCard",
                                "props": {"variant": "tonal", "class": "h-100"},
                                "content": [
                                    {
                                        "component": "VCardTitle",
                                        "text": "今日汇总"
                                    },
                                    {
                                        "component": "VCardText",
                                        "content": [
                                            self.__summary_chart("今日奖品分布", today_summary),
                                            {
                                                "component": "VRow",
                                                "props": {"dense": True},
                                                "content": self.__summary_grid(today_summary)
                                            }
                                        ]
                                    }
                                ]
                            }
                        ]
                    },
                    {
                        "component": "VCol",
                        "props": {"cols": 12, "md": 6},
                        "content": [
                            {
                                "component": "VCard",
                                "props": {"variant": "tonal", "class": "h-100"},
                                "content": [
                                    {
                                        "component": "VCardTitle",
                                        "text": "昨日汇总"
                                    },
                                    {
                                        "component": "VCardText",
                                        "content": [
                                            self.__summary_chart("昨日奖品分布", yesterday_summary),
                                            {
                                                "component": "VRow",
                                                "props": {"dense": True},
                                                "content": self.__summary_grid(yesterday_summary)
                                            }
                                        ]
                                    }
                                ]
                            }
                        ]
                    }
                ]
            }
        ]

    def stop_service(self):
        self._stop_event.set()
        self._enabled = False
        logger.info("不可躺自动抽奖助手已停止，等待中的任务将尽快退出")

    def run_once_api(self) -> Dict[str, Any]:
        if self._lock.locked():
            logger.warning("立即执行请求被忽略：已有抽奖任务正在执行")
            return {"success": False, "message": "已有抽奖任务正在执行"}
        logger.info("收到 API 立即执行请求，后台启动抽奖任务")
        threading.Thread(target=self.run_lottery_task, daemon=True).start()
        return {"success": True, "message": "任务已开始，完成后会写入历史记录并按配置发送通知"}

    @eventmanager.register(EventType.PluginAction)
    def run_once_command(self, event: Event = None):
        event_data = event.event_data if event else {}
        if not event_data or event_data.get("action") != "tang_lottery_run":
            return
        channel = event_data.get("channel")
        userid = event_data.get("user")
        if self._lock.locked():
            logger.warning("TG 命令立即执行请求被忽略：已有抽奖任务正在执行")
            self.post_message(
                channel=channel,
                userid=userid,
                mtype=NotificationType.Plugin,
                title="【不可躺自动抽奖助手】",
                text="已有抽奖任务正在执行，请等待当前任务结束。"
            )
            return
        logger.info("收到 TG 命令立即执行请求，后台启动抽奖任务")
        threading.Thread(target=self.run_lottery_task, daemon=True).start()
        self.post_message(
            channel=channel,
            userid=userid,
            mtype=NotificationType.Plugin,
            title="【不可躺自动抽奖助手】",
            text="任务已开始，完成后会写入历史记录并按配置发送通知。"
        )

    @staticmethod
    def __info_col(label: str, value: Any) -> Dict[str, Any]:
        return {
            "component": "VCol",
            "props": {"cols": 6, "md": 3},
            "content": [
                {
                    "component": "div",
                    "props": {"class": "text-caption text-medium-emphasis"},
                    "text": label
                },
                {
                    "component": "div",
                    "props": {"class": "text-h6"},
                    "text": str(value) if value not in [None, ""] else "-"
                }
            ]
        }

    def run_lottery_task(self) -> Dict[str, Any]:
        if not self._lock.acquire(blocking=False):
            logger.warning("抽奖任务启动失败：已有任务正在执行")
            return {"status": "running", "message": "已有抽奖任务正在执行"}
        self._stop_event.clear()
        try:
            cookie = (self.__get_site_cookie() or "").strip()
            if not self.__has_cookie(cookie):
                logger.warning("抽奖任务终止：缺少包含 c_secure_pass 的 不可躺 Cookie")
                result = self.__new_result(
                    status="config_error",
                    message="未配置包含 c_secure_pass 的 不可躺 Cookie"
                )
                result["target_count"] = self.__safe_int(
                    self._target_count, 100, min_value=1
                )
                result["original_target_count"] = result["target_count"]
                self.__finish_task(result)
                return result

            original_target_count = self.__safe_int(self._target_count, 100, min_value=1)
            logger.info("抽奖任务开始：执行认证预检和页面基线读取")
            preflight = self.__preflight(cookie)
            error_kind = preflight.get("error_kind")
            if error_kind:
                logger.warning(
                    f"抽奖任务预检失败：kind={error_kind}，message={preflight.get('message')}"
                )
                result = self.__new_result(
                    status=error_kind,
                    message=preflight.get("message") or "抽奖任务预检失败",
                    target_count=original_target_count
                )
                result["user_bonus_after"] = preflight.get("current_magic") or "-"
                result["server_remaining"] = preflight.get("remaining_display") or "-"
                self.__finish_task(result)
                return result

            available_count = preflight.get("remaining_count")
            if available_count is None:
                result = self.__new_result(
                    status="preflight_failed",
                    message="认证预检通过，但未能从抽奖页面读取今日剩余次数",
                    target_count=original_target_count
                )
                self.__finish_task(result)
                return result

            server_batch_max = self.__safe_int(
                preflight.get("max_batch_count"),
                self.MAX_BATCH_COUNT,
                min_value=1,
                max_value=self.MAX_BATCH_COUNT
            )
            if self._auto_max:
                target_count = int(available_count)
            else:
                target_count = min(original_target_count, int(available_count))
            if target_count <= 0:
                logger.info("抽奖任务结束：服务器显示今日剩余次数为 0")
                result = self.__new_result(
                    status="quota_exhausted",
                    message="服务器显示今日剩余抽奖次数为 0"
                )
                result["original_target_count"] = original_target_count
                result["server_remaining"] = 0
                result["user_bonus_after"] = preflight.get("current_magic") or "-"
                self.__finish_task(result)
                return result

            planned_counts = self.__build_plan(target_count, server_batch_max)
            cost_per_draw = self.__safe_int(
                preflight.get("cost_per_draw_value"), 0, min_value=0
            )
            logger.info(
                f"抽奖任务计划：原始目标={original_target_count}，服务器剩余={available_count}，"
                f"自动抽满={self._auto_max}，本次目标={target_count}，"
                f"服务端单批上限={server_batch_max}，批次数={len(planned_counts)}，"
                f"拆分计划={planned_counts}，单次消耗={cost_per_draw}"
            )
            adjust_message = ""
            if self._auto_max:
                adjust_message = (
                    f"自动抽满已开启：服务器今日剩余 {available_count} 次，"
                    f"本次目标 {target_count} 次。"
                )
            elif target_count < original_target_count:
                adjust_message = (
                    f"服务器今日仅剩 {available_count} 次，目标已从 "
                    f"{original_target_count} 次缩减为 {target_count} 次。"
                )
            result = self.__new_result(
                target_count=target_count,
                planned_batches=len(planned_counts)
            )
            result["original_target_count"] = original_target_count
            result["server_remaining"] = available_count
            result["auto_max"] = self._auto_max
            result["server_batch_max"] = server_batch_max
            result["user_bonus_after"] = preflight.get("current_magic") or "-"
            result["message"] = adjust_message or "认证预检完成，开始执行抽奖"

            task_state = {
                "task_id": result["task_id"],
                "status": "running",
                "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "target_count": target_count,
                "original_target_count": original_target_count,
                "auto_max": self._auto_max,
                "server_batch_max": server_batch_max,
                "planned_counts": list(planned_counts),
                "plan_index": 0,
                "baseline_remaining": available_count,
                "baseline_magic": preflight.get("current_magic_value"),
                "pending_count": 0,
                "completed_count": 0,
                "batch_requests": 0,
                "reconciled_count": 0
            }
            self.__save_task_state(task_state)

            consecutive_auth_errors = 0
            rate_limit_attempts = 0
            uncertain_attempts = 0
            plan_index = 0
            remaining_count = int(available_count)
            current_magic = preflight.get("current_magic_value")

            while True:
                if self._stop_event.is_set():
                    result["status"] = "interrupted"
                    result["message"] = "任务已被停止，当前批次未继续执行"
                    task_state["status"] = "interrupted"
                    break

                if result.get("completed_count", 0) >= target_count:
                    break
                if remaining_count is not None and remaining_count <= 0:
                    result["status"] = "quota_exhausted"
                    result["message"] = "服务器今日剩余抽奖次数已用完"
                    task_state["status"] = "quota_exhausted"
                    break

                count = min(
                    server_batch_max,
                    target_count - result.get("completed_count", 0)
                )
                if remaining_count is not None:
                    count = min(count, remaining_count)
                if count <= 0:
                    result["status"] = "quota_exhausted"
                    result["message"] = "服务器今日剩余抽奖次数已用完"
                    task_state["status"] = "quota_exhausted"
                    break
                if plan_index < len(planned_counts):
                    planned_counts[plan_index] = count
                else:
                    planned_counts.append(count)
                before_remaining = remaining_count
                before_magic = current_magic
                task_state.update({
                    "plan_index": plan_index,
                    "pending_count": count,
                    "completed_count": result.get("completed_count", 0),
                    "batch_requests": result.get("batch_requests", 0),
                    "reconciled_count": result.get("reconciled_count", 0),
                    "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                })
                self.__save_task_state(task_state)

                spin = self.__post_spin(count=count, cookie=cookie)
                error_kind = spin.get("kind")
                message = str(spin.get("message") or "")

                if error_kind is None:
                    data = spin.get("data") or {}
                    draw_count = self.__safe_int(
                        data.get("draw_count"), len(data.get("results") or []), min_value=0
                    )
                    self.__merge_response(result, data, count)
                    if draw_count <= 0:
                        logger.warning(
                            f"抽奖接口返回成功但未产生有效抽奖次数：请求 count={count}"
                        )
                        result["status"] = "protocol_failed"
                        result["message"] = "抽奖接口返回成功，但未返回有效抽奖次数"
                        task_state["status"] = "protocol_failed"
                        break
                    if remaining_count is not None:
                        remaining_count = max(remaining_count - max(draw_count, 0), 0)
                    if data.get("user_bonus_after") is not None:
                        current_magic = self.__safe_float(data.get("user_bonus_after"), 0)
                    result["server_remaining"] = remaining_count
                    plan_index += 1
                    consecutive_auth_errors = 0
                    rate_limit_attempts = 0
                    uncertain_attempts = 0
                    result["message"] = (
                        f"抽奖进行中：已完成 {result.get('completed_count')} / "
                        f"{result.get('target_count')} 次"
                    )
                    task_state.update({
                        "plan_index": plan_index,
                        "pending_count": 0,
                        "completed_count": result.get("completed_count", 0),
                        "batch_requests": result.get("batch_requests", 0),
                        "reconciled_count": result.get("reconciled_count", 0),
                        "planned_counts": list(planned_counts),
                        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    })
                    self.__save_progress(result)
                    self.__save_task_state(task_state)
                    if (
                        result.get("completed_count", 0) < target_count
                        and (remaining_count is None or remaining_count > 0)
                    ):
                        if not self.__sleep_between_requests():
                            result["status"] = "interrupted"
                            result["message"] = "任务已被停止，剩余批次未执行"
                            task_state["status"] = "interrupted"
                            break
                    continue

                if error_kind == "quota_exhausted":
                    remaining_hint = self.__extract_remaining_from_message(message)
                    if remaining_hint is not None:
                        remaining_count = remaining_hint
                        result["server_remaining"] = remaining_hint
                    if remaining_hint and 0 < remaining_hint < count:
                        planned_counts[plan_index] = remaining_hint
                        task_state["planned_counts"] = list(planned_counts)
                        task_state["pending_count"] = remaining_hint
                        self.__save_task_state(task_state)
                        result["message"] = (
                            f"接口提示剩余 {remaining_hint} 次，当前批次已缩减为 "
                            f"{remaining_hint} 次"
                        )
                        logger.warning(
                            f"抽奖额度不足但仍有剩余次数，调整当前请求：原 count={count}，"
                            f"剩余可抽={remaining_hint}"
                        )
                        continue
                    logger.warning(f"抽奖额度不足，任务停止：{message}")
                    result["status"] = "quota_exhausted"
                    result["message"] = message or "今日抽奖次数已用完"
                    task_state["status"] = "quota_exhausted"
                    break

                if error_kind == "insufficient_bonus":
                    logger.warning(f"抽奖任务停止：魔力值不足，{message}")
                    result["status"] = "insufficient_bonus"
                    result["message"] = message or "魔力值不足"
                    task_state["status"] = "insufficient_bonus"
                    break

                if error_kind == "auth_failed":
                    consecutive_auth_errors += 1
                    result["message"] = message
                    logger.warning(
                        f"抽奖请求出现明确认证失败：连续次数={consecutive_auth_errors}，"
                        f"message={message}"
                    )
                    if consecutive_auth_errors >= self.MAX_AUTH_FAILURES:
                        result["status"] = "auth_failed"
                        result["message"] = (
                            f"连续 {self.MAX_AUTH_FAILURES} 次明确认证失败，任务已熔断"
                        )
                        task_state["status"] = "auth_failed"
                        logger.warning("抽奖任务因连续明确认证失败熔断")
                        break
                    if not self.__wait(30):
                        result["status"] = "interrupted"
                        result["message"] = "任务已被停止，认证重试已取消"
                        task_state["status"] = "interrupted"
                        break
                    continue

                if error_kind in {"permission_denied", "blocked", "protocol_failed"}:
                    logger.warning(f"抽奖任务停止：kind={error_kind}，message={message}")
                    result["status"] = error_kind
                    result["message"] = message or self.__status_text(error_kind)
                    task_state["status"] = error_kind
                    break

                if error_kind == "rate_limited":
                    consecutive_auth_errors = 0
                    rate_limit_attempts += 1
                    if rate_limit_attempts >= self.MAX_RATE_LIMIT_RETRIES:
                        result["status"] = "rate_limited"
                        result["message"] = (
                            f"连续 {self.MAX_RATE_LIMIT_RETRIES} 次限流，任务已停止"
                        )
                        task_state["status"] = "rate_limited"
                        break
                    retry_after = spin.get("retry_after")
                    delay = self.__safe_int(
                        retry_after,
                        self.__request_retry_delay(rate_limit_attempts),
                        min_value=1
                    )
                    result["message"] = f"请求被限流，{delay} 秒后重试"
                    logger.warning(
                        f"抽奖请求被限流：第 {rate_limit_attempts} 次，等待 {delay} 秒，"
                        f"Retry-After={retry_after}"
                    )
                    if not self.__wait(delay):
                        result["status"] = "interrupted"
                        result["message"] = "任务已被停止，限流重试已取消"
                        task_state["status"] = "interrupted"
                        break
                    continue

                if error_kind == "result_unknown":
                    consecutive_auth_errors = 0
                    uncertain_attempts += 1
                    result["message"] = message
                    logger.warning(
                        f"抽奖请求结果不确定：第 {uncertain_attempts} 次，count={count}，"
                        f"message={message}，开始回查页面进行对账"
                    )
                    reconcile_state, reconciled_info = self.__reconcile_batch(
                        count=count,
                        before_remaining=before_remaining,
                        before_magic=before_magic,
                        cookie=cookie
                    )
                    if reconcile_state == "stopped":
                        result["status"] = "interrupted"
                        result["message"] = "任务已被停止，结果对账已取消"
                        task_state["status"] = "interrupted"
                        break
                    if reconcile_state == "changed":
                        result["completed_count"] += count
                        result["batch_requests"] += 1
                        result["reconciled_count"] += 1
                        if cost_per_draw:
                            result["total_cost"] = self.__normalize_number(
                                self.__safe_float(result.get("total_cost"), 0)
                                + cost_per_draw * count
                            )
                        new_remaining = reconciled_info.get("remaining_count")
                        new_magic = reconciled_info.get("current_magic_value")
                        if new_remaining is not None:
                            remaining_count = int(new_remaining)
                        if new_magic is not None:
                            current_magic = new_magic
                            result["user_bonus_after"] = self.__normalize_number(new_magic)
                        result["server_remaining"] = remaining_count
                        result["detail_texts"].append(
                            f"批次 count={count} 请求结果不确定，页面剩余次数/魔力已变化，"
                            "按已执行进行对账，本批奖品明细未知。"
                        )
                        result["message"] = (
                            f"批次结果不确定但页面已变化，按已执行对账；"
                            f"已完成 {result.get('completed_count')} / "
                            f"{result.get('target_count')} 次"
                        )
                        plan_index += 1
                        uncertain_attempts = 0
                        task_state.update({
                            "plan_index": plan_index,
                            "pending_count": 0,
                            "completed_count": result.get("completed_count", 0),
                            "batch_requests": result.get("batch_requests", 0),
                            "reconciled_count": result.get("reconciled_count", 0),
                            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        })
                        self.__save_progress(result)
                        self.__save_task_state(task_state)
                        logger.warning(
                            f"超时批次对账成功：count={count}，new_remaining={new_remaining}，"
                            f"new_magic={new_magic}"
                        )
                        if (
                            result.get("completed_count", 0) < target_count
                            and (remaining_count is None or remaining_count > 0)
                        ):
                            if not self.__sleep_between_requests():
                                result["status"] = "interrupted"
                                result["message"] = "任务已被停止，剩余批次未执行"
                                task_state["status"] = "interrupted"
                                break
                        continue
                    if uncertain_attempts <= 1:
                        result["message"] = (
                            f"本批结果不确定，页面回查未发现变化，将重试一次：{message}"
                        )
                        logger.warning(f"超时批次两次回查均无变化，准备重试一次：count={count}")
                        task_state["pending_attempts"] = uncertain_attempts
                        self.__save_task_state(task_state)
                        continue
                    logger.error(
                        f"超时批次重试后仍无法确认，停止任务以避免重复扣除魔力：count={count}"
                    )
                    result["status"] = "result_unknown"
                    result["message"] = (
                        "本批请求两次结果均无法确认，已停止以避免重复扣除魔力，请到站点核对"
                    )
                    task_state["status"] = "result_unknown"
                    break

                logger.error(
                    f"抽奖任务遇到未处理错误类型：kind={error_kind}，message={message}"
                )
                result["status"] = "failed"
                result["message"] = message or "抽奖任务遇到未知错误"
                task_state["status"] = "failed"
                break

            if result["status"] == "running":
                if result.get("completed_count", 0) >= target_count:
                    result["status"] = "completed"
                    result["message"] = "抽奖任务完成"
                elif remaining_count is not None and remaining_count <= 0:
                    result["status"] = "quota_exhausted"
                    result["message"] = "服务器今日剩余抽奖次数已用完"
                else:
                    result["status"] = "interrupted"
                    result["message"] = "抽奖任务提前结束"
            task_state.update({
                "status": result.get("status"),
                "plan_index": plan_index,
                "pending_count": 0,
                "completed_count": result.get("completed_count", 0),
                "batch_requests": result.get("batch_requests", 0),
                "reconciled_count": result.get("reconciled_count", 0),
                "planned_counts": list(planned_counts),
                "auto_max": self._auto_max,
                "server_batch_max": server_batch_max,
                "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            })
            self.__save_task_state(task_state)
            self.__finish_task(result)
            logger.info(
                f"抽奖任务结束：状态={result.get('status_text')}，目标={result.get('target_count')}，"
                f"完成={result.get('completed_count')}，批次数={result.get('batch_requests')}，"
                f"对账批次={result.get('reconciled_count')}，总消耗={result.get('total_cost')}，"
                f"服务器剩余={result.get('server_remaining')}"
            )
            return result
        finally:
            self._lock.release()

    def __post_spin(self, count: int, cookie: str) -> Dict[str, Any]:
        headers = {
            "accept": "application/json, text/javascript, */*; q=0.01",
            "accept-language": "zh-CN,zh;q=0.9",
            "cache-control": "no-cache",
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "origin": "https://www.tangpt.top",
            "pragma": "no-cache",
            "referer": self.REFERER,
            "sec-ch-ua": "\"Google Chrome\";v=\"147\", \"Not.A/Brand\";v=\"8\", \"Chromium\";v=\"147\"",
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": "\"macOS\"",
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
            "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36",
            "x-requested-with": "XMLHttpRequest"
        }
        logger.info(f"准备请求 不可躺抽奖接口：count={count}，url={self.SPIN_URL}")
        try:
            response = requests.post(
                self.SPIN_URL,
                headers=headers,
                cookies=self.__cookie_to_dict(cookie),
                data={"count": str(count)},
                timeout=self.DRAW_TIMEOUT,
                verify=False,
                allow_redirects=False
            )
        except requests.RequestException as err:
            logger.error(f"不可躺抽奖接口请求异常：count={count}，错误={err}")
            return {
                "kind": "result_unknown",
                "message": f"请求异常，结果无法确认：{err}"
            }

        text = response.text or ""
        status_code = response.status_code
        logger.info(
            f"不可躺抽奖接口 HTTP 响应：count={count}，"
            f"status_code={status_code}，content_type={response.headers.get('content-type')}"
        )

        if status_code in {301, 302, 303, 307, 308}:
            location = response.headers.get("location") or ""
            if self.__is_login_redirect(location) or self.__is_auth_message(text):
                logger.warning(
                    f"不可躺抽奖接口跳转到登录页：count={count}，location={location}"
                )
                return {"kind": "auth_failed", "message": "接口跳转到登录页，Cookie 已失效"}
            return {
                "kind": "protocol_failed",
                "message": f"接口返回异常跳转：HTTP {status_code}，location={location}"
            }

        if status_code == 401:
            logger.warning(
                f"不可躺抽奖接口未认证：count={count}，响应={self.__to_log_text(text)}"
            )
            return {"kind": "auth_failed", "message": "接口返回 HTTP 401，Cookie 已失效"}

        if status_code == 403:
            kind = self.__classify_text_failure(text, status_code=status_code)
            logger.warning(
                f"不可躺抽奖接口 HTTP 403：count={count}，kind={kind}，"
                f"响应={self.__to_log_text(text)}"
            )
            return {"kind": kind, "message": self.__failure_message(kind, status_code)}

        if status_code == 429:
            retry_after = self.__parse_retry_after(response.headers.get("retry-after"))
            logger.warning(f"不可躺抽奖接口被限流：count={count}，Retry-After={retry_after}")
            return {
                "kind": "rate_limited",
                "message": "接口返回 HTTP 429，请求被限流",
                "retry_after": retry_after
            }

        if status_code >= 500:
            logger.warning(
                f"不可躺抽奖接口服务端错误：count={count}，HTTP {status_code}，"
                f"响应预览={self.__response_preview(text)}"
            )
            return {
                "kind": "result_unknown",
                "message": f"接口返回 HTTP {status_code}，结果无法确认"
            }

        try:
            data = response.json()
        except ValueError:
            logger.warning(
                f"不可躺抽奖接口返回非 JSON：count={count}，"
                f"HTTP={status_code}，headers={self.__to_log_text(dict(response.headers))}，"
                f"响应长度={len(text)}，响应预览={self.__response_preview(text)}"
            )
            kind = self.__classify_text_failure(text, status_code=status_code)
            return {
                "kind": kind,
                "message": self.__failure_message(kind, status_code)
            }

        logger.info(f"不可躺抽奖接口 JSON 响应：count={count}，data={self.__to_log_text(data)}")
        if not isinstance(data, dict):
            return {
                "kind": "protocol_failed",
                "message": "接口返回的 JSON 结构不是对象"
            }

        if status_code == 403:
            message = str(data.get("message") or data.get("msg") or text)
            kind = self.__classify_business_message(message, status_code=status_code)
            return {"kind": kind, "message": message, "data": data}

        ret_value = data.get("ret")
        if data.get("ok") is True or (
            status_code == 200 and ret_value is not None and str(ret_value) == "0"
        ):
            result_count = len(data.get("results") or [])
            logger.info(
                f"不可躺抽奖接口请求成功：count={count}，返回结果数量={result_count}，"
                f"draw_count={data.get('draw_count')}，total_cost={data.get('total_cost')}，"
                f"total_awarded_bonus={data.get('total_awarded_bonus')}，"
                f"total_compensated_bonus={data.get('total_compensated_bonus')}，"
                f"user_bonus_after={data.get('user_bonus_after')}"
            )
            return {"kind": None, "message": "", "data": data}

        message = str(
            data.get("message")
            or data.get("msg")
            or data.get("error")
            or "接口返回失败"
        )
        logger.warning(f"不可躺抽奖接口返回失败：count={count}，message={message}")
        kind = self.__classify_business_message(message, status_code=status_code)
        return {"kind": kind, "message": message, "data": data}

    @classmethod
    def __classify_business_message(cls, message: str, status_code: int = 0) -> str:
        text = message or ""
        lowered = text.lower()
        if (
            "最多可抽奖" in text
            or "次数不足" in text
            or "抽奖次数不足" in text
            or re.search(r"剩余\s*[\d,]+\s*次", text)
        ):
            return "quota_exhausted"
        if "魔力值不足" in text or "魔力不足" in text:
            return "insufficient_bonus"
        if cls.__is_auth_message(text):
            return "auth_failed"
        if cls.__is_permission_message(text):
            return "permission_denied"
        if cls.__is_blocked_message(text):
            return "blocked"
        if any(word in lowered for word in ["过于频繁", "too many requests", "rate limit"]):
            return "rate_limited"
        if status_code == 401:
            return "auth_failed"
        if status_code == 403:
            return "blocked"
        if status_code == 429:
            return "rate_limited"
        if status_code >= 500:
            return "result_unknown"
        return "protocol_failed"

    @classmethod
    def __classify_text_failure(cls, text: str, status_code: int = 0) -> str:
        if cls.__is_auth_message(text):
            return "auth_failed"
        if cls.__is_permission_message(text):
            return "permission_denied"
        if cls.__is_blocked_message(text):
            return "blocked"
        if status_code == 401:
            return "auth_failed"
        if status_code == 403:
            return "blocked"
        if status_code == 429:
            return "rate_limited"
        if status_code >= 500:
            return "result_unknown"
        return "protocol_failed"

    @classmethod
    def __failure_message(cls, kind: str, status_code: int) -> str:
        labels = {
            "auth_failed": "Cookie 已失效或未登录",
            "permission_denied": "账号权限不足",
            "blocked": "站点防护拦截",
            "rate_limited": "请求被限流",
            "result_unknown": "接口结果无法确认",
            "protocol_failed": "接口响应异常"
        }
        label = labels.get(kind, "接口响应异常")
        return f"{label}（HTTP {status_code}）" if status_code else label

    def __fetch_lottery_info(self, cookie: str = "") -> Dict[str, Any]:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        info = {
            "current_magic": "-",
            "current_magic_value": None,
            "cost_per_draw": "-",
            "cost_per_draw_value": None,
            "remaining_count": None,
            "max_batch_count": None,
            "remaining_display": "-",
            "today_drawn": "-",
            "updated_at": now,
            "message": "",
            "error_kind": None
        }
        cookie = (cookie or self.__get_site_cookie() or "").strip()
        if not self.__has_cookie(cookie):
            info["message"] = "缺少 不可躺 Cookie，无法读取抽奖信息"
            info["error_kind"] = "config_error"
            logger.warning("读取 不可躺抽奖页面失败：缺少包含 c_secure_pass 的 Cookie")
            return info

        headers = {
            "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
            "accept-language": "zh-CN,zh;q=0.9",
            "cache-control": "no-cache",
            "pragma": "no-cache",
            "priority": "u=0, i",
            "referer": "https://www.tangpt.top/",
            "sec-ch-ua": "\"Google Chrome\";v=\"147\", \"Not.A/Brand\";v=\"8\", \"Chromium\";v=\"147\"",
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": "\"macOS\"",
            "sec-fetch-dest": "document",
            "sec-fetch-mode": "navigate",
            "sec-fetch-site": "same-origin",
            "sec-fetch-user": "?1",
            "upgrade-insecure-requests": "1",
            "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
        }
        logger.info(f"准备请求 不可躺抽奖页面：url={self.REFERER}")
        try:
            response = requests.get(
                self.REFERER,
                headers=headers,
                cookies=self.__cookie_to_dict(cookie),
                timeout=self.PAGE_TIMEOUT,
                verify=False,
                allow_redirects=False
            )
        except requests.RequestException as err:
            info["message"] = f"读取抽奖页面失败：{err}"
            info["error_kind"] = "preflight_failed"
            logger.error(f"读取 不可躺抽奖页面请求异常：错误={err}")
            return info

        status_code = response.status_code
        logger.info(
            f"不可躺抽奖页面 HTTP 响应：status_code={status_code}，"
            f"content_type={response.headers.get('content-type')}"
        )

        if status_code in {301, 302, 303, 307, 308}:
            location = response.headers.get("location") or ""
            if self.__is_login_redirect(location) or self.__is_auth_message(response.text or ""):
                info["error_kind"] = "auth_failed"
                info["message"] = "抽奖页面跳转到登录页，Cookie 已失效"
            else:
                info["error_kind"] = "preflight_failed"
                info["message"] = f"抽奖页面返回异常跳转：HTTP {status_code}"
            logger.warning(f"读取 不可躺抽奖页面跳转：status_code={status_code}，location={location}")
            return info

        if status_code == 401:
            info["error_kind"] = "auth_failed"
            info["message"] = "读取抽奖页面返回 HTTP 401，Cookie 已失效"
            logger.warning("读取 不可躺抽奖页面未认证：HTTP 401")
            return info

        if status_code == 403:
            info["error_kind"] = self.__classify_text_failure(
                response.text or "", status_code=status_code
            )
            info["message"] = self.__failure_message(info["error_kind"], status_code)
            logger.warning(f"读取 不可躺抽奖页面权限错误：HTTP 403，kind={info['error_kind']}")
            return info

        if status_code == 429:
            info["error_kind"] = "rate_limited"
            info["message"] = "读取抽奖页面被限流：HTTP 429"
            logger.warning("读取 不可躺抽奖页面被限流：HTTP 429")
            return info

        if status_code >= 500:
            info["error_kind"] = "result_unknown"
            info["message"] = f"读取抽奖页面服务端错误：HTTP {status_code}"
            logger.warning(f"读取 不可躺抽奖页面服务端错误：HTTP {status_code}")
            return info

        if status_code != 200:
            info["error_kind"] = "preflight_failed"
            info["message"] = f"读取抽奖页面失败：HTTP {status_code}"
            logger.warning(
                f"读取 不可躺抽奖页面失败：HTTP {status_code}，"
                f"响应预览={self.__to_log_text(response.text or '')}"
            )
            return info

        plain_text = self.__html_to_text(response.text or "")
        if self.__is_auth_message(plain_text):
            info["error_kind"] = "auth_failed"
            info["message"] = "抽奖页面返回登录/权限提示，请检查 Cookie"
            logger.warning(
                f"读取 不可躺抽奖页面返回登录提示，页面文本预览={self.__to_log_text(plain_text)}"
            )
            return info
        if self.__is_blocked_message(plain_text):
            info["error_kind"] = "blocked"
            info["message"] = "抽奖页面返回站点防护或人机验证页面"
            logger.warning(
                f"读取 不可躺抽奖页面被防护拦截，页面文本预览={self.__to_log_text(plain_text)}"
            )
            return info

        state = self.__extract_lottery_state(response.text or "")
        info["current_magic"] = self.__extract_magic_balance(plain_text)
        info["current_magic_value"] = self.__parse_number(info["current_magic"])
        if state:
            state_remaining = self.__parse_number(state.get("dailyDrawRemaining"))
            if state_remaining is not None:
                info["remaining_count"] = max(int(state_remaining), 0)
            state_batch_max = self.__parse_number(state.get("maxDrawCount"))
            if state_batch_max is not None:
                info["max_batch_count"] = max(int(state_batch_max), 1)
            state_cost = self.__parse_number(state.get("costPerDraw"))
            if state_cost is not None:
                info["cost_per_draw_value"] = state_cost
                info["cost_per_draw"] = self.__format_number(state_cost)
        if info["cost_per_draw_value"] is None:
            info["cost_per_draw"] = self.__extract_number_near_label(plain_text, "单次消耗")
            info["cost_per_draw_value"] = self.__parse_number(info["cost_per_draw"])
        if info["remaining_count"] is None:
            info["remaining_count"] = self.__extract_remaining_count(plain_text)
        info["remaining_display"] = (
            str(info["remaining_count"]) if info["remaining_count"] is not None else "-"
        )
        info["today_drawn"] = self.__extract_today_drawn(plain_text)
        if info["remaining_count"] is None:
            info["error_kind"] = "preflight_failed"
            info["message"] = "抽奖页面已加载，但未解析到今日剩余次数"
            logger.warning(
                f"不可躺抽奖页面未解析到剩余次数，页面文本预览={self.__to_log_text(plain_text)}"
            )
            return info
        logger.info(f"不可躺抽奖页面解析结果：{self.__to_log_text(info)}")
        return info

    def __fill_lottery_info_from_records(self, info: Dict[str, Any], records: List[Dict[str, Any]]):
        if not records:
            return
        if info.get("current_magic_value") is None:
            for record in records:
                user_bonus_after = record.get("user_bonus_after")
                if user_bonus_after not in [None, "", "-"]:
                    info["current_magic"] = self.__format_number(user_bonus_after)
                    info["current_magic_value"] = self.__safe_float(user_bonus_after, 0)
                    logger.info(f"详情页当前魔力使用最近历史回填：{info['current_magic']}")
                    break

    @staticmethod
    def __cookie_to_dict(cookie: str) -> Dict[str, str]:
        cookies = {}
        for item in (cookie or "").split(";"):
            if "=" not in item:
                continue
            key, value = item.split("=", 1)
            key = key.strip()
            if key:
                cookies[key] = value.strip()
        return cookies

    @classmethod
    def __has_cookie(cls, cookie: str) -> bool:
        return bool(cls.__cookie_to_dict(cookie).get("c_secure_pass"))

    def __check_stats_auth(self, cookie: str) -> Optional[Tuple[str, str]]:
        headers = {
            "accept": "application/json, text/javascript, */*; q=0.01",
            "accept-language": "zh-CN,zh;q=0.9",
            "cache-control": "no-cache",
            "pragma": "no-cache",
            "referer": self.REFERER,
            "user-agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/147.0.0.0 Safari/537.36"
            ),
            "x-requested-with": "XMLHttpRequest"
        }
        logger.info(f"认证预检：请求 {self.STATS_URL}")
        try:
            response = requests.get(
                self.STATS_URL,
                headers=headers,
                cookies=self.__cookie_to_dict(cookie),
                timeout=self.STATS_TIMEOUT,
                verify=False,
                allow_redirects=False
            )
        except requests.RequestException as err:
            logger.warning(f"认证预检请求异常：{err}")
            return "preflight_failed", f"认证预检请求异常：{err}"

        status_code = response.status_code
        text = response.text or ""
        logger.info(
            f"认证预检 HTTP 响应：status_code={status_code}，"
            f"content_type={response.headers.get('content-type')}"
        )
        if status_code in {301, 302, 303, 307, 308}:
            location = response.headers.get("location") or ""
            if self.__is_login_redirect(location) or self.__is_auth_message(text):
                return "auth_failed", "认证预检跳转到登录页，Cookie 已失效"
            return "preflight_failed", f"认证预检返回异常跳转：HTTP {status_code}"
        if status_code == 401:
            return "auth_failed", "认证预检返回 HTTP 401，Cookie 已失效"
        if status_code == 403:
            kind = self.__classify_text_failure(text, status_code=status_code)
            return kind, self.__failure_message(kind, status_code)
        if status_code == 429:
            return "rate_limited", "认证预检被限流：HTTP 429"
        if status_code >= 500:
            return "preflight_failed", f"认证预检服务端错误：HTTP {status_code}"
        if status_code != 200:
            return "preflight_failed", f"认证预检失败：HTTP {status_code}"
        try:
            data = response.json()
        except ValueError:
            if self.__is_auth_message(text):
                return "auth_failed", "认证预检返回登录提示，Cookie 已失效"
            return "preflight_failed", "认证预检返回非 JSON 响应"
        if not isinstance(data, dict):
            return "preflight_failed", "认证预检响应结构异常"
        logger.info("认证预检通过")
        return None

    def __preflight(self, cookie: str) -> Dict[str, Any]:
        auth_error = self.__check_stats_auth(cookie)
        if auth_error:
            return {
                "error_kind": auth_error[0],
                "message": auth_error[1],
                "remaining_count": None,
                "remaining_display": "-",
                "current_magic": "-",
                "current_magic_value": None
            }
        info = self.__fetch_lottery_info(cookie)
        if info.get("error_kind") == "result_unknown":
            info["error_kind"] = "preflight_failed"
        return info

    def __reconcile_batch(
        self,
        count: int,
        before_remaining: Optional[int],
        before_magic: Optional[float],
        cookie: str = ""
    ) -> Tuple[str, Dict[str, Any]]:
        for delay in self.RECONCILE_DELAYS:
            logger.info(f"结果对账：等待 {delay} 秒后回查抽奖页面，count={count}")
            if not self.__wait(delay):
                return "stopped", {}
            info = self.__fetch_lottery_info(cookie)
            if info.get("error_kind"):
                logger.warning(
                    f"结果对账页面读取失败：kind={info.get('error_kind')}，"
                    f"message={info.get('message')}"
                )
                continue
            new_remaining = info.get("remaining_count")
            new_magic = info.get("current_magic_value")
            changed = False
            if (
                before_remaining is not None
                and new_remaining is not None
                and int(new_remaining) != int(before_remaining)
            ):
                changed = True
            if (
                before_magic is not None
                and new_magic is not None
                and abs(float(new_magic) - float(before_magic)) > 0.000001
            ):
                changed = True
            if changed:
                logger.warning(
                    f"结果对账发现页面变化：before_remaining={before_remaining}，"
                    f"new_remaining={new_remaining}，before_magic={before_magic}，"
                    f"new_magic={new_magic}"
                )
                return "changed", info
            logger.info(
                f"结果对账未发现变化：remaining={new_remaining}，magic={new_magic}"
            )
        return "unchanged", {}

    def __wait(self, seconds: float) -> bool:
        if seconds <= 0:
            return not self._stop_event.is_set()
        return not self._stop_event.wait(seconds)

    def __save_task_state(self, state: Dict[str, Any]):
        self.save_data("task_state", state)

    def __get_task_state(self) -> Dict[str, Any]:
        state = self.get_data("task_state") or {}
        return state if isinstance(state, dict) else {}

    def __recover_interrupted_task(self):
        state = self.__get_task_state()
        if state.get("status") != "running" or self._lock.locked():
            return
        task_id = state.get("task_id")
        records = self.__get_records()
        updated = False
        for record in records:
            if task_id and record.get("task_id") == task_id:
                record["status"] = "interrupted"
                record["status_text"] = self.__status_text("interrupted")
                record["message"] = "插件重载或宿主重启，任务已中断，请重新执行"
                updated = True
                break
        if updated:
            self.save_data("records", records)
        state["status"] = "interrupted"
        state["message"] = "插件重载或宿主重启，任务已中断"
        state["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.__save_task_state(state)
        logger.warning(f"检测到未完成任务，已标记为中断：task_id={task_id}")

    def __task_state_text(self, state: Dict[str, Any]) -> str:
        if not state:
            return "当前任务：无"
        return (
            f"当前任务：{self.__status_text(state.get('status'))}，"
            f"完成 {state.get('completed_count', 0)} / {state.get('target_count', 0)} 次，"
            f"批次 {state.get('batch_requests', 0)}，对账 {state.get('reconciled_count', 0)}，"
            f"更新于 {state.get('updated_at', '-')}"
        )

    @staticmethod
    def __parse_retry_after(value: Any) -> Optional[int]:
        if value in [None, ""]:
            return None
        try:
            seconds = int(str(value).strip())
            return seconds if seconds > 0 else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def __parse_number(value: Any) -> Optional[float]:
        if value in [None, "", "-"]:
            return None
        match = re.search(r"[-+]?\d+(?:\.\d+)?", str(value).replace(",", ""))
        if not match:
            return None
        number = float(match.group(0))
        return int(number) if number.is_integer() else number

    @staticmethod
    def __is_login_redirect(location: str) -> bool:
        return "login" in (location or "").lower()

    @classmethod
    def __is_auth_message(cls, message: str) -> bool:
        lowered = (message or "").lower()
        return any(word in lowered for word in [
            "unauthenticated",
            "unauthorized",
            "cookie失效",
            "cookie 已失效",
            "cookie已失效",
            "请先登录",
            "未登录",
            "登录后",
            "非法访问"
        ])

    @staticmethod
    def __is_permission_message(message: str) -> bool:
        lowered = (message or "").lower()
        return any(word in lowered for word in [
            "权限不足",
            "无权限",
            "没有权限",
            "forbidden",
            "access denied"
        ])

    @staticmethod
    def __is_blocked_message(message: str) -> bool:
        lowered = (message or "").lower()
        return any(word in lowered for word in [
            "cloudflare",
            "cf-chl",
            "challenge",
            "waf",
            "安全验证",
            "人机验证",
            "访问被拦截",
            "blocked"
        ])

    @classmethod
    def __build_plan(cls, target_count: int, batch_size: int = None) -> List[int]:
        target_count = max(int(target_count or 0), 1)
        batch_size = max(min(int(batch_size or cls.MAX_BATCH_COUNT), cls.MAX_BATCH_COUNT), 1)
        full_batches = target_count // batch_size
        remainder = target_count % batch_size
        plan = [batch_size] * full_batches
        if remainder:
            plan.append(remainder)
        return plan or [1]

    def __merge_response(self, task: Dict[str, Any], data: dict, request_count: int):
        task["batch_requests"] += 1
        results = data.get("results") or []
        draw_count = self.__safe_int(data.get("draw_count"), len(results), min_value=0)
        task["completed_count"] += draw_count
        task["total_cost"] += self.__safe_float(data.get("total_cost"), 0)
        task["bonus"] += self.__safe_float(data.get("total_awarded_bonus"), 0)
        task["compensated_bonus"] += self.__safe_float(data.get("total_compensated_bonus"), 0)
        if data.get("user_bonus_after") is not None:
            task["user_bonus_after"] = self.__normalize_number(data.get("user_bonus_after"))
        if data.get("summary_text"):
            task["summary_texts"].append(str(data.get("summary_text")))
        if data.get("detail_text"):
            task["detail_texts"].append(str(data.get("detail_text")))
        logger.info(
            f"开始合并抽奖接口结果：本次请求 count={request_count}，接口 draw_count={draw_count}，"
            f"返回结果数量={len(results)}，累计完成={task['completed_count']}，"
            f"本次消耗={data.get('total_cost')}，本次奖励魔力={data.get('total_awarded_bonus')}，"
            f"本次折算魔力={data.get('total_compensated_bonus')}，剩余魔力={data.get('user_bonus_after')}"
        )

        for index, item in enumerate(results, 1):
            prize_name = str(item.get("prize_name") or "未知奖品").strip() or "未知奖品"
            content = str(item.get("content") or "").strip()
            display_name = prize_name
            if content and content not in prize_name:
                display_name = f"{prize_name}：{content}"
            task["prize_summary"][prize_name] += 1
            logger.info(
                f"抽奖结果明细：本次第 {index} 条，奖品={prize_name}，"
                f"原始结果={self.__to_log_text(item)}"
            )
            if prize_name != "谢谢惠顾":
                task["winning_summary"][prize_name] += 1

            summary_entries = item.get("summary_entries") or []
            if any((entry.get("key") == "uploaded") for entry in summary_entries if isinstance(entry, dict)):
                traffic_gb = 0
                for entry in summary_entries:
                    if not isinstance(entry, dict) or entry.get("key") != "uploaded":
                        continue
                    traffic_gb += self.__traffic_to_gb(
                        self.__safe_float(entry.get("amount"), 0),
                        str(entry.get("unit") or ""),
                        content or prize_name
                    )
                task["traffic"] += traffic_gb
                logger.info(f"累计上传量奖励：本次={traffic_gb} GB，累计={task['traffic']} GB")
                continue

            marker = f"{prize_name} {content}".lower()
            if any(word in marker for word in ["上传", "流量", "upload", "traffic", "gb", "mb", "tb"]):
                value, unit = self.__extract_traffic_value(content or prize_name)
                if not value:
                    value = self.__safe_float(item.get("amount"), 0)
                traffic_gb = self.__traffic_to_gb(value, unit, content or prize_name)
                task["traffic"] += traffic_gb
                logger.info(f"累计流量奖励：本次={traffic_gb} GB，累计={task['traffic']} GB")
                continue

            if prize_name not in {"魔力", "谢谢惠顾"}:
                task["other_rewards"][display_name] += 1
                logger.info(f"累计其他奖励：{display_name}，累计次数={task['other_rewards'][display_name]}")

    def __finish_task(self, result: Dict[str, Any]):
        self.__prepare_record(result)
        logger.info(f"抽奖任务最终结果：{self.__to_log_text(result)}")
        self.__save_record(result)
        if self._notify:
            self.__send_notification(result)
        else:
            logger.info("抽奖任务通知未发送：发送通知开关未开启")

    def __save_progress(self, result: Dict[str, Any]):
        self.__prepare_record(result)
        logger.info(f"抽奖任务进度保存：{self.__to_log_text(result)}")
        self.__save_record(result)

    def __prepare_record(self, result: Dict[str, Any]):
        result["date"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        result["status_text"] = self.__status_text(result.get("status"))
        result["bonus"] = self.__normalize_number(result.get("bonus", 0))
        result["compensated_bonus"] = self.__normalize_number(result.get("compensated_bonus", 0))
        result["total_cost"] = self.__normalize_number(result.get("total_cost", 0))
        result["traffic"] = self.__normalize_number(result.get("traffic", 0))
        if result.get("server_remaining") in [None, ""]:
            result["server_remaining"] = "-"
        result["traffic_text"] = f"{result['traffic']} GB"
        result["other_text"] = self.__counter_to_text(result.get("other_rewards") or {})
        result["prize_text"] = self.__counter_to_text(result.get("prize_summary") or {})
        result["summary_text"] = "\n".join([text for text in result.get("summary_texts") or [] if text])
        result["detail_text"] = "\n\n".join([text for text in result.get("detail_texts") or [] if text])

    def __send_notification(self, result: Dict[str, Any]):
        title = "【不可躺自动抽奖助手】"
        original_target = result.get("original_target_count")
        original_line = ""
        if original_target and original_target != result.get("target_count"):
            original_line = f"（原始目标 {original_target} 次）"
        auto_line = "，自动抽满" if result.get("auto_max") else ""
        batch_max = result.get("server_batch_max") or self.MAX_BATCH_COUNT
        text = (
            f"任务概况：目标抽奖 {result.get('target_count')} 次{auto_line}，"
            f"实际完成 {result.get('completed_count')} 次{original_line}。\n"
            f"拆解详情：共请求 {result.get('batch_requests')} 批，每批最多 {batch_max} 次。\n"
            f"魔力统计：总消耗 {result.get('total_cost')}，奖励 {result.get('bonus')}，"
            f"折算 {result.get('compensated_bonus')}，剩余 {result.get('user_bonus_after')}。\n"
            f"服务器剩余次数：{result.get('server_remaining')}；"
            f"不确定批次对账：{result.get('reconciled_count', 0)}。\n\n"
            f"奖品名称汇总：\n{result.get('prize_text') or '无'}\n\n"
            f"接口汇总：\n{result.get('summary_text') or '无'}\n\n"
            f"状态：{result.get('status_text') or self.__status_text(result.get('status'))}\n"
            f"说明：{result.get('message')}"
        )
        logger.info(f"准备发送抽奖任务通知：title={title}，text={text}")
        self.post_message(mtype=NotificationType.Plugin, title=title, text=text)

    def __save_record(self, record: Dict[str, Any]):
        stored = self.__get_records()
        serializable = record.copy()
        serializable["prize_summary"] = dict(serializable.get("prize_summary") or {})
        serializable["winning_summary"] = dict(serializable.get("winning_summary") or {})
        serializable["other_rewards"] = dict(serializable.get("other_rewards") or {})
        task_id = serializable.get("task_id")
        replaced = False
        if task_id:
            for index, item in enumerate(stored):
                if item.get("task_id") == task_id:
                    stored[index] = serializable
                    replaced = True
                    break
        if not replaced:
            stored.insert(0, serializable)
        self.save_data("records", stored[:self.MAX_HISTORY])
        logger.info(f"抽奖历史记录已保存：当前保存条数={min(len(stored), self.MAX_HISTORY)}")

    def __get_records(self) -> List[Dict[str, Any]]:
        records = self.get_data("records") or []
        return records if isinstance(records, list) else []

    def __build_recent_prize_summary(self, records: List[Dict[str, Any]]) -> Tuple[List[dict], List[dict]]:
        today = datetime.now().strftime("%Y-%m-%d")
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        buckets = {
            today: Counter(),
            yesterday: Counter()
        }
        for record in records:
            record_date = str(record.get("date") or "")[:10]
            if record_date not in buckets:
                continue
            prize_summary = record.get("prize_summary") or {}
            for name, count in prize_summary.items():
                buckets[record_date][name] += count

        return (
            self.__summary_to_items(buckets[today]),
            self.__summary_to_items(buckets[yesterday])
        )

    @staticmethod
    def __summary_to_items(counter: Counter) -> List[dict]:
        if not counter:
            return [{"name": "无抽奖记录", "count": ""}]
        return [
            {"name": name, "count": count}
            for name, count in sorted(counter.items(), key=lambda item: item[1], reverse=True)
        ]

    @staticmethod
    def __summary_grid(items: List[dict]) -> List[Dict[str, Any]]:
        return [
            {
                "component": "VCol",
                "props": {"cols": 12, "sm": 6, "md": 3},
                "content": [
                    {
                        "component": "VChip",
                        "props": {
                            "variant": "tonal",
                            "color": "primary",
                            "class": "ma-1"
                        },
                        "text": f"{item.get('name')}{f' x {item.get('count')}' if item.get('count') != '' else ''}"
                    }
                ]
            }
            for item in items
        ]

    @staticmethod
    def __summary_chart(title: str, items: List[dict]) -> Dict[str, Any]:
        chart_items = [
            item for item in items
            if isinstance(item.get("count"), (int, float)) and item.get("count") > 0
        ]
        return {
            "component": "VApexChart",
            "props": {
                "height": 260,
                "options": {
                    "chart": {
                        "type": "pie"
                    },
                    "labels": [item.get("name") for item in chart_items],
                    "title": {
                        "text": title
                    },
                    "legend": {
                        "show": True,
                        "position": "bottom"
                    },
                    "plotOptions": {
                        "pie": {
                            "expandOnClick": False
                        }
                    },
                    "noData": {
                        "text": "暂无数据"
                    }
                },
                "series": [item.get("count") for item in chart_items]
            }
        }

    def __get_site_cookie(self) -> str:
        for domain in [self.SITE_DOMAIN, "tangpt.top"]:
            try:
                site = SiteOper().get_by_domain(domain)
                cookie = (site.cookie or "").strip() if site else ""
                if cookie:
                    logger.info(f"读取不可躺站点 Cookie 成功：domain={domain}")
                    return cookie
            except Exception as err:
                logger.debug(f"读取不可躺站点 Cookie 失败：domain={domain}，错误={err}")
        return ""

    @staticmethod
    def __extract_lottery_state(content: str) -> Dict[str, Any]:
        for text in [content or "", unescape(content or "")]:
            marker = text.find("window.qqbotLotteryState")
            if marker < 0:
                continue
            start = text.find("{", marker)
            if start < 0:
                continue
            try:
                state, _ = json.JSONDecoder().raw_decode(text[start:])
            except ValueError:
                continue
            if isinstance(state, dict):
                return state
        return {}

    @staticmethod
    def __html_to_text(content: str) -> str:
        text = re.sub(r"<(script|style).*?</\1>", " ", content, flags=re.IGNORECASE | re.DOTALL)
        text = re.sub(r"<[^>]+>", " ", text)
        text = unescape(text)
        return re.sub(r"\s+", " ", text).strip()

    @staticmethod
    def __extract_number_near_label(text: str, label: str) -> str:
        number = r"([\d,]+(?:\s*/\s*[\d,]+)?)"
        label_pattern = re.escape(label)
        after = re.search(label_pattern + r"\s*[：:·，,\s]*(?:消耗|还可以抽)?\s*" + number, text)
        if after:
            return re.sub(r"\s+", " ", after.group(1)).strip()
        before = re.search(number + r"\s*(?:魔力|次|点)?\s*" + label_pattern, text)
        if before:
            return re.sub(r"\s+", " ", before.group(1)).strip()
        return "-"

    @staticmethod
    def __extract_remaining_count(text: str) -> Optional[int]:
        patterns = [
            r"今天还可以抽\s*([\d,]+)\s*次",
            r"今日还可以抽\s*([\d,]+)\s*次",
            r"剩余\s*([\d,]+)\s*次",
        ]
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                try:
                    return int(match.group(1).replace(",", ""))
                except ValueError:
                    return None
        return None

    @classmethod
    def __extract_remaining_from_message(cls, message: str) -> Optional[int]:
        return cls.__extract_remaining_count(message or "")

    @staticmethod
    def __extract_today_drawn(text: str) -> str:
        patterns = [
            r"当前已抽\s*([\d,]+)\s*次",
            r"今日已抽\s*([\d,]+)\s*次",
            r"已抽\s*([\d,]+)\s*次",
        ]
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                return match.group(1).replace(",", "")
        return "-"

    @staticmethod
    def __extract_draw_quota(text: str) -> Tuple[str, str]:
        match = re.search(r"今天最多可抽奖\s*([\d,]+)\s*次.*?当前已抽\s*([\d,]+)\s*次", text)
        if not match:
            match = re.search(r"今日最多可抽奖\s*([\d,]+)\s*次.*?当前已抽\s*([\d,]+)\s*次", text)
        if match:
            return match.group(1).replace(",", ""), match.group(2).replace(",", "")
        return "-", "-"

    @staticmethod
    def __extract_magic_balance(text: str) -> str:
        patterns = [
            r"当前魔力\s*[：:]\s*([\d,.]+)",
            r"魔力值\s*\[\s*([\d,.]+)\s*\]",
            r"魔力值\s+([\d,.]+)",
            r"魔力值\s*[：:]\s*([\d,.]+)",
            r"魔力值\s*(?:\[[^\]]+\])?\s*[：:]\s*([\d,.]+)",
            r"魔力\s*(?:\[[^\]]+\])?\s*[：:]\s*([\d,.]+)",
        ]
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                value = match.group(1).replace(",", "")
                return value[:-2] if value.endswith(".0") else value
        return "-"

    @staticmethod
    def __new_result(status: str = "running", message: str = "", target_count: int = 0,
                     planned_batches: int = 0) -> Dict[str, Any]:
        return {
            "task_id": datetime.now().strftime("%Y%m%d%H%M%S%f"),
            "date": "",
            "status": status,
            "status_text": TangLottery.__status_text(status),
            "message": message,
            "target_count": target_count,
            "planned_batches": planned_batches,
            "original_target_count": target_count,
            "auto_max": False,
            "server_batch_max": TangLottery.MAX_BATCH_COUNT,
            "completed_count": 0,
            "batch_requests": 0,
            "reconciled_count": 0,
            "total_cost": 0,
            "bonus": 0,
            "compensated_bonus": 0,
            "user_bonus_after": "-",
            "server_remaining": "-",
            "traffic": 0,
            "traffic_text": "0 GB",
            "other_rewards": defaultdict(int),
            "other_text": "",
            "prize_summary": Counter(),
            "winning_summary": Counter(),
            "prize_text": "",
            "summary_texts": [],
            "detail_texts": [],
            "summary_text": "",
            "detail_text": ""
        }

    @staticmethod
    def __status_text(status: str) -> str:
        return {
            "completed": "已完成",
            "quota_exhausted": "次数不足",
            "insufficient_bonus": "魔力不足",
            "auth_failed": "Cookie失效",
            "permission_denied": "权限不足",
            "blocked": "站点防护拦截",
            "rate_limited": "请求限流",
            "protocol_failed": "接口响应异常",
            "result_unknown": "结果待确认",
            "preflight_failed": "认证预检失败",
            "config_error": "Cookie未配置",
            "interrupted": "任务已中断",
            "failed": "执行失败",
            "running": "执行中"
        }.get(status or "", status or "未知")

    def __sleep_between_requests(self, min_seconds: int = 10, max_seconds: int = 20) -> bool:
        delay = random.randint(min_seconds, max_seconds)
        logger.info(f"抽奖请求间隔等待：{delay} 秒")
        return self.__wait(delay)

    @classmethod
    def __request_retry_delay(cls, failed_count: int) -> int:
        index = max(0, min(failed_count - 1, len(cls.REQUEST_RETRY_DELAYS) - 1))
        return cls.REQUEST_RETRY_DELAYS[index]

    @staticmethod
    def __safe_int(value: Any, default: int, min_value: Optional[int] = None,
                   max_value: Optional[int] = None) -> int:
        try:
            number = int(value)
        except (TypeError, ValueError):
            number = default
        if min_value is not None:
            number = max(number, min_value)
        if max_value is not None:
            number = min(number, max_value)
        return number

    @staticmethod
    def __safe_float(value: Any, default: float) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def __traffic_to_gb(value: float, unit: str, prize_name: str) -> float:
        marker = f"{unit} {prize_name}".lower()
        if "tb" in marker:
            return value * 1024
        if "mb" in marker:
            return value / 1024
        return value

    @staticmethod
    def __extract_traffic_value(text: str) -> Tuple[float, str]:
        match = re.search(r"([\d.]+)\s*(TB|GB|MB)", text or "", flags=re.IGNORECASE)
        if not match:
            return 0, ""
        try:
            return float(match.group(1)), match.group(2).upper()
        except ValueError:
            return 0, match.group(2).upper()

    @staticmethod
    def __normalize_number(value: Any) -> float:
        number = TangLottery.__safe_float(value, 0)
        return int(number) if number.is_integer() else round(number, 4)

    @staticmethod
    def __format_number(value: Any) -> str:
        number = TangLottery.__safe_float(value, 0)
        if number.is_integer():
            return str(int(number))
        return str(round(number, 4))

    @staticmethod
    def __counter_to_text(counter: Dict[str, int]) -> str:
        if not counter:
            return ""
        return "\n".join(
            f"{name} x {count}"
            for name, count in sorted(counter.items(), key=lambda item: item[1], reverse=True)
        )

    @staticmethod
    def __to_log_text(value: Any, max_length: int = 6000) -> str:
        try:
            if isinstance(value, str):
                text = value
            else:
                text = json.dumps(value, ensure_ascii=False, default=str)
        except Exception:
            text = str(value)
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) > max_length:
            return f"{text[:max_length]}...（已截断，原始长度 {len(text)}）"
        return text

    @staticmethod
    def __response_preview(text: str, max_length: int = 3000) -> str:
        if text is None:
            return "响应体为 None"
        if text == "":
            return "响应体为空"
        return TangLottery.__to_log_text(text, max_length=max_length)
