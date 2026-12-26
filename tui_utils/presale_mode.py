import json
from contextlib import closing
from datetime import datetime
from rich.table import Table
from rich import box
from rich.prompt import Prompt
from services.privacy import public_purchaser
from tui_utils.orders import reset_selection, run_task, set_interval
from webui.security import existing_env_file_path


def select_env_for_presale(app):
    """选择环境文件"""
    from tui_utils.menus import show_header
    from tui_utils.env_management import get_env_files

    app.console.clear()
    show_header(app.console)
    app.console.print("\n[cyan]选择环境文件[/cyan]\n")

    env_files = get_env_files(app)

    if not env_files:
        app.console.print("[yellow]暂无环境文件[/yellow]")
        Prompt.ask("按回车键继续", default="")
        return

    table = Table(box=box.SIMPLE, show_header=True)
    table.add_column("序号", style="cyan", width=5)
    table.add_column("文件名", style="green")

    for idx, file in enumerate(env_files, 1):
        table.add_row(str(idx), file)

    app.console.print(table)

    choice = Prompt.ask("\n请选择环境文件序号", choices=[str(i) for i in range(1, len(env_files) + 1)])

    reset_selection(app.presale_config, env_files[int(choice) - 1])
    app.console.print(f"\n[green]已选择环境文件: {app.presale_config['env_file']}[/green]")

    Prompt.ask("按回车键继续", default="")


