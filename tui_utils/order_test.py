from contextlib import closing
from tui_utils.orders import manual_order, reset_selection
from webui.security import existing_env_file_path
import json
from rich.table import Table
from rich.prompt import Prompt
from rich import box


def select_env_for_order(app):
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
    
    reset_selection(app.order_config, env_files[int(choice) - 1])
    app.console.print(f"\n[green]已选择环境文件: {app.order_config['env_file']}[/green]")
    
    Prompt.ask("按回车键继续", default="")


def select_event(app):
    from tui_utils.menus import show_header
    
    app.console.clear()
    show_header(app.console)
    app.console.print("\n[cyan]选择活动[/cyan]\n")
    
    event_id = Prompt.ask("请输入活动ID")
    
    if not event_id:
        app.console.print("[yellow]已取消选择[/yellow]")
        Prompt.ask("按回车键继续", default="")
        return
    
    reset_selection(app.order_config, app.order_config["env_file"], event_id)
    
    app.console.print(f"\n[green]已选择活动ID: {event_id}[/green]")
    
    Prompt.ask("按回车键继续", default="")


def select_ticket_type(app):
    from tui_utils.menus import show_header
    
    app.console.clear()
    show_header(app.console)
    app.console.print("\n[cyan]选择票种[/cyan]\n")
    
    if not app.order_config["env_file"]:
        app.console.print("[yellow]请先选择环境文件[/yellow]")
        Prompt.ask("按回车键继续", default="")
        return
    
    if not app.order_config["event_id"]:
        app.console.print("[yellow]请先选择活动[/yellow]")
        Prompt.ask("按回车键继续", default="")
        return
    
    try:
        with open(existing_env_file_path(app.order_config["env_file"]), "r", encoding="utf-8") as f:
            env = json.load(f)
        
        from utils.env2sess import env_to_request_session
        from utils.ticket.check import get_ticket_type_list
        
        app.console.print("[cyan]正在获取票种信息...[/cyan]")
        with closing(env_to_request_session(env)) as session:
            ticket_data = get_ticket_type_list(session, app.order_config["event_id"], 0.5)
        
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
        table.add_column("实名", style="blue")

        for idx, ticket in enumerate(ticket_list, 1):
            name = ticket.get("ticketName") or ticket.get("name", "")
            square = ticket.get("square", "")
            price = ticket.get("ticketPrice") or ticket.get("price", 0)
            stock = ticket.get("remainderNum", 0)
            is_real_name = ticket.get("realnameAuth") or ticket.get("isRealName", False)

            table.add_row(
                str(idx),
                name,
                square if square else "-",
                f"{price/100 if price else 0}元",
                str(stock),
                "是" if is_real_name else "否"
            )
        
        app.console.print(table)
        
        choice = Prompt.ask("\n请选择票种序号", choices=[str(i) for i in range(1, len(ticket_list) + 1)])
        
        selected_ticket = ticket_list[int(choice) - 1]
        app.order_config["ticket_info"] = selected_ticket
        
        is_real_name = selected_ticket.get("realnameAuth") or selected_ticket.get("isRealName", False)
        
        app.console.print(f"\n[green]已选择票种: {selected_ticket.get('ticketName') or selected_ticket.get('name', '')}[/green]")
        
        if is_real_name:
            app.console.print("[yellow]该票种需要实名认证[/yellow]")
            purchaser_ids = Prompt.ask("请输入购买人ID（多个ID用逗号分隔）")
            app.order_config["purchaser_ids"] = purchaser_ids
        else:
            app.console.print("[green]该票种无需实名认证[/green]")
            app.order_config["purchaser_ids"] = None
        
        ticket_count = Prompt.ask("请输入购票数量", default="1")
        app.order_config["ticket_count"] = int(ticket_count) if ticket_count.isdecimal() else 0
        if not 1 <= app.order_config["ticket_count"] <= 200:
            app.console.print("[yellow]购买数量无效，请重新选择[/yellow]")

    except Exception:
        app.console.print("[red]读取票种或选择失败，请重试[/red]")
    Prompt.ask("按回车键继续", default="")


def execute_order(app):
    manual_order(app)
