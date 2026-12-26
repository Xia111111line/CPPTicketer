"""Offline load test of validation, confirmation and duplicate protection.

Only generated data and a temporary SQLite database are used. No account
file, ticket platform, live order client or payment service is involved.
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
from time import perf_counter

from core.orders import OrderRequest
from services.orders_guard import OrderConflict, OrderGuard


def stress_test(orders=100, workers=4, buyers=2):
    """Race two independent confirmations per intent. Exactly one must succeed."""
    if not (1 <= orders <= 10000 and 1 <= workers <= 32 and 1 <= buyers <= 200):
        raise ValueError("模拟订单数须为 1–10000，并发数须为 1–32，人数须为 1–200")

    with TemporaryDirectory(prefix="cpp-offline-") as root:
        # Freeze lease expiry so a long benchmark never counts a legitimate re-entry.
        guard = OrderGuard(root, clock=lambda: 0)

        def attempt(index):
            request = OrderRequest.parse(
                {
                    "env_file": "environment_simulation.json",
                    "event_id": "demo",
                    "ticket_id": f"mock-{index}",
                    "count": buyers,
                    "purchaser_ids": [f"buyer-{i}" for i in range(buyers)],
                }
            )
            account = "fictional"
            token = guard.issue(request, account)
            try:
                guard.consume(request, account, token)
                owner = guard.claim(request, account, request.purchaser_ids)
            except OrderConflict:
                return None
            guard.finish(owner, "success")
            return index

        start = perf_counter()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = Counter(pool.map(attempt, (i // 2 for i in range(orders * 2))))
        elapsed = perf_counter() - start
        rejected = results.pop(None, 0)
        if rejected != orders or any(results[i] != 1 for i in range(orders)):
            raise RuntimeError("并发去重验证失败，请检查本地订单保护逻辑")
        return {"success": len(results), "duplicates": rejected, "elapsed": elapsed}


def main():
    parser = argparse.ArgumentParser(description="离线测试订单校验与并发去重，不发送网络请求或真实订单")
    parser.add_argument("--orders", type=int, default=100, help="模拟订单数，每个订单重复尝试一次")
    parser.add_argument("--workers", type=int, default=4, help="并发线程数")
    parser.add_argument("--buyers", type=int, default=2, help="每个模拟订单的购买人数")
    args = parser.parse_args()
    try:
        result = stress_test(**vars(args))
    except ValueError as exc:
        parser.error(str(exc))
    print(
        f"离线模拟通过 {result['success']} 单，阻止重复 {result['duplicates']} 次，"
        f"耗时 {result['elapsed']:.2f} 秒，未发送真实订单。"
    )


if __name__ == "__main__":
    main()
