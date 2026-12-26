"""Only local SQLite, generated accounts, mock transports and in-process worker functions."""
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from flask import Flask

from core.orders import Attempt, InvalidOrder, OrderRequest
from services.orders import execute, simulate, submit_confirmed
from services.orders_guard import CONFIRM_TTL, DUPLICATE_TTL, OrderConflict, OrderGuard
from tui_utils.orders import manual_order, reset_selection
from utils.ticket.check import get_ticket_type_list, get_purchaser_list
from utils.ticket.purchase import classify_response
from webui.api.order_api import order_bp
from webui.workers.presale_worker import presale_worker
from webui.workers.resale_worker import resale_worker


def response(code=200, **fields):
    value = mock.Mock(status_code=code)
    value.json.return_value = fields
    return value


class OrderTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.data = dict(env_file="environment_fixture.json", event_id="event_a", ticket_id="ticket_a",
                         purchaser_ids="buyer_one,buyer_two", count=2, order_mode="combined", use_proxy=False)
        self.order = OrderRequest.parse(self.data)
        self.path = self.root / self.order.env_file
        self.account = "fixture-login"
        self.path.write_text(json.dumps({"cookie": {"token": self.account}}), encoding="utf-8")
        self.app = Flask(__name__)
        self.app.config.update(DATA_ROOT=self.root, TESTING=True)
        self.app.register_blueprint(order_bp, url_prefix="/api/order")
        self.client = self.app.test_client()
        self.session_factory = self.enterContext(mock.patch("services.orders.env_to_request_session"))
        self.session = self.session_factory.return_value
        self.session.get.side_effect = self.query
        self.session.post.return_value = response(isSuccess=True, result={"orderInfo": "sensitive-order"})
        self.notifier = self.enterContext(mock.patch("webui.workers.orders.create_notifier_from_config"))
        self.notifier.return_value.enabled = False
        self.stop = mock.Mock()
        self.stop.wait.return_value = self.stop.is_set.return_value = False

    def query(self, url, params=None, **kwargs):
        if params:
            return response(result={"ticketTypeList": [{"id": "ticket_a", "remainderNum": 2}]})
        return response(result={"list": [{"id": "buyer_one"}, {"id": "buyer_two"}]})

    def preview(self):
        r = self.client.post("/api/order/test", json=self.data)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.json["data"]["status"], "simulated")
        return {**self.data, "confirmation_token": r.json["data"]["confirmation_token"], "confirmed": True}

    def submit(self, data):
        return self.client.post("/api/order/submit", json=data)

    def test_simulation_and_validation_do_not_create_sessions(self):
        self.preview()
        for args in ({"count": True}, {"count": 2.5}, {"count": 0}, {"count": 201},
                     {"order_mode": "x"}, {"env_file": "../bad.json"}, {"ticket_id": ""},
                     {"purchaser_ids": ["x"]}, {"purchaser_ids": "x,x"}, {"use_proxy": "false"}):
            with self.subTest(args=args):
                r = self.client.post("/api/order/test", json={**self.data, **args})
                self.assertEqual(r.status_code, 400)
        self.session_factory.assert_not_called()

    def test_params_account_intent_expiry_and_one_use(self):
        payload = self.preview()
        for override in ({"confirmed": False}, {"confirmed": 1}, {"confirmation_token": None},
                         {"ticket_id": "changed"}, {"event_id": "changed"}, {"use_proxy": True},
                         {"order_mode": "separate"}, {"purchaser_ids": "buyer_two,buyer_one"}):
            self.assertEqual(self.submit({**payload, **override}).status_code, 409)
        self.session_factory.assert_not_called()
        result = self.submit(payload)
        self.assertEqual(result.json["data"]["completed_count"], 2)
        self.assertNotIn("sensitive-order", result.text)
        self.assertNotIn("buyer", result.text)
        self.assertEqual(self.submit(payload).status_code, 409)
        self.assertEqual(self.submit(self.preview()).status_code, 409)
        self.session_factory.assert_called_once()
        self.session.post.assert_called_once()
        self.assertEqual(self.session.post.call_args.kwargs["json"]["count"], 2)
        self.assertFalse(self.session.post.call_args.kwargs["allow_redirects"])
        self.assertFalse(self.session_factory.call_args.kwargs["use_app_proxy"])

        now = 1.0
        guard = OrderGuard(self.root, clock=lambda: now)
        token = guard.issue(self.order, self.account)
        with self.assertRaises(OrderConflict):
            guard.consume(self.order, "other", token)
        now += CONFIRM_TTL
        with self.assertRaises(OrderConflict):
            guard.consume(self.order, self.account, token)
        raw = guard.path.read_bytes()
        for value in (self.account, token, "buyer_one", "sensitive-order"):
            self.assertNotIn(value.encode(), raw)

    def test_concurrent_calls_have_one_winner(self):
        token = simulate(self.order, self.root)["confirmation_token"]

        def submit(i):
            try:
                return submit_confirmed(self.order, self.root, token, True).status
            except OrderConflict:
                return "conflict"

        with ThreadPoolExecutor(max_workers=4) as pool:
            answers = list(pool.map(submit, range(4)))
        self.assertCountEqual(answers, ["success"] + ["conflict"] * 3)
        self.session.post.assert_called_once()

    def test_ambiguous_submission_blocks_retries_and_regrouping(self):
        self.session.post.side_effect = TimeoutError("sensitive-order")
        result = self.submit(self.preview())
        self.assertEqual(result.json["data"]["status"], "needs_review")
        self.assertNotIn("sensitive-order", result.text)
        self.data.update(order_mode="separate", purchaser_ids="buyer_two,buyer_one")
        self.assertEqual(self.submit(self.preview()).status_code, 409)
        self.session.post.assert_called_once()

    def test_stale_hold_expires_without_replaying(self):
        now = 100
        guard = OrderGuard(self.root, clock=lambda: now)
        owner = guard.claim(self.order, self.account, self.order.purchaser_ids)
        with self.assertRaises(OrderConflict):
            guard.claim(self.order, self.account, self.order.purchaser_ids)
        now += DUPLICATE_TTL + 1
        current = guard.claim(self.order, self.account, self.order.purchaser_ids)
        self.assertNotEqual(owner, current)
        self.session.post.assert_not_called()

    def test_unauthorized_marks_only_current_account_expired(self):
        self.session.post.return_value = response(401)
        result = self.submit(self.preview()).json["data"]
        self.assertEqual(result["results"][0]["status"], "restricted")
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["login_state"], "expired")
        with self.assertRaises(InvalidOrder):
            simulate(self.order, self.root)
        self.session.post.assert_called_once()

    def test_mismatched_buyers_and_ticket_are_rejected_before_post(self):
        self.data["ticket_id"] = "wrong_ticket"
        self.assertEqual(self.submit(self.preview()).status_code, 400)
        self.data.update(ticket_id="ticket_a", purchaser_ids="buyer_one,unknown_buyer")
        self.assertEqual(self.submit(self.preview()).status_code, 400)
        self.session.get.side_effect = None
        self.session.get.return_value = response(401)
        result = self.submit(self.preview())
        self.assertEqual(result.status_code, 401)
        self.assertEqual(result.json["code"], "login_expired")
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["login_state"], "expired")
        self.session.post.assert_not_called()

    def test_sale_and_limit_checks_reject_before_post(self):
        self.session.get.side_effect = None
        for fields in ({"sellEndTime": 1}, {"sellStartTime": 9_000_000_000_000}, {"purchaseNum": 1}):
            self.session.get.return_value = response(ticketTypeList=[{"id": "ticket_a", **fields}])
            self.assertEqual(self.submit(self.preview()).status_code, 400)
        self.session.post.assert_not_called()

    def test_response_classification(self):
        for reply, outcome in [
            (response(429), "restricted"), (response(403), "restricted"),
            (response(503), "unknown"), (response(302), "unknown"), (response(), "unknown"),
            (response(isSuccess=False, message="请求频繁"), "restricted"),
            (response(isSuccess=False, message="限购"), "failed"),
            (response(isSuccess=False, message="提交超时"), "unknown"),
            (response(isSuccess=False, message="通道拥挤"), "retryable"),
            (response(isSuccess=True), "success"),
        ]:
            self.assertEqual(classify_response(reply).outcome, outcome)
        reply = response()
        reply.json.side_effect = ValueError
        self.assertEqual(classify_response(reply).outcome, "unknown")

    def test_only_explicit_temporary_refusals_can_retry(self):
        with mock.patch("services.orders.submit_once", return_value=Attempt("retryable", "暂未受理")) as post:
            result = execute(self.order, self.session, OrderGuard(self.root), self.account,
                             attempts=100, delay=0, stop_event=self.stop)
            self.assertEqual(result.status, "error")
            self.assertEqual(post.call_count, 3)
            self.assertEqual(self.stop.wait.call_args_list, [mock.call(2.0), mock.call(4.0)])

    def test_split_ambiguous_second_order_stops_immediately(self):
        self.session.post.side_effect = [response(isSuccess=True), TimeoutError(), response(isSuccess=True)]
        order = replace(self.order, mode="separate", count=3, purchaser_ids=("a", "b", "c"))
        result = execute(order, self.session, OrderGuard(self.root), self.account, attempts=3, stop_event=self.stop)
        self.assertEqual((result.status, result.completed_count, result.target_count), ("needs_review", 1, 3))
        self.assertEqual([c.kwargs["json"]["purchaserIds"] for c in self.session.post.call_args_list], ["a", "b"])

    @mock.patch("webui.workers.orders.time.time", return_value=1_800_000_000)
    def test_worker_reports_partial_success_without_sensitive_log_data(self, clock):
        self.session.post.side_effect = [response(isSuccess=True), response(403)]
        events = []
        presale_worker({**self.data, "_data_root": self.root, "presale_mode": "split",
                        "manual_start_time_ms": 1_800_000_000_000},
                       "presale_test", events.append, self.stop)
        self.assertEqual(events[-1]["status"], "partial_success")
        self.assertEqual((events[-1]["completed_count"], events[-1]["target_count"]), (1, 2))
        self.assertEqual(events[-2]["completed_count"], 1)
        self.assertEqual(self.session.post.call_count, 2)
        log = (self.root / "webui/logs/presale_presale_test.log").read_text(encoding="utf-8")
        self.assertNotIn("buyer_", log + str(events))
        self.assertNotIn(self.account, log + str(events))

    def test_resale_requires_stock_and_uses_combined_target(self):
        self.notifier.return_value.enabled = True
        self.notifier.return_value.notify_purchase_success.side_effect = RuntimeError("secret")
        events = []
        resale_worker({**self.data, "_data_root": self.root, "ticket_count": 2}, "merge", events.append, self.stop)
        self.assertEqual(events[-1]["status"], "success")
        self.assertEqual((events[-1]["completed_count"], events[-1]["target_count"]), (1, 1))
        self.assertEqual(self.session.post.call_args.kwargs["json"]["count"], 2)
        self.assertEqual(self.session.get.call_count, 2)
        self.notifier.return_value.notify_purchase_success.assert_called_once()
        self.assertNotIn("sensitive-order", str(self.notifier.mock_calls))

    def test_worker_stops_without_post_on_access_denial_or_cancellation(self):
        events = []
        self.session.get.side_effect = None
        self.session.get.return_value = response(403)
        resale_worker({**self.data, "_data_root": self.root, "ticket_count": 2}, "deny", events.append, self.stop)
        self.assertEqual(events[-1]["status"], "error")
        self.session.get.assert_called_once()
        self.stop.is_set.return_value = True
        presale_worker({**self.data, "_data_root": self.root}, "cancel", events.append, self.stop)
        self.assertEqual(events[-1]["status"], "stopped")
        self.session.post.assert_not_called()

    def test_login_expired_in_successful_http_response_blocks_order(self):
        self.session.get.side_effect = None
        self.session.get.return_value = response(isSuccess=False, message="登录已过期，请重新登录")
        result = self.submit(self.preview())
        self.assertEqual((result.status_code, result.json["code"]), (401, "login_expired"))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["login_state"], "expired")
        self.session.post.assert_not_called()
        self.assertTrue(classify_response(self.session.get.return_value).expired)

    def test_worker_rejects_legacy_missing_event_and_stops_during_wait(self):
        events = []
        config = {**self.data, "_data_root": self.root, "manual_start_time_ms": 9_000_000_000_000}
        presale_worker({**config, "event_id": ""}, "legacy", events.append, self.stop)
        self.assertEqual(events[-1]["status"], "error")
        self.assertIn("活动 ID", events[-1]["message"])
        self.session_factory.assert_not_called()
        self.stop.wait.side_effect = lambda _: setattr(self.stop.is_set, "return_value", True)
        presale_worker(config, "wait", events.append, self.stop)
        self.assertEqual([x["status"] for x in events[-2:]], ["waiting", "stopped"])
        self.session.post.assert_not_called()

    @mock.patch("webui.workers.orders.time.time", return_value=1_800_000_000)
    def test_positive_offset_prepares_then_waits_for_sale(self, clock):
        events = []
        start_ms = 1_800_000_010_000

        def advance(seconds):
            self.session.post.assert_not_called()
            clock.return_value += seconds
            return False

        self.stop.wait.side_effect = advance
        presale_worker({**self.data, "_data_root": self.root, "manual_start_time_ms": start_ms,
                        "time_offset": 60}, "early", events.append, self.stop)
        self.assertEqual(events[0]["status"], "waiting")
        self.assertEqual(events[-1]["status"], "success")
        self.stop.wait.assert_called_once_with(10.0)
        self.session.post.assert_called_once()

    @mock.patch("services.orders.parent_process")
    def test_dead_supervisor_stops_submissions_after_backoff(self, parent):
        parent.return_value.is_alive.side_effect = [True, False]
        self.session.post.return_value = response(isSuccess=False, message="通道拥挤")
        result = execute(self.order, self.session, OrderGuard(self.root), self.account,
                         attempts=3, stop_event=self.stop)
        self.assertEqual(result.status, "stopped")
        self.session.post.assert_called_once()

    def test_worker_account_change_prevents_submission(self):
        events = []

        def change_login(*args, **kwargs):
            self.path.write_text(json.dumps({"cookie": {"token": "new"}}), encoding="utf-8")
            return self.query(*args, **kwargs)

        self.session.get.side_effect = change_login
        resale_worker({**self.data, "_data_root": self.root, "ticket_count": 2},
                      "changed", events.append, self.stop)
        self.assertEqual(events[-1]["status"], "error")
        self.session.post.assert_not_called()

    def test_account_change_between_batches_halts_remaining_submissions(self):
        def change_login(delay):
            self.path.write_text(json.dumps({"cookie": {"token": "new"}}), encoding="utf-8")
            return False

        self.stop.wait.side_effect = change_login
        result = execute(replace(self.order, mode="separate"), self.session, OrderGuard(self.root),
                         self.account, attempts=3, stop_event=self.stop)
        self.assertEqual((result.status, result.completed_count), ("partial_success", 1))
        self.session.post.assert_called_once()

    def test_query_shapes_and_redaction(self):
        self.session.get.side_effect = None
        self.session.get.return_value = response(result={"ticketMain": {"ticketTypeList": [{"id": 5}]}})
        self.assertEqual(get_ticket_type_list(self.session, "e", 0)["ticketTypeList"], [{"id": 5}])
        buyer = {"id": "p", "realname": "X", "idcard": "111122223333", "mobile": "123456"}
        self.session.get.return_value = response(result={"list": [buyer]})
        self.assertEqual(get_purchaser_list(self.session, 0), [buyer])
        with mock.patch("utils.env2sess.env_to_request_session", return_value=self.session), \
                mock.patch("utils.ticket.check.time.sleep"):
            result = self.client.post("/api/order/purchasers", json=self.data)
        self.assertEqual(result.json["data"]["purchasers"][0]["idcard"], "****3333")
        self.assertNotIn("mobile", result.text)

    def test_terminal_requires_confirmation_preserves_count_and_clears_selections(self):
        app = mock.Mock()
        app.order_config = {**self.data, "ticket_count": 2, "ticket_info": {"id": "ticket_a", "realnameAuth": True}}
        with self.app.app_context(), mock.patch("tui_utils.orders.Prompt.ask", side_effect=["n", "", "y", ""]):
            manual_order(app)
            self.session_factory.assert_not_called()
            manual_order(app)
        self.assertEqual(self.session.post.call_args.kwargs["json"]["count"], 2)
        reset_selection(app.order_config, "environment_b.json")
        for key in ("ticket_info", "purchaser_ids", "event_id"):
            self.assertIsNone(app.order_config[key])
        self.assertEqual(app.order_config["ticket_count"], 1)

    def test_terminal_switches_do_not_keep_previous_selection(self):
        from cli.terminal import TUIApp
        from tui import TUIApp as Launcher
        from tui_utils.order_test import select_env_for_order, select_event

        self.assertIs(Launcher, TUIApp)
        app = Launcher()
        app.console = mock.Mock()
        app.order_config.update(ticket_info={"id": "old"}, purchaser_ids="previous", ticket_count=2)
        with self.app.app_context(), mock.patch("tui_utils.order_test.Prompt.ask", side_effect=["1", ""]):
            select_env_for_order(app)
        self.assertEqual(app.order_config["env_file"], self.path.name)
        self.assertIsNone(app.order_config["purchaser_ids"])
        app.order_config.update(ticket_info={"id": "old"}, purchaser_ids="previous", ticket_count=2)
        with mock.patch("tui_utils.order_test.Prompt.ask", side_effect=["new_event", ""]):
            select_event(app)
        self.assertEqual(app.order_config["event_id"], "new_event")
        self.assertIsNone(app.order_config["ticket_info"])
        self.assertIsNone(app.order_config["purchaser_ids"])
        self.assertEqual(app.order_config["ticket_count"], 1)
