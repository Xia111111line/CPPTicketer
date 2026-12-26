"""presale worker entry point for multiprocessing."""
from webui.workers.orders import run_worker


def presale_worker(config: dict, process_id: str, emit=None, stop_event=None):
    run_worker("presale", config, process_id, emit, stop_event)
