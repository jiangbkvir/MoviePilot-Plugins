import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
PLUGIN_PATH = ROOT / "plugins.v3" / "tanglottery" / "__init__.py"


def load_plugin_module():
    spec = importlib.util.spec_from_file_location("tanglottery_under_test", PLUGIN_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeResponse:
    def __init__(self, status_code=200, text="", payload=None, headers=None):
        self.status_code = status_code
        self.text = text
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class TangLotteryPostSpinTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_plugin_module()
        cls.plugin_class = cls.module.TangLottery

    def setUp(self):
        self.plugin = object.__new__(self.plugin_class)
        self.plugin._stop_event = self.module.threading.Event()

    def post(self, response):
        with patch.object(self.module.requests, "post", return_value=response):
            return self.plugin._TangLottery__post_spin(100, "c_secure_pass=ok")

    def test_401_is_auth_failure(self):
        result = self.post(FakeResponse(
            status_code=401,
            payload={
                "ret": -1,
                "msg": "Unauthenticated.",
                "data": {"guards": ["nexus-web"]}
            }
        ))
        self.assertEqual("auth_failed", result["kind"])

    def test_403_permission_is_not_auth_failure(self):
        result = self.post(FakeResponse(status_code=403, text="Access denied"))
        self.assertEqual("permission_denied", result["kind"])

    def test_403_waf_is_blocked(self):
        result = self.post(FakeResponse(
            status_code=403,
            text="<html>Cloudflare challenge</html>"
        ))
        self.assertEqual("blocked", result["kind"])

    def test_429_returns_retry_after(self):
        result = self.post(FakeResponse(
            status_code=429,
            headers={"retry-after": "12"}
        ))
        self.assertEqual("rate_limited", result["kind"])
        self.assertEqual(12, result["retry_after"])

    def test_quota_exhausted_message(self):
        result = self.post(FakeResponse(
            status_code=422,
            payload={
                "ret": -1,
                "msg": "您今天最多可抽奖 5 次，当前已抽 3 次，剩余 2 次。"
            }
        ))
        self.assertEqual("quota_exhausted", result["kind"])
        self.assertEqual(
            2,
            self.plugin_class._TangLottery__extract_remaining_from_message(
                result["message"]
            )
        )

    def test_insufficient_bonus_message(self):
        result = self.post(FakeResponse(
            status_code=422,
            payload={
                "ret": -1,
                "msg": "您的魔力值不足。本次参与 100 次抽奖共需 1000 魔力值，您当前仅有 500"
            }
        ))
        self.assertEqual("insufficient_bonus", result["kind"])

    def test_timeout_is_result_unknown(self):
        with patch.object(
            self.module.requests,
            "post",
            side_effect=self.module.requests.Timeout("timeout")
        ):
            result = self.plugin._TangLottery__post_spin(100, "c_secure_pass=ok")
        self.assertEqual("result_unknown", result["kind"])

    def test_5xx_is_result_unknown(self):
        result = self.post(FakeResponse(status_code=502, text="bad gateway"))
        self.assertEqual("result_unknown", result["kind"])

    def test_success_response(self):
        result = self.post(FakeResponse(
            status_code=200,
            payload={
                "ok": True,
                "draw_count": 100,
                "total_cost": 1000,
                "results": []
            }
        ))
        self.assertIsNone(result["kind"])

    def test_cost_per_draw_prefers_value_after_label(self):
        text = (
            "认领: [ 1/1000 ] 标题 简介 发布者 IMDB链接 0 3 130 212 (0 新) "
            "0 单次消耗：20000 魔力 · 今天还可以抽 500 次"
        )
        self.assertEqual(
            "20000",
            self.plugin_class._TangLottery__extract_number_near_label(text, "单次消耗")
        )

    def test_form_uses_site_cookie_and_exposes_auto_max(self):
        self.plugin._enabled = True
        self.plugin._target_count = 100
        self.plugin._auto_max = True
        self.plugin._cron = "10 2 * * *"
        self.plugin._notify = True
        form, model = self.plugin.get_form()
        self.assertNotIn("cookie", model)
        self.assertTrue(model["auto_max"])
        serialized = repr(form)
        self.assertNotIn("'model': 'cookie'", serialized)
        self.assertIn("'model': 'auto_max'", serialized)


class TangLotteryReconcileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_plugin_module()
        cls.plugin_class = cls.module.TangLottery

    def setUp(self):
        self.plugin = object.__new__(self.plugin_class)
        self.plugin._stop_event = self.module.threading.Event()

    def test_changed_remaining(self):
        infos = [{"error_kind": None, "remaining_count": 90, "current_magic_value": 900}]
        self.plugin._TangLottery__fetch_lottery_info = lambda cookie="": infos.pop(0)
        self.plugin._TangLottery__wait = lambda seconds: True
        state, info = self.plugin._TangLottery__reconcile_batch(10, 100, 1000, "cookie")
        self.assertEqual("changed", state)
        self.assertEqual(90, info["remaining_count"])

    def test_changed_magic_only(self):
        infos = [{"error_kind": None, "remaining_count": 100, "current_magic_value": 950}]
        self.plugin._TangLottery__fetch_lottery_info = lambda cookie="": infos.pop(0)
        self.plugin._TangLottery__wait = lambda seconds: True
        state, _ = self.plugin._TangLottery__reconcile_batch(10, 100, 1000, "cookie")
        self.assertEqual("changed", state)

    def test_unchanged_after_two_checks(self):
        infos = [
            {"error_kind": None, "remaining_count": 100, "current_magic_value": 1000},
            {"error_kind": None, "remaining_count": 100, "current_magic_value": 1000},
        ]
        self.plugin._TangLottery__fetch_lottery_info = lambda cookie="": infos.pop(0)
        self.plugin._TangLottery__wait = lambda seconds: True
        state, _ = self.plugin._TangLottery__reconcile_batch(10, 100, 1000, "cookie")
        self.assertEqual("unchanged", state)

    def test_stopped_wait(self):
        self.plugin._TangLottery__wait = lambda seconds: False
        state, _ = self.plugin._TangLottery__reconcile_batch(10, 100, 1000, "cookie")
        self.assertEqual("stopped", state)


class TangLotteryInfoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_plugin_module()
        cls.plugin_class = cls.module.TangLottery

    def setUp(self):
        self.plugin = object.__new__(self.plugin_class)

    def fetch(self, html):
        response = FakeResponse(status_code=200, text=html)
        with patch.object(self.module.requests, "get", return_value=response):
            return self.plugin._TangLottery__fetch_lottery_info(
                "c_secure_pass=valid-cookie"
            )

    def test_lottery_state_is_preferred(self):
        info = self.fetch(
            "<div>当前魔力：1000 今天还可以抽 90 次 单次消耗：999</div>"
            "<script>window.qqbotLotteryState = "
            '{"dailyDrawRemaining":500,"maxDrawCount":50,"costPerDraw":20000};'
            "</script>"
        )
        self.assertIsNone(info["error_kind"])
        self.assertEqual(500, info["remaining_count"])
        self.assertEqual(50, info["max_batch_count"])
        self.assertEqual(20000, info["cost_per_draw_value"])
        self.assertEqual("20000", info["cost_per_draw"])

    def test_page_text_is_fallback_when_state_missing(self):
        info = self.fetch(
            "<div>当前魔力：1000 今天还可以抽 7 次 单次消耗：20</div>"
        )
        self.assertIsNone(info["error_kind"])
        self.assertEqual(7, info["remaining_count"])
        self.assertIsNone(info["max_batch_count"])
        self.assertEqual(20, info["cost_per_draw_value"])

    def test_page_text_is_fallback_when_state_invalid(self):
        info = self.fetch(
            "<div>当前魔力：1000 今天还可以抽 3 次 单次消耗：10</div>"
            "<script>window.qqbotLotteryState = {broken};</script>"
        )
        self.assertIsNone(info["error_kind"])
        self.assertEqual(3, info["remaining_count"])
        self.assertIsNone(info["max_batch_count"])
        self.assertEqual(10, info["cost_per_draw_value"])


class TangLotteryTaskTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_plugin_module()
        cls.plugin_class = cls.module.TangLottery

    def setUp(self):
        self.plugin = object.__new__(self.plugin_class)
        self.plugin._target_count = 100
        self.plugin._auto_max = False
        self.plugin._notify = False
        self.plugin._lock = self.module.threading.Lock()
        self.plugin._stop_event = self.module.threading.Event()
        self.plugin._TangLottery__get_site_cookie = (
            lambda: "c_secure_pass=ok"
        )
        self.plugin.save_data = lambda key, value: None
        self.plugin.get_data = lambda key: None
        self.plugin._TangLottery__save_progress = lambda result: None
        self.plugin._TangLottery__save_task_state = lambda state: None
        self.plugin._TangLottery__sleep_between_requests = lambda: True
        self.plugin._TangLottery__wait = lambda seconds: True

    def preflight(self, remaining=100, magic=1000, cost=10, batch_max=100):
        return {
            "error_kind": None,
            "remaining_count": remaining,
            "max_batch_count": batch_max,
            "remaining_display": str(remaining),
            "current_magic": str(magic),
            "current_magic_value": magic,
            "cost_per_draw_value": cost
        }

    def run_task(self, preflight, spins, reconciles=None):
        self.plugin._TangLottery__preflight = lambda cookie: preflight
        self.plugin._TangLottery__post_spin = lambda count, cookie: spins.pop(0)
        if reconciles is not None:
            self.plugin._TangLottery__reconcile_batch = (
                lambda count, before_remaining, before_magic, cookie="": reconciles.pop(0)
            )
        return self.plugin.run_lottery_task()

    def run_task_recording_counts(self, preflight):
        counts = []
        self.plugin._TangLottery__preflight = lambda cookie: preflight

        def record_spin(count, cookie):
            counts.append(count)
            return {
                "kind": None,
                "message": "",
                "data": {"draw_count": count, "results": []}
            }

        self.plugin._TangLottery__post_spin = record_spin
        return self.plugin.run_lottery_task(), counts

    def test_preflight_auth_failure_does_not_draw(self):
        result = self.run_task(
            {
                "error_kind": "auth_failed",
                "message": "认证预检返回 HTTP 401",
                "remaining_count": None,
                "remaining_display": "-",
                "current_magic": "-",
                "current_magic_value": None
            },
            []
        )
        self.assertEqual("auth_failed", result["status"])
        self.assertEqual(0, result["batch_requests"])

    def test_zero_remaining_stops_before_draw(self):
        result = self.run_task(self.preflight(remaining=0), [])
        self.assertEqual("quota_exhausted", result["status"])
        self.assertEqual(0, result["completed_count"])

    def test_three_consecutive_auth_failures_break_circuit(self):
        self.plugin._target_count = 300
        spins = [
            {"kind": "auth_failed", "message": "HTTP 401"},
            {"kind": "auth_failed", "message": "HTTP 401"},
            {"kind": "auth_failed", "message": "HTTP 401"},
        ]
        result = self.run_task(self.preflight(remaining=300), spins)
        self.assertEqual("auth_failed", result["status"])
        self.assertIn("连续 3 次明确认证失败", result["message"])

    def test_timeout_result_is_not_counted_as_auth_failure(self):
        self.plugin._target_count = 300
        spins = [
            {"kind": "auth_failed", "message": "HTTP 401"},
            {"kind": "result_unknown", "message": "timeout"},
            {"kind": "auth_failed", "message": "HTTP 401"},
            {"kind": "auth_failed", "message": "HTTP 401"},
            {"kind": None, "message": "", "data": {"draw_count": 100, "results": []}},
            {"kind": None, "message": "", "data": {"draw_count": 100, "results": []}},
        ]
        reconciles = [
            ("changed", {
                "remaining_count": 200,
                "current_magic_value": 900
            })
        ]
        result = self.run_task(self.preflight(remaining=300), spins, reconciles)
        self.assertEqual("completed", result["status"])
        self.assertEqual(300, result["completed_count"])
        self.assertEqual(1, result["reconciled_count"])

    def test_unknown_batch_reconciled_by_page_change(self):
        spins = [{"kind": "result_unknown", "message": "timeout"}]
        reconciles = [
            ("changed", {
                "remaining_count": 0,
                "current_magic_value": 0
            })
        ]
        result = self.run_task(self.preflight(remaining=100), spins, reconciles)
        self.assertEqual("completed", result["status"])
        self.assertEqual(100, result["completed_count"])
        self.assertEqual(1, result["batch_requests"])
        self.assertEqual(1, result["reconciled_count"])
        self.assertEqual(1000, result["total_cost"])

    def test_unknown_batch_stops_after_one_retry(self):
        spins = [
            {"kind": "result_unknown", "message": "timeout"},
            {"kind": "result_unknown", "message": "timeout"},
        ]
        reconciles = [
            ("unchanged", {}),
            ("unchanged", {}),
        ]
        result = self.run_task(self.preflight(remaining=100), spins, reconciles)
        self.assertEqual("result_unknown", result["status"])
        self.assertEqual(0, result["completed_count"])
        self.assertIn("两次结果均无法确认", result["message"])

    def test_stop_event_interrupts_between_batches(self):
        self.plugin._target_count = 200
        self.plugin._TangLottery__sleep_between_requests = lambda: False
        spins = [
            {"kind": None, "message": "", "data": {"draw_count": 100, "results": []}},
        ]
        result = self.run_task(self.preflight(remaining=200), spins)
        self.assertEqual("interrupted", result["status"])
        self.assertEqual(100, result["completed_count"])

    def test_auto_max_is_capped_by_server_remaining(self):
        self.plugin._target_count = 2000
        self.plugin._auto_max = True
        result, counts = self.run_task_recording_counts(
            self.preflight(remaining=500, batch_max=100)
        )
        self.assertEqual("completed", result["status"])
        self.assertTrue(result["auto_max"])
        self.assertEqual(500, result["target_count"])
        self.assertEqual(500, result["completed_count"])
        self.assertEqual([100, 100, 100, 100, 100], counts)

    def test_batch_never_exceeds_server_batch_max(self):
        self.plugin._target_count = 2000
        self.plugin._auto_max = True
        result, counts = self.run_task_recording_counts(
            self.preflight(remaining=500, batch_max=50)
        )
        self.assertEqual("completed", result["status"])
        self.assertEqual(500, result["completed_count"])
        self.assertEqual(10, len(counts))
        self.assertTrue(all(count == 50 for count in counts))

    def test_manual_target_is_not_exceeded(self):
        self.plugin._target_count = 100
        self.plugin._auto_max = False
        result, counts = self.run_task_recording_counts(
            self.preflight(remaining=500, batch_max=100)
        )
        self.assertEqual("completed", result["status"])
        self.assertEqual(100, result["completed_count"])
        self.assertEqual([100], counts)

    def test_quota_message_shrinks_batch_without_exceeding_remaining(self):
        self.plugin._target_count = 2000
        self.plugin._auto_max = True
        counts = []

        def spin(count, cookie):
            counts.append(count)
            if len(counts) == 1:
                return {
                    "kind": "quota_exhausted",
                    "message": "今天最多可抽奖 100 次，当前已抽 50 次，剩余 50 次。"
                }
            return {
                "kind": None,
                "message": "",
                "data": {"draw_count": count, "results": []}
            }

        self.plugin._TangLottery__preflight = (
            lambda cookie: self.preflight(remaining=80, batch_max=100)
        )
        self.plugin._TangLottery__post_spin = spin
        result = self.plugin.run_lottery_task()
        self.assertEqual([80, 50], counts)
        self.assertEqual(50, result["completed_count"])
        self.assertEqual("quota_exhausted", result["status"])

    def test_runtime_ignores_legacy_plugin_cookie(self):
        self.plugin._cookie = "c_secure_pass=old-plugin-cookie"
        self.plugin._TangLottery__get_site_cookie = lambda: ""
        self.plugin._TangLottery__preflight = (
            lambda cookie: self.fail("无站点 Cookie 时不应发起认证预检")
        )
        result = self.plugin.run_lottery_task()
        self.assertEqual("config_error", result["status"])


if __name__ == "__main__":
    unittest.main()