def select_ticket_for_presale(app):
    """选择票种"""
    from tui_utils.menus import show_header
    from datetime import datetime
    import time

    app.console.clear()
    show_header(app.console)
    app.console.print("\n[cyan]选择票种[/cyan]\n")

    if not app.presale_config.get("env_file"):
        app.console.print("[yellow]请先选择环境文件[/yellow]")
        Prompt.ask("按回车键继续", default="")
        return

    event_id = Prompt.ask("请输入活动ID")

    if not event_id:
        app.console.print("[yellow]已取消选择[/yellow]")
        Prompt.ask("按回车键继续", default="")
        return

    reset_selection(app.presale_config, app.presale_config["env_file"], event_id)
    try:
        with open(existing_env_file_path(app.presale_config["env_file"]), "r", encoding="utf-8") as f:
            env = json.load(f)

        from utils.env2sess import env_to_request_session
        from utils.ticket.check import get_ticket_type_list

        app.console.print("[cyan]正在获取票种信息...[/cyan]")
        with closing(env_to_request_session(env)) as session:
            ticket_data = get_ticket_type_list(session, event_id, 0.5)

        if not ticket_data:
            app.console.print("[red]获取票种信息失败[/red]")
            Prompt.ask("按回车键继续", default="")
            return

        ticket_list = None
        if "result" in ticket_data and ticket_data.get("isSuccess"):
            ticket_list = ticket_data.get("result", {}).get("ticketTypeList", [])
        else:
            ticket_list = ticket_data.get("ticketTypeList", [])

        if not ticket_list:
            app.console.print("[yellow]暂无票种信息[/yellow]")
            Prompt.ask("按回车键继续", default="")
            return

        app.console.print(f"\n[cyan]共找到 {len(ticket_list)} 个票种[/cyan]\n")

        table = Table(box=box.SIMPLE, show_header=True)
        table.add_column("序号", style="cyan", width=5)
        table.add_column("票种名称", style="green")
        table.add_column("场次", style="cyan")
        table.add_column("价格", style="yellow")
        table.add_column("余票", style="magenta")
        table.add_column("限购", style="red")
        table.add_column("实名", style="blue")

        for idx, ticket in enumerate(ticket_list, 1):
            name = ticket.get("ticketName") or ticket.get("name", "")
            square = ticket.get("square", "")
            price = ticket.get("ticketPrice") or ticket.get("price", 0)
            stock = ticket.get("remainderNum", 0)
            purchase_num = ticket.get("purchaseNum", 0)
            is_real_name = ticket.get("realnameAuth") or ticket.get("isRealName", False)

            table.add_row(
                str(idx),
                name,
                square if square else "-",
                f"{price/100 if price else 0}元",
                str(stock),
                str(purchase_num) if purchase_num > 0 else "-",
                "是" if is_real_name else "否"
            )

        app.console.print(table)

        choice = Prompt.ask("\n请选择票种序号", choices=[str(i) for i in range(1, len(ticket_list) + 1)])

        selected_ticket = ticket_list[int(choice) - 1]
        app.presale_config["ticket_info"] = selected_ticket
        app.presale_config["event_id"] = event_id

        purchase_num = selected_ticket.get("purchaseNum", 0)
        app.presale_config["purchase_limit"] = purchase_num if purchase_num > 0 else None

        is_real_name = selected_ticket.get("realnameAuth") or selected_ticket.get("isRealName", False)

        # 获取开售时间
        sell_start_time = selected_ticket.get("sellStartTime", 0)
        if sell_start_time:
            # 转换毫秒时间戳为datetime
            sell_start_dt = datetime.fromtimestamp(sell_start_time / 1000)
            sell_start_str = sell_start_dt.strftime("%Y-%m-%d %H:%M:%S")
            app.presale_config["presale_time"] = sell_start_str

            app.console.print(f"\n[green]已选择票种: {selected_ticket.get('ticketName') or selected_ticket.get('name', '')}[/green]")
            app.console.print(f"[cyan]开售时间: {sell_start_str}[/cyan]")

            # 检查开售时间是否已过
            current_time = time.time()
            if sell_start_time / 1000 < current_time:
                app.console.print("\n[bold red]⚠️ 警告：该票种已开售！[/bold red]")
                app.console.print("[yellow]当前时间已超过开售时间，建议使用回流模式抢票。[/yellow]")
                app.console.print("[yellow]回流模式可以实时监控余票变化，有票立即下单。[/yellow]")

                use_reflux = Prompt.ask("\n是否切换到回流模式?", choices=["y", "n"], default="y")
                if use_reflux.lower() == "y":
                    app.current_menu = "resale_config"
                    # 将预售配置同步到回流配置
                    reset_selection(app.resale_config, app.presale_config["env_file"])
                    app.resale_config["event_id"] = app.presale_config["event_id"]
                    app.resale_config["ticket_info"] = app.presale_config["ticket_info"]
                    app.resale_config["purchase_limit"] = app.presale_config.get("purchase_limit")
                    app.console.print("[green]已切换到回流模式，请继续配置...[/green]")
                    Prompt.ask("按回车键继续", default="")
                    return
        else:
            app.console.print(f"\n[green]已选择票种: {selected_ticket.get('ticketName') or selected_ticket.get('name', '')}[/green]")
            app.console.print("[yellow]未获取到开售时间，请手动设置[/yellow]")

        if purchase_num > 0:
            app.console.print(f"[yellow]该票种限购 {purchase_num} 张[/yellow]")

        if is_real_name:
            app.console.print("[yellow]该票种需要实名认证，请设置购买人ID[/yellow]")
        else:
            app.console.print("[green]该票种无需实名认证[/green]")

    except Exception:
        app.console.print(f"[red]获取票种信息失败: 请确认账号与网络状态[/red]")

    Prompt.ask("按回车键继续", default="")


