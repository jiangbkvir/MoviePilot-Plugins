import ast
import json
import os
import pprint
import re
import shlex
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.cron import CronTrigger
from fastapi import Body

from app import schemas
from app.sdk.config import settings
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase
from app.schemas import NotificationType


class ScriptRunner(_PluginBase):
    plugin_name = "定时脚本运行"
    plugin_desc = "按 cron 定时执行 Python 脚本或 curl 接口任务，并记录摘要和推送通知。"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "3.0.0"
    plugin_author = "jiangbkvir"
    author_url = "https://github.com/jiangbkvir/MoviePilot-Plugins"
    plugin_config_prefix = "scriptrunner_"
    plugin_order = 70
    auth_level = 1

    DEFAULT_PYTHON = "/opt/venv/bin/python"
    DEFAULT_CURL = "/usr/bin/curl"
    DEFAULT_TIMEOUT = 300
    DEFAULT_RUN_COUNT = 1
    DEFAULT_RUN_INTERVAL_SECONDS = 0
    DEFAULT_DELAY_SECONDS = 0
    MAX_RECORDS = 50
    DISPLAY_TIMEZONE = timezone(timedelta(hours=8))
    SCRIPT_CONFIG_START = "# MP_CONFIG_START"
    SCRIPT_CONFIG_END = "# MP_CONFIG_END"
    SCRIPT_CONFIG_NAME = "MP_SCRIPT_CONFIG"

    _enabled = False
    _notify = True
    _run_once = False
    _add_task = False
    _python_command = DEFAULT_PYTHON
    _curl_command = DEFAULT_CURL
    _tasks: List[Dict[str, Any]] = []
    _task_locks: Dict[str, threading.Lock] = {}
    _global_lock = threading.Lock()

    def init_plugin(self, config: dict = None):
        config = config or {}
        self._enabled = bool(config.get("enabled", False))
        self._notify = bool(config.get("notify", True))
        self._run_once = bool(config.get("run_once", False))
        self._add_task = bool(config.get("add_task", False))
        self._python_command = str(config.get("python_command") or self.DEFAULT_PYTHON).strip()
        self._curl_command = str(config.get("curl_command") or self.DEFAULT_CURL).strip()
        self._tasks = self.__load_tasks(config)

        changed = False
        if self._add_task:
            self._tasks.append(self.__new_task())
            self._add_task = False
            changed = True
            logger.info("定时脚本运行：收到新增任务请求，已新增一张空任务卡片")

        if changed or self._run_once:
            self.update_config(self.__config_snapshot(run_once=False, add_task=False))

        logger.info(
            f"定时脚本运行初始化完成：enabled={self._enabled}, notify={self._notify}, "
            f"task_count={len(self._tasks)}, enabled_tasks={len(self.__enabled_tasks())}, "
            f"python={self._python_command}, curl={self._curl_command}"
        )
        if self._run_once:
            self._run_once = False
            logger.info("定时脚本运行：收到立即运行请求，后台执行所有启用任务")
            threading.Thread(target=self.run_all_tasks, daemon=True).start()

    def get_state(self) -> bool:
        return self._enabled

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        return [
            *self.__api_entries("status", self.status_api, "获取脚本任务状态", "获取配置、任务和最近执行记录。", methods=["GET"], auth="bear"),
            *self.__api_entries("config", self.save_config_api, "保存脚本任务配置", "保存全局配置和全部任务。", methods=["POST"], auth="bear"),
            *self.__api_entries("create_task", self.create_task_api, "新增脚本任务", "新增一张空任务卡片。"),
            *self.__api_entries("delete_task", self.delete_task_api, "删除脚本任务", "按任务 ID 删除任务。"),
            *self.__api_entries("run_task", self.run_task_api, "立即执行脚本任务", "按任务 ID 后台执行单个任务。"),
            *self.__api_entries("run_all", self.run_all_api, "立即执行所有任务", "后台执行所有已启用任务。")
        ]

    @staticmethod
    def get_render_mode() -> Tuple[str, str]:
        return "vue", "dist/assets"

    def get_service(self) -> List[Dict[str, Any]]:
        if not self._enabled:
            return []
        services = []
        for task in self.__enabled_tasks():
            task_id = task.get("id")
            task_type = self.__normalize_type(task.get("type") or "py")
            schedule_mode = self.__schedule_mode(task)
            try:
                if task_type == "interface" and schedule_mode == "delay":
                    delay_seconds = self.__safe_int(task.get("delay_seconds"), self.DEFAULT_DELAY_SECONDS, min_value=0)
                    trigger = DateTrigger(run_date=datetime.now(self.DISPLAY_TIMEZONE) + timedelta(seconds=delay_seconds))
                    service_name = f"定时脚本运行 - {task.get('name') or task_id} - 延迟执行"
                else:
                    cron = str(task.get("cron") or "").strip()
                    trigger = CronTrigger.from_crontab(cron)
                    service_name = f"定时脚本运行 - {task.get('name') or task_id}"
            except Exception as err:
                logger.warning(f"定时脚本运行：任务 {task.get('name') or task_id} 的调度配置无效，已跳过注册：{err}")
                continue
            services.append({
                "id": f"ScriptRunner_{task_id}",
                "name": service_name,
                "trigger": trigger,
                "func": self.run_task_by_id,
                "kwargs": {"task_id": task_id}
            })
        return services

    def get_form(self) -> Tuple[Optional[List[dict]], Dict[str, Any]]:
        return None, self.__config_snapshot()

    def get_page(self) -> List[dict]:
        return []

    def stop_service(self):
        pass

    @staticmethod
    def __api_entries(
        path: str,
        endpoint,
        summary: str,
        description: str,
        methods: Optional[List[str]] = None,
        auth: str = "bear"
    ) -> List[Dict[str, Any]]:
        return [
            {
                "path": f"/{path}",
                "endpoint": endpoint,
                "methods": methods or ["GET", "POST"],
                "auth": auth,
                "summary": summary,
                "description": description
            }
        ]

    def status_api(self) -> schemas.Response:
        return schemas.Response(success=True, data=self.__status_payload())

    def save_config_api(self, payload: dict = Body(default=None)) -> schemas.Response:
        try:
            self.__apply_vue_config(payload or {})
            self.update_config(self.__config_snapshot())
            logger.info(f"定时脚本运行：Vue 页面保存配置完成，task_count={len(self._tasks)}")
            return schemas.Response(success=True, message="配置已保存", data=self.__status_payload())
        except Exception as err:
            logger.error(f"定时脚本运行：Vue 页面保存配置失败：{err}", exc_info=True)
            return schemas.Response(success=False, message=str(err), data=self.__status_payload())

    def create_task_api(self) -> Dict[str, Any]:
        task = self.__new_task()
        self._tasks.append(task)
        self.update_config(self.__config_snapshot())
        logger.info(f"定时脚本运行：已新增任务，task_id={task['id']}")
        return {"success": True, "message": "任务已新增", "data": self.__status_payload(), "task_id": task["id"]}

    def delete_task_api(self, task_id: str = "", payload: dict = Body(default=None)) -> Dict[str, Any]:
        if payload and not task_id:
            task_id = payload.get("task_id") or ""
        task_id = str(task_id or "").strip()
        before = len(self._tasks)
        self._tasks = [task for task in self._tasks if task.get("id") != task_id]
        if len(self._tasks) == before:
            return {"success": False, "message": "未找到任务", "data": self.__status_payload()}
        self.update_config(self.__config_snapshot())
        logger.info(f"定时脚本运行：已删除任务，task_id={task_id}")
        return {"success": True, "message": "任务已删除", "data": self.__status_payload()}

    def run_task_api(self, task_id: str = "", payload: dict = Body(default=None)) -> Dict[str, Any]:
        if payload and not task_id:
            task_id = payload.get("task_id") or ""
        task = self.__task_by_id(task_id)
        if not task:
            return {"success": False, "message": "未找到任务"}
        threading.Thread(target=self.run_task, args=(task,), kwargs={"manual": True}, daemon=True).start()
        logger.info(f"定时脚本运行：后台启动单个任务，task_id={task_id}")
        return {"success": True, "message": "任务已开始"}

    def run_all_api(self) -> Dict[str, Any]:
        threading.Thread(target=self.run_all_tasks, kwargs={"manual": True}, daemon=True).start()
        logger.info("定时脚本运行：后台启动所有启用任务")
        return {"success": True, "message": "已开始执行所有启用任务"}

    def run_all_tasks(self, manual: bool = False):
        tasks = self.__enabled_tasks()
        if not tasks:
            logger.info("定时脚本运行：没有已启用任务可执行")
            return
        for task in tasks:
            threading.Thread(target=self.run_task, args=(task,), kwargs={"manual": manual}, daemon=True).start()

    def run_task_by_id(self, task_id: str):
        task = self.__task_by_id(task_id)
        if not task:
            logger.warning(f"定时脚本运行：定时触发时未找到任务，task_id={task_id}")
            return
        self.run_task(task, manual=False)

    def run_task(self, task: Dict[str, Any], manual: bool = False):
        task_id = task.get("id") or ""
        task_name = task.get("name") or "未命名任务"
        lock = self.__task_lock(task_id)
        if not lock.acquire(blocking=False):
            summary = "同一任务仍在运行，本次触发已跳过"
            logger.warning(f"定时脚本运行：{task_name} {summary}")
            self.__append_record(task, status="skipped", exit_code=None, duration=0, summary=summary, detail="", manual=manual)
            return

        started = time.time()
        logger.info(
            f"定时脚本运行：任务开始，name={task_name}, id={task_id}, "
            f"type={task.get('type')}, timeout={task.get('timeout')}, manual={manual}"
        )
        try:
            delay_seconds = self.__task_delay_seconds(task) if manual else 0
            if delay_seconds > 0:
                logger.info(f"定时脚本运行：任务 {task_name} 将延迟 {delay_seconds} 秒后执行")
                time.sleep(delay_seconds)
            result = self.__execute_task(task)
            duration = time.time() - started
            status = result.get("status") or ("success" if result.get("exit_code") == 0 else "failed")
            summary = result.get("summary") or "-"
            detail = result.get("detail") or ""
            exit_code = result.get("exit_code")
            self.__append_record(
                task,
                status=status,
                exit_code=exit_code,
                duration=duration,
                summary=summary,
                detail=detail,
                manual=manual
            )
            self.__notify_task(task, status, duration, exit_code, summary, detail, result.get("title"), result.get("notify", True))
            logger.info(
                f"定时脚本运行：任务结束，name={task_name}, status={status}, "
                f"exit_code={exit_code}, duration={duration:.2f}s, summary={summary}"
            )
        except subprocess.TimeoutExpired as err:
            duration = time.time() - started
            summary = f"任务执行超时，超过 {task.get('timeout') or self.DEFAULT_TIMEOUT} 秒"
            detail = self.__text_preview((err.stdout or "") + "\n" + (err.stderr or ""))
            self.__append_record(task, status="timeout", exit_code=None, duration=duration, summary=summary, detail=detail, manual=manual)
            self.__notify_task(task, "timeout", duration, None, summary, detail, None, True)
            logger.error(f"定时脚本运行：任务超时，name={task_name}, duration={duration:.2f}s")
        except Exception as err:
            duration = time.time() - started
            summary = f"任务执行异常：{err}"
            self.__append_record(task, status="failed", exit_code=None, duration=duration, summary=summary, detail="", manual=manual)
            self.__notify_task(task, "failed", duration, None, summary, "", None, True)
            logger.error(f"定时脚本运行：任务异常，name={task_name}, error={err}", exc_info=True)
        finally:
            lock.release()

    def __execute_task(self, task: Dict[str, Any]) -> Dict[str, Any]:
        task_type = str(task.get("type") or "py").strip()
        timeout = self.__safe_int(task.get("timeout"), self.DEFAULT_TIMEOUT, min_value=1)
        script = str(task.get("script") or "")
        if not script.strip():
            return {
                "status": "failed",
                "exit_code": None,
                "summary": "脚本内容为空",
                "detail": "",
                "notify": True
            }
        if task_type == "interface":
            run_count = self.__safe_int(task.get("run_count"), self.DEFAULT_RUN_COUNT, min_value=1)
            run_interval_seconds = self.__safe_int(
                task.get("run_interval_seconds"),
                self.DEFAULT_RUN_INTERVAL_SECONDS,
                min_value=0
            )
            return self.__execute_curl(script, timeout, run_count, run_interval_seconds)
        return self.__execute_python(script, timeout)

    def __execute_python(self, script: str, timeout: int) -> Dict[str, Any]:
        command = self._python_command or self.DEFAULT_PYTHON
        temp_path = ""
        try:
            with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as temp_file:
                temp_file.write(script)
                temp_path = temp_file.name
            completed = subprocess.run(
                [command, temp_path],
                capture_output=True,
                text=True,
                timeout=timeout,
                shell=False
            )
            return self.__parse_process_result(completed.returncode, completed.stdout, completed.stderr)
        finally:
            if temp_path:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass

    def __execute_curl(
        self,
        script: str,
        timeout: int,
        run_count: int = DEFAULT_RUN_COUNT,
        run_interval_seconds: int = DEFAULT_RUN_INTERVAL_SECONDS
    ) -> Dict[str, Any]:
        command = self._curl_command or self.DEFAULT_CURL
        args = self.__parse_curl_command(script)
        if not args:
            return {
                "status": "failed",
                "exit_code": None,
                "summary": "接口任务必须填写完整 curl 命令",
                "detail": "",
                "notify": True
            }
        args[0] = command
        results = []
        success_count = 0
        failed_count = 0
        for index in range(1, run_count + 1):
            logger.info(f"定时脚本运行：接口任务开始第 {index}/{run_count} 次请求")
            completed = subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=timeout,
                shell=False
            )
            parsed = self.__parse_process_result(completed.returncode, completed.stdout, completed.stderr)
            parsed["index"] = index
            results.append(parsed)
            if parsed.get("status") == "success" and completed.returncode == 0:
                success_count += 1
            else:
                failed_count += 1
            if index < run_count and run_interval_seconds > 0:
                logger.info(f"定时脚本运行：接口任务等待 {run_interval_seconds} 秒后继续下一次请求")
                time.sleep(run_interval_seconds)
        return self.__merge_curl_results(results, run_count, success_count, failed_count)

    def __merge_curl_results(
        self,
        results: List[Dict[str, Any]],
        run_count: int,
        success_count: int,
        failed_count: int
    ) -> Dict[str, Any]:
        if not results:
            return {
                "status": "failed",
                "exit_code": None,
                "summary": "接口任务未产生执行结果",
                "detail": "",
                "notify": True
            }
        last_result = results[-1]
        status = "success" if failed_count == 0 else "failed"
        exit_code = last_result.get("exit_code")
        last_summary = last_result.get("summary") or "-"
        detail_lines = [
            f"接口执行汇总：总次数 {run_count}，成功 {success_count}，失败 {failed_count}"
        ]
        for item in results:
            detail_lines.append("")
            detail_lines.append(f"第 {item.get('index')} 次：状态={self.__status_text(item.get('status'))}，退出码={item.get('exit_code') if item.get('exit_code') is not None else '-'}")
            detail_lines.append(f"摘要：{item.get('summary') or '-'}")
            detail = item.get("detail") or ""
            if detail:
                detail_lines.append("详情：")
                detail_lines.append(detail)
        return {
            "status": status,
            "exit_code": exit_code,
            "summary": f"接口执行 {run_count} 次，成功 {success_count} 次，失败 {failed_count} 次；最后结果：{last_summary}",
            "detail": self.__text_preview("\n".join(detail_lines), limit=6000),
            "notify": bool(last_result.get("notify", True))
        }

    def __parse_process_result(self, exit_code: int, stdout: str, stderr: str) -> Dict[str, Any]:
        stdout = stdout or ""
        stderr = stderr or ""
        last_line = self.__last_non_empty_line(stdout)
        protocol = self.__parse_protocol_result(last_line)
        if protocol:
            status = str(protocol.get("status") or ("success" if exit_code == 0 else "failed")).strip()
            protocol_detail = str(protocol.get("detail") or "").strip()
            runtime_detail = self.__format_runtime_detail(stdout, stderr)
            return {
                "status": status,
                "exit_code": exit_code,
                "title": str(protocol.get("title") or "").strip(),
                "summary": str(protocol.get("summary") or last_line or self.__last_non_empty_line(stderr) or "任务执行完成").strip(),
                "detail": protocol_detail or runtime_detail,
                "notify": bool(protocol.get("notify", True))
            }

        if last_line:
            summary = last_line
        else:
            summary = self.__last_non_empty_line(stderr) or ("任务执行成功" if exit_code == 0 else "任务执行失败")
        detail = self.__format_runtime_detail(stdout, stderr)
        return {
            "status": "success" if exit_code == 0 else "failed",
            "exit_code": exit_code,
            "summary": self.__text_preview(summary, limit=500),
            "detail": detail,
            "notify": True
        }

    @staticmethod
    def __parse_protocol_result(line: str) -> Optional[Dict[str, Any]]:
        if not line:
            return None
        try:
            data = json.loads(line)
        except Exception:
            return None
        if not isinstance(data, dict) or data.get("_mp_script_result") is not True:
            return None
        return data

    @staticmethod
    def __parse_curl_command(script: str) -> List[str]:
        lines = []
        for raw_line in script.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.endswith("\\"):
                line = line[:-1].rstrip()
            lines.append(line)
        command = " ".join(lines).strip()
        if not command:
            return []
        try:
            args = shlex.split(command)
        except ValueError:
            return []
        if not args:
            return []
        first = os.path.basename(args[0])
        if first != "curl":
            return []
        return args

    def __notify_task(
        self,
        task: Dict[str, Any],
        status: str,
        duration: float,
        exit_code: Optional[int],
        summary: str,
        detail: str,
        title: Optional[str],
        allow_notify: bool
    ):
        if not self._notify or not allow_notify:
            return
        status_text = self.__status_text(status)
        message_title = title or f"定时脚本运行：{task.get('name') or '未命名任务'}"
        content = (
            f"任务：{task.get('name') or '未命名任务'}\n"
            f"类型：{self.__type_text(task.get('type'))}\n"
            f"状态：{status_text}\n"
            f"耗时：{duration:.2f} 秒\n"
            f"退出码：{exit_code if exit_code is not None else '-'}\n"
            f"摘要：{summary}"
        )
        if detail:
            content += f"\n\n详情：\n{self.__text_preview(detail, limit=1500)}"
        self.post_message(
            mtype=NotificationType.Plugin,
            title=message_title,
            text=content
        )

    def __append_record(
        self,
        task: Dict[str, Any],
        status: str,
        exit_code: Optional[int],
        duration: float,
        summary: str,
        detail: str,
        manual: bool
    ):
        record = {
            "task_id": task.get("id"),
            "task_name": task.get("name") or "未命名任务",
            "type": task.get("type") or "py",
            "status": status,
            "time": self.__now_text(),
            "duration": round(float(duration or 0), 2),
            "exit_code": exit_code,
            "summary": summary or "-",
            "detail": detail or "",
            "manual": bool(manual)
        }
        records = self.get_data("records") or []
        records.insert(0, record)
        self.save_data("records", records[:self.MAX_RECORDS])

    def __load_tasks(self, config: Dict[str, Any]) -> List[Dict[str, Any]]:
        raw_tasks = config.get("tasks")
        if not isinstance(raw_tasks, list):
            raw_tasks = []
        tasks = []
        for raw in raw_tasks:
            if not isinstance(raw, dict):
                continue
            task_id = str(raw.get("id") or uuid.uuid4().hex[:12])
            delete_flag = bool(config.get(f"task_{task_id}_delete", False))
            if delete_flag:
                logger.info(f"定时脚本运行：配置保存时删除任务，task_id={task_id}")
                continue
            script = str(config.get(f"task_{task_id}_script", raw.get("script") or ""))
            script = self.__sync_script_config_from_form(task_id, script, config)
            task = {
                "id": task_id,
                "name": str(config.get(f"task_{task_id}_name", raw.get("name") or "未命名任务")).strip() or "未命名任务",
                "enabled": bool(config.get(f"task_{task_id}_enabled", raw.get("enabled", False))),
                "cron": str(config.get(f"task_{task_id}_cron", raw.get("cron") or "0 8 * * *")).strip(),
                "type": self.__normalize_type(config.get(f"task_{task_id}_type", raw.get("type") or "py")),
                "timeout": self.__safe_int(config.get(f"task_{task_id}_timeout", raw.get("timeout")), self.DEFAULT_TIMEOUT, min_value=1),
                "schedule_mode": self.__schedule_mode(raw),
                "delay_seconds": self.__safe_int(raw.get("delay_seconds"), self.DEFAULT_DELAY_SECONDS, min_value=0),
                "run_count": self.__safe_int(raw.get("run_count"), self.DEFAULT_RUN_COUNT, min_value=1),
                "run_interval_seconds": self.__safe_int(raw.get("run_interval_seconds"), self.DEFAULT_RUN_INTERVAL_SECONDS, min_value=0),
                "script": script,
                "updated_at": self.__now_text()
            }
            tasks.append(task)
        return tasks

    def __form_components(self) -> List[dict]:
        content = [
            {
                "component": "VAlert",
                "props": {"type": "info", "variant": "tonal", "density": "compact", "class": "mb-3"},
                "text": "这里编辑任务配置并保存生效。新增任务请在详情页点击“新增任务”，删除任务可勾选任务卡片里的“删除此任务”后保存。"
            },
            {
                "component": "VRow",
                "content": [
                    self.__switch_col("enabled", "启用插件"),
                    self.__switch_col("notify", "发送通知")
                ]
            },
            {
                "component": "VRow",
                "content": [
                    self.__text_col("python_command", "Python 命令", self.DEFAULT_PYTHON),
                    self.__text_col("curl_command", "Curl 命令", self.DEFAULT_CURL)
                ]
            },
            {"component": "VDivider", "props": {"class": "my-4"}},
            {"component": "div", "props": {"class": "text-h6 mb-3"}, "text": "任务配置"}
        ]
        if not self._tasks:
            content.append({
                "component": "VAlert",
                "props": {"type": "warning", "variant": "tonal", "density": "compact"},
                "text": "暂无任务。请先到详情页点击“新增任务”，然后打开配置页编辑任务内容。"
            })
        else:
            for index, task in enumerate(self._tasks, 1):
                content.append(self.__task_form_card(index, task))
        return [{"component": "VForm", "content": content}]

    def __form_data(self) -> Dict[str, Any]:
        data = {
            "enabled": self._enabled,
            "notify": self._notify,
            "run_once": False,
            "add_task": False,
            "python_command": self._python_command,
            "curl_command": self._curl_command,
            "tasks": self._tasks
        }
        for task in self._tasks:
            task_id = task.get("id")
            data.update({
                f"task_{task_id}_enabled": bool(task.get("enabled", False)),
                f"task_{task_id}_name": task.get("name") or "",
                f"task_{task_id}_cron": task.get("cron") or "",
                f"task_{task_id}_type": task.get("type") or "py",
                f"task_{task_id}_timeout": task.get("timeout") or self.DEFAULT_TIMEOUT,
                f"task_{task_id}_script": task.get("script") or "",
                f"task_{task_id}_delete": False
            })
            for key, value in self.__extract_script_config(task.get("script") or {}).items():
                data[self.__script_config_model(task_id, key)] = self.__script_config_model_value(value)
        return data

    def __page_components(self) -> List[dict]:
        records = self.get_data("records") or []
        enabled_count = len(self.__enabled_tasks())
        success_count = len([item for item in records if item.get("status") == "success"])
        failed_count = len([item for item in records if item.get("status") in ("failed", "timeout")])
        return [
            {
                "component": "VRow",
                "content": [
                    self.__metric_card("任务总数", str(len(self._tasks)), "primary"),
                    self.__metric_card("启用任务", str(enabled_count), "success"),
                    self.__metric_card("成功记录", str(success_count), "success"),
                    self.__metric_card("失败/超时", str(failed_count), "error")
                ]
            },
            {
                "component": "VCard",
                "props": {"variant": "tonal", "class": "mt-3"},
                "content": [
                    {
                        "component": "VCardText",
                        "content": [
                            {
                                "component": "div",
                                "props": {"class": "d-flex flex-wrap align-center justify-space-between ga-2"},
                                "content": [
                                    {
                                        "component": "div",
                                        "props": {"class": "text-subtitle-1 font-weight-bold"},
                                        "text": "任务管理"
                                    },
                                    {
                                        "component": "div",
                                        "content": [
                                            self.__api_button("新增任务", "mdi-plus", "primary", "plugin/ScriptRunner/create_task"),
                                            self.__api_button("运行全部", "mdi-play-circle-outline", "success", "plugin/ScriptRunner/run_all", "ml-2")
                                        ]
                                    }
                                ]
                            },
                            {
                                "component": "div",
                                "props": {"class": "text-caption text-medium-emphasis mt-2"},
                                "text": "编辑任务字段请打开右下角插件配置页；详情页按钮用于快速新增、删除和立即执行。"
                            }
                        ]
                    }
                ]
            },
            {"component": "VRow", "props": {"class": "mt-2"}, "content": self.__task_page_cards()},
            {"component": "div", "props": {"class": "text-h6 mt-4 mb-3"}, "text": "最近执行记录"},
            {"component": "VRow", "content": self.__record_cards(records[:self.MAX_RECORDS])}
        ]

    def __task_form_card(self, index: int, task: Dict[str, Any]) -> Dict[str, Any]:
        task_id = task.get("id")
        return {
            "component": "VCard",
            "props": {"variant": "outlined", "class": "mb-4"},
            "content": [
                {
                    "component": "VCardTitle",
                    "props": {"class": "d-flex align-center justify-space-between"},
                    "content": [
                        {"component": "span", "text": f"任务 {index}"},
                        {
                            "component": "VChip",
                            "props": {"size": "small", "variant": "tonal"},
                            "text": task_id
                        }
                    ]
                },
                {
                    "component": "VCardText",
                    "content": [
                        {
                            "component": "VRow",
                            "content": [
                                self.__switch_col(f"task_{task_id}_enabled", "启用任务"),
                                self.__switch_col(f"task_{task_id}_delete", "删除此任务", "保存后删除该任务"),
                                self.__text_col(f"task_{task_id}_name", "任务名称", "例如：每日签到"),
                                self.__text_col(f"task_{task_id}_cron", "执行 cron", "0 8 * * *")
                            ]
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
                                                "model": f"task_{task_id}_type",
                                                "label": "执行类型",
                                                "items": [
                                                    {"title": "py", "value": "py"},
                                                    {"title": "接口", "value": "interface"}
                                                ]
                                            }
                                        }
                                    ]
                                },
                                self.__text_col(f"task_{task_id}_timeout", "超时时间（秒）", str(self.DEFAULT_TIMEOUT), input_type="number")
                            ]
                        },
                        *self.__script_config_components(task_id, task),
                        {
                            "component": "VTextarea",
                            "props": {
                                "model": f"task_{task_id}_script",
                                "label": "脚本输入框",
                                "rows": 12,
                                "auto-grow": True,
                                "placeholder": self.__script_placeholder(task.get("type"))
                            }
                        }
                    ]
                }
            ]
        }

    def __task_page_cards(self) -> List[dict]:
        if not self._tasks:
            return [
                {
                    "component": "VCol",
                    "props": {"cols": 12},
                    "content": [
                        {
                            "component": "VAlert",
                            "props": {"type": "info", "variant": "tonal"},
                            "text": "暂无任务，点击“新增任务”后到插件配置页编辑任务内容。"
                        }
                    ]
                }
            ]
        cards = []
        for task in self._tasks:
            task_id = task.get("id")
            status_color = "success" if task.get("enabled") else "default"
            cards.append({
                "component": "VCol",
                "props": {"cols": 12, "md": 6, "lg": 4},
                "content": [
                    {
                        "component": "VCard",
                        "props": {"variant": "tonal", "class": "h-100"},
                        "content": [
                            {
                                "component": "VCardText",
                                "content": [
                                    {
                                        "component": "div",
                                        "props": {"class": "d-flex align-center justify-space-between mb-2"},
                                        "content": [
                                            {
                                                "component": "div",
                                                "props": {"class": "text-subtitle-1 font-weight-bold text-truncate"},
                                                "text": task.get("name") or "未命名任务"
                                            },
                                            {
                                                "component": "VChip",
                                                "props": {"size": "small", "color": status_color, "variant": "tonal"},
                                                "text": "启用" if task.get("enabled") else "停用"
                                            }
                                        ]
                                    },
                                    self.__page_line("类型", self.__type_text(task.get("type"))),
                                    self.__page_line("cron", task.get("cron") or "-"),
                                    self.__page_line("超时", f"{task.get('timeout') or self.DEFAULT_TIMEOUT} 秒"),
                                    {
                                        "component": "div",
                                        "props": {"class": "d-flex flex-wrap ga-2 mt-3"},
                                        "content": [
                                            self.__api_button(
                                                "立即执行",
                                                "mdi-play",
                                                "success",
                                                "plugin/ScriptRunner/run_task",
                                                params={"task_id": task_id}
                                            ),
                                            self.__api_button(
                                                "删除",
                                                "mdi-delete-outline",
                                                "error",
                                                "plugin/ScriptRunner/delete_task",
                                                params={"task_id": task_id},
                                                variant="outlined"
                                            )
                                        ]
                                    }
                                ]
                            }
                        ]
                    }
                ]
            })
        return cards

    def __script_config_components(self, task_id: str, task: Dict[str, Any]) -> List[Dict[str, Any]]:
        script_config = self.__extract_script_config(task.get("script") or "")
        if not script_config:
            return []
        fields = []
        for key, value in script_config.items():
            fields.append(self.__script_config_field(task_id, key, value))
        return [
            {
                "component": "VAlert",
                "props": {"type": "info", "variant": "tonal", "density": "compact", "class": "mb-3"},
                "text": "已检测到脚本内 MP_SCRIPT_CONFIG 配置块；修改下方字段并保存后，会自动同步回脚本内容。"
            },
            {
                "component": "VRow",
                "content": fields
            }
        ]

    def __record_cards(self, records: List[Dict[str, Any]]) -> List[dict]:
        if not records:
            return [
                {
                    "component": "VCol",
                    "props": {"cols": 12},
                    "content": [
                        {
                            "component": "VAlert",
                            "props": {"type": "info", "variant": "tonal"},
                            "text": "暂无执行记录"
                        }
                    ]
                }
            ]
        cards = []
        for item in records:
            status = item.get("status") or "-"
            color = self.__status_color(status)
            detail = self.__text_preview(item.get("detail") or "", limit=3000)
            detail_block = []
            if item.get("type") == "py" and detail:
                detail_block = [
                    {
                        "component": "VDivider",
                        "props": {"class": "my-3"}
                    },
                    {
                        "component": "div",
                        "props": {"class": "text-caption text-medium-emphasis mb-1"},
                        "text": "运行详情"
                    },
                    {
                        "component": "div",
                        "props": {
                            "class": "text-caption",
                            "style": (
                                "white-space: pre-wrap; word-break: break-word; "
                                "max-height: 220px; overflow-y: auto; "
                                "font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; "
                                "line-height: 1.45;"
                            )
                        },
                        "text": detail
                    }
                ]
            cards.append({
                "component": "VCol",
                "props": {"cols": 12, "md": 6, "lg": 4},
                "content": [
                    {
                        "component": "VCard",
                        "props": {"variant": "outlined", "class": "h-100"},
                        "content": [
                            {
                                "component": "VCardText",
                                "content": [
                                    {
                                        "component": "div",
                                        "props": {"class": "d-flex align-center justify-space-between mb-2"},
                                        "content": [
                                            {
                                                "component": "div",
                                                "props": {"class": "text-subtitle-1 font-weight-bold text-truncate"},
                                                "text": item.get("task_name") or "未命名任务"
                                            },
                                            {
                                                "component": "VChip",
                                                "props": {"size": "small", "color": color, "variant": "tonal"},
                                                "text": self.__status_text(status)
                                            }
                                        ]
                                    },
                                    self.__page_line("时间", item.get("time") or "-"),
                                    self.__page_line("类型", self.__type_text(item.get("type"))),
                                    self.__page_line("耗时", f"{item.get('duration', 0)} 秒"),
                                    self.__page_line("退出码", item.get("exit_code") if item.get("exit_code") is not None else "-"),
                                    {
                                        "component": "div",
                                        "props": {"class": "text-caption text-medium-emphasis mt-2"},
                                        "text": "摘要"
                                    },
                                    {
                                        "component": "div",
                                        "props": {"class": "text-body-2", "style": "white-space: pre-wrap; word-break: break-word;"},
                                        "text": item.get("summary") or "-"
                                    },
                                    *detail_block
                                ]
                            }
                        ]
                    }
                ]
            })
        return cards

    def __status_payload(self) -> Dict[str, Any]:
        records = self.get_data("records") or []
        return {
            "config": self.__config_snapshot(),
            "tasks": [self.__task_payload(task) for task in self._tasks],
            "records": records[:self.MAX_RECORDS],
            "summary": {
                "task_count": len(self._tasks),
                "enabled_task_count": len(self.__enabled_tasks()),
                "record_count": len(records),
                "success_count": len([item for item in records if item.get("status") == "success"]),
                "failed_count": len([item for item in records if item.get("status") in ("failed", "timeout")])
            },
            "defaults": {
                "python_command": self.DEFAULT_PYTHON,
                "curl_command": self.DEFAULT_CURL,
                "timeout": self.DEFAULT_TIMEOUT,
                "run_count": self.DEFAULT_RUN_COUNT,
                "run_interval_seconds": self.DEFAULT_RUN_INTERVAL_SECONDS,
                "delay_seconds": self.DEFAULT_DELAY_SECONDS,
                "python_placeholder": self.__script_placeholder("py"),
                "interface_placeholder": self.__script_placeholder("interface")
            }
        }

    def __task_payload(self, task: Dict[str, Any]) -> Dict[str, Any]:
        payload = dict(task or {})
        payload["script_config"] = self.__extract_script_config(payload.get("script") or "")
        return payload

    def __apply_vue_config(self, payload: Dict[str, Any]):
        payload = payload or {}
        self._enabled = self.__to_bool(payload.get("enabled", self._enabled))
        self._notify = self.__to_bool(payload.get("notify", self._notify))
        self._python_command = str(payload.get("python_command") or self.DEFAULT_PYTHON).strip()
        self._curl_command = str(payload.get("curl_command") or self.DEFAULT_CURL).strip()
        raw_tasks = payload.get("tasks") or []
        if not isinstance(raw_tasks, list):
            raw_tasks = []
        self._tasks = [self.__normalize_vue_task(task) for task in raw_tasks if isinstance(task, dict)]

    def __normalize_vue_task(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        task_id = str(raw.get("id") or uuid.uuid4().hex[:12])
        script = str(raw.get("script") or "")
        script_config = raw.get("script_config")
        if isinstance(script_config, dict) and self.__extract_script_config(script):
            script = self.__replace_script_config(script, script_config)
        return {
            "id": task_id,
            "name": str(raw.get("name") or "未命名任务").strip() or "未命名任务",
            "enabled": self.__to_bool(raw.get("enabled", False)),
            "cron": str(raw.get("cron") or "0 8 * * *").strip(),
            "type": self.__normalize_type(raw.get("type") or "py"),
            "timeout": self.__safe_int(raw.get("timeout"), self.DEFAULT_TIMEOUT, min_value=1),
            "schedule_mode": self.__schedule_mode(raw),
            "delay_seconds": self.__safe_int(raw.get("delay_seconds"), self.DEFAULT_DELAY_SECONDS, min_value=0),
            "run_count": self.__safe_int(raw.get("run_count"), self.DEFAULT_RUN_COUNT, min_value=1),
            "run_interval_seconds": self.__safe_int(raw.get("run_interval_seconds"), self.DEFAULT_RUN_INTERVAL_SECONDS, min_value=0),
            "script": script,
            "updated_at": self.__now_text()
        }

    def __config_snapshot(self, run_once: bool = False, add_task: bool = False) -> Dict[str, Any]:
        return {
            "enabled": self._enabled,
            "notify": self._notify,
            "run_once": run_once,
            "add_task": add_task,
            "python_command": self._python_command,
            "curl_command": self._curl_command,
            "tasks": self._tasks
        }

    def __enabled_tasks(self) -> List[Dict[str, Any]]:
        return [task for task in self._tasks if bool(task.get("enabled"))]

    def __schedule_mode(self, task: Dict[str, Any]) -> str:
        if self.__normalize_type((task or {}).get("type")) != "interface":
            return "cron"
        mode = str((task or {}).get("schedule_mode") or "cron").strip().lower()
        return "delay" if mode in ("delay", "delayed", "延迟执行", "延迟") else "cron"

    def __task_delay_seconds(self, task: Dict[str, Any]) -> int:
        if self.__normalize_type((task or {}).get("type")) != "interface":
            return 0
        if self.__schedule_mode(task) != "delay":
            return 0
        return self.__safe_int((task or {}).get("delay_seconds"), self.DEFAULT_DELAY_SECONDS, min_value=0)

    def __task_by_id(self, task_id: str) -> Optional[Dict[str, Any]]:
        task_id = str(task_id or "").strip()
        for task in self._tasks:
            if task.get("id") == task_id:
                return task
        return None

    def __sync_script_config_from_form(self, task_id: str, script: str, form_config: Dict[str, Any]) -> str:
        script_config = self.__extract_script_config(script)
        if not script_config:
            return script
        updated_config = {}
        changed = False
        for key, old_value in script_config.items():
            model = self.__script_config_model(task_id, key)
            if model in form_config:
                new_value = self.__coerce_script_config_value(form_config.get(model), old_value)
            else:
                new_value = old_value
            updated_config[key] = new_value
            if new_value != old_value:
                changed = True
        if not changed:
            return script
        logger.info(f"定时脚本运行：任务 {task_id} 的脚本配置已同步回脚本内容")
        return self.__replace_script_config(script, updated_config)

    @classmethod
    def __extract_script_config(cls, script: str) -> Dict[str, Any]:
        block = cls.__script_config_block(script)
        if not block:
            return {}
        try:
            tree = ast.parse(block)
        except SyntaxError:
            return {}
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == cls.SCRIPT_CONFIG_NAME:
                    try:
                        value = ast.literal_eval(node.value)
                    except Exception:
                        return {}
                    return value if isinstance(value, dict) else {}
        return {}

    @classmethod
    def __replace_script_config(cls, script: str, script_config: Dict[str, Any]) -> str:
        pattern = cls.__script_config_pattern()
        formatted = pprint.pformat(script_config, width=100, sort_dicts=False)
        new_block = f"{cls.SCRIPT_CONFIG_START}\n{cls.SCRIPT_CONFIG_NAME} = {formatted}\n{cls.SCRIPT_CONFIG_END}"
        if pattern.search(script):
            return pattern.sub(new_block, script, count=1)
        return script

    @classmethod
    def __script_config_block(cls, script: str) -> str:
        match = cls.__script_config_pattern().search(str(script or ""))
        return match.group(1).strip() if match else ""

    @classmethod
    def __script_config_pattern(cls):
        return re.compile(
            rf"{re.escape(cls.SCRIPT_CONFIG_START)}\s*\n(.*?)\n\s*{re.escape(cls.SCRIPT_CONFIG_END)}",
            re.DOTALL
        )

    @classmethod
    def __script_config_field(cls, task_id: str, key: str, value: Any) -> Dict[str, Any]:
        model = cls.__script_config_model(task_id, key)
        label = f"脚本配置：{key}"
        if isinstance(value, bool):
            return {
                "component": "VCol",
                "props": {"cols": 12, "sm": 6, "md": 3},
                "content": [
                    {
                        "component": "VSwitch",
                        "props": {"model": model, "label": label}
                    }
                ]
            }
        if isinstance(value, (dict, list)):
            return {
                "component": "VCol",
                "props": {"cols": 12},
                "content": [
                    {
                        "component": "VTextarea",
                        "props": {
                            "model": model,
                            "label": label,
                            "rows": 4,
                            "auto-grow": True,
                            "hint": "对象/数组配置请填写 JSON",
                            "persistent-hint": True
                        }
                    }
                ]
            }
        input_type = "number" if isinstance(value, (int, float)) and not isinstance(value, bool) else "text"
        return {
            "component": "VCol",
            "props": {"cols": 12, "md": 4},
            "content": [
                {
                    "component": "VTextField",
                    "props": {
                        "model": model,
                        "label": label,
                        "type": input_type
                    }
                }
            ]
        }

    @classmethod
    def __script_config_model(cls, task_id: str, key: str) -> str:
        safe_key = re.sub(r"[^0-9A-Za-z_]", "_", str(key))
        return f"task_{task_id}_config_{safe_key}"

    @classmethod
    def __script_config_model_value(cls, value: Any) -> Any:
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, indent=2)
        return value

    @classmethod
    def __coerce_script_config_value(cls, value: Any, old_value: Any) -> Any:
        if isinstance(old_value, bool):
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes", "on", "y", "是", "开")
            return bool(value)
        if isinstance(old_value, int) and not isinstance(old_value, bool):
            try:
                return int(value)
            except (TypeError, ValueError):
                return old_value
        if isinstance(old_value, float):
            try:
                return float(value)
            except (TypeError, ValueError):
                return old_value
        if isinstance(old_value, (dict, list)):
            if isinstance(value, (dict, list)):
                return value
            text = str(value or "").strip()
            if not text:
                return old_value
            try:
                return json.loads(text)
            except Exception:
                try:
                    parsed = ast.literal_eval(text)
                except Exception:
                    return old_value
                return parsed if isinstance(parsed, type(old_value)) else old_value
        if old_value is None:
            text = str(value or "").strip()
            return None if text == "" else text
        return str(value)

    @classmethod
    def __task_lock(cls, task_id: str) -> threading.Lock:
        with cls._global_lock:
            if task_id not in cls._task_locks:
                cls._task_locks[task_id] = threading.Lock()
            return cls._task_locks[task_id]

    @classmethod
    def __new_task(cls) -> Dict[str, Any]:
        return {
            "id": uuid.uuid4().hex[:12],
            "name": "未命名任务",
            "enabled": False,
            "cron": "0 8 * * *",
            "type": "py",
            "timeout": cls.DEFAULT_TIMEOUT,
            "schedule_mode": "cron",
            "delay_seconds": cls.DEFAULT_DELAY_SECONDS,
            "run_count": cls.DEFAULT_RUN_COUNT,
            "run_interval_seconds": cls.DEFAULT_RUN_INTERVAL_SECONDS,
            "script": "",
            "updated_at": cls.__now_text()
        }

    @classmethod
    def __now_text(cls) -> str:
        return datetime.now(cls.DISPLAY_TIMEZONE).strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def __to_bool(value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on", "y", "是", "开"}
        return bool(value)

    @staticmethod
    def __safe_int(value: Any, default: int, min_value: Optional[int] = None) -> int:
        try:
            number = int(value)
        except (TypeError, ValueError):
            number = default
        if min_value is not None:
            number = max(number, min_value)
        return number

    @staticmethod
    def __last_non_empty_line(text: str) -> str:
        for line in reversed((text or "").splitlines()):
            line = line.strip()
            if line:
                return line
        return ""

    @staticmethod
    def __text_preview(text: str, limit: int = 1000) -> str:
        text = str(text or "").strip()
        if len(text) <= limit:
            return text
        return f"{text[:limit]}..."

    @classmethod
    def __format_runtime_detail(cls, stdout: str, stderr: str, limit: int = 4000) -> str:
        parts = []
        stdout = str(stdout or "").strip()
        stderr = str(stderr or "").strip()
        if stdout:
            parts.append(f"STDOUT:\n{stdout}")
        if stderr:
            parts.append(f"STDERR:\n{stderr}")
        return cls.__text_preview("\n\n".join(parts), limit=limit)

    @staticmethod
    def __normalize_type(value: Any) -> str:
        value = str(value or "py").strip()
        return "interface" if value in ("interface", "接口", "curl") else "py"

    @staticmethod
    def __type_text(value: Any) -> str:
        return "接口" if str(value or "") == "interface" else "py"

    @staticmethod
    def __status_text(status: str) -> str:
        return {
            "success": "成功",
            "failed": "失败",
            "warning": "警告",
            "timeout": "超时",
            "skipped": "跳过"
        }.get(status, status or "-")

    @staticmethod
    def __status_color(status: str) -> str:
        return {
            "success": "success",
            "failed": "error",
            "warning": "warning",
            "timeout": "error",
            "skipped": "default"
        }.get(status, "default")

    @staticmethod
    def __script_placeholder(task_type: Any) -> str:
        if str(task_type or "") == "interface":
            return "curl -s 'https://example.com/api'\\\n  -H 'accept: application/json'"
        return (
            "# MP_CONFIG_START\n"
            "MP_SCRIPT_CONFIG = {\n"
            "    \"table_id\": 16,\n"
            "    \"round_limit\": 3,\n"
            "    \"enabled\": True\n"
            "}\n"
            "# MP_CONFIG_END\n\n"
            "import json\n\n"
            "print(json.dumps({\n"
            "    \"_mp_script_result\": True,\n"
            "    \"status\": \"success\",\n"
            "    \"title\": \"任务执行完成\",\n"
            "    \"summary\": \"这里是执行摘要\",\n"
            "    \"detail\": \"这里是详细结果\",\n"
            "    \"notify\": True\n"
            "}, ensure_ascii=False))"
        )

    @staticmethod
    def __switch_col(model: str, label: str, hint: str = "") -> Dict[str, Any]:
        props = {"model": model, "label": label}
        if hint:
            props["hint"] = hint
            props["persistent-hint"] = True
        return {
            "component": "VCol",
            "props": {"cols": 12, "sm": 6, "md": 3},
            "content": [{"component": "VSwitch", "props": props}]
        }

    @staticmethod
    def __text_col(model: str, label: str, placeholder: str = "", input_type: str = "text") -> Dict[str, Any]:
        props = {"model": model, "label": label, "placeholder": placeholder}
        if input_type:
            props["type"] = input_type
        return {
            "component": "VCol",
            "props": {"cols": 12, "md": 6},
            "content": [{"component": "VTextField", "props": props}]
        }

    @staticmethod
    def __metric_card(label: str, value: str, color: str) -> Dict[str, Any]:
        return {
            "component": "VCol",
            "props": {"cols": 12, "sm": 6, "md": 3},
            "content": [
                {
                    "component": "VCard",
                    "props": {"variant": "tonal", "color": color},
                    "content": [
                        {
                            "component": "VCardText",
                            "content": [
                                {"component": "div", "props": {"class": "text-caption"}, "text": label},
                                {"component": "div", "props": {"class": "text-h5 font-weight-bold"}, "text": value}
                            ]
                        }
                    ]
                }
            ]
        }

    @staticmethod
    def __page_line(label: str, value: Any) -> Dict[str, Any]:
        return {
            "component": "div",
            "props": {"class": "d-flex justify-space-between text-body-2 mb-1"},
            "content": [
                {"component": "span", "props": {"class": "text-medium-emphasis"}, "text": str(label)},
                {"component": "span", "props": {"class": "font-weight-medium text-right ml-2"}, "text": str(value)}
            ]
        }

    @staticmethod
    def __api_button(
        text: str,
        icon: str,
        color: str,
        api: str,
        class_name: str = "",
        params: Optional[Dict[str, Any]] = None,
        variant: str = "flat"
    ) -> Dict[str, Any]:
        event_params = {"apikey": settings.API_TOKEN}
        if params:
            event_params.update(params)
        return {
            "component": "VBtn",
            "props": {
                "color": color,
                "variant": variant,
                "size": "small",
                "class": f"text-none {class_name}".strip(),
                "prepend-icon": icon
            },
            "text": text,
            "events": {
                "click": {
                    "api": api,
                    "method": "get",
                    "params": event_params
                }
            }
        }
