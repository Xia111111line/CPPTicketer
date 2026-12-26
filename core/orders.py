"""Validated order intent and safe, transport-independent outcomes."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_MODES = {"merge": "combined", "combined": "combined", "split": "separate", "separate": "separate"}


class InvalidOrder(ValueError):
    """A message suitable for the caller, without upstream data."""


class LoginExpired(InvalidOrder):
    def __init__(self):
        super().__init__("账号登录已过期，请重新登录")


def _identifier(value, label):
    if type(value) not in (str, int) or not _ID.fullmatch(str(value).strip()):
        raise InvalidOrder(f"{label}无效")
    return str(value).strip()


@dataclass(frozen=True)
class OrderRequest:
    env_file: str
    event_id: str
    ticket_id: str
    purchaser_ids: tuple[str, ...] = field(repr=False)
    count: int
    mode: str
    use_proxy: bool

    @classmethod
    def parse(cls, data, *, allow_anonymous=False, allow_missing_event=False):
        if not isinstance(data, dict):
            raise InvalidOrder("请提交订单对象")
        env_file = data.get("env_file")
        if not isinstance(env_file, str) or not re.fullmatch(r"environment_[a-zA-Z0-9_-]+\.json", env_file):
            raise InvalidOrder("环境文件名无效")
        ticket = _identifier(data.get("ticket_id"), "票种 ID")
        event = data.get("event_id")
        if allow_missing_event and event in ("", None):
            event = ""
        else:
            event = _identifier(event, "活动 ID")
        count = data.get("count")
        if isinstance(count, str) and re.fullmatch(r"[0-9]{1,3}", count):
            count = int(count)
        if type(count) is not int or not 1 <= count <= 200:
            raise InvalidOrder("购买数量须为 1 到 200 的整数")
        raw = data.get("purchaser_ids")
        if isinstance(raw, str):
            raw = [s for s in re.split(r"[,，\s]+", raw.strip()) if s]
        if raw is None and allow_anonymous:
            raw = []
        if not isinstance(raw, (tuple, list)):
            raise InvalidOrder("请提供购买人列表")
        buyers = tuple(_identifier(value, "购买人 ID") for value in raw)
        if len(buyers) != len(set(buyers)):
            raise InvalidOrder("请不要重复选择购买人")
        if len(buyers) != count and (buyers or not allow_anonymous):
            raise InvalidOrder("购买人数必须与购票数量一致")
        mode = _MODES.get(str(data.get("order_mode", "combined")))
        if not mode or (not buyers and mode == "separate"):
            raise InvalidOrder("订单模式无效，无实名购买人时请合并提交")
        proxy = data.get("use_proxy", True)
        if not isinstance(proxy, bool):
            raise InvalidOrder("请确认代理选项")
        return cls(env_file, event, ticket, buyers, count, mode, proxy)

    def batches(self):
        if self.mode == "combined":
            yield self.purchaser_ids, self.count
        else:
            for buyer in self.purchaser_ids:
                yield (buyer,), 1


@dataclass(frozen=True)
class Attempt:
    outcome: str
    message: str
    expired: bool = False


@dataclass(frozen=True)
class OrderResult:
    status: str
    message: str
    completed_count: int
    target_count: int
    results: tuple[dict, ...] = ()

    def public(self):
        return {
            "status": self.status, "message": self.message,
            "completed_count": self.completed_count, "target_count": self.target_count,
        }