def set_purchaser_for_presale(app):
    """设置购买人ID"""
    from tui_utils.menus import show_header

    app.console.clear()
    show_header(app.console)
    app.console.print("\n[cyan]设置购买人ID[/cyan]\n")

    if not app.presale_config.get("ticket_info"):
        app.console.print("[yellow]请先选择票种[/yellow]")
        Prompt.ask("按回车键继续", default="")
        return

    ticket_info = app.presale_config.get("ticket_info", {})
    is_real_name = ticket_info.get("realnameAuth") or ticket_info.get("isRealName", False)

    if not is_real_name:
        app.console.print("[yellow]该票种无需实名认证[/yellow]")
        Prompt.ask("按回车键继续", default="")
        return

    try:
        with open(existing_env_file_path(app.presale_config["env_file"]), "r", encoding="utf-8") as f:
            env = json.load(f)

        from utils.env2sess import env_to_request_session
        from utils.ticket.check import get_purchaser_list

        app.console.print("[cyan]正在获取购买人列表...[/cyan]")
        with closing(env_to_request_session(env)) as session:
            purchaser_list = [public_purchaser(p) for p in (get_purchaser_list(session, 0.5) or [])]

        if not purchaser_list:
            app.console.print("[red]获取购买人列表失败[/red]")
            Prompt.ask("按回车键继续", default="")
            return

        app.console.print(f"\n[cyan]共找到 {len(purchaser_list)} 个购买人[/cyan]\n")

        table = Table(box=box.SIMPLE, show_header=True)
        table.add_column("序号", style="cyan", width=5)
        table.add_column("购买人ID", style="green")
        table.add_column("姓名", style="yellow")
        table.add_column("身份证号", style="magenta")
        table.add_column("手机号", style="blue")

        for idx, purchaser in enumerate(purchaser_list, 1):
            purchaser_id = purchaser.get("id", "")
            name = purchaser.get("realname", "")
            id_card = purchaser.get("idcard", "")
            mobile = "已隐藏"

            table.add_row(str(idx), str(purchaser_id), name, id_card, mobile)

        app.console.print(table)

        choice = Prompt.ask("\n请选择购买人序号（可多选，用逗号分隔）", default="1")

        purchaser_ids = []
        for idx_str in choice.split(","):
            idx = int(idx_str.strip())
            if 1 <= idx <= len(purchaser_list):
                purchaser_ids.append(str(purchaser_list[idx - 1]["id"]))

        app.presale_config["purchaser_ids"] = ",".join(purchaser_ids)
        app.console.print(f"\n[green]已选择购买人ID: {app.presale_config['purchaser_ids']}[/green]")

    except Exception:
        app.console.print(f"[red]设置购买人失败: 请确认账号与网络状态[/red]")

    Prompt.ask("按回车键继续", default="")


def set_ticket_count_for_presale(app):
    """设置购买张数"""
    from tui_utils.menus import show_header

    app.console.clear()
    show_header(app.console)
    app.console.print("\n[cyan]设置购买张数[/cyan]\n")

    if not app.presale_config.get("ticket_info"):
        app.console.print("[yellow]请先选择票种[/yellow]")
        Prompt.ask("按回车键继续", default="")
        return

    purchase_limit = app.presale_config.get("purchase_limit")

    if purchase_limit:
        app.console.print(f"[yellow]该票种限购 {purchase_limit} 张[/yellow]\n")

    count = Prompt.ask("请输入购买张数", default=str(app.presale_config.get("ticket_count", 1)))

    try:
        count = int(count)
        if count <= 0:
            count = 1
            app.console.print("[yellow]购买张数必须大于0，已重置为1[/yellow]")
        elif purchase_limit and count > purchase_limit:
            app.console.print(f"\n[bold red]错误: 购买张数 {count} 超出限购数量 {purchase_limit} 张！[/bold red]")
            app.console.print(f"[yellow]已自动设置为限购数量: {purchase_limit}[/yellow]")
            count = purchase_limit
        app.presale_config["ticket_count"] = count
        app.console.print(f"\n[green]已设置购买张数: {count}[/green]")
    except ValueError:
        app.presale_config["ticket_count"] = 1
        app.console.print("[yellow]输入无效，已重置为1[/yellow]")

    Prompt.ask("按回车键继续", default="")


