"""Optional Tk account manager and ticket browser with local-only simulation."""

import re
import sys
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.orders import InvalidOrder
from legacy import tk_model
from services import queries
from services.privacy import public_header
from utils.env2sess import generate_environment_file
from utils.user.check import check_if_user_exists
from utils.user.login import get_login_code
from webui.security import ENV_FILENAME_RE, data_root


def _bar(parent):
    frame = ttk.Frame(parent)
    frame.pack(fill="x", pady=6)
    return frame


def _label(parent, text):
    ttk.Label(parent, text=text).pack(side="left", padx=5)


def _entry(parent, label, variable, width, **options):
    _label(parent, label)
    entry = ttk.Entry(parent, textvariable=variable, width=width, **options)
    entry.pack(side="left", padx=4)
    return entry


def _table(parent, columns, *, height=6, multiple=False):
    frame = ttk.Frame(parent)
    frame.pack(expand=True, fill="both", pady=5)
    table = ttk.Treeview(
        frame,
        columns=tuple(columns),
        show="headings",
        height=height,
        selectmode="extended" if multiple else "browse",
    )
    for title, width in columns.items():
        table.heading(title, text=title)
        table.column(title, width=width)
    scroll = ttk.Scrollbar(frame, command=table.yview)
    table.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    table.pack(expand=True, fill="both")
    return table


def _time(value):
    if not value:
        return "—"
    try:
        return datetime.fromtimestamp(int(value) / 1000).strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError, OverflowError, OSError):
        return "—"