def set_presale_time(app):
    """设置开抢时间"""
    from tui_utils.menus import show_header

    app.console.clear()
    show_header(app.console)
    app.console.print("\n[cyan]设置开抢时间[/cyan]\n")

    app.console.print("[yellow]请输入开抢时间，格式：YYYY-MM-DD HH:MM:SS[/yellow]")
    app.console.print("[yellow]例如：2026-03-05 10:00:00[/yellow]\n")

    time_str = Prompt.ask("开抢时间", default="")

    if not time_str:
        app.console.print("[yellow]已取消设置[/yellow]")
        Prompt.ask("按回车键继续", default="")
        return

    try:
        presale_time = datetime.strptime(time_str, "%Y-%m-%d %H:%M:%S")
        app.presale_config["presale_time"] = presale_time.strftime("%Y-%m-%d %H:%M:%S")
        app.console.print(f"\n[green]已设置开抢时间: {app.presale_config['presale_time']}[/green]")
    except ValueError:
        app.console.print("[red]时间格式错误，请使用 YYYY-MM-DD HH:MM:SS 格式[/red]")

    Prompt.ask("按回车键继续", default="")


def set_presale_delay(app):
    set_interval(app, app.presale_config, "presale_delay", "重试间隔", 2000)


def set_presale_mode(app):
    """设置预售模式（合并/分离）"""
    from tui_utils.menus import show_header

    app.console.clear()
    show_header(app.console)
    app.console.print("\n[cyan]设置预售模式[/cyan]\n")

    current_mode = app.presale_config.get("presale_mode", "split")

    app.console.print("[bold]预售模式说明:[/bold]\n")
    app.console.print("[green]1. 分离抢票[/green]")
    app.console.print("   - 每次下单只购买1张票")
    app.console.print("   - 适合需要抢多张票的情况")
    app.console.print("   - 分开提交，遇到失败会停止后续订单")
    app.console.print("")
    app.console.print("[green]2. 合并抢票[/green]")
    app.console.print("   - 每次下单购买多张票（购买张数）")
    app.console.print("   - 适合需要一次性购买多张票的情况")
    app.console.print("   - 一次下单多张，减少请求次数")
    app.console.print("")

    app.console.print(f"[dim]当前模式: {'分离抢票' if current_mode == 'split' else '合并抢票'}[/dim]\n")

    choice = Prompt.ask("请选择预售模式", choices=["1", "2"], default="1" if current_mode == "split" else "2")

    if choice == "1":
        app.presale_config["presale_mode"] = "split"
        app.console.print("\n[green]已设置为分离抢票模式[/green]")
    else:
        app.presale_config["presale_mode"] = "merge"
        app.console.print("\n[green]已设置为合并抢票模式[/green]")

    Prompt.ask("按回车键继续", default="")


def start_presale_mode(app):
    run_task(app, "presale")


def handle_presale_config(app, choice: str):
    """处理预售模式配置菜单选择"""
    if choice == "1":
        select_env_for_presale(app)
    elif choice == "2":
        select_ticket_for_presale(app)
    elif choice == "3":
        set_purchaser_for_presale(app)
    elif choice == "4":
        set_ticket_count_for_presale(app)
    elif choice == "5":
        set_presale_time(app)
    elif choice == "6":
        set_presale_delay(app)
    elif choice == "7":
        set_presale_mode(app)
    elif choice == "8":
        start_presale_mode(app)
    elif choice == "0":
        app.current_menu = "snipe"
    else:
        app.console.print("[red]无效的选项[/red]")


def presale_config_loop(app):
    """预售模式配置循环"""
    from tui_utils.snipe_menu import show_presale_config_menu
    from rich.prompt import Prompt

    while app.current_menu == "presale_config":
        show_presale_config_menu(app.console, app.presale_config)
        choice = Prompt.ask(
            "\n请选择功能",
            choices=["0", "1", "2", "3", "4", "5", "6", "7", "8"],
            default="0"
        )
        handle_presale_config(app, choice)