class App:
    def __init__(self, root):
        root.title("CPPTicketer · 旧版 Tk 客户端")
        root.geometry("1020x790")
        self.root = root
        self.name = tk.StringVar()
        self.version = None
        self.event = tk.StringVar()
        self.count = tk.StringVar(value="1")
        self.split = tk.BooleanVar()
        self.result = tk.StringVar()
        self.summary = tk.StringVar()
        self.description = tk.StringVar()
        self.proxy = tk.StringVar()
        self.clear_proxy = tk.BooleanVar()
        self.fields = {}
        self.tickets = {}
        self.buyers = {}

        bar = _bar(root)
        _label(bar, "当前账号")
        self.accounts = ttk.Combobox(bar, state="readonly", textvariable=self.name, width=44)
        self.accounts.pack(side="left", padx=5)
        self.accounts.bind("<<ComboboxSelected>>", lambda _: self.run(self.select_account))
        self.button(bar, "刷新账号", self.load_env_files)
        self.button(bar, "创建虚拟环境", self.create_virtual_device)

        tabs = ttk.Notebook(root)
        tabs.pack(expand=True, fill="both", padx=10, pady=8)
        account_tab = ttk.Frame(tabs, padding=12)
        order_tab = ttk.Frame(tabs, padding=12)
        tabs.add(account_tab, text="环境管理")
        tabs.add(order_tab, text="票务查询、购买人和模拟下单")
        self.build_account_tab(account_tab)
        self.build_order_tab(order_tab)
        self.event.trace_add("write", self.reset_order)
        self.run(self.load_env_files)

    def run(self, action):
        try:
            action()
        except (InvalidOrder, queries.QueryError) as exc:
            messagebox.showwarning("操作未完成", str(exc))
        except FileExistsError:
            messagebox.showwarning("无法创建", "环境名称已存在")
        except Exception:
            # Never expose account file contents or provider request URLs.
            messagebox.showerror("操作未完成", "请检查输入、账号文件、网络连接和服务状态")

    def button(self, bar, text, action):
        ttk.Button(bar, text=text, command=lambda: self.run(action)).pack(side="left", padx=5)

    def build_account_tab(self, parent):
        ttk.Label(parent, textvariable=self.summary).pack(anchor="w", pady=10)
        actions = _bar(parent)
        self.button(actions, "短信登录", self.login)
        self.button(actions, "刷新凭据", self.refresh_cookie)
        self.button(actions, "删除环境", self.delete_env)
        self.header_frame = ttk.LabelFrame(parent, text="设备设置", padding=6)
        self.header_frame.pack(fill="x", pady=12)
        bar = _bar(parent)
        _entry(bar, "新代理地址（留空保留原设置）", self.proxy, 44, show="*")
        ttk.Checkbutton(bar, text="清除代理", variable=self.clear_proxy).pack(side="left")
        self.button(_bar(parent), "保存修改", self.save_env_changes)

    def build_order_tab(self, parent):
        search = _bar(parent)
        self.city = tk.StringVar(value="310100")
        self.keyword = tk.StringVar(value="comicup")
        _entry(search, "城市代码", self.city, 10)
        _entry(search, "活动关键词", self.keyword, 24)
        self.button(search, "搜索活动", self.search_events)
        self.events = _table(
            parent, {"活动 ID": 90, "名称": 310, "类型": 80, "城市": 100, "入场时间": 160}, height=4
        )
        self.events.bind("<<TreeviewSelect>>", lambda _: self.run(self.choose_event))
        actions = _bar(parent)
        _entry(actions, "活动 ID", self.event, 16)
        self.button(actions, "查询票档", self.get_ticket_list)
        self.button(actions, "获取购买人", self.get_purchaser_list)
        _label(actions, "实名票请在下表选择购买人，可按 Ctrl 多选")
        self.ticket_tree = _table(
            parent,
            {
                "票档 ID": 80,
                "票档名称": 200,
                "价格（元）": 90,
                "余票": 60,
                "实名": 60,
                "限购": 60,
                "开售时间": 160,
            },
            height=4,
        )
        self.ticket_tree.bind("<<TreeviewSelect>>", lambda _: self.show_ticket_info())
        ttk.Label(parent, textvariable=self.description, wraplength=920).pack(anchor="w")
        self.buyer_tree = _table(
            parent, {"购买人 ID": 120, "姓名": 140, "证件尾号": 160}, height=4, multiple=True
        )
        self.buyer_tree.bind("<<TreeviewSelect>>", lambda _: self.result.set(""))
        bar = _bar(parent)
        _entry(bar, "票数", self.count, 8)
        ttk.Checkbutton(bar, text="分开模拟", variable=self.split).pack(side="left")
        self.button(bar, "模拟下单", self.test_purchase)
        _label(bar, "仅校验本地参数，不发送订单请求")
        ttk.Label(parent, textvariable=self.result).pack(anchor="w", pady=6)
        for option in (self.count, self.split):
            option.trace_add("write", lambda *_: self.result.set(""))

    def account(self):
        if not self.version:
            raise InvalidOrder("请先选择有效账号")
        return tk_model.read_env(self.name.get(), self.version)[0]

    def load_env_files(self):
        names = sorted(
            p.name
            for p in data_root().glob("environment_*.json")
            if ENV_FILENAME_RE.fullmatch(p.name) and not p.is_symlink() and p.is_file()
        )
        self.accounts.configure(values=names)
        if self.name.get() not in names:
            self.name.set("")
        self.select_account()

    def select_account(self):
        self.version = None
        self.events.delete(*self.events.get_children())
        self.event.set("")
        self.summary.set("请选择有效账号")
        self.proxy.set("")
        self.clear_proxy.set(False)
        self.fields.clear()
        for widget in self.header_frame.winfo_children():
            widget.destroy()
        if self.name.get():
            env, version = tk_model.read_env(self.name.get())
            self.summary.set(tk_model.summary(env))
            for key, value in public_header(env).items():
                self.fields[key] = tk.StringVar(value=value)
                _entry(_bar(self.header_frame), key, self.fields[key], 65)
            self.version = version

    def create_virtual_device(self):
        name = simpledialog.askstring("创建虚拟环境", "环境名称（仅支持英文字母、数字、短横线和下划线）")
        if name:
            if not ENV_FILENAME_RE.fullmatch(f"environment_{name}.json"):
                raise InvalidOrder("请输入有效的环境名称")
            generate_environment_file(name, root=data_root())
            self.name.set(f"environment_{name}.json")
            self.load_env_files()

    def save_env_changes(self):
        self.account()
        if messagebox.askyesno("保存设置", "更改设备设置可能影响登录状态。确认保存吗？"):
            header = {k: v.get().strip() for k, v in self.fields.items()}
            tk_model.edit_env(
                self.name.get(), self.version, header, self.proxy.get().strip(), self.clear_proxy.get()
            )
            self.select_account()
            messagebox.showinfo("保存设置", "已保存设置")

    def delete_env(self):
        self.account()
        if messagebox.askyesno("删除环境", f"确认删除 {self.name.get()} 及其凭据吗？此操作无法撤销。"):
            tk_model.delete_env(self.name.get(), self.version)
            self.load_env_files()

    def refresh_cookie(self):
        self.account()
        tk_model.refresh_cookie(self.name.get(), self.version)
        self.select_account()
        messagebox.showinfo("刷新凭据", "凭据已更新，请通过短信登录验证账号")

    def login(self):
        env = self.account()
        country = simpledialog.askstring("短信登录", "国际区号", initialvalue="86")
        if not country:
            return
        phone = simpledialog.askstring("短信登录", "请输入手机号，确认后将发送短信验证码", show="*")
        if not phone:
            return
        if not re.fullmatch(r"\+?\d{1,4}", country) or not re.fullmatch(r"\d{5,18}", phone):
            raise InvalidOrder("请检查区号和手机号")
        if not check_if_user_exists(env, country, phone) or not get_login_code(env, country, phone)[0]:
            raise InvalidOrder("验证码发送失败，请核对账号或稍后重试")
        code = simpledialog.askstring("短信登录", "验证码", show="*")
        if code:
            tk_model.login(self.name.get(), self.version, country, phone, code)
            self.select_account()
            messagebox.showinfo("短信登录", "已验证登录")

    def reset_order(self, *_):
        self.tickets.clear()
        self.buyers.clear()
        self.ticket_tree.delete(*self.ticket_tree.get_children())
        self.buyer_tree.delete(*self.buyer_tree.get_children())
        self.count.set("1")
        self.split.set(False)
        self.description.set("")
        self.result.set("")

    def search_events(self):
        self.events.delete(*self.events.get_children())
        self.event.set("")
        if self.name.get():
            self.account()
        rows = queries.search_events(
            self.name.get(), self.keyword.get().strip(), self.city.get().strip(), 1, 50
        )
        for row in rows:
            self.events.insert(
                "",
                "end",
                values=(
                    row.get("id", ""),
                    row.get("name", ""),
                    row.get("type", ""),
                    row.get("cityName", ""),
                    _time(row.get("enterTime")),
                ),
            )
        if not rows:
            messagebox.showinfo("搜索活动", "未找到符合条件的活动")

    def choose_event(self):
        selected = self.events.selection()
        if selected:
            self.event.set(self.events.set(selected[0], "活动 ID"))
            if self.version:
                self.get_ticket_list()

    def get_ticket_list(self):
        self.account()
        self.reset_order()
        data = queries.event_tickets(self.name.get(), self.event.get().strip())
        for row in data["tickets"]:
            item = self.ticket_tree.insert(
                "",
                "end",
                values=(
                    row["id"],
                    row["name"],
                    f"{int(row['price'] or 0) / 100:.2f}",
                    row["remainder"],
                    "是" if row["is_real_name"] else "否",
                    row["purchase_limit"] or "—",
                    _time(row["sell_start_time"]),
                ),
            )
            self.tickets[item] = row
        if not self.tickets:
            self.description.set("该活动暂无票档")

    def show_ticket_info(self):
        self.result.set("")
        selected = self.ticket_tree.selection()
        row = self.tickets.get(selected[0], {}) if selected else {}
        self.description.set(str(row.get("description") or "")[:200])

    def get_purchaser_list(self):
        self.account()
        self.result.set("")
        self.buyers.clear()
        self.buyer_tree.delete(*self.buyer_tree.get_children())
        for row in queries.purchasers(self.name.get()):
            item = self.buyer_tree.insert("", "end", values=(row["id"], row["realname"], row["idcard"]))
            self.buyers[item] = row
        if not self.buyers:
            messagebox.showinfo("购买人", "当前账号暂无购买人")

    def test_purchase(self):
        self.result.set("")
        selected = self.ticket_tree.selection()
        if not selected or not self.version:
            raise InvalidOrder("请选择账号、活动和票档")
        buyers = [self.buyers[key] for key in self.buyer_tree.selection()]
        self.result.set(
            tk_model.simulate(
                self.name.get(),
                self.version,
                self.event.get().strip(),
                self.tickets[selected[0]],
                buyers,
                self.count.get(),
                "separate" if self.split.get() else "combined",
            )
        )


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
